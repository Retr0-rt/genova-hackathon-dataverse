"""Contrôleurs Partie 5 : audit durable avant réponse, stockage via storage.py."""

from __future__ import annotations

import asyncio
import json
import re
from fastapi import Request
from fastapi.responses import JSONResponse

from . import audit, hklib, integrity, storage
from .access import AccessDenied, AccessNotConfigured, ForensicAccessPolicy, MAX_PAGE_SIZE, MAX_SEARCH_DEPTH

AUDIT_TIMEOUT_SECONDS = 0.35
SEARCH_TIMEOUT_SECONDS = 1.0
DENIAL_CAUSES = {"role", "case", "reason", "approval", "export"}


class EvidenceUnavailable(Exception):
    def __init__(self, cause: str, status: int = 503):
        self.cause = cause
        self.status = status


def _policy(request: Request) -> ForensicAccessPolicy:
    policy = getattr(request.app.state, "forensic_policy", None)
    if policy is None:
        raise AccessNotConfigured("access policy unavailable")
    return policy


def _peer(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _count(app, name: str, **labels) -> None:
    metrics = getattr(app.state, "metrics", None)
    if metrics is not None:
        getattr(metrics, name).labels(**labels).inc()


def _chain_metric(app, chain: str, valid: bool) -> None:
    metrics = getattr(app.state, "metrics", None)
    if metrics is not None:
        metrics.chain_valid.labels(chain=chain).set(int(valid))


async def _append(request: Request, policy, action: str, result: str, **details) -> str:
    context = policy.audit_context(request.headers, _peer(request), request.query_params.get("q", "")) if policy else {}
    context.update(details)
    # Le rôle inscrit est une valeur fermée, jamais un en-tête arbitraire.
    role = "investigator" if request.headers.get("x-hk-role") == "investigator" else "unknown"
    if action == "erase" and result in {"allowed", "success"}:
        role = "jury"
    return await asyncio.wait_for(audit.append_audit_entry(
        request.app, action=action, result=result, role=role,
        case_id=context.get("case_pseudo"), reason=context.get("reason_pseudo"), details=context,
    ), timeout=AUDIT_TIMEOUT_SECONDS)


async def _error(request: Request, policy, action: str, cause: str, status: int, **details) -> JSONResponse:
    try:
        await _append(request, policy, action, "denied", cause=cause, **details)
    except Exception:  # noqa: BLE001 - ne jamais renvoyer de données sans audit
        return JSONResponse({"detail": "audit_unavailable"}, status_code=503)
    if action in {"forensic_search", "audit_access"}:
        _count(request.app, "forensic_access", result="denied")
        if cause in DENIAL_CAUSES:
            _count(request.app, "forensic_denials", reason=cause)
    if action == "erase":
        _count(request.app, "privacy_erasure", result="failed")
    return JSONResponse({"detail": cause}, status_code=status)


def _number(value: str | None, default: int) -> int | None:
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,8}", value):
        return None
    return int(value)


def _pagination(request: Request) -> tuple[int | None, int | None]:
    params = request.query_params
    if "limit" in params and "page_size" in params and params["limit"] != params["page_size"]:
        return None, None
    return _number(params.get("page"), 1), _number(params.get("limit", params.get("page_size")), MAX_PAGE_SIZE)


def _subject(subject_id: str, policy: ForensicAccessPolicy) -> str:
    if not subject_id or len(subject_id) > 128 or "\x00" in subject_id:
        raise AccessDenied("subject", 422)
    # Même dérivation que Partie 3 : aucun préfixe supplémentaire pour subject_keys.
    return hklib.pseudonym(policy.settings.hmac_key, subject_id)


async def _documents(request: Request, access) -> list[dict]:
    app = request.app
    records = await storage.search_forensic_records(
        app, access.query, access.query_kind, access.limit, access.offset,
    )
    if not records:
        raise EvidenceUnavailable("not_found", 404)
    chain = await storage.read_custody_chain(app, max(record["seq"] for record in records))
    valid_chain = bool(chain) and integrity.verify_custody_rows(chain, hklib.GENESIS_HASH)[0]
    _chain_metric(app, "custody", valid_chain)
    if not valid_chain:
        raise EvidenceUnavailable("custody_invalid", 409)

    documents, archive_cache = [], {}
    for record in records:
        proof = await storage.get_merkle_proof(app, record["batch_id"], record["log_id"])
        if proof is None:
            raise EvidenceUnavailable("proof_unavailable")
        try:
            root = proof["merkle_root"]
            hashes = [root, proof["leaf_hash"], *(item["hash"] for item in proof["siblings"])]
            valid = (all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)
                     and all(item["position"] in {"left", "right"} for item in proof["siblings"])
                     and root == record["merkle_root"] and proof["leaf_hash"] == record["leaf_hash"]
                     and proof["leaf_index"] == record["leaf_index"]
                     and hklib.verify_merkle_proof(proof["leaf_hash"], proof["siblings"], root))
        except (KeyError, ValueError, TypeError):
            valid = False
        if not valid:
            raise EvidenceUnavailable("proof_invalid", 409)
        if record["signature_valid"] is not True:
            raise EvidenceUnavailable("signature_invalid", 409)
        if record["integrity_status"] not in {"pending", "valid", "corrupt", "restored", "failed", "erased"}:
            raise EvidenceUnavailable("integrity_invalid", 409)

        state = await storage.get_subject_erasure_state(app, record["subject_pseudo"])
        erased = state["erased"]
        content = "[ERASED]" if erased else "[MASKED]"
        if access.decrypt and not erased:
            key = await storage.get_subject_data_key(
                app, app.state.settings.master_key, record["subject_pseudo"],
            )
            if key is None:
                # Une destruction peut avoir eu lieu depuis la première lecture.
                state = await storage.get_subject_erasure_state(app, record["subject_pseudo"])
                if not state["erased"]:
                    raise EvidenceUnavailable("key_unavailable")
                erased, content = True, "[ERASED]"
            else:
                entry = await storage.get_forensic_archive_entry(app, record, cache=archive_cache)
                blob = entry.get("personal_encrypted")
                if not blob:
                    raise EvidenceUnavailable("content_unavailable")
                personal = json.loads(storage.decrypt_personal_blob(key, blob))
                if not isinstance(personal, dict):
                    raise EvidenceUnavailable("content_invalid", 409)
                if hklib.pseudonym(app.state.settings.hmac_key, personal.get("subject_id", "")) != record["subject_pseudo"]:
                    raise EvidenceUnavailable("content_invalid", 409)
                content = json.dumps(personal, ensure_ascii=False, sort_keys=True)
                del key
        at = record["received_at"]
        documents.append({
            "query": access.query,
            "log": {"log_id": record["log_id"], "content": content},
            "merkle_proof": {"leaf_hash": proof["leaf_hash"], "siblings": proof["siblings"], "root": root, "valid": True},
            "custody": {
                "batch_id": record["batch_id"], "source_module": record["source_module"],
                "received_at": at.isoformat() if hasattr(at, "isoformat") else str(at),
                "storage_nodes": [node for node in storage.NODES
                                  if (record["storage"].get(node) or {}).get("status") == "ok"],
                "chain_valid": valid_chain, "signature_valid": record["signature_valid"],
                "integrity_status": "erased" if erased else record["integrity_status"],
            },
        })
    return documents


async def search(request: Request) -> JSONResponse:
    policy = None
    try:
        policy = _policy(request)
        page, limit = _pagination(request)
        access = policy.authorize_search(
            request.headers, _peer(request), request.query_params.get("q", ""), page, limit,
        )
        if request.query_params.get("export", "false").lower() not in {"false", "0", ""}:
            raise AccessDenied("export")
    except AccessDenied as exc:
        return await _error(request, policy, "forensic_search", exc.cause, exc.status_code)
    except AccessNotConfigured:
        return await _error(request, policy, "forensic_search", "configuration_unavailable", 503)
    try:
        await _append(request, policy, "forensic_search", "allowed", **access.audit_detail)
    except Exception:
        return JSONResponse({"detail": "audit_unavailable"}, status_code=503)
    try:
        documents = await asyncio.wait_for(_documents(request, access), timeout=SEARCH_TIMEOUT_SECONDS)
    except EvidenceUnavailable as exc:
        return await _error(request, policy, "forensic_search", exc.cause, exc.status)
    except TimeoutError:
        return await _error(request, policy, "forensic_search", "search_timeout", 503)
    except Exception:  # noqa: BLE001 - aucune exception de backend ni contenu dans la réponse
        return await _error(request, policy, "forensic_search", "evidence_unavailable", 503)
    try:
        action = "forensic_decrypt" if access.decrypt else "forensic_result"
        await _append(request, policy, action, "allowed", returned=len(documents), decrypt=access.decrypt)
    except Exception:
        return JSONResponse({"detail": "audit_unavailable"}, status_code=503)
    _count(request.app, "forensic_access", result="allowed")
    # Le premier résultat conserve le contrat singulier ; chaque élément de results
    # respecte aussi le même schéma. Une recherche vide est un 404 audité.
    return JSONResponse({**documents[0], "results": documents, "page": page, "limit": limit, "count": len(documents)})


async def erase(request: Request, subject_id: str) -> JSONResponse:
    policy, pseudo = None, None
    try:
        policy = _policy(request)
        policy.authorize_erasure(request.headers)
        pseudo = _subject(subject_id, policy)
    except AccessDenied as exc:
        return await _error(request, policy, "erase", exc.cause, exc.status_code)
    except AccessNotConfigured:
        return await _error(request, policy, "erase", "configuration_unavailable", 503)
    try:
        await _append(request, policy, "erase", "allowed", subject_pseudo=pseudo, key_reference=pseudo)
    except Exception:
        return JSONResponse({"detail": "audit_unavailable"}, status_code=503)
    try:
        changed = await storage.destroy_subject_key(request.app, pseudo)
        state = await storage.get_subject_erasure_state(request.app, pseudo)
        if not state["erased"]:
            return await _error(request, policy, "erase", "not_found", 404, subject_pseudo=pseudo)
        proof = {"at": state["destroyed_at"], "subject_pseudo": pseudo, "key_reference": pseudo, "changed": changed}
        audit_hash = await _append(request, policy, "erase", "success", **proof)
    except Exception:
        # La destruction et l'audit partagé ont des transactions distinctes. Un
        # échec après destruction donne 503 ; un nouvel essai est idempotent.
        return await _error(request, policy, "erase", "erasure_unavailable", 503, subject_pseudo=pseudo)
    _count(request.app, "privacy_erasure", result="success")
    return JSONResponse({"erased": True, "proof": {**proof, "audit_hash": audit_hash}})


async def privacy_status(request: Request, subject_id: str) -> JSONResponse:
    policy = None
    try:
        policy = _policy(request)
        pseudo = _subject(subject_id, policy)
        context = policy.audit_context(request.headers, _peer(request))
        policy.limiter.reserve(str(context["client_pseudo"]), 1)
    except AccessDenied as exc:
        return await _error(request, policy, "privacy_status", exc.cause, exc.status_code)
    except AccessNotConfigured:
        return await _error(request, policy, "privacy_status", "configuration_unavailable", 503)
    try:
        await _append(request, policy, "privacy_status", "allowed", subject_pseudo=pseudo)
        state = await storage.get_subject_erasure_state(request.app, pseudo)
    except Exception:
        return await _error(request, policy, "privacy_status", "status_unavailable", 503)
    return JSONResponse({"erased": bool(state["erased"])})


async def access_log(request: Request) -> JSONResponse:
    policy = None
    try:
        policy = _policy(request)
        policy.authorize_audit(request.headers)
        page, limit = _pagination(request)
        if page is None or limit is None or page < 1 or limit < 1:
            raise AccessDenied("pagination", 422)
        if limit > MAX_PAGE_SIZE or page * limit > MAX_SEARCH_DEPTH:
            raise AccessDenied("export")
        action, result = request.query_params.get("action"), request.query_params.get("result")
        if action is not None and not re.fullmatch(r"[a-z_]{1,40}", action):
            raise AccessDenied("filter", 422)
        if result is not None and result not in {"allowed", "denied", "success", "failed"}:
            raise AccessDenied("filter", 422)
        context = policy.audit_context(request.headers, _peer(request))
        policy.limiter.reserve(str(context["client_pseudo"]), limit)
        case = request.query_params.get("case_id")
        case_pseudo = hklib.pseudonym(policy.settings.hmac_key, "case|" + case.strip()) if case is not None else None
    except AccessDenied as exc:
        return await _error(request, policy, "audit_access", exc.cause, exc.status_code)
    except AccessNotConfigured:
        return await _error(request, policy, "audit_access", "configuration_unavailable", 503)
    try:
        await _append(request, policy, "audit_access", "allowed", limit=limit, offset=(page - 1) * limit)
        entries = await audit.read_access_entries(
            request.app, limit=limit, offset=(page - 1) * limit, action=action, result=result, case_id=case_pseudo,
        )
        valid = await audit.verify_chain(request.app)
        _chain_metric(request.app, "audit", valid)
    except Exception:
        return await _error(request, policy, "audit_access", "audit_unavailable", 503)
    _count(request.app, "forensic_access", result="allowed")
    return JSONResponse({"entries": entries, "page": page, "limit": limit, "chain_valid": valid})

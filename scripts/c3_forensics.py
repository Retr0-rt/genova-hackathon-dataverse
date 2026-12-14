"""C3 sur l'API réellement déployée, après confirmation du redéploiement par airkha.

À exécuter avec l'environnement de l'image API, sur le réseau de la pile. Les secrets
proviennent uniquement des variables officielles et ne sont jamais imprimés. Un seul
lot synthétique neuf est créé ; seule sa propre clé de sujet est détruite. Les données
de preuve sont conservées. Aucun service n'est redémarré et aucun quota n'est réinitialisé.

Exemple dans le conteneur API après vérification de sa version :
    docker compose exec -T api python - --deployment <commit> < scripts/c3_forensics.py
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from datetime import datetime, timezone
import json
import os
import sys
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from minio import Minio

sys.path.insert(0, "/srv")
from app import audit, hklib, storage


def utcnow():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def fresh_batch(subject):
    # Clé DEV publique de KIT/generator-dev/hk2026_generator.py ; jamais une clé du jury.
    key = ec.derive_private_key(int("1f" * 32, 16), ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    encoded = base64.b64encode(public).decode()
    if hklib.key_fingerprint(encoded) != os.environ["HK_GENERATOR_KEY_FINGERPRINT"].lower():
        raise RuntimeError("generator_dev_key_not_authorized")
    stamp = utcnow()
    logs = [{"log_id": str(uuid4()), "timestamp": stamp, "source_type": "http", "source_node": "c3-generator",
             "src_ip": "203.0.113.101", "dst_ip": "10.0.0.8", "subject_id": subject, "actor": "synthetic-c3-user",
             "action": "read", "status": 200, "free_text": "C3 Bearer HKDEV-c3-secret", "event_type": "secret_leak"}
            for _ in range(3)]
    digest = hklib.payload_hash(logs)
    challenge, nonce = str(uuid4()), 0
    while not hklib.pow_ok(challenge, digest, nonce, 8):
        nonce += 1
    return {"batch_id": str(uuid4()), "created_at": stamp, "source_module": "c3-generator", "public_key": encoded,
            "payload_hash": digest, "signature": base64.b64encode(key.sign(hklib.canonical_json(logs), ec.ECDSA(hashes.SHA256()))).decode(),
            "pow_challenge": challenge, "pow_nonce": nonce, "pow_difficulty": 8, "logs": logs}


class Suite:
    def __init__(self, args):
        self.args, self.started = args, time.monotonic()
        self.report = {"stage": "C3", "deployment": args.deployment, "started_at": utcnow(), "checks": []}
        self.subject = "c3-" + str(uuid4())
        self.case = "c3-case-" + str(uuid4())
        self.pseudo = hklib.pseudonym(os.environ["HK_HMAC_KEY"], self.subject)
        self.case_pseudo = hklib.pseudonym(os.environ["HK_HMAC_KEY"], "case|" + self.case)
        self.headers = {"X-HK-Role": "investigator", "X-HK-Case-ID": self.case,
                        "X-HK-Reason": "Verify authorized access on synthetic C3 evidence"}
        self.approvals = {"X-HK-Approval-A": os.environ["HK_APPROVAL_A"], "X-HK-Approval-B": os.environ["HK_APPROVAL_B"]}
        self.bearer = {"Authorization": "Bearer " + os.environ["HK_JURY_TOKEN"]}
        self.dsn = make_conninfo(host="hot", dbname=os.environ["HK_DB_NAME"], user=os.environ["HK_DB_USER"], password=os.environ["HK_DB_PASSWORD"])

    def check(self, name, ok, detail="", critical=False):
        self.report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        if critical and not ok:
            raise RuntimeError("critical_check_failed")
        return bool(ok)

    def call(self, path, *, method="GET", headers=None, body=None):
        payload = None if body is None else json.dumps(body).encode()
        request = Request(self.args.base_url.rstrip("/") + path, data=payload, method=method,
                          headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.read()
        except HTTPError as response:
            return response.code, response.read()

    def last_seq(self):
        return self.db.execute("SELECT coalesce(max(seq),0) FROM audit_log").fetchone()[0]

    def audited(self, since, action, result, query="", cause=None):
        query_pseudo = hklib.pseudonym(os.environ["HK_HMAC_KEY"], "query|" + query)
        scope = " AND (case_id = %s OR details->>'query_pseudo' = %s)" if query else " AND case_id = %s"
        params = (since, action, result, self.case_pseudo, query_pseudo) if query else (since, action, result, self.case_pseudo)
        rows = self.db.execute(
            "SELECT details FROM audit_log WHERE seq > %s AND action = %s AND result = %s" + scope, params,
        ).fetchall()
        return any(cause is None or details.get("cause") == cause for (details,) in rows)

    def proof_ok(self, document, root):
        try:
            UUID(document["log"]["log_id"])
            UUID(document["custody"]["batch_id"])
            proof = document["merkle_proof"]
            return (isinstance(document["query"], str) and isinstance(document["log"]["content"], str)
                    and proof["root"] == root and proof["valid"] is True
                    and hklib.verify_merkle_proof(proof["leaf_hash"], proof["siblings"], root)
                    and document["custody"]["chain_valid"] is True
                    and document["custody"]["signature_valid"] is True
                    and set(document["custody"]["storage_nodes"]) == {"n1", "n2", "n3"})
        except (KeyError, TypeError, ValueError):
            return False

    def archived_hashes(self, info):
        result = {}
        for node, endpoint in (("n1", "warm-n1:9000"), ("n2", "cold-n2:9000"), ("n3", "cold-n3:9000")):
            client = Minio(endpoint, access_key=os.environ["HK_MINIO_ROOT_USER"], secret_key=os.environ["HK_MINIO_ROOT_PASSWORD"], secure=False)
            entry = info[node]
            response = client.get_object("logs", entry["key"], version_id=entry.get("version_id"))
            try:
                result[node] = hklib.sha256_hex(response.read())
            finally:
                response.close()
                response.release_conn()
            self.check("archive_hash_" + node, result[node] == entry["sha256"])
        return result

    async def shared_verification(self):
        pool = AsyncConnectionPool(self.dsn, min_size=1, max_size=2, open=False)
        await pool.open(wait=True)
        app = SimpleNamespace(state=SimpleNamespace(db=pool))
        try:
            key = await storage.get_subject_data_key(app, os.environ["HK_MASTER_KEY"], self.pseudo)
            return key is None, await audit.verify_chain(app)
        finally:
            await pool.close()

    def run(self):
        with psycopg.connect(self.dsn, autocommit=True) as self.db:
            batch = fresh_batch(self.subject)
            batch_id, log_id = batch["batch_id"], batch["logs"][0]["log_id"]
            root = hklib.merkle_root(hklib.merkle_leaves(batch["logs"]))
            self.report.update(batch_id=batch_id, log_id=log_id, subject_pseudo=self.pseudo, case_pseudo=self.case_pseudo)
            code, _ = self.call("/ingest/batch", method="POST", body=batch)
            self.check("fresh_synthetic_batch_accepted", code in (200, 202), f"HTTP {code}", critical=True)
            custody = self.db.execute(
                "SELECT payload_hash, merkle_root, current_hash, previous_hash, storage FROM custody WHERE batch_id=%s", (batch_id,),
            ).fetchone()
            self.check("custody_and_three_replicas", custody is not None and all(
                custody[4].get(n, {}).get("status") == "ok" for n in storage.NODES), critical=True)
            archives_before = self.archived_hashes(custody[4])

            path = "/forensics/search?q=" + log_id + "&limit=1"
            for missing, cause in (("X-HK-Role", "role"), ("X-HK-Case-ID", "case"), ("X-HK-Reason", "reason")):
                headers = dict(self.headers)
                del headers[missing]
                before = self.last_seq()
                code, _ = self.call(path, headers=headers)
                self.check("deny_missing_" + cause, code == 403, f"HTTP {code}")
                self.check("audit_missing_" + cause, self.audited(before, "forensic_search", "denied", log_id, cause))

            before = self.last_seq()
            code, body = self.call(path, headers=self.headers)
            doc = json.loads(body)
            self.check("masked_access", code == 200 and doc.get("log", {}).get("content") == "[MASKED]", critical=True)
            self.check("masked_merkle_and_custody", self.proof_ok(doc, root))
            self.check("masked_decisions_audited", self.audited(before, "forensic_search", "allowed", log_id)
                       and self.audited(before, "forensic_result", "allowed", log_id))

            for approval in self.approvals:
                before = self.last_seq()
                code, _ = self.call(path, headers={**self.headers, approval: self.approvals[approval]})
                self.check("single_approval_denied_" + approval[-1], code == 403)
                self.check("single_approval_audited_" + approval[-1], self.audited(before, "forensic_search", "denied", log_id, "approval"))

            before = self.last_seq()
            code, body = self.call(path, headers={**self.headers, **self.approvals})
            doc = json.loads(body)
            personal = json.loads(doc.get("log", {}).get("content", "{}")) if code == 200 else {}
            self.check("two_approvals_decrypt", code == 200 and personal.get("subject_id") == self.subject, critical=True)
            self.check("secrets_still_redacted", "HKDEV" not in personal.get("free_text", ""))
            self.check("decryption_audited", self.audited(before, "forensic_decrypt", "allowed", log_id))

            key_state = self.db.execute("SELECT wrapped_key IS NOT NULL, destroyed_at IS NULL FROM subject_keys WHERE subject_pseudo=%s", (self.pseudo,)).fetchone()
            self.check("subject_key_active_before_erasure", key_state == (True, True))
            erase_path = "/privacy/erase/" + self.subject
            for missing in ("Authorization", "X-HK-Approval-A", "X-HK-Approval-B"):
                headers = {**self.headers, **self.bearer, **self.approvals}
                del headers[missing]
                before = self.last_seq()
                code, _ = self.call(erase_path, method="POST", headers=headers)
                self.check("erasure_requires_" + missing, code == 403)
                self.check("erasure_refusal_audited_" + missing, self.audited(before, "erase", "denied"))

            before = self.last_seq()
            code, _ = self.call(erase_path, method="POST", headers={**self.headers, **self.approvals, "Authorization": "Bearer synthetic-invalid-token"})
            self.check("invalid_jury_token_denied", code == 403)
            self.check("invalid_jury_token_audited", self.audited(before, "erase", "denied"))
            key_state = self.db.execute("SELECT wrapped_key IS NOT NULL, destroyed_at IS NULL FROM subject_keys WHERE subject_pseudo=%s", (self.pseudo,)).fetchone()
            self.check("denied_erasure_did_not_change_key", key_state == (True, True))

            before = self.last_seq()
            code, body = self.call(erase_path, method="POST", headers={**self.headers, **self.bearer, **self.approvals})
            doc = json.loads(body)
            self.check("authorized_erasure", code == 200 and doc.get("erased") is True, critical=True)
            self.check("erasure_proof_audited", self.audited(before, "erase", "allowed") and self.audited(before, "erase", "success"))
            key_state = self.db.execute("SELECT wrapped_key IS NULL, destroyed_at IS NOT NULL FROM subject_keys WHERE subject_pseudo=%s", (self.pseudo,)).fetchone()
            self.check("key_destroyed_in_database", key_state == (True, True), critical=True)
            before = self.last_seq()
            code, body = self.call(path, headers={**self.headers, **self.approvals})
            doc = json.loads(body)
            self.check("erased_data_unreadable_with_both_approvals", code == 200 and doc.get("log", {}).get("content") == "[ERASED]", critical=True)
            self.check("proof_valid_after_erasure", self.proof_ok(doc, root))
            self.check("post_erasure_access_audited", self.audited(before, "forensic_decrypt", "allowed", log_id))

            before = self.last_seq()
            code, body = self.call("/privacy/status/" + self.subject, headers=self.headers)
            self.check("privacy_status_minimal", code == 200 and json.loads(body) == {"erased": True})
            self.check("privacy_status_audited", self.audited(before, "privacy_status", "allowed"))
            before = self.last_seq()
            code, body = self.call("/audit/access?limit=5&action=erase&result=success&case_id=" + self.case, headers=self.headers)
            doc = json.loads(body)
            self.check("audit_access_filtered", code == 200 and bool(doc.get("entries")) and all(
                e["action"] == "erase" and e["result"] == "success" for e in doc.get("entries", [])))
            self.check("audit_route_chain_valid", doc.get("chain_valid") is True)
            self.check("audit_listing_audited", self.audited(before, "audit_access", "allowed"))

            quota_blocked, requests = False, 0
            for _ in range(12):
                before = self.last_seq()
                code, _ = self.call("/forensics/search?q=" + log_id + "&limit=100", headers=self.headers)
                requests += 1
                if code == 429:
                    quota_blocked = self.audited(before, "forensic_search", "denied", log_id, "export")
                    break
                self.check("quota_request_audited_" + str(requests), code == 200 and self.audited(before, "forensic_search", "allowed", log_id))
            self.check("export_quota_429_and_audit", quota_blocked, f"requests={requests}", critical=True)
            after = self.db.execute("SELECT payload_hash, merkle_root, current_hash, previous_hash FROM custody WHERE batch_id=%s", (batch_id,)).fetchone()
            self.check("custody_unchanged_by_erasure", after == custody[:4])
            self.check("all_archives_unchanged_by_erasure", self.archived_hashes(custody[4]) == archives_before)
            missing_key, chain_valid = asyncio.run(self.shared_verification())
            self.check("storage_cannot_recover_erased_key", missing_key)
            self.check("actual_audit_chain_valid_after_all_decisions", chain_valid)
            code, body = self.call("/metrics")
            audit_gauges = [line for line in body.decode().splitlines() if line.startswith("hk_chain_valid{") and 'chain="audit"' in line]
            self.check("hk_chain_valid_audit_is_1", code == 200 and bool(audit_gauges) and all(float(line.split()[-1]) == 1 for line in audit_gauges))
            rows = self.db.execute("SELECT case_id, reason, details FROM audit_log WHERE case_id=%s", (self.case_pseudo,)).fetchall()
            serialized = json.dumps(rows, default=str)
            self.check("own_audit_contains_no_personal_data_or_approvals", all(
                value not in serialized for value in (self.subject, "203.0.113.101", self.case, *self.approvals.values(), os.environ["HK_JURY_TOKEN"])))

    def finish(self, error=None):
        if error:
            self.report["error"] = error  # nom de classe uniquement, jamais message de connexion
        self.report["finished_at"] = utcnow()
        self.report["duration_seconds"] = round(time.monotonic() - self.started, 3)
        self.report["passed"] = sum(check["ok"] for check in self.report["checks"])
        self.report["failed"] = len(self.report["checks"]) - self.report["passed"]
        self.report["result"] = "PASS" if not error and not self.report["failed"] else "FAIL"
        print("C3_REPORT=" + json.dumps(self.report, ensure_ascii=False), flush=True)
        return 0 if self.report["result"] == "PASS" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--deployment", required=True)
    args = parser.parse_args()
    suite = Suite(args)
    try:
        suite.run()
    except Exception as exc:
        sys.exit(suite.finish(type(exc).__name__))
    sys.exit(suite.finish())

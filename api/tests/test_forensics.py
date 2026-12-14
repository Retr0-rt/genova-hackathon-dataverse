"""Contrôleurs HTTP réels, audit/stockage simulés ; aucune pile OCI utilisée."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jsonschema
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import audit, forensics, hklib, main, storage
from app.access import ExportLimiter, ForensicAccessPolicy

LOG_ID = "11111111-1111-4111-8111-111111111111"
BATCH_ID = "22222222-2222-4222-8222-222222222222"
SUBJECT = "synthetic-person-to-erase"
PERSONAL = {"subject_id": SUBJECT, "src_ip": "203.0.113.10", "dst_ip": "10.0.0.8",
            "actor": "synthetic-user", "free_text": "[REDACTED:token]"}
SCHEMA = json.loads((Path(__file__).resolve().parents[2] / "KIT/contracts/forensic-proof.schema.json").read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())


@dataclass
class Settings:
    hmac_key: str = "synthetic-hmac-key"
    master_key: str = "synthetic-master-key"
    jury_token: str = "synthetic-jury-token"
    approval_a: str = "synthetic-approval-a"
    approval_b: str = "synthetic-approval-b"


def investigator(**extra):
    return {"X-HK-Role": "investigator", "X-HK-Case-ID": "synthetic-case",
            "X-HK-Reason": "Investigate this synthetic security incident", **extra}


def approvals():
    return {"X-HK-Approval-A": Settings.approval_a, "X-HK-Approval-B": Settings.approval_b}


@pytest.fixture
def backend(monkeypatch):
    settings = Settings()
    subject = hklib.pseudonym(settings.hmac_key, SUBJECT)
    key = b"s" * 32
    now = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
    leaves = hklib.merkle_leaves([{"log_id": LOG_ID, **PERSONAL}])
    root = hklib.merkle_root(leaves)
    fields = (BATCH_ID, "a" * 64, root, "2026-12-14T17:00:00Z", "synthetic-generator", 42, 6)
    head = hklib.custody_hash(hklib.GENESIS_HASH, *fields)
    record = {"log_id": LOG_ID, "batch_id": BATCH_ID, "subject_pseudo": subject,
              "leaf_hash": leaves[0].hex(), "leaf_index": 0, "seq": 1,
              "source_module": "synthetic-generator", "received_at": now, "merkle_root": root,
              "signature_valid": True, "integrity_status": "valid",
              "storage": {node: {"status": "ok"} for node in storage.NODES}}
    state = {"erased": False, "destroyed_at": None, "key": key}
    trace, entries = [], []

    async def append(app, **entry):
        trace.append(("audit", entry["action"], entry["result"]))
        entries.append(entry)
        return f"{len(entries):064x}"

    async def lookup(*args):
        trace.append(("lookup",))
        return [record]

    async def subject_state(app, pseudo):
        assert pseudo == subject
        return {"erased": state["erased"], "destroyed_at": state["destroyed_at"]}

    async def data_key(app, master, pseudo):
        assert master == settings.master_key and pseudo == subject
        return state["key"]

    async def destroy(app, pseudo):
        assert pseudo == subject
        trace.append(("destroy",))
        changed = not state["erased"]
        state.update(erased=True, destroyed_at=now.isoformat(), key=None)
        return changed

    patches = {
        "search_forensic_records": AsyncMock(side_effect=lookup),
        "read_custody_chain": AsyncMock(return_value=[(hklib.GENESIS_HASH, head, *fields)]),
        "get_merkle_proof": AsyncMock(return_value={"leaf_hash": leaves[0].hex(), "leaf_index": 0,
                                                   "siblings": [], "merkle_root": root}),
        "get_subject_erasure_state": AsyncMock(side_effect=subject_state),
        "get_subject_data_key": AsyncMock(side_effect=data_key),
        "destroy_subject_key": AsyncMock(side_effect=destroy),
        "get_forensic_archive_entry": AsyncMock(return_value={
            "personal_encrypted": storage.encrypt_personal_blob(key, hklib.canonical_json(PERSONAL)),
        }),
    }
    for name, value in patches.items():
        monkeypatch.setattr(storage, name, value)
    append_mock = AsyncMock(side_effect=append)
    monkeypatch.setattr(audit, "append_audit_entry", append_mock)
    monkeypatch.setattr(audit, "read_access_entries", AsyncMock(return_value=[]))
    monkeypatch.setattr(audit, "verify_chain", AsyncMock(return_value=True))
    monkeypatch.setattr(main.app.state, "settings", settings, raising=False)
    monkeypatch.setattr(main.app.state, "metrics", main.metrics, raising=False)
    monkeypatch.setattr(main.app.state, "forensic_policy", ForensicAccessPolicy(settings), raising=False)
    # Pas de contexte lifespan : ces tests ne démarrent ni pool DB, ni workers réseau.
    client = TestClient(main.app)
    yield SimpleNamespace(client=client, state=state, entries=entries, trace=trace, record=record,
                          subject=subject, append=append_mock, patches=patches, settings=settings)
    client.close()


@pytest.mark.parametrize("missing,cause", [("X-HK-Role", "role"), ("X-HK-Case-ID", "case"), ("X-HK-Reason", "reason")])
def test_missing_headers_are_audited_before_any_storage_read(backend, missing, cause):
    headers = investigator()
    del headers[missing]
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=headers)
    assert response.status_code == 403
    assert backend.entries[-1]["result"] == "denied"
    assert backend.entries[-1]["details"]["cause"] == cause
    backend.patches["search_forensic_records"].assert_not_awaited()


def test_masked_search_respects_exact_schema_and_audits_before_lookup(backend):
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator())
    assert response.status_code == 200
    payload = response.json()
    VALIDATOR.validate(payload)
    for document in payload["results"]:
        VALIDATOR.validate(document)
    assert payload["log"] == {"log_id": LOG_ID, "content": "[MASKED]"}
    assert payload["merkle_proof"]["root"] == backend.record["merkle_root"]
    assert payload["custody"]["chain_valid"] is True
    assert backend.trace[0] == ("audit", "forensic_search", "allowed")
    assert backend.trace[1] == ("lookup",)
    backend.patches["get_subject_data_key"].assert_not_awaited()
    assert PERSONAL["src_ip"] not in response.text


def test_two_approvals_decrypt_real_ciphertext_without_leaking_it_into_audit(backend):
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**approvals()))
    assert response.status_code == 200
    VALIDATOR.validate(response.json())
    assert json.loads(response.json()["log"]["content"]) == PERSONAL
    assert backend.entries[-1]["action"] == "forensic_decrypt"
    serialized = repr(backend.entries)
    for secret in (SUBJECT, PERSONAL["src_ip"], Settings.approval_a, investigator()["X-HK-Reason"], "synthetic-case"):
        assert secret not in serialized


@pytest.mark.parametrize("extra", [
    {"X-HK-Approval-A": Settings.approval_a},
    {"X-HK-Approval-B": Settings.approval_b},
    {"X-HK-Approval-A": Settings.approval_a, "X-HK-Approval-B": "wrong"},
])
def test_one_or_wrong_approval_is_audited_and_cannot_reach_keys(backend, extra):
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**extra))
    assert response.status_code == 403
    assert backend.entries[-1]["details"]["cause"] == "approval"
    backend.patches["get_subject_data_key"].assert_not_awaited()


def test_none_merkle_proof_is_an_audited_503_without_fabricated_evidence(backend):
    backend.patches["get_merkle_proof"].return_value = None
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**approvals()))
    assert response.status_code == 503
    assert response.json() == {"detail": "proof_unavailable"}
    assert backend.entries[-1]["result"] == "denied"
    backend.patches["get_subject_data_key"].assert_not_awaited()


@pytest.mark.parametrize("change", [
    {"merkle_root": "b" * 64}, {"leaf_hash": "c" * 64}, {"leaf_index": 1}, {"siblings": [{"position": "left", "hash": "0" * 64}]},
])
def test_invalid_merkle_proof_never_releases_content(backend, change):
    backend.patches["get_merkle_proof"].return_value.update(change)
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**approvals()))
    assert response.status_code == 409
    assert response.json()["detail"] == "proof_invalid"
    backend.patches["get_forensic_archive_entry"].assert_not_awaited()


def test_invalid_chain_or_signature_is_not_reported_as_valid(backend):
    backend.patches["read_custody_chain"].return_value = []
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator())
    assert response.status_code == 409
    assert response.json()["detail"] == "custody_invalid"


def test_search_without_matches_is_audited_404(backend):
    backend.patches["search_forensic_records"].side_effect = None
    backend.patches["search_forensic_records"].return_value = []
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator())
    assert response.status_code == 404
    assert backend.entries[-1]["details"]["cause"] == "not_found"


@pytest.mark.parametrize("params,status", [
    ({"limit": 101}, 403), ({"page": 11}, 403), ({"page": "invalid"}, 422),
    ({"limit": 1, "page_size": 2}, 422), ({"export": "true"}, 403),
])
def test_invalid_pagination_and_exports_are_audited(backend, params, status):
    response = backend.client.get("/forensics/search", params={"q": LOG_ID, **params}, headers=investigator())
    assert response.status_code == status
    assert backend.entries[-1]["result"] == "denied"
    backend.patches["search_forensic_records"].assert_not_awaited()


def test_batch_pagination_uses_storage_interface(backend):
    response = backend.client.get("/forensics/search", params={"q": BATCH_ID, "page": 2, "page_size": 1}, headers=investigator())
    assert response.status_code == 200
    VALIDATOR.validate(response.json())
    backend.patches["search_forensic_records"].assert_awaited_once_with(main.app, BATCH_ID, "uuid", 1, 1)


def test_forwarded_for_cannot_reset_shared_export_quota(backend):
    main.app.state.forensic_policy = ForensicAccessPolicy(backend.settings, ExportLimiter(records=100))
    first = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**{"X-Forwarded-For": "203.0.113.1"}))
    second = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**{"X-Forwarded-For": "203.0.113.2"}))
    assert first.status_code == 200 and second.status_code == 429
    assert backend.entries[-1]["details"]["cause"] == "export"


def test_audit_failure_prevents_reading_or_disclosing_any_data(backend):
    backend.append.side_effect = RuntimeError("synthetic-backend-secret")
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**approvals()))
    assert response.status_code == 503
    assert "synthetic-backend-secret" not in response.text
    backend.patches["search_forensic_records"].assert_not_awaited()


def test_failure_to_audit_final_disclosure_returns_no_plaintext(backend):
    original = backend.append.side_effect

    async def append(app, **entry):
        if entry["action"] == "forensic_decrypt":
            raise RuntimeError("audit unavailable")
        return await original(app, **entry)

    backend.append.side_effect = append
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**approvals()))
    assert response.status_code == 503
    assert PERSONAL["src_ip"] not in response.text


def test_slow_evidence_lookup_times_out_and_is_audited(backend, monkeypatch):
    async def slow(*args):
        await asyncio.sleep(1)

    backend.patches["search_forensic_records"].side_effect = slow
    monkeypatch.setattr(forensics, "SEARCH_TIMEOUT_SECONDS", 0.01)
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator())
    assert response.status_code == 503
    assert backend.entries[-1]["details"]["cause"] == "search_timeout"


@pytest.mark.parametrize("omitted", ["Authorization", "X-HK-Approval-A", "X-HK-Approval-B"])
def test_erasure_requires_token_and_both_approvals_and_audits_refusal(backend, omitted):
    headers = {"Authorization": "Bearer " + Settings.jury_token, **approvals()}
    del headers[omitted]
    response = backend.client.post("/privacy/erase/" + SUBJECT, headers=headers)
    assert response.status_code == 403
    assert backend.entries[-1]["action"] == "erase"
    assert backend.entries[-1]["result"] == "denied"
    backend.patches["destroy_subject_key"].assert_not_awaited()


def test_erasure_uses_storage_then_remains_unreadable_with_approvals(backend):
    root = backend.record["merkle_root"]
    headers = {"Authorization": "Bearer " + Settings.jury_token, **approvals()}
    response = backend.client.post("/privacy/erase/" + SUBJECT, headers=headers)
    assert response.status_code == 200 and response.json()["erased"] is True
    assert response.json()["proof"]["subject_pseudo"] == backend.subject
    assert SUBJECT not in response.text and SUBJECT not in repr(backend.entries)
    assert backend.trace[0] == ("audit", "erase", "allowed")
    assert backend.trace[1] == ("destroy",)
    backend.patches["destroy_subject_key"].assert_awaited_once_with(main.app, backend.subject)
    search = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**approvals()))
    assert search.status_code == 200
    VALIDATOR.validate(search.json())
    assert search.json()["log"]["content"] == "[ERASED]"
    assert search.json()["custody"]["integrity_status"] == "erased"
    assert search.json()["merkle_proof"]["root"] == root
    backend.patches["get_subject_data_key"].assert_not_awaited()


def test_repeated_erasure_is_idempotent_and_audited(backend):
    headers = {"Authorization": "Bearer " + Settings.jury_token, **approvals()}
    first = backend.client.post("/privacy/erase/" + SUBJECT, headers=headers)
    again = backend.client.post("/privacy/erase/" + SUBJECT, headers=headers)
    assert first.json()["proof"]["changed"] is True
    assert again.status_code == 200 and again.json()["proof"]["changed"] is False
    assert len([entry for entry in backend.entries if entry["result"] == "success"]) == 2


def test_erasure_does_not_destroy_key_if_authorization_audit_fails(backend):
    backend.append.side_effect = RuntimeError("audit unavailable")
    response = backend.client.post("/privacy/erase/" + SUBJECT, headers={"Authorization": "Bearer " + Settings.jury_token, **approvals()})
    assert response.status_code == 503 and backend.state["erased"] is False
    backend.patches["destroy_subject_key"].assert_not_awaited()


def test_failure_after_key_destruction_is_not_reported_as_success_and_can_be_retried(backend):
    original = backend.append.side_effect

    async def append(app, **entry):
        if entry["action"] == "erase" and entry["result"] == "success":
            raise RuntimeError("audit unavailable after destruction")
        return await original(app, **entry)

    backend.append.side_effect = append
    headers = {"Authorization": "Bearer " + Settings.jury_token, **approvals()}
    failed = backend.client.post("/privacy/erase/" + SUBJECT, headers=headers)
    assert failed.status_code == 503 and backend.state["erased"] is True
    backend.append.side_effect = original
    retried = backend.client.post("/privacy/erase/" + SUBJECT, headers=headers)
    assert retried.status_code == 200 and retried.json()["proof"]["changed"] is False


def test_missing_active_key_is_not_falsely_reported_as_erasure(backend):
    backend.state["key"] = None
    response = backend.client.get("/forensics/search", params={"q": LOG_ID}, headers=investigator(**approvals()))
    assert response.status_code == 503 and response.json()["detail"] == "key_unavailable"


def test_privacy_status_only_exposes_boolean_and_is_audited(backend):
    response = backend.client.get("/privacy/status/" + SUBJECT)
    assert response.status_code == 200 and response.json() == {"erased": False}
    assert backend.entries[-1]["action"] == "privacy_status"
    backend.state.update(erased=True, destroyed_at="2026-12-14T17:00:00+00:00")
    response = backend.client.get("/privacy/status/" + SUBJECT)
    assert response.json() == {"erased": True}
    backend.patches["get_subject_data_key"].assert_not_awaited()


def test_audit_access_requires_investigator_and_audits_refusal(backend):
    response = backend.client.get("/audit/access")
    assert response.status_code == 403
    audit.read_access_entries.assert_not_awaited()
    assert backend.entries[-1]["action"] == "audit_access"


def test_audit_access_filters_and_paginates_without_raw_case_id(backend):
    response = backend.client.get("/audit/access", params={"page": 2, "limit": 10, "action": "erase", "result": "success", "case_id": "synthetic-case"},
                                  headers={"X-HK-Role": "investigator"})
    assert response.status_code == 200
    assert response.json()["chain_valid"] is True
    audit.read_access_entries.assert_awaited_once_with(
        main.app, limit=10, offset=10, action="erase", result="success",
        case_id=hklib.pseudonym(Settings.hmac_key, "case|synthetic-case"),
    )
    assert backend.entries[0]["action"] == "audit_access"


def test_broken_audit_chain_is_exposed_as_broken(backend):
    audit.verify_chain.return_value = False
    response = backend.client.get("/audit/access", headers={"X-HK-Role": "investigator"})
    assert response.status_code == 200 and response.json()["chain_valid"] is False


@pytest.mark.parametrize("params,status", [({"limit": 101}, 403), ({"action": "'; DROP TABLE audit_log"}, 422), ({"result": "anything"}, 422)])
def test_audit_filters_and_export_limits_cannot_be_bypassed(backend, params, status):
    response = backend.client.get("/audit/access", params=params, headers={"X-HK-Role": "investigator"})
    assert response.status_code == status
    audit.read_access_entries.assert_not_awaited()

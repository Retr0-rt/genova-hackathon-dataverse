"""Partie 5 : scénarios d'abus, sans dépendance au futur stockage de daibbar."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.access import AccessDenied, AccessNotConfigured, ExportLimiter, ForensicAccessPolicy
from app.hklib import pseudonym


@dataclass
class Settings:
    hmac_key: str = "synthetic-test-hmac"
    jury_token: str = "synthetic-test-jury"
    approval_a: str = "synthetic-test-approval-a"
    approval_b: str = "synthetic-test-approval-b"


QUERY = "11111111-1111-4111-8111-111111111111"
PEER = "203.0.113.10"


def headers(**changes):
    values = {
        "X-HK-Role": "investigator",
        "X-HK-Case-ID": "synthetic-case-42",
        "X-HK-Reason": "Investigate the synthetic security incident",
    }
    values.update(changes)
    return values


@pytest.fixture
def policy():
    return ForensicAccessPolicy(Settings())


@pytest.mark.parametrize("missing,cause", [
    ("X-HK-Role", "role"), ("X-HK-Case-ID", "case"), ("X-HK-Reason", "reason"),
])
def test_each_required_header_is_enforced(policy, missing, cause):
    values = headers()
    del values[missing]
    with pytest.raises(AccessDenied) as refusal:
        policy.authorize_search(values, PEER, QUERY)
    assert (refusal.value.status_code, refusal.value.cause) == (403, cause)


@pytest.mark.parametrize("reason", ["x" * 19, "x" * 301, " " * 30])
def test_invalid_justification_is_denied(policy, reason):
    with pytest.raises(AccessDenied, match="request denied"):
        policy.authorize_search(headers(**{"X-HK-Reason": reason}), PEER, QUERY)


@pytest.mark.parametrize("length", [20, 300])
def test_justification_boundaries_and_case_insensitive_headers(policy, length):
    values = {key.lower(): value for key, value in headers().items()}
    values["x-hk-reason"] = "x" * length
    access = policy.authorize_search(values, PEER, QUERY)
    assert access.decrypt is False


@pytest.mark.parametrize("provided", [
    {"X-HK-Approval-A": Settings.approval_a},
    {"X-HK-Approval-B": Settings.approval_b},
    {"X-HK-Approval-A": Settings.approval_a, "X-HK-Approval-B": "wrong"},
    {"X-HK-Approval-A": "", "X-HK-Approval-B": ""},
    {"X-HK-Approval-A": "秘密", "X-HK-Approval-B": Settings.approval_b},
])
def test_partial_invalid_or_empty_approvals_never_allow_decryption(policy, provided):
    with pytest.raises(AccessDenied) as refusal:
        policy.authorize_search(headers(**provided), PEER, QUERY)
    assert refusal.value.cause == "approval"


def test_both_approvals_allow_decryption_but_do_not_replace_investigator(policy):
    values = headers(**{
        "X-HK-Approval-A": Settings.approval_a,
        "X-HK-Approval-B": Settings.approval_b,
    })
    assert policy.authorize_search(values, PEER, QUERY).decrypt is True
    values["X-HK-Role"] = "viewer"
    with pytest.raises(AccessDenied) as refusal:
        policy.authorize_search(values, PEER, QUERY)
    assert refusal.value.cause == "role"


def test_audit_metadata_never_echoes_sensitive_freeform_headers(policy):
    values = headers(**{
        "X-HK-Case-ID": "patient-synthetic@example.test",
        "X-HK-Reason": "Token Bearer synthetic-secret should not be recorded",
    })
    access = policy.authorize_search(values, PEER, QUERY)
    serialized = repr(access.audit_detail)
    for sensitive in (PEER, QUERY, values["X-HK-Case-ID"], values["X-HK-Reason"]):
        assert sensitive not in serialized
    assert access.audit_detail["client_pseudo"] == pseudonym(Settings.hmac_key, "client|" + PEER)


@pytest.mark.parametrize("query,kind", [
    (QUERY, "uuid"), ("A" * 16, "pseudonym"), ("B" * 64, "hash"),
])
def test_supported_search_identifiers(policy, query, kind):
    access = policy.authorize_search(headers(), PEER, query)
    assert access.query == query.lower()
    assert access.query_kind == kind


@pytest.mark.parametrize("query", ["", "*", "%", "203.0.113.10", "' OR 1=1 --"])
def test_raw_ips_wildcards_and_arbitrary_searches_are_rejected(policy, query):
    with pytest.raises(AccessDenied) as refusal:
        policy.authorize_search(headers(), PEER, query)
    assert refusal.value.status_code == 422


@pytest.mark.parametrize("page,limit,status", [
    (0, 100, 422), (1, 0, 422), (True, 100, 422),
    (1, 101, 403), (11, 100, 403), (1001, 1, 403),
])
def test_export_cannot_bypass_limits_with_pagination(policy, page, limit, status):
    with pytest.raises(AccessDenied) as refusal:
        policy.authorize_search(headers(), PEER, QUERY, page=page, limit=limit)
    assert refusal.value.status_code == status


def test_export_quota_survives_query_case_and_approval_changes(policy):
    for index in range(10):
        policy.authorize_search(
            headers(**{"X-HK-Case-ID": str(index)}), PEER, f"{index:016x}", limit=100
        )
    with pytest.raises(AccessDenied) as refusal:
        policy.authorize_search(headers(**{
            "X-HK-Approval-A": Settings.approval_a,
            "X-HK-Approval-B": Settings.approval_b,
        }), PEER, QUERY, limit=1)
    assert (refusal.value.cause, refusal.value.status_code) == ("export", 429)
    assert policy.authorize_search(headers(), "203.0.113.11", QUERY, limit=1).limit == 1


def test_failed_authentication_does_not_consume_export_budget():
    policy = ForensicAccessPolicy(Settings(), ExportLimiter(records=100))
    for _ in range(20):
        with pytest.raises(AccessDenied):
            policy.authorize_search({}, PEER, QUERY)
    assert policy.authorize_search(headers(), PEER, QUERY).limit == 100


def test_export_window_expires_each_reservation_independently():
    now = [0.0]
    policy = ForensicAccessPolicy(Settings(), ExportLimiter(records=150, clock=lambda: now[0]))
    policy.authorize_search(headers(), PEER, QUERY, limit=100)
    now[0] = 30
    policy.authorize_search(headers(), PEER, QUERY, limit=50)
    now[0] = 59.999
    with pytest.raises(AccessDenied):
        policy.authorize_search(headers(), PEER, QUERY, limit=1)
    now[0] = 60
    policy.authorize_search(headers(), PEER, QUERY, limit=100)
    with pytest.raises(AccessDenied):
        policy.authorize_search(headers(), PEER, QUERY, limit=1)


def test_parallel_searches_cannot_overspend_budget():
    policy = ForensicAccessPolicy(Settings(), ExportLimiter(records=100))

    def attempt(_):
        try:
            policy.authorize_search(headers(), PEER, QUERY, limit=10)
            return True
        except AccessDenied:
            return False

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(attempt, range(100)))
    assert sum(results) == 10


def test_full_client_table_denies_new_clients_without_resetting_existing_budget():
    now = [0.0]
    policy = ForensicAccessPolicy(Settings(), ExportLimiter(max_clients=1, clock=lambda: now[0]))
    policy.authorize_search(headers(), PEER, QUERY)
    with pytest.raises(AccessDenied) as refusal:
        policy.authorize_search(headers(), "203.0.113.11", QUERY)
    assert refusal.value.status_code == 429
    policy.authorize_search(headers(), PEER, QUERY)
    now[0] = 60
    policy.authorize_search(headers(), "203.0.113.11", QUERY)


@pytest.mark.parametrize("changes", [
    {"Authorization": "Bearer wrong"},
    {"Authorization": "Bearer 秘密"},
    {"X-HK-Approval-A": "wrong"},
    {"X-HK-Approval-B": "wrong"},
])
def test_erasure_requires_token_and_each_independent_approval(policy, changes):
    values = {
        "Authorization": "Bearer " + Settings.jury_token,
        "X-HK-Approval-A": Settings.approval_a,
        "X-HK-Approval-B": Settings.approval_b,
    }
    values.update(changes)
    with pytest.raises(AccessDenied):
        policy.authorize_erasure(values)


def test_erasure_can_be_authorized_without_an_investigator_role(policy):
    policy.authorize_erasure({
        "Authorization": "Bearer " + Settings.jury_token,
        "X-HK-Approval-A": Settings.approval_a,
        "X-HK-Approval-B": Settings.approval_b,
    })


def test_empty_configuration_never_matches_empty_approvals_or_token():
    policy = ForensicAccessPolicy(Settings(jury_token="", approval_a="", approval_b=""))
    with pytest.raises(AccessNotConfigured):
        policy.authorize_erasure({"Authorization": "Bearer "})
    with pytest.raises(AccessNotConfigured):
        policy.authorize_search(headers(**{
            "X-HK-Approval-A": "", "X-HK-Approval-B": "",
        }), PEER, QUERY)
    with pytest.raises(AccessNotConfigured):
        ForensicAccessPolicy(Settings(hmac_key=""))


def test_audit_listing_requires_role_but_not_search_justification(policy):
    policy.authorize_audit({"X-HK-Role": "investigator"})
    with pytest.raises(AccessDenied):
        policy.authorize_audit({"X-HK-Role": "viewer"})

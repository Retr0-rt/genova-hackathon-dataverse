"""Partie 4 — fonctions pures du vérificateur (aucune base ni MinIO nécessaire)."""

from app import hklib
from app.integrity import needs_deep_read, verify_custody_rows

OK = {"key": "batches/x.json", "sha256": "a" * 64, "status": "ok", "etag": "e1", "version_id": "v1"}


def test_unchanged_object_is_not_reread():
    assert needs_deep_read(OK, "e1") is False
    assert needs_deep_read(OK, '"e1"') is False  # ETag entre guillemets selon le client


def test_changed_or_missing_object_is_reread():
    assert needs_deep_read(OK, "e2") is True      # objet réécrit dans N1
    assert needs_deep_read(OK, None) is True      # objet supprimé de N1


def test_pending_or_unknown_entry_is_left_to_catch_up():
    assert needs_deep_read({**OK, "status": "pending"}, None) is False
    assert needs_deep_read(None, None) is False


def test_entry_without_recorded_etag_is_reread():
    assert needs_deep_read({k: v for k, v in OK.items() if k != "etag"}, "e1") is True


def _chain(n: int) -> list[tuple]:
    rows, prev = [], hklib.GENESIS_HASH
    for i in range(n):
        fields = (f"00000000-0000-0000-0000-00000000000{i}", f"{i:064x}", f"{i + 100:064x}",
                  "2026-12-14T16:00:00Z", "gateway-01", 1000 + i, 6)
        current = hklib.custody_hash(prev, *fields)
        rows.append((prev, current, *fields))
        prev = current
    return rows


def test_intact_chain_is_valid():
    rows = _chain(5)
    assert verify_custody_rows(rows, hklib.GENESIS_HASH) == (True, rows[-1][1])


def test_incremental_check_continues_from_head():
    rows = _chain(6)
    ok, head = verify_custody_rows(rows[:3], hklib.GENESIS_HASH)
    assert ok
    assert verify_custody_rows(rows[3:], head) == (True, rows[-1][1])


def test_tampered_link_is_detected():
    rows = _chain(4)
    tampered = list(rows[2])
    tampered[4] = "f" * 64  # racine Merkle modifiée en base
    rows[2] = tuple(tampered)
    assert verify_custody_rows(rows, hklib.GENESIS_HASH)[0] is False


def test_branch_is_detected():
    rows = _chain(3)
    forked = list(rows[2])
    forked[0] = rows[0][1]  # deux lots qui pointent vers le même parent
    rows[2] = tuple(forked)
    assert verify_custody_rows(rows, hklib.GENESIS_HASH)[0] is False

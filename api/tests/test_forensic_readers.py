"""Lectures réelles de storage/audit, avec connexion et octets d'archives simulés."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import audit, hklib, storage


def database(rows=(), row=None):
    cursor = SimpleNamespace(fetchall=AsyncMock(return_value=list(rows)), fetchone=AsyncMock(return_value=row))
    conn = SimpleNamespace(execute=AsyncMock(return_value=cursor))

    @asynccontextmanager
    async def connection():
        yield conn

    return SimpleNamespace(state=SimpleNamespace(db=SimpleNamespace(connection=connection))), conn


@pytest.mark.parametrize("kind", ["uuid", "pseudonym", "hash"])
def test_search_values_are_bound_and_never_interpolated_into_sql(kind):
    app, conn = database()
    query = "synthetic'; DROP TABLE events; --"
    assert asyncio.run(storage.search_forensic_records(app, query, kind, 10, 20)) == []
    sql, values = conn.execute.call_args.args
    assert query not in sql
    assert values[-2:] == (10, 20)
    assert query in values
    assert "wrapped_key" not in sql and "content_masked" not in sql


@pytest.mark.parametrize("limit,offset", [(101, 0), (1, -1), (100, 950)])
def test_reader_cannot_be_used_to_bypass_pagination(limit, offset):
    app, conn = database()
    with pytest.raises(ValueError):
        asyncio.run(storage.search_forensic_records(app, "x", "hash", limit, offset))
    with pytest.raises(ValueError):
        asyncio.run(audit.read_access_entries(app, limit=limit, offset=offset))
    conn.execute.assert_not_awaited()


def test_subject_unknown_and_active_have_same_public_state():
    unknown, _ = database(row=None)
    active, conn = database(row=(None,))
    assert asyncio.run(storage.get_subject_erasure_state(unknown, "a" * 16)) == asyncio.run(
        storage.get_subject_erasure_state(active, "a" * 16)
    ) == {"erased": False, "destroyed_at": None}
    assert "wrapped_key" not in conn.execute.call_args.args[0]


def test_erasure_status_reads_timestamp_without_reading_key_material():
    at = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
    app, conn = database(row=(at,))
    assert asyncio.run(storage.get_subject_erasure_state(app, "a" * 16)) == {
        "erased": True, "destroyed_at": at.isoformat(),
    }
    assert conn.execute.call_args.args[1] == ("a" * 16,)


def archive_fixture():
    events = [{"log_id": str(index), "subject_pseudo": "a" * 16, "personal_encrypted": "ciphertext-only"}
              for index in (1, 2)]
    data = hklib.canonical_json({"batch_id": "batch-1", "logs": events})
    record = {"batch_id": "batch-1", "log_id": "1", "subject_pseudo": "a" * 16,
              "storage": {node: {"status": "ok", "key": "batches/batch-1.json",
                                 "version_id": node + "-version", "sha256": hklib.sha256_hex(data)}
                          for node in ("n2", "n3")}}
    return data, record


def test_corrupt_archive_falls_back_to_another_verified_copy(monkeypatch):
    data, record = archive_fixture()

    async def read(app, node, key, version):
        assert version == node + "-version"
        return b"corrupt" if node == "n2" else data

    mock = AsyncMock(side_effect=read)
    monkeypatch.setattr(storage, "get_object", mock)
    event = asyncio.run(storage.get_forensic_archive_entry(object(), record))
    assert event["personal_encrypted"] == "ciphertext-only"
    assert [call.args[1] for call in mock.await_args_list] == ["n2", "n3"]


def test_no_verified_archive_never_returns_corrupt_content(monkeypatch):
    _, record = archive_fixture()
    monkeypatch.setattr(storage, "get_object", AsyncMock(return_value=b"unverified"))
    with pytest.raises(storage.StorageUnavailableError):
        asyncio.run(storage.get_forensic_archive_entry(object(), record))


def test_archive_cache_is_per_request_and_contains_only_encrypted_records(monkeypatch):
    data, record = archive_fixture()
    mock = AsyncMock(return_value=data)
    monkeypatch.setattr(storage, "get_object", mock)
    cache = {}
    first = asyncio.run(storage.get_forensic_archive_entry(object(), record, cache=cache))
    second = asyncio.run(storage.get_forensic_archive_entry(object(), {**record, "log_id": "2"}, cache=cache))
    assert first["log_id"] == "1" and second["log_id"] == "2"
    assert mock.await_count == 1
    assert "personal_encrypted" in repr(cache) and "wrapped_key" not in repr(cache)


def test_audit_filters_are_parameterized_and_dates_serialized():
    at = datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)
    rows = [(1, at, "erase", "jury", "case-hmac", "reason-hmac", "success", {}, "0" * 64, "1" * 64)]
    app, conn = database(rows=rows)
    action = "synthetic'; DROP TABLE audit_log; --"
    entries = asyncio.run(audit.read_access_entries(app, limit=10, offset=20, action=action, result="success", case_id="a" * 16))
    sql, values = conn.execute.call_args.args
    assert action not in sql and values == (action, "success", "a" * 16, 10, 20)
    assert entries[0]["at"] == at.isoformat()

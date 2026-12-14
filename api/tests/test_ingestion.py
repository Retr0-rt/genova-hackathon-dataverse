"""Contrats du KIT, horloge des fixtures et stockage simulé."""
import asyncio
import json
import sys
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import hklib, ingestion

CORPUS = Path(__file__).resolve().parents[2] / "KIT" / "sample-corpus"


def read(name):
    return json.loads((CORPUS / name).read_bytes())


class DuplicateBatchError(Exception):
    pass


class IngestionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.batch = read("01-normal-batch.json")
        self.settings = SimpleNamespace(
            generator_key_fingerprint=hklib.key_fingerprint(self.batch["public_key"]),
            hmac_key="test-hmac")
        self.app = SimpleNamespace(state=SimpleNamespace(
            settings=self.settings, db=self, pow_window=ingestion.Window()))
        self.storage = SimpleNamespace(store_batch=self.store, DuplicateBatchError=DuplicateBatchError)
        self.metrics = Mock()
        self.accepted = set()
        self.rejections = []
        self.now = datetime(2026, 1, 15, 10, tzinfo=timezone.utc)

    @asynccontextmanager
    async def connection(self):
        yield self

    async def execute(self, sql, params):
        if sql.startswith("INSERT INTO rejections"):
            self.rejections.append(params)
            return
        self.assertTrue(sql.startswith("SELECT 1 FROM custody"))

        async def fetchone():
            return (1,) if params[0] in self.accepted else None

        return SimpleNamespace(fetchone=fetchone)

    async def store(self, app, batch, bits):
        self.assertEqual(batch["key_fingerprint"], self.settings.generator_key_fingerprint)
        await asyncio.sleep(0)
        if batch["batch_id"] in self.accepted:
            raise DuplicateBatchError
        self.accepted.add(batch["batch_id"])
        return {"batch_id": batch["batch_id"]}

    async def send(self, batch):
        raw = batch if isinstance(batch, bytes) else json.dumps(batch).encode()
        return await ingestion.ingest(self.app, raw, "192.0.2.1", self.metrics, self.storage)

    def clock(self):
        clock = Mock(wraps=datetime)
        clock.now.return_value = self.now
        return patch.object(ingestion, "datetime", clock)

    async def test_corpus(self):
        with self.clock():
            for case in read("manifest.json")["cases"]:
                with self.subTest(file=case["file"]):
                    batch = read(case["file"])
                    before = len(self.rejections)
                    status, _ = await self.send(batch)
                    self.assertEqual(status, case.get("expected_http", 202))
                    self.assertEqual(len(self.rejections), before + int(status != 202))
                    if status != 202:
                        sender = hklib.pseudonym("test-hmac", batch["source_module"] + "|192.0.2.1")
                        self.assertEqual(self.rejections[-1][1], sender)
        self.assertEqual(len(self.accepted), 4)

    async def test_simultaneous_duplicates(self):
        with self.clock():
            replies = await asyncio.gather(self.send(self.batch), self.send(self.batch))
        self.assertEqual(sorted(code for code, _ in replies), [202, 409])
        self.assertEqual(len(self.rejections), 1)
        self.assertEqual(self.rejections[0][2:], ("replay", 409))

    async def test_generated_batch(self):
        sys.path.insert(0, str(CORPUS.parent / "generator-dev"))
        try:
            from hk2026_generator import generate_batch
        finally:
            sys.path.pop(0)
        batch = generate_batch(seed=104, count=500, scenario="mixed",
                               created_at=datetime.now(timezone.utc), difficulty=8,
                               private_key=ec.generate_private_key(ec.SECP256R1()))
        self.assertEqual(await self.send(batch), (403, {"detail": "key"}))
        self.settings.generator_key_fingerprint = hklib.key_fingerprint(batch["public_key"])
        self.assertEqual((await self.send(batch))[0], 202)
        self.assertEqual((await self.send(batch))[0], 409)

    async def test_unavailable_storage(self):
        class StorageUnavailableError(Exception):
            pass

        self.storage.StorageUnavailableError = StorageUnavailableError
        self.storage.store_batch = AsyncMock(side_effect=StorageUnavailableError)
        with self.clock():
            self.assertEqual((await self.send(self.batch))[0], 503)
        self.storage = None
        with self.clock():
            self.assertEqual((await self.send(self.batch))[0], 503)
        self.assertFalse(self.accepted)

    async def test_difficulty_ignores_client(self):
        batch = dict(self.batch, pow_difficulty=6)
        batch["pow_nonce"] = next(n for n in range(5000) if hklib.leading_zero_bits(
            hklib.pow_digest(batch["pow_challenge"], batch["payload_hash"], n)) == 6)
        self.app.state.pow_window.count(20000)
        with self.clock():
            self.assertEqual(await self.send(batch), (429, {"detail": "pow"}))

    async def test_first_failure_and_bad_input(self):
        for invalid in (b"{", None, [], dict(self.batch, logs=[]),
                        dict(self.batch, pow_nonce=True), dict(self.batch, key_fingerprint="x"),
                        dict(self.batch, logs=[dict(self.batch["logs"][0], status=False)])):
            self.assertEqual(await self.send(invalid), (422, {"detail": "structure"}))
        self.assertIsNone(self.rejections[0][0])
        self.settings.generator_key_fingerprint = "0" * 64
        self.assertEqual(await self.send(self.batch), (403, {"detail": "key"}))
        self.batch["logs"][0]["action"] += "!"
        self.assertEqual(await self.send(self.batch), (422, {"detail": "hash"}))
        self.assertFalse(self.accepted)

    async def test_freshness(self):
        for minute in ("09:55", "10:05", "10:02", "09:58"):
            batch = dict(self.batch, created_at=f"2026-01-15T{minute}:00Z")
            with self.clock():
                self.assertEqual(await self.send(batch), (422, {"detail": "clock"}))

    def test_sliding_window(self):
        clock = Mock(return_value=0.9)
        window = ingestion.Window(clock)
        self.assertEqual(window.difficulty(20_000), 6)
        clock.return_value = 1.1
        self.assertEqual(window.difficulty(1), 8)
        clock.return_value = 1.91
        self.assertEqual(window.difficulty(), 6)
        self.assertEqual(window.count(), 1)
        clock.return_value = 2.11
        self.assertEqual(window.count(), 0)

"""Contrôles du lot avant toute écriture métier (un processus Uvicorn)."""
import json
import re
import time
from collections import deque
from datetime import datetime, timezone

from . import hklib


class Window:
    """Fenêtre monotone commune aux requêtes de la boucle asyncio, sans await."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.samples = deque()
        self.total = 0

    def count(self, size=0):
        now = self.clock()
        while self.samples and self.samples[0][0] <= now - 1:
            self.total -= self.samples.popleft()[1]
        if size:
            self.samples.append((now, size))
            self.total += size
        return self.total

    def difficulty(self, size=0):
        return 8 if self.count(size) > 20_000 else 6


UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
                  r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}")
HASH = re.compile(r"[0-9a-f]{64}")
LIMITS = {"source_node": (1, 64), "src_ip": (2, 45), "dst_ip": (2, 45),
          "subject_id": (1, 128), "actor": (1, 128), "action": (1, 512), "free_text": (0, 4096)}
EVENT = LIMITS.keys() | {"log_id", "timestamp", "source_type", "status", "event_type"}
BATCH = {"batch_id", "created_at", "source_module", "public_key", "payload_hash",
         "signature", "pow_challenge", "pow_nonce", "pow_difficulty", "logs"}
CODES = {"structure": 422, "pow": 429, "hash": 422, "key": 403,
         "signature": 403, "clock": 422, "replay": 409}


def timestamp(value):
    if isinstance(value, str) and DATE.fullmatch(value):
        try:
            return datetime.fromisoformat(value.replace("z", "Z"))
        except ValueError:
            pass
    return None


def text(value, low, high):
    return isinstance(value, str) and low <= len(value) <= high and "\x00" not in value and (
        value.isascii() or not re.search(r"[\ud800-\udfff]", value))


def valid_event(e):
    return (isinstance(e, dict) and e.keys() == EVENT
            and text(e["log_id"], 36, 36) and UUID.fullmatch(e["log_id"])
            and timestamp(e["timestamp"]) is not None
            and e["source_type"] in ("http", "ssh", "db")
            and e["event_type"] in ("normal", "ddos", "brute_force", "sqli", "secret_leak")
            and type(e["status"]) is int and 0 <= e["status"] <= 599
            and all(text(e[k], *limits) for k, limits in LIMITS.items()))


def valid_batch(b):
    return (isinstance(b, dict) and b.keys() == BATCH
            and isinstance(b["logs"], list) and 1 <= len(b["logs"]) <= 500
            and text(b["batch_id"], 36, 36) and UUID.fullmatch(b["batch_id"])
            and timestamp(b["created_at"]) is not None
            and text(b["source_module"], 1, 64)
            and text(b["public_key"], 80, 1024) and BASE64.fullmatch(b["public_key"])
            and text(b["signature"], 80, 256) and BASE64.fullmatch(b["signature"])
            and text(b["payload_hash"], 64, 64) and HASH.fullmatch(b["payload_hash"])
            and text(b["pow_challenge"], 8, 128)
            and type(b["pow_nonce"]) is int and 0 <= b["pow_nonce"] < 2**63
            and type(b["pow_difficulty"]) is int and b["pow_difficulty"] in (6, 8)
            and all(map(valid_event, b["logs"])))


def validate(batch, bits, fingerprint, now, metrics):
    if not valid_batch(batch):
        return "structure"
    if not hklib.pow_ok(batch["pow_challenge"], batch["payload_hash"], batch["pow_nonce"], bits):
        metrics.pow_validations.labels(result="rejected").inc()
        return "pow"
    metrics.pow_validations.labels(result="accepted").inc()
    if hklib.payload_hash(batch["logs"]) != batch["payload_hash"]:
        return "hash"
    try:
        if hklib.key_fingerprint(batch["public_key"]) != fingerprint:
            return "key"
        key = hklib.load_public_key(batch["public_key"])
    except ValueError:
        return "key"
    if not hklib.verify_signature(key, batch["logs"], batch["signature"]):
        return "signature"
    if abs((now - timestamp(batch["created_at"])).total_seconds()) >= 120:
        return "clock"
    return None


async def ingest(app, raw, ip, metrics, storage):
    start = time.perf_counter()
    settings = app.state.settings
    try:
        batch = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        batch = None
    envelope = batch if isinstance(batch, dict) else {}
    logs = envelope.get("logs")
    size = len(logs) if isinstance(logs, list) else 0
    metrics.logs_received.inc(size)
    bits = app.state.pow_window.difficulty(size)
    fingerprint = settings.generator_key_fingerprint
    cause = validate(batch, bits, fingerprint, datetime.now(timezone.utc), metrics)
    if not cause:
        async with app.state.db.connection() as conn:
            cursor = await conn.execute("SELECT 1 FROM custody WHERE batch_id = %s", (batch["batch_id"],))
            if await cursor.fetchone():
                cause = "replay"
    if not cause:
        if storage is None:
            return 503, {"detail": "storage unavailable"}
        try:
            # Le client ne peut pas injecter cette empreinte dans l'enveloppe.
            result = await storage.store_batch(app, dict(batch, key_fingerprint=fingerprint), bits)
        except storage.DuplicateBatchError:
            cause = "replay"
        except storage.StorageUnavailableError:
            return 503, {"detail": "storage unavailable"}
        else:
            metrics.ingestion_seconds.observe(time.perf_counter() - start)
            metrics.logs_accepted.inc(size)
            metrics.batches.labels(result="accepted").inc()
            return 202, result

    batch_id = envelope.get("batch_id")
    if not isinstance(batch_id, str) or not UUID.fullmatch(batch_id):
        batch_id = None
    source = envelope.get("source_module")
    if not text(source, 1, 64):
        source = ""
    sender = hklib.pseudonym(settings.hmac_key, f"{source}|{ip}")
    async with app.state.db.connection() as conn:
        await conn.execute(
            "INSERT INTO rejections (batch_id, sender_pseudo, cause, http_code) VALUES (%s,%s,%s,%s)",
            (batch_id, sender, cause, CODES[cause]))
    metrics.rejections.labels(cause=cause).inc()
    metrics.batches.labels(result="rejected").inc()
    return CODES[cause], {"detail": cause}

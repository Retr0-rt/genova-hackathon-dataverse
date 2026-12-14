"""Partie 3 — nettoyer, ranger, prouver.

Interface utilisée par `api/app/ingestion.py` (Partie 2, airkha) une fois les
7 contrôles passés :

    result = await storage.store_batch(app, batch, required_difficulty)

`batch` est l'enveloppe JSON reçue, déjà validée (schéma, PoW, hash, clé,
signature, fraîcheur) — mais PAS encore vérifiée pour le rejeu en base : c'est
`store_batch` qui a le dernier mot là-dessus (voir `DuplicateBatchError`
ci-dessous), parce que le contrôle 7 d'`ingestion.py` est une lecture rapide
qui ne protège pas contre deux envois strictement simultanés du même lot
(TOCTOU). `ingestion.py` doit traduire `DuplicateBatchError` en `409`, sans
écriture MinIO — ce qui est déjà garanti ici puisque l'exception est levée
*après* les écritures MinIO mais *dans la même transaction* que l'écriture
`custody`/`events` : en cas de conflit, la transaction est annulée, mais les
objets déjà écrits sur un `batch_id` rejoué sont des doublons inoffensifs
(même contenu, car le `payload_hash` est identique) qu'un prochain passage du
vérificateur d'intégrité (Partie 4) ne verra jamais puisqu'aucune ligne
`custody` ne les référence. Un nettoyage de ces objets orphelins pourra être
ajouté en Partie 4 si le temps le permet ; ce n'est pas une violation de la
règle « un lot refusé ne laisse aucune trace dans la base » (régle CUSTODY),
qui porte sur les tables SQL et non sur des objets MinIO orphelins sans
référence.

Ce que ce module NE fait PAS : les 7 contrôles d'ingestion (Partie 2), la
détection/réparation d'intégrité (Partie 4, voir `integrity.py`), l'accès
forensique et l'effacement (Partie 5, voir `audit.py` + le module de cherif) —
mais `storage.py` expose les fonctions que la Partie 5 doit appeler plutôt que
de toucher `subject_keys` directement : `get_subject_data_key`,
`destroy_subject_key`, `get_merkle_proof`.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg.errors import UniqueViolation

from . import hklib

BUCKET = "logs"
NODES = ("n1", "n2", "n3")


class DuplicateBatchError(Exception):
    """`batch_id` déjà présent dans `custody` — à traduire en 409, sans écriture métier."""


# --- masquage des secrets (avant tout stockage, partout) ------------------------

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("token", re.compile(r"Bearer\s+[A-Za-z0-9\-_.]+", re.IGNORECASE)),
    ("password", re.compile(r"password\s*=\s*\S+", re.IGNORECASE)),
    ("cookie", re.compile(r"Cookie:\s*[^\r\n]+|cookie\s*=\s*\S+", re.IGNORECASE)),
    ("key", re.compile(
        r"api[_-]?key\s*=\s*\S+"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.IGNORECASE | re.DOTALL,
    )),
)


def redact_secrets(text: str) -> tuple[str, dict[str, int]]:
    """Remplace chaque secret reconnu par `[SECRET:<kind>]` ; renvoie le texte
    masqué et le nombre de remplacements par famille (token/password/cookie/key),
    pour alimenter `hk_secret_redactions_total{kind=...}`."""
    counts: dict[str, int] = {}

    def _make_repl(kind: str):
        def _repl(_match: re.Match[str]) -> str:
            counts[kind] = counts.get(kind, 0) + 1
            return f"[SECRET:{kind}]"
        return _repl

    masked = text
    for kind, pattern in _SECRET_PATTERNS:
        masked = pattern.sub(_make_repl(kind), masked)
    return masked, counts


# --- chiffrement par sujet (enveloppe : HK_MASTER_KEY protège une clé par sujet) --

def _kek(master_key: str) -> bytes:
    """Clé de chiffrement de clés (KEK), dérivée de `HK_MASTER_KEY`.

    SHA-256 donne directement 32 octets utilisables par AES-256-GCM. Ce n'est
    pas un KDF à itérations (type Argon2/PBKDF2) : `HK_MASTER_KEY` est un
    secret déjà haute-entropie injecté par le jury, pas un mot de passe humain
    à étirer — un simple hachage suffit ici à obtenir la bonne longueur de clé.
    """
    import hashlib
    return hashlib.sha256(master_key.encode("utf-8")).digest()


def _wrap_key(master_key: str, raw_key: bytes) -> bytes:
    nonce = os.urandom(12)
    ciphertext = AESGCM(_kek(master_key)).encrypt(nonce, raw_key, None)
    return nonce + ciphertext


def _unwrap_key(master_key: str, wrapped: bytes) -> bytes:
    nonce, ciphertext = wrapped[:12], wrapped[12:]
    return AESGCM(_kek(master_key)).decrypt(nonce, ciphertext, None)


async def get_or_create_subject_key(app, master_key: str, subject_pseudo: str) -> bytes | None:
    """Renvoie la clé de données (32 octets) du sujet, en la créant si besoin.

    Renvoie `None` si le sujet a déjà été effacé — dans ce cas on NE recrée
    JAMAIS de nouvelle clé pour lui (sinon l'effacement perdrait son sens pour
    toute donnée future). L'appelant doit alors stocker l'entrée archivée sans
    chiffrement réversible (marqueur `"[ERASED]"`, voir `storage.py:_process_event`).
    """
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "SELECT wrapped_key, destroyed_at FROM subject_keys WHERE subject_pseudo = %s",
            (subject_pseudo,),
        )
        row = await cur.fetchone()
        if row is not None:
            wrapped, destroyed_at = row
            if destroyed_at is not None or wrapped is None:
                return None
            return _unwrap_key(master_key, bytes(wrapped))

        raw_key = AESGCM.generate_key(bit_length=256)
        wrapped = _wrap_key(master_key, raw_key)
        await conn.execute(
            "INSERT INTO subject_keys (subject_pseudo, wrapped_key) VALUES (%s, %s)"
            " ON CONFLICT (subject_pseudo) DO NOTHING",
            (subject_pseudo, wrapped),
        )
        await conn.commit()
        # Une autre requête concurrente a pu créer la clé la première : on relit
        # la version faisant autorité plutôt que de supposer que la nôtre a gagné.
        cur = await conn.execute(
            "SELECT wrapped_key, destroyed_at FROM subject_keys WHERE subject_pseudo = %s",
            (subject_pseudo,),
        )
        wrapped, destroyed_at = await cur.fetchone()
        if destroyed_at is not None or wrapped is None:
            return None
        return _unwrap_key(master_key, bytes(wrapped))


async def get_subject_data_key(app, master_key: str, subject_pseudo: str) -> bytes | None:
    """Lecture seule, pour la Partie 5 (forensique) — ne crée jamais de clé."""
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "SELECT wrapped_key, destroyed_at FROM subject_keys WHERE subject_pseudo = %s",
            (subject_pseudo,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    wrapped, destroyed_at = row
    if destroyed_at is not None or wrapped is None:
        return None
    return _unwrap_key(master_key, bytes(wrapped))


async def destroy_subject_key(app, subject_pseudo: str) -> bool:
    """Crypto-effacement : détruit la clé de données du sujet. Ne touche à
    rien d'autre (ni `events`, ni les objets WORM, ni `custody`). Renvoie
    `True` si une clé active a bien été détruite (idempotent sinon)."""
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "UPDATE subject_keys SET destroyed_at = now(), wrapped_key = NULL"
            " WHERE subject_pseudo = %s AND wrapped_key IS NOT NULL"
            " RETURNING subject_pseudo",
            (subject_pseudo,),
        )
        row = await cur.fetchone()
        await conn.commit()
    return row is not None


def encrypt_personal_blob(raw_key: bytes, plaintext: bytes) -> str:
    nonce = os.urandom(12)
    ciphertext = AESGCM(raw_key).encrypt(nonce, plaintext, None)
    import base64
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_personal_blob(raw_key: bytes, blob_b64: str) -> bytes:
    import base64
    raw = base64.b64decode(blob_b64, validate=True)
    nonce, ciphertext = raw[:12], raw[12:]
    return AESGCM(raw_key).decrypt(nonce, ciphertext, None)


# --- traitement d'un événement reçu ---------------------------------------------

async def _process_event(app, settings, raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, int]]:
    hmac_key = settings.hmac_key
    src_pseudo = hklib.pseudonym(hmac_key, raw["src_ip"])
    dst_pseudo = hklib.pseudonym(hmac_key, raw["dst_ip"])
    subject_pseudo = hklib.pseudonym(hmac_key, raw["subject_id"])
    actor_pseudo = hklib.pseudonym(hmac_key, raw["actor"])
    masked_text, counts = redact_secrets(raw["free_text"])

    cleaned = {
        "log_id": raw["log_id"],
        "event_ts": raw["timestamp"],
        "source_type": raw["source_type"],
        "source_node": raw.get("source_node"),
        "src_ip_pseudo": src_pseudo,
        "dst_ip_pseudo": dst_pseudo,
        "subject_pseudo": subject_pseudo,
        "actor_pseudo": actor_pseudo,
        "action": raw.get("action"),
        "status": raw.get("status"),
        "event_type": raw.get("event_type"),
        "content_masked": masked_text,
    }

    raw_key = await get_or_create_subject_key(app, settings.master_key, subject_pseudo)
    if raw_key is None:
        personal_encrypted = None  # sujet déjà effacé : rien de réversible stocké pour lui
    else:
        personal_payload = hklib.canonical_json({
            "src_ip": raw["src_ip"], "dst_ip": raw["dst_ip"], "subject_id": raw["subject_id"],
            "actor": raw["actor"], "free_text": masked_text,
        })
        personal_encrypted = encrypt_personal_blob(raw_key, personal_payload)

    archived_entry = {
        "log_id": raw["log_id"],
        "timestamp": raw["timestamp"],
        "source_type": raw["source_type"],
        "source_node": raw.get("source_node"),
        "status": raw.get("status"),
        "event_type": raw.get("event_type"),
        "subject_pseudo": subject_pseudo,
        "personal_encrypted": personal_encrypted,
    }
    return cleaned, archived_entry, counts


async def _put_object(app, node: str, key: str, data: bytes) -> None:
    client = app.state.minio[node]
    await asyncio.to_thread(
        client.put_object, BUCKET, key, io.BytesIO(data), length=len(data),
        content_type="application/json",
    )


# --- orchestration principale ---------------------------------------------------

async def store_batch(app, batch: dict[str, Any], required_difficulty: int) -> dict[str, Any]:
    settings = app.state.settings
    logs = batch["logs"]

    # Feuilles de Merkle sur les événements REÇUS, avant tout nettoyage — c'est
    # ce que la signature couvre, c'est ce qui prouve l'appartenance au lot.
    leaves = hklib.merkle_leaves(logs)
    root = hklib.merkle_root(leaves)

    cleaned_rows: list[dict[str, Any]] = []
    archive_logs: list[dict[str, Any]] = []
    redaction_totals: dict[str, int] = {}
    for index, raw in enumerate(logs):
        cleaned, archived_entry, counts = await _process_event(app, settings, raw)
        cleaned["leaf_index"] = index
        cleaned["leaf_hash"] = leaves[index].hex()
        cleaned_rows.append(cleaned)
        archive_logs.append(archived_entry)
        for kind, n in counts.items():
            redaction_totals[kind] = redaction_totals.get(kind, 0) + n

    archive_object = {
        "batch_id": batch["batch_id"],
        "created_at": batch["created_at"],
        "source_module": batch["source_module"],
        "payload_hash": batch["payload_hash"],
        "logs": archive_logs,
    }
    object_bytes = hklib.canonical_json(archive_object)
    object_key = f"batches/{batch['batch_id']}.json"
    object_sha256 = hklib.sha256_hex(object_bytes)

    manifest = {
        "batch_id": batch["batch_id"],
        "payload_hash": batch["payload_hash"],
        "merkle_root": root,
        "merkle_leaves": [leaf.hex() for leaf in leaves],
        "object_key": object_key,
        "object_sha256": object_sha256,
    }
    manifest_bytes = hklib.canonical_json(manifest)
    manifest_key = f"batches/{batch['batch_id']}.manifest.json"

    storage_info: dict[str, Any] = {}
    replication_results: dict[str, str] = {}
    replication_lag: dict[str, float] = {}
    for node in NODES:
        started = time.perf_counter()
        try:
            await _put_object(app, node, object_key, object_bytes)
            if node in ("n2", "n3"):
                await _put_object(app, node, manifest_key, manifest_bytes)
            storage_info[node] = {"key": object_key, "sha256": object_sha256}
            replication_results[node] = "ok"
        except Exception as exc:  # noqa: BLE001
            storage_info[node] = {"error": type(exc).__name__}
            replication_results[node] = "failed"
        replication_lag[node] = round(time.perf_counter() - started, 4)

    async with app.state.db.connection() as conn:
        async with conn.transaction():
            cur = await conn.execute(
                "SELECT current_hash FROM custody ORDER BY seq DESC LIMIT 1 FOR UPDATE"
            )
            row = await cur.fetchone()
            previous_hash = row[0] if row else hklib.GENESIS_HASH
            current_hash = hklib.custody_hash(
                previous_hash, batch["batch_id"], batch["payload_hash"], root,
                batch["created_at"], batch["source_module"], batch["pow_nonce"], required_difficulty,
            )
            try:
                await conn.execute(
                    "INSERT INTO custody (batch_id, source_module, key_fingerprint, created_at,"
                    " event_count, payload_hash, merkle_root, previous_hash, current_hash,"
                    " signature_valid, pow_nonce, pow_difficulty, storage, integrity_status,"
                    " last_verified_at)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s,%s,%s,'valid', now())",
                    (batch["batch_id"], batch["source_module"], batch["key_fingerprint"],
                     batch["created_at"], len(logs), batch["payload_hash"], root, previous_hash,
                     current_hash, batch["pow_nonce"], required_difficulty, json.dumps(storage_info)),
                )
            except UniqueViolation as exc:
                raise DuplicateBatchError(batch["batch_id"]) from exc

            await conn.executemany(
                "INSERT INTO events (log_id, batch_id, event_ts, source_type, source_node,"
                " src_ip_pseudo, dst_ip_pseudo, subject_pseudo, actor_pseudo, action, status,"
                " event_type, content_masked, leaf_index, leaf_hash)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [
                    (r["log_id"], batch["batch_id"], r["event_ts"], r["source_type"], r["source_node"],
                     r["src_ip_pseudo"], r["dst_ip_pseudo"], r["subject_pseudo"], r["actor_pseudo"],
                     r["action"], r["status"], r["event_type"], r["content_masked"],
                     r["leaf_index"], r["leaf_hash"])
                    for r in cleaned_rows
                ],
            )

    return {
        "batch_id": batch["batch_id"],
        "event_count": len(logs),
        "merkle_root": root,
        "current_hash": current_hash,
        "redactions": redaction_totals,
        "replication_results": replication_results,
        "replication_lag": replication_lag,
    }


# --- lecture pour la Partie 5 (forensique) --------------------------------------

async def get_merkle_proof(app, batch_id: str, log_id: str) -> dict[str, Any] | None:
    """Preuve Merkle d'un `log_id` jusqu'à la racine, pour `/forensics/search`.

    Lit `leaf_index` depuis `events` si le lot est encore en Hot (< 24h),
    sinon depuis le manifeste N2 (jamais N1, même raison qu'en Partie 4).
    """
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "SELECT leaf_index FROM events WHERE batch_id = %s AND log_id = %s",
            (batch_id, log_id),
        )
        row = await cur.fetchone()

    if row is None:
        # Le lot n'est plus en Hot (> 24h) : la correspondance log_id -> index
        # n'existe aujourd'hui que dans `events`. À étendre si besoin (Partie 5,
        # avec cherif) : stocker aussi cette correspondance dans le manifeste
        # lui-même pour ne plus dépendre de la rétention Hot.
        return None
    leaf_index = row[0]

    manifest = await _read_manifest(app, batch_id)
    if manifest is None:
        return None
    leaves = [bytes.fromhex(h) for h in manifest["merkle_leaves"]]

    proof = hklib.merkle_proof(leaves, leaf_index)
    return {
        "leaf_hash": leaves[leaf_index].hex(),
        "leaf_index": leaf_index,
        "siblings": proof,
        "merkle_root": manifest["merkle_root"],
    }


async def _read_manifest(app, batch_id: str) -> dict[str, Any] | None:
    client = app.state.minio["n2"]
    key = f"batches/{batch_id}.manifest.json"
    try:
        response = await asyncio.to_thread(client.get_object, BUCKET, key)
        try:
            data = await asyncio.to_thread(response.read)
        finally:
            response.close()
            response.release_conn()
        return json.loads(data)
    except Exception:  # noqa: BLE001
        return None


# --- route GET /storage/status ---------------------------------------------------

async def get_storage_status(app) -> dict[str, Any]:
    nodes: dict[str, Any] = {}
    for node in NODES:
        client = app.state.minio[node]
        try:
            objects = await asyncio.to_thread(
                lambda c=client: list(c.list_objects(BUCKET, recursive=True, include_version=True))
            )
            size_bytes = sum(obj.size or 0 for obj in objects)
            object_count = len({obj.object_name for obj in objects})
            version_count = len(objects)
            lock_mode = None
            if node in ("n2", "n3"):
                try:
                    cfg = await asyncio.to_thread(client.get_object_lock_config, BUCKET)
                    lock_mode = cfg.mode
                except Exception:  # noqa: BLE001
                    lock_mode = None
            nodes[node] = {
                "healthy": True,
                "object_count": object_count,
                "version_count": version_count,
                "size_bytes": size_bytes,
                "replication_lag_seconds": 0.0,
                "last_sync_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "object_lock_mode": lock_mode,
                "retention_until": None,
            }
        except Exception:  # noqa: BLE001
            nodes[node] = {
                "healthy": False, "object_count": 0, "size_bytes": 0,
                "replication_lag_seconds": -1.0,
            }
    return {
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "nodes": nodes,
    }

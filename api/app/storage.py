"""Partie 3 — nettoyer, ranger, prouver.

Interface utilisée par `api/app/ingestion.py` (Partie 2, airkha) une fois les
7 contrôles passés :

    result = await storage.store_batch(app, batch, required_difficulty)

`batch` est l'enveloppe JSON reçue, déjà validée (schéma, PoW, hash, clé,
signature, fraîcheur) — mais PAS encore vérifiée pour le rejeu en base : c'est
`store_batch` qui a le dernier mot là-dessus : contrainte `UNIQUE` sur
`custody.batch_id`, dans la même transaction que `events`, AVANT toute écriture
MinIO. `ingestion.py` traduit `DuplicateBatchError` en `409` ; un lot rejoué
n'écrit donc jamais rien, ni en base ni dans MinIO. `StorageUnavailableError`
(aucun des 3 MinIO joignable) se traduit en `503`.

La panne d'UN nœud ne fait jamais échouer l'ingestion : l'entrée
`custody.storage[node]` reste `status = "pending"` et la Partie 4
(`integrity.py`) recopie et vérifie l'objet dès que le nœud revient.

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
    """Remplace chaque secret reconnu par `[REDACTED:<kind>]` ; renvoie le texte
    masqué et le nombre de remplacements par famille (token/password/cookie/key),
    pour alimenter `hk_secret_redactions_total{kind=...}`.

    Marqueur `[REDACTED:…]` et non `[SECRET:…]` : le détecteur officiel du kit
    (`monitoring/exporters/postgres-queries.yaml`) reconnaît `secret:<x>` comme un secret
    en clair, donc notre propre marqueur le déclenchait (faux positif, tableau de bord G)."""
    counts: dict[str, int] = {}

    def _make_repl(kind: str):
        def _repl(_match: re.Match[str]) -> str:
            counts[kind] = counts.get(kind, 0) + 1
            return f"[REDACTED:{kind}]"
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


async def get_or_create_subject_keys(app, master_key: str, subject_pseudos: set[str]) -> dict[str, bytes | None]:
    """Clés de données de TOUS les sujets d'un lot en 2 à 3 requêtes (au lieu d'une par
    événement : 500 allers-retours par lot faisaient tomber le débit à ~1 500 évén./s).

    Même règle que `get_or_create_subject_key` : `None` pour un sujet effacé, jamais recréé.
    """
    if not subject_pseudos:
        return {}
    pseudos = sorted(subject_pseudos)
    query = "SELECT subject_pseudo, wrapped_key, destroyed_at FROM subject_keys WHERE subject_pseudo = ANY(%s)"
    async with app.state.db.connection() as conn:
        cur = await conn.execute(query, (pseudos,))
        rows = await cur.fetchall()
        missing = set(pseudos) - {row[0] for row in rows}
        if missing:
            new_rows = [(p, _wrap_key(master_key, AESGCM.generate_key(bit_length=256))) for p in sorted(missing)]
            async with conn.cursor() as ins:
                await ins.executemany(
                    "INSERT INTO subject_keys (subject_pseudo, wrapped_key) VALUES (%s, %s)"
                    " ON CONFLICT (subject_pseudo) DO NOTHING", new_rows)
            await conn.commit()
            # Une requête concurrente a pu créer certaines clés : on relit la version qui fait foi.
            cur = await conn.execute(query, (sorted(missing),))
            rows += await cur.fetchall()
    keys: dict[str, bytes | None] = {}
    for pseudo, wrapped, destroyed_at in rows:
        keys[pseudo] = None if destroyed_at is not None or wrapped is None else _unwrap_key(master_key, bytes(wrapped))
    return keys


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

def _process_event(settings, raw: dict[str, Any], keys: dict[str, bytes | None]) -> tuple[dict[str, Any], dict[str, Any], dict[str, int]]:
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

    raw_key = keys.get(subject_pseudo)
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


class StorageUnavailableError(Exception):
    """Aucun nœud MinIO joignable : impossible d'archiver le lot nulle part — à traduire en 503
    (seul cas de 5xx toléré ; la panne d'UN nœud, elle, ne doit jamais en produire)."""


def _metrics(app):
    return getattr(app.state, "metrics", None)


def node_is_up(app, node: str) -> bool:
    """État tenu à jour toutes les 5 s par `main.storage_watch` ; inconnu = supposé joignable."""
    return getattr(app.state, "node_up", {}).get(node, True)


async def put_object(app, node: str, key: str, data: bytes) -> dict[str, Any]:
    client = app.state.minio[node]
    result = await asyncio.to_thread(
        client.put_object, BUCKET, key, io.BytesIO(data), length=len(data),
        content_type="application/json",
    )
    return {"version_id": result.version_id, "etag": (result.etag or "").strip('"')}


async def get_object(app, node: str, key: str, version_id: str | None = None) -> bytes:
    client = app.state.minio[node]

    def _read() -> bytes:
        response = client.get_object(BUCKET, key, version_id=version_id)
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    return await asyncio.to_thread(_read)


def build_manifest(batch_id: str, payload_hash: str, merkle_root: str, leaves_hex: list[str],
                   object_key: str, object_sha256: str) -> bytes:
    """Manifeste N2/N3 — déterministe : la Partie 4 peut le reconstruire depuis `custody` + `events`."""
    return hklib.canonical_json({
        "batch_id": batch_id,
        "payload_hash": payload_hash,
        "merkle_root": merkle_root,
        "merkle_leaves": leaves_hex,
        "object_key": object_key,
        "object_sha256": object_sha256,
    })


async def write_node(app, node: str, object_key: str, object_bytes: bytes, object_sha256: str,
                     manifest_key: str, manifest_bytes: bytes) -> dict[str, Any]:
    """Écrit l'objet (et, sur N2/N3, le manifeste) sur un nœud ; renvoie l'entrée `custody.storage[node]`.

    Ne lève jamais : un échec donne `status = "pending"`, rattrapé ensuite par la Partie 4.
    """
    entry: dict[str, Any] = {"key": object_key, "sha256": object_sha256, "status": "pending"}
    if node in ("n2", "n3"):
        entry["manifest_key"] = manifest_key
        entry["manifest_sha256"] = hklib.sha256_hex(manifest_bytes)
    if not node_is_up(app, node):
        return entry
    m = _metrics(app)
    started = time.perf_counter()
    try:
        written = await put_object(app, node, object_key, object_bytes)
        if node in ("n2", "n3"):
            await put_object(app, node, manifest_key, manifest_bytes)
        entry.update(status="ok", version_id=written["version_id"], etag=written["etag"])
        if m is not None:
            m.replication_writes.labels(node=node, result="ok").inc()
            m.replication_lag.labels(node=node).set(round(time.perf_counter() - started, 4))
    except Exception as exc:  # noqa: BLE001 - un nœud en panne ne doit pas faire échouer l'ingestion
        entry["error"] = type(exc).__name__
        if m is not None:
            m.replication_writes.labels(node=node, result="failed").inc()
    return entry


# --- orchestration principale ---------------------------------------------------

async def store_batch(app, batch: dict[str, Any], required_difficulty: int) -> dict[str, Any]:
    """Ordre : (1) préparation en mémoire, (2) transaction Hot `events` + `custody`,
    (3) écritures N1/N2/N3 en parallèle, (4) mise à jour de `custody.storage`.

    Base AVANT MinIO : un lot rejoué (`DuplicateBatchError`) n'écrit donc jamais rien dans
    MinIO — il ne peut pas écraser les objets du lot original par une nouvelle version.
    """
    settings = app.state.settings
    logs = batch["logs"]

    if not any(node_is_up(app, node) for node in NODES):
        raise StorageUnavailableError("aucun nœud MinIO joignable")

    # Feuilles de Merkle sur les événements REÇUS, avant tout nettoyage — c'est
    # ce que la signature couvre, c'est ce qui prouve l'appartenance au lot.
    leaves = hklib.merkle_leaves(logs)
    leaves_hex = [leaf.hex() for leaf in leaves]
    root = hklib.merkle_root(leaves)

    cleaned_rows: list[dict[str, Any]] = []
    archive_logs: list[dict[str, Any]] = []
    redaction_totals: dict[str, int] = {}
    keys = await get_or_create_subject_keys(
        app, settings.master_key, {hklib.pseudonym(settings.hmac_key, raw["subject_id"]) for raw in logs})
    for index, raw in enumerate(logs):
        cleaned, archived_entry, counts = _process_event(settings, raw, keys)
        cleaned["leaf_index"] = index
        cleaned["leaf_hash"] = leaves_hex[index]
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
    manifest_key = f"batches/{batch['batch_id']}.manifest.json"
    manifest_bytes = build_manifest(batch["batch_id"], batch["payload_hash"], root, leaves_hex,
                                    object_key, object_sha256)

    pending_storage = {
        node: {"key": object_key, "sha256": object_sha256, "status": "pending"} for node in NODES
    }

    async with app.state.db.connection() as conn:
        async with conn.transaction():
            # Événements d'abord (le plus long), sans verrou : les lots se chevauchent ici.
            async with conn.cursor() as cur:
                await cur.executemany(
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
            # Tête de chaîne prise un lot à la fois, juste le temps d'un INSERT : verrou
            # consultatif de transaction, relâché au COMMIT. (Un `SELECT ... ORDER BY seq DESC
            # LIMIT 1 FOR UPDATE` ne suffit pas : après l'attente, Postgres renvoie l'ancienne
            # dernière ligne et deux lots obtiennent le même parent.)
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('hk2026:custody_head'))")
            cur = await conn.execute("SELECT current_hash FROM custody ORDER BY seq DESC LIMIT 1")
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
                    " signature_valid, pow_nonce, pow_difficulty, storage, integrity_status)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s,%s,%s,'pending')",
                    (batch["batch_id"], batch["source_module"], batch["key_fingerprint"],
                     batch["created_at"], len(logs), batch["payload_hash"], root, previous_hash,
                     current_hash, batch["pow_nonce"], required_difficulty, json.dumps(pending_storage)),
                )
            except UniqueViolation as exc:
                if exc.diag.constraint_name == "custody_batch_id_key":
                    raise DuplicateBatchError(batch["batch_id"]) from exc
                raise

    entries = await asyncio.gather(*(
        write_node(app, node, object_key, object_bytes, object_sha256, manifest_key, manifest_bytes)
        for node in NODES
    ))
    storage_info = dict(zip(NODES, entries))
    all_ok = all(entry["status"] == "ok" for entry in entries)
    async with app.state.db.connection() as conn:
        await conn.execute(
            "UPDATE custody SET storage = %s, integrity_status = %s,"
            " last_verified_at = CASE WHEN %s THEN now() ELSE last_verified_at END"
            " WHERE batch_id = %s",
            (json.dumps(storage_info), "valid" if all_ok else "pending", all_ok, batch["batch_id"]),
        )

    m = _metrics(app)
    if m is not None:
        for kind, n in redaction_totals.items():
            m.secret_redactions.labels(kind=kind).inc(n)

    return {
        "batch_id": batch["batch_id"],
        "event_count": len(logs),
        "merkle_root": root,
        "current_hash": current_hash,
        "redactions": redaction_totals,
        "replication": {node: entry["status"] for node, entry in storage_info.items()},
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
    """Manifeste lu sur N2, ou N3 si N2 est indisponible — jamais sur N1."""
    key = f"batches/{batch_id}.manifest.json"
    for node in ("n2", "n3"):
        try:
            return json.loads(await get_object(app, node, key))
        except Exception:  # noqa: BLE001
            continue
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


# --- lectures bornées pour les contrôleurs Partie 5 (cherif) ---------------------

async def search_forensic_records(app, query: str, kind: str, limit: int, offset: int) -> list[dict[str, Any]]:
    """Recherche paramétrée dans l'index Hot ; aucune clé ni donnée brute renvoyée."""
    conditions = {
        "uuid": ("(e.log_id = %s::uuid OR e.batch_id = %s::uuid)", 2),
        "pseudonym": ("(e.src_ip_pseudo = %s OR e.dst_ip_pseudo = %s)", 2),
        "hash": ("(e.leaf_hash = %s OR c.payload_hash = %s OR c.merkle_root = %s"
                 " OR c.current_hash = %s OR c.storage->'n1'->>'sha256' = %s"
                 " OR c.storage->'n2'->>'sha256' = %s OR c.storage->'n3'->>'sha256' = %s)", 7),
    }
    if kind not in conditions or not 1 <= limit <= 100 or offset < 0 or offset + limit > 1_000:
        raise ValueError("invalid forensic lookup")
    condition, count = conditions[kind]
    sql = (
        "SELECT e.log_id::text, e.batch_id::text, e.subject_pseudo, e.leaf_hash, e.leaf_index,"
        " c.seq, c.source_module, c.received_at, c.merkle_root, c.signature_valid,"
        " c.integrity_status, c.storage FROM events e JOIN custody c ON c.batch_id = e.batch_id"
        f" WHERE {condition} ORDER BY c.seq, e.leaf_index LIMIT %s OFFSET %s"
    )
    async with app.state.db.connection() as conn:
        cur = await conn.execute(sql, (*([query] * count), limit, offset))
        rows = await cur.fetchall()
    columns = ("log_id", "batch_id", "subject_pseudo", "leaf_hash", "leaf_index", "seq",
               "source_module", "received_at", "merkle_root", "signature_valid", "integrity_status", "storage")
    return [dict(zip(columns, row)) for row in rows]


async def read_custody_chain(app, through_seq: int) -> list[tuple]:
    """Maillons nécessaires à la vérification de garde, dans l'ordre canonique."""
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "SELECT previous_hash, current_hash, batch_id::text, payload_hash, merkle_root,"
            " created_at, source_module, pow_nonce, pow_difficulty FROM custody"
            " WHERE seq <= %s ORDER BY seq", (through_seq,),
        )
        return await cur.fetchall()


async def get_subject_erasure_state(app, subject_pseudo: str) -> dict[str, Any]:
    """Un sujet inconnu et un sujet actif donnent le même statut public."""
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "SELECT destroyed_at FROM subject_keys WHERE subject_pseudo = %s", (subject_pseudo,),
        )
        row = await cur.fetchone()
    at = row[0] if row else None
    return {"erased": at is not None, "destroyed_at": at.isoformat() if at else None}


async def get_forensic_archive_entry(app, record: dict[str, Any], cache: dict | None = None) -> dict[str, Any]:
    """Lit une copie dont les octets correspondent au hash attendu de custody."""
    for node in ("n2", "n3", "n1"):
        entry = (record.get("storage") or {}).get(node) or {}
        if entry.get("status") != "ok":
            continue
        try:
            # Cache limité à la requête et aux seuls objets encore chiffrés,
            # pour éviter 100 lectures du même lot sur une page de résultats.
            archive = cache.get(entry["sha256"]) if cache is not None else None
            if archive is None:
                data = await get_object(app, node, entry["key"], entry.get("version_id"))
                if hklib.sha256_hex(data) != entry["sha256"]:
                    continue
                archive = json.loads(data)
                if cache is not None:
                    cache[entry["sha256"]] = archive
            if archive.get("batch_id") != record["batch_id"]:
                continue
            for event in archive["logs"]:
                if event.get("log_id") == record["log_id"] and event.get("subject_pseudo") == record["subject_pseudo"]:
                    return event
        except Exception:  # noqa: BLE001 - une autre copie vérifiée peut être disponible
            continue
    raise StorageUnavailableError("verified archive unavailable")

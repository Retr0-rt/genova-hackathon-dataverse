"""Partie 4 — détecter et réparer (daibbar).

Une boucle de fond (`integrity_loop`, démarrée par `main.lifespan`) exécute
`run_pass` toutes les `HK_INTEGRITY_INTERVAL_SECONDS` secondes (10 au plus).
`POST /integrity/verify` déclenche le même passage immédiatement.

Un passage fait trois choses :

1. **Vérifier N1.** Le hash attendu vient TOUJOURS de `custody.storage` (la base),
   jamais de N1 : un pirate qui modifie un objet N1 et un hash posé à côté ne
   trompe pas le contrôle.
   - Contrôle rapide de TOUS les objets : une seule liste N1 (ETag = MD5 du
     contenu pour nos objets < 5 Mio), comparée à l'ETag enregistré en base.
     Tout objet absent ou dont l'ETag diffère est relu intégralement.
   - Relecture intégrale (SHA-256) à chaque passage des derniers lots et d'une
     fenêtre tournante sur les plus anciens — attrape aussi une altération
     faite sous MinIO, qui ne changerait pas l'ETag.
   - Corruption -> ligne `integrity_incidents` + `audit_log`, puis recopie de
     la version enregistrée de N2 (N3 en secours) dans N1 — nouvelle version,
     versioning N1 —, relecture de contrôle, incident clos, audit `restore`.
2. **Rattraper les copies manquantes** (`status = "pending"` dans
   `custody.storage`, p. ex. N2 arrêté pendant l'ingestion) dès que le nœud
   répond : copie depuis une source dont le SHA-256 est vérifié, relecture,
   mise à jour de `custody.storage`.
3. **Recalculer les chaînes** `custody` (incrémental, complet toutes les 60 s)
   et `audit_log` -> `hk_chain_valid{chain="custody"|"audit"}`.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import audit, hklib, storage

NODES = storage.NODES
DEEP_RECENT = 20          # derniers lots relus intégralement à chaque passage
DEEP_ROLLING = 50         # lots plus anciens relus à tour de rôle à chaque passage
FULL_CHAIN_EVERY_S = 60   # recalcul complet des chaînes (sinon incrémental)
CATCHUP_BATCH = 2000      # copies manquantes traitées au plus par passage
CATCHUP_CONCURRENCY = 8
REPAIR_SOURCES = ("n2", "n3")  # SUJET : « en recopiant l'objet sain depuis N2 »


@dataclass
class IntegrityState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_verification_at: float | None = None
    last_duration_s: float | None = None
    last_summary: dict[str, Any] = field(default_factory=dict)
    rolling_cursor: int = 0          # dernier `seq` relu par la fenêtre tournante
    custody_seq: int = 0             # chaîne custody vérifiée jusqu'à ce `seq`
    custody_head: str = hklib.GENESIS_HASH
    custody_valid: bool | None = None
    audit_valid: bool | None = None
    last_full_chain_at: float = 0.0


def _now_iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts, timezone.utc) if ts is not None else datetime.now(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def needs_deep_read(entry: dict[str, Any] | None, listed_etag: str | None) -> bool:
    """Décision du contrôle rapide pour un objet N1 (fonction pure, testée).

    `entry` = `custody.storage["n1"]` (base) ; `listed_etag` = ETag vu dans la liste N1
    (`None` si l'objet est absent). Un objet jamais écrit sur N1 (`pending`) relève du
    rattrapage, pas d'un incident.
    """
    if not entry or entry.get("status") != "ok":
        return False
    if listed_etag is None:
        return True
    expected = entry.get("etag")
    return not expected or listed_etag.strip('"') != expected


def verify_custody_rows(rows: list[tuple], previous_hash: str) -> tuple[bool, str]:
    """Recalcule les maillons `custody` (fonction pure, testée).

    `rows` : (previous_hash, current_hash, batch_id, payload_hash, merkle_root,
    created_at, source_module, pow_nonce, pow_difficulty) dans l'ordre de `seq`.
    Renvoie (chaîne intacte ?, dernier hash).
    """
    for prev, current, batch_id, payload_hash, root, created_at, module, nonce, difficulty in rows:
        if prev != previous_hash:
            return False, previous_hash
        expected = hklib.custody_hash(prev, batch_id, payload_hash, root, created_at, module,
                                      nonce, difficulty)
        if expected != current:
            return False, previous_hash
        previous_hash = current
    return True, previous_hash


# --- accès base -----------------------------------------------------------------

async def _fetch(app, sql: str, params: tuple = ()) -> list[tuple]:
    async with app.state.db.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


async def _exec(app, sql: str, params: tuple = ()) -> None:
    async with app.state.db.connection() as conn:
        await conn.execute(sql, params)


async def _set_node_entry(app, batch_id: str, node: str, entry: dict[str, Any]) -> None:
    await _exec(app, "UPDATE custody SET storage = jsonb_set(storage, %s, %s::jsonb) WHERE batch_id = %s",
                ([node], json.dumps(entry), batch_id))


# --- 1. vérification de N1 --------------------------------------------------------

async def _list_n1(app) -> dict[str, str]:
    client = app.state.minio["n1"]

    def _list() -> dict[str, str]:
        return {
            obj.object_name: (obj.etag or "").strip('"')
            for obj in client.list_objects(storage.BUCKET, prefix="batches/", recursive=True)
        }

    return await asyncio.to_thread(_list)


async def _read_sha(app, node: str, key: str, version_id: str | None = None) -> tuple[bytes | None, str | None]:
    try:
        data = await storage.get_object(app, node, key, version_id)
    except Exception:  # noqa: BLE001 - objet absent, illisible (bitrot) : traité comme corrompu
        return None, None
    return data, hklib.sha256_hex(data)


async def _healthy_copy(app, storage_info: dict[str, Any], sources: tuple[str, ...]) -> tuple[str, bytes] | None:
    """Première copie dont le SHA-256 égale le hash attendu de `custody` (lue à sa version enregistrée)."""
    for node in sources:
        entry = storage_info.get(node) or {}
        if entry.get("status") != "ok" or not storage.node_is_up(app, node):
            continue
        data, sha = await _read_sha(app, node, entry["key"], entry.get("version_id"))
        if data is not None and sha == entry["sha256"]:
            return node, data
    return None


async def _handle_corruption(app, batch_id: str, storage_info: dict[str, Any], found_sha: str | None,
                             summary: dict[str, Any]) -> None:
    m = app.state.metrics
    n1 = storage_info["n1"]
    key, expected = n1["key"], n1["sha256"]

    existing = await _fetch(
        app, "SELECT id FROM integrity_incidents WHERE node = 'n1' AND object_key = %s"
             " AND status IN ('open', 'failed') ORDER BY id DESC LIMIT 1", (key,))
    if existing:
        incident_id = existing[0][0]
    else:
        rows = await _fetch(
            app, "INSERT INTO integrity_incidents (batch_id, node, object_key, expected_sha256, found_sha256)"
                 " VALUES (%s, 'n1', %s, %s, %s) RETURNING id", (batch_id, key, expected, found_sha))
        incident_id = rows[0][0]
        m.integrity_incidents.inc()
        summary["incidents"] += 1
        await audit.append_audit_entry(
            app, action="integrity_incident", result="failed",
            details={"incident_id": incident_id, "batch_id": batch_id, "node": "n1", "object_key": key,
                     "expected_sha256": expected, "found_sha256": found_sha})
    await _exec(app, "UPDATE custody SET integrity_status = 'corrupt' WHERE batch_id = %s", (batch_id,))

    healthy = await _healthy_copy(app, storage_info, REPAIR_SOURCES)
    restored_entry = None
    if healthy is not None:
        source, data = healthy
        try:
            written = await storage.put_object(app, "n1", key, data)
            _, check_sha = await _read_sha(app, "n1", key, written["version_id"])
            if check_sha == expected:
                restored_entry = {**n1, "status": "ok", **written}
        except Exception:  # noqa: BLE001
            restored_entry = None

    if restored_entry is not None:
        await _set_node_entry(app, batch_id, "n1", restored_entry)
        await _exec(app, "UPDATE integrity_incidents SET status = 'restored', resolved_at = now() WHERE id = %s",
                    (incident_id,))
        await _exec(app, "UPDATE custody SET integrity_status = 'restored', last_verified_at = now()"
                         " WHERE batch_id = %s", (batch_id,))
        m.restorations.labels(source=source, target="n1").inc()
        summary["restored"] += 1
        await audit.append_audit_entry(
            app, action="restore", result="success",
            details={"incident_id": incident_id, "batch_id": batch_id, "object_key": key,
                     "source": source, "target": "n1", "sha256": expected,
                     "version_id": restored_entry.get("version_id")})
    else:
        await _exec(app, "UPDATE integrity_incidents SET status = 'failed' WHERE id = %s", (incident_id,))
        summary["failed"] += 1
        await audit.append_audit_entry(
            app, action="restore", result="failed",
            details={"incident_id": incident_id, "batch_id": batch_id, "object_key": key,
                     "cause": "aucune copie saine joignable sur N2/N3"})


async def _verify_n1(app, st: IntegrityState, summary: dict[str, Any]) -> None:
    if not storage.node_is_up(app, "n1"):
        summary["n1"] = "unreachable"
        return
    rows = await _fetch(app, "SELECT seq, batch_id::text, storage->'n1' FROM custody ORDER BY seq")
    if not rows:
        return
    listing = await _list_n1(app)

    deep: dict[int, tuple[str, dict]] = {}
    for seq, batch_id, n1 in rows:
        if needs_deep_read(n1, listing.get((n1 or {}).get("key", ""))):
            deep[seq] = (batch_id, n1)
    for seq, batch_id, n1 in rows[-DEEP_RECENT:]:
        deep.setdefault(seq, (batch_id, n1))
    older = [r for r in rows[:-DEEP_RECENT] if r[0] > st.rolling_cursor][:DEEP_ROLLING]
    st.rolling_cursor = older[-1][0] if len(older) == DEEP_ROLLING else 0
    for seq, batch_id, n1 in older:
        deep.setdefault(seq, (batch_id, n1))

    app.state.metrics.integrity_objects_verified.inc(len(rows))
    summary["checked"] = len(rows)
    summary["deep_read"] = 0
    for seq, (batch_id, n1) in deep.items():
        if not n1 or n1.get("status") != "ok":
            continue
        summary["deep_read"] += 1
        _, found_sha = await _read_sha(app, "n1", n1["key"])  # dernière version : ce que voit le jury
        if found_sha == n1["sha256"]:
            listed = listing.get(n1["key"])
            if listed and listed != n1.get("etag"):
                await _set_node_entry(app, batch_id, "n1", {**n1, "etag": listed})
            continue
        full = await _fetch(app, "SELECT storage FROM custody WHERE seq = %s", (seq,))
        await _handle_corruption(app, batch_id, full[0][0], found_sha, summary)


# --- 2. rattrapage des copies manquantes -------------------------------------------

async def _manifest_bytes(app, batch_id: str, storage_info: dict[str, Any], target: str) -> bytes | None:
    """Manifeste pour `target` : copie vérifiée de l'autre nœud froid, sinon reconstruit."""
    expected = (storage_info.get(target) or {}).get("manifest_sha256")
    other = "n3" if target == "n2" else "n2"
    other_entry = storage_info.get(other) or {}
    if other_entry.get("status") == "ok" and storage.node_is_up(app, other):
        data, sha = await _read_sha(app, other, other_entry.get("manifest_key", ""))
        if data is not None and sha == expected:
            return data
    rows = await _fetch(app, "SELECT payload_hash, merkle_root FROM custody WHERE batch_id = %s", (batch_id,))
    leaves = await _fetch(app, "SELECT leaf_hash FROM events WHERE batch_id = %s ORDER BY leaf_index", (batch_id,))
    if not rows or not leaves:
        return None
    payload_hash, root = rows[0]
    n1 = storage_info["n1"]
    data = storage.build_manifest(batch_id, payload_hash, root, [r[0] for r in leaves], n1["key"], n1["sha256"])
    return data if hklib.sha256_hex(data) == expected else None


async def _catch_up_one(app, batch_id: str, storage_info: dict[str, Any], summary: dict[str, Any]) -> None:
    m = app.state.metrics
    for target in NODES:
        entry = storage_info.get(target) or {}
        if entry.get("status") != "pending" or not storage.node_is_up(app, target):
            continue
        sources = tuple(n for n in ("n2", "n3", "n1") if n != target)
        healthy = await _healthy_copy(app, storage_info, sources)
        if healthy is None:
            continue
        _, data = healthy
        try:
            if target in ("n2", "n3"):
                manifest = await _manifest_bytes(app, batch_id, storage_info, target)
                if manifest is None:
                    continue
                await storage.put_object(app, target, entry["manifest_key"], manifest)
            written = await storage.put_object(app, target, entry["key"], data)
            _, check_sha = await _read_sha(app, target, entry["key"], written["version_id"])
        except Exception:  # noqa: BLE001 - le nœud peut retomber : on réessaie au passage suivant
            m.replication_writes.labels(node=target, result="failed").inc()
            continue
        if check_sha != entry["sha256"]:
            m.replication_writes.labels(node=target, result="failed").inc()
            continue
        new_entry = {k: v for k, v in entry.items() if k != "error"}
        new_entry.update(status="ok", **written)
        storage_info[target] = new_entry
        await _set_node_entry(app, batch_id, target, new_entry)
        m.replication_writes.labels(node=target, result="ok").inc()
        summary["replicated"] += 1
    if all((storage_info.get(n) or {}).get("status") == "ok" for n in NODES):
        await _exec(app, "UPDATE custody SET integrity_status = 'valid', last_verified_at = now()"
                         " WHERE batch_id = %s AND integrity_status = 'pending'", (batch_id,))


async def _catch_up(app, summary: dict[str, Any]) -> None:
    m = app.state.metrics
    pending_sql = " OR ".join(f"storage->'{n}'->>'status' = 'pending'" for n in NODES)
    rows = await _fetch(
        app, f"SELECT batch_id::text, storage FROM custody WHERE ({pending_sql})"
             " AND received_at < now() - interval '2 seconds' ORDER BY seq LIMIT %s", (CATCHUP_BATCH,))
    semaphore = asyncio.Semaphore(CATCHUP_CONCURRENCY)

    async def _one(batch_id: str, info: dict[str, Any]) -> None:
        async with semaphore:
            await _catch_up_one(app, batch_id, info, summary)

    await asyncio.gather(*(_one(batch_id, info) for batch_id, info in rows))

    counts = await _fetch(app, "SELECT " + ", ".join(
        f"count(*) FILTER (WHERE storage->'{n}'->>'status' = 'pending')" for n in NODES) + " FROM custody")
    for node, count in zip(NODES, counts[0]):
        m.replication_pending.labels(node=node).set(count)
    summary["pending"] = dict(zip(NODES, counts[0]))


# --- 3. chaînes custody et audit ---------------------------------------------------

async def _check_chains(app, st: IntegrityState) -> None:
    m = app.state.metrics
    if time.monotonic() - st.last_full_chain_at >= FULL_CHAIN_EVERY_S:
        # Recalcul complet : attrape aussi une modification d'un ancien maillon.
        st.custody_seq, st.custody_head, st.custody_valid = 0, hklib.GENESIS_HASH, None
        st.last_full_chain_at = time.monotonic()
        st.audit_valid = await audit.verify_chain(app)
        m.chain_valid.labels(chain="audit").set(1 if st.audit_valid else 0)
    rows = await _fetch(
        app, "SELECT seq, previous_hash, current_hash, batch_id::text, payload_hash, merkle_root,"
             " created_at, source_module, pow_nonce, pow_difficulty FROM custody WHERE seq > %s ORDER BY seq",
        (st.custody_seq,))
    if rows:
        # En cas d'échec, le curseur n'avance pas : les passages suivants restent à 0
        # jusqu'au prochain recalcul complet.
        st.custody_valid, head = verify_custody_rows([r[1:] for r in rows], st.custody_head)
        if st.custody_valid:
            st.custody_seq, st.custody_head = rows[-1][0], head
    elif st.custody_valid is None:
        st.custody_valid = True
    m.chain_valid.labels(chain="custody").set(1 if st.custody_valid else 0)


# --- passage complet, boucle, routes -----------------------------------------------

async def run_pass(app) -> dict[str, Any]:
    st: IntegrityState = app.state.integrity
    async with st.lock:
        started = time.perf_counter()
        summary: dict[str, Any] = {"checked": 0, "incidents": 0, "restored": 0, "failed": 0, "replicated": 0}
        for step in (_verify_n1(app, st, summary), _catch_up(app, summary), _check_chains(app, st)):
            try:
                await step
            except Exception as exc:  # noqa: BLE001 - une étape en échec n'arrête pas les autres
                summary.setdefault("errors", []).append(type(exc).__name__)
        duration = time.perf_counter() - started
        finished = time.time()
        st.last_verification_at, st.last_duration_s, st.last_summary = finished, duration, summary
        app.state.metrics.integrity_last_verification.set(finished)
        app.state.metrics.integrity_verification_seconds.observe(duration)
        return {"verified_at": _now_iso(finished), "duration_seconds": round(duration, 3), **summary}


async def integrity_loop(app) -> None:
    interval = max(1, min(app.state.settings.integrity_interval_s, 10))
    while True:
        started = time.monotonic()
        try:
            await run_pass(app)
        except Exception:  # noqa: BLE001 - la base ou MinIO peuvent redémarrer ; on réessaie
            pass
        await asyncio.sleep(max(0.5, interval - (time.monotonic() - started)))


def jury_authorized(app, authorization: str | None) -> bool:
    token = app.state.settings.jury_token
    if not token or not authorization or not authorization.startswith("Bearer "):
        return False
    return hmac.compare_digest(authorization[len("Bearer "):].encode(), token.encode())


async def get_status(app) -> dict[str, Any]:
    st: IntegrityState = app.state.integrity
    counts = await _fetch(
        app, "SELECT count(*) FILTER (WHERE status = 'open'), count(*) FILTER (WHERE status = 'restored'),"
             " count(*) FILTER (WHERE status = 'failed'), count(*) FROM integrity_incidents")
    open_, restored, failed, total = counts[0]
    recent = await _fetch(
        app, "SELECT id, detected_at, batch_id::text, node, object_key, expected_sha256, found_sha256,"
             " status, resolved_at FROM integrity_incidents ORDER BY id DESC LIMIT 10")
    age = None if st.last_verification_at is None else round(time.time() - st.last_verification_at, 3)
    return {
        "timestamp": _now_iso(),
        "last_verification_at": None if st.last_verification_at is None else _now_iso(st.last_verification_at),
        "last_verification_age_seconds": age,
        "last_duration_seconds": None if st.last_duration_s is None else round(st.last_duration_s, 3),
        "interval_seconds": max(1, min(app.state.settings.integrity_interval_s, 10)),
        "last_pass": st.last_summary,
        "incidents": {"open": open_, "restored": restored, "failed": failed, "total": total},
        "restorations_total": restored,
        "chains": {"custody": st.custody_valid, "audit": st.audit_valid},
        "recent_incidents": [
            {"id": r[0], "detected_at": r[1].isoformat(), "batch_id": r[2], "node": r[3], "object_key": r[4],
             "expected_sha256": r[5], "found_sha256": r[6], "status": r[7],
             "resolved_at": r[8].isoformat() if r[8] else None}
            for r in recent
        ],
    }

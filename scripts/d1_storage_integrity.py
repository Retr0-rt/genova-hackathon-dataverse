"""D1 — validation de bout en bout des Parties 3 et 4 contre la VRAIE pile (base + 3 MinIO).

Lancé dans un conteneur jetable à partir de l'image de l'API, sur le réseau `data`, sans
redéployer l'API partagée :

    docker compose run --rm --no-deps -T \
      -v "$PWD/api/app:/srv/app:ro" -v "$PWD/scripts:/d1:ro" -v "$PWD/KIT/sample-corpus:/kit:ro" \
      api python /d1/d1_storage_integrity.py

Appelle directement `storage.store_batch` (la sortie des 7 contrôles de la Partie 2 n'est pas
testée ici) puis vérifie EN BASE et DANS MINIO, comme le jury, et non d'après ce que l'API affirme.
Chaque lot reçoit un `batch_id` neuf : le script peut être relancé.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import sys
import time
import uuid
from types import SimpleNamespace

sys.path.insert(0, "/srv")

from minio.error import S3Error  # noqa: E402
from psycopg_pool import AsyncConnectionPool  # noqa: E402

from app import hklib, integrity, storage  # noqa: E402
from app import main as api  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'OK ' if ok else 'ÉCHEC'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
    return ok


def fresh(path: str) -> dict:
    batch = json.load(open(path))
    batch = copy.deepcopy(batch)
    batch["batch_id"] = str(uuid.uuid4())
    batch["key_fingerprint"] = hklib.key_fingerprint(batch["public_key"])
    return batch


async def make_app():
    settings = api.Settings()
    pool = AsyncConnectionPool(settings.db_dsn, min_size=2, max_size=20, open=False)
    await pool.open(wait=True)
    from minio import Minio
    state = SimpleNamespace(
        settings=settings, db=pool, metrics=api.metrics,
        node_up={n: True for n in storage.NODES},
        integrity=integrity.IntegrityState(),
        minio={n: Minio(api.MINIO_HOSTS[n], access_key=settings.minio_user, secret_key=settings.minio_password,
                        secure=False, http_client=api._minio_http_client()) for n in storage.NODES},
    )
    return SimpleNamespace(state=state)


async def q(app, sql, params=()):
    async with app.state.db.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


def versions(app, node, key):
    return [o for o in app.state.minio[node].list_objects(storage.BUCKET, prefix=key, include_version=True)
            if o.object_name == key]


async def main() -> int:
    app = await make_app()
    hmac_key = app.state.settings.hmac_key

    # --- 1. lots du corpus ---------------------------------------------------------
    stored = []
    for name in ("01-normal-batch.json", "02-mixed-security-batch.json", "03-secret-leak-batch.json"):
        batch = fresh(f"/kit/{name}")
        t0 = time.perf_counter()
        result = await storage.store_batch(app, batch, batch["pow_difficulty"])
        elapsed = time.perf_counter() - t0
        check(f"store_batch {name}", result["replication"] == {"n1": "ok", "n2": "ok", "n3": "ok"},
              f"{elapsed * 1000:.0f} ms, réplication {result['replication']}")
        check(f"N1/N2/N3 écrits en < 5 s ({name})", elapsed < 5, f"{elapsed:.3f} s")
        stored.append((name, batch, result))

    for name, batch, result in stored:
        bid = batch["batch_id"]
        row = (await q(app, "SELECT previous_hash, current_hash, merkle_root, event_count, storage, created_at,"
                            " source_module, pow_nonce, pow_difficulty, payload_hash FROM custody WHERE batch_id = %s",
                       (bid,)))[0]
        prev, current, root, count, info, created_at, module, nonce, diff, phash = row
        check(f"racine Merkle recalculée à la main ({name})",
              root == hklib.merkle_root(hklib.merkle_leaves(batch["logs"])))
        check(f"current_hash recalculé à la main ({name})",
              current == hklib.custody_hash(prev, bid, phash, root, created_at, module, nonce, diff))
        n_events = (await q(app, "SELECT count(*) FROM events WHERE batch_id = %s", (bid,)))[0][0]
        check(f"1 ligne custody + {len(batch['logs'])} events ({name})", n_events == len(batch["logs"]) == count)

        # aucune donnée personnelle ni secret en clair : en base et dans les 3 MinIO
        plain = set()
        for log in batch["logs"]:
            plain.update({log["src_ip"], log["dst_ip"], log["subject_id"], log["actor"]})
        ev_text = json.dumps(await q(app, "SELECT * FROM events WHERE batch_id = %s", (bid,)), default=str)
        leaks = [v for v in plain if v and v in ev_text]
        check(f"aucune IP/subject_id/actor en clair dans events ({name})", not leaks, f"fuites: {leaks[:3]}")
        check(f"aucun secret HKDEV dans events ({name})", "HKDEV" not in ev_text)
        for node in storage.NODES:
            data = await storage.get_object(app, node, info[node]["key"], info[node].get("version_id"))
            text = data.decode()
            check(f"{node} : SHA-256 = custody ({name})", hklib.sha256_hex(data) == info[node]["sha256"])
            node_leaks = [v for v in plain if v and v in text]
            check(f"{node} : aucune donnée personnelle ni secret en clair ({name})",
                  not node_leaks and "HKDEV" not in text, f"fuites: {node_leaks[:3]}")
        for node in ("n2", "n3"):
            manifest = json.loads(await storage.get_object(app, node, info[node]["manifest_key"]))
            check(f"{node} : manifeste (racine, payload_hash, hash objet) ({name})",
                  manifest["merkle_root"] == root and manifest["payload_hash"] == phash
                  and manifest["object_sha256"] == info["n1"]["sha256"])

    # --- 2. rejeu : 409 sans aucune écriture MinIO -----------------------------------
    name, batch, _ = stored[0]
    key = f"batches/{batch['batch_id']}.json"
    before = {n: len(versions(app, n, key)) for n in storage.NODES}
    try:
        await storage.store_batch(app, copy.deepcopy(batch), batch["pow_difficulty"])
        check("rejeu -> DuplicateBatchError", False, "aucune exception")
    except storage.DuplicateBatchError:
        check("rejeu -> DuplicateBatchError", True)
    after = {n: len(versions(app, n, key)) for n in storage.NODES}
    check("rejeu : aucune nouvelle version MinIO", before == after, f"{before} -> {after}")

    # --- 3. 30 lots en parallèle : la chaîne n'a aucune branche -------------------------
    base = "/kit/01-normal-batch.json"
    parallel = [fresh(base) for _ in range(30)]
    t0 = time.perf_counter()
    outcomes = await asyncio.gather(*(storage.store_batch(app, b, b["pow_difficulty"]) for b in parallel),
                                    return_exceptions=True)
    errors = [type(o).__name__ for o in outcomes if isinstance(o, Exception)]
    check("30 lots en parallèle acceptés", not errors, f"{time.perf_counter() - t0:.2f} s, erreurs: {errors[:3]}")
    rows = await q(app, "SELECT previous_hash, current_hash, batch_id::text, payload_hash, merkle_root, created_at,"
                        " source_module, pow_nonce, pow_difficulty FROM custody ORDER BY seq")
    ok, _ = integrity.verify_custody_rows(rows, hklib.GENESIS_HASH)
    parents = [r[0] for r in rows]
    check("chaîne de garde complète intacte, sans branche", ok and len(parents) == len(set(parents)),
          f"{len(rows)} maillons")

    # --- 4. WORM : suppression refusée sur N2/N3, même en root ---------------------------
    _, batch, _ = stored[1]
    info = (await q(app, "SELECT storage FROM custody WHERE batch_id = %s", (batch["batch_id"],)))[0][0]
    for node in ("n2", "n3"):
        try:
            app.state.minio[node].remove_object(storage.BUCKET, info[node]["key"], version_id=info[node]["version_id"])
            check(f"{node} : suppression de version refusée (WORM)", False, "suppression acceptée !")
        except S3Error as exc:
            check(f"{node} : suppression de version refusée (WORM)", True, exc.code)

    # --- 5. pirate silencieux : 1 octet modifié dans N1 -> détecté et réparé -------------
    await integrity.run_pass(app)  # passage de référence
    _, batch, _ = stored[2]
    info = (await q(app, "SELECT storage FROM custody WHERE batch_id = %s", (batch["batch_id"],)))[0][0]
    key = info["n1"]["key"]
    good = await storage.get_object(app, "n1", key)
    bad = bytearray(good)
    bad[len(bad) // 2] ^= 0x01
    app.state.minio["n1"].put_object(storage.BUCKET, key, io.BytesIO(bytes(bad)), len(bad))
    t0 = time.perf_counter()
    summary = await integrity.run_pass(app)
    pass_s = time.perf_counter() - t0
    now_n1 = await storage.get_object(app, "n1", key)
    n2_copy = await storage.get_object(app, "n2", info["n2"]["key"], info["n2"]["version_id"])
    check("corruption N1 détectée en un passage", summary.get("incidents", 0) >= 1, json.dumps(summary))
    check("N1 identique octet pour octet à N2 après réparation", now_n1 == n2_copy, f"passage {pass_s:.2f} s")
    inc = await q(app, "SELECT status, resolved_at IS NOT NULL FROM integrity_incidents WHERE object_key = %s"
                       " ORDER BY id DESC LIMIT 1", (key,))
    check("incident enregistré et clos (restored)", inc and inc[0] == ("restored", True), str(inc))
    aud = await q(app, "SELECT action, result FROM audit_log WHERE details->>'object_key' = %s ORDER BY seq", (key,))
    check("audit : integrity_incident puis restore/success",
          ("integrity_incident", "failed") in aud and ("restore", "success") in aud, str(aud))
    check("détection < 15 s (intervalle 10 s + durée du passage)",
          min(app.state.settings.integrity_interval_s, 10) + pass_s < 15, f"10 + {pass_s:.2f} s")

    # --- 6. N2 indisponible pendant l'ingestion, puis rattrapage (simulé côté API) --------
    app.state.node_up["n2"] = False
    batch = fresh(base)
    t0 = time.perf_counter()
    result = await storage.store_batch(app, batch, batch["pow_difficulty"])
    check("N2 « en panne » : ingestion sans erreur, N2 en attente",
          result["replication"] == {"n1": "ok", "n2": "pending", "n3": "ok"},
          f"{(time.perf_counter() - t0) * 1000:.0f} ms, {result['replication']}")
    app.state.node_up["n2"] = True
    await asyncio.sleep(2.1)  # le rattrapage ignore les lots de moins de 2 s (écriture en cours)
    summary = await integrity.run_pass(app)
    info = (await q(app, "SELECT storage, integrity_status FROM custody WHERE batch_id = %s",
                    (batch["batch_id"],)))[0]
    n2 = info[0]["n2"]
    data = await storage.get_object(app, "n2", n2["key"], n2.get("version_id"))
    check("N2 revenu : objet recopié et vérifié",
          n2["status"] == "ok" and hklib.sha256_hex(data) == n2["sha256"] and info[1] == "valid",
          json.dumps({"replicated": summary.get("replicated"), "pending": summary.get("pending")}))

    # --- 7. chaînes, statut, métriques -------------------------------------------------
    integrity_state = app.state.integrity
    integrity_state.last_full_chain_at = 0
    await integrity.run_pass(app)
    check("hk_chain_valid custody = 1 et audit = 1",
          integrity_state.custody_valid is True and integrity_state.audit_valid is True,
          f"custody={integrity_state.custody_valid} audit={integrity_state.audit_valid}")
    status = await storage.get_storage_status(app)
    check("/storage/status : 3 nœuds sains, N2/N3 COMPLIANCE",
          all(status["nodes"][n]["healthy"] for n in storage.NODES)
          and status["nodes"]["n2"]["object_lock_mode"] == "COMPLIANCE"
          and status["nodes"]["n3"]["object_lock_mode"] == "COMPLIANCE",
          json.dumps({n: status["nodes"][n].get("object_lock_mode") for n in storage.NODES}))
    istatus = await integrity.get_status(app)
    check("/integrity/status répond", istatus["incidents"]["restored"] >= 1, json.dumps(istatus["incidents"]))

    await app.state.db.close()
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n=== D1 : {len(RESULTS) - len(failed)}/{len(RESULTS)} contrôles réussis ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

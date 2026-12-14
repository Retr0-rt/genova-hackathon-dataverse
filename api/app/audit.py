"""Journal d'audit chaîné — PARTAGÉ entre la Partie 4 (incidents d'intégrité,
restaurations) et la Partie 5 (recherche forensique, refus, déchiffrement,
export, effacement). Une seule implémentation du chaînage pour que les deux
parties n'en inventent pas chacune la leur.

Formule imposée par SUJET.md (identique à la chaîne de garde dans sa logique) :
    current_hash = SHA256(previous_hash + contenu de la ligne)

Règle absolue : `details` ne doit JAMAIS contenir de donnée personnelle en
clair (pas d'IP réelle, pas de subject_id réel, pas de fragment de free_text).
Les appelants ne doivent y mettre que des pseudonymes, des identifiants
techniques (batch_id, log_id, node...) ou des compteurs.
"""

from __future__ import annotations

import json
from typing import Any

from . import hklib


async def append_audit_entry(
    app,
    *,
    action: str,
    result: str,
    role: str | None = None,
    case_id: str | None = None,
    reason: str | None = None,
    details: dict[str, Any] | None = None,
) -> str:
    """Ajoute une ligne chaînée à `audit_log` et renvoie son `current_hash`.

    Un verrou consultatif de transaction sérialise la prise de tête de chaîne
    (comme pour `custody`) : deux appels concurrents ne peuvent pas produire
    deux lignes avec le même `previous_hash`. (`SELECT ... LIMIT 1 FOR UPDATE`
    ne suffit pas : après l'attente, Postgres renvoie l'ancienne dernière ligne.)
    """
    details = details or {}
    payload = {
        "action": action,
        "result": result,
        "role": role,
        "case_id": case_id,
        "reason": reason,
        "details": details,
    }
    line = hklib.canonical_json(payload).decode("utf-8")

    async with app.state.db.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('hk2026:audit_head'))")
            cur = await conn.execute(
                "SELECT current_hash FROM audit_log ORDER BY seq DESC LIMIT 1"
            )
            row = await cur.fetchone()
            previous_hash = row[0] if row else hklib.GENESIS_HASH
            current_hash = hklib.sha256_hex((previous_hash + line).encode("utf-8"))
            await conn.execute(
                "INSERT INTO audit_log (action, role, case_id, reason, result, details,"
                " previous_hash, current_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (action, role, case_id, reason, result, json.dumps(details, ensure_ascii=False),
                 previous_hash, current_hash),
            )
    m = getattr(app.state, "metrics", None)
    if m is not None:
        m.audit_entries.labels(action=action, result=result).inc()
    return current_hash


async def verify_chain(app) -> bool:
    """Recalcule toute la chaîne `audit_log` et renvoie True si elle est intacte.

    Utilisé pour alimenter `hk_chain_valid{chain="audit"}` (tableau de bord G).
    """
    previous_hash = hklib.GENESIS_HASH
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "SELECT action, result, role, case_id, reason, details, previous_hash, current_hash"
            " FROM audit_log ORDER BY seq ASC"
        )
        async for action, result, role, case_id, reason, details, prev, current in cur:
            if prev != previous_hash:
                return False
            payload = {"action": action, "result": result, "role": role, "case_id": case_id,
                       "reason": reason, "details": details}
            line = hklib.canonical_json(payload).decode("utf-8")
            expected = hklib.sha256_hex((prev + line).encode("utf-8"))
            if expected != current:
                return False
            previous_hash = current
    return True


async def read_access_entries(app, *, limit: int, offset: int, action: str | None = None,
                              result: str | None = None, case_id: str | None = None) -> list[dict[str, Any]]:
    """Lecture filtrée et paginée ; case_id est déjà pseudonymisé par le contrôleur."""
    if not 1 <= limit <= 100 or offset < 0 or offset + limit > 1_000:
        raise ValueError("invalid audit pagination")
    clauses, values = [], []
    for column, value in (("action", action), ("result", result), ("case_id", case_id)):
        if value is not None:
            clauses.append(f"{column} = %s")
            values.append(value)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    async with app.state.db.connection() as conn:
        cur = await conn.execute(
            "SELECT seq, at, action, role, case_id, reason, result, details, previous_hash, current_hash"
            " FROM audit_log" + where + " ORDER BY seq DESC LIMIT %s OFFSET %s", (*values, limit, offset),
        )
        rows = await cur.fetchall()
    columns = ("seq", "at", "action", "role", "case_id", "reason", "result", "details", "previous_hash", "current_hash")
    entries = [dict(zip(columns, row)) for row in rows]
    for entry in entries:
        entry["at"] = entry["at"].isoformat()
    return entries

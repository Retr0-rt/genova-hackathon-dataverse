"""Partie 5 : politique d'accès, indépendante du stockage et de l'audit.

Le contrôleur HTTP doit journaliser toute décision via le module d'audit partagé
AVANT de rendre des données. Ce module n'écrit pas dans audit_log et ne déchiffre
rien : il donne un plan d'accès vérifiable au contrôleur.
"""

from __future__ import annotations

import hmac
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from .hklib import pseudonym

MAX_PAGE_SIZE = 100
MAX_SEARCH_DEPTH = 1_000
EXPORT_RECORDS_PER_WINDOW = 1_000
EXPORT_WINDOW_SECONDS = 60.0
MAX_ACTIVE_CLIENTS = 4_096


class AccessSettings(Protocol):
    hmac_key: str
    jury_token: str
    approval_a: str
    approval_b: str


class AccessDenied(Exception):
    """Refus à auditer ; ne contient aucun en-tête, secret ou identifiant brut."""

    def __init__(self, cause: str, status_code: int = 403):
        super().__init__("request denied")
        self.cause = cause
        self.status_code = status_code


class AccessNotConfigured(RuntimeError):
    """Le contrôleur doit répondre 503, sans contourner la protection."""


@dataclass(frozen=True)
class SearchAccess:
    query: str
    query_kind: str
    offset: int
    limit: int
    decrypt: bool
    audit_detail: dict[str, str | int | bool]


@dataclass
class _Budget:
    reservations: deque[tuple[float, int]] = field(default_factory=deque)
    total: int = 0

    def expire(self, now: float, window: float) -> None:
        while self.reservations and now - self.reservations[0][0] >= window:
            _, amount = self.reservations.popleft()
            self.total -= amount


class ExportLimiter:
    """Fenêtre glissante, partagée par les requêtes d'un même processus.

    Une réservation compte la taille demandée, même si la recherche rend moins
    de lignes. Les clients sont des HMAC de l'IP de connexion, jamais les IP brutes.
    Un déploiement multi-processus devra remplacer ce quota par un quota partagé.
    """

    def __init__(
        self,
        records: int = EXPORT_RECORDS_PER_WINDOW,
        window: float = EXPORT_WINDOW_SECONDS,
        max_clients: int = MAX_ACTIVE_CLIENTS,
        clock: Callable[[], float] = time.monotonic,
    ):
        if records < 1 or max_clients < 1 or window <= 0 or not math.isfinite(window):
            raise ValueError("invalid export budget")
        self.records = records
        self.window = window
        self.max_clients = max_clients
        self._clock = clock
        self._lock = threading.Lock()
        self._clients: dict[str, _Budget] = {}

    def reserve(self, client_pseudo: str, count: int) -> None:
        if not re.fullmatch(r"[0-9a-f]{16}", client_pseudo):
            raise ValueError("a client HMAC is required")
        if type(count) is not int or not 1 <= count <= MAX_PAGE_SIZE:
            raise AccessDenied("export")
        with self._lock:
            now = self._clock()
            budget = self._clients.get(client_pseudo)
            if budget is None:
                if len(self._clients) >= self.max_clients:
                    for key, candidate in list(self._clients.items()):
                        candidate.expire(now, self.window)
                        if not candidate.reservations:
                            del self._clients[key]
                    if len(self._clients) >= self.max_clients:
                        raise AccessDenied("export", 429)
                budget = _Budget()
            else:
                budget.expire(now, self.window)
            if budget.total + count > self.records:
                raise AccessDenied("export", 429)
            budget.reservations.append((now, count))
            budget.total += count
            self._clients[client_pseudo] = budget


def _matches(provided: str | None, expected: str) -> bool:
    # compare_digest sur bytes accepte aussi une entrée Unicode hostile.
    return bool(expected) and provided is not None and hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    )


class ForensicAccessPolicy:
    def __init__(self, settings: AccessSettings, limiter: ExportLimiter | None = None):
        if not settings.hmac_key:
            raise AccessNotConfigured("HMAC key is required")
        self.settings = settings
        self.limiter = limiter if limiter is not None else ExportLimiter()

    @staticmethod
    def _headers(headers: Mapping[str, str]) -> dict[str, str]:
        return {key.lower(): value for key, value in headers.items()}

    def audit_context(
        self, headers: Mapping[str, str], peer_ip: str, query: str = ""
    ) -> dict[str, str | int | bool]:
        """N'inclut jamais la justification, le dossier, l'IP ou la requête en clair."""
        values = self._headers(headers)
        return {
            "client_pseudo": pseudonym(self.settings.hmac_key, "client|" + peer_ip),
            "case_pseudo": pseudonym(
                self.settings.hmac_key, "case|" + values.get("x-hk-case-id", "").strip()
            ),
            "reason_pseudo": pseudonym(
                self.settings.hmac_key, "reason|" + values.get("x-hk-reason", "").strip()
            ),
            "query_pseudo": pseudonym(self.settings.hmac_key, "query|" + query),
        }

    @staticmethod
    def _investigator(values: Mapping[str, str], case_required: bool) -> None:
        if values.get("x-hk-role") != "investigator":
            raise AccessDenied("role")
        if case_required:
            if not values.get("x-hk-case-id", "").strip():
                raise AccessDenied("case")
            if not 20 <= len(values.get("x-hk-reason", "").strip()) <= 300:
                raise AccessDenied("reason")

    def _approvals(self, values: Mapping[str, str], required: bool) -> bool:
        a = values.get("x-hk-approval-a")
        b = values.get("x-hk-approval-b")
        if not required and a is None and b is None:
            return False
        if not self.settings.approval_a or not self.settings.approval_b:
            raise AccessNotConfigured("two configured approvals are required")
        first_matches = _matches(a, self.settings.approval_a)
        second_matches = _matches(b, self.settings.approval_b)
        if not (first_matches and second_matches):
            raise AccessDenied("approval")
        return True

    @staticmethod
    def _query(query: str) -> tuple[str, str]:
        query = query.strip()
        if re.fullmatch(r"[0-9a-fA-F]{16}", query):
            return query.lower(), "pseudonym"
        if re.fullmatch(r"[0-9a-fA-F]{64}", query):
            return query.lower(), "hash"
        try:
            value = UUID(query)
        except (ValueError, AttributeError):
            raise AccessDenied("query", 422) from None
        if str(value) != query.lower():
            raise AccessDenied("query", 422)
        return str(value), "uuid"

    def authorize_search(
        self,
        headers: Mapping[str, str],
        peer_ip: str,
        query: str,
        page: int = 1,
        limit: int = MAX_PAGE_SIZE,
    ) -> SearchAccess:
        values = self._headers(headers)
        self._investigator(values, case_required=True)
        decrypt = self._approvals(values, required=False)
        normalized_query, query_kind = self._query(query)
        if type(page) is not int or type(limit) is not int or page < 1 or limit < 1:
            raise AccessDenied("pagination", 422)
        if limit > MAX_PAGE_SIZE or page * limit > MAX_SEARCH_DEPTH:
            raise AccessDenied("export")
        context = self.audit_context(values, peer_ip, normalized_query)
        self.limiter.reserve(str(context["client_pseudo"]), limit)
        context.update({"decrypt": decrypt, "limit": limit, "offset": (page - 1) * limit})
        return SearchAccess(
            query=normalized_query,
            query_kind=query_kind,
            offset=(page - 1) * limit,
            limit=limit,
            decrypt=decrypt,
            audit_detail=context,
        )

    def authorize_erasure(self, headers: Mapping[str, str]) -> None:
        values = self._headers(headers)
        if not self.settings.jury_token:
            raise AccessNotConfigured("erasure token is required")
        scheme, _, token = values.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not _matches(token, self.settings.jury_token):
            raise AccessDenied("authorization")
        self._approvals(values, required=True)

    def authorize_audit(self, headers: Mapping[str, str]) -> None:
        self._investigator(self._headers(headers), case_required=False)

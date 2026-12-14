"""Masquage des secrets (Partie 3) contre les 5 gabarits du générateur
(`KIT/generator-dev/hk2026_generator.py:SECRET_LEAK_TEMPLATES`).

But : aucun secret factice (marqueur `HKDEV`) ne doit survivre au masquage,
et chaque famille `token|password|cookie|key` doit être comptée au moins une
fois sur l'échantillon correspondant, pour `hk_secret_redactions_total{kind}`.

Depuis votre dossier d'équipe : python -m pytest api/tests -q
"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.storage import redact_secrets  # noqa: E402

# Repris tel quel de KIT/generator-dev/hk2026_generator.py:SECRET_LEAK_TEMPLATES
SECRET_LEAK_TEMPLATES = (
    "debug: Authorization: Bearer HKDEV-token-{n}-eyJhbGciOiJIUzI1NiJ9",
    "login failed for admin password=HKDEV-pass-{n}!",
    "upstream error, Cookie: session_id=HKDEV-cookie-{n}; Path=/; HttpOnly",
    "config dump api_key=HKDEV-apikey-{n}-sk_test_51Hx",
    "stack trace -----BEGIN PRIVATE KEY----- HKDEV-privkey-{n} -----END PRIVATE KEY-----",
)


@pytest.mark.parametrize("template", SECRET_LEAK_TEMPLATES)
def test_no_secret_marker_survives(template: str) -> None:
    text = template.format(n=1234)
    masked, counts = redact_secrets(text)
    assert "HKDEV" not in masked, f"fuite de secret : {masked!r}"
    assert sum(counts.values()) >= 1, "aucune famille comptée pour ce gabarit"


def test_redaction_kinds_cover_all_four() -> None:
    seen_kinds: set[str] = set()
    for template in SECRET_LEAK_TEMPLATES:
        _, counts = redact_secrets(template.format(n=1))
        seen_kinds.update(counts)
    assert seen_kinds == {"token", "password", "cookie", "key"}


def test_normal_text_untouched() -> None:
    text = "Opération locale terminée"
    masked, counts = redact_secrets(text)
    assert masked == text
    assert counts == {}


def test_multiple_secrets_in_one_event_all_redacted() -> None:
    text = "Bearer HKDEV-token-1 then password=HKDEV-pass-2 and Cookie: session_id=HKDEV-cookie-3"
    masked, counts = redact_secrets(text)
    assert "HKDEV" not in masked
    assert counts == {"token": 1, "password": 1, "cookie": 1}


def _official_detector():
    """Motif du détecteur officiel du kit, lu tel quel dans `postgres-queries.yaml`
    (PostgreSQL `~*` = insensible à la casse ; la syntaxe utilisée est compatible avec `re`)."""
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "monitoring/exporters/postgres-queries.yaml"
    if not path.exists():
        pytest.skip("monitoring/ absent de cette copie")
    match = re.search(r"content_masked ~\* '([^']+)'", path.read_text(encoding="utf-8"))
    assert match, "motif du détecteur introuvable"
    return re.compile(match.group(1), re.IGNORECASE)


@pytest.mark.parametrize("template", SECRET_LEAK_TEMPLATES)
def test_masked_output_never_triggers_official_detector(template: str) -> None:
    """Notre marqueur ne doit pas être pris pour un secret (faux positif du tableau G)."""
    detector = _official_detector()
    masked, _ = redact_secrets(template.format(n=1234))
    assert not detector.search(masked), f"faux positif du détecteur officiel : {masked!r}"
    assert "[REDACTED:" in masked


def test_official_detector_still_catches_a_real_leak() -> None:
    """Garde-fou : le test ci-dessus n'est pas vide de sens, le détecteur voit bien un vrai secret."""
    assert _official_detector().search("password=HKDEV-leak-1")

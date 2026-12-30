"""
index_language.py — Which language the character-index text (series / names) is in.

Group Characters and Rename Characters let the user pick:

    "no"      the character indexes are not used (no hints, no local resolving)
    <code>    one of the languages in assets/i18n/ (``en_us`` — the default — ``ja_jp`` ...)

The indexes store each series title / character name per language; `localized` picks
the requested one and falls back to English, then to whatever is there.
"""

from __future__ import annotations

from collections.abc import Mapping

from kkafio.core.logger import logger

NO = "no"
DEFAULT_LANGUAGE = "en_us"


# ---------------------------------------------------------------------------
# Which languages exist
# ---------------------------------------------------------------------------

def available_languages() -> list[str]:
    """Every language in assets/i18n/ (English first, then alphabetical)."""
    from kkafio.core.paths import ASSETS_DIR
    try:
        codes = {p.stem.lower() for p in (ASSETS_DIR / "i18n").glob("*.json")}
    except OSError:
        codes = set()
    codes.add(DEFAULT_LANGUAGE)
    return sorted(codes, key=lambda c: (c != DEFAULT_LANGUAGE, c))


def choices() -> list[str]:
    """Every value of the setting: ``no``, then the languages."""
    return [NO, *available_languages()]


def _normalise(value: object) -> str:
    return str(value or "").strip().lower().replace("-", "_")


def resolve(setting: object, tag: str) -> str | None:
    """The language to use for the character indexes, or None to not use them.

    `setting` is the option's value: ``no`` or a language code. An empty or unknown value
    falls back to English.
    """
    value = _normalise(setting) or DEFAULT_LANGUAGE
    if value == NO:
        logger.info(tag, "Character index language: none — the character indexes are not used.")
        return None
    if value not in available_languages():
        logger.warning(tag, f"Unknown character index language '{setting}' — using {DEFAULT_LANGUAGE}.")
        value = DEFAULT_LANGUAGE
    logger.info(tag, f"Character index language: {value}")
    return value


# ---------------------------------------------------------------------------
# Picking a language's text out of an index entry
# ---------------------------------------------------------------------------

def localized(values: Mapping[str, str], lang: str | None) -> str:
    """`values` maps a language code to text. The requested language if it has some,
    else English, else the first non-empty one, else ""."""
    for code in (lang or DEFAULT_LANGUAGE, DEFAULT_LANGUAGE):
        text = values.get(code)
        if text:
            return text
    return next((v for v in values.values() if v), "")

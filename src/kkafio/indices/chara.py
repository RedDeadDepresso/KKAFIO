"""
chara.py — The character lookup Group Characters and Rename Characters use.

Combines the gacha-game index (gacha, higher priority) with the anime, games, vtubers index
(agv). Both degrade to "no help" when unavailable, so this does too.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import zip_longest

from kkafio.cards.chara import key_norm
from kkafio.cards.chara.hair_color import UNKNOWN, hair_conflicts
from kkafio.indices import gacha, agv
from kkafio.indices.agv import DOMINANCE, MAX_HINTS, Candidate

__all__ = ["Candidate", "MAX_HINTS", "RESOLVE_CANDIDATES", "available", "supports", "refresh", "lookup", "lookup_ex",
           "card_hair", "decide", "narrow", "hints", "canonical_series"]

SINGLE_NAME_MAX_FAMILIES = 3   # hints() drops a one-name-part match that fits this many franchises or more
RESOLVE_CANDIDATES = 50      # how many index matches Resolve Locally weighs (the LLM hints only show 5)


def available() -> bool:
    return gacha.available() or agv.available()


def supports(lang: str) -> bool:
    """True if either index holds text in `lang`; otherwise its hints come back in English."""
    return gacha.supports(lang) or agv.supports(lang)


def refresh(tag: str) -> None:
    """Update the downloadable (gacha and anime, games, vtubers) indexes. Never raises; offline just uses the caches."""
    gacha.refresh(tag)
    agv.refresh(tag)


def _dominant(cands: list[Candidate]) -> bool:
    """True if the first candidate is the only one, or beats the next by DOMINANCE x score."""
    return bool(cands) and (len(cands) == 1 or cands[0].score >= DOMINANCE * max(cands[1].score, 1))


def card_hair(key: str) -> str:
    """The hair colour name of a key_of() string ("" if it has none)."""
    hair = key_norm.split_key(key)[4]
    return hair.removesuffix(" hair") if hair.endswith(" hair") else ""


def _fill(kept: Candidate, other: Candidate) -> Candidate:
    """`kept` with what only `other`, the same character listed again, knows."""
    if kept.birth_month is None and other.birth_month is not None:
        kept = replace(kept, birth_month=other.birth_month, birth_day=other.birth_day)
    if not kept.hair and other.hair:
        kept = replace(kept, hair=other.hair)
    return kept


def _lookup_exact(key: str, lang: str | None, limit: int) -> list[Candidate]:
    lists = [list(gacha.lookup(key, lang, limit)), list(agv.lookup(key, lang, limit))]
    ordered: list[Candidate] = [lst.pop(0) for lst in lists if _dominant(lst)]
    ordered += [c for pair in zip_longest(*lists) for c in pair if c is not None]
    out: list[Candidate] = []
    where: dict[tuple[str, tuple[str, ...]], int] = {}
    for cand in ordered:
        k = (cand.name.casefold(), tuple(s.casefold() for s in cand.series[:1]))
        if k not in where:
            where[k] = len(out)
            out.append(cand)
        else:
            out[where[k]] = _fill(out[where[k]], cand)    # the same character from the other index
    return out


def _dedupe_series(cands: list[Candidate]) -> list[Candidate]:
    """Same name + same franchise listed once (Blue Archive / Blue Archive The Animation ...)."""
    out: list[Candidate] = []
    where: dict[tuple[str, str], int] = {}
    for c in cands:
        k = (norm_name(c), _family(c))
        if k not in where:
            where[k] = len(out)
            out.append(c)
        else:
            out[where[k]] = _fill(out[where[k]], c)
    return out


def _family(c: Candidate) -> str:
    """The franchise of a candidate, spin-off suffixes folded away."""
    return (c.series[0] if c.series else "").casefold().split(":")[0].split(" the animation")[0].strip()


def norm_name(c: Candidate) -> str:
    from kkafio.indices.text import norm
    return norm(c.lastname + c.firstname) or norm(c.name)


def _prefer(cands: list[Candidate], prior: list[str]) -> list[Candidate]:
    """Stable-sort candidates from the franchise(s) the key itself names to the front."""
    if not prior:
        return cands
    def hit(c: Candidate) -> int:
        s = " ".join(c.series).casefold()
        return 0 if any(p in s for p in prior) else 1
    return sorted(cands, key=hit)


_FUZZY_CUTOFF = 0.9


def _all_name_forms() -> list[str]:
    """Every normalised name form either index can be searched by, sorted (built once)."""
    global _forms_cache
    a, g = agv._load(), gacha._load()
    stamp = (id(a), id(g))          # a swapped / re-downloaded index is a new object
    if _forms_cache is None or _forms_cache[0] != stamp:
        forms: set[str] = set()
        if a:
            forms.update(a["names"])
        if g:
            forms.update(g.names)
        _forms_cache = (stamp, sorted(forms))
    return _forms_cache[1]


_forms_cache: tuple[tuple[int, int], list[str]] | None = None


def reset_cache() -> None:
    """Forget the sorted name list (after an index file was swapped or re-downloaded)."""
    global _forms_cache
    _forms_cache = None


def _fuzzy_keys(key: str, limit: int = 3) -> list[str]:
    """Synthetic keys for index names that are a close misspelling of the card's name
    (Aesland Morrigan -> Aensland Morrigan). Only names sharing the first two letters are
    compared, so it stays cheap and never matches an unrelated name."""
    from bisect import bisect_left
    from difflib import get_close_matches
    from kkafio.indices.text import norm
    toks = key_norm.name_tokens(key)
    if not toks:
        return []
    forms = _all_name_forms()
    out: list[str] = []
    for joined in ("".join(toks), "".join(reversed(toks))):
        q = norm(joined)
        if len(q) >= 2 and any(ord(c) > 0x2E80 for c in q):
            # a longer name that starts with the card's: 巡音 -> 巡音ルカ. Only when few names do.
            lo = bisect_left(forms, q)
            pref = []
            while lo < len(forms) and forms[lo].startswith(q) and len(pref) <= 3:
                if len(forms[lo]) <= len(q) + 3 and forms[lo] != q:
                    pref.append(forms[lo])
                lo += 1
            if 0 < len(pref) <= 3:
                out += [f"{m} |  |  | - | -" for m in pref if f"{m} |  |  | - | -" not in out]
        if len(q) < 6:
            continue
        lo = bisect_left(forms, q[:2])
        hi = bisect_left(forms, q[:1] + chr(ord(q[1]) + 1)) if q[1].isascii() else len(forms)
        bucket = [f for f in forms[lo:hi] if abs(len(f) - len(q)) <= 3]
        for m in get_close_matches(q, bucket, n=limit, cutoff=_FUZZY_CUTOFF):
            k = f"{m} |  |  | - | -"
            if k not in out:
                out.append(k)
    return out


def lookup_ex(key: str, lang: str | None = None, limit: int = MAX_HINTS, fallback: bool = False
              ) -> tuple[tuple[Candidate, ...], str]:
    """`lookup` plus how the candidates were found: "exact" (the key as written), "pair"
    (a cleaned / reordered / respelled last+first), "single" (one name part only) or "fuzzy"
    (a close misspelling, or a longer name starting with it); "" when nothing was found.

    fallback=False tries only the key as written - what Resolve Locally needs, since a lone
    candidate there is taken as the character. fallback=True also tries key_norm's cleaned
    variants and the fuzzy matches, which is only good enough to give the LLM hints."""
    prior = key_norm.franchise_prior(key)
    hair = card_hair(key)
    # with a hair colour to sort by, look further than `limit` so a match isn't cut off first
    wanted, limit = limit, max(limit, RESOLVE_CANDIDATES) if hair else limit
    out, kind = _lookup_exact(key, lang, limit), "exact"
    if fallback and not out:
        for variant in key_norm.name_variants(key):
            out = _lookup_exact(variant, lang, limit)
            if out:
                kind = "single" if variant.startswith(" | ") else "pair"
                break
    if fallback and not out:
        for variant in _fuzzy_keys(key):
            out = _lookup_exact(variant, lang, limit)
            if out:
                kind = "fuzzy"
                break
    if not out:
        return (), ""
    out = _dedupe_series(out)
    if hair:        # stable: the index order stays among candidates the colour doesn't tell apart
        out = sorted(out, key=lambda c: hair_conflicts(hair, c.hair))
    return tuple(_prefer(out, prior)[:wanted]), kind


def lookup(key: str, lang: str | None = None, limit: int = MAX_HINTS, fallback: bool = False
           ) -> tuple[Candidate, ...]:
    """Up to `limit` (MAX_HINTS) candidates for a key_of() string, names and series in `lang`.

    Candidates from the franchise the key names (Arknights, FGO, KKUTS = Umamusume, ...) are
    listed first, then those whose hair colour can be the card's before those whose colour can't.
    fallback: see lookup_ex.

    The two indexes' scores are not comparable, so they are merged rather than sorted: an
    index whose best candidate clearly dominates its own others goes first (gacha before
    the anime, games, vtubers index), then the rest alternate gacha / anime, games, vtubers, each index's list most popular first. That
    way neither index can crowd the other out of the list. The same name + series from
    both indexes is listed once.
    """
    return lookup_ex(key, lang, limit, fallback)[0]


def decide(cands, birth: tuple[int | None, int | None], hair: str = "") -> Candidate | None:
    """The one candidate that is the card's character, or None if it can't be told.

    A single candidate is the character whatever the birthday; among several it is the one whose
    birthMonth and birthDay are the card's.

    If the birthday doesn't settle it (none or several match), the card's hair colour may: it
    picks a candidate only if that one's colour fits and every other one has a known colour that
    doesn't (one without a colour could be the character). Not tried when the candidate list is
    full, as there may be more that weren't listed."""
    if len(cands) == 1:
        return cands[0]
    matched = [c for c in cands if birth[0] is not None and birth == (c.birth_month, c.birth_day)]
    if len(matched) == 1:
        return matched[0]
    if hair in ("", UNKNOWN) or (not matched and len(cands) >= RESOLVE_CANDIDATES):
        return None
    possible = [c for c in (matched or cands) if not hair_conflicts(hair, c.hair)]
    return possible[0] if len(possible) == 1 and possible[0].hair else None


def narrow(key: str, births, lang: str | None = None) -> list[Candidate]:
    """The candidates that are the character of every card with this key (`births`: their
    (birthMonth, birthDay)s), or [] if any of those cards can't be decided."""
    cands = lookup(key, lang, limit=RESOLVE_CANDIDATES)
    out: list[Candidate] = []
    for birth in births:
        c = decide(cands, birth, card_hair(key)) if cands else None
        if c is None:
            return []
        if c not in out:
            out.append(c)
    return out


def adaptive_hints(cands, prior: list[str] | None = None, cap: int = MAX_HINTS) -> list[Candidate]:
    """Pick how many of the candidates are worth sending to the LLM.

    - the key names a franchise and some candidates are from it: those (at most 3);
    - every candidate is from one franchise: 2 (the rest only repeat it);
    - two franchises: 3;
    - more: up to `cap`, one candidate per franchise first (the most popular), so an ambiguous
      name shows the different characters it could be instead of the same one several times.
    """
    cands = list(cands)
    if prior:
        from_prior = [c for c in cands if any(p in " ".join(c.series).casefold() for p in prior)]
        if from_prior:
            return from_prior[:3]
    families: dict[str, Candidate] = {}
    for c in cands:
        families.setdefault(_family(c), c)
    total = 2 if len(families) <= 1 else 3 if len(families) == 2 else cap
    picked = list(families.values())[:total]
    for c in cands:                                   # fill up with the next most popular
        if len(picked) >= total:
            break
        if c not in picked:
            picked.append(c)
    return picked[:total]


def _same_name_two_scripts(toks: list[str]) -> bool:
    """True for a name written twice, once in Latin and once in CJK letters ("Hoshino | 星野",
    "Iori | 伊织"): then a match on either spelling is the whole name, not a namesake."""
    cjk = [any(ord(ch) > 0x2E80 for ch in t) for t in toks]
    return any(cjk) and not all(cjk)


def _with_matching_surname(key: str, cands, lang: str | None) -> tuple[Candidate, ...]:
    """Of candidates found through one name part only, those whose surname is also the card's
    other name part (Yuuki | Asuna -> "Yuki, Asuna"): spelled alike, or equal in the other
    language of the index (渕上 | コトネ -> "Fuchigami, Kotone"). The rest are namesakes."""
    from difflib import SequenceMatcher
    from kkafio.indices.text import norm
    toks = [norm(t) for t in key_norm.name_tokens(key)]
    others = {"ja_jp": None}
    for other in ("ja_jp", "en_us"):
        if other != (lang or agv.DEFAULT_LANGUAGE) and supports(other):
            others[other] = lookup_ex(key, other, limit=MAX_HINTS * 2, fallback=True)[0]
    out = []
    for i, c in enumerate(cands):
        surnames = {norm(c.lastname)} | {norm(o[i].lastname) for o in others.values()
                                         if o and len(o) == len(cands)}
        surnames.discard("")
        # kanji variants (渕上 / 淵上) share only half their characters, so CJK needs a looser bar
        if any(SequenceMatcher(None, t, sn).ratio() >= (0.5 if any(ord(ch) > 0x2E80 for ch in t) and len(t) >= 2 else 0.8)
               for t in toks for sn in surnames):
            out.append(c)
    return tuple(out)


def hints(key: str, lang: str | None = None) -> list[str]:
    """`lookup` (with the fallbacks) as the strings handed to the LLM, e.g.
    ["Tohsaka, Rin (Fate/stay night)"]; how many depends on how ambiguous the name is
    (see adaptive_hints).

    Dropped: a match on only one part of a two-part name that fits SINGLE_NAME_MAX_FAMILIES (3) or more
    different franchises (the given name Kana or Sana on its own) - it is noise, and worse than no hint.
    When nothing is found but the key itself names a franchise (KKUTS, Nikke, ...), that
    franchise is the hint."""
    prior = key_norm.franchise_prior(key)
    cands, kind = lookup_ex(key, lang, limit=MAX_HINTS * 2, fallback=True)
    toks = key_norm.name_tokens(key)
    if kind == "single" and len(toks) >= 2 and not _same_name_two_scripts(toks):
        fits_prior = any(any(p in " ".join(c.series).casefold() for p in prior) for c in cands)
        if len({_family(c) for c in cands}) >= SINGLE_NAME_MAX_FAMILIES and not fits_prior:
            cands = _with_matching_surname(key, cands, lang)
    if not cands:
        series = key_norm.franchise_series(key)
        return [f"? ({series})"] if series else []
    return [c.hint for c in adaptive_hints(cands, prior)]


def canonical_series(name: str, lang: str | None = None) -> str:
    """Snap a series name (in any language) to its canonical title in `lang`: gacha titles
    first, then the anime, games, vtubers index's series; anything neither knows is returned untouched."""
    return gacha.snap_series(name, lang) or agv.canonical_series(name, lang)

"""
key_norm.py — Clean up the noisy name fields of a chara key, so that

  * the character indexes can be searched with several plausible spellings of a name
    (`name_variants`), and
  * keys that are really the same character (different outfit / creator tag / version /
    field order) are sent to the LLM once (`collapse_keys` / `expand_response`).

Pure text helpers; nothing here reads a card or an index.
"""

from __future__ import annotations

import re
import unicodedata

from kkafio.indices.text import norm

# Creator / version / outfit noise found in card names.
_PAREN = re.compile(r"[(（\[【][^)）\]】]*[)）\]】]")
_STRAY = re.compile(r"[()（）\[\]【】]")
_CREATOR_PREFIX = re.compile(r"^(?:ltsuki|fin|sp|re|by)[_.\s:]+", re.I)
_NOISE_WORDS = re.compile(
    r"\b(?:kkuts|kkeye|kk_eye|by\.?hexieyin|hexieyin|dlc|swimsuit|switsuit|bunny\s*girl|maid|idol|"
    r"mmd|ver\.?|version|nozo|new|n|re|rfl|\d+(?:\.\d+)*|v\d+(?:\.\d+)*|a\d{2})\b", re.I)
_NOISE_CJK = re.compile(r"半成品|配布用?|配布|泳装|水着|旗袍|大人|幼|初期|部屋着|恐怖")
_JUNK_NICKS = {norm(x) for x in (
    "ちかりん", "chikarin", "老婆", "そうちゃん", "xd", "waifu", "wife", "chikarin xd")}
_ARTIFACT = re.compile(r"https?://\S+")
_SPLIT_CJK = re.compile(r"(?<=[A-Za-z])\s+(?=[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af])")


_CJK = r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_GLUED_PREFIX = re.compile(rf"^(?:(?i:p5r?|nikke|pj|alc)|a\d{{2}}|[A-Za-z0-9]{{1,6}}(?=[{_CJK}]))(?=[{_CJK}A-Z])")
_GLUED_SUFFIX = re.compile(rf"(?<=[{_CJK}])[A-Za-z0-9.]{{1,8}}$")


def clean_field(s: str) -> str:
    """One name field without creator/version/outfit tags, URLs and stray brackets."""
    s = unicodedata.normalize("NFKC", s or "")
    s = _ARTIFACT.sub(" ", s)
    s = _PAREN.sub(" ", s)
    s = _STRAY.sub(" ", s)
    s = _CREATOR_PREFIX.sub("", s.strip())
    s = re.sub(r"(?i)^ltsuki_", "", s)
    s = _NOISE_CJK.sub(" ", s)
    s = re.sub(r"(?i)(?<=[\u3040-\u9fff])(?:re\.?|v?\d+(?:\.\d+)*|[nN])(?![A-Za-z])", " ", s)
    s = _NOISE_WORDS.sub(" ", s)
    s = re.sub(r"[_]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .-_/")
    # pack / game / costume tags glued to a CJK name: ALC綾波, Nikkeアリス, 清姫S2, 初音ミクMMJ, ディズィーMMD
    s = _GLUED_PREFIX.sub("", s)
    s = _GLUED_SUFFIX.sub("", s)
    return s


def split_key(key: str) -> tuple[str, str, str, str, str]:
    parts = [p.strip() for p in key.split(" | ")]
    parts += [""] * (5 - len(parts))
    return tuple(parts[:5])          # last, first, nick, personality, hair


def _tokens(field: str) -> list[str]:
    field = _SPLIT_CJK.sub(" ", clean_field(field))
    return [t for t in field.split() if norm(t)]


def name_tokens(key: str) -> list[str]:
    """Cleaned word tokens of last + first (nickname only when those are empty)."""
    last, first, nick, *_ = split_key(key)
    toks = _tokens(last) + _tokens(first)
    if not toks and norm(nick) not in _JUNK_NICKS:
        toks = _tokens(nick)
    return toks


def _viable(form: str) -> bool:
    """Single-token fallback searches must be specific enough not to match random mononyms."""
    n = norm(form)
    if not n:
        return False
    cjk = any(ord(c) > 0x2E80 for c in n)
    return len(n) >= (2 if cjk else 4)


# Romanisation differences between card names and the indexes.
SPELLING_ALIASES: dict[str, tuple[str, ...]] = {
    "mashu": ("mash",), "artoria": ("altria", "arturia"), "altoria": ("altria", "artoria"),
    "jeanne": ("joan",), "darc": ("d'arc",), "souji": ("sōji",), "musashi": ("miyamoto musashi",),
    "kyrielight": ("kirielight",), "nightingale": ("nightingale",), "yamada": (),
}


SPELLING_ALIASES.update({"lillith": ("lilith",), "illya": ("illyasviel",), "aesland": ("aensland",)})

# Whole-name aliases: the sorted, normalised name tokens of a card -> the names the indexes use.
NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "einzbern|illyasviel": ("Illyasviel von Einzbern",),
    "einzbern|illya": ("Illyasviel von Einzbern",),
    "alya|kujou": ("Alisa Mikhailovna Kujou", "Alisa Kujou"),
    "alisa|kujou": ("Alisa Mikhailovna Kujou",),
    "biscotti|millhiore": ("Millhiore F. Biscotti",),
    "mu|viletta": ("Viletta Vadim",),
    "d'arc|jeanne": ("Jeanne d'Arc", "Joan of Arc"),
    "alter|jeanne": ("Jeanne d'Arc Alter",),
    "okita|souji": ("Okita Souji", "Okita Sōji"),
}


def _vowel_forms(tok: str) -> list[str]:
    """Romanisation length variants of an ASCII name: Hyuga -> Hyuuga, Ukyo -> Ukyou,
    Yuhi / Yūhi -> Yuuhi, Tendo -> Tendou. The indexes spell long o/u out ('ou', 'uu')
    where cards write a macron or nothing."""
    base = "".join(c for c in unicodedata.normalize("NFD", tok) if not unicodedata.combining(c))
    low = base.casefold()
    if not low.isascii() or not low.isalpha():
        return [base] if base != tok else []
    forms: list[str] = []

    def add(f: str) -> None:
        if f != low and f not in forms:
            forms.append(f)
    if base != tok:
        forms.append(low)
    for i, ch in enumerate(low):
        if ch in "ou" and not (i + 1 < len(low) and low[i + 1] in "ou") and not (i and low[i - 1] in "ou"):
            add(low[:i + 1] + ("u" if ch == "o" else "u") + low[i + 1:])   # o -> ou, u -> uu
    add(re.sub(r"o(?![ou])", "ou", low))
    add(re.sub(r"u(?![u])", "uu", low))
    return forms[:8]


def _spellings(tok: str) -> list[str]:
    n = tok.casefold()
    out = [tok, *SPELLING_ALIASES.get(n, ())]
    if n.isascii() and n.endswith("u") and len(n) >= 5:       # Mashu -> Mash, Haru -> ...
        out.append(tok[:-1])
    out += _vowel_forms(tok)
    return list(dict.fromkeys(out))


def name_variants(key: str) -> list[str]:
    """Synthetic 'last | first | nick | - | -' keys to try, best first, without duplicates.

    The original key is NOT included (the caller tries it first). Variants: the cleaned
    last/first pair, the pair in the other order, every cleaned field on its own, and the
    pieces of a field that mixes scripts ("Kurumi 时崎狂三" -> "Kurumi", "时崎狂三")."""
    last, first, nick, *_ = split_key(key)
    cl, cf, cn = clean_field(last), clean_field(first), clean_field(nick)
    toks = name_tokens(key)
    out: list[tuple[str, str]] = []

    def add(a: str, b: str = "") -> None:
        if (a, b) not in out and (a or b):
            out.append((a, b))

    if cl and cf:
        add(cl, cf)
    if len(toks) >= 2:
        add(toks[0], " ".join(toks[1:]))
        add(" ".join(toks[1:]), toks[0])
    sig = "|".join(sorted(norm(t) for t in toks))
    for alias in NAME_ALIASES.get(sig, ()):
        add(alias)
    if len(toks) >= 2:
        for a in _spellings(toks[0])[:10]:
            for b in _spellings(toks[1])[:10]:
                if (a, b) != (toks[0], toks[1]):
                    add(a, b)
                    add(b, a)
    elif len(toks) == 1:
        for a in _spellings(toks[0])[1:]:
            add("", a)
    singles = []
    for f in (cf, cl, cn):
        if f and norm(f) not in _JUNK_NICKS:
            singles.append(f)
    singles += toks
    for s in singles:
        if _viable(s):
            add("", s)
    return [f"{a} | {b} |  | - | -" for a, b in out]


# --- franchise prior -------------------------------------------------------

FRANCHISE_TOKENS: dict[str, str] = {
    "arknights": "arknights", "明日方舟": "arknights", "アクナイ": "arknights",
    "nikke": "nikke", "胜利女神": "nikke",
    "fgo": "fate", "fate": "fate", "페그오": "fate",
    "fire emblem": "fire emblem", "engage": "fire emblem",
    "星穹铁道": "star rail", "崩坏": "honkai", "genshin": "genshin", "原神": "genshin",
    "kkuts": "umamusume", "umamusume": "umamusume", "ウマ娘": "umamusume",
    "azur": "azur lane", "碧蓝": "azur lane", "iJN".lower(): "azur lane", "kms": "azur lane",
    "uss": "azur lane", "srt": "blue archive", "blue archive": "blue archive",
    "pokemon": "pok", "ポケモン": "pok",
    "hololive": "vtubers", "kkeye": "vtubers", "kk_eye": "vtubers",
}


# series a franchise token stands for, when the token alone settles it (official English titles)
FRANCHISE_SERIES: dict[str, str] = {
    "umamusume": "Umamusume: Pretty Derby", "nikke": "Goddess of Victory: Nikke",
    "arknights": "Arknights", "star rail": "Honkai: Star Rail", "azur lane": "Azur Lane",
    "genshin": "Genshin Impact", "blue archive": "Blue Archive", "vtubers": "VTubers",
}


def franchise_series(key: str) -> str | None:
    """The one series the raw key's franchise tokens point at, or None (none, or several)."""
    names = {FRANCHISE_SERIES[p] for p in franchise_prior(key) if p in FRANCHISE_SERIES}
    return names.pop() if len(names) == 1 else None


def franchise_prior(key: str) -> list[str]:
    """Lower-case series substrings the raw key points at (e.g. 'arknights')."""
    k = unicodedata.normalize("NFKC", key).casefold()
    seen: list[str] = []
    for tok, series in FRANCHISE_TOKENS.items():
        if re.search(r"(?<![a-z0-9])" + re.escape(tok.casefold()) + r"(?![a-z0-9])", k) or \
                (not tok.isascii() and tok in k):
            if series not in seen:
                seen.append(series)
    return seen


# --- grouping --------------------------------------------------------------

def signature(key: str, include_nick: bool = False) -> str:
    """Order-insensitive identity of a key's *name* (personality and hair ignored).

    include_nick: also count the nickname (cleaned; junk nicknames dropped). Rename Characters
    needs this, since each key gets its own translated nickname."""
    toks = {norm(t) for t in name_tokens(key) if norm(t)}
    if include_nick:
        nick = clean_field(split_key(key)[2])
        if norm(nick) not in _JUNK_NICKS:
            toks.add("\2" + norm(nick))
    return "|".join(sorted(toks))


def collapse_keys(keys, include_nick: bool = False) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Merge keys that name the same character.

    A multi-token name merges whatever the personality/hair; a single-token name (Rosa, Sora,
    Alice - often different characters) only merges when the hair colour matches too.
    Returns (rep_of: {key: representative key}, members: {representative: [all keys]})."""
    groups: dict[str, str] = {}
    rep_of: dict[str, str] = {}
    members: dict[str, list[str]] = {}
    for key in keys:
        sig = signature(key, include_nick)
        if not sig:
            gk = "\0" + key                      # nothing to compare on: stays alone
        else:
            single = sig.count("|") == 0 or (include_nick and sig.count("|") == 1 and "\2" in sig)
            gk = sig + ("\1" + split_key(key)[4] if single else "")
        rep = groups.setdefault(gk, key)
        rep_of[key] = rep
        members.setdefault(rep, []).append(key)
    return rep_of, members


def expand_response(response: dict, members: dict[str, list[str]]) -> dict:
    """Give every member of a group the answer its representative got."""
    out = dict(response)
    for rep, keys in members.items():
        if rep in response:
            for k in keys:
                out.setdefault(k, response[rep])
    return out


def collapse_json(json_str: str, include_nick: bool = False) -> tuple[str, dict[str, list[str]]]:
    """export()'s JSON with one key per character, and {representative: all keys it stands for}."""
    import json
    data = json.loads(json_str)
    _rep_of, members = collapse_keys(list(data), include_nick)
    return json.dumps({rep: data[rep] for rep in members}, indent=4, ensure_ascii=False), members


def expand_json(response: str, members: dict[str, list[str]]) -> str:
    """The LLM's JSON answer with every representative's value copied to the keys it stands for.
    Text that is not a JSON object (fences are tolerated) is returned unchanged."""
    import json
    clean = response.strip()
    if clean.startswith("```"):
        clean = "\n".join(clean.splitlines()[1:])
    if clean.endswith("```"):
        clean = "\n".join(clean.splitlines()[:-1])
    try:
        data = json.loads(clean)
    except json.JSONDecodeError:
        return response
    if not isinstance(data, dict):
        return response
    return json.dumps(expand_response(data, members), ensure_ascii=False)

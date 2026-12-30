"""
agv_series.py — Series titles (with their popularity) for the library dialog's Character tab (suggestions for the
folder a card is sorted into).

It is agv.json without the characters: the series of the anime / visual novel / JRPG index
plus the gacha games, built by https://github.com/RedDeadDepresso/agv-scraper and published
on GitHub Pages as indices/agv_series.json (see docs/developer/reference/data-formats/agv-series-index.md).
That is a lot smaller than agv.json, which the library dialog has no use for.

The file is downloaded on demand and cached as indices/agv_series.json in CONFIG_DIR. The server
is asked at most once an hour, and the index is only downloaded again when its ETag changes (see
kkafio.indices.cache). Everything degrades to "no suggestions from the index" when the file
can't be downloaded and isn't cached.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from kkafio.cards.chara.output_language import localized
from kkafio.core.logger import logger
from kkafio.indices import cache
from kkafio.indices.text import norm

INDEX_FILE = "agv_series.json"
INDEX_URL = f"https://reddeaddepresso.github.io/agv-scraper/indices/{INDEX_FILE}"
INDEX_VERSION = 1

_index_path: Path | None = None


def set_index_path(path: Path | None) -> None:
    """Point at another index file (tests) or back at the cached download (None), and drop the cache."""
    global _index_path
    _index_path = Path(path) if path is not None else None
    _load.cache_clear()


def _path() -> Path:
    if _index_path is not None:
        return _index_path
    return cache.default_dir() / INDEX_FILE


@lru_cache(maxsize=1)
def _load() -> dict | None:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = (isinstance(data, dict) and data.get("version") == INDEX_VERSION
          and isinstance(data.get("langs"), list) and isinstance(data.get("series"), list)
          and isinstance(data.get("aliases"), dict))
    return data if ok else None


def available() -> bool:
    return _load() is not None


def _text(idx: dict, values: list[str], lang: str | None) -> str:
    """One entry of a per-language list (positional, in the order of idx["langs"])."""
    return localized(dict(zip(idx["langs"], values)), lang)


def suggest_series(query: str, lang: str | None = None, limit: int = 8) -> list[str]:
    """Series titles (in `lang`, English where the index has none) that match what the user has
    typed so far, for autocompletion.

    A title matches when the normalised query (see text.norm) is a prefix of, or contained in,
    any of the series' titles or aliases in any language, so "fate" and "フェイト" both find
    Fate/stay night. Prefix matches come first, then the better known series (its `scores`, the
    summed favorites of its characters), then the closer match (the shorter title or alias), then the
    order of the index. An index without `scores` ranks by closeness only. An empty query, or no
    index, gives [].
    """
    idx = _load()
    q = norm(query)
    if not idx or not q:
        return []
    scores = idx.get("scores")
    scores = scores if isinstance(scores, list) else []
    rank: dict[int, tuple[int, int]] = {}          # series id -> (0 prefix / 1 contained, key length)
    for key, sid in idx["aliases"].items():
        if q in key and isinstance(sid, int) and 0 <= sid < len(idx["series"]):
            r = (0 if key.startswith(q) else 1, len(key))
            if rank.get(sid, (2, 0)) > r:
                rank[sid] = r
    out: list[str] = []
    seen: set[str] = set()
    def popularity(i: int) -> int:
        v = scores[i] if i < len(scores) else 0
        return v if isinstance(v, int) and not isinstance(v, bool) else 0

    for sid in sorted(rank, key=lambda i: (rank[i][0], -popularity(i), rank[i][1], i)):
        title = _text(idx, idx["series"][sid], lang)
        if title and title.casefold() not in seen:
            seen.add(title.casefold())
            out.append(title)
            if len(out) >= limit:
                break
    return out


# ---------------------------------------------------------------------------
# Download / cache
# ---------------------------------------------------------------------------

def refresh(tag: str = "AGVSERIES", timeout: float = 30.0, client=None) -> bool:
    """Bring the cached index up to date. Returns True if a usable index exists afterwards.

    The server is only asked if the cached copy was last checked an hour or more ago, with a
    conditional request (ETag), so an unchanged index costs a 304 and no download.
    Any network problem just leaves the cached copy (if any) in use. Never raises.
    """
    path = _path()
    if available() and cache.is_fresh(path):
        logger.info(tag, "Series index was checked recently (cached).")
        return True
    headers = cache.conditional_headers(path) if available() else {}

    own_client = client is None
    try:
        if own_client:
            import httpx
            client = httpx.Client(follow_redirects=True, timeout=timeout)

        try:
            r = client.get(INDEX_URL, headers=headers)
            if r.status_code == 304:
                cache.touch(path)
                logger.info(tag, "Series index is up to date (cached).")
                return available()
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict) or data.get("version") != INDEX_VERSION:
                raise ValueError("unsupported index version "
                                 f"{data.get('version') if isinstance(data, dict) else '?'}")
            cache.save(path, data, r.headers.get("etag"))
        except Exception as e:
            logger.warning(tag, f"Could not download the series index: {e}"
                                + (" — using the cached copy." if available() else ""))
            return available()

        _load.cache_clear()
        idx = _load()
        logger.info(tag, f"Series index downloaded: {len(idx['series']) if idx else 0} series.")
        return available()
    except Exception as e:      # never let an index problem break a task
        logger.warning(tag, f"Series index update failed: {e}")
        return available()
    finally:
        if own_client and client is not None:
            client.close()

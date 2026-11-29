"""Series-only index (agv_series.json): suggestions for the library dialog's Character tab, and its
download / cache (the index itself is built and published by agv-scraper)."""

import json

import pytest

from agv_index import make_series_index
from index_cache import age, read_meta
from kkafio.indices import agv_series
from kkafio.indices.text import norm


@pytest.fixture
def index_file(tmp_path):
    p = tmp_path / "agv_series.json"
    p.write_text(json.dumps(make_series_index(), ensure_ascii=False), encoding="utf-8")
    agv_series.set_index_path(p)
    yield p
    agv_series.set_index_path(None)


def test_urls_and_default_path():
    from kkafio.core.paths import CONFIG_DIR
    assert agv_series.INDEX_URL == "https://reddeaddepresso.github.io/agv-scraper/indices/agv_series.json"
    agv_series.set_index_path(None)
    assert agv_series._path() == CONFIG_DIR / "indices" / "agv_series.json"


def test_suggest_prefix_then_contained(index_file):
    assert agv_series.suggest_series("fate") == ["Fate/stay night"]
    assert agv_series.suggest_series("FATE/") == ["Fate/stay night"]          # case and punctuation don't matter
    assert agv_series.suggest_series("night") == ["Fate/stay night"]          # contained, not a prefix
    assert agv_series.suggest_series("sword art online ii") == ["Sword Art Online"]


def test_suggest_prefix_beats_a_closer_contained_match_and_shorter_wins(tmp_path):
    idx = {"version": 1, "langs": ["en_us"], "series": [["Heroes Online"], ["Online Heroes"], ["Online"]],
           "aliases": {norm("Heroes Online"): 0, norm("Online Heroes"): 1, norm("Online"): 2}}
    p = tmp_path / "agv_series.json"
    p.write_text(json.dumps(idx), encoding="utf-8")
    agv_series.set_index_path(p)
    try:
        assert agv_series.suggest_series("online") == ["Online", "Online Heroes", "Heroes Online"]
        assert agv_series.suggest_series("heroes") == ["Heroes Online", "Online Heroes"]
    finally:
        agv_series.set_index_path(None)


def test_suggest_better_known_series_first_within_a_match_kind(tmp_path):
    idx = {"version": 1, "langs": ["en_us"], "series": [["Online"], ["Online Heroes"], ["Heroes Online"]],
           "scores": [1, 900, 50], "aliases": {norm("Online"): 0, norm("Online Heroes"): 1, norm("Heroes Online"): 2}}
    p = tmp_path / "agv_series.json"
    p.write_text(json.dumps(idx), encoding="utf-8")
    agv_series.set_index_path(p)
    try:
        assert agv_series.suggest_series("online") == ["Online Heroes", "Online", "Heroes Online"]   # prefixes by score, then contained
        idx["scores"] = [1, "x", None]                                    # unusable scores count as 0
        p.write_text(json.dumps(idx), encoding="utf-8")
        agv_series.set_index_path(p)
        assert agv_series.suggest_series("online") == ["Online", "Online Heroes", "Heroes Online"]
    finally:
        agv_series.set_index_path(None)


def test_suggest_language_limit_and_nothing(index_file):
    assert agv_series.suggest_series("bebop", "ja_jp") == ["カウボーイビバップ"]
    assert agv_series.suggest_series("fate", "ja_jp") == ["フェイト/ステイナイト"]
    assert len(agv_series.suggest_series("o", limit=1)) == 1
    assert agv_series.suggest_series("") == [] and agv_series.suggest_series("  ") == []
    assert agv_series.suggest_series("zzzz") == []


def test_unusable_files_give_no_suggestions(tmp_path):
    p = tmp_path / "agv_series.json"
    try:
        agv_series.set_index_path(tmp_path / "missing.json")
        assert not agv_series.available() and agv_series.suggest_series("fate") == []
        for bad in ("not json", json.dumps({"version": 2, "langs": [], "series": [], "aliases": {}}),
                    json.dumps({"version": 1})):
            p.write_text(bad, encoding="utf-8")
            agv_series.set_index_path(p)
            assert not agv_series.available()
    finally:
        agv_series.set_index_path(None)


# ---------------------------------------------------------------------------
# download / cache
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.headers = payload, status, {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _Client:
    """Stands in for httpx.Client: the index URL serving `payload` under ETag `etag` (None = offline)."""

    def __init__(self, etag='"aaa"', payload=None):
        self.etag, self.payload, self.downloads = etag, payload if payload is not None else make_series_index(), 0

    def get(self, url, headers=None):
        assert url == agv_series.INDEX_URL
        if self.etag is None:
            raise OSError("offline")
        if headers and headers.get("If-None-Match") == self.etag:
            return _Resp(None, 304)
        self.downloads += 1
        r = _Resp(self.payload)
        r.headers = {"etag": self.etag}
        return r


@pytest.fixture
def cache(tmp_path):
    p = tmp_path / "indices" / "agv_series.json"
    agv_series.set_index_path(p)
    yield p
    agv_series.set_index_path(None)


def test_refresh_downloads_then_only_when_etag_changes(cache):
    c = _Client('"aaa"')
    assert agv_series.refresh("T", client=c) and agv_series.available()
    assert read_meta(cache)["etag"] == '"aaa"'
    age(cache, 2)
    assert agv_series.refresh("T", client=c) and c.downloads == 1      # 304
    c.etag = '"bbb"'
    age(cache, 2)
    assert agv_series.refresh("T", client=c) and c.downloads == 2
    assert agv_series.suggest_series("fate") == ["Fate/stay night"]


def test_refresh_does_not_ask_again_within_an_hour(cache):
    c = _Client('"aaa"')
    agv_series.refresh("T", client=c)
    c.etag = '"bbb"'
    age(cache, 0.5)
    assert agv_series.refresh("T", client=c) and c.downloads == 1


def test_refresh_offline_uses_cache_or_degrades(cache):
    assert not agv_series.refresh("T", client=_Client(None))
    agv_series.refresh("T", client=_Client('"aaa"'))
    age(cache, 2)
    assert agv_series.refresh("T", client=_Client(None)) and agv_series.suggest_series("fate")


def test_refresh_rejects_a_bad_version_and_keeps_the_cache(cache):
    agv_series.refresh("T", client=_Client('"aaa"'))
    age(cache, 2)
    assert agv_series.refresh("T", client=_Client('"bbb"', {"version": 99}))
    assert read_meta(cache)["etag"] == '"aaa"'

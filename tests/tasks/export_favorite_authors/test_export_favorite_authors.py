"""Export Favorite Authors: the pixiv / pawchive readers and `ExportFavoriteAuthors.run()`.

No network: the sites are `httpx.MockTransport` handlers, and the cookie dialogs are replaced
by fixed sessions. The readers get a ready client, so they are tested directly; the task is
tested through its output file and what it asked the (fake) sites for.
"""

import json
from datetime import datetime, timezone

import httpx
import pytest

from kkafio.core.errors import InputError
from kkafio.services.content_sources.pawchive import access as paw_access
from kkafio.services.content_sources.pawchive import favorites as paw_fav
from kkafio.services.content_sources.pawchive import session as paw_session
from kkafio.services.content_sources.pixiv import following as pxv_fol
from kkafio.services.content_sources.pixiv import session as pxv_session
from kkafio.tasks import export_favorite_authors as efa

PIXIV_SESSION = "12345678_AbCdEf0123456789AbCdEf"
PAWCHIVE_SESSION = "eyJhbGciOiJIUzI1NiJ9.abcdefghijklmnop"


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    """The sites are paced politely; the tests don't need to wait for that."""
    monkeypatch.setattr(pxv_fol, "FOLLOWING_PAGE_DELAY", 0)
    monkeypatch.setattr(paw_access, "PAWCHIVE_PAGE_DELAY", (0, 0))


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_user_id_is_the_number_before_the_underscore():
    assert pxv_fol.user_id_from_session("12345678_AbCd") == "12345678"
    assert pxv_fol.user_id_from_session("AbCd_12345678") is None
    assert pxv_fol.user_id_from_session("12345678") is None
    assert pxv_fol.user_id_from_session("") is None


def test_pixiv_link_is_the_form_kk_authors_stores():
    assert pxv_fol.pixiv_user_link("85712366") == "https://www.pixiv.net/users/85712366"


def test_parse_following_page_tolerates_junk():
    body = {"users": [{"userId": "1"}, {"userId": 2}, {"userId": "x"}, {}, "nope"], "total": 5}
    assert pxv_fol.parse_following_page(body) == (["1", "2"], 5)
    assert pxv_fol.parse_following_page(None) == ([], None)
    assert pxv_fol.parse_following_page({"users": None, "total": "7"}) == ([], None)


def test_parse_favorites_builds_links_and_skips_bad_entries():
    data = [
        {"id": "58585170", "service": "patreon", "name": "A"},
        {"id": "58585170", "service": "patreon", "name": "A again"},        # duplicate
        {"id": "777", "service": "fanbox"},
        {"id": "", "service": "patreon"},                                    # no id
        {"id": "9"},                                                         # no service
        "junk",
    ]
    assert paw_fav.parse_favorites(data) == [
        "https://pawchive.pw/patreon/user/58585170",
        "https://pawchive.pw/fanbox/user/777",
    ]
    assert paw_fav.parse_favorites({"error": "x"}) == []


def test_build_export_shape():
    doc = efa.build_export(["p"], ["w"], datetime(2026, 11, 28, 12, 0, 0, 999, tzinfo=timezone.utc))
    assert doc == {"format": "kkafio-favorite-authors", "version": 1,
                   "exported": "2026-11-28T12:00:00+00:00", "pixiv": ["p"], "pawchive": ["w"]}


# ---------------------------------------------------------------------------
# The readers
# ---------------------------------------------------------------------------

def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _pixiv_handler(public, private=(), calls=None):
    """A fake /ajax/user/<id>/following: 24 per page, total in every response."""
    def handler(request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        if calls is not None:
            calls.append((request.url.path, q))
        users = list(private if q["rest"] == "hide" else public)
        offset, limit = int(q["offset"]), int(q["limit"])
        page = [{"userId": u} for u in users[offset:offset + limit]]
        return httpx.Response(200, json={"error": False, "body": {"users": page, "total": len(users)}})
    return handler


@pytest.mark.anyio
async def test_following_is_paged_until_total():
    import asyncio
    users = [str(1000 + i) for i in range(50)]
    calls = []
    async with _client(_pixiv_handler(users, calls=calls)) as client:
        got = await pxv_fol.fetch_following(client, "42")
    assert got == users
    assert [c[1]["offset"] for c in calls] == ["0", "24", "48"]
    assert all(c[0] == "/ajax/user/42/following" and c[1]["rest"] == "show" for c in calls)


@pytest.mark.anyio
async def test_hidden_asks_for_the_private_list():
    calls = []
    async with _client(_pixiv_handler(["1"], ["2", "3"], calls)) as client:
        got = await pxv_fol.fetch_following(client, "42", hidden=True)
    assert got == ["2", "3"]
    assert calls[0][1]["rest"] == "hide"


@pytest.mark.anyio
async def test_an_empty_follow_list_is_empty_not_an_error():
    async with _client(_pixiv_handler([])) as client:
        assert await pxv_fol.fetch_following(client, "42") == []


@pytest.mark.anyio
async def test_a_pixiv_error_body_raises():
    handler = lambda request: httpx.Response(200, json={"error": True, "message": "login needed", "body": []})
    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="login needed"):
            await pxv_fol.fetch_following(client, "42")


@pytest.mark.anyio
async def test_favorites_hits_the_documented_endpoint():
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(200, json=[{"id": "5", "service": "patreon"}])

    async with _client(handler) as client:
        got = await paw_fav.fetch_favorite_creators(client, paw_access.PawchiveThrottle())
    assert got == ["https://pawchive.pw/patreon/user/5"]
    assert str(seen[0]) == "https://pawchive.pw/api/v1/account/favorites?type=artist"


@pytest.mark.anyio
async def test_favorites_401_raises_for_the_caller_to_report():
    async with _client(lambda r: httpx.Response(401)) as client:
        with pytest.raises(httpx.HTTPStatusError) as err:
            await paw_fav.fetch_favorite_creators(client, paw_access.PawchiveThrottle())
    assert err.value.response.status_code == 401


# ---------------------------------------------------------------------------
# The task
# ---------------------------------------------------------------------------

class _Cfg:
    def __init__(self, out, **cfg):
        self.export_favorite_authors = {"OutputPath": str(out), "Sources": ["Pixiv", "Pawchive"],
                                        "IncludePrivateFollows": True, **cfg}
        self.config_data = {"Core": {}}


class _Log:
    """Records what the task logged, by level."""
    def __init__(self):
        self.lines = {"info": [], "warning": [], "error": [], "success": []}

    def __getattr__(self, level):
        if level == "line":
            return lambda: None
        return lambda tag, msg: self.lines[level].append(msg)


@pytest.fixture
def rig(monkeypatch, tmp_path):
    """Sessions are fixed (None = the dialog was cancelled) and both sites are fakes."""
    state = {"pixiv_session": PIXIV_SESSION, "pawchive_session": PAWCHIVE_SESSION,
             "pixiv_public": ["10", "11"], "pixiv_private": ["12"],
             "pawchive": [{"id": "58585170", "service": "patreon"}],
             "pawchive_status": 200, "requests": [], "prompted": []}

    monkeypatch.setattr(pxv_session, "get_or_prompt",
                        lambda: state["prompted"].append("pixiv") or state["pixiv_session"])
    monkeypatch.setattr(paw_session, "get_or_prompt",
                        lambda: state["prompted"].append("pawchive") or state["pawchive_session"])

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        if request.url.host == "www.pixiv.net":
            return _pixiv_handler(state["pixiv_public"], state["pixiv_private"])(request)
        if request.url.host == "pawchive.pw":
            if state["pawchive_status"] != 200:
                return httpx.Response(state["pawchive_status"])
            return httpx.Response(200, json=state["pawchive"])
        raise AssertionError(f"unexpected request: {request.url}")

    def fake_make_client(cookies=None, cookie_domain=None, extra_headers=None, http2=True):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=extra_headers or {})
        for name, value in (cookies or {}).items():
            client.cookies.set(name, value, domain=cookie_domain or "")
        return client

    monkeypatch.setattr(efa, "make_client", fake_make_client)
    log = _Log()
    monkeypatch.setattr(efa, "logger", log)

    def run(**cfg):
        efa.ExportFavoriteAuthors(_Cfg(tmp_path, **cfg), None).run()
        out = tmp_path / efa.OUTPUT_FILENAME
        return json.loads(out.read_text(encoding="utf-8")) if out.exists() else None

    run.state, run.log, run.out = state, log, tmp_path / efa.OUTPUT_FILENAME
    return run


def _hosts(rig):
    return {r.url.host for r in rig.state["requests"]}


def test_exports_both_sites_into_one_file(rig):
    doc = rig()
    assert doc["format"] == "kkafio-favorite-authors" and doc["version"] == 1
    assert doc["pixiv"] == ["https://www.pixiv.net/users/10",
                            "https://www.pixiv.net/users/11",
                            "https://www.pixiv.net/users/12"]          # public, then private
    assert doc["pawchive"] == ["https://pawchive.pw/patreon/user/58585170"]
    assert not rig.log.lines["error"] and rig.log.lines["success"]


def test_each_cookie_is_sent_only_to_its_own_site(rig):
    rig()
    for request in rig.state["requests"]:
        cookie = request.headers.get("cookie", "")
        if request.url.host == "www.pixiv.net":
            assert f"PHPSESSID={PIXIV_SESSION}" in cookie and "session=" not in cookie.replace("PHPSESSID=", "")
        else:
            assert f"session={PAWCHIVE_SESSION}" in cookie and "PHPSESSID" not in cookie


def test_private_follows_can_be_left_out(rig):
    doc = rig(IncludePrivateFollows=False)
    assert doc["pixiv"] == ["https://www.pixiv.net/users/10", "https://www.pixiv.net/users/11"]
    assert all(dict(r.url.params).get("rest") != "hide" for r in rig.state["requests"])


def test_only_the_selected_site_is_contacted_and_asked_for_a_cookie(rig):
    doc = rig(Sources=["Pawchive"])
    assert doc["pixiv"] == [] and len(doc["pawchive"]) == 1
    assert _hosts(rig) == {"pawchive.pw"}
    assert rig.state["prompted"] == ["pawchive"]


def test_a_cancelled_cookie_dialog_skips_that_site_only(rig):
    rig.state["pixiv_session"] = None
    doc = rig()
    assert doc["pixiv"] == [] and doc["pawchive"] == ["https://pawchive.pw/patreon/user/58585170"]
    assert "pixiv.net" not in "".join(_hosts(rig))
    assert any("pixiv" in m.lower() for m in rig.log.lines["error"])
    assert any("Not exported: Pixiv" in m for m in rig.log.lines["warning"])


def test_a_rejected_pawchive_session_is_reported_and_pixiv_is_still_exported(rig):
    rig.state["pawchive_status"] = 401
    doc = rig()
    assert len(doc["pixiv"]) == 3 and doc["pawchive"] == []
    assert any("pawchive.json" in m for m in rig.log.lines["error"])


def test_no_file_when_no_source_could_be_read(rig):
    rig.state["pixiv_session"] = None
    rig.state["pawchive_status"] = 401
    assert rig() is None
    assert any("Nothing was exported" in m for m in rig.log.lines["error"])


def test_a_site_with_no_favorites_is_a_valid_export(rig):
    rig.state.update(pixiv_public=[], pixiv_private=[], pawchive=[])
    doc = rig()
    assert doc is not None and doc["pixiv"] == [] and doc["pawchive"] == []
    assert not rig.log.lines["error"]


def test_a_rerun_overwrites_the_file(rig):
    rig()
    rig.state["pixiv_public"], rig.state["pixiv_private"] = ["99"], []
    assert rig()["pixiv"] == ["https://www.pixiv.net/users/99"]


def test_no_source_selected_is_an_input_error(rig):
    with pytest.raises(InputError):
        rig(Sources=[])


def test_blank_output_folder_is_an_input_error(rig):
    with pytest.raises(InputError):
        efa.ExportFavoriteAuthors(_Cfg("  "), None).run()


def test_the_output_folder_is_created(rig, tmp_path):
    target = tmp_path / "does" / "not" / "exist"
    efa.ExportFavoriteAuthors(_Cfg(target), None).run()
    assert (target / efa.OUTPUT_FILENAME).is_file()

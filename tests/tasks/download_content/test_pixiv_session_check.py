"""pixiv PHPSESSID: the site check that detects an expired cookie."""

import httpx
import pytest

from kkafio.services.content_sources.pixiv import session as ps

SESSION = "12345678_AbCdEfGhIjKlMnOpQrStUv"


@pytest.mark.parametrize("response, expected", [
    (httpx.Response(200, json={"error": False, "body": {}}), True),
    (httpx.Response(400, json={"error": True, "message": "x"}), False),
    (httpx.Response(401, json={"error": True}), False),
    (httpx.Response(403, json={"error": True}), False),
    (httpx.Response(403, text="<html>blocked</html>"), None),
    (httpx.Response(429, json={"error": True}), None),
    (httpx.Response(503, text="down"), None),
    (httpx.Response(200, json=[]), None),
])
def test_answer_to_verdict(monkeypatch, response, expected):
    monkeypatch.setattr(ps.httpx, "get", lambda *a, **k: response)
    assert ps._is_valid(SESSION) is expected


def test_connection_failure_is_unknown(monkeypatch):
    def fail(*a, **k):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(ps.httpx, "get", fail)
    assert ps._is_valid(SESSION) is None


def test_asks_for_the_private_follows_of_the_cookie_user(monkeypatch):
    seen = {}

    def get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return httpx.Response(200, json={"error": False})

    monkeypatch.setattr(ps.httpx, "get", get)
    ps._is_valid(SESSION)
    assert seen["url"].endswith("/ajax/user/12345678/following")
    assert seen["params"]["rest"] == "hide"
    assert seen["cookies"].get("PHPSESSID", domain=".pixiv.net") == SESSION


def test_an_expired_stored_cookie_is_asked_for_again(monkeypatch):
    import dataclasses

    from kkafio.services.content_sources.shared import session_flow

    new = "12345678_" + "n" * 20
    saved = []

    class Store:
        def load(self):
            return {"session": SESSION}

        def save(self, data):
            saved.append(data["session"])
            return True

    monkeypatch.delenv(ps.ENV_VAR, raising=False)
    monkeypatch.setattr(ps, "SPEC", dataclasses.replace(ps.SPEC, store=Store(),
                                                        is_valid=lambda s: s == new))
    monkeypatch.setattr(session_flow, "_prompt", lambda spec: new)
    assert ps.get_or_prompt() == new
    assert saved == [new]

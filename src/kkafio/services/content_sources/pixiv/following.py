"""pixiv/following.py — The users the logged-in pixiv account follows.

Uses the same /ajax JSON API as the downloader (see ``pixiv/__init__``), authenticated
with the PHPSESSID cookie:

  GET https://www.pixiv.net/ajax/user/<my id>/following?offset=N&limit=24&rest=show|hide

``rest=show`` lists the public follows and ``rest=hide`` the private ones (only the
account's owner can read those). "My id" is the number in front of the underscore of
the PHPSESSID itself, so no extra request is needed to find it.

No UI and no cookie handling in here: the caller supplies a ready client (see
``shared.net.make_client``) and the session value.
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlencode

from kkafio.services.content_sources.shared.net import get_with_retry

PIXIV_URL = "https://www.pixiv.net"
FOLLOWING_PAGE_SIZE = 24        # what pixiv's own "Following" page asks for
FOLLOWING_PAGE_DELAY = 0.5      # s between two pages: this is an account endpoint, be polite


def user_id_from_session(session: str) -> str | None:
    """The numeric user id a PHPSESSID starts with (``12345678_AbCd...``), or None."""
    head, sep, _ = (session or "").partition("_")
    return head if sep and head.isdigit() else None


def pixiv_user_link(user_id: str) -> str:
    """The profile link of a pixiv user, in the form kk-authors stores (no language prefix)."""
    return f"{PIXIV_URL}/users/{user_id}"


def parse_following_page(body) -> tuple[list[str], int | None]:
    """(user ids, total) of one /following response body. Tolerates a malformed body."""
    if not isinstance(body, dict):
        return [], None
    users = body.get("users")
    ids = [str(u["userId"]) for u in users or []
           if isinstance(u, dict) and str(u.get("userId", "")).isdigit()]
    total = body.get("total")
    return ids, total if isinstance(total, int) else None


async def fetch_following(client, user_id: str, *, hidden: bool = False) -> list[str]:
    """Every user id the account follows (public ones, or the private ones when
    `hidden`), in the order pixiv lists them. Raises on an HTTP or API error — an
    expired PHPSESSID shows up as one."""
    ids: list[str] = []
    offset = 0
    while True:
        query = urlencode({
            "offset": offset, "limit": FOLLOWING_PAGE_SIZE,
            "rest": "hide" if hidden else "show", "tag": "", "acceptingRequests": 0, "lang": "en",
        })
        r = await get_with_retry(client, f"{PIXIV_URL}/ajax/user/{user_id}/following?{query}")
        data = r.json()
        if data.get("error"):
            raise RuntimeError(data.get("message") or "pixiv returned an error")
        page, total = parse_following_page(data.get("body"))
        ids += [i for i in page if i not in ids]
        offset += FOLLOWING_PAGE_SIZE
        if not page or (total is not None and offset >= total):
            return ids
        await asyncio.sleep(FOLLOWING_PAGE_DELAY)

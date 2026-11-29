"""pawchive/favorites.py — The creators the logged-in pawchive.pw account has favorited.

  GET https://pawchive.pw/api/v1/account/favorites?type=artist

answers with a JSON list of creators, e.g.
``[{"id": "58585170", "service": "patreon", "name": "...", "faved_seq": 3, ...}]``,
and with 401 when the ``session`` cookie is missing or expired. Each creator's page
is ``https://pawchive.pw/<service>/user/<id>`` (the form ``parse_pawchive_url`` reads).

No UI and no cookie handling in here: the caller supplies a client that already
carries the session cookie, and the run's shared `PawchiveThrottle`.
"""

from __future__ import annotations

from kkafio.services.content_sources.pawchive.access import PawchiveThrottle, pawchive_get
from kkafio.services.content_sources.pawchive.parsing import PAWCHIVE_API_URL, PAWCHIVE_URL

FAVORITES_URL = f"{PAWCHIVE_API_URL}/account/favorites?type=artist"


def pawchive_creator_link(service: str, creator_id: str) -> str:
    """The page of one creator: ``https://pawchive.pw/<service>/user/<id>``."""
    return f"{PAWCHIVE_URL}/{service}/user/{creator_id}"


def parse_favorites(data) -> list[str]:
    """Creator links out of a /account/favorites response, in order and without
    duplicates. Entries without a service or an id are skipped."""
    links: list[str] = []
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, dict):
            continue
        service, creator_id = str(entry.get("service") or "").strip(), str(entry.get("id") or "").strip()
        if service and creator_id:
            link = pawchive_creator_link(service, creator_id)
            if link not in links:
                links.append(link)
    return links


async def fetch_favorite_creators(client, throttle: PawchiveThrottle) -> list[str]:
    """The links of every favorited creator. Raises ``httpx.HTTPStatusError`` on an
    error answer — 401 means the session cookie is not (or no longer) accepted."""
    r = await pawchive_get(client, FAVORITES_URL, throttle)
    return parse_favorites(r.json())

"""
export_favorite_authors.py — Export the authors you follow on pixiv and favorite on
pawchive.pw as one JSON file of profile links.

The file is meant to be dropped into kk-authors (https://reddeaddepresso.github.io/kk-authors/),
which matches the links to its own authors and marks them as favorites:

    {
      "format": "kkafio-favorite-authors",
      "version": 1,
      "exported": "2026-11-28T12:00:00+00:00",
      "pixiv":    ["https://www.pixiv.net/users/85712366", ...],
      "pawchive": ["https://pawchive.pw/patreon/user/58585170", ...]
    }

  * pixiv    -- the accounts the PHPSESSID's account follows (public, and optionally
                private, follows), read from pixiv's /ajax API.
  * pawchive -- the creators favorited on the account behind the pawchive ``session``
                cookie (``GET /api/v1/account/favorites?type=artist``).

Both cookies are the ones Download Contents already stores (see ``pixiv/session.py`` and
``pawchive/session.py``): the stored session is reused, and a dialog asks for one when there
is none. Unlike Download Contents, a missing session is not "continue without a login" here —
a follow list is private — so that source is skipped with an error while the other still runs.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from kkafio.core.errors import InputError
from kkafio.core.logger import logger
from kkafio.services.content_sources.shared.net import make_client
from kkafio.tasks.base_task import BaseTask

TAG = "FAVAUT"
OUTPUT_FILENAME = "kkafio_favorite_authors.json"
FORMAT_NAME = "kkafio-favorite-authors"
FORMAT_VERSION = 1
SOURCES = ("Pixiv", "Pawchive")


def build_export(pixiv: list[str], pawchive: list[str], exported: datetime | None = None) -> dict:
    """The JSON document written to disk."""
    stamp = (exported or datetime.now(timezone.utc)).replace(microsecond=0)
    return {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "exported": stamp.isoformat(),
        "pixiv": pixiv,
        "pawchive": pawchive,
    }


class ExportFavoriteAuthors(BaseTask):
    def __init__(self, config, file_manager):
        super().__init__(config, file_manager)
        cfg = self.config.export_favorite_authors
        self.output_path_str  : str       = str(cfg.get("OutputPath", ""))
        self.sources          : list[str] = list(cfg.get("Sources", list(SOURCES)))
        self.include_private  : bool      = cfg.get("IncludePrivateFollows", True)

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------

    def run(self) -> None:
        sources = [s for s in SOURCES if s in self.sources]
        if not sources:
            raise InputError("No source selected — tick Pixiv and/or Pawchive.", tag=TAG)
        if not self.output_path_str.strip() or self.output_path_str.strip() == ".":
            raise InputError("The output folder is not set.", tag=TAG)
        output_dir = Path(self.output_path_str)

        self.log_start(TAG)
        logger.info(TAG, f"Output folder : {output_dir}")
        logger.info(TAG, f"Sources       : {', '.join(sources)}")
        if "Pixiv" in sources:
            logger.info(TAG, f"Private follows: {self.include_private}")

        # The paste dialogs block, so every session is settled before any request is sent.
        pixiv_session = self._pixiv_session() if "Pixiv" in sources else None
        pawchive_session = self._pawchive_session() if "Pawchive" in sources else None

        pixiv_links: list[str] | None = None
        pawchive_links: list[str] | None = None
        if pixiv_session or pawchive_session:
            pixiv_links, pawchive_links = asyncio.run(
                self._fetch_all(pixiv_session, pawchive_session))

        # None = not fetched (skipped or failed); a source that was fine but has no
        # favorites is an empty list and is not a failure.
        failed = [name for name, links in (("Pixiv", pixiv_links), ("Pawchive", pawchive_links))
                  if name in sources and links is None]
        if len(failed) == len(sources):
            logger.line()
            logger.error(TAG, "Nothing was exported: no source could be read (see above).")
            return

        output_dir.mkdir(parents=True, exist_ok=True)
        out_file = output_dir / OUTPUT_FILENAME
        document = build_export(pixiv_links or [], pawchive_links or [])
        out_file.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")

        logger.line()
        if pixiv_links is not None:
            logger.info(TAG, f"pixiv favorites    : {len(pixiv_links)}")
        if pawchive_links is not None:
            logger.info(TAG, f"pawchive favorites : {len(pawchive_links)}")
        if failed:
            logger.warning(TAG, f"Not exported: {', '.join(failed)} (see above) — "
                                "the file only holds the other source.")
        logger.success(TAG, f"Saved {out_file} — drop it into kk-authors to mark them as favorites.")

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    @staticmethod
    def _pixiv_session() -> str | None:
        import kkafio.services.content_sources.pixiv.session as _pxv
        session = _pxv.get_or_prompt()
        if not session:
            logger.error(TAG, "Skipping pixiv: the list of followed users needs a PHPSESSID.")
        return session

    @staticmethod
    def _pawchive_session() -> str | None:
        import kkafio.services.content_sources.pawchive.session as _paw
        session = _paw.get_or_prompt()
        if not session:
            logger.error(TAG, "Skipping pawchive: the list of favorites needs the session cookie.")
        return session

    # ------------------------------------------------------------------
    # Fetching
    # ------------------------------------------------------------------

    async def _fetch_all(self, pixiv_session: str | None, pawchive_session: str | None
                         ) -> tuple[list[str] | None, list[str] | None]:
        """(pixiv links, pawchive links) — None for a source that was skipped or failed.
        The two sites are independent, so they are read one after the other, not at once."""
        pixiv_links = pawchive_links = None
        if pixiv_session:
            pixiv_links = await self._fetch_pixiv(pixiv_session)
        if pawchive_session:
            pawchive_links = await self._fetch_pawchive(pawchive_session)
        return pixiv_links, pawchive_links

    async def _fetch_pixiv(self, session: str) -> list[str] | None:
        from kkafio.services.content_sources.pixiv import PIXIV_COOKIE_DOMAIN, PIXIV_URL
        from kkafio.services.content_sources.pixiv.following import (
            fetch_following, pixiv_user_link, user_id_from_session)

        user_id = user_id_from_session(session)
        if user_id is None:
            logger.error(TAG, "The pixiv PHPSESSID has no user id in front of its underscore — "
                              "delete pixiv.json to enter a new one.")
            return None

        logger.info(TAG, f"Reading the users followed by pixiv account {user_id}...")
        try:
            async with make_client(cookies={"PHPSESSID": session}, cookie_domain=PIXIV_COOKIE_DOMAIN,
                                   extra_headers={"Referer": PIXIV_URL + "/"}) as client:
                ids = await fetch_following(client, user_id)
                logger.info(TAG, f"  {len(ids)} public follow(s).")
                if self.include_private:
                    try:
                        hidden = await fetch_following(client, user_id, hidden=True)
                        logger.info(TAG, f"  {len(hidden)} private follow(s).")
                        ids += [i for i in hidden if i not in ids]
                    except Exception as exc:
                        logger.warning(TAG, f"  Could not read the private follows: {exc}")
        except Exception as exc:
            logger.error(TAG, f"Could not read the pixiv follow list: {exc}. If the PHPSESSID has "
                              "expired, delete pixiv.json to enter a new one.")
            return None
        return [pixiv_user_link(i) for i in ids]

    async def _fetch_pawchive(self, session: str) -> list[str] | None:
        import httpx
        from kkafio.services.content_sources.pawchive.access import PawchiveThrottle
        from kkafio.services.content_sources.pawchive.favorites import fetch_favorite_creators
        from kkafio.services.content_sources.pawchive.parsing import PAWCHIVE_COOKIE_DOMAIN, PAWCHIVE_URL
        from kkafio.services.content_sources.pawchive.session import USER_AGENT

        logger.info(TAG, "Reading the creators favorited on pawchive.pw...")
        try:
            # Same client settings as Download Contents' pawchive client (it is picky about
            # the User-Agent and HTTP/2), with the account's cookie scoped to pawchive.pw.
            async with make_client(extra_headers={"User-Agent": USER_AGENT,
                                                  "Referer": PAWCHIVE_URL + "/",
                                                  "Accept": "*/*"},
                                   http2=False) as client:
                client.cookies.set("session", session, domain=PAWCHIVE_COOKIE_DOMAIN)
                return await fetch_favorite_creators(client, PawchiveThrottle())
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 401:
                logger.error(TAG, "pawchive.pw does not accept the session cookie (expired?) — "
                                  "delete pawchive.json to enter a new one.")
            else:
                logger.error(TAG, f"Could not read the pawchive favorites: {exc}")
        except Exception as exc:
            logger.error(TAG, f"Could not read the pawchive favorites: {exc}")
        return None

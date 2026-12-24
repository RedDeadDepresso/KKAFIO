"""
pixiv/session.py — Manage the pixiv.net PHPSESSID cookie.

The session is stored in %APPDATA%/KKAFIO/sessions/pixiv.json:
  {
    "session": "<PHPSESSID cookie value>"
  }

Lookup order (same idea as megaloader's Pixiv plugin):
  1. the PIXIV_PHPSESSID environment variable, if set
  2. the stored session file
  3. a dialog asking the user to paste the cookie

The value is checked for the expected shape (``<user id>_<random string>``) and
then against pixiv, by asking for the account's private follow list, which needs
a login as that user. An expired cookie is asked for again. It is not fatal:
public artworks still download without a login, only R-18 / restricted works
need it, so cancelling the dialog means "continue without a session".
"""

from __future__ import annotations

import re

import httpx

from kkafio.core.logger import logger
from kkafio.core.paths import SESSIONS_DIR
from kkafio.core.session_store import SessionStore
from kkafio.services.content_sources.shared.session_flow import SessionSpec, obtain_session

PIXIV_LOGIN_URL = "https://accounts.pixiv.net/login"
ENV_VAR         = "PIXIV_PHPSESSID"

# A PHPSESSID looks like "12345678_AbCdEf0123...": the numeric user id, an
# underscore, then a long random token.
_SESSION_RE = re.compile(r"^\d+_[A-Za-z0-9]{16,}$")


def clean_session(raw: str) -> str:
    """Tidy up whatever the user pasted: strip whitespace/quotes and a leading
    ``PHPSESSID=`` (people often copy the whole ``name=value`` pair)."""
    value = (raw or "").strip().strip("\"'").strip()
    if value.lower().startswith("phpsessid="):
        value = value[len("phpsessid="):].strip().strip("\"'").strip()
    # "PHPSESSID=abc; other=cookie" — keep only the first pair's value.
    return value.split(";", 1)[0].strip()


def looks_valid(session: str) -> bool:
    """True if `session` has the shape of a pixiv PHPSESSID."""
    return bool(_SESSION_RE.match(session or ""))


def _is_valid(session: str) -> bool | None:
    """Check whether pixiv accepts the cookie.

    True / False when pixiv's API answered the question. None when it could not
    be asked or the answer proves nothing (connection failure, rate limit, 5xx,
    a bot block page instead of JSON), so that a good cookie is not thrown away.
    """
    user_id = session.split("_", 1)[0]
    # Scoped to pixiv.net only, like the cookie of the download client.
    cookies = httpx.Cookies()
    cookies.set("PHPSESSID", session, domain=".pixiv.net")
    try:
        r = httpx.get(
            f"https://www.pixiv.net/ajax/user/{user_id}/following",
            params={"offset": 0, "limit": 1, "rest": "hide"},
            cookies=cookies,
            headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
                "Referer": "https://www.pixiv.net/",
            },
            timeout=10,
        )
        error = r.json()["error"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        logger.warning("PXVSES", f"Could not check the PHPSESSID with pixiv: {e}")
        return None

    if error is False and r.status_code == 200:
        return True
    if error is True and r.status_code in (200, 400, 401, 403):
        return False
    logger.warning("PXVSES", f"pixiv returned {r.status_code} while checking the PHPSESSID")
    return None


SPEC = SessionSpec(
    tag="PXVSES",
    label="pixiv PHPSESSID",
    store=SessionStore(SESSIONS_DIR / "pixiv.json", "PXVSES"),
    env_var=ENV_VAR,
    login_url=PIXIV_LOGIN_URL,
    login_hint="Opening pixiv.net — log in, then copy the PHPSESSID cookie value.",
    dialog_key="pixiv",
    clean=clean_session,
    looks_valid=looks_valid,
    cancel_message=("No PHPSESSID provided — continuing without login "
                    "(R-18 / restricted pixiv works will not be accessible)."),
    malformed_message=("That does not look like a PHPSESSID (expected something like "
                       "'12345678_AbCdEf...'). Continuing without login."),
    rejected_message=("pixiv did not accept that PHPSESSID — continuing without login "
                      "(R-18 / restricted pixiv works will not be accessible)."),
    is_valid=_is_valid,
)


def get_or_prompt() -> str | None:
    """Return a PHPSESSID cookie value, or None to continue without a login.

    Uses the environment variable or the stored session when pixiv accepts it
    (or cannot be asked); otherwise opens the browser and asks the user to paste one. Returns None if
    the user cancels or pastes something that is not a working PHPSESSID
    (public artworks can still be downloaded in that case).
    """
    return obtain_session(SPEC)

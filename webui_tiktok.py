"""Checks a TikTok login, and finds where TikTok keeps the account."""

import re

import webui_live  # noqa: F401  (puts src on the import path)
from http_utils.http_client import HttpClient
from utils.custom_exceptions import TikTokRecorderError
from utils.utils import login_cookies

ACCOUNT = "https://www.tiktok.com/passport/web/account/info/?aid=1459"
# TikTok's data centres by their cookie value. A login can count in its own only.
CENTRES = ("eu-ttp2", "no1a", "useast2a", "useast5", "useast1a", "alisg", "maliva")


def clean(session):
    """The value of sessionid_ss, also from a copied name=value."""
    session = session.strip().removeprefix("sessionid_ss=").strip("\"'; ")
    if session and not re.fullmatch(r"[\w%|:.-]{16,}", session):
        raise ValueError(
            "That is not the value of sessionid_ss. It is a long row of letters "
            "and numbers."
        )
    return session


def check(session, proxy=""):
    """(account name, data centre). No name: TikTok refuses the login. None: it
    could not be checked."""
    answered = False
    for centre in CENTRES:
        cookies = login_cookies({"sessionid_ss": session, "tt-target-idc": centre})
        try:
            reply = HttpClient(proxy or None, cookies).req.get(ACCOUNT, timeout=10)
            data = reply.json()["data"]
        # The clients for requests and curl have errors of different kinds.
        except (OSError, ValueError, KeyError, TypeError, TikTokRecorderError):
            break
        if name := data.get("username"):
            return name, centre
        if data.get("name") != "session_expired":
            break
        answered = True
    else:
        return "" if answered else None, None
    return None, None

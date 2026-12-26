import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core import tiktok_api  # noqa: E402
from utils import browser  # noqa: E402
from utils.custom_exceptions import UserLiveError  # noqa: E402

BLOCKED = "<html>Please wait...</html>"


def page(**user):
    others = [{"uniqueId": "someone.else", "roomId": "999"}]
    data = {"Suggested": others, "LiveRoom": {"liveRoomUserInfo": {"user": user}}}
    return (
        f'<script id="SIGI_STATE" type="application/json">{json.dumps(data)}</script>'
    )


def build(monkeypatch, plain, in_browser):
    """An API whose lookup is blocked. Returns it and the pages the browser opened."""
    api = tiktok_api.TikTokAPI.__new__(tiktok_api.TikTokAPI)
    api.BASE_URL, api._proxy = "https://www.tiktok.com", "http://p:1"
    monkeypatch.setattr(api, "_tikrec_get_room_id_signed_url", lambda u: "signed")
    replies = {"signed": BLOCKED, "https://www.tiktok.com/@creator/live": plain}
    api.http_client = SimpleNamespace(
        get=lambda url: SimpleNamespace(text=replies[url])
    )
    opened = []
    monkeypatch.setattr(
        tiktok_api, "load_page", lambda *args: opened.append(args) or in_browser
    )
    return api, opened


def test_blocked_lookup_reads_the_live_page(monkeypatch):
    api, opened = build(monkeypatch, page(uniqueId="Creator", roomId="123"), None)
    assert api.get_room_id_from_user("creator") == "123"
    assert opened == []


def test_blocked_page_is_opened_in_a_browser_with_the_proxy(monkeypatch):
    api, opened = build(monkeypatch, BLOCKED, page(uniqueId="creator", roomId="123"))
    assert api.get_room_id_from_user("creator") == "123"
    assert opened == [("https://www.tiktok.com/@creator/live", "http://p:1")]


def test_offline_user_has_no_room(monkeypatch):
    api, _ = build(monkeypatch, page(uniqueId="creator", roomId=""), None)
    assert api.get_room_id_from_user("creator") is None


@pytest.mark.parametrize("in_browser", [None, BLOCKED, page(uniqueId="x", roomId="1")])
def test_original_error_stays_when_no_page_shows_the_user(monkeypatch, in_browser):
    api, _ = build(monkeypatch, BLOCKED, in_browser)
    with pytest.raises(UserLiveError, match="WAF"):
        api.get_room_id_from_user("creator")


def test_browser_never_goes_around_a_proxy_with_a_password(monkeypatch):
    monkeypatch.setattr(browser, "find_browser", lambda: "chrome")
    monkeypatch.setattr(
        browser.subprocess, "run", lambda *a, **k: pytest.fail("browser started")
    )
    assert browser.load_page("https://x", "http://user:pass@host:1") is None

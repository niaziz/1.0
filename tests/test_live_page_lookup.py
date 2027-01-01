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
    api._room_users, api.WEBCAST_URL = {}, "webcast"
    api.prefer_h264, api.stream_details = False, {}
    monkeypatch.setattr(api, "_tikrec_get_room_id_signed_url", lambda u: "signed")
    replies = {"signed": BLOCKED, "https://www.tiktok.com/@creator/live": plain}
    api.http_client = SimpleNamespace(
        get=lambda url: SimpleNamespace(text=replies[url])
    )
    blocked = SimpleNamespace(text=BLOCKED, json=lambda: json.loads(BLOCKED))
    plain_get = api.http_client.get
    api.http_client.get = lambda url: (
        blocked if url.startswith("webcast") else plain_get(url)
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


@pytest.mark.parametrize(("status", "alive"), [(2, True), (4, False)])
def test_blocked_live_check_reads_the_page(monkeypatch, status, alive):
    html = page(uniqueId="creator", roomId="123", status=status)
    api, _ = build(monkeypatch, BLOCKED, html)
    assert api.is_room_alive(api.get_room_id_from_user("creator")) is alive


def test_blocked_stream_lookup_reads_the_page(monkeypatch):
    nested = (
        r'{"a":"{\"flv\":\"https:\\u002F\\u002Fx.com\\u002Fs_sd.flv?a=1\\u0026b=2\"}"}'
    )
    api, _ = build(monkeypatch, BLOCKED, nested)
    assert api.get_live_urls("123", "creator") == ["https://x.com/s_sd.flv?a=1&b=2"]


def test_stream_urls_of_a_page_are_ranked(monkeypatch):
    names = ("s_sd", "s_hd", "s", "s_uhd")
    links = " ".join(f'"https://x.com/{name}.flv?a=1"' for name in names)
    sound = '"https://x.com/s.flv?a=1&only_audio=1"'
    api, _ = build(monkeypatch, links + sound, None)
    assert api.get_live_urls("123", "creator") == [
        f"https://x.com/{name}.flv?a=1" for name in ("s", "s_uhd", "s_hd", "s_sd")
    ]

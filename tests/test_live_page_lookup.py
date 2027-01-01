import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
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
    api._last_page = (None, 0, "")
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


def test_browser_does_not_wait_for_a_video_without_end(monkeypatch):
    """A page that checks its visitor first, then loads a live video."""
    if not browser.find_browser():
        pytest.skip("needs a browser")
    done = Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            port = self.server.server_address[1]
            video = f"http://pull-x.localhost:{port}/video"
            if self.path == "/live":
                script = "setTimeout(() => location.replace('/real'), 1000)"
                self.wfile.write(f"Please wait<script>{script}</script>".encode())
            elif self.path == "/real":
                script = f"fetch('{video}').then(r => r.text())"
                data = '<script type="application/json">{}</script>'
                self.wfile.write(f"{data}<script>{script}</script>".encode())
            else:
                done.wait(40)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    Thread(target=server.serve_forever, daemon=True).start()
    if getattr(os, "geteuid", lambda: 1)() == 0:  # Chrome wants no root
        popen = browser.subprocess.Popen
        monkeypatch.setattr(
            browser.subprocess,
            "Popen",
            lambda command, **kw: popen(
                [*command[:1], "--no-sandbox", *command[1:]], **kw
            ),
        )
    started = time.monotonic()
    try:
        page = browser.load_page(f"http://127.0.0.1:{server.server_address[1]}/live")
    finally:
        done.set()
        server.shutdown()
    assert page and "application/json" in page
    assert time.monotonic() - started < 15


@pytest.mark.parametrize("answer", [{}, {"data": {"user": {"roomId": ""}}}])
@pytest.mark.parametrize(
    "plain, room",
    [(page(uniqueId="creator", roomId="123"), "123"), (BLOCKED, None)],
)
def test_lookup_without_a_room_is_checked_on_the_page(monkeypatch, answer, plain, room):
    api, opened = build(monkeypatch, plain, None)
    page_get = api.http_client.get
    signed = SimpleNamespace(text=json.dumps(answer), json=lambda: answer)
    api.http_client.get = lambda url: signed if url == "signed" else page_get(url)
    assert (api.get_room_id_from_user("creator") or None) == room
    assert opened == []  # no browser every minute for those who are offline


@pytest.mark.parametrize(
    "status, room, alive", [(2, "123", True), (4, "123", False), (2, "999", False)]
)
def test_live_page_overrules_an_offline_answer(monkeypatch, status, room, alive):
    plain = page(uniqueId="creator", roomId=room, status=status)
    api, opened = build(monkeypatch, plain, None)
    api._room_users["123"] = "creator"
    monkeypatch.setattr(api, "_is_room_alive_in_api", lambda _: False)
    assert api.is_room_alive("123") is alive
    assert opened == []  # no browser every minute for those who are offline


@pytest.mark.parametrize(
    "answer", [{"status_code": 10011, "data": {}}, {"data": {"status": 4}}]
)
def test_streams_come_from_the_page_when_the_api_has_none(monkeypatch, answer):
    api, _ = build(monkeypatch, BLOCKED, None)
    api.http_client.get = lambda url: SimpleNamespace(json=lambda: answer)
    monkeypatch.setattr(api, "_streams_from_page", lambda user: ["x.flv"])
    assert api.get_live_urls("123", "creator") == ["x.flv"]

import asyncio
import http.client
import json
import sys
import time
from base64 import b64encode
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gui_backend as backend  # noqa: E402
import webui  # noqa: E402
import webui_avatars  # noqa: E402
import webui_checker  # noqa: E402
import webui_library  # noqa: E402
import webui_push  # noqa: E402


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A running server. Calling the fixture sends it a request."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text(
        "print('[*] 2026-01-01 10:00:00 - Waiting 1 minutes', flush=True)\n"
        "import time; time.sleep(60)"
    )
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "videos"))
    monkeypatch.setattr(backend, "ROOT", tmp_path)
    for name in ("SETTINGS", "COOKIES", "TELEGRAM"):
        monkeypatch.setattr(backend, name, tmp_path / f"{name}.json")
    monkeypatch.setattr(webui, "WATCHING", tmp_path / "watching.json")
    monkeypatch.setattr(webui_push, "STORE", tmp_path / "push.json")
    monkeypatch.setattr(webui_library, "STORE", tmp_path / "library.json")
    monkeypatch.setattr(webui_avatars, "FOLDER", tmp_path / "avatars")
    monkeypatch.setattr(webui.webui_tiktok, "check", lambda *args: (None, None))
    monkeypatch.setattr(webui.Avatars, "fetch_next", lambda *args: None)
    # Nobody is live, and nobody has to wait for their turn.
    monkeypatch.setattr(webui_checker, "look", lambda *args: False)
    monkeypatch.setattr(webui_checker, "GAP", 0)
    (tmp_path / "videos").mkdir()
    (tmp_path / "videos" / "a_01.mp4").write_bytes(b"0123456789")
    (tmp_path / "secret.mp4").write_bytes(b"secret")

    manager = webui.Manager()
    handler = type("Handler", (webui.Handler,), {"manager": manager})
    http_server = webui.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=http_server.serve_forever, daemon=True).start()

    def request(path, data=None, **headers):
        headers = {key.replace("_", "-"): value for key, value in headers.items()}
        connection = http.client.HTTPConnection(*http_server.server_address, timeout=5)
        if data is None:
            connection.request("GET", path, headers=headers)
        else:
            headers = {"Content-Type": "application/json", **headers}
            connection.request("POST", path, json.dumps(data), headers)
        response = connection.getresponse()
        return response.status, response.read()

    request.manager, request.handler = manager, handler
    request.address = http_server.server_address
    yield request
    manager.shut_down()
    http_server.shutdown()
    http_server.server_close()


def test_other_host_names_need_a_password(server):
    assert server("/api/state")[0] == 200
    assert server("/api/state", Host="evil.example")[0] == 403
    server.handler.password = "päss"
    good = "Basic " + b64encode("me:päss".encode()).decode()
    bad = "Basic " + b64encode(b"me:nope").decode()
    assert server("/api/state")[0] == 401
    assert server("/api/state", Authorization=bad)[0] == 401
    assert server("/api/state", Authorization="Basic é".encode())[0] == 401
    assert server("/api/state", Authorization=good, Host="nas.local")[0] == 200


def test_posts_from_other_websites_are_refused(server):
    assert server("/api/stop-all", {}, Content_Type="text/plain")[0] == 415


@pytest.mark.parametrize(
    "path",
    ["/video/../secret.mp4", "/video/%2e%2e%2fsecret.mp4", "/../webui.py", "/%2e%2e/"],
)
def test_only_finished_videos_and_pages_are_served(server, path):
    assert server(path)[0] == 404


def test_video_ranges(server):
    assert server("/video/a_01.mp4") == (200, b"0123456789")
    assert server("/video/a_01.mp4", Range="bytes=2-4") == (206, b"234")
    assert server("/video/a_01.mp4", Range="bytes=-3") == (206, b"789")
    assert server("/video/a_01.mp4", Range="bytes=50-")[0] == 416


def test_delete(server):
    assert server("/api/delete", {"name": "../secret.mp4"})[0] == 404
    assert server("/api/delete", {"name": "a_01.mp4"})[0] == 200
    assert json.loads(server("/api/state")[1])["videos"] == []


def test_settings_never_show_the_logins(server):
    data = {
        "interval": "3",
        "api_id": "1",
        "api_hash": "h4sh",
        "sessionid_ss": "c00" * 9,
    }
    assert server("/api/settings", data)[0] == 200
    body = server("/api/settings")[1]
    assert b"h4sh" not in body and b"c00" not in body
    shown = json.loads(body)
    assert shown["interval"] == "3"
    assert shown["saved"] == {"sessionid_ss": True, "api_hash": True}
    # A secret that is left out stays.
    assert server("/api/settings", {"interval": "4"})[0] == 200
    assert backend.read_json(backend.TELEGRAM)["api_hash"] == "h4sh"
    assert server("/api/settings", {"interval": "0"})[0] == 400


def test_watching_survives_a_restart_but_not_a_stop(server):
    assert server("/api/start", {"targets": "a b", "mode": "automatic"})[0] == 200
    server("/api/start", {"targets": "c", "mode": "manual"})
    creators = json.loads(server("/api/state")[1])["creators"]
    assert server("/api/stop", {"id": creators[0]["job"]["id"]})[0] == 200
    server.manager.shut_down()

    again = webui.Manager()
    again.resume()
    assert [job.label for job in again.jobs.values()] == ["@b"]
    # Whoever was stopped stays in the list.
    assert set(again.library.creators) == {"@a", "@b", "@c"}
    again.shut_down()


def test_bad_target_starts_nothing(server):
    status, body = server("/api/start", {"targets": "ok a/b", "mode": "manual"})
    assert status == 400 and "not a TikTok username" in json.loads(body)["error"]
    assert not server.manager.jobs


def test_telegram_login_steps(server, monkeypatch):
    from telethon import errors

    class Client:
        def __init__(self, session, api_id, api_hash):
            assert (api_id, api_hash) == (5, "h")

        async def connect(self):
            pass

        disconnect = log_out = connect

        async def is_user_authorized(self):
            return False

        async def send_code_request(self, phone):
            return type("Sent", (), {"phone_code_hash": "hash"})

        async def sign_in(self, phone=None, code=None, password=None, **kwargs):
            if code == "0":
                raise errors.PhoneCodeInvalidError(None)
            if code:
                raise errors.SessionPasswordNeededError(None)

        async def get_me(self):
            return type("Me", (), {"username": "sam", "first_name": "Sam"})

    monkeypatch.setattr("telethon.TelegramClient", Client)

    def step(**data):
        status, body = server("/api/telegram", data)
        return status, next(iter(json.loads(body).values()))

    assert step(phone="+491701234")[0] == 400  # no API ID yet
    server("/api/settings", {"api_id": "5", "api_hash": "h"})
    start = {"targets": "a", "mode": "automatic", "telegram": True}
    assert server("/api/start", start)[0] == 400
    assert step(phone="0123")[0] == 400
    assert step(phone="+491701234") == (200, "code")
    status, error = step(code="0")
    assert status == 400 and "invalid" in error and "caused by" not in error
    assert step(code="1") == (200, "password")
    assert step(password="p") == (200, "done")
    assert json.loads(server("/api/state")[1])["telegram"] == "sam"
    assert server("/api/start", start)[0] == 200
    assert server.manager.library.creators["@a"]["telegram"]
    assert step(logout=True) == (200, "done")
    assert json.loads(server("/api/state")[1])["telegram"] == ""


def test_going_live_alerts_once_per_live(server):
    server("/api/start", {"targets": "a", "mode": "automatic"})
    manager = server.manager
    job = next(iter(manager.jobs.values()))
    for _ in range(2):  # the stream drops and comes back
        job.handle_line("[*] 2026-01-01 10:00:00 - @a is live.")
        job.handle_line("[*] 2026-01-01 10:00:00 - Recording finished: x")
        manager.collect_alerts()
    alerts = json.loads(server("/api/alerts")[1])
    assert [alert["name"] for alert in alerts] == ["@a"]


def test_own_address_works_without_a_password(server):
    assert server("/api/state", Host="berlin.localhost:8080")[0] == 200
    assert server("/api/state", Host="localhost.evil.example")[0] == 403


def test_connection_errors_reach_the_page(server, monkeypatch):
    class Client:
        def __init__(self, *args):
            pass

        async def connect(self):
            raise asyncio.IncompleteReadError(b"", 8)

        async def disconnect(self):
            pass

    monkeypatch.setattr("telethon.TelegramClient", Client)
    server("/api/settings", {"api_id": "5", "api_hash": "h"})
    status, body = server("/api/telegram", {"phone": "0049 170 1234567"})
    assert status == 400 and b"Cannot reach Telegram" in body


def test_bot_writes_when_a_creator_goes_live(server, monkeypatch):
    sent, updates = [], []

    def post(url, json, timeout):
        method = url.rpartition("/")[2]
        if method == "sendMessage":
            sent.append((json["chat_id"], json["text"]))
        result = {"getMe": {"username": "my_bot"}, "getUpdates": updates}
        answer = {"ok": True, "result": result.get(method, {})}
        return SimpleNamespace(json=lambda: answer)

    monkeypatch.setattr(webui.bot.requests, "post", post)
    assert server("/api/bot", {"token": "nope"})[0] == 400
    status, body = server("/api/bot", {"token": "1:a"})
    assert status == 400 and b"press Start" in body
    updates.append({"message": {"chat": {"id": 7, "type": "private"}}})
    assert server("/api/bot", {"token": "1:a"})[0] == 200
    assert json.loads(server("/api/state")[1])["bot"] == "my_bot"
    # Saving the other Telegram settings keeps the bot.
    server("/api/settings", {"api_id": "5", "api_hash": "h"})
    server.manager.alert("@a")
    deadline = time.time() + 5
    while len(sent) < 2 and time.time() < deadline:
        time.sleep(0.01)
    assert sent[1] == (7, "🟢 @a is live\nhttps://www.tiktok.com/@a/live")

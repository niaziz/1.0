from types import SimpleNamespace

import pytest
import requests

from http_utils import http_client
from upload.telegram_bot import TelegramBotNotifier
from utils.custom_exceptions import TikTokRecorderError
from utils.utils import is_termux


def test_proxy_stays_off_stream_session_on_termux(monkeypatch):
    monkeypatch.setattr(http_client, "is_termux", lambda: True)
    monkeypatch.setattr(
        http_client.requests, "get", lambda *a, **k: SimpleNamespace(status_code=200)
    )
    client = http_client.HttpClient("http://127.0.0.1:1")
    assert client.req.proxies and not client.req_stream.proxies


def test_failed_proxy_raises(monkeypatch):
    monkeypatch.setattr(
        http_client.requests, "get", lambda *a, **k: SimpleNamespace(status_code=407)
    )
    with pytest.raises(TikTokRecorderError):
        http_client.HttpClient("http://127.0.0.1:1")


def test_only_termux_counts_as_termux(monkeypatch):
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.delenv("PREFIX", raising=False)
    monkeypatch.setattr("distro.like", lambda: "")  # Debian, Fedora, Arch
    assert not is_termux()
    monkeypatch.setenv("PREFIX", "/data/data/com.termux/files/usr")
    assert is_termux()


def test_bot_token_stays_out_of_errors(monkeypatch):
    def post(url, **kwargs):
        raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

    monkeypatch.setattr("upload.telegram_bot.requests.post", post)
    with pytest.raises(RuntimeError) as error:
        TelegramBotNotifier("SECRET", "1").send_message("hi")
    assert "SECRET" not in str(error.value)
    assert "<token>" in str(error.value)

from types import SimpleNamespace

import pytest

from http_utils import http_client
from utils.custom_exceptions import TikTokRecorderError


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

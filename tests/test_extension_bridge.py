import http.client
import sys
from http.server import HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import extension_bridge  # noqa: E402
from extension_bridge import validate_tiktok_url  # noqa: E402


@pytest.mark.parametrize(
    "url",
    [
        "https://www.tiktok.com/@creator",
        "https://www.tiktok.com/@creator/live",
        "https://www.tiktok.com/@creator/live?lang=en",
    ],
)
def test_validate_tiktok_url_accepts_profile_and_live_urls(url):
    assert validate_tiktok_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        None,
        "http://www.tiktok.com/@creator/live",
        "https://www.tiktok.com.evil.example/@creator/live",
        "https://www.tiktok.com:8443/@creator/live",
        "https://www.tiktok.com/@creator/video/123",
    ],
)
def test_validate_tiktok_url_rejects_non_profile_or_live_urls(url):
    with pytest.raises(ValueError):
        validate_tiktok_url(url)


def test_record_endpoint_starts_recorder_for_authorized_extension(monkeypatch):
    extension_id = "abcdefghijklmnop"
    token = "t" * 64
    process_calls = []
    monkeypatch.setattr(
        extension_bridge.subprocess,
        "Popen",
        lambda command, cwd: process_calls.append((command, cwd))
        or SimpleNamespace(poll=lambda: None),
    )
    server = HTTPServer(
        ("127.0.0.1", 0), extension_bridge.create_handler(extension_id, token)
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
        connection.request(
            "POST",
            "/record",
            body='{"url":"https://www.tiktok.com/@creator/live"}',
            headers={
                "Origin": f"chrome-extension://{extension_id}",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        body = response.read()
        connection.close()

        assert response.status == 202
        assert b"Recorder started" in body
        assert len(process_calls) == 1
        command, cwd = process_calls[0]
        assert command[-3:] == [
            "-url",
            "https://www.tiktok.com/@creator/live",
            "-no-update-check",
        ]
        assert cwd == extension_bridge.PROJECT_ROOT
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_record_endpoint_rejects_request_from_other_origin(monkeypatch):
    process_calls = []
    monkeypatch.setattr(
        extension_bridge.subprocess,
        "Popen",
        lambda *args, **kwargs: process_calls.append((args, kwargs)),
    )
    server = HTTPServer(
        ("127.0.0.1", 0),
        extension_bridge.create_handler("abcdefghijklmnop", "t" * 64),
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
        connection.request(
            "POST",
            "/record",
            body='{"url":"https://www.tiktok.com/@creator/live"}',
            headers={
                "Origin": "https://example.com",
                "Authorization": f"Bearer {'t' * 64}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        response.read()
        connection.close()

        assert response.status == 403
        assert process_calls == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_record_endpoint_rejects_invalid_token(monkeypatch):
    process_calls = []
    extension_id = "abcdefghijklmnop"
    monkeypatch.setattr(
        extension_bridge.subprocess,
        "Popen",
        lambda *args, **kwargs: process_calls.append((args, kwargs)),
    )
    server = HTTPServer(
        ("127.0.0.1", 0), extension_bridge.create_handler(extension_id, "t" * 64)
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
        connection.request(
            "POST",
            "/record",
            body='{"url":"https://www.tiktok.com/@creator/live"}',
            headers={
                "Origin": f"chrome-extension://{extension_id}",
                "Authorization": f"Bearer {'x' * 64}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        response.read()
        connection.close()

        assert response.status == 403
        assert process_calls == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

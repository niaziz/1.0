import json
import sys
from base64 import urlsafe_b64decode
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gui_backend as backend  # noqa: E402
import webui_push  # noqa: E402

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc"


@pytest.fixture
def push(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setattr(webui_push, "STORE", tmp_path / "push.json")
    return webui_push.Push()


def decode(text):
    return urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_the_signature_matches_the_public_key(push):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    header = push.headers(ENDPOINT)["Authorization"]
    token, key = header.removeprefix("vapid t=").split(", k=")
    assert key == webui_push.Push().public_key()  # the same after a restart
    signed, _, signature = token.rpartition(".")
    raw = decode(signature)
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(key)).verify(
        encode_dss_signature(
            int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")
        ),
        signed.encode(),
        ec.ECDSA(hashes.SHA256()),
    )
    claims = json.loads(decode(signed.split(".")[1]))
    assert claims["aud"] == "https://fcm.googleapis.com"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/x",
        "https://localhost/x",
        "https://evilfcm.googleapis.com.example/x",
        "https://notfcm.googleapis.com/x",
    ],
)
def test_only_push_services_are_accepted(push, endpoint):
    with pytest.raises(ValueError):
        push.subscribe(endpoint)


def test_ended_subscriptions_are_forgotten(push, monkeypatch):
    push.subscribe(ENDPOINT)
    push.subscribe(ENDPOINT)
    assert backend.read_json(webui_push.STORE)["endpoints"] == [ENDPOINT]
    gone = SimpleNamespace(status_code=410, ok=False)
    monkeypatch.setattr(webui_push.requests, "post", lambda *a, **k: gone)
    push._send([ENDPOINT])
    assert backend.read_json(webui_push.STORE)["endpoints"] == []

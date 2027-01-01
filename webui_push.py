"""Wakes the browsers that asked for notifications (Web Push, RFC 8030 and 8292).

A push carries no text: the page's service worker fetches the news from this
server itself. So the push services of Google and others never see any names.
"""

import json
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from threading import RLock, Thread
from urllib.parse import urlparse

import requests

import gui_backend as backend
from control import ROOT

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
except ImportError:  # the page then notifies only while it is open
    ec = None

STORE = ROOT / "webui_push.json"
SERVICES = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "notify.windows.com",
    "push.apple.com",
)


def _encode(data):
    return urlsafe_b64encode(data).rstrip(b"=").decode()


class Push:
    def __init__(self):
        self.lock = RLock()

    def _key(self):
        """This server's signing key, made on first use."""
        with self.lock:
            store = backend.read_json(STORE)
            if "key" not in store:
                number = ec.generate_private_key(ec.SECP256R1()).private_numbers()
                store["key"] = _encode(number.private_value.to_bytes(32, "big"))
                backend.write_private_json(STORE, store)
        secret = int.from_bytes(urlsafe_b64decode(store["key"] + "="), "big")
        return ec.derive_private_key(secret, ec.SECP256R1())

    def public_key(self):
        if ec is None:
            return None
        return _encode(
            self._key()
            .public_key()
            .public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )

    def subscribe(self, endpoint):
        url = urlparse(endpoint)
        host = f".{url.hostname}"
        if url.scheme != "https" or not any(host.endswith(f".{s}") for s in SERVICES):
            raise ValueError("This browser's push service is not supported.")
        self._change(endpoint, add=True)

    def unsubscribe(self, endpoint):
        self._change(endpoint, add=False)

    def _change(self, endpoint, add):
        with self.lock:
            store = backend.read_json(STORE)
            others = [e for e in store.get("endpoints", []) if e != endpoint]
            store["endpoints"] = [*others, endpoint] if add else others
            backend.write_private_json(STORE, store)

    def headers(self, endpoint):
        url = urlparse(endpoint)
        claims = {
            "aud": f"{url.scheme}://{url.netloc}",
            "exp": int(time.time()) + 12 * 3600,
            "sub": "mailto:recorder@example.com",
        }
        token = ".".join(
            _encode(json.dumps(part).encode())
            for part in ({"typ": "JWT", "alg": "ES256"}, claims)
        )
        signature = self._key().sign(token.encode(), ec.ECDSA(hashes.SHA256()))
        raw = b"".join(n.to_bytes(32, "big") for n in decode_dss_signature(signature))
        return {
            "Authorization": f"vapid t={token}.{_encode(raw)}, k={self.public_key()}",
            "TTL": "600",  # later than this, "is live" may no longer be true
            "Urgency": "high",
            "Content-Length": "0",
        }

    def send(self):
        """Wake every browser, without making the caller wait."""
        endpoints = backend.read_json(STORE).get("endpoints", [])
        if ec is not None and endpoints:
            Thread(target=self._send, args=(endpoints,), daemon=True).start()

    def _send(self, endpoints):
        for endpoint in endpoints:
            try:
                reply = requests.post(
                    endpoint, headers=self.headers(endpoint), timeout=15
                )
                if reply.status_code in (404, 410):  # the browser unsubscribed
                    self.unsubscribe(endpoint)
                elif not reply.ok:
                    print(f"Notification refused: {reply.status_code}", flush=True)
            except requests.RequestException as error:
                print(f"Notification not sent: {type(error).__name__}", flush=True)

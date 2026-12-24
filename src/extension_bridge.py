import argparse
import hmac
import json
import os
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 8765
MAX_REQUEST_SIZE = 2048
TIKTOK_PROFILE_PATH = re.compile(r"/@[A-Za-z0-9._]+(?:/live)?/?")


def validate_tiktok_url(url: object) -> str:
    if not isinstance(url, str):
        raise ValueError("The current tab does not contain a TikTok URL.")

    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.netloc != "www.tiktok.com"
        or not TIKTOK_PROFILE_PATH.fullmatch(parts.path)
    ):
        raise ValueError("Open a TikTok profile or LIVE page first.")

    return url


def create_handler(extension_id: str, token: str):
    extension_origin = f"chrome-extension://{extension_id}"

    class RecorderHandler(BaseHTTPRequestHandler):
        recorder_process = None

        def _reply(self, status: int, message: str) -> None:
            body = json.dumps({"message": message}).encode("utf-8")
            self.send_response(status)
            if self.headers.get("Origin") == extension_origin:
                self.send_header("Access-Control-Allow-Origin", extension_origin)
                self.send_header("Vary", "Origin")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            if self.headers.get("Origin") != extension_origin:
                self._reply(403, "Extension origin not allowed.")
                return

            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", extension_origin)
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers", "Authorization, Content-Type"
            )
            self.send_header("Access-Control-Max-Age", "600")
            self.end_headers()

        def do_POST(self) -> None:
            if self.path != "/record":
                self._reply(404, "Unknown endpoint.")
                return
            if self.headers.get("Origin") != extension_origin:
                self._reply(403, "Extension origin not allowed.")
                return

            expected_auth = f"Bearer {token}"
            provided_auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(provided_auth, expected_auth):
                self._reply(403, "Invalid bridge token.")
                return

            content_type = self.headers.get("Content-Type", "").split(";", 1)[0]
            if content_type.strip().lower() != "application/json":
                self._reply(415, "Expected a JSON request.")
                return

            try:
                request_size = int(self.headers.get("Content-Length", "0"))
                if not 0 < request_size <= MAX_REQUEST_SIZE:
                    raise ValueError("Invalid request size.")
                data = json.loads(self.rfile.read(request_size))
                url = validate_tiktok_url(data.get("url"))
            except (
                ValueError,
                AttributeError,
                TypeError,
                json.JSONDecodeError,
            ) as error:
                self._reply(400, str(error))
                return

            process = self.recorder_process
            if process is not None and process.poll() is None:
                self._reply(409, "A recorder is already running.")
                return

            try:
                self.__class__.recorder_process = subprocess.Popen(
                    [
                        sys.executable,
                        str(PROJECT_ROOT / "src" / "main.py"),
                        "-url",
                        url,
                        "-no-update-check",
                    ],
                    cwd=PROJECT_ROOT,
                )
            except OSError as error:
                self._reply(500, f"Could not start the recorder: {error}")
                return

            self._reply(202, "Recorder started.")

    return RecorderHandler


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Local bridge for the TikTok Live Recorder Chrome extension."
    )
    parser.add_argument(
        "--extension-id",
        required=True,
        help="Chrome extension ID allowed to start recordings.",
    )
    args = parser.parse_args()

    if not re.fullmatch(r"[a-p]{32}", args.extension_id):
        raise SystemExit("Chrome extension ID must be 32 lowercase letters a-p.")

    token = os.environ.get("TIKTOK_RECORDER_TOKEN", "")
    if len(token) < 32:
        raise SystemExit(
            "Set TIKTOK_RECORDER_TOKEN to a private token of at least 32 characters."
        )

    server = HTTPServer(
        (BRIDGE_HOST, BRIDGE_PORT),
        create_handler(args.extension_id, token),
    )
    print(f"Recorder bridge listening on http://{BRIDGE_HOST}:{BRIDGE_PORT}")
    print("Press Ctrl+C to stop the bridge.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping recorder bridge.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

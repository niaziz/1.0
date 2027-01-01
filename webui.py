"""Web page for the recorder. In the repo folder, run: uv run python webui.py"""

import base64
import hmac
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
from collections import deque
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from threading import Event, RLock, Thread
from urllib.parse import unquote, urlparse

import gui_backend as backend
from control import ROOT, finished_videos
import webui_bot as bot
from webui_push import Push
from webui_telegram import TelegramLogin

PAGES = ROOT / "webui"
# Who was being watched, so a restarted server or container carries on.
WATCHING = ROOT / "webui_watching.json"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}
# Browsers send every name ending in .localhost to this computer.
ADDRESS = "tiktokinberlin.localhost"
SECRETS = ("sessionid_ss", "api_hash")
EDITABLE = ("interval", "max_minutes", "proxy", "bitrate")
# A live that drops and comes back within this time is not news.
SAME_LIVE_SECONDS = 15 * 60


class Manager:
    """The running jobs, shared by all browser tabs."""

    def __init__(self):
        self.lock = RLock()
        self.ids = count(1)
        self.jobs = {}
        # job id -> [label, recorder arguments, mode, send to Telegram]
        self.targets = {}
        self.push = Push()
        self.telegram = TelegramLogin()
        self.alerts = deque(maxlen=50)
        self.alert_ids = count(1)
        self.last_live = {}
        self.log = deque(maxlen=400)
        self.log_ids = count(1)
        self.closing = False

    def settings(self):
        settings = backend.load_settings()
        # The container can set the folder; the page cannot.
        settings["output"] = os.environ.get("OUTPUT_DIR") or settings["output"]
        return settings

    def folder(self):
        return Path(self.settings()["output"]).expanduser()

    def start(self, text, mode, telegram=False):
        if mode not in ("automatic", "manual", "followers"):
            raise ValueError("Unknown mode.")
        if telegram and not self.telegram.account():
            raise ValueError("Connect Telegram in Settings first.")
        if mode == "followers":
            if not backend.read_json(backend.COOKIES).get("sessionid_ss"):
                raise ValueError("Add your TikTok login in Settings first.")
            targets = [("People I follow", [])]
        else:
            targets = backend.parse_targets(text)
            if not targets:
                raise ValueError("Enter a TikTok username or link.")
        with self.lock:
            busy = {job.label for job in self.jobs.values() if job.active}
            skipped = [label for label, _ in targets if label in busy]
            for label, target in targets:
                if label not in busy:
                    self._start(label, target, mode, telegram)
            self._remember()
        return f"Already running: {', '.join(skipped)}" if skipped else ""

    def _start(self, label, target, mode, telegram=False):
        args = backend.build_args(
            {**self.settings(), "mode": mode, "telegram": telegram}
        )
        job = backend.Recorder(label, [*target, *args])
        self.targets[self._add(job)] = [label, target, mode, telegram]

    def _add(self, job):
        if self.closing:
            raise ValueError("The server is shutting down.")
        self.clear(job.label)
        number = next(self.ids)
        self.jobs[number] = job
        return number

    def _remember(self):
        """Keep the watch list on disk. Shutting down must not empty it."""
        if self.closing:
            return
        watching = [
            target
            for number, target in self.targets.items()
            if target[2] != "manual"
            and self.jobs[number].active
            and not self.jobs[number].stopping
        ]
        if backend.read_json(WATCHING).get("watching", []) != watching:
            backend.write_private_json(WATCHING, {"watching": watching})

    def resume(self):
        for label, *target in backend.read_json(WATCHING).get("watching", []):
            try:
                with self.lock:
                    self._start(label, *target)
            except (ValueError, OSError) as error:
                print(f"Could not resume {label}: {error}", flush=True)

    def stop(self, number=None):
        with self.lock:
            jobs = self.jobs.values() if number is None else [self.jobs[number]]
            for job in jobs:
                if isinstance(job, backend.Recorder):
                    job.stop()
            self._remember()

    def clear(self, label=None):
        """Forget the finished jobs, or only the ones with this label."""
        with self.lock:
            self.collect_log()
            for number, job in list(self.jobs.items()):
                if not job.active and label in (None, job.label):
                    del self.jobs[number]
                    self.targets.pop(number, None)

    def video(self, name):
        for path in finished_videos(self.folder()):
            if path.name == name:
                return path
        raise FileNotFoundError(name)

    def upload(self, name):
        if not self.telegram.account():
            raise ValueError("Connect Telegram in Settings first.")
        path = self.video(name).resolve()
        with self.lock:
            if any(
                job.active and job.label == f"Upload {path.name}"
                for job in self.jobs.values()
            ):
                raise ValueError("This video is already being uploaded.")
            self._add(backend.Upload(path))

    def collect_log(self):
        with self.lock:
            for job in self.jobs.values():
                while job.lines:
                    line = [time.strftime("%H:%M:%S"), job.label, job.lines.popleft()]
                    self.log.append([next(self.log_ids), *line])
                    print(*line, sep="  ", flush=True)

    def collect_alerts(self):
        """Notify about creators who just went live."""
        with self.lock:
            for number, job in self.jobs.items():
                lives = getattr(job, "went_live", ())
                while lives:
                    name = lives.popleft()
                    last = self.last_live.get(name, 0)
                    self.last_live[name] = time.time()
                    # Whoever presses "right now" knows that the live is on.
                    if (
                        self.targets[number][2] != "manual"
                        and time.time() - last > SAME_LIVE_SECONDS
                    ):
                        self.alert(name)

    def alert(self, name):
        with self.lock:
            alert = {"id": next(self.alert_ids), "name": name, "time": time.time()}
            self.alerts.append(alert)
        self.push.send()
        if name:
            text = f"🟢 {name} is live"
            if re.fullmatch(r"@[\w.]+", name):
                text += f"\nhttps://www.tiktok.com/{name}/live"
            bot.send(text)

    def recent_alerts(self):
        """What a push is about: the last minute's news, or else the latest."""
        alerts = list(self.alerts)
        return [a for a in alerts if time.time() - a["time"] < 60] or alerts[-1:]

    def state(self):
        with self.lock:
            self.collect_log()
            jobs = [
                {
                    "id": number,
                    "name": job.label,
                    "status": job.status,
                    "detail": job.detail,
                    "since": getattr(job, "recording_since", None),
                    "active": job.active,
                    "telegram": self.targets.get(number, [False])[-1],
                    "stoppable": isinstance(job, backend.Recorder)
                    and job.active
                    and not job.stopping,
                }
                for number, job in self.jobs.items()
            ]
            log = list(self.log)
        folder = self.folder()
        videos = []
        for path in reversed(finished_videos(folder)):
            info = path.stat()
            videos.append(
                {"name": path.name, "size": info.st_size, "time": info.st_mtime}
            )
        free = shutil.disk_usage(folder).free if folder.exists() else None
        return {
            "now": time.time(),
            "jobs": jobs,
            "videos": videos,
            "log": log,
            "alerts": list(self.alerts),
            "telegram": self.telegram.account(),
            "bot": bot.name(),
            "free": free,
        }

    def public_settings(self):
        """Everything the settings form shows. Logins are only said to exist."""
        settings = self.settings()
        logins = {
            **backend.read_json(backend.COOKIES),
            **backend.read_json(backend.TELEGRAM),
        }
        return {
            **{key: settings[key] for key in (*EDITABLE, "mode")},
            "api_id": str(logins.get("api_id", "")),
            "chat_id": str(logins.get("chat_id", "me")),
            "saved": {key: bool(logins.get(key)) for key in SECRETS},
        }

    def save_settings(self, data):
        settings = self.settings()
        for key in EDITABLE:
            if type(data.get(key)) is type(settings[key]):
                settings[key] = data[key]
        logins = {
            key: data[key]
            for key in ("api_id", "chat_id", *SECRETS)
            if isinstance(data.get(key), str)
        }
        with self.lock:
            backend.build_args({**settings, "telegram": False})
            backend.save_logins(logins)
            backend.write_private_json(backend.SETTINGS, settings)

    def shut_down(self):
        """Stop everything and wait until the videos are converted."""
        with self.lock:
            self.closing = True
        self.stop()
        while any(job.active for job in list(self.jobs.values())):
            self.collect_log()
            time.sleep(0.2)
        self.collect_log()


@lru_cache(maxsize=200)
def thumbnail(path, modified):
    """A JPEG of an early frame, or empty bytes. `modified` keys the cache."""
    command = ["ffmpeg", "-v", "error", "-ss", "1", "-i", str(path)]
    command += ["-frames:v", "1", "-vf", "scale=480:-2", "-f", "mjpeg", "pipe:1"]
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=20
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return b""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    manager = None
    password = ""

    def log_message(self, *args):
        pass

    def _allowed(self):
        if self.password:
            header = self.headers.get("Authorization", "")
            try:
                given = base64.b64decode(header.removeprefix("Basic "), validate=True)
            except ValueError:
                given = b""
            given = given.partition(b":")[2]
            if hmac.compare_digest(given, self.password.encode()):
                return True
            self._send(401, b"Password needed", "text/plain", ask=True)
            return False
        # Without a password, only this computer may use it. Checking the name
        # also keeps other websites from reaching it through a DNS trick.
        name = urlparse(f"//{self.headers.get('Host', '')}").hostname or ""
        if name in LOCAL_NAMES or name.endswith(".localhost"):
            return True
        self._send(
            403,
            b"Set WEBUI_PASSWORD to open this page from another device.",
            "text/plain",
        )
        return False

    def _send(self, status, body, kind, ask=False):
        self.send_response(status)
        if ask:
            self.send_header("WWW-Authenticate", 'Basic realm="Recorder"')
        if status >= 400:
            # The request body may be unread, so the connection can't be reused.
            self.send_header("Connection", "close")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status=200):
        self._send(status, json.dumps(data).encode(), "application/json")

    def do_GET(self):
        if not self._allowed():
            return
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/api/state":
                self._json(self.manager.state())
            elif path == "/api/settings":
                self._json(self.manager.public_settings())
            elif path == "/api/alerts":
                self._json(self.manager.recent_alerts())
            elif path == "/api/push":
                self._json({"key": self.manager.push.public_key()})
            elif path.startswith("/thumb/"):
                video = self.manager.video(path.removeprefix("/thumb/"))
                image = thumbnail(video, video.stat().st_mtime)
                self._send(200 if image else 404, image, "image/jpeg")
            elif path.startswith("/video/"):
                self._video(self.manager.video(path.removeprefix("/video/")))
            else:
                page = PAGES / (path.strip("/") or "index.html")
                if page.parent != PAGES or page.suffix not in TYPES:
                    raise FileNotFoundError(path)
                kind = f"{TYPES[page.suffix]}; charset=utf-8"
                self._send(200, page.read_bytes(), kind)
        except FileNotFoundError:
            self._send(404, b"Not found", "text/plain")
        except ConnectionError:
            self.close_connection = True  # the browser left, e.g. while seeking

    def _video(self, path):
        size = path.stat().st_size
        first, last, status = 0, size - 1, 200
        wanted = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if wanted and any(wanted.groups()):
            status = 206
            if wanted[1]:
                first = int(wanted[1])
                last = min(int(wanted[2] or last), last)
            else:
                first = max(size - int(wanted[2]), 0)
            if first > last:
                self._send(416, b"", "text/plain")
                return
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        left = last - first + 1
        with path.open("rb") as file:
            file.seek(first)
            while left and (data := file.read(min(left, 256 * 1024))):
                self.wfile.write(data)
                left -= len(data)

    def do_POST(self):
        if not self._allowed():
            return
        # Other websites cannot send this type without asking the server first.
        if self.headers.get("Content-Type") != "application/json":
            self._json({"error": "Expected JSON."}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 64 * 1024:
                raise ValueError("Too much text.")
            data = json.loads(self.rfile.read(length))
            self._json({"message": self._act(urlparse(self.path).path, data) or ""})
        except (FileNotFoundError, KeyError):
            self._json({"error": "That is no longer there."}, 404)
        except (ValueError, TypeError, AttributeError, OSError) as error:
            self._json({"error": str(error)}, 400)
        except Exception as error:
            # Show it on the page too: without an answer it would just do nothing.
            traceback.print_exc()
            self._json({"error": f"{type(error).__name__}: {error}"}, 500)

    def _act(self, path, data):
        manager = self.manager
        if path == "/api/start":
            return manager.start(
                str(data["targets"]), data["mode"], data.get("telegram") is True
            )
        if path == "/api/stop":
            return manager.stop(data["id"])
        if path == "/api/stop-all":
            return manager.stop()
        if path == "/api/clear":
            return manager.clear()
        if path == "/api/upload":
            return manager.upload(data["name"])
        if path == "/api/delete":
            return manager.video(data["name"]).unlink()
        if path == "/api/settings":
            return manager.save_settings(data)
        if path == "/api/push":
            manager.push.subscribe(data["endpoint"])
            # A test, which proves that pushes arrive.
            return None if data.get("quiet") else manager.alert("")
        if path == "/api/push/off":
            return manager.push.unsubscribe(data["endpoint"])
        if path == "/api/telegram":
            return manager.telegram.step(data)
        if path == "/api/bot":
            return bot.connect(data["token"])
        raise KeyError(path)


def main():
    host = os.environ.get("WEBUI_HOST", "127.0.0.1")
    port = int(os.environ.get("WEBUI_PORT", "8080"))
    manager = Handler.manager = Manager()
    Handler.password = os.environ.get("WEBUI_PASSWORD", "")
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    Thread(target=server.serve_forever, daemon=True).start()
    print(f"Open http://{ADDRESS}:{port}", flush=True)
    manager.resume()

    stop = Event()
    for name in ("SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), lambda *_: stop.set())
    while not stop.wait(0.5):
        manager.collect_log()
        manager.collect_alerts()
    print("Stopping. Recordings are being converted...", flush=True)
    manager.shut_down()


if __name__ == "__main__":
    sys.exit(main())

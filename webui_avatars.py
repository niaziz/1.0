"""Keeps the profile pictures of the creators, read from their live pages."""

import re
import subprocess
import sys
import time
from threading import Thread

import gui_backend as backend
from control import ROOT

FOLDER = ROOT / "webui_avatars"
KEEP_SECONDS = 7 * 24 * 3600
RETRY_SECONDS = 24 * 3600
PAUSE = 5

# A process of its own, as the lookup logs a lot and may open a browser.
FETCH = """
import sys
sys.path.insert(0, "src")
import requests
from urllib.parse import urlparse
from core.tiktok_api import TikTokAPI
name, proxy, target = sys.argv[1:]
user = TikTokAPI(proxy=proxy or None, cookies={})._get_user_from_live_page(name)
address = user["avatarThumb"]
assert urlparse(address).scheme == "https"
proxies = {"https": proxy} if proxy else None
reply = requests.get(address, timeout=20, proxies=proxies)
reply.raise_for_status()
with open(target, "wb") as file:
    file.write(reply.content[:1000000])
"""


def kind(data):
    """The picture's type, or None if it is none."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else None


def path(name):
    if not re.fullmatch(r"@[\w.]+", name):
        raise FileNotFoundError(name)
    return FOLDER / f"{name}.img"


def version(name):
    """Changes with the picture, None without one."""
    try:
        return path(name).stat().st_mtime
    except OSError:
        return None


class Avatars:
    def __init__(self):
        self.tried = {}
        self.thread = None
        self.next = 0

    def fetch_next(self, names, proxy):
        now = time.time()
        if now < self.next or (self.thread and self.thread.is_alive()):
            return
        for name in names:
            if (version(name) or 0) < now - KEEP_SECONDS and now > self.tried.get(
                name, 0
            ) + RETRY_SECONDS:
                self.tried[name] = now
                self.next = now + PAUSE
                self.thread = Thread(target=_fetch, args=(name, proxy), daemon=True)
                self.thread.start()
                return


def _fetch(name, proxy):
    new = path(name).with_suffix(".new")
    try:
        FOLDER.mkdir(exist_ok=True)
        subprocess.run(
            [sys.executable, "-c", FETCH, name[1:], proxy, str(new)],
            cwd=backend.ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=120,
        )
        if new.exists() and kind(new.read_bytes()):
            new.replace(path(name))
    except (OSError, subprocess.TimeoutExpired):
        pass  # The page shows the first letter instead.
    finally:
        new.unlink(missing_ok=True)

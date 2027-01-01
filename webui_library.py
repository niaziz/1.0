"""What the web page remembers: creators, when they were live, and the videos."""

import os
import re
import time
from threading import RLock

import gui_backend as backend
from control import ROOT

STORE = ROOT / "webui_library.json"
OPTIONS = {"low_gb": "5", "clean_sent": "", "clean_days": ""}
# A live that drops and comes back within this time is still the same one.
SAME_LIVE_SECONDS = 15 * 60
RAW_ENDS = ("_flv.mp4", "_hls.ts")


def creator_of(name, known=()):
    """The @creator of a file named by the recorder, by date or the older way."""
    name = re.sub(r"(_flv\.mp4|_hls\.ts|\.mp[34])$", "", name)
    name = re.sub(r"( clip \d+)+$", "", name)
    if dated := re.match(r"(.+?) \d{4}-\d\d-\d\d \d\d-\d\d\b", name):
        return f"@{dated[1]}"
    # Older names are creator_DAY, or creator_DAY_NUMBER for later ones.
    once = re.sub(r"_\d+$", "", name)
    return f"@{once}" if f"@{once}" in known else "@" + re.sub(r"_\d+$", "", once)


class Library:
    def __init__(self):
        self.lock = RLock()
        data = backend.read_json(STORE)
        # name -> {"mode": "automatic" or "alert", "telegram": bool}
        self.creators = data.get("creators", {})
        self.lives = data.get("lives", {})  # name -> [[start, last seen], ...]
        self.videos = data.get("videos", {})  # file name -> what is known
        self.options = {**OPTIONS, **data.get("options", {})}
        self.changed = False

    def save(self):
        with self.lock:
            if not self.changed:
                return
            self.changed = False
            data = {
                key: getattr(self, key)
                for key in ("creators", "lives", "videos", "options")
            }
            # Replaced in one go, as a half-written file would forget everything.
            # In Docker this path is a link, and the link must stay.
            path = STORE.resolve()
            new = path.with_name(path.name + ".new")
            backend.write_private_json(new, data)
            os.replace(new, path)

    def creator(self, name, **values):
        with self.lock:
            creator = self.creators.setdefault(
                name, {"mode": "automatic", "telegram": False}
            )
            creator.update(values)
            self.changed = True
            return creator

    def remove_creator(self, name):
        with self.lock:
            self.changed |= self.creators.pop(name, None) is not None

    def went_live(self, name):
        """Notes a live. True if it is a new one."""
        with self.lock:
            lives = self.lives.setdefault(name, [])
            now = time.time()
            self.changed = True
            if lives and now - lives[-1][1] < SAME_LIVE_SECONDS:
                lives[-1][1] = now
                return False
            lives.append([now, now])
            del lives[:-500]
            return True

    def still_live(self, name):
        with self.lock:
            if lives := self.lives.get(name):
                lives[-1][1] = time.time()
                self.changed = True

    def video(self, path):
        """What is known about a file. Another file under its name starts afresh."""
        with self.lock:
            size = path.stat().st_size
            entry = self.videos.get(path.name)
            if entry is None or entry["size"] != size:
                entry = self.videos[path.name] = {"size": size}
                self.changed = True
            return entry

    def update(self, path, **values):
        """Sets values of a file; None removes one."""
        with self.lock:
            entry = self.video(path)
            entry.update(values)
            for key in [key for key, value in entry.items() if value is None]:
                del entry[key]
            self.changed = True

    def forget(self, name):
        with self.lock:
            self.changed |= self.videos.pop(name, None) is not None

    def set_options(self, data):
        options = {
            key: data[key].strip() for key in OPTIONS if isinstance(data.get(key), str)
        }
        for key, name in (("low_gb", "The space limit"), ("clean_days", "The days")):
            if value := options.get(key):
                backend._whole_number(value, name)
        if options.get("clean_sent", "") not in ("", "low", "always"):
            raise ValueError("Unknown choice for cleaning up.")
        new = {**self.options, **options}
        if new["clean_sent"] == "low" and not new["low_gb"]:
            raise ValueError("Say below how many GB the space is low.")
        with self.lock:
            self.options.update(options)
            self.changed = True

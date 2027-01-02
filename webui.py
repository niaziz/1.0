"""Web page for the recorder. In the repo folder, run: uv run python webui.py"""

import base64
import hmac
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
from collections import deque
from contextlib import suppress
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from threading import Event, RLock, Thread
from urllib.parse import parse_qs, unquote, urlparse

import gui_backend as backend
import webui_avatars as avatars
import webui_bot as bot
import webui_live
from webui_checker import Checked, Checker
import webui_tiktok
from control import ROOT
from webui_avatars import Avatars
from webui_library import RAW_ENDS, Library, creator_of
from webui_predict import LIKELY, Forecast, span
from webui_push import Push
from webui_telegram import TelegramLogin

PAGES = ROOT / "webui"
# Who was being watched, so a restarted server or container carries on.
WATCHING = ROOT / "webui_watching.json"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}
# Browsers send every name ending in .localhost to this computer.
ADDRESS = "berlin.localhost"
SECRETS = ("sessionid_ss", "api_hash")
EDITABLE = ("interval", "max_minutes", "proxy", "bitrate", "quality")
RETRY_MINUTES = (1, 5, 15, 60)
# What a killed upload or cut leaves behind.
UNFINISHED = (".sending", ".cutting")


class Manager:
    """The creators and the running jobs, shared by all browser tabs."""

    def __init__(self):
        self.lock = RLock()
        self.ids = count(1)
        self.jobs = {}
        # job id -> [label, recorder arguments, mode, send to Telegram]
        self.targets = {}
        self.restarts = set()  # creators to start again once their job has ended
        self.library = Library()
        self.forecast = Forecast(self.library)
        self.login_checked = (0, "")  # when, and the answer
        self.warned = {}  # what was said about it -> when
        self.helper_seen = 0  # when the Mac's helper last asked
        self.avatars = Avatars()
        self.push = Push()
        self.telegram = TelegramLogin()
        self.alerts = deque(maxlen=50)
        self.alert_ids = count(1)
        self.log = deque(maxlen=400)
        self.log_ids = count(1)
        self.started = time.time()
        self.repaired = set()
        self.low = False
        self.next_housekeeping = 0
        self.closing = False
        Checker(self)

    def settings(self):
        settings = backend.load_settings()
        # The container can set the folder; the page cannot.
        settings["output"] = os.environ.get("OUTPUT_DIR") or settings["output"]
        return settings

    def folder(self):
        return Path(self.settings()["output"]).expanduser()

    # Recorders

    def start(self, text, mode, telegram=False):
        if mode not in ("automatic", "manual", "alert", "followers"):
            raise ValueError("Unknown mode.")
        if telegram and not self.telegram.account():
            raise ValueError("Log in to Telegram first.")
        if mode == "followers":
            if not backend.read_json(backend.COOKIES).get("sessionid_ss"):
                raise ValueError("Add your TikTok login in Settings first.")
            targets = [("People I follow", [])]
        else:
            targets = backend.parse_targets(text)
            if not targets:
                raise ValueError("Enter a TikTok username or link.")
        with self.lock:
            backend.build_args({**self.settings(), "telegram": False})
            skipped = []
            for label, target in targets:
                job = self._active(label)
                if label.startswith("@"):
                    self.library.creator(label, telegram=telegram)
                    if mode != "manual":
                        self.change_creator(label, on=True, mode=mode)
                        continue
                if job:
                    skipped.append(label)
                else:
                    self._start(label, target, mode, telegram)
            self._remember()
        return f"Already running: {', '.join(skipped)}" if skipped else ""

    def _active(self, label):
        """The id of the running job with this label, or None."""
        for number, job in self.jobs.items():
            if job.active and job.label == label:
                return number

    def _start(self, label, target, mode, telegram=False):
        # The page sends the videos itself, so the recorder never does.
        settings = {**self.settings(), "mode": mode, "telegram": False}
        # Creators are waited for by the checker; their recorder runs once.
        waited = label.startswith("@") and mode in ("automatic", "alert")
        if waited:
            settings["mode"] = "manual"
        args = [*target, *backend.build_args(settings)]
        if waited:
            job = Checked(label, args, mode == "alert", self.settings)
        else:
            if mode == "alert":
                args = [*target, *backend.build_args({**settings, "mode": "automatic"})]
            kind = backend.Watcher if mode == "alert" else backend.Recorder
            job = kind(label, args)
        number = self._add(job)
        self.targets[number] = [label, target, mode, telegram]

    def _add(self, job):
        self.clear(job.label)
        number = next(self.ids)
        self.jobs[number] = job
        return number

    def change_creator(self, name, on=None, mode=None, telegram=None, remove=False):
        if not re.fullmatch(r"@[\w.]+", name):
            raise KeyError(name)
        if mode not in (None, "automatic", "alert"):
            raise ValueError("Unknown mode.")
        if telegram and not self.telegram.account():
            raise ValueError("Log in to Telegram first.")
        with self.lock:
            if remove:
                self.restarts.discard(name)
                if number := self._active(name):
                    self.stop(number)
                self.library.remove_creator(name)
                self._remember()
                return
            new = {"mode": mode, "telegram": telegram}
            creator = self.library.creator(
                name, **{key: value for key, value in new.items() if value is not None}
            )
            number = self._active(name)
            job = self.jobs.get(number)
            running = bool(job and not job.stopping)
            if on is None:
                if running and self.targets[number][2] == "manual":
                    return
                on = running or name in self.restarts
            if not on:
                self.restarts.discard(name)
                if running:
                    self.stop(number)
            elif running:
                # Only a new process can do the other thing. "Right now" ends by
                # itself, and is followed by the creator's own way.
                if self.targets[number][2] != creator["mode"]:
                    self.restarts.add(name)
                    if self.targets[number][2] != "manual":
                        self.stop(number)
            else:
                self.restarts.add(name)
                self._restart()
            self._remember()

    def _restart(self):
        for name in list(self.restarts):
            if self.closing or self._active(name):
                continue
            self.restarts.discard(name)
            self._start(name, ["-user", name[1:]], self.library.creator(name)["mode"])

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
            and target[0] not in self.restarts
        ]
        for name in sorted(self.restarts):
            mode = self.library.creator(name)["mode"]
            watching.append([name, ["-user", name[1:]], mode, False])
        if backend.read_json(WATCHING).get("watching", []) != watching:
            backend.write_private_json(WATCHING, {"watching": watching})

    def resume(self):
        """After a start: watch whoever was watched, and tidy up."""
        for label, target, mode, telegram in backend.read_json(WATCHING).get(
            "watching", []
        ):
            try:
                with self.lock:
                    # Lists from before there were saved creators fill them.
                    if label.startswith("@") and label not in self.library.creators:
                        self.library.creator(label, mode=mode, telegram=telegram)
                    self._start(label, target, mode, telegram)
            except (ValueError, OSError) as error:
                print(f"Could not resume {label}: {error}", flush=True)
        for path in self.folder().glob(".upload-*"):
            path.unlink(missing_ok=True)
        for end in UNFINISHED:
            for path in self.folder().glob(f"*{end}"):
                path.unlink(missing_ok=True)

    def stop(self, number=None):
        with self.lock:
            if number is None and not self.closing:
                self.restarts.clear()
            jobs = self.jobs.values() if number is None else [self.jobs[number]]
            for job in jobs:
                if isinstance(job, backend.Recorder):
                    job.stop()
            self._remember()

    def clear(self, label=None):
        """Forget the finished jobs, or only the ones with this label."""
        with self.lock:
            ended = [
                number
                for number, job in self.jobs.items()
                if not job.active and label in (None, job.label)
            ]
            self.collect()
            for number in ended:
                self.jobs.pop(number, None)
                self.targets.pop(number, None)

    # Videos

    def files(self):
        """The finished videos and sounds, newest first."""
        with suppress(OSError):
            paths = list(self.folder().iterdir())
            names = {path.name for path in paths}
            found = []
            for path in paths:
                if path.suffix not in (".mp4", ".mp3") or path.name.endswith(RAW_ENDS):
                    continue
                # A raw file beside it means that it is still being made, or that
                # the recording was damaged and is kept.
                unfinished = any(f"{path.stem}{end}" in names for end in RAW_ENDS)
                known = self.library.videos.get(path.name, {})
                if unfinished and not known.get("damaged"):
                    continue
                with suppress(OSError):  # deleted this moment
                    found.append((path.stat().st_mtime, path))
            return [path for _, path in sorted(found, reverse=True)]
        return []

    def video(self, name):
        for path in self.files():
            if path.name == name:
                return path
        raise FileNotFoundError(name)

    def busy(self, path):
        """Whether a running job reads this file."""
        return any(
            job.active and getattr(job, "source", None) == path.name
            for job in self.jobs.values()
        )

    def delete(self, path):
        with self.lock:
            if self.busy(path):
                raise ValueError("This video is being sent or cut. Try again later.")
            path.unlink()
            # Otherwise it would come back: what is left over gets repaired.
            for end in RAW_ENDS:
                path.with_name(f"{path.stem}{end}").unlink(missing_ok=True)
            self.library.forget(path.name)

    def favourite(self, name, on):
        self.library.update(self.video(name), favourite=True if on else None)

    def clip(self, name, start, end, sound=False, telegram=False):
        if telegram and not self.telegram.account():
            raise ValueError("Log in to Telegram first.")
        start, end = float(start), float(end)
        if not (math.isfinite(end) and 0 <= start and end - start >= 0.5):
            raise ValueError("The end has to be after the start.")
        path = self.video(name).resolve()
        with self.lock:
            taken = {getattr(job, "target", None) for job in self.jobs.values()}
            for number in count(1):
                stem = f"{path.stem} clip {number}"
                both = [path.with_name(f"{stem}{end}") for end in (".mp4", ".mp3")]
                if not any(file.exists() or file in taken for file in both):
                    break
            target = both[bool(sound)]
            job = backend.FileJob(
                target.name,
                "Cutting",
                backend.CLIP,
                *(path, round(start, 3), round(end - start, 3), target),
            )
            job.source, job.target, job.send = path.name, target, telegram
            self._add(job)

    def upload(self, name):
        if not self.telegram.account():
            raise ValueError("Log in to Telegram first.")
        path = self.video(name)
        with self.lock:
            if self.busy(path):
                raise ValueError("This video is already being uploaded.")
            self.queue(path)
            self._next_upload()

    def add_file(self, name, source, length):
        """Keeps a video that the browser sends, and puts it in the line for
        Telegram. Its name in the list is returned."""
        if not self.telegram.account():
            raise ValueError("Log in to Telegram first.")
        # Only the last part of a name, and nothing a file system dislikes.
        name = re.sub(r'[\x00-\x1f<>:"|?*\\]', "_", name.rpartition("/")[2]).strip(" .")
        stem, _, end = name.rpartition(".")
        end = f".{end.lower()}"
        if not stem or end not in (".mp4", ".mov", ".m4v", ".mp3"):
            raise ValueError("Choose an MP4, MOV, M4V or MP3 file.")
        if length <= 0:
            raise ValueError("The file is empty.")
        folder = self.folder()
        folder.mkdir(parents=True, exist_ok=True)
        # A MOV is there twice for a moment, while it is made into an MP4.
        needed = length * (2 if end in (".mov", ".m4v") else 1)
        if shutil.disk_usage(folder).free < needed + 500_000_000:
            raise ValueError("There is not enough free space for this file.")
        stem = stem[:150].removesuffix("_flv").removesuffix("_hls")
        # Not a video's ending, so that nothing takes it for one before it is whole.
        part = folder / f".upload-{time.time_ns()}.part"
        made = part.with_suffix(".tmp")
        try:
            with open(part, "wb") as file:
                while length:
                    if not (data := source.read(min(length, 1024 * 1024))):
                        raise ValueError("The file did not arrive completely.")
                    file.write(data)
                    length -= len(data)
            whole = part
            if end in (".mov", ".m4v"):
                command = ["ffmpeg", "-v", "error", "-y", "-i", str(part)]
                command += ["-c", "copy", "-movflags", "+faststart", "-f", "mp4"]
                done = subprocess.run([*command, str(made)], capture_output=True)
                if done.returncode:
                    raise ValueError("This video cannot be made into an MP4.")
                whole, end = made, ".mp4"
            with self.lock:
                path = folder / f"{stem}{end}"
                for number in count(2):
                    if not path.exists():
                        break
                    path = folder / f"{stem} ({number}){end}"
                os.replace(whole, path)
                self.library.forget(path.name)
                self.queue(path)
                self._next_upload()
        finally:
            part.unlink(missing_ok=True)
            made.unlink(missing_ok=True)
        return path.name

    def queue(self, path):
        with suppress(OSError):
            self.library.update(path, queue=time.time(), tries=None, error=None)

    def _next_upload(self):
        """One at a time, as they share the Telegram login."""
        if (
            self.closing
            or any(
                job.active and isinstance(job, backend.Upload)
                for job in self.jobs.values()
            )
            or not self.telegram.account()
        ):
            return
        now = time.time()
        waiting = [
            (entry["queue"], name)
            for name, entry in self.library.videos.items()
            if entry.get("queue", math.inf) <= now
        ]
        for _, name in sorted(waiting):
            path = self.folder() / name
            if not path.is_file():
                continue
            entry = self.library.video(path)
            if "queue" not in entry:  # another file under the same name
                continue
            job = backend.Upload(path.resolve(), *entry.get("reached", [1, 0]))
            job.source = name
            self._add(job)
            return

    def _upload_ended(self, job):
        path = self.folder() / job.source
        if not path.is_file():
            return
        if job.done:
            values = dict.fromkeys(("queue", "tries", "error", "reached"))
            self.library.update(path, sent=time.time(), **values)
            return
        tries = self.library.video(path).get("tries", 0) + 1
        again = tries <= len(RETRY_MINUTES)
        self.library.update(
            path,
            tries=tries,
            error=job.detail,
            queue=time.time() + RETRY_MINUTES[tries - 1] * 60 if again else None,
        )
        if not again:
            self.alert(text=f"{job.source} could not be sent to Telegram")

    # What happens by itself

    def tick(self):
        with self.lock:
            self.collect()
            self._restart()
            self._next_upload()
            if time.time() >= self.next_housekeeping:
                self.next_housekeeping = time.time() + 30
                self._note_lives()
                self._look_ahead()
                self._clean_up()
                self._repair()
            names = list(self.library.creators)
        self.avatars.fetch_next(names, self.settings()["proxy"].strip())
        self._measure_one()
        self.library.save()

    def collect(self):
        """Take the news from all jobs."""
        with self.lock:
            for job in self.jobs.values():
                if isinstance(job, Checked):
                    job.sync()
            ended = [n for n, job in self.jobs.items() if not job.active]
            self.collect_log()
            self.collect_alerts()
            for number, job in list(self.jobs.items()):
                saved = getattr(job, "saved", ())
                while saved:
                    path, whole = saved.popleft()
                    with suppress(OSError):
                        self.library.update(path, damaged=None if whole else True)
                    if self._sends(number):
                        self.queue(path)
                if isinstance(job, backend.Upload):
                    path = self.folder() / job.source
                    if job.reached[0] > 1 and path.is_file():
                        self.library.update(path, reached=job.reached)
                    if number in ended:
                        self._upload_ended(job)
                        del self.jobs[number]
                elif number in ended and isinstance(job, backend.FileJob):
                    if job.status == "Finished":
                        self._file_made(job)
                        del self.jobs[number]

    def _sends(self, number):
        if number not in self.targets:
            return False
        label, _, _, telegram = self.targets[number]
        if creator := self.library.creators.get(label):
            return creator["telegram"]
        return telegram

    def _file_made(self, job):
        path = job.target
        raw = getattr(job, "raw", None)
        if raw:
            with suppress(OSError):
                self.library.update(path, damaged=raw.exists() or None)
        if job.send:
            self.queue(path)

    def _note_lives(self):
        for job in self.jobs.values():
            if job.active and getattr(job, "online", False) and job.creator:
                self.library.still_live(job.creator)
            if (
                job.active
                and job.label in self.library.creators
                and job.status in ("Waiting for live", "Recording", "Live now")
            ):
                self.library.watching(job.label)

    def _waiting(self):
        """creator -> the job that looks for their next live."""
        return {
            job.label: job
            for job in self.jobs.values()
            if job.active
            and isinstance(job, backend.Recorder)
            and job.label in self.library.creators
            and not job.online
            and not job.stopping
        }

    def _look_ahead(self):
        """Gets ready for the lives that will probably come."""
        now, jobs = time.time(), self._waiting()
        self.forecast.learn(jobs, now)
        for name in jobs:
            trusted = self.forecast.trusted(name)
            window = self.forecast.judge(name, now)
            if window and trusted and window["chance"] >= LIKELY:
                Thread(target=self._get_ready, args=(name, window), daemon=True).start()
        # One may have trouble of their own, but not most of them.
        troubled = sum(job.status == "Retrying" for job in jobs.values())
        refused = troubled * 2 > len(jobs)
        normal = int(self.settings()["interval"]) * 60
        for name, pace in self.forecast.paces(list(jobs), normal, now, refused).items():
            with suppress(OSError):  # it has ended this moment
                jobs[name].set_pace(pace)

    def _get_ready(self, name, window):
        """Says what could spoil the recording while there is time to mend it."""
        problems = []
        session = backend.read_json(backend.COOKIES).get("sessionid_ss")
        if session:
            checked, answer = self.login_checked
            if time.time() - checked > 3600:
                answer = webui_tiktok.check(session, self.settings()["proxy"].strip())
                self.login_checked = (time.time(), answer)
            if answer[0] == "":
                problems.append("your TikTok login no longer works")
        with suppress(OSError):
            free = shutil.disk_usage(self.folder()).free
            if free < max(int(self.library.options["low_gb"] or 0), 5) * 1e9:
                problems.append(f"only {free / 1e9:.1f} GB are free")
        with self.lock:
            job = self._waiting().get(name)
            if job and job.status == "Retrying":
                problems.append("TikTok cannot be reached at the moment")
            now = time.time()
            # The same thing for the next creator would be no news.
            new = [p for p in problems if now - self.warned.get(p[:20], 0) > 6 * 3600]
            self.warned.update({problem[:20]: now for problem in new})
            text = f"{name} will probably go live, {span(window)}"
            if new:
                self.alert(text=f"{text}. But {' and '.join(new)}.")
            elif self.library.options["heads_up"] == "on":
                self.alert(text=text, sign="🕗")

    def awake(self):
        """What the Mac's helper asks: "live" if the computer must not sleep now,
        "watch" if it should not while it is plugged in, or "no"."""
        now = time.time()
        with self.lock:
            jobs = [job for job in self.jobs.values() if job.active]
            busy = any(
                not isinstance(job, backend.Recorder)
                or job.online
                or job.status in ("Recording", "Converting", "Uploading")
                for job in jobs
            )
            if busy or any(self.forecast.near(name, now) for name in self._waiting()):
                return "live"
            watch = jobs and self.library.options["keep_awake"] == "watch"
            return "watch" if watch else "no"

    def _clean_up(self):
        folder, options = self.folder(), self.library.options
        if not folder.exists():
            return
        limit = int(options["low_gb"] or 0) * 1e9

        def low():
            return shutil.disk_usage(folder).free < limit

        now = time.time()
        for path in reversed(self.files()):
            with suppress(OSError, ValueError):
                known = self.library.video(path)
                if known.get("favourite") or "queue" in known or self.busy(path):
                    continue
                age = now - path.stat().st_mtime
                if options["clean_days"] and age > int(options["clean_days"]) * 86400:
                    reason = f"older than {options['clean_days']} days"
                elif "sent" in known and options["clean_sent"] == "always":
                    reason = "sent to Telegram"
                elif "sent" in known and options["clean_sent"] == "low" and low():
                    reason = "sent to Telegram, and the disk is nearly full"
                else:
                    continue
                self.delete(path)
                self.note("Clean-up", f"Deleted {path.name}: {reason}.")
        was_low, self.low = self.low, low()
        if self.low and not was_low:
            free = shutil.disk_usage(folder).free / 1e9
            self.alert(text=f"Only {free:.1f} GB left for recordings")

    def _repair(self):
        """Convert recordings that a crash or power cut left behind."""
        if self.closing or any(
            hasattr(job, "raw") and job.active for job in self.jobs.values()
        ):
            return
        # Anything newer may belong to a recorder that is at work.
        before = min(self.started, time.time() - 600)
        for end in RAW_ENDS:
            for raw in self.folder().glob(f"*{end}"):
                target = raw.with_name(raw.name.removesuffix(end) + ".mp4")
                with suppress(OSError):
                    if (
                        raw.name in self.repaired
                        or raw.stat().st_mtime > before
                        or self.library.videos.get(target.name, {}).get("damaged")
                    ):
                        continue
                    self.repaired.add(raw.name)
                    raw, target = raw.resolve(), target.resolve()
                    job = backend.FileJob(
                        f"Repair {target.name}", "Converting", backend.REPAIR, raw
                    )
                    creator = self.library.creators.get(
                        creator_of(target.name, self.library.creators), {}
                    )
                    job.raw, job.target = raw, target
                    job.send = creator.get("telegram", False)
                    self._add(job)
                    return

    def _measure_one(self):
        for path in self.files():
            with suppress(OSError):
                if "height" not in self.library.video(path):
                    self.library.update(path, **measure(path))
                    return

    def note(self, label, text):
        with self.lock:
            line = [time.strftime("%H:%M:%S"), label, text]
            self.log.append([next(self.log_ids), *line])
            print(*line, sep="  ", flush=True)

    def collect_log(self):
        with self.lock:
            for job in self.jobs.values():
                while job.lines:
                    self.note(job.label, job.lines.popleft())

    def collect_alerts(self):
        """Notify about creators who just went live."""
        with self.lock:
            for number, job in self.jobs.items():
                lives = getattr(job, "went_live", ())
                while lives:
                    name = lives.popleft()
                    new = self.library.went_live(name)
                    # Whoever presses "right now" knows that the live is on.
                    if new and self.targets[number][2] != "manual":
                        self.alert(name)

    def alert(self, name="", text="", sign="⚠️"):
        with self.lock:
            number, now = next(self.alert_ids), time.time()
            self.alerts.append({"id": number, "name": name, "text": text, "time": now})
        self.push.send()
        if name:
            message = f"🟢 {name} is live"
            if re.fullmatch(r"@[\w.]+", name):
                message += f"\nhttps://www.tiktok.com/{name}/live"
            bot.send(message)
        elif text:
            bot.send(f"{sign} {text}")

    def recent_alerts(self):
        """What a push is about: the last minute's news, or else the latest."""
        alerts = list(self.alerts)
        return [a for a in alerts if time.time() - a["time"] < 60] or alerts[-1:]

    # What the page shows

    def raw_files(self):
        """creator -> the file that is being recorded right now."""
        found = {}
        if any(
            job.active and isinstance(job, backend.Recorder)
            for job in self.jobs.values()
        ):
            for end in RAW_ENDS:
                for path in self.folder().glob(f"*{end}"):
                    if recording(path):
                        name = creator_of(path.name, self.library.creators)
                        found[name] = path
        return found

    def _show_job(self, number, job):
        return {
            "id": number,
            "name": job.label,
            "status": job.status,
            "detail": job.detail,
            "since": getattr(job, "recording_since", None),
            "active": job.active,
            "telegram": self._sends(number),
            "creator": getattr(job, "creator", None),
            "stoppable": isinstance(job, backend.Recorder)
            and job.active
            and not job.stopping,
        }

    def _show_creator(self, name, job):
        lives = self.library.lives.get(name)
        return {
            **self.library.creators[name],
            "name": name,
            "on": name in self.restarts or bool(job and job["stoppable"]),
            "job": job,
            "avatar": avatars.version(name),
            "last": lives[-1] if lives else None,
            # For the timetable.
            "recent": [
                live[:2] for live in lives or [] if live[1] > time.time() - 8 * 3600
            ],
            "expected": self.forecast.expected(name, time.time())
            if name in self._waiting()
            else None,
        }

    def _show_video(self, path):
        info, known = path.stat(), self.library.video(path)
        return {
            "name": path.name,
            "creator": creator_of(path.name, self.library.creators),
            "size": info.st_size,
            "time": info.st_mtime,
            **{
                key: known.get(key)
                for key in (
                    "favourite",
                    "duration",
                    "width",
                    "height",
                    "sent",
                    "queue",
                    "error",
                    "tries",
                )
            },
        }

    def state(self):
        with self.lock:
            self.collect()
            jobs = {n: self._show_job(n, job) for n, job in self.jobs.items()}
            latest = {job["name"]: job for job in jobs.values()}
            creators = [
                self._show_creator(name, latest.get(name))
                for name in self.library.creators
            ]
            log = list(self.log)
            videos = []
            for path in self.files():
                with suppress(OSError):
                    videos.append(self._show_video(path))
            recording_now = sorted(self.raw_files())
        folder = self.folder()
        free = shutil.disk_usage(folder).free if folder.exists() else None
        return {
            "now": time.time(),
            "creators": creators,
            "jobs": [
                job for job in jobs.values() if job["name"] not in self.library.creators
            ],
            "recording": recording_now,
            "videos": videos,
            "log": log,
            "alerts": list(self.alerts),
            "telegram": self.telegram.account(),
            "bot": bot.name(),
            "free": free,
            "low": self.low,
            "helper": time.time() - self.helper_seen < 180,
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
            **self.library.options,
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
        message = ""
        backend.build_args({**settings, "telegram": False})
        if "sessionid_ss" in logins:
            logins["sessionid_ss"] = webui_tiktok.clean(logins["sessionid_ss"])
        if session := logins.get("sessionid_ss"):
            name, centre = webui_tiktok.check(session, settings["proxy"].strip())
            if centre:
                logins["tt-target-idc"] = centre
                message = f"Logged in to TikTok as @{name}."
            elif name is None:
                message = "Saved. The TikTok login could not be checked now."
            else:
                message = (
                    "Saved, but TikTok does not accept this login. Log in on "
                    "tiktok.com again and copy sessionid_ss once more."
                )
        with self.lock:
            self.library.set_options(data)
            backend.save_logins(logins)
            backend.write_private_json(backend.SETTINGS, settings)
            self.library.save()
            self.next_housekeeping = 0
            if "sessionid_ss" in logins:
                self._use_new_login()
        return message

    def _use_new_login(self):
        """Recorders read the login when they start. Leave running recordings."""
        for number, job in list(self.jobs.items()):
            name = job.label
            if (
                name in self.library.creators
                and job.active
                and not job.stopping
                and job.status
                in ("Starting", "Waiting for live", "Login needed", "Retrying")
                and self.targets[number][2] != "manual"
            ):
                self.restarts.add(name)
                self.stop(number)

    def shut_down(self):
        """Stop everything and wait until the videos are converted."""
        with self.lock:
            self.closing = True
        self.stop()
        while any(job.active for job in list(self.jobs.values())):
            self.collect()
            time.sleep(0.2)
        self.collect()
        self.library.save()


def recording(path):
    """Whether the file grew a moment ago."""
    try:
        return time.time() - path.stat().st_mtime < 60
    except OSError:
        return False


def measure(path):
    """Length and picture size, with 0 for what FFmpeg cannot tell."""
    command = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json"]
    command += ["-show_entries", "stream=width,height:format=duration", str(path)]
    found = {"duration": 0, "width": 0, "height": 0}
    with suppress(OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=20
        )
        data = json.loads(result.stdout)
        found["duration"] = float(data["format"]["duration"])
        for stream in data["streams"]:
            found.update(width=stream["width"], height=stream["height"])
    return found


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
        path = unquote(urlparse(self.path).path)
        # The Mac's helper knows no password. All it learns is one word.
        if not (self.password and path == "/api/awake") and not self._allowed():
            return
        try:
            if path == "/api/state":
                self._json(self.manager.state())
            elif path == "/api/settings":
                self._json(self.manager.public_settings())
            elif path == "/api/awake":
                if urlparse(self.path).query == "helper":
                    self.manager.helper_seen = time.time()
                self._send(200, self.manager.awake().encode(), "text/plain")
            elif path == "/api/alerts":
                self._json(self.manager.recent_alerts())
            elif path == "/api/push":
                self._json({"key": self.manager.push.public_key()})
            elif path.startswith("/api/lives/"):
                name = path.removeprefix("/api/lives/")
                self._json(self.manager.library.lives.get(name, []))
            elif path.startswith("/avatar/"):
                image = avatars.path(path.removeprefix("/avatar/")).read_bytes()
                self._send(200, image, avatars.kind(image))
            elif path.startswith("/live/"):
                convert = urlparse(self.path).query == "h264"
                self._live(path.removeprefix("/live/"), convert)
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
        except (ConnectionError, TimeoutError):
            self.close_connection = True  # the browser left, e.g. while seeking

    def _live(self, creator, convert):
        path = self.manager.raw_files().get(creator)
        if path is None:
            raise FileNotFoundError(creator)
        # Nobody knows the length yet, so the end of the connection is the end.
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        webui_live.play(path, lambda: recording(path), self.wfile.write, convert)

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
        kind = "audio/mpeg" if path.suffix == ".mp3" else "video/mp4"
        self.send_header("Content-Type", kind)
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
        # Other websites cannot send these types without asking the server first.
        address = urlparse(self.path)
        if address.path == "/api/file":
            self._receive(parse_qs(address.query).get("name", [""])[0])
            return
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

    def _receive(self, name):
        """A file for Telegram, sent as it is."""
        # If it is refused, the rest of it is still on the way.
        self.close_connection = True
        if self.headers.get("Content-Type") != "application/octet-stream":
            self._json({"error": "Expected a file."}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            kept = self.manager.add_file(name, self.rfile, length)
            self._json({"message": f"{kept} is being sent to Telegram."})
        except (ValueError, OSError) as error:
            self._json({"error": str(error)}, 400)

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
            return manager.delete(manager.video(data["name"]))
        if path == "/api/favourite":
            return manager.favourite(data["name"], data["on"] is True)
        if path == "/api/clip":
            return manager.clip(
                *(data["name"], data["start"], data["end"]),
                *(data.get("sound") is True, data.get("telegram") is True),
            )
        if path == "/api/creator":
            flags = {
                key: data[key]
                for key in ("on", "telegram", "remove")
                if isinstance(data.get(key), bool)
            }
            return manager.change_creator(data["name"], mode=data.get("mode"), **flags)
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
    Thread(target=bot.listen, args=(manager,), daemon=True).start()
    while not stop.wait(0.5):
        try:
            manager.tick()
        except Exception:  # one bad file must not end the alerts
            traceback.print_exc()
    print("Stopping. Recordings are being converted...", flush=True)
    manager.shut_down()


if __name__ == "__main__":
    sys.exit(main())

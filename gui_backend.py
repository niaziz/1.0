"""Runs recorders for gui.py. No tkinter here, so it can be tested anywhere."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from threading import Thread

from control import OUTPUT, ROOT

SETTINGS = ROOT / "gui_settings.json"
COOKIES = ROOT / "src" / "cookies.json"
TELEGRAM = ROOT / "src" / "telegram.json"

DEFAULTS = {
    "targets": "",
    "mode": "automatic",
    "output": str(OUTPUT),
    "interval": "1",
    "max_minutes": "",
    "proxy": "",
    "bitrate": "",
    "quality": "best",
    "telegram": False,
}

# The recorder converts its video on Ctrl+C. A windowed program on Windows has no
# console to send that through, so the child raises it itself once the file named
# in argv[1] appears.
LAUNCH = """
import os, runpy, signal, sys, threading, time
stop_file = sys.argv.pop(1)
def wait_for_stop():
    while not os.path.exists(stop_file):
        time.sleep(0.2)
    if hasattr(signal, "pthread_kill"):
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
    else:
        signal.raise_signal(signal.SIGINT)
signal.signal(signal.SIGINT, signal.default_int_handler)
os.environ["RECORDER_PACE_FILE"] = os.path.join(os.path.dirname(stop_file), "pace")
threading.Thread(target=wait_for_stop, daemon=True).start()
sys.path.insert(0, "src")
try:
    runpy.run_path("src/main.py", run_name="__main__")
except KeyboardInterrupt:
    pass
"""

UPLOAD = """
import sys
sys.path.insert(0, "src")
from upload.telegram import Telegram
Telegram().upload(sys.argv[1], int(sys.argv[2]), float(sys.argv[3]))
"""

# The recorder, except that it waits for the end of a live instead of recording.
ALERT_ONLY = LAUNCH.replace(
    "try:\n",
    """from core.tiktok_recorder import TikTokRecorder
from utils.logger_manager import logger
def wait_for_end(self, user, room_id):
    logger.info("Alert only, not recording.")
    while self.tiktok.is_room_alive(room_id):
        time.sleep(60)
TikTokRecorder.start_recording = wait_for_end
try:
""",
    1,
)

# Converts a recording that a crash or power cut left behind.
REPAIR = """
import sys
sys.path.insert(0, "src")
from utils.video_management import VideoManagement
if not VideoManagement.convert_to_mp4(sys.argv[1]):
    sys.exit(1)
"""

# Cuts argv: source, start, seconds, target. The target appears when it is whole.
CLIP = """
import os, subprocess, sys
source, start, seconds, target = sys.argv[1:]
part = target + ".cutting"
command = ["ffmpeg", "-v", "error", "-y", "-ss", start, "-t", seconds, "-i", source]
if target.endswith(".mp3"):
    command += ["-vn", "-c:a", "libmp3lame", "-q:a", "2", "-f", "mp3"]
elif float(seconds) <= 900:
    # Encoding again makes the cut exact, and is quick enough for a clip.
    command += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    command += ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"]
    command += ["-movflags", "+faststart", "-f", "mp4"]
else:
    command += ["-c", "copy", "-movflags", "+faststart", "-f", "mp4"]
result = subprocess.run([*command, part], stdin=subprocess.DEVNULL)
if result.returncode or not os.path.getsize(part):
    if os.path.exists(part):
        os.remove(part)
    sys.exit(1)
os.replace(part, target)
"""

_LOG_LINE = re.compile(r"\[([*!])\] \d{4}-\d\d-\d\d \d\d:\d\d:\d\d - (.*)")
_PROGRESS = re.compile(r"\[[# ]{30}\]\s+(\d+)%")


def parse_targets(text):
    """Turns usernames, links and room IDs into [(label, recorder arguments)]."""
    targets = {}
    for word in re.split(r"[\s,;]+", text.strip()):
        if not word:
            continue
        profile = re.search(r"tiktok\.com/@([\w.]+)", word)
        if profile:
            name = profile[1]
        elif re.match(r"(?:https?://)?(?:(?:www|m|vm|vt)\.)?tiktok\.com/", word):
            targets[word] = ["-url", word]
            continue
        elif re.fullmatch(r"\d{15,}", word):
            targets[f"Room {word}"] = ["-room_id", word]
            continue
        else:
            name = word.lstrip("@")
        if not re.fullmatch(r"[\w.]+", name):
            raise ValueError(f"“{word}” is not a TikTok username or link.")
        targets[f"@{name}"] = ["-user", name]
    return list(targets.items())


def _whole_number(value, name):
    if not re.fullmatch(r"[0-9]+", value) or int(value) < 1:
        raise ValueError(f"{name} must be a whole number, 1 or more.")
    return int(value)


def build_args(settings):
    """The recorder arguments shared by all targets. Raises ValueError."""
    output = settings["output"].strip()
    if not output:
        raise ValueError("Choose a folder for the recordings.")
    interval = _whole_number(settings["interval"].strip(), "The check interval")
    args = ["-mode", settings["mode"], "-automatic_interval", str(interval)]
    args += ["-output", str(Path(output).expanduser()), "-no-update-check"]
    if minutes := settings["max_minutes"].strip():
        minutes = _whole_number(minutes, "The maximum length")
        args += ["-duration", str(minutes * 60)]
    if proxy := settings["proxy"].strip():
        if not re.match(r"\w+://\S+$", proxy):
            raise ValueError("The proxy must look like http://user:pass@host:port.")
        args += ["-proxy", proxy]
    if (quality := settings.get("quality", "best")) not in ("best", "h264"):
        raise ValueError("Unknown quality.")
    if quality == "h264":
        args.append("-h264")
    if bitrate := settings["bitrate"].strip():
        if not re.fullmatch(r"[1-9][0-9]*[kKmM]", bitrate):
            raise ValueError("The bitrate must look like 1000k or 2M.")
        args += ["-bitrate", bitrate]
    if settings["telegram"]:
        if not telegram_ready():
            raise ValueError("Fill in the Telegram API ID and hash first.")
        args.append("-telegram")
    return args


def read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_private_json(path, data):
    """These files hold logins, so a new one is readable by its owner only."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.write("\n")


def load_settings():
    saved = read_json(SETTINGS)
    return {
        key: saved[key] if type(saved.get(key)) is type(default) else default
        for key, default in DEFAULTS.items()
    }


def save_logins(logins):
    """Stores sessionid_ss, api_id, api_hash and chat_id, or those given."""
    logins = {key: value.strip() for key, value in logins.items()}
    if logins.get("api_id") and not logins["api_id"].isdecimal():
        raise ValueError("The Telegram API ID is a number.")
    for path, keys in (
        (COOKIES, ("sessionid_ss", "tt-target-idc")),
        (TELEGRAM, ("api_id", "api_hash", "chat_id")),
    ):
        old = read_json(path)
        new = {key: logins[key] for key in keys if key in logins}
        # Keep the files, and what else they hold, untouched when possible.
        if any(str(old.get(key, "")) != value for key, value in new.items()):
            write_private_json(path, {**old, **new})


def telegram_ready():
    config = read_json(TELEGRAM)
    return bool(config.get("api_id") and config.get("api_hash"))


class Job:
    """A child process whose output lines become a status."""

    def __init__(self, label, command, status="Starting"):
        self.label = label
        self.status = status
        self.detail = ""
        self.error = ""
        self.lines = deque()  # log lines the window has not shown yet
        self._said = deque(maxlen=8)
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-c", *command],
            cwd=ROOT,
            env={**os.environ, "PYTHONUTF8": "1"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            # Ctrl+C in the terminal that opened the window must not reach it.
            start_new_session=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()

    @property
    def active(self):
        return self._reader.is_alive()

    def _read(self):
        with self.process.stdout as output:
            for line in output:
                self.handle_line(line.rstrip())
        self.process.wait()
        self.finish()

    def handle_line(self, line):
        if progress := _PROGRESS.search(line):
            self.status, self.detail = "Uploading", f"{progress[1]}%"
        elif match := _LOG_LINE.match(line):
            level, message = match.groups()
            if message and "PRESS CTRL + C" not in message:
                # Every check says the same lines while the creator is offline.
                if self.status != "Waiting for live":
                    self._said.clear()
                if message not in self._said:
                    self._said.append(message)
                    self.lines.append(message)
                self.handle_message(level == "!", message)

    def handle_message(self, is_error, message):
        raise NotImplementedError

    def finish(self):
        raise NotImplementedError


# Stopping now would cut off the MP4 or the upload, so stop waits for these.
_FINISHING = ("Converting", "Saved", "Uploading")


class Recorder(Job):
    SCRIPT = LAUNCH
    refused = ""  # why TikTok does not show the live

    def __init__(self, label, args):
        self.stopping = False
        # Followers mode records several lives at once: one status can't fit all.
        self._many = "followers" in args
        self.recording_since = None
        self.online = False
        self.creator = None  # who is live, when it is only one
        self.went_live = deque()  # names of creators whose live just started
        self.saved = deque()  # finished files, as (path, False if damaged)
        self._stop_dir = tempfile.TemporaryDirectory(prefix="tiktok-recorder-")
        self._stop_file = Path(self._stop_dir.name) / "stop"
        self._pace = None
        super().__init__(label, [self.SCRIPT, str(self._stop_file), *args])

    def stop(self):
        """Asks the recorder to stop and convert. It keeps running until done."""
        if self.active and not self.stopping:
            self.stopping = True
            if self.status in _FINISHING:
                self.detail = "Stops after this"
            else:
                self.status, self.detail = "Stopping", ""
                self._stop_file.touch()

    def set_pace(self, seconds):
        """How long to wait between two checks, from now on."""
        if self.active and seconds != self._pace:
            # Replaced in one go, as the recorder may read it at any moment.
            new = self._stop_file.with_name("pace.new")
            new.write_text(str(seconds))
            os.replace(new, self._stop_file.with_name("pace"))
            self._pace = seconds

    def handle_message(self, is_error, message):
        if is_error:
            self.error = message
        if live := re.match(r"(@\S+) is live\.", message):
            self.went_live.append(live[1])
            self.creator = None if self._many else live[1]
            self.online = True
        if message.startswith("Finished converting "):
            self.saved.append((Path(message[len("Finished converting ") :]), True))
        elif damaged := re.match(r"Converted (.+\.mp4), but ", message):
            self.saved.append((Path(damaged[1]), False))
        if message.startswith("TikTok shows this live only to logged-in"):
            self.refused = message
        elif message.startswith("Started recording"):
            self.refused = ""
        if self._many:
            self._set("Watching follows", message)
        elif "Retrying in" in message:
            if self.online:
                message = f"Online, but not recording. {message}"
            self._set("Retrying", message)
        elif message.startswith("Started recording"):
            self.error = ""
            self._set("Recording", "")
            self.recording_since = self.recording_since or time.time()
        elif message.startswith("Quality: "):
            self.detail = message[len("Quality: ") :]
        elif message.startswith("Alert only"):
            self.error = ""
            self._set("Live now", "Alert only, not recording")
        elif message.startswith("Recording finished"):
            self.error = ""
            self._set("Converting", "Making the MP4")
        elif message.startswith("Finished converting"):
            self._set("Saved", Path(message[len("Finished converting ") :]).name)
        elif message.startswith("Converted "):  # finished, but maybe damaged
            self._set("Saved", message)
        elif message.startswith("Uploading video"):
            self._set("Uploading", "")
        elif message.startswith("Waiting "):
            self.online = False
            if self.refused:
                self._set("Login needed", self.refused)
                self.refused = ""
            else:
                self._set("Waiting for live", f"Offline at {time.strftime('%H:%M')}")
        elif is_error:
            self.detail = message

    def _set(self, status, detail):
        if status != "Recording":
            self.recording_since = None
        if self.stopping and status not in _FINISHING:
            self._stop_file.touch()
            self.status, self.detail = "Stopping", detail if self._many else ""
            return
        self.status, self.detail = status, detail

    def finish(self):
        self.recording_since = None
        # The recorder logs its errors and exits with 0 either way.
        if self.status == "Saved":
            self.status = "Finished"
        elif self._many and self.stopping:
            self.status, self.detail = "Stopped", ""
        elif self.error and not (self.stopping and self.status == "Stopping"):
            self.status, self.detail = "Failed", self.error
        elif self.stopping:
            self.status, self.detail = "Stopped", ""
        elif self.process.returncode:
            self.status = "Failed"
            self.detail = f"The recorder quit (code {self.process.returncode})."
        else:
            self.status = "Finished"
        self._stop_dir.cleanup()


class Watcher(Recorder):
    """Tells when a creator goes live, without recording."""

    SCRIPT = ALERT_ONLY


class FileJob(Job):
    """Makes one file. Any output is the reason why it failed."""

    def __init__(self, label, status, script, *args):
        super().__init__(label, [script, *map(str, args)], status)

    def handle_line(self, line):
        match = _LOG_LINE.match(line)
        message = match[2] if match else line.strip()
        if message:
            self.lines.append(message)
            self.error = message

    def finish(self):
        self.status = "Failed" if self.process.returncode else "Finished"
        self.detail = self.error if self.process.returncode else ""


class Upload(Job):
    def __init__(self, path, part=1, start=0):
        self.done = False
        self.reached = [part, start]  # where a large video has to continue
        super().__init__(
            f"Upload {path.name}", [UPLOAD, str(path), str(part), str(start)]
        )

    def handle_message(self, is_error, message):
        if sent := re.match(r"Parts sent: (\d+), up to second ([\d.]+)", message):
            self.reached = [int(sent[1]) + 1, float(sent[2])]
        if is_error:
            self.error = message
        elif "successfully uploaded" in message:
            self.done = True

    def finish(self):
        self.status = "Finished" if self.done else "Failed"
        self.detail = "" if self.done else self.error or "The upload quit."
        # Telethon asks for the phone number on a terminal, and there is none.
        if "EOF when reading" in self.detail:
            self.detail = (
                "Telegram needs a login first. Connect it in the web page's "
                "Settings, or in a terminal run “uv run python control.py” and "
                "type “upload” once."
            )

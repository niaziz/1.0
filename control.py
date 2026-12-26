"""Simple command console. Put in the repo folder, run: uv run python control.py"""

import os
import re
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "recordings"
LOG = ROOT / "recorder.log"
WINDOWS = os.name == "nt"

# On Windows, stop sends Ctrl+Break: treat it like Ctrl+C so the video is finished.
LAUNCH = (
    "import runpy, signal, sys;"
    "hasattr(signal, 'SIGBREAK') and "
    "signal.signal(signal.SIGBREAK, signal.default_int_handler);"
    "sys.path.insert(0, 'src');"
    "runpy.run_path('src/main.py', run_name='__main__')"
)

recorder = None


def running():
    return recorder is not None and recorder.poll() is None


def start(user):
    global recorder
    user = user.lstrip("@")
    if not re.fullmatch(r"[\w.]+", user):
        print("Usage: start username")
        return
    if running():
        print("Already running. Type stop first.")
        return
    OUTPUT.mkdir(exist_ok=True)
    args = [
        "-user",
        user,
        "-mode",
        "automatic",
        "-automatic_interval",
        "1",
        "-output",
        str(OUTPUT),
        "-no-update-check",
    ]
    options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if WINDOWS
        else {"start_new_session": True}
    )
    with LOG.open("a") as log:
        recorder = subprocess.Popen(
            [sys.executable, "-c", LAUNCH, *args],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            **options,
        )
    print(f"Watching {user}. Recording starts when they are LIVE. Details: {LOG.name}")


def stop():
    if not running():
        print("Nothing is running.")
        return
    print("Stopping and finishing the video, please wait...")
    recorder.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
    while running():
        try:
            recorder.wait()
        except KeyboardInterrupt:
            print("Still finishing the video, please wait.")
    print("Stopped.")


def finished_videos():
    """MP4s that are not being recorded or converted, oldest first."""
    videos = [
        path
        for path in OUTPUT.glob("*.mp4")
        if not path.name.endswith(("_flv.mp4", "_recording.mp4"))
        and not (OUTPUT / f"{path.stem}_flv.mp4").exists()
        and not (OUTPUT / f"{path.stem}_hls.ts").exists()
    ]
    return sorted(videos, key=lambda path: path.stat().st_mtime)


def latest_recording():
    """Every part of the newest recording: name.mp4, name_part2.mp4, ..."""
    videos = finished_videos()
    if not videos:
        return []

    def base(path):
        return re.sub(r"_part\d+$", "", path.stem)

    return [path for path in videos if base(path) == base(videos[-1])]


def upload(name):
    if name:
        videos = [Path(name) if Path(name).exists() else OUTPUT / name]
    else:
        videos = latest_recording()
    if not videos or not videos[0].is_file():
        print("No finished video found.")
        return
    sys.path.insert(0, str(ROOT / "src"))
    from upload.telegram import Telegram

    for path in videos:
        print(f"Uploading {path.name}")
        Telegram().upload(str(path.resolve()))


def main():
    os.chdir(ROOT)  # keeps the Telegram login file in one place
    print("Commands: start username | stop | upload [file] | status | quit")
    while True:
        try:
            words = input("> ").strip().split(maxsplit=1)
            if not words:
                continue
            command, value = words[0].lower(), words[1] if len(words) > 1 else ""
            if command == "start":
                start(value)
            elif command == "stop":
                stop()
            elif command == "upload":
                upload(value.strip("\"'"))
            elif command == "status":
                print("Running." if running() else "Not running.")
            elif command in ("quit", "exit"):
                break
            else:
                print("Unknown command.")
        except (KeyboardInterrupt, EOFError):
            print()
            break
        except Exception as error:
            print(f"Error: {error}")
    if running():
        stop()


if __name__ == "__main__":
    main()

"""Plays a recording that is still being written, from about the latest moment."""

import os
import struct
import subprocess
import sys
import time
from collections import deque
from threading import Lock, Thread

from control import ROOT

sys.path.append(str(ROOT / "src"))
from utils.mp4_dimensions import FLV_HEVC, enhanced_hevc_tag  # noqa: E402

FLV_START = b"FLV\x01"
FLV_HEADER = FLV_START + b"\x05\x00\x00\x00\x09\x00\x00\x00\x00"
TAG_HEADER = 11
TS_PACKET = 188
START_BACK = 4 * 1024 * 1024
SECONDS_BACK = 5
# FFmpeg reads no faster than the live is recorded, so this much silence is an end.
MAX_SILENCE = 60


def _tag_size(data, at):
    """The size of the whole FLV tag at this place, 0 if there is none, or None
    if more data is needed."""
    if len(data) < at + TAG_HEADER:
        return None
    if data[at] not in (8, 9, 18) or data[at + 8 : at + 11] != b"\0\0\0":
        return 0
    size = TAG_HEADER + int.from_bytes(data[at + 1 : at + 4], "big")
    if len(data) < at + size + 4:
        return None
    return size + 4 if struct.unpack_from(">I", data, at + size)[0] == size else 0


def _time(tag):
    """The tag's milliseconds. The highest byte comes last."""
    return int.from_bytes(tag[7:8] + tag[4:7], "big")


def _kind(tag):
    """Says "video setup", "audio setup", "key frame" or ""."""
    body = tag[TAG_HEADER : TAG_HEADER + 2]
    if tag[0] == 8 and len(body) == 2 and body[0] >> 4 == 10 and body[1] == 0:
        return "audio setup"
    if tag[0] == 9 and len(body) == 2 and body[0] & 15 in (7, 12):
        if body[1] == 0:
            return "video setup"
        if body[0] >> 4 == 1:
            return "key frame"
    return ""


def flv_tags(read):
    """Whole FLV tags from read(), which gives b"" at the end. Skips what is no tag,
    such as the header in front of every new connection."""
    data, at = bytearray(), 0
    while True:
        size = _tag_size(data, at)
        if size:
            yield bytes(data[at : at + size])
            at += size
        elif size == 0:
            # A connection broke off inside a tag. The next one starts with a header.
            found = data.find(FLV_START, at)
            at = found + len(FLV_HEADER) if found >= 0 else at + 1
        # Random bytes can look like the start of a huge tag. Real ones are small.
        elif len(data) - at > START_BACK:
            at += 1
        else:
            del data[:at]
            at = 0
            if not (more := read()):
                return
            data += more


class _Walk:
    """Goes from tag to tag through a file that grows, without reading it all."""

    def __init__(self, path):
        self.path = path
        self.lock = Lock()
        self.at = 0
        self.last = 0
        self.setups = {}
        # place, time and setups of the latest key frames
        self.key_frames = deque(maxlen=20)

    def go_on(self):
        with self.lock, open(self.path, "rb", buffering=64 * 1024) as file:
            end = os.fstat(file.fileno()).st_size
            while self.at + 32 <= end:
                file.seek(self.at)
                header = file.read(32)
                if header.startswith(FLV_START):
                    self.at += len(FLV_HEADER)
                    continue
                size = TAG_HEADER + int.from_bytes(header[1:4], "big")
                known = header[0] in (8, 9, 18) and header[8:11] == b"\0\0\0"
                if known and self.at + size + 4 > end and size < START_BACK:
                    break
                file.seek(self.at + size)
                if not known or file.read(4) != size.to_bytes(4, "big"):
                    if not self._next_connection(file, end):
                        break
                    continue
                kind = _kind(header)
                if kind.endswith("setup"):
                    file.seek(self.at)
                    self.setups = {**self.setups, kind: file.read(size + 4)}
                elif kind == "key frame":
                    self.key_frames.append((self.at, _time(header), self.setups))
                if header[0] != 18:
                    self.last = _time(header)
                self.at += size + 4

    def _next_connection(self, file, end):
        """A connection broke off inside a tag. The next one starts with a header."""
        at = self.at + 1
        while at < end:
            file.seek(at)
            data = file.read(1024 * 1024)
            if (found := data.find(FLV_START)) >= 0:
                self.at = at + found
                return True
            at += max(len(data) - len(FLV_START) + 1, 1)
        return False

    def start(self):
        """Where to begin, some seconds back so that the picture comes at once."""
        self.go_on()
        with self.lock:
            for place, moment, setups in reversed(self.key_frames):
                if not 0 <= self.last - moment < SECONDS_BACK * 1000:
                    return place, setups
            if self.key_frames:
                return self.key_frames[0][0], self.key_frames[0][2]
            return 0, self.setups


_walks = {}  # so that a long recording is gone through only once


def _walk(path):
    size = path.stat().st_size
    walk = _walks.get(path)
    if walk is None or walk.at > size:
        while len(_walks) >= 20:
            _walks.pop(next(iter(_walks)), None)
        walk = _walks[path] = _Walk(path)
    return walk


def follow(path, going, start=0):
    """Reads on as the file grows, until going() says no or nothing comes."""
    with open(path, "rb") as file:
        file.seek(start)
        quiet_since = time.time()
        while time.time() - quiet_since < MAX_SILENCE:
            if data := file.read(64 * 1024):
                quiet_since = time.time()
                yield data
            elif going():
                time.sleep(0.3)
            else:
                return


def stream(path, going):
    """What FFmpeg gets: an FLV from a key frame on, or an MPEG-TS as it is."""
    if path.name.endswith(".ts"):
        start = max(path.stat().st_size - START_BACK, 0)
        yield from follow(path, going, start - start % TS_PACKET)
        return
    start, setups = _walk(path).start()
    data = follow(path, going, start)
    yield FLV_HEADER
    started = False
    last = shift = 0
    for tag in flv_tags(lambda: next(data, b"")):
        kind = _kind(tag)
        if not started:
            if kind != "key frame":
                continue
            last = _time(tag)
            for setup in setups.values():
                # The setup has to carry the time at which the picture starts.
                yield enhanced_hevc_tag(setup[:4] + tag[4:8] + setup[8:])
            started = True
        if tag[0] != 18:
            now = _time(tag) + shift
            # A new connection can start its clock again. Players need one clock.
            if not last - 1000 < now < last + 10_000:
                shift += last + 40 - now
                now = last + 40
            last = max(last, now)
            clock = now.to_bytes(4, "big")
            yield enhanced_hevc_tag(tag[:4] + clock[1:] + clock[:1] + tag[8:])


def play(path, going, write, convert=False):
    """Sends an MP4 that plays while it is being made. `convert` turns H.265, which
    not every browser plays, into smaller H.264."""
    command = ["ffmpeg", "-v", "error", "-i", "pipe:0"]
    command += ["-c", "copy", "-f", "mp4"]
    if convert:
        command += ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency"]
        command += ["-pix_fmt", "yuv420p", "-g", "60", "-vf", "scale=-2:'min(960,ih)'"]
    elif not path.name.endswith(".ts"):
        setup = _walk(path).start()[1].get("video setup", bytes(TAG_HEADER + 1))
        if setup[TAG_HEADER] & 15 == FLV_HEVC:
            command += ["-tag:v", "hvc1"]  # the only name that Apple knows
    command += ["-movflags", "frag_keyframe+empty_moov+default_base_moof"]
    command += ["-frag_duration", "500000", "pipe:1"]
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
    )
    gone = []

    def feed():
        try:
            for data in stream(path, lambda: not gone and going()):
                view = memoryview(data)
                while view:
                    view = view[process.stdin.write(view) :]
        except OSError:
            pass  # FFmpeg or the file is gone
        finally:
            process.stdin.close()

    feeder = Thread(target=feed, daemon=True)
    feeder.start()
    try:
        while data := process.stdout.read(64 * 1024):
            write(data)
    finally:
        gone.append(True)
        process.kill()
        process.wait()
        feeder.join(5)
        process.stdout.close()

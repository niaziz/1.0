"""Plays a recording that is still being written, from about the latest moment."""

import os
import struct
import subprocess
import sys
import time
from threading import Thread

from control import ROOT

sys.path.append(str(ROOT / "src"))
from utils.mp4_dimensions import FLV_HEVC, enhanced_hevc_tag  # noqa: E402

TAG_HEADER = 11
TS_PACKET = 188
START_BACK = 4 * 1024 * 1024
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
            at += 1
        # Random bytes can look like the start of a huge tag. Real ones are small.
        elif len(data) - at > START_BACK:
            at += 1
        else:
            del data[:at]
            at = 0
            if not (more := read()):
                return
            data += more


def _setups(path):
    """The last video and audio setups in the file, and where its tags end."""
    setups = {}
    with open(path, "rb") as file:
        end = os.fstat(file.fileno()).st_size
        at = 0
        while at + 32 <= end:
            file.seek(at)
            header = file.read(32)
            if header[:3] == b"FLV":
                at += 13
                continue
            size = TAG_HEADER + int.from_bytes(header[1:4], "big") + 4
            if header[0] not in (8, 9, 18) or header[8:11] != b"\0\0\0":
                at += 1
                continue
            if at + size > end:
                break
            if (kind := _kind(header)).endswith("setup"):
                file.seek(at)
                setups[kind] = file.read(size)
            at += size
    return setups


def follow(path, going):
    """Reads on as the file grows, until going() says no or nothing comes."""
    with open(path, "rb") as file:
        size = os.fstat(file.fileno()).st_size
        start = max(size - START_BACK, 0)
        if path.name.endswith(".ts"):
            start -= start % TS_PACKET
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
    data = follow(path, going)
    if path.name.endswith(".ts"):
        yield from data
        return
    setups = _setups(path)
    yield b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"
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


def play(path, going, write):
    """Sends an MP4 that any Chromium can play while it is being made."""
    command = ["ffmpeg", "-v", "error", "-i", "pipe:0"]
    command += ["-c", "copy", "-f", "mp4"]
    if not path.name.endswith(".ts"):
        setup = _setups(path).get("video setup", bytes(TAG_HEADER + 1))
        if setup[TAG_HEADER] & 15 == FLV_HEVC:
            command += ["-tag:v", "hvc1"]  # the only name that Apple knows
    command += ["-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"]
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

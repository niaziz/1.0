"""Writes a live stream to disk while it is being recorded."""

# Mp4Recording pipes the stream into FFmpeg, which copies it into an MP4 at once.
# The MP4 is written in fragments, so what was recorded stays playable if the
# program or the computer stops. FFmpeg 7.1 and newer turn it into a plain MP4 when
# it is closed; for older versions the missing duration is filled in.
#
# One MP4 holds one continuous piece of video. A reconnect, a timestamp restart or a
# new resolution starts the next part: name.mp4, name_part2.mp4, name_part3.mp4.
#
# RawRecording saves the stream as it arrives and converts it at the end.

import os
import struct
import subprocess
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from threading import Thread

from utils.flv_stitcher import (
    _AUDIO,
    _PREV_TAG_SIZE,
    _SCRIPT,
    _TAG_HEADER_SIZE,
    _VIDEO,
    _encode,
    _is_end_of_sequence,
    _is_keyframe,
    _is_media,
    _timestamp,
)
from utils.logger_manager import logger
from utils.mp4_dimensions import (
    FLV_HEVC,
    _boxes,
    _children,
    _read_moov,
    _same_config,
    enhanced_hevc_tag,
    fix_mp4_dimensions,
)
from utils.video_management import VideoManagement

# The name of an MP4 while it is being recorded.
RECORDING_SUFFIX = "_recording.mp4"
RAW_SUFFIXES = {"flv": "_flv.mp4", "hls": "_hls.ts"}

_FLV_HEADER_SIZE = 13  # 9-byte header and the first PreviousTagSize
# Timestamps of one track that go back or ahead further than this are a new timeline.
_BACKWARD_MS = 1_000
_FORWARD_MS = 60_000
# A stream may stamp its first frames 0, or send its audio setup a little late.
_START_MS = 1_000
# Audio without any video this long is recorded as audio only.
_AUDIO_ONLY_MS = 2_000
# An MP4 larger than this holds video: FFmpeg accepted the stream.
_STARTED_BYTES = 4096
# How much of a part is kept in memory until then.
_MAX_UNCONFIRMED = 64 * 1024 * 1024


class RawRecording:
    """Saves the stream as it arrives and converts it when it is closed."""

    def __init__(self, base, protocol, bitrate=None, ffmpeg_path=None):
        self._path = f"{base}{RAW_SUFFIXES[protocol]}"
        self._bitrate = bitrate
        self._ffmpeg_path = ffmpeg_path
        self._file = open(self._path, "wb")

    def start_connection(self):
        """The conversion finds the connections by itself."""

    def write(self, data):
        self._file.write(data)
        self._file.flush()

    def discard(self):
        self._file.close()
        Path(self._path).unlink(missing_ok=True)

    def close(self):
        """Returns the finished MP4s and the raw files that were not converted."""
        self._file.close()
        logger.info(f"Recording finished: {Path(self._path).resolve()}\n")
        mp4 = VideoManagement.convert_to_mp4(
            self._path, self._bitrate, self._ffmpeg_path
        )
        if mp4:
            return [mp4], []
        return [], [self._path]


class Mp4Recording:
    """Writes the stream straight to MP4, in parts where it is interrupted."""

    def __init__(self, base, protocol, ffmpeg_path=None):
        self._base = base
        self._protocol = protocol
        self._cmd = ffmpeg_path or "ffmpeg"
        self._part = None
        self._raw = None  # takes over when FFmpeg cannot write the MP4
        self._saved = []
        self._reset_connection()

    def _reset_connection(self):
        self._buffer = bytearray()
        self._in_flv = False
        self._setups = {}  # tag type -> its codec setup tag
        self._held = []  # audio waiting for the first video
        self._reset_timeline()

    def _reset_timeline(self):
        self._shift = None  # what is taken off each timestamp
        self._newest = {}  # tag type -> newest timestamp written

    def start_connection(self):
        """Call before the first data of every connection."""
        if self._raw:
            return
        self._flush_held()
        self._finish_part()
        self._reset_connection()

    def write(self, data):
        if self._raw:
            self._raw.write(data)
        elif self._protocol == "hls":
            self._feed(data, data)
        else:
            self._buffer += data
            self._read_tags()

    def discard(self):
        """Removes the recording: too little arrived to be a video."""
        if self._raw:
            self._raw.discard()
            self._raw = None
        if self._part:
            self._part.close()
            Path(self._part.path).unlink(missing_ok=True)
            self._part = None
        for path in self._saved:
            Path(path).unlink(missing_ok=True)

    def close(self):
        """Returns the finished MP4s and the raw files that were not converted."""
        if not self._raw:
            self._flush_held()
            self._finish_part()
        left = []
        if self._raw:  # also set when the last part turned out to be unusable
            converted, left = self._raw.close()
            self._saved += converted
        return self._saved, left

    # --- FLV ---

    def _read_tags(self):
        buffer = self._buffer
        pos = 0
        while not self._raw:
            if buffer[pos : pos + 4] == b"FLV\x01":
                if len(buffer) < pos + _FLV_HEADER_SIZE:
                    break
                if self._in_flv:  # a new stream inside the same connection
                    rest = buffer[pos:]
                    self.start_connection()
                    if self._raw:
                        self._raw.write(rest)
                        return
                    self._buffer = buffer = rest
                    pos = 0
                self._in_flv = True
                pos += _FLV_HEADER_SIZE
                continue
            if not self._in_flv:
                if len(buffer) >= 4:
                    self._use_raw("the stream is not FLV", b"", buffer)
                    return
                break
            if len(buffer) < pos + _TAG_HEADER_SIZE:
                break
            size = int.from_bytes(buffer[pos + 1 : pos + 4], "big")
            end = pos + _TAG_HEADER_SIZE + size + _PREV_TAG_SIZE
            kind = buffer[pos] & 0x1F
            if kind not in (_AUDIO, _VIDEO, _SCRIPT):
                self._use_raw("the stream is damaged", b"", buffer[pos:])
                return
            if len(buffer) < end:
                break
            tag = bytes(buffer[pos:end])
            if int.from_bytes(tag[-_PREV_TAG_SIZE:], "big") not in (
                0,
                _TAG_HEADER_SIZE + size,
            ):
                self._use_raw("the stream is damaged", b"", buffer[pos:])
                return
            pos = end
            self._take_tag(kind, tag)
        if self._raw:
            self._raw.write(buffer[pos:])
            buffer.clear()
        else:
            del buffer[:pos]

    def _take_tag(self, kind, tag):
        body = tag[_TAG_HEADER_SIZE:-_PREV_TAG_SIZE]
        if kind == _SCRIPT or not body or _is_end_of_sequence(kind, body):
            return
        if not _is_media(kind, body):
            self._take_setup(kind, tag, body)
            return

        ts = _timestamp(tag)
        newest = self._newest.get(kind)
        if self._shift is not None and newest is not None:
            jump = ts - self._shift - newest
            if jump > _FORWARD_MS and self._length() < _START_MS:
                self._shift += jump  # the first frames were stamped 0
            elif jump > _FORWARD_MS or jump < -_BACKWARD_MS:
                self._finish_part()
                self._held = []
                self._reset_timeline()
                if self._raw:
                    self._raw.write(tag)
                    return

        if self._part is None:
            if kind == _AUDIO:
                if _VIDEO in self._setups:
                    return  # a part starts with a picture
                if self._shift is None:
                    self._shift = ts
                self._held.append((self._timed(kind, tag, ts), tag))
                if self._length() >= _AUDIO_ONLY_MS:
                    self._flush_held()
                return
            if not _is_keyframe(kind, body):
                return
            if self._shift is None:
                self._shift = ts
            self._flush_held(video=True)
        self._feed(self._timed(kind, tag, ts), tag)

    def _take_setup(self, kind, tag, body):
        known = self._setups.get(kind)
        self._setups[kind] = tag
        if known is not None:
            old = known[_TAG_HEADER_SIZE:-_PREV_TAG_SIZE]
            codec = body[0] & 0x0F
            if old == body or (
                kind == _VIDEO
                and old[:2] == body[:2]
                and not body[0] & 0x80
                and _same_config(old[5:], body[5:], codec)
            ):
                return
        if self._part is None:
            return
        if known is None and kind == _AUDIO and self._length() < _START_MS:
            self._feed(_encode(tag, self._length(), body), tag)
            return
        if kind == _VIDEO:
            logger.info("The stream changed its video format. Starting a new part.")
        self._finish_part()
        self._reset_timeline()
        if self._raw:
            self._raw.write(tag)

    def _length(self):
        return max(self._newest.values(), default=0)

    def _timed(self, kind, tag, ts):
        """The tag with its timestamp counted from the start of the part."""
        ts = max(ts - self._shift, 0)
        self._newest[kind] = max(ts, self._newest.get(kind, 0))
        return _encode(tag, ts, tag[_TAG_HEADER_SIZE:-_PREV_TAG_SIZE])

    def _flush_held(self, video=False):
        """Starts a part, with the audio that waited for it."""
        if not video and not self._held:
            return
        video = video or _VIDEO in self._setups
        audio = bool(self._held) or _AUDIO in self._setups
        setups = [
            (_encode(tag, 0, tag[_TAG_HEADER_SIZE:-_PREV_TAG_SIZE]), tag)
            for tag in self._setups.values()
        ]
        flags = (1 if video else 0) | (4 if audio else 0)
        header = b"FLV\x01" + bytes([flags]) + b"\0\0\0\x09\0\0\0\0"
        held, self._held = self._held, []
        for data, original in ((header, header), *setups, *held):
            self._feed(data, original)

    # --- Parts ---

    def _feed(self, data, original):
        """Gives FFmpeg one FLV tag, or a piece of an HLS stream."""
        # `original` still has its own timestamps, which the raw file needs.
        if self._raw:
            self._raw.write(original)
            return
        try:
            if self._part is None:
                self._part = _Part(
                    f"{self._next_base()}{RECORDING_SUFFIX}",
                    "mpegts" if self._protocol == "hls" else "flv",
                    self._cmd,
                    _is_hevc(self._setups.get(_VIDEO)),
                )
            self._part.write(data, original)
        except OSError as e:
            self._part_failed(e, original)

    def _next_base(self):
        number = len(self._saved) + 1
        return self._base if number == 1 else f"{self._base}_part{number}"

    def _finish_part(self):
        part, self._part = self._part, None
        if part is None:
            return
        problem = part.close()
        if problem and part.unconfirmed:
            # Nothing usable was written, but all of it is still in memory.
            Path(part.path).unlink(missing_ok=True)
            self._use_raw(problem, bytes(part.unconfirmed), b"")
            return
        self._keep(part, problem)

    def _keep(self, part, problem):
        if problem and not part._has_output():
            logger.error(f"FFmpeg could not write {part.path}: {problem}")
            Path(part.path).unlink(missing_ok=True)
            return
        path = f"{self._next_base()}.mp4"
        try:
            os.replace(part.path, path)
        except OSError as e:  # e.g. a player on Windows has it open
            logger.error(f"Cannot rename {part.path}: {e}")
            path = part.path
        self._saved.append(path)
        if problem:
            logger.error(f"FFmpeg had a problem with {path}: {problem}")
        logger.info(f"Saved {Path(path).resolve()}")

    def _part_failed(self, error, data):
        part, self._part = self._part, None
        if part is None:  # FFmpeg did not start
            self._use_raw(str(error), data, b"")
            return
        problem = part.close() or str(error)
        if part.unconfirmed:
            Path(part.path).unlink(missing_ok=True)
            self._use_raw(problem, bytes(part.unconfirmed), b"")
            return
        self._keep(part, problem)
        self._use_raw(problem, self._raw_start(), data)

    def _raw_start(self):
        """What makes the rest of a stream readable on its own."""
        if self._protocol == "hls":
            return b""
        return b"FLV\x01\x05\0\0\0\x09\0\0\0\0" + b"".join(self._setups.values())

    def _use_raw(self, reason, start, data):
        """Saves the rest as it arrives, so nothing is lost, and converts it later."""
        logger.warning(
            f"Cannot write straight to MP4: {reason}. "
            "Saving the original stream and converting it at the end instead."
        )
        part, self._part = self._part, None
        if part:
            problem = part.close()
            if problem and part.unconfirmed:
                Path(part.path).unlink(missing_ok=True)
                start = bytes(part.unconfirmed)
            else:
                self._keep(part, problem)
        if not start and self._in_flv:
            start = self._raw_start()
        self._raw = RawRecording(
            self._next_base(), self._protocol, ffmpeg_path=self._cmd
        )
        self._raw.write(start + bytes(data))
        self._buffer = bytearray()


class _Part:
    """One MP4 and the FFmpeg process that writes it."""

    def __init__(self, path, input_format, cmd, hevc):
        self.path = path
        # Everything written, until FFmpeg has saved some of it.
        self.unconfirmed = bytearray()
        self._confirmed = False
        self._hevc = hevc
        self._hybrid = _has_hybrid_mp4(cmd)
        flags = "+frag_keyframe" + (
            "+hybrid_fragmented" if self._hybrid else "+delay_moov+default_base_moof"
        )
        args = [cmd, "-y", "-loglevel", "error", "-stats"]
        args += ["-f", input_format, "-i", "pipe:0", "-c", "copy"]
        if hevc:
            args += ["-tag:v", "hvc1"]  # Apple players open H.265 only under this tag
        # A stream without keyframes, such as audio, still needs fragments.
        args += ["-movflags", flags, "-frag_duration", "5000000"]
        # Each fragment goes to the disk at once: a crash loses only seconds.
        args += ["-flush_packets", "1", "-f", "mp4", path]
        # In a group of its own: Ctrl+C must reach FFmpeg only as the end of its
        # input, after the last data.
        group = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        self._process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            **group,
        )
        self._stderr = b""
        self._reader = Thread(target=self._read_stderr, daemon=True)
        self._reader.start()

    def _read_stderr(self):
        # FFmpeg blocks once this pipe is full. Only its end matters.
        while chunk := self._process.stderr.read1(4096):
            self._stderr = (self._stderr + chunk)[-8192:]

    def write(self, data, original):
        if not self._confirmed:
            self.unconfirmed += original
            if self._has_output() or len(self.unconfirmed) > _MAX_UNCONFIRMED:
                self._confirmed = True
                self.unconfirmed = bytearray()
        self._process.stdin.write(enhanced_hevc_tag(data) if self._hevc else data)

    def _has_output(self):
        try:
            return os.path.getsize(self.path) > _STARTED_BYTES
        except OSError:
            return False

    def close(self):
        """Lets FFmpeg finish the MP4. Returns what went wrong, or None."""
        with suppress(OSError):  # FFmpeg may have exited already
            self._process.stdin.close()
        self._process.wait()
        self._reader.join()
        self._process.stderr.close()
        if self._process.returncode:
            return self._error()
        try:
            if not self._hybrid:
                set_mp4_duration(
                    self.path, VideoManagement._output_duration(self._stderr)
                )
            fix_mp4_dimensions(self.path)
        except OSError as e:
            return str(e)
        self.unconfirmed = bytearray()
        return None

    def _error(self):
        lines = self._stderr.decode(errors="replace").replace("\r", "\n").splitlines()
        lines = [line.strip() for line in lines if line.strip()]
        messages = [line for line in lines if "time=" not in line]
        return messages[-1] if messages else f"exit code {self._process.returncode}"


def _is_hevc(setup):
    if not setup:
        return False
    body = setup[_TAG_HEADER_SIZE:]
    if body[0] & 0x80:  # enhanced FLV names its codec
        return body[1:5] == b"hvc1"
    return body[0] & 0x0F == FLV_HEVC


@lru_cache(maxsize=None)
def _has_hybrid_mp4(cmd):
    """Whether FFmpeg can turn a fragmented MP4 into a plain one (7.1 and newer)."""
    try:
        result = subprocess.run(
            [cmd, "-hide_banner", "-h", "muxer=mp4"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return b"hybrid_fragmented" in result.stdout


def set_mp4_duration(path, seconds):
    """Fills in the duration FFmpeg leaves at 0 in a fragmented MP4."""
    # Without it, players show no length and no seek bar.
    if not seconds:
        return
    moov_offset, moov = _read_moov(path)
    if moov is None:
        return
    writes = []

    def fill(content, scale, version, offset):
        value = round(seconds * scale)
        width = ">Q" if version else ">I"
        if version or value < 0xFFFFFFFF:
            writes.append((content + offset, struct.pack(width, value)))

    for _, start, end in _boxes(moov, 0, len(moov)):
        for box in (b"mvhd",), (b"trak", b"mdia", b"mdhd"):
            for content, _ in _children(moov, start, end, box):
                # version and flags, creation and modification time, timescale,
                # duration. Version 1 has 64-bit times.
                version = moov[content]
                at = 20 if version else 12
                (scale,) = struct.unpack_from(">I", moov, content + at)
                fill(content, scale, version, at + 4)
                if box == (b"mvhd",):
                    movie_scale = scale
        for content, _ in _children(moov, start, end, (b"trak", b"tkhd")):
            version = moov[content]
            fill(content, movie_scale, version, 28 if version else 20)
    with open(path, "r+b") as file:
        for offset, data in writes:
            file.seek(moov_offset + offset)
            file.write(data)

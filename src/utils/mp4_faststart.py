"""Reads an MP4 as if its index (moov) came first, so that it plays while loading."""

import io
import os
import struct

from utils.mp4_dimensions import _children, _read_moov, _tracks


def _first_mdat(file, end):
    """The offset of the first mdat box before `end`, or None."""
    offset = 0
    while offset < end:
        file.seek(offset)
        header = file.read(16)
        if len(header) < 8:
            return None
        size, kind = struct.unpack(">I4s", header[:8])
        if kind == b"mdat":
            return offset
        if size == 1 and len(header) == 16:
            (size,) = struct.unpack(">Q", header[8:])
        if size < 8:
            return None
        offset += size
    return None


def _moved_offsets(moov, start, end):
    """The moov for media in start:end that moves back by the size of the moov."""
    moov = bytearray(moov)
    shift = len(moov)
    for track in _tracks(moov):
        for kind, code in ((b"stco", "I"), (b"co64", "Q")):
            for box, _ in _children(moov, *track, (b"mdia", b"minf", b"stbl", kind)):
                (count,) = struct.unpack_from(">I", moov, box + 4)
                table = struct.Struct(f">{count}{code}")
                offsets = table.unpack_from(moov, box + 8)
                table.pack_into(
                    moov,
                    box + 8,
                    *(o + shift if start <= o < end else o for o in offsets),
                )
    return bytes(moov)


class _Parts(io.RawIOBase):
    """Ranges of a file, and bytes, read as one file."""

    def __init__(self, file, parts):
        self._file = file
        self.name = file.name
        self._parts = []  # (offset here, size, offset in the file or bytes)
        self._size = self._position = 0
        for size, source in parts:
            self._parts.append((self._size, size, source))
            self._size += size

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, offset, whence=os.SEEK_SET):
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self._size}
        self._position = base[whence] + offset
        return self._position

    def readinto(self, buffer):
        for start, size, source in self._parts:
            inside = self._position - start
            if 0 <= inside < size:
                length = min(len(buffer), size - inside)
                if isinstance(source, bytes):
                    data = source[inside : inside + length]
                else:
                    self._file.seek(source + inside)
                    data = self._file.read(length)
                buffer[: len(data)] = data
                self._position += len(data)
                return len(data)
        return 0

    def close(self):
        self._file.close()
        super().close()


def open_faststart(path):
    """Opens the MP4 with its index first. Falls back to the file as it is."""
    file = open(path, "rb")
    try:
        moov_offset, moov = _read_moov(path)
        mdat = None if moov is None else _first_mdat(file, moov_offset)
        if mdat is not None:
            index = _moved_offsets(moov, mdat, moov_offset)
            after = moov_offset + len(moov)
            parts = [
                (mdat, 0),
                (len(index), index),
                (moov_offset - mdat, mdat),
                (os.path.getsize(path) - after, after),
            ]
            return io.BufferedReader(_Parts(file, parts), 1024 * 1024)
    except (struct.error, ValueError, IndexError):
        pass  # an unusual file, or one too large for its 32-bit offsets
    file.seek(0)
    return file

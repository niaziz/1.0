import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from telethon import TelegramClient  # noqa: E402
from telethon.sessions import MemorySession  # noqa: E402
from telethon.tl import types  # noqa: E402

from upload import telegram  # noqa: E402
from utils.mp4_faststart import open_faststart  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs FFmpeg")


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "creator_01.mp4"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=180x320:d=3"]
    command += ["-f", "lavfi", "-i", "sine=d=3", "-c:v", "mpeg4", "-c:a", "aac"]
    subprocess.run([*command, str(path)], check=True)
    return path


def frames(path):
    command = ["ffmpeg", "-v", "error", "-i", str(path), "-f", "framemd5", "-"]
    result = subprocess.run(command, capture_output=True, check=True)
    assert not result.stderr
    return result.stdout


def test_faststart_moves_the_index_and_keeps_every_frame(video, tmp_path):
    original = video.read_bytes()
    assert original.index(b"mdat") < original.index(b"moov")
    with open_faststart(video) as file:
        moved = file.read()
    assert len(moved) == len(original)
    assert moved.index(b"moov") < moved.index(b"mdat")
    copy = tmp_path / "copy.mp4"
    copy.write_bytes(moved)
    assert frames(copy) == frames(video)
    # A file that is already in order, or is no MP4, is passed on unchanged.
    for data in (moved, b"no video"):
        copy.write_bytes(data)
        with open_faststart(copy) as file:
            assert file.read() == data


def test_upload_is_a_playable_video_without_a_caption(video, monkeypatch):
    sent = []

    class Client(TelegramClient):
        def __init__(self, *args, **kwargs):
            super().__init__(MemorySession(), 1, "x")

        async def connect(self):
            pass

        disconnect = connect

        async def is_user_authorized(self):
            return True

        async def get_me(self, *args):
            return types.User(id=1, premium=False)

        async def get_input_entity(self, peer):
            return types.InputPeerSelf()

        async def _call(self, sender, request, *args, **kwargs):
            sent.append(request)
            if type(request).__name__.startswith("SaveFilePart"):
                return True
            raise RuntimeError("sent")

    monkeypatch.setattr(telegram, "TelegramClient", Client)
    config = {"api_id": "1", "api_hash": "x", "chat_id": "me"}
    monkeypatch.setattr(telegram, "read_telegram_config", lambda: config)
    telegram.Telegram().upload(str(video))

    request = sent[-1]
    assert request.message == ""
    media = request.media
    assert media.mime_type == "video/mp4" and not media.force_file and media.thumb
    attributes = {type(a).__name__: a for a in media.attributes}
    assert attributes["DocumentAttributeFilename"].file_name == "creator_01.mp4"
    shown = attributes["DocumentAttributeVideo"]
    assert (shown.w, shown.h, shown.duration) == (180, 320, 3)
    assert shown.supports_streaming
    uploaded = b"".join(r.bytes for r in sent[:-1] if r.file_id == media.file.id)
    assert uploaded.index(b"moov") < uploaded.index(b"mdat")


def test_large_video_goes_in_parts(tmp_path):
    video = tmp_path / "creator_01.mp4"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=180x320:d=20"]
    subprocess.run([*command, "-c:v", "mpeg4", str(video)], check=True)
    limit = video.stat().st_size // 2
    names, seconds = [], []

    class Sender(telegram.Telegram):
        def __init__(self):
            pass

        async def _send(self, file_path, name):
            assert Path(file_path).stat().st_size <= limit
            names.append(name)
            seconds.append(telegram.describe_video(file_path)[0]["duration"])

    asyncio.run(Sender()._send_in_parts(str(video), limit, 1, 0))
    count = len(names)
    assert count >= 2 and names[0] == "creator_01 part 1.mp4"
    assert sum(seconds) >= 20
    assert list(tmp_path.iterdir()) == [video]
    names.clear()
    asyncio.run(Sender()._send_in_parts(str(video), limit, count, 17))
    assert names == [f"creator_01 part {count}.mp4"]

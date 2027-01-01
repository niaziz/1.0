import asyncio
import json
import re
import subprocess
from pathlib import Path

from telethon import TelegramClient
from telethon.tl.types import DocumentAttributeFilename, DocumentAttributeVideo

from utils.logger_manager import logger
from utils.mp4_faststart import open_faststart
from utils.utils import read_telegram_config


# Telegram takes 4000 pieces of 512 KB, and 8000 with Premium.
FREE_USER_MAX_FILE_SIZE = 4000 * 512 * 1024
PREMIUM_USER_MAX_FILE_SIZE = 8000 * 512 * 1024


def _run(*command, timeout=60):
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return b""


def describe_video(path):
    """What Telegram needs to show a player: length, picture size and a preview."""
    details = {"duration": 0, "w": 1, "h": 1}
    probe = _run(
        *("ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json"),
        *("-show_entries", "stream=width,height:format=duration", str(path)),
    )
    try:
        data = json.loads(probe)
        details["w"] = int(data["streams"][0]["width"])
        details["h"] = int(data["streams"][0]["height"])
        details["duration"] = round(float(data["format"]["duration"]))
    except (ValueError, KeyError, IndexError):
        logger.warning("Could not read the length and size of the video.")
    # Telegram takes previews of up to 320 pixels.
    scale = "scale=320:320:force_original_aspect_ratio=decrease"
    for second in ("1", "0"):  # a very short video has no second 1
        thumbnail = _run(
            *("ffmpeg", "-v", "error", "-ss", second, "-i", str(path)),
            *("-frames:v", "1", "-vf", scale, "-f", "mjpeg", "pipe:1"),
        )
        if thumbnail:
            break
    return details, thumbnail or None


def cut_part(path, start, length, max_size):
    """Copies up to `length` seconds from `start` into a file of up to max_size.

    Returns the file and its length. It starts at the key frame before `start`, so
    parts can overlap by a moment but never miss one.
    """
    part = Path(path).with_name(f"{Path(path).stem}.sending")
    while length >= 1:
        _run(
            *("ffmpeg", "-v", "error", "-y", "-ss", str(start), "-i", str(path)),
            *("-t", str(length), "-c", "copy", "-f", "mp4", str(part)),
            timeout=3600,
        )
        if not part.exists() or not part.stat().st_size:
            break
        if part.stat().st_size <= max_size:
            return part, length
        length *= 0.8
    part.unlink(missing_ok=True)
    raise RuntimeError("The video could not be split. Is the disk full?")


class Telegram:
    def __init__(self):
        config = read_telegram_config()

        self.api_id = config["api_id"]
        self.api_hash = config["api_hash"]
        self.chat_id = config["chat_id"]
        # Telethon takes a number in quotes for a phone number, not a chat ID.
        if re.fullmatch(r"-?\d+", str(self.chat_id)):
            self.chat_id = int(self.chat_id)

        self.client = TelegramClient(
            "tiktok_live_recorder_session",
            api_id=self.api_id,
            api_hash=self.api_hash,
        )

    async def _send(self, file_path, name):
        def progress(sent, total):
            print(
                f"\r[{'#' * (sent * 30 // total):<30}] {sent * 100 // total}%  {sent / 1048576:.0f}/{total / 1048576:.0f} MB",
                end="\n" if sent == total else "",
                flush=True,
            )

        if name.endswith(".mp3"):
            await self.client.send_file(
                entity=self.chat_id, file=file_path, progress_callback=progress
            )
            return
        details, thumbnail = describe_video(file_path)
        with open_faststart(file_path) as video:
            await self.client.send_file(
                entity=self.chat_id,
                file=video,
                file_size=Path(file_path).stat().st_size,
                mime_type="video/mp4",
                attributes=[
                    DocumentAttributeFilename(name),
                    DocumentAttributeVideo(**details, supports_streaming=True),
                ],
                thumb=thumbnail,
                supports_streaming=True,
                progress_callback=progress,
            )

    async def _send_in_parts(self, file_path, max_size, number, start):
        path = Path(file_path)
        duration = describe_video(file_path)[0]["duration"]
        if not duration:
            raise RuntimeError("The video is too large and cannot be split.")
        # Some room, as the bitrate is not even.
        length = duration * max_size / path.stat().st_size * 0.9
        while start < duration:
            part, seconds = cut_part(
                path, start, min(length, duration - start + 1), max_size
            )
            try:
                logger.info(f"Sending part {number} of {path.name}...")
                await self._send(str(part), f"{path.stem} part {number}{path.suffix}")
            finally:
                part.unlink(missing_ok=True)
            start += seconds
            number += 1
            logger.info(f"Parts sent: {number - 1}, up to second {start:.1f}")

    def upload(self, file_path: str, part: int = 1, start: float = 0):
        """
        Upload a file to the user's Saved Messages via Telethon. One that is too
        large goes in parts; `part` and `start` continue after the ones sent.
        """

        async def _upload():
            try:
                await self.client.connect()

                if not await self.client.is_user_authorized():
                    await self.client.start()

                me = await self.client.get_me()
                is_premium = me.premium
                max_size = (
                    PREMIUM_USER_MAX_FILE_SIZE
                    if is_premium
                    else FREE_USER_MAX_FILE_SIZE
                )

                file_size = Path(file_path).stat().st_size
                logger.info(
                    f"File to upload: {Path(file_path).name} "
                    f"({round(file_size / (1024 * 1024))} MB)"
                )

                logger.info(
                    "Uploading video on Telegram... "
                    "This may take a while depending on file size."
                )

                if file_size > max_size:
                    await self._send_in_parts(file_path, max_size, part, start)
                else:
                    await self._send(file_path, Path(file_path).name)

                logger.info("File successfully uploaded to Telegram.\n")

            except Exception as e:
                logger.error(f"Error during Telegram upload: {e}\n", exc_info=True)

            finally:
                await self.client.disconnect()

        asyncio.run(_upload())

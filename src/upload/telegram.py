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


FREE_USER_MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024
PREMIUM_USER_MAX_FILE_SIZE = 4 * 1024 * 1024 * 1024


def _run(*command):
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=60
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

    def upload(self, file_path: str):
        """
        Upload a file to the user's Saved Messages via Telethon.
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

                if file_size > max_size:
                    logger.warning(
                        "The file is too large to be uploaded "
                        "with this type of account."
                    )
                    return

                logger.info(
                    "Uploading video on Telegram... "
                    "This may take a while depending on file size."
                )

                details, thumbnail = describe_video(file_path)
                with open_faststart(file_path) as video:
                    await self.client.send_file(
                        entity=self.chat_id,
                        file=video,
                        file_size=file_size,
                        mime_type="video/mp4",
                        attributes=[
                            DocumentAttributeFilename(Path(file_path).name),
                            DocumentAttributeVideo(**details, supports_streaming=True),
                        ],
                        thumb=thumbnail,
                        supports_streaming=True,
                        progress_callback=lambda sent, total: print(
                            f"\r[{'#' * (sent * 30 // total):<30}] {sent * 100 // total}%  {sent / 1048576:.0f}/{total / 1048576:.0f} MB",
                            end="\n" if sent == total else "",
                            flush=True,
                        ),
                    )

                logger.info("File successfully uploaded to Telegram.\n")

            except Exception as e:
                logger.error(f"Error during Telegram upload: {e}\n", exc_info=True)

            finally:
                await self.client.disconnect()

        asyncio.run(_upload())

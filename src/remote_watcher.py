import os
from pathlib import Path

from core.tiktok_recorder import TikTokRecorder
from utils.enums import Mode
from utils.logger_manager import logger
from utils.recorder_config import RecorderConfig
from utils.utils import read_cookies


def _required_environment_variable(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def main() -> None:
    live_url = _required_environment_variable("TIKTOK_LIVE_URL")
    bot_token = _required_environment_variable("TELEGRAM_BOT_TOKEN")
    chat_id = _required_environment_variable("TELEGRAM_CHAT_ID")
    proxy = os.getenv("TIKTOK_PROXY", "").strip() or None

    try:
        interval = int(os.getenv("CHECK_INTERVAL_MINUTES", "1"))
    except ValueError as error:
        raise ValueError("CHECK_INTERVAL_MINUTES must be a whole number.") from error
    if interval < 1:
        raise ValueError("CHECK_INTERVAL_MINUTES must be at least 1.")

    output_dir = Path(os.getenv("OUTPUT_DIR", "output"))
    output_dir.mkdir(parents=True, exist_ok=True)

    logger.info(f"Watching TikTok LIVE URL: {live_url}")
    TikTokRecorder(
        RecorderConfig(
            mode=Mode.AUTOMATIC,
            url=live_url,
            automatic_interval=interval,
            cookies=read_cookies(),
            output=str(output_dir),
            proxy=proxy,
            telegram_bot_token=bot_token,
            telegram_chat_id=chat_id,
        )
    ).run()

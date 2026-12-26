# /// script
# requires-python = ">=3.10"
# dependencies = ["telethon>=1.36,<2", "hachoir"]
# ///
"""Upload recordings to Telegram.

uv run tg_upload.py video.mp4             -> your Saved Messages
uv run tg_upload.py *.mp4 --to @mychannel -> a channel or chat
"""

import argparse
import json
import os
from pathlib import Path

from telethon.sync import TelegramClient

CONFIG = Path.home() / ".tg_upload.json"
SESSION = str(Path.home() / ".tg_upload")
LIMIT = 2_000_000_000  # about 2 GB, the limit without Premium


def load_config():
    if CONFIG.exists():
        return json.loads(CONFIG.read_text())
    print("First run: get api_id and api_hash at https://my.telegram.org")
    cfg = {"api_id": int(input("api_id: ")), "api_hash": input("api_hash: ").strip()}
    fd = os.open(CONFIG, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f)
    return cfg


def progress(sent, total):
    print(f"\r  {sent / total:6.1%}", end="", flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument(
        "--to", default="me", help="@channel or chat (default: Saved Messages)"
    )
    args = p.parse_args()

    cfg = load_config()
    with TelegramClient(SESSION, cfg["api_id"], cfg["api_hash"]) as client:
        for path in args.files:
            if not path.is_file():
                print(f"Skipped, not found: {path}")
                continue
            if path.stat().st_size > LIMIT:
                print(f"Skipped, over 2 GB: {path}")
                continue
            print(f"Uploading {path.name}")
            client.send_file(
                args.to,
                str(path),
                caption=path.stem,
                supports_streaming=True,
                progress_callback=progress,
            )
            print("\n  done")


if __name__ == "__main__":
    main()

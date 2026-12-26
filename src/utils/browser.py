"""Loads a page in the Chrome, Edge, Brave or Chromium installed on this computer."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from utils.logger_manager import logger

_COMMANDS = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "brave-browser",
    "chrome",
    "msedge",
)
_MAC_APPS = ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")
_WINDOWS_PATHS = (
    "Google/Chrome/Application/chrome.exe",
    "Microsoft/Edge/Application/msedge.exe",
    "BraveSoftware/Brave-Browser/Application/brave.exe",
    "Chromium/Application/chrome.exe",
)
_TIMEOUT_SECONDS = 60

# One profile per process: Chrome locks it, and its cookies spare later checks.
_profile = None


def find_browser() -> str | None:
    if sys.platform == "darwin":
        paths = [
            Path(root) / f"{app}.app/Contents/MacOS/{app}"
            for app in _MAC_APPS
            for root in ("/Applications", Path.home() / "Applications")
        ]
    elif sys.platform == "win32":
        roots = [
            os.environ.get(name)
            for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
        ]
        paths = [Path(r) / path for path in _WINDOWS_PATHS for r in roots if r]
    else:
        paths = []
    for path in paths:
        if path.is_file():
            return str(path)
    return next((found for name in _COMMANDS if (found := shutil.which(name))), None)


def load_page(url: str, proxy: str | None = None) -> str | None:
    """Returns the page's HTML after its scripts ran, or None when it can't."""
    global _profile

    browser = find_browser()
    if browser is None:
        logger.warning(
            "No Chrome, Edge, Brave or Chromium found. Install one so the recorder "
            "can open TikTok in a browser when it is blocked."
        )
        return None

    if _profile is None:
        _profile = tempfile.TemporaryDirectory(
            prefix="tiktok-browser-", ignore_cleanup_errors=True
        )
    command = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        f"--user-data-dir={_profile.name}",
        # Time for TikTok's "Please wait" script to finish and reload the page.
        "--virtual-time-budget=20000",
        "--dump-dom",
    ]
    if proxy:
        if urlparse(proxy).username:
            # Chrome takes no proxy password here. Going around the proxy would
            # show TikTok the address the user wants to hide.
            logger.warning("The browser cannot use a proxy with a password. Skipped.")
            return None
        command.append(f"--proxy-server={proxy}")

    # A file, not a pipe: Chrome's helper processes can hold a pipe open.
    output = Path(_profile.name) / "page.html"
    try:
        with output.open("wb") as file:
            subprocess.run(
                [*command, url],
                stdin=subprocess.DEVNULL,
                stdout=file,
                stderr=subprocess.DEVNULL,
                timeout=_TIMEOUT_SECONDS,
            )
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.warning(f"The browser could not load the page: {error}")
        return None
    return output.read_text(encoding="utf-8", errors="replace")

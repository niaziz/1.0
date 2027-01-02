"""Loads a page in the Chrome, Edge, Brave or Chromium installed on this computer."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from threading import Lock
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlparse

from utils.devtools import DevTools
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
_TIMEOUT_SECONDS = 25

# One profile per process: Chrome locks it, and its cookies spare later checks.
_profile = None
_one_at_a_time = Lock()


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
    with _one_at_a_time:  # they share the browser's folder
        return _load_page(url, proxy)


def _load_page(url: str, proxy: str | None) -> str | None:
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
        "--remote-debugging-port=0",
    ]
    if proxy:
        if urlparse(proxy).username:
            # Chrome takes no proxy password here. Going around the proxy would
            # show TikTok the address the user wants to hide.
            logger.warning("The browser cannot use a proxy with a password. Skipped.")
            return None
        command.append(f"--proxy-server={proxy}")

    try:
        return _read_page([*command, url], Path(_profile.name) / "DevToolsActivePort")
    except OSError as error:
        logger.warning(f"The browser could not load the page: {error}")
        return None


def _read_page(command, port_file) -> str | None:
    """The page once it has its data, or as it is when the time is up."""
    port_file.unlink(missing_ok=True)
    browser = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    page, html = None, None
    try:
        # Not "until it has loaded": the video of a live never ends. And TikTok
        # may first show "Please wait", then reload the page by script.
        while time.monotonic() < deadline and browser.poll() is None:
            time.sleep(0.3)
            try:
                if page is None:
                    page = DevTools(int(port_file.read_text().split()[0]))
                html = page.html() or html
            except (OSError, ValueError, IndexError, HTTPException):
                if page:
                    page.close()
                page = None  # still starting, or between two pages
                continue
            if html and "</body>" in html and "application/json" in html:
                break
        else:
            logger.warning("The live page did not show its data in the browser.")
    finally:
        if page:
            page.close()
        browser.terminate()
        try:
            browser.wait(5)
        except subprocess.TimeoutExpired:
            browser.kill()
            browser.wait()
    return html

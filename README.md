<div align="center">

# TikTok Live Recorder 🎥

_TikTok Live Recorder is a tool for recording live streaming TikTok._

[![Telegram](https://img.shields.io/badge/Telegram-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://telegram.me/tiktokliverecorder)
![Python](https://img.shields.io/badge/python-3670A0?style=for-the-badge&logo=python&logoColor=ffdd54)
[![Licence](https://img.shields.io/github/license/Ileriayo/markdown-badges?style=for-the-badge)](./LICENSE)
[![Stars](https://img.shields.io/github/stars/Michele0303/tiktok-live-recorder?style=for-the-badge)](https://github.com/Michele0303/tiktok-live-recorder/stargazers)
[![Release](https://img.shields.io/github/v/release/Michele0303/tiktok-live-recorder?style=for-the-badge)](https://github.com/Michele0303/tiktok-live-recorder/releases/latest)
[![Docker Pulls](https://img.shields.io/docker/pulls/michele0303/tiktok-live-recorder?style=for-the-badge&logo=docker&logoColor=white)](https://hub.docker.com/r/michele0303/tiktok-live-recorder)

The TikTok Live Recorder is a tool designed to easily capture and save live streaming sessions from TikTok. It records both audio and video, allowing users to revisit and preserve engaging live content for later enjoyment and analysis. It's a valuable resource for creators, researchers, and anyone who wants to capture memorable moments from TikTok live streams.

![preview](https://i.ibb.co/YTHp5DT/image.png)

</div>

## Table of Contents

- [Installation](#installation)
- [Window (GUI)](#window-gui)
- [Web page (Docker)](#web-page-docker)
- [Usage](#command-line-usage)
- [Proxy](#proxy)
- [Guide](#guide)

## Installation

**Prerequisites:** [Git](https://git-scm.com), [Python 3.11+](https://www.python.org/downloads/), [FFmpeg](https://ffmpeg.org/download.html)

<details>
<summary>Windows 💻</summary>

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone https://github.com/niaziz/1.0 tiktokinberlin
cd tiktokinberlin
uv venv
uv sync
uv run python src/main.py -h
```

</details>

<details>
<summary>Linux 🐧</summary>

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/niaziz/1.0 tiktokinberlin
cd tiktokinberlin
uv venv
uv sync
uv run python src/main.py -h
```

</details>

<details>
<summary>macOS 🍎</summary>

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
brew install ffmpeg
git clone https://github.com/niaziz/1.0 tiktokinberlin
cd tiktokinberlin
uv venv
uv sync
uv run python src/main.py -h
```

</details>

<details>
<summary>Android — Termux 📱</summary>

Install Termux from [F-Droid](https://f-droid.org/packages/com.termux/) (avoid the Play Store version).

```bash
pkg update && pkg upgrade
pkg install git ffmpeg uv tur-repo
pkg uninstall python
pkg install python3.11
git clone https://github.com/niaziz/1.0 tiktokinberlin
cd tiktokinberlin
uv venv
uv sync
uv run python src/main.py -h
```

</details>

<details>
<summary>Docker 🐳</summary>

```bash
sudo docker run \
  -v ./output:/output \
  michele0303/tiktok-live-recorder:latest \
  -output /output \
  -url https://www.tiktok.com/@username/live
```

</details>

## Window (GUI)

```bash
uv run python gui.py
```

- **Record**: enter one or more usernames or links and press Start. Each one gets
  its own row with its status, and can be stopped on its own. Stopping converts
  the video to MP4.
- **Recordings**: play finished videos or upload them to Telegram.
- **Settings**: folder, maximum length, proxy, TikTok login and Telegram.

Preferences are kept in `gui_settings.json`. The logins go to `src/cookies.json`
and `src/telegram.json`, which Git tracks: do not commit them once filled in.

The first Telegram upload asks for your phone number, which needs a terminal: run
`uv run python control.py` and type `upload` once. After that the window can upload.

If tkinter is missing, install it (`sudo apt install python3-tk` on Debian/Ubuntu)
or run `uv run --managed-python python gui.py`.

## Web page (Docker)

With [Docker](https://docs.docker.com/get-docker/) installed, run in the repo folder:

```bash
docker compose up -d --build
```

Then open <http://berlin.localhost:8080>. (Chrome, Edge and Firefox
know this address; elsewhere use <http://localhost:8080>.) Videos are saved in the `recordings` folder.
Logins and settings stay in a Docker volume, and whoever was being watched is
watched again after a restart. `docker compose stop` converts running recordings
to MP4 first.

Only the computer it runs on can open the page. To use it from your phone or
another computer, put this in a file named `.env` beside `docker-compose.yml` and
run the command again. Any user name works with the password.

```
WEBUI_PASSWORD=choose-a-long-password
WEBUI_BIND=0.0.0.0
```

The connection is not encrypted, so keep it to your home network or a VPN. Times
in file names and the log are those of Berlin; set `TZ` (e.g. `Europe/Paris`)
there for another place, and `PUID`/`PGID`
if your Linux user is not 1000.

**Notifications:** press **Notify me** and allow notifications. Chrome then tells
you when a creator you watch goes live, even with the page closed, as long as
Chrome and the container are running. Browsers allow this only on this address, `localhost` or
over HTTPS.

**Creators:** everyone you add stays in the list, with a switch to turn them on and
off. Click a name for their videos, usual hours and settings. **Alert only** tells
you about a live without recording it.

**Timetable:** one line for each creator shows when they were live today and when
they will probably be live next. Below it, each creator has a phone-shaped card that
grows while they are live.

**One checker:** the page looks for all waiting creators itself, one after another, and
starts a recorder only for those who are live.

**Live screens:** while a creator is being recorded, their card plays the live, muted.
Tap it to watch with sound. Up to three play at once.

**Expected lives:** after 5 to 10 lives, the recorder knows a creator's habits and
shows when the next live will probably start, and how often it was right. Around that
time it looks every 20 seconds instead of every minute, so less of the beginning is
lost. 15 minutes before, it
checks your TikTok login and the disk space, and warns you if something is wrong.

**Keep a Mac awake:** nothing can record while the computer sleeps. This helper keeps
a Mac awake while it is plugged in and you watch someone, and on battery while
somebody is live or expected. Settings has a choice for only the second. Install it once:

```bash
bash mac/keep-awake.sh install
```

`status` instead of `install` says whether it runs, `uninstall` removes it. The screen
may still turn off. A MacBook with its lid closed sleeps anyway.

**Your own videos:** **Send a video from this computer** under Recordings takes MP4,
MOV, M4V or MP3 files and sends them to Telegram. A copy stays in Recordings.

**Videos:** search, sort and star them, or open one and press **Cut a clip** to save a
part of it, or just its sound as MP3. **Watch** on a creator plays the live while it
is being recorded (in Chrome or Edge).

The player can pause a live and go back up to three minutes, zoom with the mouse
wheel, a pinch or by drawing a box around an area, rotate, save a picture, and play
in a small floating window, a wide window or full screen.

**Picture quality:** the recorder saves the creator's original stream unchanged, up to
Full HD. TikTok often has that only in H.265, which phones, Macs and VLC play, but
not every browser or older computer. Choose **Plays everywhere** in Settings (`-h264`
on the command line) for H.264, mostly in 720p. Each video shows its picture size.

**Disk space:** the page warns below 5 GB. In Settings you can also have videos
deleted once they are on Telegram, or after some days. This is off at first, and
favourites are always kept. Recordings that a crash or power cut left unfinished
are repaired after the next start.

**Telegram messages:** make a bot with [@BotFather](https://t.me/BotFather), press
Start in its chat and paste its token in Settings. It writes to you when a creator
goes live, on every device with Telegram. Send it `/watch name`, `/alert name`,
`/stop name`, `/status` or `/tonight` to control the recorder from your phone.

**Videos to Telegram:** open Settings, enter the API ID and hash from
[my.telegram.org](https://my.telegram.org), press **Log in to Telegram** and enter
the code that arrives in your Telegram app. Then tick **Send to Telegram** when you start, or
send single videos from the list. Failed uploads are tried again, and videos above
Telegram's limit (2 GB, or 4 GB with Premium) are sent in parts.

Without Docker, `uv run --extra webui python webui.py` starts the same page.

## Command-Line Usage

```bash
uv run python src/main.py [options]
```

### Options

| Flag | Description |
|------|-------------|
| `-url <URL>` | TikTok live or profile URL to record from. |
| `-user <USERNAME>` | Deprecated: username(s) to record. Use `-url` instead. |
| `-room_id <ROOM_ID>` | Room ID to record from. |
| `-mode <MODE>` | Recording mode: `manual`, `automatic`, `followers`. |
| `-automatic_interval <MIN>` | Polling interval in minutes (automatic mode only). |
| `-output <DIRECTORY>` | Directory where recordings will be saved. |
| `-duration <SECONDS>` | Stop recording after this many seconds. |
| `-proxy <URL>` | HTTP proxy to bypass regional restrictions. [Setup →](#proxy) |
| `-h264` | Record in H.264, which plays everywhere, instead of the best picture. |
| `-bitrate <BITRATE>` | Output bitrate for post-processing (e.g. `1M`, `1000k`). |
| `-telegram` | Upload the recording to Telegram when done. Requires `telegram.json`. |
| `-no-update-check` | Skip the automatic update check on startup. |

### Remote LIVE Watcher

To keep a watcher running on a Python hosting service, upload the project files
and set the server startup command to `python start.py`. Install dependencies
from `requirements.txt` and make sure the host provides the FFmpeg executable.
Set these environment variables in the hosting panel:

| Variable | Value |
|----------|-------|
| `TIKTOK_LIVE_URL` | The TikTok live/profile URL to watch. |
| `TELEGRAM_BOT_TOKEN` | Your Telegram bot token. Keep it private; do not put it in source files. |
| `TELEGRAM_CHAT_ID` | The Telegram chat ID that should receive notifications. |
| `CHECK_INTERVAL_MINUTES` | Optional polling interval. Defaults to `1`. |
| `OUTPUT_DIR` | Optional recording directory. Defaults to `output`. |
| `TIKTOK_PROXY` | Optional HTTP proxy for TikTok API checks, for example `http://user:pass@host:port`. |

The watcher sends a Telegram message when recording starts and after the live
ends. Recordings are kept in `OUTPUT_DIR`.

### Recording Modes

### When TikTok blocks the lookup

If TikTok refuses to say whether someone is live, the recorder reads their live
page instead. If that is refused too, it opens the page in the Chrome, Edge, Brave
or Chromium on your computer, in the background with an empty profile, which can
pass TikTok's "Please wait" check. A full IP or country block still needs a proxy.

### Proxy

TikTok LIVE is unavailable in some countries. Point `-proxy` at an HTTP proxy
located in a country where it works:

```bash
uv run python src/main.py -url https://www.tiktok.com/@username/live -proxy http://user:pass@host:port
```

Only TikTok's API checks go through the proxy. The video downloads over your
direct connection, so a proxy uses very little traffic. Residential and ISP
IPs get blocked less often than datacenter ones.

- **`manual`** *(default)*: Records immediately if the user is currently live.
- **`automatic`**: Polls at regular intervals and records whenever the user goes live.
- **`followers`**: Automatically records live streams from all followed users.

## Guide

- [How to set cookies in cookies.json](https://github.com/Michele0303/tiktok-live-recorder/blob/main/docs/GUIDE.md#how-to-set-cookies)
- [How to get room_id](https://github.com/Michele0303/tiktok-live-recorder/blob/main/docs/GUIDE.md#how-to-get-room_id)
- [How to enable upload to Telegram](https://github.com/Michele0303/tiktok-live-recorder/blob/main/docs/GUIDE.md#how-to-enable-upload-to-telegram)
- [Start recording from a Chrome extension](docs/CHROME_EXTENSION.md)

## Contributing

Contributions are welcome! Feel free to open an [issue](https://github.com/Michele0303/tiktok-live-recorder/issues) or submit a [pull request](https://github.com/Michele0303/tiktok-live-recorder/pulls).

## Legal ⚖️

This code is in no way affiliated with, authorized, maintained, sponsored or endorsed by TikTok or any of its affiliates or subsidiaries. Use at your own risk.

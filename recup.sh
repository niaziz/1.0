#!/bin/bash
# Record a TikTok LIVE, convert it to MP4, upload it to Telegram.
# Usage: bash recup.sh USERNAME [@telegram_target]

if [ -z "$1" ]; then
  echo "Usage: bash recup.sh USERNAME [@telegram_target]"
  exit 1
fi

user="${1#@}"
target="${2:-me}"
here="$(cd "$(dirname "$0")" && pwd)"
# username_DD, then username_DD_1, username_DD_2 if already taken
base="${user}_$(date +%d)"
f="$base"
n=0
while [ -e "$f.mp4" ] || [ -e "$f.flv" ] || [ -e "$f.flv.part" ]; do
  n=$((n + 1))
  f="${base}_$n"
done
src="yt-dlp[default,curl-cffi] @ https://github.com/yt-dlp/yt-dlp/archive/refs/pull/16783/head.tar.gz"

# Ctrl+C stops the recording but lets this script carry on
trap : INT
caffeinate -is uvx --from "$src" yt-dlp -o "$f.flv" "https://www.tiktok.com/@$user/live"
trap - INT

[ -f "$f.flv.part" ] && mv "$f.flv.part" "$f.flv"
if [ ! -s "$f.flv" ]; then
  echo "Nothing was recorded."
  exit 1
fi

if ! ffmpeg -nostdin -loglevel error -i "$f.flv" -c copy "$f.mp4"; then
  echo "Conversion failed. The recording is kept in $f.flv"
  exit 1
fi
echo "Saved $f.mp4"

caffeinate -is uv run "$here/tg_upload.py" "$f.mp4" --to "$target"re
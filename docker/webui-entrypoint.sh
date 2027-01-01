#!/bin/sh
set -e

# Docker creates mounted folders as root. The app itself runs as PUID:PGID.
user="${PUID:-1000}:${PGID:-1000}"
mkdir -p /data/home /data/webui_avatars /recordings
for name in cookies.json telegram.json; do
  [ -e "/data/$name" ] || cp "/app/defaults/$name" /data/
done
chmod 600 /data/*.json
chown -R "$user" /data
chown "$user" /app /recordings

exec setpriv --reuid "${user%:*}" --regid "${user#*:}" --clear-groups \
  python /app/webui.py

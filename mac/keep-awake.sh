#!/bin/bash
# Keeps this Mac awake while the recorder needs it. It asks the recorder's page
# every 30 seconds and uses caffeinate, which every Mac has. No password is needed.
#
#   bash mac/keep-awake.sh install     start now, and at every login
#   bash mac/keep-awake.sh status      does it run, and what does the recorder say
#   bash mac/keep-awake.sh uninstall   remove it completely

set -u
name=com.tiktokinberlin.keep-awake
# macOS keeps background programs out of Documents and Desktop, so it gets a copy.
folder="$HOME/Library/Application Support/tiktokinberlin"
agent="$HOME/Library/LaunchAgents/$name.plist"
domain="gui/$(id -u)"

ask() { curl -fsS -m 10 "http://127.0.0.1:$1/api/awake?helper" 2>/dev/null; }
plugged_in() { pmset -g batt | grep -q "AC Power"; }

run() {
    while true; do
        case "$(ask "$1")" in
            live) caffeinate -i -t 90 & ;;
            watch) if plugged_in; then caffeinate -i -t 90 & fi ;;
        esac
        # Each one ends by itself, so the Mac can sleep soon after the last.
        sleep 30
        wait_for_ended=$(jobs)
    done
}

stop() { launchctl bootout "$domain/$name" 2>/dev/null; }

install() {
    here="$(cd "$(dirname "$0")/.." && pwd)"
    port="${WEBUI_PORT:-$(sed -n 's/^WEBUI_PORT=\([0-9][0-9]*\).*/\1/p' "$here/.env" 2>/dev/null)}"
    port="${port:-8080}"
    mkdir -p "$folder" "$(dirname "$agent")" || exit 1
    cp "$0" "$folder/keep-awake.sh" || exit 1
    cat > "$agent" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$name</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$folder/keep-awake.sh</string>
    <string>run</string>
    <string>$port</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
PLIST
    stop && sleep 1
    if ! launchctl bootstrap "$domain" "$agent"; then
        echo "macOS did not start the helper."
        exit 1
    fi
    echo "Installed. It starts by itself when you log in."
    answer="$(ask "$port")" || echo "The recorder does not answer yet. Start it, and the helper finds it."
    [ -n "$answer" ] && echo "The recorder answers: $answer"
    exit 0
}

case "${1:-}" in
    install | uninstall | status)
        if [ "$(uname)" != Darwin ]; then
            echo "This helper is only for a Mac."
            exit 1
        fi
        ;;
esac
case "${1:-}" in
    install) install ;;
    uninstall)
        stop
        rm -f "$agent" "$folder/keep-awake.sh"
        rmdir "$folder" 2>/dev/null
        echo "Removed."
        ;;
    status)
        if launchctl print "$domain/$name" >/dev/null 2>&1; then
            port="$(sed -n 's/.*<string>\([0-9][0-9]*\)<\/string>.*/\1/p' "$agent")"
            echo "The helper runs. The recorder says: $(ask "$port" || echo "no answer")"
        else
            echo "The helper does not run. Install it: bash mac/keep-awake.sh install"
        fi
        ;;
    run) run "${2:-8080}" ;;
    *) sed -n '5,7s/^# *//p' "$0" ;;
esac

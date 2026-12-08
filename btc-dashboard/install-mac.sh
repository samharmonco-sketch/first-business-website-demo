#!/bin/bash
# Installs the BTC dashboard recorder as a background service on macOS.
# It starts when you log in (including after a restart) and restarts itself if it ever stops.
# Run once from Terminal:   bash install-mac.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.btcdashboard.recorder"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

# macOS blocks background programs from reading Desktop, Documents and Downloads.
case "$DIR" in
  "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*|*"/Library/Mobile Documents"*)
    echo "This folder is in Desktop, Documents, Downloads or iCloud Drive, which macOS won't let"
    echo "background programs read. Move the btc-dashboard folder into your home folder first:"
    echo "    mv \"$DIR\" ~/btc-dashboard && bash ~/btc-dashboard/install-mac.sh"
    exit 1 ;;
esac

PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then echo "python3 not found. Install Python from python.org first."; exit 1; fi
if ! "$PY" -c "import urllib.request; urllib.request.urlopen('https://api.kraken.com/0/public/Time', timeout=10)" 2>/dev/null; then
  echo "Python can't make secure (HTTPS) connections yet. Open Applications > Python 3.x and"
  echo "double-click 'Install Certificates.command', then run this script again."
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>$DIR/recorder.py</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$DIR/recorder-crash.log</string>
</dict></plist>
PL

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
sleep 8
if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && [ -f "$DIR/recorder.log" ]; then
  echo "Recorder installed and running. It will start automatically every time you log in."
  echo "Latest log lines:"; tail -n 3 "$DIR/recorder.log"
else
  echo "Installed, but it doesn't look like it started. Check $DIR/recorder-crash.log"
fi

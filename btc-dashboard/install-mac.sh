#!/bin/bash
# Installs the BTC dashboard recorder as a background service on macOS (a launchd "LaunchAgent").
# It starts when you log in (including after a restart), keeps running after you quit Terminal,
# and restarts itself within ~30 seconds if it ever stops.
# Run once from Terminal:   bash ~/btc-dashboard/install-mac.sh      (safe to run again)
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.btcdashboard.recorder"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
say() { printf '%s\n' "$*"; }

# macOS blocks background programs from reading Desktop, Documents, Downloads and iCloud Drive.
case "$DIR" in
  "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*|*"/Library/Mobile Documents"*)
    say "This folder is in Desktop, Documents, Downloads or iCloud Drive, which macOS won't let"
    say "background programs read. Move the btc-dashboard folder into your home folder first:"
    say "    mv \"$DIR\" ~/btc-dashboard && bash ~/btc-dashboard/install-mac.sh"
    exit 1 ;;
esac
if [ "$(id -u)" = "0" ]; then say "Run this without sudo:  bash $DIR/install-mac.sh"; exit 1; fi

# Find Python, then ask it for its real location. "python3" in Terminal is often a wrapper
# (pyenv/asdf shims, conda, Apple's /usr/bin/python3 stub) that only works with Terminal's settings;
# launchd starts programs without those settings, so it needs the real program's full path.
PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then say "python3 not found. Install Python from python.org, then run this again."; exit 1; fi
PYREAL="$("$PY" -c 'import sys; print(sys.executable)' 2>/dev/null)"
if [ -z "$PYREAL" ] || [ ! -x "$PYREAL" ]; then
  say "python3 didn't start. If a box asked to install developer tools, click Install, then run this again."; exit 1
fi
if ! "$PYREAL" -c "import urllib.request; urllib.request.urlopen('https://api.kraken.com/0/public/Time', timeout=10)" 2>/dev/null; then
  say "Python can't make secure (HTTPS) connections yet. Open Applications > Python 3.x and"
  say "double-click 'Install Certificates.command', then run this script again."
  exit 1
fi
say "Using Python: $PYREAL"


# Unload the old service and WAIT until launchd has really removed it. Loading it again too soon
# fails with "Bootstrap failed: 5: Input/output error", which left the service not running at all.
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
for _ in $(seq 1 20); do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break; sleep 0.5; done

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PYREAL</string><string>$DIR/recorder.py</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$(dirname "$PYREAL"):/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Standard</string>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$DIR/recorder-crash.log</string>
</dict></plist>
PL
plutil -lint "$PLIST" >/dev/null || { say "The service file didn't come out right: $PLIST"; exit 1; }

# A service that was ever switched off (System Settings > Login Items, or launchctl disable)
# stays off until it is enabled again, and then loading it fails silently.
launchctl enable "$DOMAIN/$LABEL" 2>/dev/null

ok=""
for try in 1 2 3; do
  if launchctl bootstrap "$DOMAIN" "$PLIST" 2>/tmp/btc-recorder-bootstrap.err; then ok=1; break; fi
  sleep 2
done
if [ -z "$ok" ]; then
  say "macOS refused to load the service: $(cat /tmp/btc-recorder-bootstrap.err)"
  say "Open System Settings > General > Login Items & Extensions, turn ON 'python3' (or 'Python')"
  say "under 'Allow in the Background', then run this script again."
  exit 1
fi

# The watchdog: every 2 minutes it checks the recorder is still saving data, and shows a macOS
# notification if it stopped for more than 5 minutes (a stopped recorder can't warn you itself).
WLABEL="com.btcdashboard.watchdog"
WPLIST="$HOME/Library/LaunchAgents/$WLABEL.plist"
launchctl bootout "$DOMAIN/$WLABEL" 2>/dev/null
for _ in $(seq 1 20); do launchctl print "$DOMAIN/$WLABEL" >/dev/null 2>&1 || break; sleep 0.5; done
cat > "$WPLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$WLABEL</string>
  <key>ProgramArguments</key><array><string>$PYREAL</string><string>$DIR/watchdog.py</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>StartInterval</key><integer>120</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$DIR/watchdog.log</string>
  <key>StandardErrorPath</key><string>$DIR/watchdog.log</string>
</dict></plist>
PL
launchctl enable "$DOMAIN/$WLABEL" 2>/dev/null
if plutil -lint "$WPLIST" >/dev/null && launchctl bootstrap "$DOMAIN" "$WPLIST" 2>/dev/null; then
  say "Watchdog on: you'll get a notification if recording stops for more than 5 minutes."
else
  say "(The watchdog didn't load; recording is unaffected. Notifications for stops won't appear.)"
fi

# Check it's really running: launchd says "running" AND the recorder wrote a fresh start line.
say "Starting…"
for _ in $(seq 1 30); do
  sleep 1
  STATE="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk -F'= ' '/^\tstate =/{print $2; exit}')"
  PID="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null | awk -F'= ' '/^\tpid =/{print $2; exit}')"
  if [ "$STATE" = "running" ] && [ -n "$PID" ] && grep -q "recorder starting (pid $PID," "$DIR/recorder.log" 2>/dev/null; then
    say ""
    say "OK: the recorder is running in the background (process $PID)."
    if tail -n 3 "$DIR/recorder.log" | grep -q "pid $PID) will wait"; then
      say "(A copy you started by hand in Terminal is also running. The background one takes over"
      say " automatically when you close that Terminal window or press Ctrl+C in it.)"
    fi
    say "It keeps running after you quit Terminal, restarts within 30 seconds after any crash, and"
    say "starts again after a restart. While it runs it keeps the Mac from going to sleep on its own"
    say "(a closed laptop lid still sleeps it: keep the lid open, or see README)."
    say "Check it any time with:   bash $DIR/status-mac.sh"
    exit 0
  fi
done
say ""
say "The service is installed but the recorder didn't start properly. Details:"
launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E "state =|last exit|pid =" | sed 's/^/   /'
[ -s "$DIR/recorder-crash.log" ] && { say "Last lines of recorder-crash.log:"; tail -n 8 "$DIR/recorder-crash.log" | sed 's/^/   /'; }
say "If it says 'Operation not permitted', open System Settings > General > Login Items & Extensions"
say "and make sure 'python3' is ON under 'Allow in the Background'."
exit 1

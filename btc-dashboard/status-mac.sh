#!/bin/bash
# Shows whether the background recorder is running, and its latest log lines.
#   bash ~/btc-dashboard/status-mac.sh
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.btcdashboard.recorder"
DOMAIN="gui/$(id -u)"
INFO="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null)"
STATE="$(printf '%s\n' "$INFO" | awk -F'= ' '/^\tstate =/{print $2; exit}')"
PID="$(printf '%s\n' "$INFO" | awk -F'= ' '/^\tpid =/{print $2; exit}')"
LASTEXIT="$(printf '%s\n' "$INFO" | awk -F'= ' '/last exit code =/{print $2; exit}')"

if [ -z "$INFO" ]; then
  echo "NOT INSTALLED: the background service isn't loaded. Run:  bash $DIR/install-mac.sh"
elif [ "$STATE" = "running" ]; then
  echo "RUNNING: background recorder is on (process $PID). It survives quitting Terminal and restarts."
else
  echo "INSTALLED BUT NOT RUNNING (state: ${STATE:-unknown}, last exit code: ${LASTEXIT:-none})."
  echo "launchd will retry within 30 seconds. If this stays, run:  bash $DIR/install-mac.sh"
fi

# How fresh is the data? (the recorder saves a sample every 5 seconds)
PYBIN="$(printf '%s\n' "$INFO" | awk '/arguments = \{/{getline; gsub(/^[ \t]+/, ""); print; exit}')"
[ -x "$PYBIN" ] || PYBIN="$(command -v python3)"
if [ -f "$DIR/recorder.db" ] && [ -n "$PYBIN" ]; then
  "$PYBIN" - "$DIR/recorder.db" <<'PY'
import sqlite3, sys, time
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
last, n = db.execute("SELECT MAX(ts), COUNT(*) FROM samples").fetchone()
if not last:
    print("No samples saved yet.")
else:
    age = time.time() - last
    print(f"Last sample saved {age:.0f} seconds ago ({n:,} samples in total)." + ("" if age < 30 else "  <- not recording right now"))
PY
fi
echo "Latest log lines:"
tail -n 4 "$DIR/recorder.log" 2>/dev/null | sed 's/^/   /'

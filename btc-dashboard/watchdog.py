#!/usr/bin/env python3
"""Recorder watchdog: a macOS notification when the recorder stops recording for more than 5 minutes.

launchd runs this every 2 minutes (installed by install-mac.sh as com.btcdashboard.watchdog). It's separate
from the recorder on purpose: a stopped or crashed recorder can't warn you itself. If the Mac was asleep,
launchd runs it right after waking, so you then get one notification saying what was missed and why.

    python3 watchdog.py          one check (what launchd runs)
    python3 watchdog.py --test   show a test notification
"""
import json
import os
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DB = os.path.join(HERE, "recorder.db")
STATE = os.path.join(HERE, "watchdog.json")
LIMIT = 300                 # stopped longer than this = notify


def notify(title, msg):
    msg = msg.replace('"', "'")
    if sys.platform == "darwin":
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "{title}" sound name "Basso"'],
                       timeout=10, check=False)
    print(f"[{time.strftime('%H:%M:%S')}] {title}: {msg}")


def last_sample():
    try:
        db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        return db.execute("SELECT MAX(ts) FROM samples").fetchone()[0]
    except Exception:
        return None


def dur(secs):
    try:
        import diagnose
        return diagnose.dur(secs)
    except Exception:
        return f"{secs / 60:.0f} min"


def cause(a, b):
    try:
        import diagnose
        return diagnose.explain(a, b, diagnose.log_events(a - 3600), diagnose.power_events(a - 3600))[0]
    except Exception:
        return "cause unknown"


def check():
    try:
        st = json.load(open(STATE))
    except Exception:
        st = {}
    last = last_sample()
    if last is None:
        return
    age = time.time() - last
    if age > LIMIT:
        time.sleep(30)                      # just woke up? the recorder resumes within seconds: look again
        last2 = last_sample() or last
        if time.time() - last2 <= 60:       # it came back: one note about what was missed
            gap_start = st.get("outage_from") or last
            if last2 - gap_start > LIMIT:
                notify("BTC recorder missed data",
                       f"Not recording for {dur(last2 - gap_start)} until {time.strftime('%I:%M %p', time.localtime(last2))}: "
                       f"{cause(gap_start, last2)}. Recording again now.")
            st = {}
        elif st.get("outage_from") != last:
            st = {"outage_from": last}
            notify("BTC recorder STOPPED",
                   f"No data for {dur(age)} (last at {time.strftime('%I:%M %p', time.localtime(last))}). "
                   f"Likely: {cause(last, time.time())}. Check: bash status-mac.sh")
    elif st.get("outage_from"):
        gap = last - st["outage_from"]
        notify("BTC recorder recording again", f"Back after {dur(gap)}: {cause(st['outage_from'], last)}.")
        st = {}
    json.dump(st, open(STATE, "w"))


if __name__ == "__main__":
    if "--test" in sys.argv:
        notify("BTC recorder watchdog", "Test notification: the watchdog can reach you.")
    else:
        check()

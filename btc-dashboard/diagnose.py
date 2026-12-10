#!/usr/bin/env python3
"""When was the recorder really recording, and why did it stop?

    python3 diagnose.py              last 48 hours
    python3 diagnose.py --hours 168  last 7 days

Reads three things (and changes nothing):
  1. recorder.db  - the 5-second samples: they exist only while the recorder is really recording
  2. recorder.log - starts, stops (with the signal), "MAC WAS ASLEEP" lines, watchdog restarts, errors
  3. macOS's power log (pmset -g log) - every sleep and wake, with the reason (idle, lid closed, ...)
Then it lists every gap of 1 minute or more with its most likely cause.
"""
import argparse
import glob
import os
import re
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GAP = 60            # no sample for this long = not recording

try:
    from zoneinfo import ZoneInfo
    from datetime import datetime
    _TZ = ZoneInfo("America/New_York")
    def when(t, fmt="%a %b %d %I:%M %p"):
        return datetime.fromtimestamp(t, _TZ).strftime(fmt)
except Exception:   # pragma: no cover
    def when(t, fmt="%a %b %d %I:%M %p"):
        return time.strftime(fmt, time.localtime(t))

SIGNALS = {"SIGTERM": "stopped by macOS/launchd (log out, shut down, restart, or install/uninstall script)",
           "SIGHUP": "the Terminal window it was started from was closed",
           "SIGINT": "Ctrl+C in Terminal"}


def dur(s):
    s = int(s)
    if s < 3600:
        return f"{max(1, s // 60)} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60:02d} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


# ---------------------------------------------------------------- sources
def recording_intervals(db, since, now):
    """[(start, end, rows, rows_without_data)] from the 5-second samples."""
    out, cur = [], None
    for ts, standin, ticker in db.execute("SELECT ts, standin, ticker FROM samples WHERE ts >= ? ORDER BY ts", (since,)):
        empty = standin is None and ticker is None
        if cur and ts - cur[1] <= GAP:
            cur[1] = ts; cur[2] += 1; cur[3] += empty
        else:
            if cur:
                out.append(tuple(cur))
            cur = [ts, ts, 1, int(empty)]
    if cur:
        out.append(tuple(cur))
    return out


def log_events(since):
    """[(ts, kind, text)] from recorder.log and its rotated copies."""
    ev = []
    for path in sorted(glob.glob(os.path.join(HERE, "recorder.log*"))):
        try:
            lines = open(path, errors="replace").read().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                t = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            if t < since - 3600:
                continue
            for kind, pat in (("start", "recorder starting"), ("stop", "recorder stopped"), ("asleep", "MAC WAS ASLEEP"),
                              ("stalled", "STALLED:"), ("watchdog", "WATCHDOG"), ("error", "loop error"),
                              ("awake", "keeping the Mac awake"), ("noawake", "couldn't keep the Mac awake")):
                if pat in line:
                    ev.append((t, kind, line[20:].strip()))
            if " failed" in line and ("coinbase" in line or "kraken" in line or "market" in line):
                ev.append((t, "netfail", line[20:].strip()))
    return sorted(ev)


def power_events(since, pmset_file=None):
    """[(ts, kind, reason)] from macOS's power log: Sleep / Wake / DarkWake / Shutdown / Start."""
    if pmset_file:
        text = open(pmset_file, errors="replace").read()
    elif sys.platform == "darwin":
        try:
            text = subprocess.run(["pmset", "-g", "log"], capture_output=True, text=True, timeout=60).stdout
        except Exception:
            return None
    else:
        return None
    ev = []
    rx = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ([+-]\d{4}) (Sleep|Wake|DarkWake|Shutdown|ShutdownCause|Start|Restart)(?:\s{2,}|\t)\s*(.*)$")
    for line in text.splitlines():
        m = rx.match(line)
        if not m:
            continue
        try:
            t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        if t >= since - 86400:
            reason = re.sub(r"\s+", " ", m.group(4)).strip()
            mm = re.search(r"due to '?([^':]+)", reason) or re.search(r"due to ([^:]+)", reason)
            ev.append((t, m.group(3), mm.group(1).strip() if mm else reason[:60]))
    return ev


def launchd_state():
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/com.btcdashboard.recorder"],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    if not out:
        return "NOT INSTALLED (no background service loaded)"
    st = re.search(r"\n\tstate = (\S+)", out)
    code = re.search(r"last exit code = (.+)", out)
    return f"{st.group(1) if st else '?'}" + (f", last exit code {code.group(1).strip()}" if code else "")


# ---------------------------------------------------------------- reasoning
def explain(a, b, logs, power):
    """Most likely reason the recorder wasn't recording from a to b."""
    near = lambda t0, t1, kinds: [e for e in logs if t0 <= e[0] <= t1 and e[1] in kinds]
    stops = near(a - 30, a + 90, ("stop",))
    if stops:
        sig = re.search(r"signal (\w+)", stops[0][2])
        s = sig.group(1) if sig else "?"
        return f"recorder was STOPPED: {SIGNALS.get(s, 'signal ' + s)}", "stopped"
    asleep = near(b - 5, b + 120, ("asleep",))
    sleeps = [e for e in (power or []) if e[1] == "Sleep" and a - 120 <= e[0] <= b]
    if sleeps or asleep:
        reasons = sorted({e[2] for e in sleeps if e[2]})
        lid = any("Clamshell" in r for r in reasons)
        darks = sum(1 for e in (power or []) if e[1] == "DarkWake" and a <= e[0] <= b)
        txt = "Mac was ASLEEP" + (f" ({', '.join(reasons)})" if reasons else "")
        if lid:
            txt += " - laptop lid closed"
        if darks:
            txt += f"; it half-woke {darks} time{'s' if darks != 1 else ''} for maintenance, too briefly to record"
        return txt, "sleep"
    if [e for e in (power or []) if e[1] in ("Shutdown", "ShutdownCause", "Restart") and a - 120 <= e[0] <= b]:
        return "Mac was SHUT DOWN or restarted", "shutdown"
    wd = near(a - 30, b + 30, ("watchdog",))
    if wd:
        return "recorder got STUCK and the watchdog restarted it", "stuck"
    starts = near(b - 60, b + 120, ("start",))
    if starts:
        return "recorder process DIED without logging a stop (crash, force-quit, or power loss); launchd restarted it", "crash"
    if near(a - 60, b + 60, ("stalled", "netfail")):
        return "recorder was running but STALLED (network trouble)", "network"
    if power is None:
        return "unknown - most likely the Mac was asleep (sleep log not available here)", "unknown"
    return "unknown (no stop, sleep or crash recorded around it)", "unknown"


def report(db_path, hours=48, now=None, pmset_file=None, out=print):
    now = int(now or time.time())
    since = now - hours * 3600
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    iv = recording_intervals(db, since, now)
    logs = log_events(since)
    power = power_events(since, pmset_file)
    out(f"RECORDER DIAGNOSIS · last {hours} hours ({when(since)} – {when(now)}, Eastern time)")
    st = launchd_state()
    if st:
        out(f"Background service right now: {st}")
    if not iv:
        out("No 5-second samples at all in this period: the recorder never ran. Run: bash install-mac.sh")
        return
    rec = sum(b - a + 5 for a, b, _, _ in iv)
    out(f"Recording {100 * rec / (now - since):.1f}% of the time ({dur(rec)} of {dur(now - since)}).")
    if power is None and sys.platform == "darwin":
        out("(Couldn't read the Mac's sleep log, so sleep is inferred from the recorder's own log.)")
    out("")
    out("TIMELINE")
    totals = {}
    prev_end = since
    rows = []
    for a, b, n, empty in iv:
        if a - prev_end > GAP:
            why, kind = explain(prev_end, a, logs, power)
            if prev_end == since and not [e for e in logs if e[0] < a and e[1] == "start"]:
                why, kind = "before the first recording in this period", "before"
            rows.append((prev_end, a, "NOT RECORDING", why))
            totals[kind] = totals.get(kind, 0) + (a - prev_end)
        note = f"{n:,} samples" + (f", {100 * empty / n:.0f}% with no prices (network down?)" if empty > n * 0.2 else "")
        rows.append((a, b, "recording", note))
        prev_end = b
    if now - prev_end > GAP:
        why, kind = explain(prev_end, now + 1e9, logs, power)
        rows.append((prev_end, now, "NOT RECORDING", why + "  <- STILL NOT RECORDING NOW"))
        totals[kind] = totals.get(kind, 0) + (now - prev_end)
    for a, b, what, why in rows:
        out(f"  {when(a, '%a %I:%M %p')} – {when(b, '%a %I:%M %p')}  {dur(b - a):>11}  {what:13s}  {why}")
    out("")
    out("WHY IT WASN'T RECORDING (total time)")
    names = {"sleep": "Mac asleep", "stopped": "stopped on purpose (signal)", "shutdown": "Mac shut down/restarted",
             "crash": "recorder crashed or was force-quit", "stuck": "stuck, restarted by watchdog",
             "network": "network trouble", "unknown": "unknown", "before": "before recording started"}
    for k, v in sorted(totals.items(), key=lambda x: -x[1]):
        out(f"  {names.get(k, k):38s} {dur(v):>11}")
    if not totals:
        out("  Nothing: it recorded the whole time.")
    awake = [e for e in logs if e[1] in ("awake", "noawake")]
    out("")
    out("WHAT TO DO")
    if totals.get("sleep") or totals.get("unknown"):
        if awake and awake[-1][1] == "awake":
            out("  - The recorder already asks macOS to stay awake. Remaining sleep means the laptop lid was closed")
            out("    or it ran on battery with the lid shut. Keep it plugged in with the lid open (or use an")
            out("    external display), or move the recorder to a cloud server (see CLOUD-PLAN.md).")
        else:
            out("  - The Mac went to sleep. Update and reinstall (bash install-mac.sh): the recorder now keeps the")
            out("    Mac awake while it runs. Plug the Mac in and keep the lid open.")
    if totals.get("stopped"):
        out("  - Something stopped the service (log out, restart, uninstall). It restarts at the next login.")
    if totals.get("crash") or totals.get("stuck"):
        out("  - Crashes/restarts: see the last lines of recorder.log and recorder-crash.log.")
    if totals.get("network"):
        out("  - Network trouble: check Wi-Fi; the recorder retries on its own.")
    if not totals:
        out("  - Nothing to fix.")


def main():
    ap = argparse.ArgumentParser(description="When was the recorder running, and why did it stop?")
    ap.add_argument("--hours", type=int, default=48)
    ap.add_argument("--db", default=os.path.join(HERE, "recorder.db"))
    ap.add_argument("--pmset-file", help="a saved copy of `pmset -g log` (for testing)")
    a = ap.parse_args()
    if not os.path.exists(a.db):
        sys.exit(f"No database at {a.db}. Is the recorder installed in this folder?")
    report(a.db, a.hours, pmset_file=a.pmset_file)


if __name__ == "__main__":
    main()

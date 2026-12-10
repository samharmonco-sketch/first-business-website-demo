"""Knowledge log: everything this project has learned, in one place.

Every backtest, idea test, paper-trading verdict and weekly report adds an entry automatically. Entries live
in recorder.db (table `findings`), and research/FINDINGS.md is rewritten from them after every new entry, so
updating the code never loses what your own Mac has learned. Edit the file by hand and it gets overwritten;
add your own note instead:

    python3 research/knowledge.py note "Noticed the book is thin before US open"
    python3 research/knowledge.py            prints the latest entries
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import store           # noqa: E402

FILE = os.path.join(HERE, "FINDINGS.md")
SCHEMA = """
CREATE TABLE IF NOT EXISTS findings (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, title TEXT, body TEXT, key TEXT UNIQUE
);
"""
KINDS = {"backtest": "Backtest", "idea": "Idea pipeline", "verdict": "Paper-trading verdict", "alert": "Paper-trading alert",
         "weekly": "Weekly report", "calibration": "Calibration", "note": "Note", "milestone": "Milestone"}

_d = lambda s: int(time.mktime(time.strptime(s, "%Y-%m-%d %H:%M")))
# What was learned before the log existed (from the earlier write-ups and sessions).
SEED = [
    ("seed:stage1", _d("2026-12-08 12:00"), "milestone", "Stage 1: on 14 days of data, none of the 5 starter strategies works",
     "Holdout test (Dec 4–8) of momentum, distance vs volatility, late-window mispricing, fade extreme prices and mean "
     "reversion: all lost money after fees. The research lab's honesty rules were set up: train on the oldest 70%, "
     "test once on the newest 30%, no future data (checked by `lab.py selftest`), one trade per window."),
    ("seed:stage2", _d("2026-12-08 20:00"), "milestone", "Stage 2: on 68 days of history, no strategy beats fees on unseen data",
     "Training Oct 1 – Nov 18 (4,517 windows), holdout Nov 18 – Dec 8 (1,936). Calibration: 4 of 38 cells flagged, about "
     "1.9 expected by luck, so Kalshi's prices are close to right. Holdout: buying Up every window lost $70.87 (fees and "
     "spread); Momentum made +$4.65 over 684 trades (+0.7¢ per trade, p = 0.35: LIKELY LUCK); the other four lost. "
     "Trying 27 pre-declared momentum variants over 4 time periods picked the original settings, and every variant lost "
     "in the last period. Proving a +0.7¢ edge would take about 11,600 trades."),
    ("seed:stage3", _d("2026-12-08 23:40"), "milestone", "Stage 3: Momentum paper-traded live (no orders)",
     "Momentum logs every trade it would make at the live ask. Its expectation is frozen at +0.68¢ per trade from the "
     "holdout; an alert fires if live results fall more than 2 standard errors below it after 30+ trades."),
    ("seed:model", _d("2026-12-09 00:05"), "milestone", "Learning model locked and paper-traded next to Momentum",
     "A logistic regression on 12 inputs, retrained daily on finished windows only. Walk-forward on 54 days: 1,061 trades, "
     "+0.98¢ per trade (p = 0.25, LIKELY LUCK). Its predictions overall were no better than Kalshi's own price. Rules, "
     "cutoff (1¢, chosen by trade frequency) and the 500-trade verdict are locked in LOCKED-RULES-2026-12-09.md. "
     "Realistic outlook written down before the test: 'not working' is the most likely verdict for both strategies."),
    ("seed:stale", _d("2026-12-09 17:30"), "milestone", "Live decisions can use a price up to ~9 seconds old",
     "The live feature code takes the FIRST 5-second sample of each minute's last 10 seconds instead of the latest. "
     "Example: a decision saw YES at 61¢ while the live ask was already 88¢ (the fill). Profit is still honest (it uses "
     "the real fill), but decisions rest on stale prices the backtest never had, which likely hurts the learning model. "
     "Not fixed: it would change the two locked strategies; waiting for a decision. New markets and ideas use the latest sample."),
    ("seed:calib9", _d("2026-12-09 17:45"), "calibration", "Calibration across 9 markets: nothing clearly mispriced",
     "14 days of BTC, ETH, SOL, XRP, DOGE, BNB, ZEC, HYPE and NEAR 15-minute markets: 11 of 294 calibration cells flagged; "
     "about 15 would be flagged by luck alone. Single flagged cells (e.g. XRP at 70–80¢ with 10–6 minutes left) are ideas to "
     "test, not findings."),
    ("seed:uptime", _d("2026-12-10 14:00"), "milestone", "The Mac recorder was missing most of each day",
     "About 2% of 5-second data on a weekday: the Mac was asleep most of the time, so Momentum made 3 paper trades in a day "
     "instead of ~33. Fixed going forward: the recorder keeps the Mac awake, a watchdog notifies after 5 minutes without "
     "data, `diagnose.py` explains every gap, and CLOUD-PLAN.md describes a $6/month always-on server. Lesson: paper "
     "results only mean something with high uptime; check the uptime badge before reading them."),
]


def connect():
    db = store.connect(store.DB_PATH)
    db.executescript(SCHEMA)
    for key, ts, kind, title, body in SEED:
        db.execute("INSERT OR IGNORE INTO findings (ts, kind, title, body, key) VALUES (?, ?, ?, ?, ?)", (ts, kind, title, body, key))
    db.commit()
    return db


def record(kind, title, body, key=None, ts=None):
    """Add an entry (once per key) and rewrite FINDINGS.md. Never raises: learning must not break anything."""
    try:
        db = connect()
        try:
            cur = db.execute("INSERT OR IGNORE INTO findings (ts, kind, title, body, key) VALUES (?, ?, ?, ?, ?)",
                             (int(ts or time.time()), kind, title, body, key))
            db.commit()
            if cur.rowcount:
                render(db)
            return bool(cur.rowcount)
        finally:
            db.close()
    except Exception as e:      # pragma: no cover
        print(f"(knowledge log not updated: {e})", file=sys.stderr)
        return False


def has(key):
    try:
        db = connect()
        try:
            return bool(db.execute("SELECT 1 FROM findings WHERE key = ?", (key,)).fetchone())
        finally:
            db.close()
    except Exception:
        return False


def latest(db, n=10, kinds=None):
    try:
        db.executescript(SCHEMA)
    except Exception:
        pass                       # read-only connection (the server): the table may not exist yet
    q = "SELECT ts, kind, title, body FROM findings" + (f" WHERE kind IN ({','.join('?' * len(kinds))})" if kinds else "") + \
        " ORDER BY ts DESC, id DESC LIMIT ?"
    try:
        rows = db.execute(q, (*(kinds or []), n)).fetchall()
    except Exception:
        rows = [(ts, kind, title, body) for _k, ts, kind, title, body in sorted(SEED, key=lambda x: -x[1])][:n]
    return [dict(ts=ts, kind=kind, kind_label=KINDS.get(kind, kind), title=title, body=body) for ts, kind, title, body in rows]


def _summary(db):
    """'What we know so far': counts pulled from the database."""
    lines = []
    try:
        n_runs = db.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0]
        holdout = db.execute("SELECT COUNT(*) FROM research_holdout").fetchone()[0]
        lines.append(f"- **Backtests run (this database):** {n_runs} (holdout used by {holdout} strateg{'y' if holdout == 1 else 'ies'}).")
    except Exception:
        pass
    try:
        rows = db.execute("SELECT status, COUNT(*) FROM ideas GROUP BY status").fetchall()
        if rows:
            d = dict(rows)
            lines.append(f"- **Idea pipeline:** {sum(d.values())} ideas written; {d.get('written', 0)} waiting for a test, "
                         f"{d.get('rejected', 0)} rejected on training data, {d.get('promising', 0)} promising, "
                         f"{d.get('locked', 0)} locked and paper-trading.")
    except Exception:
        pass
    try:
        rows = db.execute("SELECT title FROM findings WHERE kind = 'verdict' ORDER BY ts DESC").fetchall()
        lines.append("- **Paper-trading verdicts decided:** " + ("; ".join(r[0] for r in rows) if rows else
                                                                 "none yet (each needs 500 settled paper trades)."))
    except Exception:
        pass
    lines.append("- **Bottom line so far:** no strategy has shown a real edge after fees on unseen data. Kalshi's prices "
                 "are close to right; any edge, if it exists, is a cent or two per contract and needs thousands of trades to prove.")
    return lines


def render(db=None):
    own = db is None
    db = db or connect()
    try:
        rows = db.execute("SELECT ts, kind, title, body FROM findings ORDER BY ts DESC, id DESC").fetchall()
        out = ["# Knowledge log: what this project has learned", "",
               "_Written automatically after every backtest, idea test, paper-trading verdict and weekly report "
               f"(last update {time.strftime('%b %d %Y %I:%M %p')}). Hand edits are overwritten; add a note with "
               "`python3 research/knowledge.py note \"...\"`._", "",
               "## What we know so far", ""] + _summary(db) + ["", "## Log (newest first)", ""]
        for ts, kind, title, body in rows:
            out.append(f"### {time.strftime('%Y-%m-%d', time.localtime(ts))} · {KINDS.get(kind, kind)}: {title}")
            out.append("")
            if kind == "weekly":
                out += ["<details><summary>Show the report</summary>", "", "```", body, "```", "", "</details>"]
            else:
                out.append(body)
            out.append("")
        tmp = FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write("\n".join(out))
        os.replace(tmp, FILE)
    finally:
        if own:
            db.close()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "note":
        record("note", " ".join(sys.argv[2:])[:120], " ".join(sys.argv[2:]))
        print(f"Added. See {FILE}")
    else:
        db = connect()
        render(db)
        for e in latest(db, 12):
            print(f"{time.strftime('%Y-%m-%d', time.localtime(e['ts']))}  [{e['kind_label']}] {e['title']}")
        print(f"\nFull log: {FILE}")

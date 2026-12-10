"""Weekly report, in plain English.

    python3 research/report.py              last 7 days
    python3 research/report.py --days 14    another period
    python3 research/report.py --save       also save it to research/reports/weekly-YYYY-MM-DD.txt

Covers: recorder uptime and gaps, paper trades and P&L for each strategy vs expected, your calls and win
rate vs break-even, and calibration cells that stand out across all recorded markets. Read-only: it
changes nothing in the database.
"""
import argparse
import glob
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import engine          # noqa: E402
import paper           # noqa: E402
import store           # noqa: E402

try:
    from zoneinfo import ZoneInfo
    from datetime import datetime
    _TZ = ZoneInfo("America/New_York")
    def when(t, fmt="%a %b %d %I:%M %p"):
        return datetime.fromtimestamp(t, _TZ).strftime(fmt) + " ET"
except Exception:      # pragma: no cover
    def when(t, fmt="%a %b %d %I:%M %p"):
        return time.strftime(fmt, time.localtime(t))


def money(c):
    """cents -> '+$1.23'"""
    return f"{'+' if c >= 0 else '−'}${abs(c) / 100:,.2f}"


def dur(s):
    s = int(s)
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60:02d} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


def p_one_sided(mean, sd, n):
    if n < 2 or not sd:
        return None
    return 0.5 * math.erfc(mean / (sd / math.sqrt(n)) / math.sqrt(2))


# ---------------------------------------------------------------- 1) recorder
def recorder_section(db, since, now, out):
    out.append("1. RECORDER: UPTIME AND GAPS")
    ts = [r[0] for r in db.execute("SELECT ts FROM samples WHERE ts >= ? ORDER BY ts", (since,))]
    expected = (now - since) / 5
    if not ts:
        out.append("   No 5-second samples in this period: the recorder wasn't running. Check with: bash status-mac.sh")
        return
    out.append(f"   BTC 5-second samples: {len(ts):,} of about {expected:,.0f} possible = {100 * len(ts) / expected:.1f}% uptime.")
    gaps, prev = [], since
    for t in ts + [now]:
        if t - prev > 120:
            gaps.append((prev, t - prev))
        prev = t
    if gaps:
        total = sum(g for _, g in gaps)
        out.append(f"   Gaps longer than 2 minutes: {len(gaps)}, adding up to {dur(total)}. Longest:")
        for start, g in sorted(gaps, key=lambda x: -x[1])[:6]:
            out.append(f"     - {when(start)}: {dur(g)}" + ("  (still going: is the recorder running?)" if start + g >= now - 5 else
                                                           "  (before recording started in this period)" if start == since else ""))
        out.append("   Gaps usually mean the Mac was asleep, off, or offline. Missing minutes are filled from exchange "
                   "and Kalshi history where possible, but live 5-second data is gone for good.")
    else:
        out.append("   No gaps longer than 2 minutes. ")
    # restarts, from the log (and its rotated copies)
    starts = stops = 0
    logs = sorted(glob.glob(os.path.join(os.path.dirname(store.DB_PATH), "recorder.log*")))
    for path in logs:
        try:
            for line in open(path, errors="replace"):
                try:
                    t = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
                except ValueError:
                    continue
                if t >= since:
                    starts += "recorder starting" in line
                    stops += "recorder stopped" in line
        except OSError:
            pass
    if logs:
        out.append(f"   Recorder starts in this period: {starts} (stops logged: {stops}). A start after every Mac restart is normal.")
    try:
        rows = db.execute("SELECT series, COUNT(*) FROM msamples WHERE ts >= ? GROUP BY series", (since,)).fetchall()
        if rows:
            first = db.execute("SELECT MIN(ts) FROM msamples").fetchone()[0]
            span = now - max(since, first)
            pct = sum(n for _, n in rows) / len(rows) / (span / 5) * 100 if span > 0 else 0
            out.append(f"   Other markets: {len(rows)} recorded ({', '.join(engine_label(s) for s, _ in rows)}), "
                       f"{pct:.0f}% of 5-second samples since they started {when(max(since, first), '%b %d')}.")
    except Exception:
        pass


def engine_label(series):
    try:
        import markets
        return markets.LABELS.get(series, series)
    except Exception:
        return series


# ---------------------------------------------------------------- 2) paper trading
def paper_section(db, since, out):
    out.append("2. PAPER TRADING (no real orders): LIVE vs EXPECTED")
    try:
        paper.ensure(db)
    except Exception:
        pass
    for s in paper.STRATEGIES:
        e = s["exp"]
        rows = db.execute("SELECT p.open_ts, p.side, p.fill_ask, p.fee, w.result FROM paper_trades p "
                          "LEFT JOIN windows w ON w.open_ts = p.open_ts WHERE p.strategy = ? ORDER BY p.open_ts",
                          (s["key"],)).fetchall()
        done = []
        for o, side, fill, fee, res in rows:
            if res in ("yes", "no"):
                won = (side == "up") == (res == "yes")
                done.append(dict(t=o, won=won, pnl=(100 - fill - fee) if won else (-fill - fee)))
        week = [d for d in done if d["t"] >= since]
        v = paper.verdict(done)
        out.append(f"   {s['short']}  [verdict: {v['label'].upper()}]")
        if not rows:
            out.append("     No paper trades yet." + (" Check the learning model with: python3 research/model.py status"
                                                       if s["kind"] == "model" else ""))
            continue
        for label, xs in (("This period", week), ("Since start", done)):
            n = len(xs)
            if not n:
                out.append(f"     {label}: no settled trades.")
                continue
            pnl = sum(x["pnl"] for x in xs)
            wins = sum(x["won"] for x in xs)
            exp_total = e["per_trade"] * n
            sd = e["sd"] * math.sqrt(n)
            z = (pnl - exp_total) / sd if sd else 0
            out.append(f"     {label}: {n} settled trade{'s' if n != 1 else ''}, won {wins} ({100 * wins / n:.1f}%), paper P&L {money(pnl)} "
                       f"({pnl / n:+.1f}¢ per trade). Expected {money(exp_total)} ({e['per_trade']:+.2f}¢ per trade); "
                       f"normal range {money(exp_total - 2 * sd)} to {money(exp_total + 2 * sd)}.")
            out.append("       " + (f"Too few trades to compare yet (needs {paper.MIN_FOR_ALERT})." if n < paper.MIN_FOR_ALERT
                                    else "Clearly BELOW expected: the backtest edge isn't showing up live." if z < paper.ALERT_Z
                                    else "Inside the normal range: no surprise either way." if abs(z) <= 2
                                    else "Above the normal range: good, but one week can be luck."))
        out.append(f"     {v['text']}")


# ---------------------------------------------------------------- 3) my calls
def calls_section(db, since, out):
    out.append("3. MY CALLS")
    rows = store.calls_payload(db)["rows"]
    if not rows:
        out.append("   No calls yet. Click Up or Down on the dashboard during a window to make one.")
        return
    for label, xs in (("This period", [r for r in rows if r[0] / 1000 >= since]), ("All time", rows)):
        done = [r for r in xs if r[11] is not None]
        n = len(done)
        if not n:
            out.append(f"   {label}: {len(xs)} call(s), none settled yet.")
            continue
        wins = sum(1 for r in done if r[11])
        paid = sum((r[12] or 0) + (r[13] or 0) for r in done)       # price + fee, cents
        pnl = sum(r[14] or 0 for r in done)
        be = paid / n
        rng = 196 * math.sqrt(0.25 / n)
        out.append(f"   {label}: {n} settled call{'s' if n != 1 else ''}, right {wins} times = {100 * wins / n:.1f}%. Break-even at the prices you got: "
                   f"{be:.1f}%. Paper P&L {money(pnl)} ({pnl / n:+.1f}¢ per call).")
        out.append(f"     A coin flip lands within 50% ± {rng:.0f} points over {n} calls, so "
                   + ("this is still inside luck range." if abs(100 * wins / n - 50) <= rng
                      else "this is outside luck range." if n >= 30 else "too few calls to say.")
                   + (" Fewer than 200 calls: treat any win rate as noise." if len(rows) < 200 else ""))


# ---------------------------------------------------------------- 4) calibration
def calibration_section(db, out, flags=None):
    """flags (optional list): receives an id for every flagged cell, so weekly.py can say what's new."""
    out.append("4. CALIBRATION CELLS THAT STAND OUT (all markets, training data only)")
    total_cells = total_flags = 0
    notes = []
    for m in engine.markets_list(db):
        try:
            c = engine.calibration_payload(db, m["series"])
        except Exception as e:
            notes.append(f"   {m['label']}: couldn't compute ({type(e).__name__}).")
            continue
        if not c["train_windows"]:
            notes.append(f"   {m['label']}: no settled windows with price history yet.")
            continue
        total_cells += c["cells"]
        total_flags += c["flagged"]
        flagged = [(b["label"], x) for b in c["buckets"] for x in b["cells"] if x.get("flag", "").startswith("Up wins")]
        head = f"   {m['label']}: {c['train_windows']:,} windows, {c['flagged']} of {c['cells']} cells flagged (about {c['by_chance']} expected by luck)."
        notes.append(head)
        for bl, x in flagged:
            if flags is not None:
                flags.append(f"{m['label']} · {bl} · YES {x['lo']}–{x['hi']}¢")
            notes.append(f"     - {bl}, YES {x['lo']}–{x['hi']}¢: priced {x['avg_price']:.0f}¢ on average, Up actually won "
                         f"{100 * x['rate']:.0f}% of {x['n']} windows ({x['flag'].lower()}).")
    out.extend(notes)
    if total_cells:
        chance = total_cells * 0.05
        out.append(f"   Across all markets: {total_flags} of {total_cells} cells flagged; about {chance:.0f} would be flagged by luck alone.")
        out.append("   " + ("That is about what luck produces: no market looks clearly mispriced." if total_flags <= chance * 1.5 + 2
                            else "That is more than luck usually produces. The flagged cells are ideas to backtest on the holdout, not findings."))


def build_report(db, days=7, now=None, flags=None, extra=()):
    """extra: more section functions fn(db, since, now, out), added by weekly.py."""
    now = int(now or time.time())
    since = now - days * 86400
    out = [f"WEEKLY REPORT · {when(since, '%b %d')} – {when(now, '%b %d %I:%M %p')} ({days} days)",
           "Read-only summary. No orders are ever placed.", ""]
    for fn in [lambda: recorder_section(db, since, now, out), lambda: paper_section(db, since, out),
               lambda: calls_section(db, since, out), lambda: calibration_section(db, out, flags)] + \
              [lambda f=f: f(db, since, now, out) for f in extra]:
        try:
            fn()
        except Exception as e:
            out.append(f"   (this section failed: {type(e).__name__}: {e})")
        out.append("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="Plain-English weekly report")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--db", default=store.DB_PATH)
    ap.add_argument("--save", action="store_true", help="also save to research/reports/")
    a = ap.parse_args()
    db = store.connect(a.db, readonly=True)
    text = build_report(db, a.days)
    print(text)
    if a.save:
        os.makedirs(os.path.join(HERE, "reports"), exist_ok=True)
        path = os.path.join(HERE, "reports", time.strftime("weekly-%Y-%m-%d.txt"))
        open(path, "w").write(text + "\n")
        print(f"Saved to {path}")


if __name__ == "__main__":
    main()

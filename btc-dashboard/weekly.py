#!/usr/bin/env python3
"""Weekly report in plain English. One command:

    python3 weekly.py               the last 7 days
    python3 weekly.py --days 14     another period
    python3 weekly.py --no-save     print only (don't add it to the knowledge log)

It covers: recorder uptime and gaps, paper trades and P&L for each strategy vs expected, your calls vs
break-even, calibration across all recorded markets (with what's NEW, STILL or NO LONGER flagged since the last
report), the idea pipeline and its next ideas, and what was learned this week. Each report is saved to the
knowledge log (research/FINDINGS.md) and to research/reports/weekly-YYYY-MM-DD.txt.
Reading is all it does to your data: no orders, no changes to strategies.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "research"))
sys.path.insert(0, HERE)
import store           # noqa: E402
import report          # noqa: E402
import knowledge       # noqa: E402
import pipeline        # noqa: E402

SCHEMA = "CREATE TABLE IF NOT EXISTS weekly_reports (ts INTEGER PRIMARY KEY, days INTEGER, flags TEXT, text TEXT)"


def last_flags(db):
    try:
        r = db.execute("SELECT ts, flags FROM weekly_reports ORDER BY ts DESC LIMIT 1").fetchone()
        return (r[0], set(json.loads(r[1]))) if r else (None, None)
    except Exception:
        return None, None


def changes_section(flags, prev_ts, prev):
    def fn(db, since, now, out):
        out.append("5. CALIBRATION: WHAT CHANGED SINCE THE LAST REPORT")
        if prev is None:
            out.append("   This is the first saved report, so there's nothing to compare yet. Next week this lists cells that are")
            out.append("   NEW, STILL or NO LONGER flagged. A cell that stays flagged week after week is worth an idea; one that")
            out.append("   comes and goes is noise.")
            return
        now_set = set(flags)
        new, still, gone = sorted(now_set - prev), sorted(now_set & prev), sorted(prev - now_set)
        out.append(f"   Compared with the report of {report.when(prev_ts, '%b %d')}:")
        for name, xs, why in (("NEW", new, "worth watching"), ("STILL flagged", still, "the most interesting: it keeps showing up"),
                              ("NO LONGER flagged", gone, "probably noise")):
            out.append(f"   {name} ({len(xs)}): " + ("none" if not xs else why))
            for x in xs[:8]:
                out.append(f"     - {x}")
            if len(xs) > 8:
                out.append(f"     … and {len(xs) - 8} more")
        if still:
            out.append("   To test one, write it down as an idea first: python3 research/pipeline.py add … (see research/README.md).")
    return fn


def pipeline_section(db, since, now, out):
    out.append("6. IDEA PIPELINE")
    p = pipeline.payload(db, now)
    ideas = p["ideas"]
    count = {}
    for i in ideas:
        count[i["status"]] = count.get(i["status"], 0) + 1
    out.append(f"   {len(ideas)} ideas: " + ", ".join(f"{n} {pipeline.STATUS.get(k, k).split(',')[0]}" for k, n in count.items()) + ".")
    out.append(f"   The gate: {p['gate_text']}")
    for i in [i for i in ideas if i.get("paper")]:
        c = i["paper"]
        out.append(f"   {i['name']} [paper verdict: {c['verdict']['label'].upper()}]: {c['n_total']} paper trades, {c['n_settled']} settled"
                   + (f", P&L {report.money(c['live_total'] * 100)} ({c['live_per_trade']:+.1f}¢ per trade) vs expected "
                      f"{c['exp_per_trade']:+.2f}¢ (from training, optimistic)." if c["n_settled"] else "."))
    tested = [i for i in ideas if i["tested_at"] and i["tested_at"] >= since]
    if tested:
        out.append("   Tested this week (training data only):")
        for i in tested:
            r = i["result"]
            out.append(f"     - {i['name']}: {i['status'].upper()}, {r['trades']} trades, {r['per_trade']:+.2f}¢ per trade, p = {r['p']:.3f}")
    nxt = [i for i in ideas if i["status"] in ("promising", "written")]
    out.append("   Next in the pipeline: " + ("; ".join(f"{i['name']} ({pipeline.STATUS[i['status']]})" for i in nxt) if nxt else
                                             "nothing waiting. Ideas to write next: cells that stay flagged in section 5, "
                                             "or the 'what we learned' list below."))


def learned_section(db, since, now, out):
    out.append("7. WHAT WE LEARNED THIS WEEK (knowledge log)")
    rows = [e for e in knowledge.latest(db, 40) if e["ts"] >= since and e["kind"] != "weekly"]
    if not rows:
        out.append("   No new entries this week.")
    for e in rows[:12]:
        out.append(f"   - {report.when(e['ts'], '%b %d')} [{e['kind_label']}] {e['title']}")
    out.append(f"   Everything ever learned: {os.path.relpath(knowledge.FILE, HERE)}")


def main():
    ap = argparse.ArgumentParser(description="Plain-English weekly report")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--db", default=store.DB_PATH)
    ap.add_argument("--no-save", action="store_true")
    a = ap.parse_args()
    if not os.path.exists(a.db):
        sys.exit(f"No database at {a.db}. Start the recorder first.")
    store.DB_PATH = a.db
    db = store.connect(a.db)
    db.execute(SCHEMA)
    pipeline.ensure(db)
    knowledge.connect().close()
    flags = []
    prev_ts, prev = last_flags(db)
    now = int(time.time())
    text = report.build_report(db, a.days, now, flags,
                               extra=[changes_section(flags, prev_ts, prev), pipeline_section, learned_section])
    print(text)
    if a.no_save:
        return
    db.execute("INSERT OR REPLACE INTO weekly_reports VALUES (?, ?, ?, ?)", (now, a.days, json.dumps(sorted(set(flags))), text))
    db.commit()
    os.makedirs(os.path.join(HERE, "research", "reports"), exist_ok=True)
    path = os.path.join(HERE, "research", "reports", time.strftime("weekly-%Y-%m-%d.txt"))
    with open(path, "w") as f:
        f.write(text + "\n")
    knowledge.record("weekly", f"Weekly report, {a.days} days to {time.strftime('%b %d')}", text,
                     key=f"weekly:{time.strftime('%Y-%m-%d')}:{now}")
    print(f"Saved to {os.path.relpath(path, HERE)} and the knowledge log ({os.path.relpath(knowledge.FILE, HERE)}).")


if __name__ == "__main__":
    main()

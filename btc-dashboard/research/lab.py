#!/usr/bin/env python3
"""Research lab for the BTC 15-minute markets. Reads ../recorder.db (the recorder's database).

  python3 research/lab.py selftest                       prove no rule can see future data
  python3 research/lab.py features                       list what a rule can use
  python3 research/lab.py calibrate                      calibration table + research/reports/calibration.html
  python3 research/lab.py backtest --name "my idea" --up "dist >= 50 and mins_left < 5 and yes_ask < 80"
                                                         test a rule on TRAIN data (oldest 70%)
  python3 research/lab.py backtest ... --final           test it on the HOLDOUT (newest 30%), once only
  python3 research/lab.py backtest ... --confirm         later: test it on data newer than its holdout test
  python3 research/lab.py starters [--final]             the 5 starter strategies (+ a no-idea baseline)
  python3 research/lab.py runs                           everything tested so far
  python3 research/lab.py improve [--final]              Stage 2: pick the best starter on TRAIN, try 27 pre-declared
                                                         variants with walk-forward checks, then (--final) test the
                                                         chosen one once on the holdout
  Add --db history.db to any command to use the long history built by research/history.py.

Rules use feature names (see `features`), numbers, < <= > >= ==, and/or/not, + - * /, abs/min/max.
--up buys YES (Up) at the YES ask, --down buys NO (Down) at the NO ask; you can give one or both.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import engine          # noqa: E402
import store           # noqa: E402
from strategies import STARTERS, BASELINE, GRIDS   # noqa: E402

REPORTS = os.path.join(HERE, "reports")


def day(ts):
    return time.strftime("%b %d %H:%M", time.localtime(ts)) if ts else "—"


def show(m, note=""):
    print(f"\n== {m.get('name', '')}  [{m.get('mode', '').upper()}]")
    r = m.get("rule", {})
    if r.get("up"):
        print(f"   buy UP   when: {r['up']}")
    if r.get("down"):
        print(f"   buy DOWN when: {r['down']}")
    if note:
        print(f"   {note}")
    print(f"   data: {m.get('windows', 0)} windows, {day(m.get('data_from'))} to {day(m.get('data_to'))}")
    if not m.get("trades"):
        print(f"   -> {m.get('verdict')}: {m.get('plain')}")
        return
    print(f"   trades {m['trades']} ({m['up_trades']} Up / {m['trades'] - m['up_trades']} Down)   "
          f"win rate {m['win_rate']:.1%} (95% range {m['win_ci'][0]:.0%}-{m['win_ci'][1]:.0%})   "
          f"break-even {m['breakeven']:.1%}")
    print(f"   profit ${m['profit']:+.2f} on 1 contract per trade ({m['per_trade']:+.1f}¢ per trade, avg price {m['avg_price']:.0f}¢)   "
          f"max drawdown ${m['max_drawdown']:.2f}   worst losing streak {m['worst_streak']}   p = {m['p_value']:.3f}")
    print(f"   -> {m['verdict']}: {m['plain']}")


def cmd_calibrate(db):
    pay = engine.calibration_payload(db)
    print(f"Calibration on TRAIN data only: {pay['train_windows']} windows, {day(pay['train_from'])} to {day(pay['train_to'])}")
    print(f"(the newest {pay['holdout_windows']} windows are the holdout and are never shown here)\n")
    for b in pay["buckets"]:
        print(b["label"])
        print("   YES price   windows   Up won   95% range     avg price   note")
        for c in b["cells"]:
            if c["n"]:
                print(f"   {c['lo']:>3}-{c['hi']:<3}¢   {c['n']:>7}   {c['rate']:>6.0%}   {c['ci'][0]:>4.0%}-{c['ci'][1]:<4.0%}"
                      f"     {c['avg_price']:>6.1f}¢     {c['flag']}")
        print()
    print(f"{pay['flagged']} of {pay['cells']} cells flagged. By luck alone about {pay['by_chance']} would be, "
          "so a flag is a lead to test with a backtest, not a finding.\n")
    os.makedirs(REPORTS, exist_ok=True)
    path = os.path.join(REPORTS, "calibration.html")
    with open(path, "w") as f:
        f.write("<!DOCTYPE html><meta charset='utf-8'><title>Calibration</title>"
                "<body style='background:#0a0d10;color:#d3dde1;font-family:ui-monospace,Menlo,monospace;padding:20px'>"
                f"<h3>Calibration: does Kalshi's YES price match how often Up wins?</h3>"
                f"<p>TRAIN data only: {pay['train_windows']} windows, {day(pay['train_from'])} to {day(pay['train_to'])}. "
                f"Hover a dot for details. {pay['flagged']} of {pay['cells']} cells flagged; about {pay['by_chance']} would be by luck alone.</p>" + pay["svg"] + "</body>")
    print(f"Chart saved: {path}")


def cmd_backtest(db, a):
    mode = "holdout" if a.final else "confirm" if a.confirm else "train"
    m, note = engine.run(db, a.name or "unnamed", a.up, a.down, mode)
    show(m, note)


def cmd_starters(db, final):
    built = engine.build(db)
    results = []
    for s in [BASELINE] + STARTERS:
        m, note = engine.run(db, s["name"], s["up"], s["down"], "holdout" if final else "train", built=built)
        m["idea"] = s["idea"]
        results.append(m)
        show(m, note)
    write_report(results, final, built)


def write_report(results, final, built):
    os.makedirs(REPORTS, exist_ok=True)
    _, train, test = built
    rows = test if final else train
    path = os.path.join(REPORTS, f"starters-{'holdout' if final else 'train'}.md")
    real = [m for m in results if not m["name"].startswith("0 ")]
    passed = [m for m in real if m.get("verdict") in ("PASSES", "PROMISING, FEW TRADES")]
    lines = [f"# Starter strategies: {'HOLDOUT (newest 30%, tested once)' if final else 'TRAIN (oldest 70%, in-sample)'}",
             "",
             f"Data: {len(rows)} windows, {day(rows[0][0]['open_ts'])} to {day(rows[-1][0]['open_ts'])}. "
             "1 contract per trade at the real Kalshi ask, after fees. At most one trade per window.",
             "",
             "| Strategy | Trades | Win rate | Break-even | Profit | Per trade | Max drawdown | Worst streak | p | Verdict |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for m in results:
        if not m.get("trades"):
            lines.append(f"| {m['name']} | 0 | | | | | | | | {m['verdict']} |")
            continue
        lines.append(f"| {m['name']} | {m['trades']} | {m['win_rate']:.1%} | {m['breakeven']:.1%} | ${m['profit']:+.2f} | "
                     f"{m['per_trade']:+.1f}¢ | ${m['max_drawdown']:.2f} | {m['worst_streak']} | {m['p_value']:.3f} | {m['verdict']} |")
    lines += ["", "## Plain answer", ""]
    if not passed:
        lines.append("**None of these work.** No starter strategy beat its break-even rate by more than luck would explain"
                     + (" on data it had never seen." if final else " even in-sample, where results are flattering."))
    else:
        lines.append(f"{len(passed)} of {len(real)} passed the luck test: " + ", ".join(m["name"] for m in passed) + "."
                     + ("" if final else " This is in-sample, so it is a lead to test on the holdout, not a result."))
    lines += ["", "## The strategies", ""]
    for m in results:
        lines.append(f"- **{m['name']}**: {m.get('idea', '')}  \n  Up: `{m['rule'].get('up')}`  Down: `{m['rule'].get('down')}`  \n  {m.get('plain', '')}")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"\nReport saved: {path}")


def cmd_improve(db, final):
    built = engine.build(db)
    _, train, test = built
    print(f"TRAIN: {len(train)} windows ({day(train[0][0]['open_ts'])} to {day(train[-1][0]['open_ts'])}). "
          f"The holdout ({len(test)} windows) is not used for any choice below.\n")
    # 1) best starter = most profit per trade on TRAIN, among those with 100+ trades
    scored = []
    for st in STARTERS:
        m = engine.metrics(engine.simulate(train, st["up"], st["down"]), len(train))
        scored.append((st, m))
        print(f"   {st['name']:28} {m['trades']:>5} trades  {m.get('per_trade', 0):+6.2f}¢/trade  {m['verdict']}")
    ok = [(st, m) for st, m in scored if m["trades"] >= engine.FEW_TRADES]
    if not ok:
        print("\nNo starter has 100+ training trades; nothing to improve.")
        return
    base, bm = max(ok, key=lambda x: x[1]["per_trade"])
    print(f"\nBest on TRAIN: {base['name']} ({bm['per_trade']:+.2f}¢ per trade). Trying its 27 pre-declared variants...\n")
    pick, tried = engine.improve(train, GRIDS[base["name"]])
    tried.sort(key=lambda v: v["worst"], reverse=True)
    print("   variant (a, b, c)        train trades  ¢/trade   4 periods (¢/trade)              ok?")
    for v in tried[:12]:
        p = v["params"]
        folds = "  ".join(f"{f['per_trade']:+5.1f}" for f in v["folds"])
        tag = "<- chosen" if v is pick else ("" if v["enough"] and v["positive"] >= engine.FOLDS - 1 else "fails")
        print(f"   {p['a']:>4} {p['b']:>5} {p['c']:>4}            {v['train']['trades']:>6}  {v['train'].get('per_trade', 0):+6.2f}   {folds}   {tag}")
    print(f"   ... {len(tried)} variants tried in total (all on TRAIN).")
    if not pick:
        print("\nNo variant made money in at least 3 of the 4 training periods. Nothing robust to test.")
        return
    name = f"{base['name']} (improved {pick['params']['a']}/{pick['params']['b']}/{pick['params']['c']})"
    print(f"\nChosen: {name}\n   up:   {pick['up']}\n   down: {pick['down']}")
    if final:
        m, note = engine.run(db, name, pick["up"], pick["down"], "holdout", built=built)
        show(m, note)
    else:
        print("\nRun again with --final to test it once on the holdout.")


def cmd_runs(db):
    engine.ensure_schema(db)
    for name, mode, ran, js in db.execute("SELECT name, mode, ran_at, metrics FROM research_runs ORDER BY id"):
        m = json.loads(js)
        extra = f"{m['trades']} trades, ${m.get('profit', 0):+.2f}, p={m.get('p_value', 1):.3f}" if m.get("trades") else "no trades"
        print(f"{day(ran)}  {mode:8} {name:40} {extra:40} {m.get('verdict')}")
    print(f"\nStrategies that have used the holdout: {engine.holdout_count(db)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["selftest", "features", "calibrate", "backtest", "starters", "runs", "improve"])
    ap.add_argument("--name")
    ap.add_argument("--up", help="rule for buying UP (YES)")
    ap.add_argument("--down", help="rule for buying DOWN (NO)")
    ap.add_argument("--final", action="store_true", help="run on the holdout (newest 30%%), once per strategy")
    ap.add_argument("--confirm", action="store_true", help="run on data newer than this strategy's holdout test")
    ap.add_argument("--db", default=store.DB_PATH, help="database file (default recorder.db; history.db for the long history)")
    a = ap.parse_args()
    if a.command == "features":
        for k, v in engine.FEATURES.items():
            print(f"  {k:10} {v}")
        return
    if not os.path.exists(a.db):
        sys.exit(f"No database at {a.db}. Start the recorder first.")
    db = store.connect(a.db)
    try:
        if a.command == "selftest":
            n = engine.selftest(db)
            print(f"OK: {n} random decision points give identical features with all future data hidden. No look-ahead.")
        elif a.command == "calibrate":
            cmd_calibrate(db)
        elif a.command == "backtest":
            cmd_backtest(db, a)
        elif a.command == "starters":
            cmd_starters(db, a.final)
        elif a.command == "improve":
            cmd_improve(db, a.final)
        elif a.command == "runs":
            cmd_runs(db)
    except ValueError as e:
        sys.exit(f"Problem: {e}")


if __name__ == "__main__":
    main()

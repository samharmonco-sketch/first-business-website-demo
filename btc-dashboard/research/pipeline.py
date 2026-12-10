#!/usr/bin/env python3
"""Idea pipeline: new strategy ideas get tested the honest way.

  1 WRITE   the idea first: rules, date, why it might work (research/ideas.py, or `add` below). Its rules are
            fingerprinted and frozen; changing them means writing a new idea.
  2 TEST    on TRAINING data only (the oldest 70% of each market, and for BTC also nothing from the period the
            lab's holdout tests used). The newest 30% is never read here.
  3 GATE    the same pre-declared bar for every idea (GATE below): enough trades, profit after fees, unlikely
            to be luck, and profitable in at least 3 of 4 time periods (each market's training time cut into
            quarters), so one lucky week can't carry it.
  4 LOCK    a promising idea is locked (research/locked/IDEA-*.md) and paper-traded live like the two locked
            strategies, with its own verdict at 500 settled paper trades. At most MAX_ACTIVE at a time.
  5 LEARN   every test, lock and verdict is written to the knowledge log (research/FINDINGS.md).

The recorder runs steps 2–5 by itself every hour. By hand:
  python3 research/pipeline.py                       list every idea and where it is in the pipeline
  python3 research/pipeline.py test                  test ideas that haven't been tested yet (training data only)
  python3 research/pipeline.py show late-favorite    one idea in full
  python3 research/pipeline.py add --id my-idea --name "F My idea" --why "..." --up "..." --down "..." --markets 15m
Add --db FILE to use another database (default recorder.db; BTC history comes from history.db when it is longer).
No orders: paper trades only, like everything else here.
"""
import argparse
import hashlib
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import engine          # noqa: E402
import store           # noqa: E402
import knowledge       # noqa: E402
from ideas import SEED  # noqa: E402

# ---------------------------------------------------------------- PRE-DECLARED 2026-12-10, the same for every idea
GATE = dict(min_trades=200, p=0.05, folds=4, folds_positive=3)
MAX_ACTIVE = 5           # at most this many ideas paper-trading at once
FAMILY_ALPHA = 0.05      # paper verdict bar = 0.05 / (number of strategies paper-trading when it was locked)
VERDICT_N = 500
LOCKED_STRATEGIES = 2    # Momentum + the learning model
MIN_TRAIN_WINDOWS = 100  # a market needs this many training windows to be part of a test
BTC = "KXBTC15M"
LOCKED_DIR = os.path.join(HERE, "locked")
HISTORY_DB = os.path.join(os.path.dirname(HERE), "history.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas (
  id TEXT PRIMARY KEY, name TEXT, written TEXT, idea TEXT, why TEXT, up TEXT, down TEXT, markets TEXT,
  fingerprint TEXT, status TEXT, added INTEGER, tested_at INTEGER, result TEXT,
  locked_at INTEGER, alpha REAL, exp TEXT, verdict TEXT
);
"""
STATUS = {"written": "written, waiting for its training test", "rejected": "rejected on training data",
          "promising": "promising, waiting for a paper-trading slot", "locked": "locked, paper-trading live",
          "decided": "paper verdict decided"}


def fingerprint(up, down, markets):
    norm = lambda s: " ".join((s or "").split()).lower()
    return hashlib.sha1(json.dumps([norm(up), norm(down), markets]).encode()).hexdigest()[:12]


def ensure(db):
    db.executescript(SCHEMA)
    for s in SEED:
        db.execute("INSERT OR IGNORE INTO ideas (id, name, written, idea, why, up, down, markets, fingerprint, status, added) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'written', ?)",
                   (s["id"], s["name"], s["written"], s["idea"], s["why"], s["up"], s["down"], json.dumps(s["markets"]),
                    fingerprint(s["up"], s["down"], s["markets"]), int(time.time())))
    db.commit()


def all_ideas(db):
    cols = ["id", "name", "written", "idea", "why", "up", "down", "markets", "fingerprint", "status", "added", "tested_at",
            "result", "locked_at", "alpha", "exp", "verdict"]
    out = []
    for r in db.execute(f"SELECT {', '.join(cols)} FROM ideas ORDER BY written, name"):
        d = dict(zip(cols, r))
        for k in ("markets", "result", "exp", "verdict"):
            d[k] = json.loads(d[k]) if d[k] else None
        out.append(d)
    return out


def series_for(spec):
    """'15m' -> every 15-minute market; '15m-not-btc' -> the same without BTC; or an explicit list."""
    try:
        import markets
        others = [s for s, m in markets.WINDOW_MINUTES.items() if m == 15 and s != BTC]
    except Exception:
        others = []
    if spec == "15m":
        return [BTC] + others
    if spec == "15m-not-btc":
        return others
    return list(spec)


def label(series):
    try:
        import markets
        return markets.LABELS.get(series, series)
    except Exception:
        return series


# ---------------------------------------------------------------- statistics
def cluster_stats(trades):
    """Average profit per trade, and how likely a result this good is by luck. Trades in the SAME time window on
    different coins count as one bet (coins move together), so many coins can't fake a strong result."""
    n = len(trades)
    if not n:
        return dict(n=0, per_trade=0.0, sd=0.0, p=1.0, total=0.0)
    mean = sum(t["pnl"] for t in trades) / n
    groups = {}
    for t in trades:
        g = groups.setdefault(t["t"], [0.0, 0])
        g[0] += t["pnl"]
        g[1] += 1
    se = math.sqrt(sum((s - k * mean) ** 2 for s, k in groups.values())) / n
    z = mean / se if se > 0 else 0.0
    sd = math.sqrt(sum((t["pnl"] - mean) ** 2 for t in trades) / max(n - 1, 1))
    return dict(n=n, per_trade=mean, sd=sd, p=0.5 * math.erfc(z / math.sqrt(2)), total=sum(t["pnl"] for t in trades) / 100,
                bets=len(groups))


# ---------------------------------------------------------------- training data (never the holdout)
class Source:
    """Training rows per market, built once per run. BTC uses history.db when it has more windows."""

    def __init__(self, db, history=HISTORY_DB):
        self.db, self.history, self.cache = db, history, {}

    def _btc_db(self):
        best, n = self.db, self.db.execute("SELECT COUNT(*) FROM windows WHERE result IN ('yes','no')").fetchone()[0]
        if self.history and os.path.exists(self.history):
            h = store.connect(self.history, readonly=True)
            if h.execute("SELECT COUNT(*) FROM windows WHERE result IN ('yes','no')").fetchone()[0] > n:
                best = h
            else:
                h.close()
        return best

    def train(self, series):
        if series in self.cache:
            return self.cache[series]
        try:
            if series == BTC:
                db = self._btc_db()
                _data, train, _test = engine.build(db, latest=True)
                try:     # BTC: also stop before the period the lab's holdout tests already used
                    first = db.execute("SELECT MIN(test_from) FROM research_holdout").fetchone()[0]
                except Exception:
                    first = None
                if first:
                    train = [r for r in train if r[0]["open_ts"] < first]
            else:
                _data, train, _test = engine.build(self.db, series)
        except Exception:
            train = []
        self.cache[series] = train          # the holdout part (_test) is dropped here, never looked at
        return train


def test_idea(src, idea):
    """Run one idea on training data across its markets. Returns the result dict (not saved)."""
    trades, per_market, span = [], [], [None, None]
    for s in series_for(idea["markets"]):
        rows = src.train(s)
        if len(rows) < MIN_TRAIN_WINDOWS:
            continue
        t = engine.simulate(rows, idea["up"], idea["down"])
        lo, size = rows[0][0]["open_ts"], (rows[-1][0]["open_ts"] + 1 - rows[0][0]["open_ts"]) / GATE["folds"]
        for x in t:
            x["series"] = s
            x["fold"] = min(int((x["t"] - lo) / size), GATE["folds"] - 1)   # quarter of THIS market's training time
        trades += t
        st = cluster_stats(t)
        per_market.append(dict(series=s, label=label(s), windows=len(rows), trades=len(t), per_trade=round(st["per_trade"], 2),
                               total=round(st["total"], 2), first=rows[0][0]["open_ts"], last=rows[-1][0]["open_ts"]))
        span[0] = min(span[0] or 10 ** 12, rows[0][0]["open_ts"])
        span[1] = max(span[1] or 0, rows[-1][0]["open_ts"])
    if not per_market:
        return None                                     # not enough data in any of its markets yet
    st = cluster_stats(trades)
    folds = []                                          # each market's training time cut into 4 equal periods
    for i in range(GATE["folds"]):
        part = [x for x in trades if x["fold"] == i]
        folds.append(dict(trades=len(part), per_trade=round(sum(x["pnl"] for x in part) / len(part), 2) if part else None))
    positive = sum(1 for f in folds if f["trades"] and f["per_trade"] > 0)
    wins = sum(x["won"] for x in trades)
    be = sum(x["price"] + x["fee"] for x in trades) / len(trades) / 100 if trades else None
    checks = [("at least %d trades" % GATE["min_trades"], st["n"] >= GATE["min_trades"]),
              ("profit after fees", st["per_trade"] > 0),
              ("p under %.2f (unlikely to be luck)" % GATE["p"], st["p"] < GATE["p"]),
              ("profitable in %d of %d time periods" % (GATE["folds_positive"], GATE["folds"]), positive >= GATE["folds_positive"])]
    ok = all(c[1] for c in checks)
    days = (span[1] - span[0]) / 86400 + 1 / 96 if span[0] is not None else 0
    return dict(trades=st["n"], bets=st.get("bets", 0), per_trade=round(st["per_trade"], 3), sd=round(st["sd"], 2),
                total=round(st["total"], 2), p=round(st["p"], 4), win_rate=round(wins / len(trades), 4) if trades else None,
                breakeven=round(be, 4) if be else None, folds=folds, folds_positive=positive, markets=per_market,
                train_from=span[0], train_to=span[1], days=round(days, 1), per_day=round(st["n"] / days, 1) if days else 0,
                checks=[dict(check=c, passed=bool(v)) for c, v in checks], promising=ok,
                failed=[c for c, v in checks if not v])


def describe_result(idea, r):
    """Plain-English summary for the knowledge log."""
    d = lambda t: time.strftime("%b %d", time.localtime(t))
    head = (f"Training data only ({d(r['train_from'])} – {d(r['train_to'])}, {len(r['markets'])} market"
            f"{'s' if len(r['markets']) != 1 else ''}): {r['trades']} trades, {r['per_trade']:+.2f}¢ per trade "
            f"({'+' if r['total'] >= 0 else '−'}${abs(r['total']):.2f} total), p = {r['p']:.3f}, profitable in {r['folds_positive']} of {GATE['folds']} periods.")
    if r["promising"]:
        verdict = "PROMISING: passed every pre-declared check. Training results flatter every idea, so this only earns it a live paper test."
    else:
        verdict = "REJECTED: failed " + ", ".join(r["failed"]) + "."
    best = sorted([m for m in r["markets"] if m["trades"] >= 20], key=lambda m: -m["per_trade"])
    by = "; ".join(f"{m['label']} {m['trades']} trades {m['per_trade']:+.1f}¢" for m in best[:4])
    worst = "; ".join(f"{m['label']} {m['per_trade']:+.1f}¢" for m in best[max(4, len(best) - 2):])
    return (f"{idea['idea']}\n\n{head} {verdict}"
            + (f"\n\nBy market (best first): {by}" + (f" … worst: {worst}" if worst else "") + "." if by else ""))


# ---------------------------------------------------------------- the pipeline
def run_tests(db, history=HISTORY_DB, ids=None, log=None, out=print):
    """Test every 'written' idea (or the given ids) on training data, then lock promising ones if there's room."""
    ensure(db)
    src = Source(db, history)
    tested = []
    for idea in all_ideas(db):
        if ids and idea["id"] not in ids:
            continue
        if idea["status"] != "written":
            if ids:
                out(f"{idea['id']}: already {STATUS.get(idea['status'], idea['status'])}; an idea is tested once (change it = new idea).")
            continue
        r = test_idea(src, idea)
        if r is None:
            out(f"{idea['id']}: not enough training data in its markets yet (needs {MIN_TRAIN_WINDOWS} windows); will retry.")
            continue
        status = "promising" if r["promising"] else "rejected"
        db.execute("UPDATE ideas SET status = ?, tested_at = ?, result = ? WHERE id = ? AND status = 'written'",
                   (status, int(time.time()), json.dumps(r), idea["id"]))
        db.commit()
        knowledge.record("idea", f"{idea['name']}: {'promising' if r['promising'] else 'rejected'} on training data",
                         describe_result(idea, r), key=f"idea-test:{idea['id']}:{idea['fingerprint']}")
        if log:
            log.info("idea pipeline: %s tested on training data: %s (%d trades, %+.2f¢ per trade, p = %.3f)",
                     idea["name"], status.upper(), r["trades"], r["per_trade"], r["p"])
        tested.append((idea, r))
    lock_promising(db, log)
    return tested


def active_count(db):
    return db.execute("SELECT COUNT(*) FROM ideas WHERE status = 'locked'").fetchone()[0]


def lock_promising(db, log=None):
    """Lock promising ideas (oldest first) while there are free paper-trading slots."""
    for idea in all_ideas(db):
        if idea["status"] != "promising" or active_count(db) >= MAX_ACTIVE:
            continue
        r = idea["result"]
        n_locked_ever = db.execute("SELECT COUNT(*) FROM ideas WHERE locked_at IS NOT NULL").fetchone()[0]
        alpha = FAMILY_ALPHA / (LOCKED_STRATEGIES + n_locked_ever + 1)
        now = int(time.time())
        exp = dict(per_trade=r["per_trade"], sd=r["sd"], per_day=r["per_day"], n=r["trades"],
                   source=f"TRAINING data {time.strftime('%b %d', time.localtime(r['train_from']))} – "
                          f"{time.strftime('%b %d %Y', time.localtime(r['train_to']))} ({r['trades']} trades). Optimistic: "
                          "training results flatter every idea, so expect live to come in lower.")
        db.execute("UPDATE ideas SET status = 'locked', locked_at = ?, alpha = ?, exp = ? WHERE id = ? AND status = 'promising'",
                   (now, alpha, json.dumps(exp), idea["id"]))
        db.commit()
        path = write_lock_file(idea, r, alpha, exp, now)
        knowledge.record("idea", f"{idea['name']}: locked and paper-trading live",
                         f"Passed its training test, so its rules are now frozen in {os.path.relpath(path, os.path.dirname(HERE))}. "
                         f"It paper-trades live (no orders). Verdict at {VERDICT_N} settled paper trades: 'looking real' needs a "
                         f"profit after fees and p under {alpha:.4f} (0.05 split across every strategy paper-trading).",
                         key=f"idea-lock:{idea['id']}")
        if log:
            log.info("idea pipeline: %s LOCKED, paper-trading from now (verdict at %d trades, p < %.4f)", idea["name"], VERDICT_N, alpha)


def write_lock_file(idea, r, alpha, exp, now):
    os.makedirs(LOCKED_DIR, exist_ok=True)
    path = os.path.join(LOCKED_DIR, f"IDEA-{time.strftime('%Y-%m-%d', time.localtime(now))}-{idea['id']}.md")
    mk = ", ".join(label(s) for s in series_for(idea["markets"]))
    txt = f"""# LOCKED idea: {idea['name']}

Locked {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))} by research/pipeline.py. Written {idea['written']}. Fingerprint `{idea['fingerprint']}`.
Nothing below may change. A changed rule is a new idea that starts the pipeline from the beginning.

## The idea
{idea['idea']}

**Why it might work:** {idea['why']}

## Rules (one trade per window per market, at the live ask, plus Kalshi's fee)
- Buy UP (YES) when: `{idea['up']}`
- Buy DOWN (NO) when: `{idea['down']}`
- Markets: {mk}

## Training result (the gate it passed)
{r['trades']} trades, {r['per_trade']:+.2f}¢ per trade, p = {r['p']:.4f}, profitable in {r['folds_positive']} of {GATE['folds']} periods.
Expected live (optimistic, from training): {exp['per_trade']:+.2f}¢ per trade, about {exp['per_day']:.0f} trades a day.

## Verdict (decided once, on the first {VERDICT_N} settled paper trades)
- **looking real**: profit after fees AND p under {alpha:.4f} (trades in the same window on different coins count as one bet)
- **not working**: anything else. It then stops paper-trading and frees its slot.
- **too early**: under {VERDICT_N} settled trades.
No real orders, ever.
"""
    with open(path, "w") as f:
        f.write(txt)
    return path


def add_idea(db, iid, name, idea, why, up, down, markets):
    ensure(db)
    engine.compile_rule(up), engine.compile_rule(down)
    if not up and not down:
        raise ValueError("give --up and/or --down")
    if db.execute("SELECT 1 FROM ideas WHERE id = ?", (iid,)).fetchone():
        raise ValueError(f"an idea called '{iid}' already exists; ideas can't be changed, use a new id")
    fp = fingerprint(up, down, markets)
    old = db.execute("SELECT id FROM ideas WHERE fingerprint = ?", (fp,)).fetchone()
    if old:
        raise ValueError(f"exactly these rules are already idea '{old[0]}'")
    db.execute("INSERT INTO ideas (id, name, written, idea, why, up, down, markets, fingerprint, status, added) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'written', ?)",
               (iid, name, time.strftime("%Y-%m-%d"), idea, why, up, down, json.dumps(markets), fp, int(time.time())))
    db.commit()
    knowledge.record("idea", f"{name}: written down", f"{idea}\n\nWhy: {why}\n\nUp: `{up}` · Down: `{down}` · markets: {markets}",
                     key=f"idea-add:{iid}")


# ---------------------------------------------------------------- live paper trading of locked ideas
_last = {}


def locked_for(db, series):
    try:
        return [i for i in all_ideas(db) if i["status"] == "locked" and series in series_for(i["markets"])]
    except Exception:
        return []


def step_live(db, series, now, ticker, yes_bid, yes_ask, log=None):
    """Called every 5 seconds per market (BTC by the recorder, the rest by markets.py). At the end of each minute:
    the same features the training test used, from the data recorded so far, then a paper trade if a locked
    idea fires (first time in this window). Fill = the live ask now. No orders."""
    D = int(now) // 60 * 60
    if _last.get(series, 0) >= D or now - D > 20 or yes_ask is None:
        return []
    _last[series] = D
    ideas = locked_for(db, series)
    if not ideas:
        return []
    if series == BTC:
        w = db.execute("SELECT open_ts, close_ts, target, ticker FROM windows WHERE open_ts < ? AND close_ts > ?", (D, D)).fetchone()
    else:
        w = db.execute("SELECT open_ts, close_ts, target, ticker FROM mwindows WHERE series = ? AND open_ts < ? AND close_ts > ?",
                       (series, D, D)).fetchone()
    if not w or w[2] is None or w[3] != ticker:
        return []
    open_ts, close_ts, target, _tk = w
    L = (close_ts - open_ts) // 60
    m = (D - open_ts) // 60
    if not 1 <= m <= L - 1:
        return []
    todo = [i for i in ideas if not db.execute("SELECT 1 FROM paper_trades WHERE strategy = ? AND open_ts = ?",
                                               (f"idea:{i['id']}:{series}", open_ts)).fetchone()]
    if not todo:
        return []
    data = engine.Data(db, since=min(D - 35 * 60, open_ts), series=None if series == BTC else series, latest=True)
    f = engine.point(data, dict(open_ts=open_ts, target=target, yes_open=None), m, length=L)
    if not f:
        return []
    out = []
    for i in todo:
        fu, fd = engine.compile_rule(i["up"]), engine.compile_rule(i["down"])
        a, b = (fu(f) if fu else False), (fd(f) if fd else False)
        if a == b:
            continue
        side = "up" if a else "down"
        decision = f["yes_ask"] if a else f["no_ask"]
        fill = yes_ask if a else (100 - yes_bid if yes_bid is not None else None)
        if not (0 < decision < 100) or fill is None or not (0 < fill < 100):
            continue
        feats = {x: round(v, 6 if x in ("btc", "target", "dist", "vol1m", "sd_left") else 3) if isinstance(v, float) else v
                 for x, v in f.items()}
        t = (f"idea:{i['id']}:{series}", open_ts, ticker, m, side, D, decision, int(now), fill, store.fee_cents(fill), json.dumps(feats))
        db.execute("INSERT OR IGNORE INTO paper_trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", t)
        out.append(dict(name=i["name"], series=series, ticker=ticker, minute=m, left=L - m, side=side, fill_ask=fill, decision_ask=decision))
    if out:
        db.commit()
        if log:
            for t in out:
                log.info("PAPER TRADE (no order) [%s]: %s, %d min left, buy %s at %.1f¢ (decision ask %.1f¢)",
                         t["name"], t["ticker"], t["left"], t["side"].upper(), t["fill_ask"], t["decision_ask"])
    return out


# ---------------------------------------------------------------- results + verdicts
def paper_results(db, idea):
    rows = db.execute("SELECT strategy, open_ts, ticker, minute, side, decision_ask, fill_ts, fill_ask, fee FROM paper_trades "
                      "WHERE strategy LIKE ? ORDER BY fill_ts", (f"idea:{idea['id']}:%",)).fetchall()
    res = {}
    tickers = [r[2] for r in rows]
    for i in range(0, len(tickers), 400):
        chunk = tickers[i:i + 400]
        q = ",".join("?" * len(chunk))
        for tbl in ("windows", "mwindows"):
            try:
                res.update(dict(db.execute(f"SELECT ticker, result FROM {tbl} WHERE ticker IN ({q})", chunk).fetchall()))
            except Exception:
                pass
    trades = []
    for strat, o, tk, mi, side, dask, fts, fask, fee in rows:
        r = res.get(tk)
        won = None if r not in ("yes", "no") else (side == "up") == (r == "yes")
        trades.append(dict(t=o, market=label(strat.split(":")[-1]), ticker=tk, minute=mi, side=side, decision_ask=dask,
                           fill_ask=fask, fee=fee, slippage=fask - dask, won=won,
                           pnl=None if won is None else (100 - fask - fee if won else -fask - fee)))
    return trades


def idea_verdict(done, alpha):
    n = len(done)
    if n < VERDICT_N:
        return dict(label="too early", p=None, text=f"{n} of {VERDICT_N} settled paper trades. The verdict is decided at {VERDICT_N}, not before.")
    st = cluster_stats(done[:VERDICT_N])
    money = f"{'+' if st['total'] >= 0 else '−'}${abs(st['total']):.2f} ({st['per_trade']:+.1f}¢ per trade)"
    if st["total"] > 0 and st["p"] < alpha:
        return dict(label="looking real", p=st["p"], text=f"First {VERDICT_N} trades: {money}, p = {st['p']:.4f} (needs under {alpha:.4f}). "
                                                           "Profitable and unlikely to be luck. Still paper only.")
    why = "lost money" if st["total"] <= 0 else f"the profit could be luck (p = {st['p']:.3f}, needs under {alpha:.4f})"
    return dict(label="not working", p=st["p"], text=f"First {VERDICT_N} trades: {money}: {why}.")


def check_verdicts(db, log=None):
    """Freeze verdicts that reached 500 trades, log them, and free slots for promising ideas."""
    for idea in all_ideas(db):
        if idea["status"] != "locked" or idea["verdict"]:
            continue
        done = [t for t in paper_results(db, idea) if t["pnl"] is not None]
        v = idea_verdict(done, idea["alpha"] or FAMILY_ALPHA)
        if v["label"] == "too early":
            continue
        db.execute("UPDATE ideas SET verdict = ?, status = ? WHERE id = ?",
                   (json.dumps(v), "decided" if v["label"] == "not working" else "locked", idea["id"]))
        db.commit()
        exp = idea["exp"] or {}
        knowledge.record("verdict", f"{idea['name']}: {v['label'].upper()}",
                         f"{v['text']} Training had promised {exp.get('per_trade', 0):+.2f}¢ per trade. "
                         + ("It stopped paper-trading; its slot goes to the next promising idea." if v["label"] == "not working"
                            else "It keeps paper-trading. Next step would be a tiny real-money test, which this project does not do."),
                         key=f"verdict:idea:{idea['id']}")
        if log:
            log.info("idea pipeline: VERDICT for %s: %s", idea["name"], v["label"].upper())
    lock_promising(db, log)


def run_due(log=None):
    """Called by the recorder every hour, with its own connection: test new ideas, lock, decide verdicts."""
    db = store.connect()
    try:
        db.executescript(SCHEMA)
        store_paper_schema(db)
        ensure(db)
        run_tests(db, log=log, out=lambda s: None)
        check_verdicts(db, log)
    finally:
        db.close()


def store_paper_schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS paper_trades (strategy TEXT, open_ts INTEGER, ticker TEXT, minute INTEGER, side TEXT, "
               "decision_ts INTEGER, decision_ask REAL, fill_ts INTEGER, fill_ask REAL, fee REAL, features TEXT, PRIMARY KEY (strategy, open_ts))")


# ---------------------------------------------------------------- for the Research Lab page and the weekly report
def payload(db, now=None):
    now = now or int(time.time())
    try:
        ideas = all_ideas(db)
    except Exception:
        ideas = [dict(s, status="written", result=None, exp=None, verdict=None, alpha=None, locked_at=None, tested_at=None,
                      fingerprint=fingerprint(s["up"], s["down"], s["markets"])) for s in SEED]
    out = []
    import paper as _paper
    for i in ideas:
        d = dict(id=i["id"], name=i["name"], written=i["written"], idea=i["idea"], why=i["why"], up=i["up"], down=i["down"],
                 markets=", ".join(label(s) for s in series_for(i["markets"])), status=i["status"],
                 status_text=STATUS.get(i["status"], i["status"]), result=i["result"], tested_at=i["tested_at"])
        if i["status"] in ("locked", "decided"):
            try:
                trades = paper_results(db, i)
            except Exception:
                trades = []
            done = [t for t in trades if t["pnl"] is not None]
            exp = i["exp"] or {}
            n = len(done)
            live = sum(t["pnl"] for t in done)
            v = i["verdict"] or idea_verdict(done, i["alpha"] or FAMILY_ALPHA)
            card = dict(key="idea:" + i["id"], short=i["name"], name=i["name"], note=f"Locked {time.strftime('%b %d', time.localtime(i['locked_at']))}. "
                        f"Markets: {d['markets']}. Verdict bar p < {i['alpha']:.4f}.", rule_text=f"Up: {i['up'] or '—'}  ·  Down: {i['down'] or '—'}",
                        trades=[dict(t=t["t"] * 1000, side=t["side"], minute=t["minute"], fill_ask=t["fill_ask"], fee=t["fee"],
                                     won=t["won"], pnl=t["pnl"], market=t["market"]) for t in trades[-40:]],
                        n_total=len(trades), n_settled=n, n_open=len(trades) - n, live_total=live / 100,
                        live_per_trade=live / n if n else None, win_rate=sum(t["won"] for t in done) / n if n else None,
                        avg_slippage=sum(t["slippage"] for t in trades) / len(trades) if trades else None,
                        exp_per_trade=exp.get("per_trade"), exp_sd=exp.get("sd"), exp_source=exp.get("source"),
                        exp_total=(exp.get("per_trade") or 0) * n / 100, band=2 * (exp.get("sd") or 0) * math.sqrt(n) / 100 if n else 0,
                        verdict=v, svg=_paper.chart(done, exp.get("per_trade"), exp.get("sd")))
            card.update(_paper.check(n, live, exp.get("per_trade") or 0, exp.get("sd") or 1))
            d["paper"] = card
        out.append(d)
    order = {"locked": 0, "decided": 1, "promising": 2, "written": 3, "rejected": 4}
    out.sort(key=lambda d: (order.get(d["status"], 9), d["written"], d["name"]))
    return dict(ideas=out, gate=GATE, max_active=MAX_ACTIVE, verdict_n=VERDICT_N,
                gate_text=f"Training data only. To pass: at least {GATE['min_trades']} trades, profit after fees, p under {GATE['p']}, "
                          f"and profitable in {GATE['folds_positive']} of {GATE['folds']} time periods.")


# ---------------------------------------------------------------- command line
def show(i):
    print(f"\n{i['name']}  [{i['id']}]  written {i['written']}  ·  {STATUS.get(i['status'], i['status'])}")
    print(f"  idea: {i['idea']}")
    print(f"  why:  {i['why']}")
    print(f"  up:   {i['up']}\n  down: {i['down']}\n  markets: {', '.join(label(s) for s in series_for(i['markets']))}")
    r = i["result"]
    if r:
        print(f"  training: {r['trades']} trades ({r['bets']} separate windows), {r['per_trade']:+.2f}¢/trade, "
              f"{'+' if r['total'] >= 0 else '−'}${abs(r['total']):.2f}, "
              f"p = {r['p']:.4f}, win {r['win_rate'] or 0:.1%} vs break-even {r['breakeven'] or 0:.1%}, "
              f"{time.strftime('%b %d', time.localtime(r['train_from']))} – {time.strftime('%b %d', time.localtime(r['train_to']))}")
        print("  periods: " + "  ".join(f"{f['trades']} tr {f['per_trade']:+.1f}¢" if f["trades"] else "0 tr" for f in r["folds"]))
        for c in r["checks"]:
            print(f"    {'✓' if c['passed'] else '✗'} {c['check']}")
        print("  by market: " + "; ".join(f"{m['label']} {m['trades']} tr {m['per_trade']:+.1f}¢" for m in r["markets"]))
    if i["verdict"]:
        print(f"  paper verdict: {i['verdict']['label'].upper()}: {i['verdict']['text']}")


def main():
    ap = argparse.ArgumentParser(description="Idea pipeline: write, test on training data, lock, paper-trade.")
    ap.add_argument("cmd", nargs="?", default="list", choices=["list", "test", "show", "add"])
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--db", default=store.DB_PATH)
    ap.add_argument("--history", default=HISTORY_DB, help="long BTC history (default history.db; 'none' to skip)")
    for k in ("id", "name", "idea", "why", "up", "down"):
        ap.add_argument("--" + k)
    ap.add_argument("--markets", default="15m", help="15m, 15m-not-btc, or a comma list like KXETH15M,KXSOL15M")
    a = ap.parse_args()
    if not os.path.exists(a.db):
        sys.exit(f"No database at {a.db}.")
    store.DB_PATH = a.db                       # the knowledge log lives in the same database
    db = store.connect(a.db)
    store_paper_schema(db)
    ensure(db)
    if a.cmd == "add":
        mk = a.markets if a.markets in ("15m", "15m-not-btc") else a.markets.split(",")
        add_idea(db, a.id, a.name or a.id, a.idea or "", a.why or "", a.up, a.down, mk)
        print(f"Written down: {a.id}. Test it with:  python3 research/pipeline.py test {a.id}")
        return
    if a.cmd == "test":
        print("Testing on TRAINING data only (the newest 30% of each market is never read)…")
        for idea, r in run_tests(db, None if a.history == "none" else a.history, a.ids or None):
            show(dict(idea, status="promising" if r["promising"] else "rejected", result=r, verdict=None))
        check_verdicts(db)
        print(f"\nResults are in the knowledge log: {knowledge.FILE}")
    ideas = all_ideas(db)
    if a.cmd == "show":
        for i in ideas:
            if not a.ids or i["id"] in a.ids:
                show(i)
        return
    if a.cmd == "list":
        print(f"{'idea':<18} {'status':<44} {'training result'}")
        for i in ideas:
            r = i["result"]
            print(f"{i['id']:<18} {STATUS.get(i['status'], i['status']):<44} "
                  + (f"{r['trades']} trades, {r['per_trade']:+.2f}¢/trade, p = {r['p']:.3f}" if r else "—"))
        print(f"\nThe gate: {payload(db)['gate_text']}\nDetails: python3 research/pipeline.py show <idea>")


if __name__ == "__main__":
    main()

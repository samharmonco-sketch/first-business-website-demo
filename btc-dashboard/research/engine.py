"""Research lab engine: decision-point dataset, rules, backtests, calibration, honesty checks.

Everything is built from recorder.db. The unit of data is a DECISION POINT: one window at the end of
one of its minutes (minute 1..14). At a decision point we only use data stamped at or before that
moment, so a rule can never see the future (see `selftest`, which proves it on random points).

Honesty rules built in:
  * Chronological split: the oldest 70% of windows are TRAIN, the newest 30% are the HOLDOUT (test).
  * Calibration and ordinary backtests only ever look at TRAIN.
  * A strategy may be run on the HOLDOUT once. The result is stored in recorder.db and shown again
    on later attempts instead of re-running. Later, it can be CONFIRMED on windows that are newer
    than anything it was tested on.
  * The more strategies have used the holdout, the stricter the bar (p < 0.05 / number tested),
    because if you try 20 ideas, one will look good by luck.
  * Every result is labelled: too few trades, loses money, likely luck, or passes.
"""
import ast
import hashlib
import json
import math
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import store  # noqa: E402  (shared with the recorder: DB_PATH, fee_cents, FEE_RATE)

TRAIN_SHARE = 0.70
MIN_TRADES = 30          # below this a result means nothing
FEW_TRADES = 100         # below this, even a "pass" is weak evidence
ALPHA = 0.05
VOL_MINUTES = 30         # volatility = std of 1-minute BTC moves over the last 30 minutes

RESEARCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS research_runs (        -- every backtest that was run (train, holdout, confirm)
  id INTEGER PRIMARY KEY AUTOINCREMENT, ran_at INTEGER, key TEXT, name TEXT, mode TEXT,
  rule TEXT, data_from INTEGER, data_to INTEGER, n_windows INTEGER, metrics TEXT
);
CREATE TABLE IF NOT EXISTS research_holdout (     -- one holdout look per strategy
  key TEXT PRIMARY KEY, name TEXT, rule TEXT, tested_at INTEGER, test_from INTEGER, test_to INTEGER, run_id INTEGER
);
"""

FEATURES = {
    "minute":    "minutes since the window opened (1-14)",
    "mins_left": "minutes left until the window closes (14-1)",
    "hour":      "hour of the day, Eastern time (0-23)",
    "btc":       "BTC stand-in price now ($, median of Coinbase/Bitstamp/Kraken)",
    "target":    "Kalshi's price to beat ($)",
    "dist":      "btc - target ($): positive = currently Up",
    "mom1":      "BTC change over the last 1 minute ($)",
    "mom5":      "BTC change over the last 5 minutes ($)",
    "mom10":     "BTC change over the last 10 minutes ($)",
    "vol1m":     "typical 1-minute BTC move over the last 30 minutes ($, standard deviation)",
    "sd_left":   "typical BTC move over the time left ($) = vol1m x sqrt(mins_left)",
    "z":         "dist / sd_left: how many typical moves BTC is above (+) or below (-) the target",
    "mom5_z":    "mom5 / (vol1m x sqrt(5)): the last 5 minutes' move in typical moves",
    "fair_up":   "simple model's chance of Up (cents) = normal CDF of z x 100",
    "fair_down": "100 - fair_up",
    "yes_bid":   "Kalshi YES bid now (cents)",
    "yes_ask":   "Kalshi YES ask now (cents) - what buying Up costs",
    "no_bid":    "100 - yes_ask",
    "no_ask":    "100 - yes_bid - what buying Down costs",
    "yes_mid":   "(yes_bid + yes_ask) / 2",
    "spread":    "yes_ask - yes_bid (cents)",
    "yes_open":  "YES ask one minute after the window opened (cents)",
}


def norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


# ---------------------------------------------------------------- data
class Data:
    """Everything needed to build decision points, loaded once from recorder.db."""

    def __init__(self, db, since=None, series=None, latest=False):
        """since (unix seconds): load only data from then on - used by live paper trading every minute.
        series: another recorded market (markets.py), e.g. 'KXETH15M' or 'KXBTCD' (hourly). None = BTC 15-minute,
        exactly as before (the locked strategies use that path, unchanged).
        latest: where 5-second samples fill a BTC minute, use the LATEST sample of its last 10 seconds instead of
        the first (the locked strategies keep the first; new pipeline ideas use the latest, like other markets)."""
        lo = int(since or 0)
        self.series = series if series not in (None, "KXBTC15M") else None
        self.length = 15
        if self.series:
            self.vol_rel = 2e-5     # volatility floor relative to price (BTC's $1 floor is ~0.002% of its price)
            self._load_market(db, lo, self.series)
            return
        self.windows = [dict(open_ts=o, close_ts=c, target=t, up=(r == "yes"), settle=s, yes_open=y, ticker=tk)
                        for o, c, t, r, s, y, tk in db.execute(
                            "SELECT open_ts, close_ts, target, result, settle_value, yes_open, ticker FROM windows "
                            "WHERE result IN ('yes','no') AND target IS NOT NULL AND close_ts >= ? ORDER BY open_ts", (lo,))]
        # BTC price at the END of each minute: median of the exchanges' 1-minute closes (candle ts = minute start)
        per = {}
        for ts, c in db.execute("SELECT ts, c FROM candles1m WHERE ts >= ?", (lo,)):
            per.setdefault(ts + 60, []).append(c)
        self.btc = {t: statistics.median(v) for t, v in per.items()}
        # 5-second samples (newer data): fill minutes the candles miss
        fill = {}
        for ts, p in db.execute("SELECT ts, standin FROM samples WHERE standin IS NOT NULL AND ts % 60 >= 50 AND ts >= ?"
                                + (" ORDER BY ts" if latest else ""), (lo,)):
            end = (ts // 60 + 1) * 60
            if end - ts <= 10 and (latest or end not in fill):
                fill[end] = p
        for end, p in fill.items():
            self.btc.setdefault(end, p)
        self.kalshi = {}
        for o, ts, b, a in db.execute("SELECT open_ts, ts, yes_bid, yes_ask FROM kalshi1m WHERE open_ts >= ? AND ts >= ?", (lo - 900, lo)):
            self.kalshi[(o, ts)] = (b, a)
        fill_k = {}
        # 5-second samples carry Kalshi's live book too: use them where the minute history is missing
        for ts, b, a, left in db.execute("SELECT ts, yes_bid, yes_ask, secs_left FROM samples "
                                         "WHERE yes_ask IS NOT NULL AND ts % 60 >= 50 AND secs_left IS NOT NULL AND ts >= ?"
                                         + (" ORDER BY ts" if latest else ""), (lo,)):
            end = (ts // 60 + 1) * 60
            o = int(round((ts + left) / 60)) * 60 - 900
            if latest or (o, end) not in fill_k:
                fill_k[(o, end)] = (b, a)
        for k, v in fill_k.items():
            self.kalshi.setdefault(k, v)


    def _load_market(self, db, lo, series):
        """Same structure for another market: windows from mwindows, the coin's price from mcandles1m (median of
        exchanges, keyed at minute END) filled by the 5-second spot price, Kalshi's book from mkalshi1m filled by
        the 5-second samples. Where samples fill a minute, the LATEST sample of its last 10 seconds is used."""
        try:
            import markets
            coin = markets.MARKETS[series][0] if series in markets.MARKETS else "BTC"
            self.length = markets.WINDOW_MINUTES.get(series, 15)
        except Exception:
            coin = series.replace("KX", "").replace("15M", "")
        self.windows = [dict(open_ts=o, close_ts=c, target=t, up=(r == "yes"), settle=sv, yes_open=y, ticker=tk)
                        for o, c, t, r, sv, y, tk in db.execute(
                            "SELECT open_ts, close_ts, target, result, settle_value, yes_open, ticker FROM mwindows "
                            "WHERE series = ? AND result IN ('yes','no') AND target IS NOT NULL AND close_ts >= ? ORDER BY open_ts",
                            (series, lo))]
        per = {}
        if coin == "BTC":          # hourly BTC uses the BTC tables
            q = db.execute("SELECT ts, c FROM candles1m WHERE ts >= ?", (lo,))
        else:
            q = db.execute("SELECT ts, c FROM mcandles1m WHERE coin = ? AND ts >= ?", (coin, lo))
        for ts, c in q:
            per.setdefault(ts + 60, []).append(c)
        self.btc = {t: statistics.median(v) for t, v in per.items()}
        latest = {}
        for ts, p in db.execute("SELECT ts, spot FROM msamples WHERE series = ? AND spot IS NOT NULL AND ts % 60 >= 50 AND ts >= ? "
                                "ORDER BY ts", (series, lo)):
            latest[(ts // 60 + 1) * 60] = p
        for end, p in latest.items():
            self.btc.setdefault(end, p)
        self.kalshi = {}
        for o, ts, b, a in db.execute("SELECT open_ts, ts, yes_bid, yes_ask FROM mkalshi1m WHERE series = ? AND open_ts >= ? AND ts >= ?",
                                      (series, lo - 3600, lo)):
            self.kalshi[(o, ts)] = (b, a)
        L = self.length * 60
        latest = {}
        for ts, b, a, left in db.execute("SELECT ts, yes_bid, yes_ask, secs_left FROM msamples WHERE series = ? AND yes_ask IS NOT NULL "
                                         "AND ts % 60 >= 50 AND secs_left IS NOT NULL AND ts >= ? ORDER BY ts", (series, lo)):
            latest[(int(round((ts + left) / 60)) * 60 - L, (ts // 60 + 1) * 60)] = (b, a)
        for k, v in latest.items():
            self.kalshi.setdefault(k, v)

def point(data, w, m, price=None, book=None, length=15):
    """Features for window w at the end of minute m. `price(t)` and `book(t)` are the ONLY ways to read
    data, and they are always called with t <= decision time (selftest checks this by hiding the future)."""
    D = w["open_ts"] + 60 * m
    price = price or (lambda t: data.btc.get(t))
    book = book or (lambda t: data.kalshi.get((w["open_ts"], t)))
    p = price(D)
    q = book(D)
    if p is None or q is None or q[0] is None or q[1] is None:
        return None
    hist = [price(D - 60 * k) for k in range(VOL_MINUTES + 1)]
    moves = [hist[k] - hist[k + 1] for k in range(VOL_MINUTES) if hist[k] is not None and hist[k + 1] is not None]
    if len(moves) < 10:
        return None
    vol = max(statistics.pstdev(moves), p * data.vol_rel if getattr(data, "vol_rel", None) else 1.0)   # BTC: $1 floor
    left = length - m
    dist = p - w["target"]
    sd_left = vol * math.sqrt(left)
    z = dist / sd_left
    mom = lambda k: (p - hist[k]) if hist[k] is not None else 0.0
    yb, ya = q
    fair = 100 * norm_cdf(z)
    hour = int(time.strftime("%H", time.gmtime(D - 5 * 3600)))   # Eastern standard time; close enough for a feature
    return dict(minute=m, mins_left=left, hour=hour, btc=p, target=w["target"], dist=dist,
                mom1=mom(1), mom5=mom(5), mom10=mom(10), vol1m=vol, sd_left=sd_left, z=z,
                mom5_z=mom(5) / (vol * math.sqrt(5)), fair_up=fair, fair_down=100 - fair,
                yes_bid=yb, yes_ask=ya, no_bid=100 - ya, no_ask=100 - yb, yes_mid=(yb + ya) / 2, spread=ya - yb,
                yes_open=(book(w["open_ts"] + 60) or (None, None))[1] or (yb + ya) / 2)   # stamped open+60s <= D


def build(db, series=None, latest=False):
    """All decision points, grouped by window, oldest first, plus the train/holdout split."""
    data = Data(db, series=series, latest=latest)
    rows = []
    L = data.length
    for w in data.windows:
        pts = [point(data, w, m, length=L) if L != 15 else point(data, w, m) for m in range(1, L)]
        pts = [x for x in pts if x]
        if pts:
            rows.append((w, pts))
    cut = int(len(rows) * TRAIN_SHARE)
    return data, rows[:cut], rows[cut:]


def selftest(db, samples=400, seed=1):
    """Proves no rule can see the future: recompute random decision points with every price and book entry
    stamped after the decision time hidden. The features must come out identical."""
    import random
    rnd = random.Random(seed)
    data = Data(db)
    checked = 0
    for _ in range(samples):
        w = rnd.choice(data.windows)
        m = rnd.randint(1, 14)
        D = w["open_ts"] + 60 * m
        full = point(data, w, m)
        blind = point(data, w, m,
                      price=lambda t: data.btc.get(t) if t <= D else None,
                      book=lambda t: data.kalshi.get((w["open_ts"], t)) if t <= D else None)
        if full != blind:
            raise AssertionError(f"look-ahead found at window {w['open_ts']} minute {m}")
        checked += full is not None
    return checked


# ---------------------------------------------------------------- rules
ALLOWED = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd, ast.Compare,
           ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div,
           ast.Name, ast.Load, ast.Constant, ast.Call)


def compile_rule(text):
    """A rule is a simple condition, e.g.  dist >= 50 and mins_left < 5 and yes_ask < 80
    Only feature names, numbers, comparisons, and/or/not, + - * / and abs/min/max are allowed."""
    if not text:
        return None
    text = text.replace(" AND ", " and ").replace(" OR ", " or ").replace("$", "")
    tree = ast.parse(text, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED):
            raise ValueError(f"not allowed in a rule: {type(node).__name__}")
        if isinstance(node, ast.Name) and node.id not in FEATURES and node.id not in ("abs", "min", "max"):
            raise ValueError(f"unknown name '{node.id}'. Known: {', '.join(FEATURES)}")
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in ("abs", "min", "max")):
            raise ValueError("only abs(), min() and max() can be called")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise ValueError("only numbers are allowed")
    code = compile(tree, "<rule>", "eval")
    return lambda f: bool(eval(code, {"__builtins__": {}, "abs": abs, "min": min, "max": max}, f))


def strategy_key(up, down):
    norm = lambda s: " ".join((s or "").split()).lower()
    return hashlib.sha1(f"up:{norm(up)}|down:{norm(down)}".encode()).hexdigest()[:12]


# ---------------------------------------------------------------- backtest
def simulate(rows, up=None, down=None):
    """At most ONE trade per window (the first minute the rule fires with something to buy), so trades
    are independent. Buys 1 contract at the real ask: Up = YES ask, Down = NO ask (100 - YES bid)."""
    fu, fd = compile_rule(up), compile_rule(down)
    trades = []
    for w, pts in rows:
        for f in pts:
            a, b = fu(f) if fu else False, fd(f) if fd else False
            if a == b:                       # neither fires, or both (ambiguous): no trade at this minute
                continue
            side = "up" if a else "down"
            price = f["yes_ask"] if a else f["no_ask"]
            if not (0 < price < 100):        # nobody selling that side right now
                continue
            fee = store.fee_cents(price)
            won = w["up"] if a else not w["up"]
            trades.append(dict(t=w["open_ts"], minute=f["minute"], side=side, price=price, fee=fee, won=won,
                               pnl=(100 - price - fee) if won else (-price - fee)))
            break
    return trades


def wilson(k, n, zc=1.96):
    if not n:
        return (0.0, 1.0)
    p = k / n
    d = 1 + zc * zc / n
    c = (p + zc * zc / (2 * n)) / d
    h = zc * math.sqrt(p * (1 - p) / n + zc * zc / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def metrics(trades, n_windows, alpha=ALPHA):
    n = len(trades)
    out = dict(trades=n, windows=n_windows, alpha=alpha)
    if not n:
        out.update(verdict="NO TRADES", plain="The rule never fired.")
        return out
    wins = sum(t["won"] for t in trades)
    pnls = [t["pnl"] for t in trades]
    run = peak = dd = 0.0
    streak = worst = 0
    for x in pnls:
        run += x
        peak = max(peak, run)
        dd = max(dd, peak - run)
        streak = streak + 1 if x < 0 else 0
        worst = max(worst, streak)
    mean = sum(pnls) / n
    sd = statistics.stdev(pnls) if n > 1 else 0.0
    tstat = mean / (sd / math.sqrt(n)) if sd > 0 else 0.0
    p = 0.5 * math.erfc(tstat / math.sqrt(2))         # one-sided: chance of a mean this good with no real edge
    lo, hi = wilson(wins, n)
    be = sum(t["price"] + t["fee"] for t in trades) / n / 100
    out.update(wins=wins, win_rate=wins / n, win_ci=[lo, hi], breakeven=be, profit=sum(pnls) / 100,
               per_trade=mean, sd=sd, max_drawdown=dd / 100, worst_streak=worst, p_value=p,
               avg_price=sum(t["price"] for t in trades) / n,
               up_trades=sum(t["side"] == "up" for t in trades))
    if n < MIN_TRADES:
        out.update(verdict="TOO FEW TRADES", plain=f"Only {n} trades. That tells you nothing either way.")
    elif mean <= 0:
        out.update(verdict="LOSES MONEY", plain=f"Wins {wins / n:.1%} but needs {be:.1%} to break even after fees.")
    elif p >= alpha:
        out.update(verdict="LIKELY LUCK", plain=f"Profitable here, but a result this good happens by chance "
                                                f"{p:.0%} of the time (needs under {alpha:.1%}).")
    elif n < FEW_TRADES:
        out.update(verdict="PROMISING, FEW TRADES", plain=f"Passes the luck test (p={p:.3f}) but on only {n} trades.")
    else:
        out.update(verdict="PASSES", plain=f"Passes the luck test (p={p:.4f}, needed under {alpha:.4f}) on {n} trades.")
    return out


def ensure_schema(db):
    db.executescript(RESEARCH_SCHEMA)


def holdout_count(db):
    try:
        return db.execute("SELECT COUNT(*) FROM research_holdout").fetchone()[0]
    except Exception:
        return 0


def run(db, name, up=None, down=None, mode="train", built=None):
    """mode: 'train' (oldest 70%), 'holdout' (newest 30%, once per strategy), 'confirm' (only windows
    newer than the strategy's holdout test). Returns (metrics, note)."""
    ensure_schema(db)
    compile_rule(up), compile_rule(down)              # validate before touching anything
    if not up and not down:
        raise ValueError("give at least one rule: --up and/or --down")
    key = strategy_key(up, down)
    data, train, test = built or build(db)
    rule = json.dumps({"up": up, "down": down})
    note = ""
    alpha = ALPHA
    if mode == "train":
        rows = train
        note = "TRAIN (in-sample): results here are optimistic. Only the holdout test counts."
    elif mode == "holdout":
        old = db.execute("SELECT run_id, tested_at FROM research_holdout WHERE key = ?", (key,)).fetchone()
        if old:
            m = json.loads(db.execute("SELECT metrics FROM research_runs WHERE id = ?", (old[0],)).fetchone()[0])
            return m, (f"Already tested on the holdout on {time.strftime('%Y-%m-%d %H:%M', time.localtime(old[1]))}. "
                       "Showing that result; the holdout can't be re-run (that would let you tune to it). "
                       "Use --confirm later to test it on newer data.")
        rows = test
        alpha = ALPHA / (holdout_count(db) + 1)
        note = f"HOLDOUT (newest {1 - TRAIN_SHARE:.0%}, first and only look). Bar: p < {alpha:.4f}."
    elif mode == "confirm":
        old = db.execute("SELECT test_to FROM research_holdout WHERE key = ?", (key,)).fetchone()
        if not old:
            raise ValueError("run --final (the holdout) first; --confirm tests on data that arrived after it")
        rows = [r for r in train + test if r[0]["open_ts"] > old[0]]
        note = f"CONFIRM: only windows newer than its holdout test ({len(rows)} windows)."
    else:
        raise ValueError(mode)
    m = metrics(simulate(rows, up, down), len(rows), alpha)
    m.update(mode=mode, name=name, rule={"up": up, "down": down},
             data_from=rows[0][0]["open_ts"] if rows else None, data_to=rows[-1][0]["open_ts"] if rows else None)
    cur = db.execute("INSERT INTO research_runs (ran_at, key, name, mode, rule, data_from, data_to, n_windows, metrics) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (int(time.time()), key, name, mode, rule, m["data_from"], m["data_to"], len(rows), json.dumps(m)))
    if mode == "holdout":
        db.execute("INSERT INTO research_holdout VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (key, name, rule, int(time.time()), m["data_from"], m["data_to"], cur.lastrowid))
    db.commit()
    log_run(m, mode, len(rows), cur.lastrowid)
    return m, note


def log_run(m, mode, n_windows, run_id):
    """Write the result to the knowledge log (research/FINDINGS.md). Never breaks a backtest."""
    try:
        import knowledge
    except Exception:
        try:
            from research import knowledge
        except Exception:
            return
    d = lambda t: time.strftime("%b %d", time.localtime(t)) if t else "—"
    r = m.get("rule") or {}
    what = {"train": "training data (in-sample, flattering)", "holdout": "the HOLDOUT (first and only look)",
            "confirm": "newer data (confirmation)"}.get(mode, mode)
    body = (f"Tested on {what}: {n_windows} windows, {d(m.get('data_from'))} – {d(m.get('data_to'))}. "
            + (f"{m['trades']} trades, win rate {m['win_rate']:.1%} vs break-even {m['breakeven']:.1%}, "
               f"{m['per_trade']:+.2f}¢ per trade (${m['profit']:+.2f}), p = {m['p_value']:.3f}. " if m.get("trades") else "")
            + f"Verdict: {m['verdict']}. {m.get('plain', '')}"
            + (f"\n\nUp: `{r['up']}`" if r.get("up") else "") + (f"\n\nDown: `{r['down']}`" if r.get("down") else ""))
    knowledge.record("backtest", f"{m.get('name', 'unnamed')} [{mode}]: {m['verdict']}", body,
                     key=f"run:{m.get('name')}:{mode}:{strategy_key(r.get('up'), r.get('down'))}:{m.get('data_to')}")


# ---------------------------------------------------------------- calibration
TIME_BUCKETS = [("14-11 min left", 11, 14), ("10-6 min left", 6, 10), ("5-3 min left", 3, 5), ("2-1 min left", 1, 2)]


TIME_BUCKETS_HOURLY = [("59-41 min left", 41, 59), ("40-21 min left", 21, 40), ("20-6 min left", 6, 20), ("5-1 min left", 1, 5)]


def calibration(rows, buckets=None):
    """How often Up actually won, by Kalshi YES price (mid, 10-cent buckets) and time left.
    One observation per window per time bucket (the first minute in it), so a window isn't counted 5 times."""
    out = []
    for label, lo_m, hi_m in (buckets or TIME_BUCKETS):
        cells = [dict(lo=10 * i, hi=10 * i + 10, n=0, up=0, price_sum=0.0) for i in range(10)]
        for w, pts in rows:
            f = next((f for f in pts if lo_m <= f["mins_left"] <= hi_m), None)
            if not f:
                continue
            c = cells[min(9, int(f["yes_mid"] // 10))]
            c["n"] += 1
            c["up"] += w["up"]
            c["price_sum"] += f["yes_mid"]
        for c in cells:
            if c["n"]:
                c["rate"] = c["up"] / c["n"]
                c["ci"] = list(wilson(c["up"], c["n"]))
                c["avg_price"] = c.pop("price_sum") / c["n"]
                # market price outside the 95% range of what actually happened = possible mispricing
                c["flag"] = ("too few" if c["n"] < MIN_TRADES else
                             "Up wins MORE than price says" if c["ci"][0] * 100 > c["avg_price"] else
                             "Up wins LESS than price says" if c["ci"][1] * 100 < c["avg_price"] else "")
            else:
                c.pop("price_sum")
        out.append(dict(label=label, cells=cells))
    return out


def chance_flags(cal):
    """How many cells would be flagged by luck alone (5% of the cells with enough windows)."""
    n = sum(1 for b in cal for c in b["cells"] if c["n"] >= MIN_TRADES)
    return n, sum(1 for b in cal for c in b["cells"] if c.get("flag", "").startswith("Up wins")), round(n * 0.05, 1)


def market_rows(db, series):
    """Calibration rows for another 15-minute market (markets.py): Kalshi's YES bid/ask at the end of each
    minute, from its 1-minute history plus the 5-second samples. Only the price is needed for calibration."""
    book = {}
    for o, ts, b, a in db.execute("SELECT open_ts, ts, yes_bid, yes_ask FROM mkalshi1m WHERE series = ?", (series,)):
        book[(o, ts)] = (b, a)
    try:
        import markets
        span = markets.WINDOW_MINUTES.get(series, 15) * 60
    except Exception:
        span = 900
    for ts, b, a, left in db.execute("SELECT ts, yes_bid, yes_ask, secs_left FROM msamples WHERE series = ? AND "
                                     "yes_ask IS NOT NULL AND ts % 60 >= 50 AND secs_left IS NOT NULL", (series,)):
        end = (ts // 60 + 1) * 60
        book.setdefault((int(round((ts + left) / 60)) * 60 - span, end), (b, a))
    rows = []
    for o, c, r in db.execute("SELECT open_ts, close_ts, result FROM mwindows WHERE series = ? AND result IN ('yes','no') "
                              "ORDER BY open_ts", (series,)):
        pts = []
        L = (c - o) // 60
        for m in range(1, L):
            q = book.get((o, o + 60 * m))
            if q and q[0] is not None and q[1] is not None:
                pts.append(dict(minute=m, mins_left=L - m, yes_bid=q[0], yes_ask=q[1], yes_mid=(q[0] + q[1]) / 2))
        if pts:
            rows.append((dict(open_ts=o, close_ts=c, up=(r == "yes")), pts))
    return rows


def markets_list(db):
    """Markets available for calibration: BTC plus the others markets.py records, with window counts."""
    out = [dict(series="KXBTC15M", label="BTC", windows=db.execute(
        "SELECT COUNT(*) FROM windows WHERE result IN ('yes','no')").fetchone()[0])]
    try:
        import markets
        labels = markets.LABELS
    except Exception:
        labels = {}
    try:
        for srs, n in db.execute("SELECT series, COUNT(*) FROM mwindows WHERE result IN ('yes','no') GROUP BY series "
                                 "ORDER BY series != 'KXBTCD', series"):        # BTC hourly right after BTC
            out.append(dict(series=srs, label=labels.get(srs, srs), windows=n))
    except Exception:
        pass   # older database without the multi-market tables
    return out


def calibration_payload(db, market=None):
    if market and market != "KXBTC15M":
        rows = market_rows(db, market)
        cut = int(len(rows) * TRAIN_SHARE)
        train, test = rows[:cut], rows[cut:]
    else:
        data, train, test = build(db)
    hourly = bool(market and train and train[0][0]["close_ts"] - train[0][0]["open_ts"] > 900)
    cal = calibration(train, TIME_BUCKETS_HOURLY if hourly else None)
    cells, flagged, by_chance = chance_flags(cal)
    return dict(market=market or "KXBTC15M", markets=markets_list(db),
                buckets=cal, svg=calibration_svg(cal), cells=cells, flagged=flagged, by_chance=by_chance, train_windows=len(train), holdout_windows=len(test),
                train_from=train[0][0]["open_ts"] if train else None, train_to=train[-1][0]["open_ts"] if train else None)


def calibration_svg(cal, w=1000, h=280):
    """Four small reliability charts (one per time-left bucket). Dot = how often Up won, bar = 95% range,
    diagonal = what the price says. Dots above the diagonal: Up was underpriced."""
    pw, gap, top, bot, left = (w - 60) / 4, 20, 34, 40, 34
    ph = h - top - bot
    cols = ["#4fe0c0", "#5a8cff", "#ffb627", "#ff4d5e"]
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="ui-monospace,Menlo,monospace" font-size="11">',
         f'<rect width="{w}" height="{h}" fill="#11161a"/>']
    for i, b in enumerate(cal):
        x0 = left + i * (pw + gap - 5)
        X = lambda v: x0 + v / 100 * (pw - 30)
        Y = lambda v: top + ph - v / 100 * ph
        s.append(f'<text x="{x0}" y="18" fill="#d3dde1" font-weight="bold">{b["label"].upper()}</text>')
        s.append(f'<rect x="{X(0)}" y="{Y(100)}" width="{X(100) - X(0)}" height="{ph}" fill="none" stroke="#2a353c"/>')
        for g in (25, 50, 75):
            s.append(f'<line x1="{X(g)}" y1="{Y(0)}" x2="{X(g)}" y2="{Y(100)}" stroke="#1f282e"/>'
                     f'<line x1="{X(0)}" y1="{Y(g)}" x2="{X(100)}" y2="{Y(g)}" stroke="#1f282e"/>')
        s.append(f'<line x1="{X(0)}" y1="{Y(0)}" x2="{X(100)}" y2="{Y(100)}" stroke="#6b7a83" stroke-dasharray="4 3"/>')
        for v in (0, 50, 100):
            s.append(f'<text x="{X(v)}" y="{Y(0) + 14}" fill="#6b7a83" text-anchor="middle" font-size="10">{v}¢</text>')
            if i == 0:
                s.append(f'<text x="{X(0) - 5}" y="{Y(v) + 4}" fill="#6b7a83" text-anchor="end" font-size="10">{v}%</text>')
        for c in b["cells"]:
            if not c["n"]:
                continue
            cx, few = X(c["avg_price"]), c["n"] < MIN_TRADES
            col = "#55626a" if few else cols[i]
            s.append(f'<line x1="{cx}" y1="{Y(c["ci"][0] * 100)}" x2="{cx}" y2="{Y(c["ci"][1] * 100)}" stroke="{col}" stroke-width="2" opacity=".55"/>')
            r = 2.5 + min(5.0, math.sqrt(c["n"]) / 3)
            ring = ' stroke="#fff" stroke-width="1.5"' if c["flag"] and not few else ""
            s.append(f'<circle cx="{cx}" cy="{Y(c["rate"] * 100)}" r="{r:.1f}" fill="{col}"{ring}>'
                     f'<title>{b["label"]}, YES {c["lo"]}-{c["hi"]}¢: Up won {c["up"]} of {c["n"]} ({c["rate"]:.0%}, '
                     f'95% range {c["ci"][0]:.0%}-{c["ci"][1]:.0%}) vs price {c["avg_price"]:.0f}¢ {c["flag"]}</title></circle>')
    s.append(f'<text x="{left}" y="{h - 8}" fill="#8796a0" font-size="10">x = YES price (mid) · y = how often Up won · bar = 95% range · '
             f'dashed = price exactly right · white ring = price outside range · grey = under {MIN_TRADES} windows</text>')
    s.append("</svg>")
    return "".join(s)


def latest_runs(db):
    """Latest result per strategy and mode, for the dashboard."""
    try:
        rows = db.execute("SELECT r.name, r.mode, r.ran_at, r.metrics FROM research_runs r JOIN "
                          "(SELECT key, mode, MAX(id) id FROM research_runs GROUP BY key, mode) x ON x.id = r.id "
                          "ORDER BY r.name, r.mode").fetchall()
    except Exception:
        return dict(runs=[], holdout_used=0)
    return dict(runs=[{**json.loads(js), "name": n, "mode": m, "ran_at": t} for n, m, t, js in rows],
                holdout_used=holdout_count(db))


# ---------------------------------------------------------------- improving without overfitting
FOLDS = 4


def walk_forward(train, up, down, folds=FOLDS):
    """Per-period results on TRAIN, split by time into `folds` equal periods."""
    size = len(train) // folds
    out = []
    for i in range(folds):
        part = train[i * size:(i + 1) * size if i < folds - 1 else len(train)]
        t = simulate(part, up, down)
        out.append(dict(trades=len(t), per_trade=(sum(x["pnl"] for x in t) / len(t)) if t else 0.0))
    return out


def improve(train, grid, min_trades_per_fold=40):
    """Try every variant of the grid on TRAIN only and pick a robust one:
    profitable in at least 3 of 4 periods, then the best WORST period (not the best total)."""
    import itertools
    tried = []
    for a, b, c in itertools.product(grid["a"], grid["b"], grid["c"]):
        up, down = grid["up"].format(a=a, b=b, c=c), grid["down"].format(a=a, b=b, c=c)
        wf = walk_forward(train, up, down)
        allm = metrics(simulate(train, up, down), len(train))
        ok = [f for f in wf if f["trades"] >= min_trades_per_fold]
        tried.append(dict(params=dict(a=a, b=b, c=c), up=up, down=down, folds=wf, train=allm,
                          enough=len(ok) == len(wf), positive=sum(f["per_trade"] > 0 for f in wf),
                          worst=min(f["per_trade"] for f in wf)))
    eligible = [v for v in tried if v["enough"] and v["positive"] >= FOLDS - 1]
    pick = max(eligible, key=lambda v: v["worst"]) if eligible else None
    return pick, tried

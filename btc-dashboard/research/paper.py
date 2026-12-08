"""Live paper trading: logs every trade a strategy WOULD make, in real time, at the live ask. No orders.

Runs inside the recorder (every 5 seconds it gets the newest sample). At the end of each minute of the
current window it builds exactly the same features the backtest uses (engine.point) from the data
recorded so far, checks the strategy's rule, and if it fires (first time in this window) logs a paper trade.

Prices:
  decision_ask = the ask at the end of the minute, as the backtest would see it
  fill_ask     = the live ask a few seconds later, when you could really have clicked. Profit uses THIS one,
                 so any slippage against the backtest shows up instead of being hidden.

Expected P&L = the strategy's backtest on data it was never tuned on (the newest 30%, the holdout), frozen
when paper trading starts. The alert fires when live results fall clearly below it (see check()).
"""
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
from strategies import PAPER   # noqa: E402

MIN_FOR_ALERT = 30     # below this many settled paper trades, live results can't be judged
ALERT_Z = -2.0         # "clearly below": live average more than 2 standard errors under the backtest

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_trades (
  strategy TEXT, open_ts INTEGER, ticker TEXT, minute INTEGER, side TEXT,
  decision_ts INTEGER, decision_ask REAL, fill_ts INTEGER, fill_ask REAL, fee REAL, features TEXT,
  PRIMARY KEY (strategy, open_ts)
);
CREATE TABLE IF NOT EXISTS paper_meta (
  strategy TEXT PRIMARY KEY, name TEXT, rule TEXT, started INTEGER,
  exp_per_trade REAL, exp_sd REAL, exp_trades_per_day REAL, exp_n INTEGER, exp_source TEXT, alerted INTEGER
);
"""

_state = {"last_D": 0, "rules": None}


def key():
    return engine.strategy_key(PAPER["up"], PAPER["down"])


def ensure(db):
    db.executescript(SCHEMA)


# ---------------------------------------------------------------- live decisions
def step(db, row):
    """Called by the recorder after each 5-second sample (row = that sample). Returns a trade dict or None."""
    now = row["ts"]
    D = now // 60 * 60
    if D <= _state["last_D"] or now - D > 20 or row.get("yes_ask") is None:
        return None
    _state["last_D"] = D
    w = db.execute("SELECT open_ts, close_ts, target, ticker FROM windows WHERE open_ts < ? AND close_ts > ?", (D, D)).fetchone()
    if not w or w[2] is None or w[3] != row.get("ticker"):
        return None
    open_ts, close_ts, target, ticker = w
    m = (D - open_ts) // 60
    if not 1 <= m <= 14:
        return None
    ensure(db)
    k = key()
    if db.execute("SELECT 1 FROM paper_trades WHERE strategy = ? AND open_ts = ?", (k, open_ts)).fetchone():
        return None                                     # one trade per window, like the backtest
    if _state["rules"] is None:
        _state["rules"] = (engine.compile_rule(PAPER["up"]), engine.compile_rule(PAPER["down"]))
    fu, fd = _state["rules"]
    data = engine.Data(db, since=D - 45 * 60)           # same feature code as the backtest, recent data only
    f = engine.point(data, dict(open_ts=open_ts, target=target, yes_open=None), m)
    if not f:
        return None
    a, b = (fu(f) if fu else False), (fd(f) if fd else False)
    if a == b:
        return None
    side = "up" if a else "down"
    decision = f["yes_ask"] if a else f["no_ask"]
    fill = row["yes_ask"] if a else (100 - row["yes_bid"] if row.get("yes_bid") is not None else None)
    if not (0 < decision < 100) or fill is None or not (0 < fill < 100):
        return None                                     # nobody selling that side: wait, like the backtest
    t = dict(strategy=k, open_ts=open_ts, ticker=ticker, minute=m, side=side, decision_ts=D, decision_ask=decision,
             fill_ts=now, fill_ask=fill, fee=store.fee_cents(fill),
             features=json.dumps({x: round(v, 3) if isinstance(v, float) else v for x, v in f.items()}))
    db.execute("INSERT OR IGNORE INTO paper_trades VALUES (:strategy, :open_ts, :ticker, :minute, :side, :decision_ts, "
               ":decision_ask, :fill_ts, :fill_ask, :fee, :features)", t)
    db.commit()
    return t


# ---------------------------------------------------------------- the yardstick
def ensure_expectation(db, log=None):
    """Freeze the backtest expectation for the current PAPER strategy (once). Uses history.db if it exists
    (longer history), otherwise recorder.db. Only the holdout part counts: data the rule was never tuned on."""
    ensure(db)
    k = key()
    if db.execute("SELECT 1 FROM paper_meta WHERE strategy = ? AND exp_per_trade IS NOT NULL", (k,)).fetchone():
        return
    hist = os.path.join(os.path.dirname(store.DB_PATH), "history.db")
    src_path = hist if os.path.exists(hist) else store.DB_PATH
    src = store.connect(src_path) if src_path != store.DB_PATH else db
    _, train, test = engine.build(src)
    trades = engine.simulate(test, PAPER["up"], PAPER["down"])
    m = engine.metrics(trades, len(test))
    if not trades:
        return
    days = max(1e-9, (test[-1][0]["close_ts"] - test[0][0]["open_ts"]) / 86400)
    fmt = lambda ts: time.strftime("%b %d", time.localtime(ts))
    source = (f"{os.path.basename(src_path)} holdout {fmt(test[0][0]['open_ts'])} – {fmt(test[-1][0]['open_ts'])}, "
              f"{m['trades']} trades")
    db.execute("INSERT OR REPLACE INTO paper_meta VALUES (?, ?, ?, COALESCE((SELECT started FROM paper_meta WHERE strategy = ?), ?), "
               "?, ?, ?, ?, ?, NULL)",
               (k, PAPER["name"], json.dumps({"up": PAPER["up"], "down": PAPER["down"]}), k, int(time.time()),
                m["per_trade"], m["sd"], m["trades"] / days, m["trades"], source))
    db.commit()
    if log:
        log.info("paper trading: %s, backtest expectation %+.2f¢ per trade (%s)", PAPER["name"], m["per_trade"], source)


# ---------------------------------------------------------------- results + alert
def payload(db, now=None):
    now = now or int(time.time())
    try:
        ensure(db)
    except Exception:
        pass   # read-only connection on a fresh database
    k = key()
    try:
        meta = db.execute("SELECT name, rule, started, exp_per_trade, exp_sd, exp_trades_per_day, exp_n, exp_source, alerted "
                          "FROM paper_meta WHERE strategy = ?", (k,)).fetchone()
        rows = db.execute("SELECT p.open_ts, p.ticker, p.minute, p.side, p.decision_ts, p.decision_ask, p.fill_ts, p.fill_ask, "
                          "p.fee, w.result FROM paper_trades p LEFT JOIN windows w ON w.open_ts = p.open_ts "
                          "WHERE p.strategy = ? ORDER BY p.open_ts", (k,)).fetchall()
    except Exception:
        meta, rows = None, []
    trades = []
    for o, tk, mi, side, dts, dask, fts, fask, fee, res in rows:
        won = None if res not in ("yes", "no") else (side == "up") == (res == "yes")
        trades.append(dict(t=o * 1000, ticker=tk, minute=mi, side=side, decision_ask=dask, fill_ask=fask, fee=fee,
                           slippage=fask - dask, result=res, won=won,
                           pnl=None if won is None else (100 - fask - fee if won else -fask - fee)))
    done = [t for t in trades if t["pnl"] is not None]
    n = len(done)
    live = sum(t["pnl"] for t in done)
    out = dict(name=PAPER["name"], note=PAPER.get("note", ""), rule={"up": PAPER["up"], "down": PAPER["down"]},
               trades=trades[-40:], n_total=len(trades), n_settled=n, n_open=len(trades) - n,
               live_total=live / 100, live_per_trade=(live / n) if n else None,
               win_rate=(sum(t["won"] for t in done) / n) if n else None,
               avg_slippage=(sum(t["slippage"] for t in trades) / len(trades)) if trades else None,
               started=meta[2] if meta else None)
    if meta and meta[3] is not None:
        exp, sd = meta[3], meta[4]
        out.update(exp_per_trade=exp, exp_sd=sd, exp_trades_per_day=meta[5], exp_n=meta[6], exp_source=meta[7],
                   exp_total=exp * n / 100, band=2 * sd * math.sqrt(n) / 100 if n else 0)
        out.update(check(n, live, exp, sd))
        days = (now - meta[2]) / 86400 if meta[2] else 0
        out["live_trades_per_day"] = len(trades) / days if days > 0.5 else None
    else:
        out.update(status="waiting", message="Waiting for the backtest expectation (the recorder computes it on start).")
    out["svg"] = chart(done, out.get("exp_per_trade"), out.get("exp_sd"))
    return out


def check(n, live_cents, exp, sd):
    """Is live clearly below the backtest? z = (live average - expected average) / standard error."""
    if n < MIN_FOR_ALERT:
        return dict(status="early", z=None,
                    message=f"Too early to judge: {n} of {MIN_FOR_ALERT} settled paper trades. Expect big swings until then.")
    z = (live_cents / n - exp) / (sd / math.sqrt(n)) if sd else 0.0
    if z < ALERT_Z:
        return dict(status="alert", z=z, message=f"⚠ Live results are clearly BELOW the backtest ({live_cents / n:+.1f}¢ vs "
                                                 f"{exp:+.1f}¢ per trade over {n} trades, z = {z:.1f}). The backtest edge "
                                                 "isn't showing up live. Don't trade this with real money.")
    if z < -1:
        return dict(status="below", z=z, message=f"Somewhat below the backtest ({live_cents / n:+.1f}¢ vs {exp:+.1f}¢ per trade, "
                                                 f"z = {z:.1f}), within normal luck so far.")
    return dict(status="ok", z=z, message=f"In line with the backtest ({live_cents / n:+.1f}¢ vs {exp:+.1f}¢ per trade over {n} trades, "
                                          f"z = {z:+.1f}). Being in line with a backtest that wasn't significant still isn't proof.")


def chart(done, exp, sd, w=1000, h=220):
    """Cumulative live paper P&L vs the backtest's expected line and its normal range (±2 standard deviations)."""
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="ui-monospace,Menlo,monospace" font-size="11">',
         f'<rect width="{w}" height="{h}" fill="#11161a"/>']
    if not done or exp is None:
        s.append(f'<text x="{w / 2}" y="{h / 2}" fill="#6b7a83" text-anchor="middle">The chart starts after the first settled paper trade.</text></svg>')
        return "".join(s)
    n = len(done)
    cum, run = [0.0], 0.0
    for t in done:
        run += t["pnl"]
        cum.append(run / 100)
    ex = [exp * i / 100 for i in range(n + 1)]
    lo_b = [ex[i] - 2 * sd * math.sqrt(i) / 100 for i in range(n + 1)]
    hi_b = [ex[i] + 2 * sd * math.sqrt(i) / 100 for i in range(n + 1)]
    ymin, ymax = min(min(cum), min(lo_b)), max(max(cum), max(hi_b))
    span = (ymax - ymin) or 1
    L, R, T, B = 60, w - 20, 20, h - 34
    X = lambda i: L + i / max(n, 1) * (R - L)
    Y = lambda v: B - (v - ymin) / span * (B - T)
    band = " ".join(f"{X(i):.1f},{Y(hi_b[i]):.1f}" for i in range(n + 1)) + " " + \
           " ".join(f"{X(i):.1f},{Y(lo_b[i]):.1f}" for i in range(n, -1, -1))
    s.append(f'<polygon points="{band}" fill="#5a8cff" opacity=".13"/>')
    s.append(f'<line x1="{L}" y1="{Y(0):.1f}" x2="{R}" y2="{Y(0):.1f}" stroke="#2a353c" stroke-dasharray="3 3"/>')
    s.append(f'<polyline points="{" ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(ex))}" fill="none" stroke="#5a8cff" stroke-width="1.5" stroke-dasharray="6 4"/>')
    col = "#3ddc84" if cum[-1] >= 0 else "#ff4d5e"
    s.append(f'<polyline points="{" ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(cum))}" fill="none" stroke="{col}" stroke-width="2"/>')
    for v in (ymin, 0, ymax):
        s.append(f'<text x="{L - 6}" y="{Y(v) + 4:.1f}" fill="#6b7a83" text-anchor="end" font-size="10">${v:+.2f}</text>')
    s.append(f'<text x="{L}" y="{h - 10}" fill="#8796a0" font-size="10.5">solid = paper P&amp;L ({n} settled, 1 contract each) · '
             f'dashed = backtest expectation · band = normal range (±2 sd)</text>')
    s.append("</svg>")
    return "".join(s)


def maybe_notify(db, log=None):
    """Called by the recorder every minute: on a NEW alert, log it and show a Mac notification (at most once a day)."""
    p = payload(db)
    if p.get("status") != "alert":
        return
    row = db.execute("SELECT alerted FROM paper_meta WHERE strategy = ?", (key(),)).fetchone()
    if row and row[0] and time.time() - row[0] < 86400:
        return
    db.execute("UPDATE paper_meta SET alerted = ? WHERE strategy = ?", (int(time.time()), key()))
    db.commit()
    if log:
        log.warning("PAPER TRADING ALERT: %s", p["message"])
    if sys.platform == "darwin":
        import subprocess
        msg = p["message"].replace('"', "'").replace("⚠ ", "")
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "BTC paper trading alert" sound name "Basso"'],
                       timeout=10, check=False)

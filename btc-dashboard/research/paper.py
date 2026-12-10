"""Live paper trading: logs every trade each strategy WOULD make, in real time, at the live ask. NO ORDERS -
nothing in this project can place one (there is no Kalshi login or order code anywhere).

Two strategies run side by side (rules LOCKED in research/LOCKED-RULES-2026-12-09.md):
  1 Momentum        - a fixed rule (strategies.PAPER)
  2 Learning model  - research/model.py: logistic regression, retrained daily on finished windows only

Runs inside the recorder (every 5 seconds it gets the newest sample). At the end of each minute of the
current window it builds exactly the same features the backtest uses (engine.point) from the data
recorded so far. If a strategy fires (first time in this window) it logs a paper trade.

Prices:
  decision_ask = the ask at the end of the minute, as the backtest would see it
  fill_ask     = the live ask a few seconds later, when you could really have clicked. Profit uses THIS one,
                 so any slippage against the backtest shows up instead of being hidden.

Expected P&L = each strategy's result on data it was never tuned on, LOCKED below (same numbers on every
machine). The alert fires when live results fall clearly below it; the verdict is decided at 500 trades.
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
try:
    import model       # the learning model (plain Python)
    MODEL_ERROR = None
except Exception as _e:   # pragma: no cover - shown in the recorder log and on the Research Lab page
    model = None
    MODEL_ERROR = f"{type(_e).__name__}: {_e}"

MIN_FOR_ALERT = 30     # below this many settled paper trades, live results can't be judged
ALERT_Z = -2.0         # "clearly below": live average more than 2 standard errors under the backtest

# ---------------------------------------------------------------- LOCKED 2026-12-09 (see LOCKED-RULES-2026-12-09.md)
VERDICT_N = 500        # the verdict is decided on the FIRST 500 settled paper trades, then frozen
VERDICT_P = 0.025      # "unlikely to be luck": one-sided p under 0.05 / 2 (two strategies are being tested)

STRATEGIES = [
    dict(key=engine.strategy_key(PAPER["up"], PAPER["down"]), kind="rule", short="Momentum",
         name=PAPER["name"], note=PAPER.get("note", ""),
         rule=f"Up: {PAPER['up']}  ·  Down: {PAPER['down']}",
         exp=dict(per_trade=0.680, sd=44.60, per_day=33.5, n=684,
                  source="history.db holdout Nov 18 – Dec 08 2026 (684 unseen trades, p = 0.35), locked Dec 09")),
]
if model:
    STRATEGIES.append(
        dict(key=model.KEY, kind="model", short="Learning model", name=model.NAME,
             note=f"Retrained daily on finished windows only. Cutoff {model.CUTOFF:g}¢, locked Dec 09.",
             rule=model.RULE_TEXT,
             exp=dict(per_trade=0.977, sd=47.65, per_day=19.7, n=1061,
                      source="walk-forward on history.db Oct 16 – Dec 08 2026, retrained daily "
                             "(1,061 unseen trades, p = 0.25), locked Dec 09")))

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

_state = {"last_D": 0, "rules": None, "fit": (None, None)}


def key():
    """Momentum's key (kept for older callers)."""
    return STRATEGIES[0]["key"]


def ensure(db):
    db.executescript(SCHEMA)
    if model:
        db.executescript(model.SCHEMA)


# ---------------------------------------------------------------- live decisions
def _model_params(db, now):
    """The newest fit if it is fresh and trained on enough days, else None (then the model doesn't trade)."""
    fit = model.latest_fit(db)
    if not fit or not model.usable_fit(db, now):
        return None
    return fit[2]


def step(db, row):
    """Called by the recorder after each 5-second sample (row = that sample). Returns the new paper trades (a list)."""
    now = row["ts"]
    D = now // 60 * 60
    if D <= _state["last_D"] or now - D > 20 or row.get("yes_ask") is None:
        return []
    _state["last_D"] = D
    w = db.execute("SELECT open_ts, close_ts, target, ticker FROM windows WHERE open_ts < ? AND close_ts > ?", (D, D)).fetchone()
    if not w or w[2] is None or w[3] != row.get("ticker"):
        return []
    open_ts, close_ts, target, ticker = w
    m = (D - open_ts) // 60
    if not 1 <= m <= 14:
        return []
    ensure(db)
    todo = [s for s in STRATEGIES
            if not db.execute("SELECT 1 FROM paper_trades WHERE strategy = ? AND open_ts = ?", (s["key"], open_ts)).fetchone()]
    if not todo:
        return []                                       # one trade per window per strategy, like the backtest
    data = engine.Data(db, since=D - 45 * 60)           # same feature code as the backtest, recent data only
    f = engine.point(data, dict(open_ts=open_ts, target=target, yes_open=None), m)
    if not f:
        return []
    out = []
    for s in todo:
        if s["kind"] == "rule":
            if _state["rules"] is None:
                _state["rules"] = (engine.compile_rule(PAPER["up"]), engine.compile_rule(PAPER["down"]))
            fu, fd = _state["rules"]
            a, b = (fu(f) if fu else False), (fd(f) if fd else False)
            if a == b:
                continue
            side = "up" if a else "down"
            extra = {}
        else:
            params = _model_params(db, now)
            if not params:
                continue                                # no fresh fit yet: no trades (never a guess)
            p_up = model.predict(params, f)
            d = model.decide(p_up, f)
            if not d:
                continue
            side = d[0]
            extra = {"model_up": round(p_up, 2), "fit_until": params.get("train_until")}
        decision = f["yes_ask"] if side == "up" else f["no_ask"]
        fill = row["yes_ask"] if side == "up" else (100 - row["yes_bid"] if row.get("yes_bid") is not None else None)
        if not (0 < decision < 100) or fill is None or not (0 < fill < 100):
            continue                                    # nobody selling that side: wait, like the backtest
        feats = {x: round(v, 3) if isinstance(v, float) else v for x, v in f.items()}
        feats.update(extra)
        t = dict(strategy=s["key"], open_ts=open_ts, ticker=ticker, minute=m, side=side, decision_ts=D,
                 decision_ask=decision, fill_ts=now, fill_ask=fill, fee=store.fee_cents(fill), features=json.dumps(feats))
        db.execute("INSERT OR IGNORE INTO paper_trades VALUES (:strategy, :open_ts, :ticker, :minute, :side, :decision_ts, "
                   ":decision_ask, :fill_ts, :fill_ask, :fee, :features)", t)
        t["name"] = s["short"]
        out.append(t)
    if out:
        db.commit()
    return out


# ---------------------------------------------------------------- daily retraining
def retrain_if_due(log=None, now=None):
    """Called by the recorder's background thread every 10 minutes. Retrains the learning model once a day,
    on finished windows only (model.retrain). Uses its own database connection.
    A fit on too little data (under MIN_TRAIN_DAYS, e.g. right after a fresh install) is retried every hour."""
    if not model:
        if log:
            log.warning("learning model: can't train, research/model.py didn't load (%s)", MODEL_ERROR)
        return None
    now = int(now or time.time())
    db = store.connect()
    try:
        ensure(db)
        fit = model.latest_fit(db)
        if fit:
            age = now - fit[0]
            if age < model.RETRAIN_EVERY and (fit[1] >= model.MIN_TRAIN_DAYS or age < 3600):
                return None
        if log:
            log.info("learning model: training now (%s)", "first time" if not fit else
                     f"last fit {(now - fit[0]) / 3600:.1f} hours ago on {fit[1]:.1f} days")
        return model.retrain(db, log, now)
    finally:
        db.close()


# ---------------------------------------------------------------- the yardstick
def ensure_expectation(db, log=None):
    """Write each strategy's LOCKED expectation into paper_meta (once; replaces an older computed one)."""
    ensure(db)
    for s in STRATEGIES:
        e = s["exp"]
        row = db.execute("SELECT exp_source FROM paper_meta WHERE strategy = ?", (s["key"],)).fetchone()
        if row and row[0] == e["source"]:
            continue
        db.execute("INSERT OR REPLACE INTO paper_meta VALUES (?, ?, ?, COALESCE((SELECT started FROM paper_meta WHERE strategy = ?), ?), "
                   "?, ?, ?, ?, ?, NULL)",
                   (s["key"], s["name"], s["rule"], s["key"], int(time.time()),
                    e["per_trade"], e["sd"], e["per_day"], e["n"], e["source"]))
        if log:
            log.info("paper trading: %s, locked expectation %+.2f¢ per trade (%s)", s["name"], e["per_trade"], e["source"])
    db.commit()


# ---------------------------------------------------------------- results, verdict + alert
def verdict(done):
    """LOCKED. Judged on the first VERDICT_N settled trades only, so checking it every day can't make luck look real."""
    n = len(done)
    if n < VERDICT_N:
        return dict(label="too early", p=None,
                    text=f"{n} of {VERDICT_N} settled paper trades. The verdict is decided at {VERDICT_N}, not before.")
    first = [t["pnl"] for t in done[:VERDICT_N]]
    mean = sum(first) / VERDICT_N
    sd = math.sqrt(sum((x - mean) ** 2 for x in first) / (VERDICT_N - 1)) or 1e-9
    z = mean / (sd / math.sqrt(VERDICT_N))
    p = 0.5 * math.erfc(z / math.sqrt(2))
    total = sum(first) / 100
    money = f"{'+' if total >= 0 else '−'}${abs(total):.2f} ({mean:+.1f}¢ per trade)"
    if total > 0 and p < VERDICT_P:
        return dict(label="looking real", p=p,
                    text=f"First {VERDICT_N} trades: {money}, p = {p:.3f} (needs under {VERDICT_P}). Profitable and "
                         "unlikely to be luck. Still paper only: real fills and sizes can differ.")
    why = "lost money" if total <= 0 else f"the profit could be luck (p = {p:.3f}, needs under {VERDICT_P})"
    return dict(label="not working", p=p,
                text=f"First {VERDICT_N} trades: {money}: {why}. Don't trade this with real money.")


def _one(db, s, now):
    meta = db.execute("SELECT started, alerted FROM paper_meta WHERE strategy = ?", (s["key"],)).fetchone()
    rows = db.execute("SELECT p.open_ts, p.ticker, p.minute, p.side, p.decision_ts, p.decision_ask, p.fill_ts, p.fill_ask, "
                      "p.fee, w.result FROM paper_trades p LEFT JOIN windows w ON w.open_ts = p.open_ts "
                      "WHERE p.strategy = ? ORDER BY p.open_ts", (s["key"],)).fetchall()
    trades = []
    for o, tk, mi, side, dts, dask, fts, fask, fee, res in rows:
        won = None if res not in ("yes", "no") else (side == "up") == (res == "yes")
        trades.append(dict(t=o * 1000, ticker=tk, minute=mi, side=side, decision_ask=dask, fill_ask=fask, fee=fee,
                           slippage=fask - dask, result=res, won=won,
                           pnl=None if won is None else (100 - fask - fee if won else -fask - fee)))
    done = [t for t in trades if t["pnl"] is not None]
    n = len(done)
    live = sum(t["pnl"] for t in done)
    e = s["exp"]
    out = dict(key=s["key"], short=s["short"], name=s["name"], note=s["note"], rule_text=s["rule"],
               trades=trades[-40:], n_total=len(trades), n_settled=n, n_open=len(trades) - n,
               live_total=live / 100, live_per_trade=(live / n) if n else None,
               win_rate=(sum(t["won"] for t in done) / n) if n else None,
               avg_slippage=(sum(t["slippage"] for t in trades) / len(trades)) if trades else None,
               started=meta[0] if meta else None,
               exp_per_trade=e["per_trade"], exp_sd=e["sd"], exp_trades_per_day=e["per_day"], exp_n=e["n"],
               exp_source=e["source"], exp_total=e["per_trade"] * n / 100,
               band=2 * e["sd"] * math.sqrt(n) / 100 if n else 0)
    out.update(check(n, live, e["per_trade"], e["sd"]))
    out["verdict"] = verdict(done)
    days = (now - meta[0]) / 86400 if meta and meta[0] else 0
    out["live_trades_per_day"] = len(trades) / days if days > 0.5 else None
    if s["kind"] == "model":
        fit = model.latest_fit(db)
        out["fit"] = None if not fit else dict(fitted_at=fit[0], days=fit[1], train_until=fit[2].get("train_until"),
                                                usable=bool(model.usable_fit(db, now)))
    out["svg"] = chart(done, e["per_trade"], e["sd"])
    return out


def payload(db, now=None):
    now = now or int(time.time())
    try:
        ensure(db)
    except Exception:
        pass   # read-only connection on a fresh database
    strats = []
    for s in STRATEGIES:
        try:
            strats.append(_one(db, s, now))
        except Exception:
            strats.append(dict(key=s["key"], short=s["short"], name=s["name"], note=s["note"], rule_text=s["rule"],
                               status="early", message="No paper trades yet (the recorder logs them).",
                               verdict=dict(label="too early", p=None, text=f"0 of {VERDICT_N} settled paper trades."),
                               n_total=0, n_settled=0, n_open=0, trades=[], exp_per_trade=s["exp"]["per_trade"],
                               exp_source=s["exp"]["source"], svg=chart([], None, None)))
    status = "alert" if any(x.get("status") == "alert" for x in strats) else "ok"
    return dict(strategies=strats, status=status, verdict_n=VERDICT_N, verdict_p=VERDICT_P, model_error=MODEL_ERROR,
                rules_file="research/LOCKED-RULES-2026-12-09.md", orders=False)


def check(n, live_cents, exp, sd):
    """Is live clearly below the backtest? z = (live average - expected average) / standard error."""
    if n < MIN_FOR_ALERT:
        return dict(status="early", z=None,
                    message=f"Too early to compare: {n} of {MIN_FOR_ALERT} settled trades. Expect big swings until then.")
    z = (live_cents / n - exp) / (sd / math.sqrt(n)) if sd else 0.0
    if z < ALERT_Z:
        return dict(status="alert", z=z, message=f"⚠ Live is clearly BELOW the backtest ({live_cents / n:+.1f}¢ vs "
                                                 f"{exp:+.1f}¢ per trade over {n} trades, z = {z:.1f}). The backtest edge "
                                                 "isn't showing up live.")
    if z < -1:
        return dict(status="below", z=z, message=f"Somewhat below the backtest ({live_cents / n:+.1f}¢ vs {exp:+.1f}¢ per trade, "
                                                 f"z = {z:.1f}), within normal luck so far.")
    return dict(status="ok", z=z, message=f"In line with the backtest ({live_cents / n:+.1f}¢ vs {exp:+.1f}¢ per trade, "
                                          f"z = {z:+.1f}).")


def chart(done, exp, sd, w=560, h=200):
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
    L, R, T, B = 58, w - 14, 16, h - 32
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
    s.append(f'<text x="{L}" y="{h - 10}" fill="#8796a0" font-size="10">solid = paper P&amp;L ({n} settled) · dashed = expected · band = ±2 sd</text>')
    s.append("</svg>")
    return "".join(s)


def maybe_notify(db, log=None):
    """Called by the recorder every minute: on a NEW alert, log it and show a Mac notification (at most once a day each)."""
    p = payload(db)
    for s in p["strategies"]:
        v = s.get("verdict") or {}
        if v.get("label") not in (None, "too early"):    # knowledge log: the verdict, once, when it is decided
            _learn("verdict", f"{s['short']}: {v['label'].upper()}",
                   f"{v['text']} The backtest had expected {s['exp_per_trade']:+.2f}¢ per trade. Rules: {s['rule_text']}",
                   f"verdict:{s['key']}")
        if s.get("status") != "alert":
            continue
        _learn("alert", f"{s['short']}: live clearly below the backtest", s["message"],
               f"alert:{s['key']}:{time.strftime('%Y-%m-%d')}")
        row = db.execute("SELECT alerted FROM paper_meta WHERE strategy = ?", (s["key"],)).fetchone()
        if row and row[0] and time.time() - row[0] < 86400:
            continue
        db.execute("UPDATE paper_meta SET alerted = ? WHERE strategy = ?", (int(time.time()), s["key"]))
        db.commit()
        if log:
            log.warning("PAPER TRADING ALERT (%s): %s", s["short"], s["message"])
        if sys.platform == "darwin":
            import subprocess
            msg = (s["short"] + ": " + s["message"]).replace('"', "'").replace("⚠ ", "")
            subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "BTC paper trading alert" sound name "Basso"'],
                           timeout=10, check=False)


def _learn(kind, title, body, key):
    try:
        import knowledge
        knowledge.record(kind, title, body, key=key)
    except Exception:
        pass

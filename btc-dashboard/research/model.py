"""The learning model: a logistic regression that estimates the chance of Up from the same features the
rule backtests use, retrained every day on FINISHED windows only. It trades when its estimate disagrees with
Kalshi's ask by at least CUTOFF cents after the fee. Paper trading only - this module never places orders.

The settings below are LOCKED: see research/LOCKED-RULES-2026-12-09.md. Changing any of them means a new
test with a new name, starting from zero trades - never an edit to this one.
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

# ---------------------------------------------------------------- LOCKED (2026-12-09)
NAME = "2 Learning model (logistic, retrained daily)"
KEY = "model-v1"                 # paper_trades.strategy for this test
CUTOFF = 1.0                     # trade only when model chance - ask - fee >= this many cents
L2 = 1.0                         # ridge penalty on the standardized weights
MIN_TRAIN_DAYS = 7               # no trades until the model has at least 7 days of finished windows
RETRAIN_EVERY = 86400            # retrain once a day
STALE_AFTER = 2 * 86400          # a fit older than 2 days is not used (no trades until it retrains)
FEATURE_NAMES = ["bias", "logit(yes_mid)", "logit(fair_up)", "z", "mom5_z", "mom1 / vol1m", "mom10_z",
                 "spread / 10", "mins_left / 14", "sin(hour)", "cos(hour)", "logit(yes_mid) x mins_left / 14"]
RULE_TEXT = (f"At the end of each minute 1-14: p = model chance of Up. Buy Up if p - YES ask - fee >= {CUTOFF:g}¢, "
             f"else buy Down if (100 - p) - NO ask - fee >= {CUTOFF:g}¢. First signal only, 1 contract per window.")

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_fits (
  fitted_at INTEGER PRIMARY KEY, train_until INTEGER, n_windows INTEGER, n_points INTEGER, days REAL, params TEXT
);
"""


def _lg(p):
    p = min(max(p, 1.0), 99.0)
    return math.log(p / (100 - p))


def feats(f):
    hr = f["hour"] * 2 * math.pi / 24
    return [1.0, _lg(f["yes_mid"]), _lg(f["fair_up"]), f["z"], f["mom5_z"], f["mom1"] / f["vol1m"],
            f["mom10"] / (f["vol1m"] * math.sqrt(10)), f["spread"] / 10, f["mins_left"] / 14,
            math.sin(hr), math.cos(hr), _lg(f["yes_mid"]) * f["mins_left"] / 14]


def _solve(A, b):
    """Solve A x = b (small, symmetric positive definite) by Gaussian elimination with pivoting."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[piv] = M[piv], M[c]
        for r in range(c + 1, n):
            k = M[r][c] / M[c][c]
            if k:
                for j in range(c, n + 1):
                    M[r][j] -= k * M[c][j]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (M[r][n] - sum(M[r][j] * x[j] for j in range(r + 1, n))) / M[r][r]
    return x


def _sig(v):
    return 1 / (1 + math.exp(-v)) if v > -700 else 0.0


def fit(X, y):
    """Ridge logistic regression by Newton's method, plain Python (no numpy needed on your Mac).
    X = list of feature lists including the bias column (not standardized); y = list of 0/1."""
    k, n = len(X[0]), len(X)
    mu = [sum(r[j] for r in X) / n for j in range(1, k)]
    sd = [math.sqrt(sum((r[j] - mu[j - 1]) ** 2 for r in X) / n) + 1e-9 for j in range(1, k)]
    Z = [[1.0] + [(r[j] - mu[j - 1]) / sd[j - 1] for j in range(1, k)] for r in X]
    w = [0.0] * k
    for _ in range(50):
        g = [L2 * w[j] for j in range(k)]
        H = [[L2 if i == j else 0.0 for j in range(k)] for i in range(k)]
        for z, t in zip(Z, y):
            p = _sig(sum(a * b for a, b in zip(w, z)))
            e, q = p - t, p * (1 - p)
            for i in range(k):
                zi = z[i]
                g[i] += e * zi
                qi = q * zi
                Hi = H[i]
                for j in range(i, k):
                    Hi[j] += qi * z[j]
        for i in range(k):
            for j in range(i):
                H[i][j] = H[j][i]
        step = _solve(H, g)
        w = [a - b for a, b in zip(w, step)]
        if max(abs(v) for v in step) < 1e-7:
            break
    return dict(w=w, mu=mu, sd=sd)


def predict_many(params, X):
    w, mu, sd = params["w"], params["mu"], params["sd"]
    return [100 * _sig(w[0] + sum(w[j] * (r[j] - mu[j - 1]) / sd[j - 1] for j in range(1, len(w)))) for r in X]


def predict(params, f):
    return float(predict_many(params, [feats(f)])[0])


def decide(p_up, f):
    """(side, ask) if the model disagrees with the ask by >= CUTOFF after the fee, else None. Prices from f only."""
    for side, ask, prob in (("up", f["yes_ask"], p_up), ("down", f["no_ask"], 100 - p_up)):
        if 0 < ask < 100 and prob - ask - store.fee_cents(ask) >= CUTOFF:
            return side, ask
    return None


# ---------------------------------------------------------------- training data
def _matrix(rows):
    """rows = [(window, points)] -> X, y, and each point's window close time (plain lists)."""
    X, y, close = [], [], []
    for w, pts in rows:
        for f in pts:
            X.append(feats(f)); y.append(1.0 if w["up"] else 0.0); close.append(w["close_ts"])
    return X, y, close


def training_rows(paths):
    """All finished, settled windows (with decision points) from the given databases, merged by open time.
    recorder.db wins over history.db where both have a window."""
    merged = {}
    for p in paths:
        if not p or not os.path.exists(p):
            continue
        con = store.connect(p)
        try:
            _, train, test = engine.build(con)
        finally:
            con.close()
        for w, pts in train + test:
            merged[w["open_ts"]] = (w, pts)
    return [merged[k] for k in sorted(merged)]


def train_paths():
    hist = os.path.join(os.path.dirname(store.DB_PATH), "history.db")
    return [hist, store.DB_PATH]


def retrain(db, log=None, now=None, paths=None):
    """Fit on every window that CLOSED before now (finished and settled), store the fit, return it."""
    now = int(now or time.time())
    db.executescript(SCHEMA)
    t0 = time.time()
    rows = [(w, pts) for w, pts in training_rows(paths or train_paths()) if w["close_ts"] <= now]
    if not rows:
        if log:
            log.warning("learning model: nothing to train on yet - no finished windows with Kalshi 1-minute history and BTC "
                        "prices in %s. The recorder's backfill fills these in; it will try again in 10 minutes.",
                        " + ".join(os.path.basename(p) for p in (paths or train_paths()) if os.path.exists(p)))
        return None
    days = (rows[-1][0]["close_ts"] - rows[0][0]["open_ts"]) / 86400
    X, y, _ = _matrix(rows)
    params = fit(X, y)
    params["train_until"] = rows[-1][0]["close_ts"]
    db.execute("INSERT OR REPLACE INTO model_fits VALUES (?, ?, ?, ?, ?, ?)",
               (now, params["train_until"], len(rows), len(y), days, json.dumps(params)))
    db.commit()
    if log:
        log.info("learning model retrained: %d finished windows (%.1f days), %d decision points, data up to %s (%.0f s)%s",
                 len(rows), days, len(y), time.strftime("%b %d %H:%M", time.localtime(params["train_until"])), time.time() - t0,
                 "" if days >= MIN_TRAIN_DAYS else f" - under {MIN_TRAIN_DAYS} days, so it won't trade yet; retrying hourly")
    return params


def latest_fit(db):
    """(fitted_at, days, params) of the newest fit, or None."""
    try:
        r = db.execute("SELECT fitted_at, days, params FROM model_fits ORDER BY fitted_at DESC LIMIT 1").fetchone()
    except Exception:
        return None
    return (r[0], r[1], json.loads(r[2])) if r else None


def usable_fit(db, now):
    r = latest_fit(db)
    if not r or now - r[0] > STALE_AFTER or r[1] < MIN_TRAIN_DAYS:
        return None
    return r[2]


# ---------------------------------------------------------------- walk-forward backtest (the yardstick)
def walk_forward(rows, start_after_days=14, step=RETRAIN_EVERY):
    """Retrain every `step` seconds on windows that closed before that moment, trade the next `step` seconds
    with that fit. Exactly what live paper trading does, replayed on history. Returns trades + days covered."""
    X, y, close = _matrix(rows)
    first = rows[0][0]["open_ts"]
    t = first + start_after_days * 86400
    end = rows[-1][0]["open_ts"]
    trades = []
    while t <= end:
        keep = [i for i, c in enumerate(close) if c <= t]
        params = fit([X[i] for i in keep], [y[i] for i in keep])
        for w, pts in rows:
            if not t <= w["open_ts"] < t + step:
                continue
            ps = predict_many(params, [feats(f) for f in pts])
            for f, p in zip(pts, ps):
                d = decide(float(p), f)
                if not d:
                    continue
                side, ask = d
                fee = store.fee_cents(ask)
                won = w["up"] if side == "up" else not w["up"]
                trades.append(dict(t=w["open_ts"], minute=f["minute"], side=side, price=ask, fee=fee, won=won,
                                   p=float(p), pnl=(100 - ask - fee) if won else (-ask - fee)))
                break
        t += step
    days = (end - (first + start_after_days * 86400)) / 86400
    return trades, max(days, 1e-9)


# ---------------------------------------------------------------- command line: check it on your Mac
def _status(train_now=False):
    """python3 research/model.py status   - is the learning model trained and trading? why not?
       python3 research/model.py train    - train it right now (safe while the recorder runs)"""
    import logging
    db = store.connect(store.DB_PATH)
    db.executescript(SCHEMA)
    now = int(time.time())
    when = lambda t: time.strftime("%b %d %I:%M %p", time.localtime(t))
    if train_now:
        lg = logging.getLogger("model-cli")
        lg.addHandler(logging.StreamHandler(sys.stdout)); lg.setLevel(logging.INFO)
        print("Training now on finished windows only (this takes a few seconds to a minute)...")
        retrain(db, lg, now)
    fit = latest_fit(db)
    print(f"\nLearning model ({KEY}), database {store.DB_PATH}")
    if not fit:
        print("  Trained:  NO - never trained on this Mac.")
    else:
        fitted_at, days, params = fit
        n = db.execute("SELECT n_windows FROM model_fits WHERE fitted_at = ?", (fitted_at,)).fetchone()[0]
        print(f"  Trained:  YES - {when(fitted_at)} ({(now - fitted_at) / 3600:.1f} hours ago), on {n:,} finished windows "
              f"({days:.1f} days), data up to {when(params['train_until'])}")
        ok = usable_fit(db, now)
        why = "" if ok else (f" - trained on under {MIN_TRAIN_DAYS} days" if days < MIN_TRAIN_DAYS else " - fit is over 2 days old")
        print(f"  Trading:  {'YES' if ok else 'NO' + why}")
        print(f"  Next retrain: {'due now' if now - fitted_at >= RETRAIN_EVERY else when(fitted_at + RETRAIN_EVERY)} (the recorder checks every 10 minutes)")
    trades = db.execute("SELECT COUNT(*), MAX(fill_ts) FROM paper_trades WHERE strategy = ?", (KEY,)).fetchone() \
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'paper_trades'").fetchone() else (0, None)
    print(f"  Paper trades so far: {trades[0]}" + (f", last {when(trades[1])}" if trades[1] else ""))
    log_path = os.path.join(os.path.dirname(store.DB_PATH), "recorder.log")
    if os.path.exists(log_path):
        lines = open(log_path, errors="replace").read().splitlines()
        start = max((i for i, l in enumerate(lines) if "recorder starting" in l), default=0)
        mine = [l for l in lines[start:] if "learning model" in l or "paper trading OFF" in l or "Traceback" in l]
        print("\nRecorder log since its last start" + (f" ({lines[start][:19]}):" if lines else ":"))
        if not any("learning model: loaded" in l or "learning model OFF" in l for l in lines[start:]):
            print("  !! No learning-model start line: the running recorder is OLDER code. Run:  bash install-mac.sh")
        for l in mine[-8:]:
            print("  " + l)
        if not mine:
            print("  (no learning-model lines yet - it first trains about 2 minutes after the recorder starts)")
    else:
        print("\nNo recorder.log next to the database.")
    print("\nTo train right now:  python3 research/model.py train")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd not in ("status", "train"):
        sys.exit("usage: python3 research/model.py [status|train]")
    _status(train_now=(cmd == "train"))

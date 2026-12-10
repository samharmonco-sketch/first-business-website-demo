#!/usr/bin/env python3
"""Background recorder for the BTC 15-minute dashboard. Runs 24/7, no browser needed.

Run:  python3 recorder.py          (Ctrl+C to stop)
Keep it running on a Mac:  see "Keep the recorder running" in the instructions (install-mac.sh).

Every 5 seconds it saves to recorder.db:
  Coinbase, Kraken and Bitstamp BTC prices (and their median, the "stand-in"),
  the current KXBTC15M market's YES bid/ask, volume, target and seconds left.
Every minute it saves Kalshi's official result for windows that have settled, and the
stand-in 60-second averages at each window's open and close (see store.py).
On start, and then in the background, it backfills about 14 days of history:
  1-minute prices from the exchanges, settled Kalshi windows, and each window's YES price
  one minute after open (from Kalshi's public 1-minute price history).
Errors are retried and written to recorder.log; one failed source never stops the others.
Read-only: it never places orders and needs no Kalshi account.
"""
import json
import logging
import logging.handlers
import os
import signal
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import store

try:                                        # live paper trading (research/paper.py); the recorder runs without it
    from research import paper
    PAPER_ERROR = None
except Exception as _e:                     # logged at start, so a broken import is never silent
    paper = None
    PAPER_ERROR = f"{type(_e).__name__}: {_e}"
try:                                        # idea pipeline: tests new ideas, paper-trades locked ones (research/pipeline.py)
    from research import pipeline
    PIPELINE_ERROR = None
except Exception as _e:
    pipeline = None
    PIPELINE_ERROR = f"{type(_e).__name__}: {_e}"
try:                                        # other Kalshi crypto 15-minute markets (markets.py)
    import markets
    MARKETS_ERROR = None
except Exception as _e:
    markets = None
    MARKETS_ERROR = f"{type(_e).__name__}: {_e}"

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, "recorder.log")
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
SERIES = "KXBTC15M"
INTERVAL = 5            # seconds between samples
BACKFILL_DAYS = 14
BACKFILL_EVERY = 6 * 3600   # re-run the (incremental) backfill to fill gaps, e.g. after the Mac slept
UA = {"User-Agent": "btc-dashboard-recorder", "Accept": "application/json"}

log = logging.getLogger("recorder")
stop = threading.Event()


def setup_logging():
    log.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(fh)
    if sys.stderr.isatty():        # also print to the terminal when run by hand (not when running in the background)
        ch = logging.StreamHandler()
        ch.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
        log.addHandler(ch)


def get_json(url, timeout=6, tries=3):
    """GET with retries and backoff. Honors HTTP 429 (rate limit) by waiting before retrying."""
    delay = 1.0
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if attempt == tries:
                    raise                       # out of retries: an error, never a silent None
                wait = float(e.headers.get("x-ratelimit-reset") or e.headers.get("Retry-After") or 3)
                time.sleep(min(wait, 30))
            elif 400 <= e.code < 500 or attempt == tries:
                raise
        except Exception:
            if attempt == tries:
                raise
        time.sleep(delay)
        delay *= 2


def iso_ts(s):
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())


def cents(m, key):
    """Kalshi prices: '<key>_dollars' strings (newer API) or '<key>' integer cents (older)."""
    if m.get(key + "_dollars") is not None:
        return round(float(m[key + "_dollars"]) * 100, 2)
    return float(m[key]) if m.get(key) is not None else None


def fnum(v):
    return float(v) if v not in (None, "") else None


# ---------- sources ----------
def price_coinbase():
    return float(get_json("https://api.exchange.coinbase.com/products/BTC-USD/ticker", tries=2)["price"])


def price_kraken():
    j = get_json("https://api.kraken.com/0/public/Ticker?pair=XBTUSD", tries=2)
    return float(next(iter(j["result"].values()))["c"][0])


def price_bitstamp():
    return float(get_json("https://www.bitstamp.net/api/v2/ticker/btcusd/", tries=2)["last"])


def current_market():
    j = get_json(f"{KALSHI}/markets?series_ticker={SERIES}&status=open&limit=10", tries=2)
    now = time.time()
    ms = [m for m in j.get("markets", []) if iso_ts(m["close_time"]) > now]
    return min(ms, key=lambda m: iso_ts(m["close_time"])) if ms else None


def upsert_window(db, m, now):
    """Insert or update a window from a Kalshi market object."""
    open_ts, close_ts = iso_ts(m["open_time"]), iso_ts(m["close_time"])
    result = m.get("result") if m.get("result") in ("yes", "no") else None
    db.execute(
        """INSERT INTO windows (open_ts, close_ts, ticker, target, settle_value, result, volume, updated)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(open_ts) DO UPDATE SET
             ticker = excluded.ticker, close_ts = excluded.close_ts,
             target = COALESCE(excluded.target, windows.target),
             settle_value = COALESCE(excluded.settle_value, windows.settle_value),
             result = COALESCE(excluded.result, windows.result),
             volume = COALESCE(excluded.volume, windows.volume), updated = excluded.updated""",
        (open_ts, close_ts, m["ticker"], fnum(m.get("floor_strike")), fnum(m.get("expiration_value")), result,
         fnum(m.get("volume_fp") if m.get("volume_fp") is not None else m.get("volume")), now))
    return open_ts, close_ts


# ---------- every 5 seconds ----------
def sample(db, pool):
    ts = int(time.time())
    jobs = {"coinbase": pool.submit(price_coinbase), "kraken": pool.submit(price_kraken),
            "bitstamp": pool.submit(price_bitstamp), "market": pool.submit(current_market)}
    got = {}
    for name, f in jobs.items():
        try:
            got[name] = f.result(timeout=12)
        except Exception as e:
            got[name] = None
            log.warning("%s failed: %s", name, e)
    prices = [got[k] for k in ("coinbase", "kraken", "bitstamp") if got[k]]
    standin = statistics.median(prices) if prices else None
    m = got["market"]
    row = dict(ts=ts, coinbase=got["coinbase"], kraken=got["kraken"], bitstamp=got["bitstamp"], standin=standin,
               ticker=None, yes_bid=None, yes_ask=None, volume=None, target=None, secs_left=None)
    if m:
        open_ts, close_ts = upsert_window(db, m, ts)
        row.update(ticker=m["ticker"], yes_bid=cents(m, "yes_bid"), yes_ask=cents(m, "yes_ask"),
                   volume=fnum(m.get("volume_fp") if m.get("volume_fp") is not None else m.get("volume")),
                   target=fnum(m.get("floor_strike")), secs_left=close_ts - time.time())
        # YES at open = YES ask one minute after the window opens (the book is often empty at second 0)
        if open_ts + 60 <= ts < open_ts + 120 and row["yes_ask"] is not None:
            db.execute("UPDATE windows SET yes_open = ?, yes_open_src = 'live' WHERE open_ts = ? AND yes_open IS NULL",
                       (row["yes_ask"], open_ts))
    db.execute("INSERT OR REPLACE INTO samples VALUES (:ts, :coinbase, :kraken, :bitstamp, :standin, :ticker, "
               ":yes_bid, :yes_ask, :volume, :target, :secs_left)", row)
    db.commit()
    return row


# ---------- every minute: settlements ----------
def settle(db):
    now = int(time.time())
    j = get_json(f"{KALSHI}/markets?series_ticker={SERIES}&status=settled&limit=20")
    for m in j.get("markets", []):
        upsert_window(db, m, now)
    db.commit()
    n = store.compute_standins(db, now)
    if n:
        log.info("settled/updated %d window(s)", n)


# ---------- 1-minute candles ----------
def candles_bitstamp(start=None, limit=1000):
    q = f"step=60&limit={limit}" + (f"&start={start}" if start else "")
    j = get_json(f"https://www.bitstamp.net/api/v2/ohlc/btcusd/?{q}", timeout=15)
    return [(int(r["timestamp"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
            for r in j["data"]["ohlc"]]


def candles_coinbase(start=None, end=None):
    q = "granularity=60"
    if start:
        f = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        q += f"&start={f(start)}&end={f(end)}"
    j = get_json(f"https://api.exchange.coinbase.com/products/BTC-USD/candles?{q}", timeout=15)
    return [(int(t), float(o), float(h), float(l), float(c)) for t, l, h, o, c, _v in j]


def candles_kraken():
    j = get_json("https://api.kraken.com/0/public/OHLC?pair=XBTUSD&interval=1", timeout=15)
    k = next(k for k in j["result"] if k != "last")
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in j["result"][k]]


def save_candles(db, exchange, rows, now):
    # only completed minutes
    rows = [r for r in rows if r[0] + 60 <= now]
    db.executemany("INSERT OR REPLACE INTO candles1m VALUES (?, ?, ?, ?, ?, ?)", [(r[0], exchange, *r[1:]) for r in rows])
    db.commit()
    return len(rows)


def refresh_recent_candles(db):
    now = int(time.time())
    for name, fn in (("bitstamp", lambda: candles_bitstamp(limit=120)), ("coinbase", candles_coinbase), ("kraken", candles_kraken)):
        try:
            save_candles(db, name, fn(), now)
        except Exception as e:
            log.warning("recent %s candles failed: %s", name, e)


# ---------- Kalshi 1-minute history (research) ----------
def kalshi_minutes(db, batch=24):
    todo = db.execute("SELECT w.open_ts, w.close_ts, w.ticker FROM windows w LEFT JOIN kalshi1m_fetched f ON f.open_ts = w.open_ts "
                      "WHERE f.open_ts IS NULL AND w.close_ts <= ? AND w.result IS NOT NULL AND w.ticker IS NOT NULL "
                      "ORDER BY w.open_ts DESC", (int(time.time()) - 60,)).fetchall()
    if not todo:
        return
    log.info("backfill: fetching Kalshi 1-minute history for %d windows", len(todo))
    d = lambda v: round(float(v) * 100, 2) if v not in (None, "") else None
    done = 0
    # Kalshi counts (markets x minutes spanned) against a 10,000-candle limit, so size each batch by its span
    chunks, cur = [], []
    for w in sorted(todo):
        trial = cur + [w]
        if cur and (len(trial) > batch or len(trial) * ((trial[-1][1] - trial[0][0]) // 60 + 2) > 9000):
            chunks.append(cur)
            trial = [w]
        cur = trial
    if cur:
        chunks.append(cur)
    for chunk in reversed(chunks):           # newest first
        if stop.is_set():
            return
        by_ticker = {t: (o, c) for o, c, t in chunk}
        j = get_json(f"{KALSHI}/markets/candlesticks?market_tickers={','.join(by_ticker)}"
                     f"&start_ts={chunk[0][0]}&end_ts={chunk[-1][1]}&period_interval=1", timeout=30)
        now = int(time.time())
        for m in j.get("markets", []):
            o, c = by_ticker.get(m.get("market_ticker"), (None, None))
            if o is None:
                continue
            rows = [(o, k["end_period_ts"], d((k.get("yes_bid") or {}).get("close_dollars")), d((k.get("yes_ask") or {}).get("close_dollars")),
                     d((k.get("price") or {}).get("close_dollars")), fnum(k.get("volume_fp")), fnum(k.get("open_interest_fp")))
                    for k in m.get("candlesticks", []) if o < k.get("end_period_ts", 0) <= c]
            db.executemany("INSERT OR REPLACE INTO kalshi1m VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            db.execute("INSERT OR REPLACE INTO kalshi1m_fetched VALUES (?, ?, ?)", (o, len(rows), now))
            first = next((r for r in rows if r[1] == o + 60), None)
            if first and first[3] is not None:
                db.execute("UPDATE windows SET yes_open = ?, yes_open_src = 'kalshi-1m' WHERE open_ts = ? AND yes_open IS NULL", (first[3], o))
            done += 1
        db.commit()
        time.sleep(1.0)
    log.info("backfill: Kalshi 1-minute history saved for %d windows", done)


# ---------- background backfill ----------
def backfill(days=None, path=None):
    """days/path: used by research/history.py to build a longer history in another file."""
    db = store.connect(path or store.DB_PATH)
    now = int(time.time())
    since = (now - (days or BACKFILL_DAYS) * 86400) // 60 * 60
    try:
        # 1) 1-minute candles, skipping stretches already stored
        def have(ex, a, b):
            return db.execute("SELECT COUNT(*) FROM candles1m WHERE exchange = ? AND ts >= ? AND ts < ?", (ex, a, b)).fetchone()[0]
        # each exchange on its own: one exchange failing must not stop the others or the Kalshi steps below
        def bitstamp_all():
            for a in range(since, now, 1000 * 60):
                if stop.is_set(): return
                if have("bitstamp", a, a + 60000) < 950:
                    save_candles(db, "bitstamp", candles_bitstamp(start=a), now)
        def coinbase_all():
            for a in range(since, now, 300 * 60):
                if stop.is_set(): return
                if have("coinbase", a, a + 18000) < 280:
                    save_candles(db, "coinbase", candles_coinbase(a, a + 300 * 60 - 60), now)
                    time.sleep(0.25)
        for name, job in (("bitstamp", bitstamp_all), ("coinbase", coinbase_all),
                          ("kraken", lambda: save_candles(db, "kraken", candles_kraken(), now))):
            try:
                job()
            except Exception as e:
                log.warning("backfill: %s 1-minute candles failed (%s); will retry in 6 hours", name, e)
        if stop.is_set(): return
        log.info("backfill: 1-minute candles done")

        # 2) settled Kalshi windows, paging back with the cursor
        cursor, n = "", 0
        while not stop.is_set():
            j = get_json(f"{KALSHI}/markets?series_ticker={SERIES}&status=settled&limit=1000&min_close_ts={since}"
                         + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else ""), timeout=30)
            for m in j.get("markets", []):
                upsert_window(db, m, now)
                n += 1
            db.commit()
            cursor = j.get("cursor") or ""
            if not cursor or not j.get("markets"):
                break
        log.info("backfill: %d settled windows; stand-ins for %d", n, store.compute_standins(db, int(time.time())))

        # 3) Kalshi's minute-by-minute YES bid/ask for every window (for the research lab), in batches of
        #    24 windows per request (Kalshi allows 10,000 candles per call). Also fills YES-at-open.
        try:
            kalshi_minutes(db)
        except Exception as e:
            log.warning("backfill: Kalshi 1-minute history failed (%s); falling back to YES-at-open only", e)

        # 3b) fallback: YES price one minute after open, one window per request (~1 request/second)
        todo = db.execute("SELECT open_ts, ticker FROM windows WHERE yes_open IS NULL AND close_ts <= ? "
                          "ORDER BY open_ts DESC", (int(time.time()),)).fetchall()
        log.info("backfill: fetching YES-at-open for %d windows", len(todo))
        done = 0
        for open_ts, ticker in todo:
            if stop.is_set(): return
            try:
                j = get_json(f"{KALSHI}/series/{SERIES}/markets/{ticker}/candlesticks?start_ts={open_ts}"
                             f"&end_ts={open_ts + 120}&period_interval=1", timeout=15)
                first = next((c for c in j.get("candlesticks", []) if c.get("end_period_ts") == open_ts + 60), None)
                ask = first and first.get("yes_ask", {}).get("close_dollars")
                if ask is not None:
                    db.execute("UPDATE windows SET yes_open = ?, yes_open_src = 'kalshi-1m' WHERE open_ts = ? AND yes_open IS NULL",
                               (round(float(ask) * 100, 2), open_ts))
                    db.commit()
                    done += 1
            except Exception as e:
                log.warning("yes-at-open %s failed: %s", ticker, e)
            time.sleep(1.0)
        log.info("backfill: YES-at-open filled for %d windows. Backfill complete.", done)
    except Exception:
        log.exception("backfill stopped with an error (it will retry on the next start)")
    finally:
        db.close()


LOCK_PATH = os.path.join(HERE, "recorder.lock")
stop_reason = ["unknown"]


def on_signal(signum, _frame):
    stop_reason[0] = signal.Signals(signum).name
    stop.set()


def single_instance():
    """Only one recorder may write at a time. If another copy is running (for example one started by hand
    in Terminal while the background service is installed), wait quietly until it exits, then take over."""
    try:
        import fcntl
    except ImportError:          # Windows: no lock, just run
        return None
    f = open(LOCK_PATH, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.info("another recorder is already running; this one (pid %d) will wait and take over when it stops", os.getpid())
        while not stop.is_set():
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                stop.wait(5)
        if stop.is_set():
            return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def started_by():
    if os.environ.get("XPC_SERVICE_NAME", "").startswith("com.btcdashboard"):
        return "launchd (background service)"
    return "Terminal / by hand" if sys.stdin and sys.stdin.isatty() else "another program"


# ---------- staying awake, noticing sleep, and restarting when stuck ----------
WATCHDOG_SECS = 300      # main loop stuck this long (not counting Mac sleep) -> exit, launchd restarts us
_beat = {"mono": time.monotonic()}


def keep_mac_awake():
    """macOS: hold a "don't idle-sleep" assertion for exactly as long as this process lives.
    `caffeinate -w PID` releases it the moment the recorder exits, even after a crash.
    -i: no idle sleep (on battery too). -s: no system sleep at all while on the charger.
    Closing a laptop lid still sleeps the Mac unless an external display is connected.
    Set BTC_ALLOW_SLEEP=1 to turn this off."""
    if sys.platform != "darwin" or os.environ.get("BTC_ALLOW_SLEEP") == "1":
        return None
    try:
        import subprocess
        p = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-s", "-w", str(os.getpid())],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log.info("keeping the Mac awake while recording (caffeinate pid %d; a closed laptop lid still sleeps)", p.pid)
        return p
    except Exception as e:
        log.warning("couldn't keep the Mac awake (caffeinate: %s); it may sleep and stop recording", e)
        return None


def watchdog():
    """Exit if the main loop hasn't finished a round in WATCHDOG_SECS. Uses the monotonic clock, which
    pauses while the Mac sleeps, so sleeping never triggers it; only a real hang does."""
    while not stop.wait(30):
        stuck = time.monotonic() - _beat["mono"]
        if stuck > WATCHDOG_SECS:
            log.error("WATCHDOG: main loop stuck for %.0f s (network hang?). Exiting so launchd restarts the recorder.", stuck)
            logging.shutdown()
            os._exit(3)


def fmt_clock(t):
    return time.strftime("%b %d %H:%M:%S", time.localtime(t))


def main():
    setup_logging()
    for sig in ("SIGTERM", "SIGHUP", "SIGINT"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), on_signal)
    log.info("recorder starting (pid %d, started by %s, python %s)", os.getpid(), started_by(), sys.executable)
    lock = single_instance()
    if stop.is_set():
        log.info("recorder stopped while waiting (signal %s)", stop_reason[0])
        return
    db = store.connect()
    log.info("database: %s", store.DB_PATH)
    if not paper:
        log.warning("paper trading OFF: research/paper.py didn't load (%s)", PAPER_ERROR)
    elif not paper.model:
        log.warning("learning model OFF: research/model.py didn't load (%s); momentum still paper-trades", paper.MODEL_ERROR)
    else:
        log.info("learning model: loaded; first training check about 2 minutes after start, then every 10 minutes")
    keep_mac_awake()
    threading.Thread(target=watchdog, daemon=True, name="watchdog").start()
    if markets:
        markets.start(stop, log)
    else:
        log.warning("other markets OFF: markets.py didn't load (%s)", MARKETS_ERROR)
    def backfill_loop():
        while not stop.is_set():
            backfill()
            if paper:
                try:
                    pdb = store.connect()
                    paper.ensure_expectation(pdb, log)
                    pdb.close()
                except Exception as e:
                    log.warning("paper trading: couldn't compute the backtest expectation (%s)", e)
            stop.wait(BACKFILL_EVERY)
    threading.Thread(target=backfill_loop, daemon=True).start()
    def retrain_loop():                  # learning model: retrain once a day on finished windows only
        stop.wait(120)                   # let the first backfill start
        while not stop.is_set():
            try:
                paper.retrain_if_due(log)
            except Exception:
                log.exception("learning model retrain FAILED (will try again in 10 minutes)")
            stop.wait(600)
    if paper:
        threading.Thread(target=retrain_loop, daemon=True).start()
    def pipeline_loop():                 # idea pipeline: test new ideas on training data, lock, verdicts (hourly)
        stop.wait(300)
        while not stop.is_set():
            try:
                pipeline.run_due(log)
            except Exception:
                log.exception("idea pipeline check FAILED (will try again in an hour)")
            stop.wait(3600)
    if pipeline:
        threading.Thread(target=pipeline_loop, daemon=True, name="pipeline").start()
    else:
        log.warning("idea pipeline OFF: research/pipeline.py didn't load (%s)", PIPELINE_ERROR)
    pool = ThreadPoolExecutor(max_workers=6)
    last_settle = last_candles = 0
    next_tick = time.time()
    last_wall, last_mono = time.time(), time.monotonic()
    while not stop.is_set():
        # Sleep check: the wall clock keeps going while the Mac sleeps, the monotonic clock doesn't.
        wall, mono = time.time(), time.monotonic()
        slept = (wall - last_wall) - (mono - last_mono)
        if slept > 60:
            log.warning("MAC WAS ASLEEP: no recording from %s to %s (%.0f min). See README: keep the Mac awake.",
                        fmt_clock(last_wall), fmt_clock(wall), slept / 60)
        elif wall - last_wall > 60:
            log.warning("STALLED: the recorder loop paused %.0f s without the Mac sleeping (slow network or busy Mac)", wall - last_wall)
        last_wall, last_mono = wall, mono
        _beat["mono"] = mono
        try:
            row = sample(db, pool)
            if paper:
                try:
                    for t in paper.step(db, row):
                        log.info("PAPER TRADE (no order) [%s]: %s at minute %d of 15 (%d min left), buy %s at %.1f¢ (decision ask %.1f¢)",
                                 t["name"], t["ticker"], t["minute"], 15 - t["minute"], t["side"].upper(), t["fill_ask"], t["decision_ask"])
                except Exception as e:
                    log.warning("paper trading step failed: %s", e)
            if pipeline:
                try:                         # locked pipeline ideas that trade BTC (no orders)
                    pipeline.step_live(db, "KXBTC15M", row["ts"], row.get("ticker"), row.get("yes_bid"), row.get("yes_ask"), log)
                except Exception as e:
                    log.warning("idea pipeline paper step failed: %s", e)
            if int(row["ts"]) % 60 < INTERVAL:
                log.info("BTC %s (%d/3 feeds) | %s YES %s/%s¢ target %s | %.0fs left",
                         f"{row['standin']:,.2f}" if row["standin"] else "—",
                         sum(1 for k in ("coinbase", "kraken", "bitstamp") if row[k]),
                         row["ticker"] or "no market", row["yes_bid"], row["yes_ask"], row["target"], row["secs_left"] or 0)
            now = time.time()
            if now - last_settle >= 60:
                last_settle = now
                settle(db)
                if paper:
                    try:
                        paper.maybe_notify(db, log)
                    except Exception as e:
                        log.warning("paper trading check failed: %s", e)
            if now - last_candles >= 300:
                last_candles = now
                refresh_recent_candles(db)
        except Exception:
            log.exception("loop error (continuing)")
        next_tick += INTERVAL
        if next_tick < time.time():          # fell behind (sleep, network stall): resync instead of bursting
            next_tick = time.time() + INTERVAL
        stop.wait(max(0, next_tick - time.time()))
    log.info("recorder stopped (signal %s, pid %d, started by %s)", stop_reason[0], os.getpid(), started_by())


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:      # only if Ctrl+C arrives before the signal handlers are set
        stop.set()
        print("\nStopped.")

"""Other Kalshi crypto 15-minute markets, recorded in the same format as BTC (KXBTC15M).

Each of these is one "price up in next 15 mins?" market per window with a target price, exactly like
KXBTC15M. Found on 2026-12-09 from Kalshi's series list (category Crypto, frequency fifteen_min), keeping
those with real trading. BCH, TON and ADA 15-minute series exist but had no open markets.

Hourly BTC (KXBTCD) is a ladder of ~190 above/below strikes per hour; we record the one strike closest to
BTC's price at the start of each hour, which turns it into the same up/down format (see HOURLY below).

Runs inside the recorder in its OWN threads with its OWN database connections, so nothing here can
slow down or break the BTC recording. Every 5 seconds: one Kalshi request for all markets' YES bid/ask
and one Kraken request for all coins' spot prices. Every minute: results of windows that just closed.
In the background: 14 days of settled windows, Kalshi's 1-minute history for each window, and 1-minute
candles of each coin (Coinbase + Kraken). Read-only: no orders, no Kalshi account.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import store

try:                                       # locked pipeline ideas paper-trade these markets too
    from research import pipeline
except Exception:
    pipeline = None

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
UA = {"User-Agent": "btc-dashboard-recorder", "Accept": "application/json"}
INTERVAL = 5
BACKFILL_DAYS = 14
BACKFILL_EVERY = 6 * 3600

# series -> (coin, Coinbase product, Kraken pair, how Kraken names it in replies)
MARKETS = {
    "KXETH15M":  ("ETH",  "ETH-USD",  "ETHUSD",  "ETH"),
    "KXSOL15M":  ("SOL",  "SOL-USD",  "SOLUSD",  "SOL"),
    "KXXRP15M":  ("XRP",  "XRP-USD",  "XRPUSD",  "XRP"),
    "KXDOGE15M": ("DOGE", "DOGE-USD", "XDGUSD",  "XDG"),
    "KXBNB15M":  ("BNB",  "BNB-USD",  "BNBUSD",  "BNB"),
    "KXZEC15M":  ("ZEC",  "ZEC-USD",  "ZECUSD",  "ZEC"),
    "KXHYPE15M": ("HYPE", "HYPE-USD", "HYPEUSD", "HYPE"),
    "KXNEAR15M": ("NEAR", "NEAR-USD", "NEARUSD", "NEAR"),
    # listed by Kalshi but with no open markets on 2026-12-10: recorded automatically once they open
    "KXBCH15M":  ("BCH",  "BCH-USD",  "BCHUSD",  "BCH"),
    "KXADA15M":  ("ADA",  "ADA-USD",  "ADAUSD",  "ADA"),
    "KXTON15M":  ("TON",  "TON-USD",  "TONUSD",  "TON"),
}
# Hourly BTC. Kalshi's KXBTCD is a ladder of ~190 "BTC at or above $X at the end of the hour?" markets per
# hour. We record ONE of them per hour - the strike closest to BTC's price when the hour starts - which makes
# it the same up/down format as the 15-minute markets, with a 60-minute window. Prices: the BTC tables.
HOURLY = "KXBTCD"
WINDOW_MINUTES = dict([(s, 15) for s in MARKETS] + [(HOURLY, 60), ("KXBTC15M", 15)])
LABELS = dict([("KXBTC15M", "BTC")] + [(s, v[0]) for s, v in MARKETS.items()] + [(HOURLY, "BTC hourly")])


# ---------------------------------------------------------------- helpers (copies of recorder.py's, no import cycle)
def get_json(url, timeout=10, tries=3):
    delay = 1.0
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if attempt == tries:
                    raise
                time.sleep(min(float(e.headers.get("Retry-After") or 5), 30))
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
    if m.get(key + "_dollars") not in (None, ""):
        return round(float(m[key + "_dollars"]) * 100, 2)
    return float(m[key]) if m.get(key) not in (None, "") else None


def fnum(v):
    return float(v) if v not in (None, "") else None


def series_of(ticker):
    return ticker.split("-")[0]


def upsert_window(db, m, now):
    s = series_of(m["ticker"])
    o, c = iso_ts(m["open_time"]), iso_ts(m["close_time"])
    result = m.get("result") if m.get("result") in ("yes", "no") else None
    db.execute("""INSERT INTO mwindows (series, open_ts, close_ts, ticker, target, settle_value, result, volume, updated)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                  ON CONFLICT(series, open_ts) DO UPDATE SET
                    ticker = excluded.ticker, close_ts = excluded.close_ts,
                    target = COALESCE(excluded.target, mwindows.target),
                    settle_value = COALESCE(excluded.settle_value, mwindows.settle_value),
                    result = COALESCE(excluded.result, mwindows.result),
                    volume = COALESCE(excluded.volume, mwindows.volume), updated = excluded.updated""",
               (s, o, c, m["ticker"], fnum(m.get("floor_strike")), fnum(m.get("expiration_value")), result,
                fnum(m.get("volume_fp") if m.get("volume_fp") is not None else m.get("volume")), now))
    return s, o, c


# ---------------------------------------------------------------- live: every 5 seconds
def current_ticker(series, now):
    j = get_json(f"{KALSHI}/markets?series_ticker={series}&status=open&limit=10", tries=2)
    ms = [m for m in j.get("markets", []) if iso_ts(m["close_time"]) > now]
    return min(ms, key=lambda m: iso_ts(m["close_time"])) if ms else None


def spot_prices():
    """All coins' last trade price on Kraken (plus BTC, for the hourly market), in one request. {coin: price}"""
    j = get_json("https://api.kraken.com/0/public/Ticker?pair=" + ",".join([v[2] for v in MARKETS.values()] + ["XBTUSD"]), tries=2)
    out = {}
    for key, v in (j.get("result") or {}).items():
        for coin, _cb, _pair, tag in list(MARKETS.values()) + [("BTC", None, None, "XBT")]:
            if tag in key and coin not in out:
                out[coin] = float(v["c"][0])
    return out


def hourly_atm(close_ts, btc, settled=False):
    """The KXBTCD market for the hour ending at close_ts whose strike is closest to the BTC price `btc`."""
    j = get_json(f"{KALSHI}/markets?series_ticker={HOURLY}&status={'settled' if settled else 'open'}&limit=1000"
                 f"&min_close_ts={close_ts}&max_close_ts={close_ts}", timeout=20, tries=2)
    ms = [m for m in j.get("markets", []) if iso_ts(m["close_time"]) == close_ts and iso_ts(m["open_time"]) == close_ts - 3600
          and m.get("floor_strike") not in (None, "") and m.get("strike_type") in ("greater", "greater_or_equal")]
    return min(ms, key=lambda m: abs(float(m["floor_strike"]) - btc)) if ms else None


def live_loop(stop, log):
    db = store.connect()
    cur = {}                       # series -> (ticker, open_ts, close_ts)
    retry = {}                     # series -> don't look for its current market again before this time
    spot = {}
    last_settle = 0
    next_tick = time.time()
    fails = 0
    log.info("other markets: recording %s every %d seconds", ", ".join(LABELS[s] for s in MARKETS), INTERVAL)
    while not stop.is_set():
        try:
            now = int(time.time())
            try:
                spot = spot_prices()
            except Exception as e:
                spot = {}
                log.warning("other markets: Kraken spot prices failed: %s", e)
            for s in MARKETS:      # find the current window's ticker when it rolls over (once per 15 minutes)
                if (s not in cur or cur[s][2] <= now) and now >= retry.get(s, 0):
                    try:
                        m = current_ticker(s, now)
                        if m:
                            cur[s] = (m["ticker"], iso_ts(m["open_time"]), iso_ts(m["close_time"]))
                        else:      # no open market: soon if it was active, else every 15 minutes (BCH/ADA/TON)
                            retry[s] = now + (60 if s in cur else 900)
                            cur.pop(s, None)
                    except Exception as e:
                        retry[s] = now + 60
                        log.warning("other markets: %s current market failed: %s", s, e)
            hour_end = (now // 3600 + 1) * 3600
            if (HOURLY not in cur or cur[HOURLY][2] <= now) and now >= retry.get(HOURLY, 0) and spot.get("BTC"):
                try:               # once per hour: the strike nearest BTC's price as the hour starts
                    m = hourly_atm(hour_end, spot["BTC"])
                    if m:
                        cur[HOURLY] = (m["ticker"], iso_ts(m["open_time"]), iso_ts(m["close_time"]))
                    else:
                        retry[HOURLY] = now + 120
                except Exception as e:
                    retry[HOURLY] = now + 120
                    log.warning("other markets: hourly BTC market failed: %s", e)
            if cur:
                j = get_json(f"{KALSHI}/markets?tickers={','.join(v[0] for v in cur.values())}", tries=2)
                rows = []
                for m in j.get("markets", []):
                    s, o, c = upsert_window(db, m, now)
                    if (s not in MARKETS and s != HOURLY) or c <= now:
                        continue
                    ya = cents(m, "yes_ask")
                    rows.append((s, now, m["ticker"], cents(m, "yes_bid"), ya,
                                 fnum(m.get("volume_fp") if m.get("volume_fp") is not None else m.get("volume")),
                                 fnum(m.get("floor_strike")), c - time.time(), spot.get(MARKETS[s][0] if s in MARKETS else "BTC")))
                    if o + 60 <= now < o + 120 and ya is not None:
                        db.execute("UPDATE mwindows SET yes_open = ? WHERE series = ? AND open_ts = ? AND yes_open IS NULL", (ya, s, o))
                db.executemany("INSERT OR REPLACE INTO msamples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
                db.commit()
                if pipeline:
                    for r in rows:     # locked pipeline ideas paper-trade these markets (no orders)
                        try:
                            pipeline.step_live(db, r[0], r[1], r[2], r[3], r[4], log)
                        except Exception as e:
                            log.warning("idea pipeline paper step (%s) failed: %s", LABELS.get(r[0], r[0]), e)
            if now - last_settle >= 60:
                last_settle = now
                settle(db, now)
            if fails:
                log.info("other markets: recording again")
            fails = 0
        except Exception as e:
            fails += 1
            if fails in (1, 10) or fails % 100 == 0:
                log.warning("other markets: sample failed (%d in a row): %s", fails, e)
        next_tick += INTERVAL
        if next_tick < time.time():
            next_tick = time.time() + INTERVAL
        stop.wait(max(0, next_tick - time.time()))
    db.close()


def settle(db, now):
    """Results for windows that closed in the last 2 days and aren't settled yet, 50 per request."""
    todo = [r[0] for r in db.execute("SELECT ticker FROM mwindows WHERE result IS NULL AND close_ts <= ? AND close_ts > ? "
                                     "ORDER BY close_ts DESC LIMIT 200", (now - 20, now - 2 * 86400))]
    for i in range(0, len(todo), 50):
        j = get_json(f"{KALSHI}/markets?tickers={','.join(todo[i:i + 50])}", tries=2)
        for m in j.get("markets", []):
            upsert_window(db, m, now)
        db.commit()


# ---------------------------------------------------------------- background: history
def candles_coinbase(product, start=None, end=None):
    q = "granularity=60"
    if start:
        f = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        q += f"&start={f(start)}&end={f(end)}"
    j = get_json(f"https://api.exchange.coinbase.com/products/{product}/candles?{q}", timeout=15)
    return [(int(t), float(o), float(h), float(l), float(c)) for t, l, h, o, c, _v in j]


def candles_kraken(pair):
    j = get_json(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=1", timeout=15)
    k = next(k for k in j["result"] if k != "last")
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in j["result"][k]]


def save_candles(db, coin, exchange, rows, now):
    rows = [r for r in rows if r[0] + 60 <= now]          # completed minutes only
    db.executemany("INSERT OR REPLACE INTO mcandles1m VALUES (?, ?, ?, ?, ?, ?, ?)", [(coin, exchange, *r) for r in rows])
    db.commit()


def recent_candles(db, stop, log):
    now = int(time.time())
    for coin, product, pair, _tag in MARKETS.values():
        if stop.is_set():
            return
        for ex, fn in (("coinbase", lambda: candles_coinbase(product)), ("kraken", lambda: candles_kraken(pair))):
            try:
                save_candles(db, coin, ex, fn(), now)
            except Exception as e:
                log.warning("other markets: recent %s %s candles failed: %s", coin, ex, e)
            time.sleep(0.3)


def kalshi_minutes(db, stop, log, batch=24):
    todo = db.execute("SELECT w.series, w.open_ts, w.close_ts, w.ticker FROM mwindows w LEFT JOIN mkalshi1m_fetched f "
                      "ON f.series = w.series AND f.open_ts = w.open_ts WHERE f.open_ts IS NULL AND w.close_ts <= ? "
                      "AND w.result IS NOT NULL ORDER BY w.open_ts", (int(time.time()) - 60,)).fetchall()
    if not todo:
        return 0
    log.info("other markets: fetching Kalshi 1-minute history for %d windows", len(todo))
    d = lambda v: round(float(v) * 100, 2) if v not in (None, "") else None
    chunks, cur = [], []
    for w in todo:                                  # Kalshi allows 10,000 candles (markets x minutes) per request
        trial = cur + [w]
        if cur and (len(trial) > batch or len(trial) * ((max(x[2] for x in trial) - trial[0][1]) // 60 + 2) > 9000):
            chunks.append(cur)
            trial = [w]
        cur = trial
    if cur:
        chunks.append(cur)
    done = 0
    for chunk in reversed(chunks):                  # newest first
        if stop.is_set():
            break
        by = {t: (s, o, c) for s, o, c, t in chunk}
        try:
            j = get_json(f"{KALSHI}/markets/candlesticks?market_tickers={','.join(by)}&start_ts={min(x[1] for x in chunk)}"
                         f"&end_ts={max(x[2] for x in chunk)}&period_interval=1", timeout=30)
        except Exception as e:
            log.warning("other markets: Kalshi 1-minute history batch failed (%s); pausing 30 s, the rest is retried later", e)
            stop.wait(30)
            continue
        now = int(time.time())
        for m in j.get("markets", []):
            s, o, c = by.get(m.get("market_ticker"), (None, None, None))
            if s is None:
                continue
            rows = [(s, o, k["end_period_ts"], d((k.get("yes_bid") or {}).get("close_dollars")),
                     d((k.get("yes_ask") or {}).get("close_dollars")), d((k.get("price") or {}).get("close_dollars")),
                     fnum(k.get("volume_fp")), fnum(k.get("open_interest_fp")))
                    for k in m.get("candlesticks", []) if o < k.get("end_period_ts", 0) <= c]
            db.executemany("INSERT OR REPLACE INTO mkalshi1m VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
            db.execute("INSERT OR REPLACE INTO mkalshi1m_fetched VALUES (?, ?, ?, ?)", (s, o, len(rows), now))
            first = next((r for r in rows if r[2] == o + 60), None)
            if first and first[4] is not None:
                db.execute("UPDATE mwindows SET yes_open = ? WHERE series = ? AND open_ts = ? AND yes_open IS NULL", (first[4], s, o))
            done += 1
        db.commit()
        stop.wait(2.0)                              # gentle: the BTC recorder shares Kalshi's rate limit
    log.info("other markets: Kalshi 1-minute history saved for %d windows", done)
    return done


def backfill(db, stop, log, days=BACKFILL_DAYS):
    now = int(time.time())
    since = (now - days * 86400) // 60 * 60
    n = 0
    for s in MARKETS:                               # 1) settled windows
        cursor = ""
        while not stop.is_set():
            try:
                j = get_json(f"{KALSHI}/markets?series_ticker={s}&status=settled&limit=1000&min_close_ts={since}"
                             + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else ""), timeout=30)
            except Exception as e:
                log.warning("other markets: %s settled windows failed (%s)", s, e)
                break
            for m in j.get("markets", []):
                upsert_window(db, m, now)
                n += 1
            db.commit()
            cursor = j.get("cursor") or ""
            if not cursor or not j.get("markets"):
                break
            time.sleep(0.5)
        time.sleep(0.5)
    log.info("other markets: %d settled windows checked", n)
    try:
        backfill_hourly(db, stop, log, since, now)
    except Exception as e:
        log.warning("other markets: hourly BTC backfill failed (%s); will retry later", e)
    for coin, product, _pair, _tag in MARKETS.values():   # 2) coin candles, skipping stretches already stored
        for a in range(since, now, 300 * 60):
            if stop.is_set():
                return
            have = db.execute("SELECT COUNT(*) FROM mcandles1m WHERE coin = ? AND exchange = 'coinbase' AND ts >= ? AND ts < ?",
                              (coin, a, a + 18000)).fetchone()[0]
            if have < 280:
                try:
                    save_candles(db, coin, "coinbase", candles_coinbase(product, a, a + 300 * 60 - 60), now)
                except Exception as e:
                    log.warning("other markets: %s candles failed (%s)", coin, e)
                time.sleep(0.35)
    log.info("other markets: coin 1-minute candles done")
    kalshi_minutes(db, stop, log)                   # 3) Kalshi's minute history


def backfill_hourly(db, stop, log, since, now):
    """Past hours: the settled KXBTCD market whose strike was closest to BTC one minute into the hour."""
    have = {r[0] for r in db.execute("SELECT close_ts FROM mwindows WHERE series = ?", (HOURLY,))}
    done = 0
    for close in range((since // 3600 + 1) * 3600, now - 120, 3600):
        if stop.is_set() or close in have:
            continue
        o = close - 3600
        px = [r[0] for r in db.execute("SELECT c FROM candles1m WHERE ts = ?", (o,))]   # the minute o..o+60, i.e. BTC at o+60
        if not px:
            continue
        btc = sorted(px)[len(px) // 2]
        try:
            m = hourly_atm(close, btc, settled=True)
        except Exception as e:
            log.warning("other markets: hourly BTC %s failed (%s); pausing 30 s, retried at the next backfill",
                        time.strftime("%b %d %H:%M", time.gmtime(close)), e)
            stop.wait(30)
            continue
        if m:
            upsert_window(db, m, now)
            db.commit()
            done += 1
        stop.wait(2.0)                              # gentle: each reply is ~190 strikes, and live recording shares the limit
    if done:
        log.info("other markets: hourly BTC: %d past hours added", done)


def history_loop(stop, log):
    stop.wait(90)                                   # let the BTC backfill go first
    last_backfill = 0
    while not stop.is_set():
        db = store.connect()
        try:
            recent_candles(db, stop, log)           # first: fills the coin prices missed while the recorder was off
            if time.time() - last_backfill >= BACKFILL_EVERY:
                last_backfill = time.time()
                backfill(db, stop, log)
            else:
                kalshi_minutes(db, stop, log)       # windows that settled since
        except Exception:
            log.exception("other markets: history step failed (continuing)")
        finally:
            db.close()
        stop.wait(300)


def start(stop, log):
    import threading
    threading.Thread(target=live_loop, args=(stop, log), daemon=True, name="markets-live").start()
    threading.Thread(target=history_loop, args=(stop, log), daemon=True, name="markets-history").start()

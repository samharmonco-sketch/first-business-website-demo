"""Database layout and the stand-in price calculation, shared by recorder.py and server.py.

The database is a single SQLite file, recorder.db, next to this file.

Stand-in price at a moment B (a window's open or close) copies how Kalshi settles
KXBTC15M: the average BTC price over the 60 seconds before B.
  1. If the recorder has 5-second samples for that minute (at least 6 of the 12),
     it is the average of the per-sample median across Coinbase, Kraken and Bitstamp.
  2. Otherwise it falls back to 1-minute candles: for each exchange the minute's
     typical price (open+high+low+close)/4, then the median across exchanges.
"""
import os
import sqlite3
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "recorder.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (          -- one row every 5 seconds
  ts        INTEGER PRIMARY KEY,              -- unix seconds
  coinbase  REAL, kraken REAL, bitstamp REAL, -- BTC/USD last price per exchange
  standin   REAL,                             -- median of the three
  ticker    TEXT,                             -- current KXBTC15M market
  yes_bid   REAL, yes_ask REAL,               -- cents
  volume    REAL,                             -- contracts traded in this market so far
  target    REAL,                             -- Kalshi's price to beat
  secs_left REAL                              -- seconds until the window closes
);
CREATE TABLE IF NOT EXISTS candles1m (        -- 1-minute candles, for history before/between samples
  ts INTEGER, exchange TEXT, o REAL, h REAL, l REAL, c REAL,
  PRIMARY KEY (ts, exchange)
);
CREATE TABLE IF NOT EXISTS windows (          -- one row per 15-minute Kalshi market
  open_ts      INTEGER PRIMARY KEY,
  close_ts     INTEGER,
  ticker       TEXT,
  target       REAL,                          -- Kalshi floor_strike
  settle_value REAL,                          -- Kalshi expiration_value (official 60-s average)
  result       TEXT,                          -- 'yes' (Up) / 'no' (Down) once settled
  yes_open     REAL,                          -- YES ask (cents) one minute after open
  yes_open_src TEXT,                          -- 'live' (recorder) or 'kalshi-1m' (backfilled)
  volume       REAL,
  si_open      REAL, si_close REAL,           -- stand-in 60-s averages at open and close
  si_src       TEXT,                          -- 'samples' or '1m' (how si_close was computed)
  updated      INTEGER
);
CREATE INDEX IF NOT EXISTS windows_close ON windows(close_ts);
CREATE TABLE IF NOT EXISTS kalshi1m (         -- Kalshi's own 1-minute history for each window (for research)
  open_ts INTEGER,                            -- the window
  ts      INTEGER,                            -- end of the minute (unix seconds); prices are as of this moment
  yes_bid REAL, yes_ask REAL,                 -- closing YES bid/ask of that minute (cents)
  price   REAL,                               -- last traded YES price (cents), if any
  volume  REAL, open_interest REAL,
  PRIMARY KEY (open_ts, ts)
);
CREATE TABLE IF NOT EXISTS kalshi1m_fetched (open_ts INTEGER PRIMARY KEY, n INTEGER, fetched INTEGER);
CREATE TABLE IF NOT EXISTS calls (            -- "My calls": one Up/Down call per window, locked once made
  open_ts      INTEGER PRIMARY KEY,           -- the window called (one call per window)
  close_ts     INTEGER,
  ticker       TEXT,
  call         TEXT NOT NULL,                 -- 'up' or 'down'
  made_ts      REAL NOT NULL,                 -- when the call was made (unix seconds)
  secs_left    REAL,                          -- seconds left in the window at that moment
  yes_bid      REAL, yes_ask REAL,            -- Kalshi YES bid/ask (cents) fetched at the moment of the call
  target       REAL,                          -- Kalshi price to beat
  standin      REAL,                          -- dashboard's BTC stand-in at the moment of the call
  result       TEXT,                          -- Kalshi's official 'yes'/'no' once settled
  settle_value REAL
);
-- Other Kalshi crypto 15-minute markets (ETH, SOL, ...), recorded by markets.py in the same format as BTC.
-- BTC stays in the tables above; these add a `series` column (e.g. 'KXETH15M').
CREATE TABLE IF NOT EXISTS mwindows (
  series TEXT, open_ts INTEGER, close_ts INTEGER, ticker TEXT,
  target REAL, settle_value REAL, result TEXT, volume REAL, yes_open REAL, updated INTEGER,
  PRIMARY KEY (series, open_ts)
);
CREATE TABLE IF NOT EXISTS msamples (         -- every 5 seconds, per market
  series TEXT, ts INTEGER, ticker TEXT, yes_bid REAL, yes_ask REAL, volume REAL, target REAL, secs_left REAL,
  spot REAL,                                  -- the coin's price on Kraken at that moment ($)
  PRIMARY KEY (series, ts)
);
CREATE TABLE IF NOT EXISTS mkalshi1m (        -- Kalshi's 1-minute history per window, like kalshi1m
  series TEXT, open_ts INTEGER, ts INTEGER, yes_bid REAL, yes_ask REAL, price REAL, volume REAL, open_interest REAL,
  PRIMARY KEY (series, open_ts, ts)
);
CREATE TABLE IF NOT EXISTS mkalshi1m_fetched (series TEXT, open_ts INTEGER, n INTEGER, fetched INTEGER, PRIMARY KEY (series, open_ts));
CREATE TABLE IF NOT EXISTS mcandles1m (       -- 1-minute candles of each coin, like candles1m
  coin TEXT, exchange TEXT, ts INTEGER, o REAL, h REAL, l REAL, c REAL,
  PRIMARY KEY (coin, exchange, ts)
);
"""

# Kalshi trading fee per contract, in dollars: 0.07 x price x (1 - price), rounded UP to the next cent.
# (Kalshi's standard taker fee for most markets. Change FEE_RATE if your fee schedule differs.)
FEE_RATE = 0.07


def connect(path=DB_PATH, readonly=False):
    if readonly:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    else:
        db = sqlite3.connect(path, timeout=30)
        db.execute("PRAGMA journal_mode=WAL")   # lets the dashboard read while the recorder writes
        db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(SCHEMA)
    db.execute("PRAGMA busy_timeout=10000")
    return db


def standin_at(db, boundary):
    """Stand-in 60-second average price just before `boundary` (unix seconds). Returns (price, source)."""
    rows = [r[0] for r in db.execute(
        "SELECT standin FROM samples WHERE ts >= ? AND ts < ? AND standin IS NOT NULL", (boundary - 60, boundary))]
    if len(rows) >= 6:
        return sum(rows) / len(rows), "samples"
    typ = [r[0] for r in db.execute(
        "SELECT (o + h + l + c) / 4 FROM candles1m WHERE ts = ?", (boundary - 60,))]
    if typ:
        return statistics.median(typ), "1m"
    return None, None


def compute_standins(db, now, recompute_after=None):
    """Fill si_open/si_close for closed windows that are missing them (or only have the 1-minute
    fallback while 5-second samples now exist). Returns how many windows were updated."""
    rows = db.execute(
        "SELECT open_ts, close_ts, si_src FROM windows WHERE close_ts <= ? AND (si_close IS NULL OR si_src = '1m')",
        (now - 5,)).fetchall()
    n = 0
    for open_ts, close_ts, src in rows:
        o, _ = standin_at(db, open_ts)
        c, csrc = standin_at(db, close_ts)
        if c is None or (src == "1m" and csrc == "1m"):
            continue
        db.execute("UPDATE windows SET si_open = ?, si_close = ?, si_src = ?, updated = ? WHERE open_ts = ?",
                   (o, c, csrc, now, open_ts))
        n += 1
    db.commit()
    return n


def windows_payload(db):
    """Closed windows with a stand-in, oldest first, as compact rows for the dashboard."""
    cols = ["t", "ticker", "o", "c", "target", "settle", "result", "yes_open", "volume", "src"]
    rows = db.execute(
        "SELECT open_ts * 1000, ticker, si_open, si_close, target, settle_value, result, yes_open, volume, si_src "
        "FROM windows WHERE si_open IS NOT NULL AND si_close IS NOT NULL ORDER BY open_ts").fetchall()
    return {"cols": cols, "rows": rows}


def status_payload(db, now):
    last = db.execute("SELECT MAX(ts), COUNT(*) FROM samples").fetchone()
    w = db.execute("SELECT COUNT(*), MIN(open_ts), SUM(result IS NOT NULL), SUM(yes_open IS NOT NULL) FROM windows "
                   "WHERE si_close IS NOT NULL").fetchone()
    return {
        "last_sample": last[0], "samples": last[1], "seconds_since_sample": (now - last[0]) if last[0] else None,
        "recorder_live": bool(last[0] and now - last[0] < 30),
        "windows": w[0], "first_window": w[1], "settled": w[2] or 0, "with_yes_open": w[3] or 0,
        "coverage": coverage_payload(db, now),
        "uptime": uptime_payload(db, now),
    }


def uptime_payload(db, now):
    """Share of the time the recorder was really recording (5-second samples saved / samples possible),
    measured against time that has passed: today since midnight Eastern, and the last 7 days
    (or since the very first sample, if that is more recent)."""
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        d = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
        midnight = int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    except Exception:
        midnight = now - now % 86400
    first = db.execute("SELECT MIN(ts) FROM samples").fetchone()[0]
    def pct(start):
        start = max(start, first or now)
        span = now - start
        if span < 60:
            return None
        n = db.execute("SELECT COUNT(*) FROM samples WHERE ts >= ? AND ts <= ?", (start, now)).fetchone()[0]
        return round(min(100.0, 100 * n * 5 / span), 1)
    week_from = max(now - 7 * 86400, first or now)
    return {"today_pct": pct(midnight), "week_pct": pct(now - 7 * 86400), "week_from": week_from,
            "week_full": week_from <= now - 7 * 86400 + 3600, "warn_below": 95}


# ---------- My calls ----------
def fee_cents(price_cents):
    import math
    p = price_cents / 100
    return math.ceil(round(FEE_RATE * p * (1 - p) * 100, 6))


def score_call(call, yes_bid, yes_ask, result):
    """Paper trade: buy 1 contract of the called side at the real ask at the moment of the call.
    Up = buy YES at the YES ask. Down = buy NO at the NO ask (100 - YES bid).
    Returns (won, price_cents, fee_cents, pnl_cents); price/fee/pnl are None when there was nothing to buy."""
    won = None if result not in ("yes", "no") else (call == "up") == (result == "yes")
    price = yes_ask if call == "up" else (100 - yes_bid if yes_bid is not None else None)
    if price is None or not (0 < price < 100):     # empty book: nobody was selling that side
        return won, None, None, None
    fee = fee_cents(price)
    pnl = None if won is None else (100 - price - fee if won else -price - fee)
    return won, price, fee, pnl


def fill_call_results(db):
    """Copy Kalshi results from the windows table (filled by the recorder) into calls. Returns calls still open."""
    db.execute("""UPDATE calls SET result = (SELECT w.result FROM windows w WHERE w.open_ts = calls.open_ts),
                  settle_value = (SELECT w.settle_value FROM windows w WHERE w.open_ts = calls.open_ts)
                  WHERE result IS NULL AND EXISTS (SELECT 1 FROM windows w WHERE w.open_ts = calls.open_ts AND w.result IS NOT NULL)""")
    db.commit()
    return db.execute("SELECT open_ts, ticker FROM calls WHERE result IS NULL ORDER BY open_ts").fetchall()


CALL_COLS = ["t", "ticker", "call", "made", "secs_left", "yes_bid", "yes_ask", "target", "standin",
             "result", "settle", "won", "price", "fee", "pnl"]


def calls_payload(db):
    rows = []
    for (open_ts, ticker, call, made, left, yb, ya, target, standin, result, settle) in db.execute(
            "SELECT open_ts, ticker, call, made_ts, secs_left, yes_bid, yes_ask, target, standin, result, settle_value "
            "FROM calls ORDER BY open_ts"):
        won, price, fee, pnl = score_call(call, yb, ya, result)
        rows.append([open_ts * 1000, ticker, call, round(made * 1000), left, yb, ya, target, standin,
                     result, settle, won, price, fee, pnl])
    return {"cols": CALL_COLS, "rows": rows, "fee_rate": FEE_RATE}


def calls_csv(db):
    import csv
    import io
    from datetime import datetime, timezone
    try:
        from zoneinfo import ZoneInfo
        tz, tzname = ZoneInfo("America/New_York"), "ET"
    except Exception:
        tz, tzname = timezone.utc, "UTC"
    fmt = lambda ts: datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M:%S")
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([f"window_open_{tzname}", "ticker", "my_call", f"called_at_{tzname}", "seconds_left",
                "yes_bid_cents", "yes_ask_cents", "price_paid_cents", "fee_cents", "kalshi_target", "standin_at_call",
                "kalshi_result", "kalshi_settle_value", "right", "paper_profit_cents"])
    for r in calls_payload(db)["rows"]:
        t, ticker, call, made, left, yb, ya, target, standin, result, settle, won, price, fee, pnl = r
        w.writerow([fmt(t / 1000), ticker, call.upper(), fmt(made / 1000), round(left or 0),
                    yb, ya, price, fee, target, standin,
                    {"yes": "UP", "no": "DOWN"}.get(result, "pending"), settle,
                    "" if won is None else ("yes" if won else "no"), pnl])
    return out.getvalue()


def coverage_payload(db, now):
    """How many days have (nearly) full 5-second data: at least 95% of a day's 17,280 samples, by Eastern-time date."""
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        tz = ZoneInfo("America/New_York")
        day_of = lambda ts: datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")
    except Exception:
        import time as _t
        day_of = lambda ts: _t.strftime("%Y-%m-%d", _t.gmtime(ts))
    per_day = {}
    for hour, n in db.execute("SELECT ts / 3600, COUNT(*) FROM samples GROUP BY ts / 3600"):  # ET offsets are whole hours
        d = day_of(hour * 3600)
        per_day[d] = per_day.get(d, 0) + n
    today = day_of(now)
    full = sorted(d for d, n in per_day.items() if d != today and n >= 0.95 * 17280)
    return {"full_days": len(full), "days_with_samples": len(per_day),
            "today_pct": round(100 * per_day.get(today, 0) / 17280, 1),
            "partial_days": sum(1 for d, n in per_day.items() if d != today and n < 0.95 * 17280)}

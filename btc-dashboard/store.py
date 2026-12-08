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
"""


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
    }

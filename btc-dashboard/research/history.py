#!/usr/bin/env python3
"""Build a long-history database for research (default: 90 days, or as far back as Kalshi's
KXBTC15M markets go), in a SEPARATE file so recorder.db and its holdout ledger stay untouched.

  python3 research/history.py                 builds/extends ../history.db (takes ~15-25 minutes the first time)
  python3 research/history.py --days 60
  python3 research/lab.py starters --db history.db

It downloads the same things the recorder backfills: 1-minute BTC prices (Coinbase, Bitstamp),
settled Kalshi windows with their official results, and Kalshi's minute-by-minute YES bid/ask.
Safe to re-run: it only fetches what's missing.
"""
import argparse
import logging
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import recorder  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--days", type=int, default=90)
ap.add_argument("--db", default=os.path.join(os.path.dirname(HERE), "history.db"))
a = ap.parse_args()
recorder.log.setLevel(logging.INFO)
recorder.log.addHandler(logging.StreamHandler())
print(f"Building {a.db} with up to {a.days} days of history…")
recorder.backfill(days=a.days, path=a.db)
import store  # noqa: E402
db = store.connect(a.db)
n, lo, hi = db.execute("SELECT COUNT(*), MIN(open_ts), MAX(open_ts) FROM windows WHERE result IS NOT NULL").fetchone()
k = db.execute("SELECT COUNT(*) FROM kalshi1m_fetched").fetchone()[0]
import time  # noqa: E402
print(f"Done: {n} settled windows ({time.strftime('%b %d', time.localtime(lo))} to {time.strftime('%b %d', time.localtime(hi))}), "
      f"Kalshi minute history for {k}.")

# BTC 15-minute dashboard (KXBTC15M)

Read-only. It shows prices and Kalshi market data; it never places orders and needs no Kalshi account.

| File | What it does |
|---|---|
| `index.html` | The dashboard page |
| `server.py` | Serves the page at http://localhost:8000, fetches Kalshi data for it, and reads the recorder database |
| `recorder.py` | Background recorder: saves prices and Kalshi data every 5 seconds to `recorder.db` |
| `store.py` | Database layout and the stand-in price calculation (used by both of the above) |
| `install-mac.sh` / `uninstall-mac.sh` | Start or stop the recorder automatically on a Mac |

## View the dashboard

```
python3 server.py
```

Your browser opens http://localhost:8000. Leave the Terminal window open; Ctrl+C stops it.

## Keep the recorder running on a Mac (24/7, survives restarts)

1. Move this folder into your home folder. macOS doesn't let background programs read Desktop, Documents, Downloads or iCloud Drive:
   ```
   mv ~/Downloads/btc-dashboard ~/btc-dashboard
   ```
2. Install it as a background service (once):
   ```
   bash ~/btc-dashboard/install-mac.sh
   ```
   It starts right away, starts again every time you log in, and restarts itself if it ever stops.
3. Stop the Mac from sleeping while plugged in: System Settings → Battery → Options → turn on
   "Prevent automatic sleeping on power adapter when the display is off". (A Mac records nothing while asleep or
   with the lid closed. The recorder fills those gaps from 1-minute history when it wakes, but 5-second samples
   for that time are lost.)

Check that it's working:

```
tail -f ~/btc-dashboard/recorder.log
```

A new `BTC … (3/3 feeds) | KXBTC15M-… YES …` line appears every minute (Ctrl+C stops watching, not the recorder).
On the dashboard, the header badge says **RECORDER LIVE**.

Stop it for good: `bash ~/btc-dashboard/uninstall-mac.sh` (your data in `recorder.db` is kept).

If you move the folder after installing, run `install-mac.sh` again from the new place.

## What gets recorded

- **Every 5 seconds** (`samples` table): Coinbase, Kraken and Bitstamp prices, their median (the stand-in), the
  current KXBTC15M market, YES bid and ask (¢), volume, target and seconds left.
- **Every window** (`windows` table): Kalshi target, official settlement value and result, YES ask one minute after
  open, and the stand-in 60-second averages at open and close.
- **On start and every 6 hours**: 14 days of 1-minute exchange prices, settled Kalshi windows and YES-at-open,
  filling any gaps.

The stand-in copies how Kalshi settles: the average price over the 60 seconds before the window opens or closes.
It uses the 5-second samples when they exist, otherwise 1-minute prices.

Storage grows by about 2 MB per day. Errors are logged to `recorder.log` (rotated at 1 MB, 3 old files kept);
crashes before logging starts go to `recorder-crash.log`.

## Troubleshooting

- **Badge says RECORDER STOPPED**: the recorder isn't running. Check `recorder.log` and `recorder-crash.log`, then
  run `bash ~/btc-dashboard/install-mac.sh` again.
- **"Python can't make secure (HTTPS) connections"**: open Applications → Python 3.x → double-click
  `Install Certificates.command`.
- **Badge says NO RECORDER**: `recorder.db` doesn't exist yet. Start the recorder (above).

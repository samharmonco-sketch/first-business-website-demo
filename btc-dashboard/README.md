# BTC 15-minute dashboard (KXBTC15M)

Read-only. It shows prices and Kalshi market data; it never places orders and needs no Kalshi account.

| File | What it does |
|---|---|
| `index.html` | The dashboard page |
| `server.py` | Serves the page at http://localhost:8000, fetches Kalshi data for it, and reads the recorder database |
| `recorder.py` | Background recorder: saves prices and Kalshi data every 5 seconds to `recorder.db` |
| `store.py` | Database layout and the stand-in price calculation (used by both of the above) |
| `install-mac.sh` / `uninstall-mac.sh` | Start or stop the recorder automatically on a Mac |
| `status-mac.sh` | Shows whether the background recorder is running |
| `research/` | Research lab: calibration, backtests with honesty rules. See `research/README.md` |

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
   It starts right away, keeps running after you quit Terminal, starts again every time you log in, and restarts
   itself within 30 seconds if it ever stops. It ends by printing **OK: the recorder is running in the background**.
   If it prints anything else, follow what it says (usually: System Settings → General → Login Items & Extensions →
   turn on `python3` under "Allow in the Background").
3. **Keep the Mac awake.** While the recorder runs, it stops the Mac from idle-sleeping (it runs `caffeinate`
   tied to its own process; that ends the moment the recorder stops). Three things still stop recording:
   - **Closing the lid.** A closed laptop sleeps anyway, unless it's on the charger with an external display.
   - **Battery settings.** Make the Mac stay awake on the charger even with the screen off: System Settings →
     Battery → Options → turn on "Prevent automatic sleeping on power adapter when the display is off".
     Or in Terminal, once: `sudo pmset -c sleep 0` (asks for your Mac password; `-c` means on the charger only).
   - **Power cuts.** Have the Mac start again after a power cut: `sudo pmset -a autorestart 1`.

   A Mac records nothing while asleep. The recorder fills those gaps from 1-minute history when it wakes, but
   the 5-second samples for that time are lost. For true 24/7, see [CLOUD-PLAN.md](CLOUD-PLAN.md).

Check that it's working:

```
bash ~/btc-dashboard/status-mac.sh
```

It should say **RUNNING**, "Last sample saved N seconds ago" (under 30), **Keep-awake: ON** and **Watchdog: ON**.

**When was it running, and why did it stop?**

```
python3 ~/btc-dashboard/diagnose.py
```

It lists the last 48 hours (`--hours 168` for a week) as recording / not recording. Each gap gets its cause:
- **Mac asleep**, with macOS's reason: idle, lid closed;
- **stopped**, with the signal (log out, shutdown, Ctrl+C);
- **crashed / force-quit**;
- **stuck** (restarted by the recorder's watchdog);
- **network trouble**.

It reads `recorder.db`, `recorder.log` and macOS's own sleep log (`pmset -g log`).

**Notifications.** A small watchdog (installed with the recorder, runs every 2 minutes) shows a macOS
notification if recording stops for more than 5 minutes. After the Mac wakes up, you get one notification
saying how long it missed and why. Test it with `python3 ~/btc-dashboard/watchdog.py --test`.

**Uptime on the dashboard.** Under the RECORDER LIVE badge: the share of time it really recorded, for today
(since midnight Eastern) and for the last 7 days. It turns red with ⚠ below 95%.

To watch the log live:

```
tail -f ~/btc-dashboard/recorder.log
```

A new `BTC … (3/3 feeds) | KXBTC15M-… YES …` line appears every minute (Ctrl+C stops watching, not the recorder).
On the dashboard, the header badge says **RECORDER LIVE**.

Stop it for good: `bash ~/btc-dashboard/uninstall-mac.sh` (your data in `recorder.db` is kept).

If you move the folder after installing, run `install-mac.sh` again from the new place.

Don't also start `python3 recorder.py` by hand while the service is installed. If you do, the background copy
waits and takes over as soon as the hand-started one stops (only one recorder writes at a time). Every start
and stop is logged with who started it (`started by launchd` = the background service) and the signal that stopped it.

## My calls (test whether you can predict a window)

On the dashboard (with `server.py` running), click **▲ Up** or **▼ Down** in the Current window panel. One call
per window, and it locks the moment you click. The server fetches Kalshi's YES bid/ask at that moment and saves
your call, the time, the time left and those prices in `recorder.db` (the `calls` table), so calls survive
refreshes and restarts.

When the window settles, the call is scored against Kalshi's official result. The **My calls** panel shows your
win rate, paper profit, the break-even win rate at the prices you got, your win rate by time left, and a running
profit line. **Export CSV** downloads every call.

How paper profit works: you "buy" 1 contract of your side at the real ask when you clicked: Up buys YES at the
YES ask, Down buys NO at the NO ask (100¢ − YES bid). A right call pays $1. Kalshi's trading fee is subtracted:
7% × price × (1 − price) per contract, rounded up to the next cent (Kalshi's standard fee; change `FEE_RATE` in
`store.py` if yours differs). If nobody was selling your side (ask of 100¢), the call still counts for win rate but
not for profit.

Fewer than about 200 calls tells you almost nothing: at 50 calls a pure coin flip lands anywhere from 36% to 64%.
The panel shows that range for your number of calls, so a lucky streak doesn't fool you.

## Research lab

`research/` tests whether any rule could beat these markets after fees. It uses training data, a one-time holdout test
and a no-look-ahead check. Start with `research/README.md`. On the dashboard, click **RESEARCH LAB ↗** (next to the title).

- **Weekly report:** `python3 weekly.py` prints a plain-English summary (uptime and gaps, paper trades vs expected,
  your calls vs break-even, calibration in every market and what changed since last week, the idea pipeline, what was
  learned) and saves it to the knowledge log.
- **Idea pipeline:** `python3 research/pipeline.py` lists every strategy idea: written down first, tested on training
  data only, and locked for live paper trading only if it passes. The recorder runs it by itself every hour.
- **Knowledge log:** `research/FINDINGS.md`, rewritten automatically after every test, verdict and weekly report.

## What gets recorded

- **Every 5 seconds** (`samples` table): Coinbase, Kraken and Bitstamp prices, their median (the stand-in), the
  current KXBTC15M market, YES bid and ask (¢), volume, target and seconds left.
- **Your calls** (`calls` table): see My calls above.
- **Every window** (`windows` table): Kalshi target, official settlement value and result, YES ask one minute after
  open, and the stand-in 60-second averages at open and close.
- **Other Kalshi crypto 15-minute markets** (`markets.py`): ETH, SOL, XRP, DOGE, BNB, ZEC, HYPE and NEAR, plus BCH,
  ADA and TON, which Kalshi lists but had no open markets on Dec 10 (the recorder checks every 15 minutes and starts
  saving them by itself the moment they open). Each is
  one "price up in the next 15 minutes?" market per window, the same format as BTC. The recorder saves them in
  their own tables (`mwindows`, `msamples`, `mkalshi1m`, `mcandles1m`, with a `series` column), with the same
  schedule: every 5 seconds the YES bid/ask plus the coin's Kraken price, results every minute, and 14 days of
  history in the background. They run in separate threads, so a problem there can't affect BTC recording.
- **Hourly BTC** (`KXBTCD`, shown as "BTC hourly"): each hour Kalshi lists a ladder of about 190 "BTC at or above $X
  at the end of the hour?" markets. The recorder saves the ONE whose price-to-beat is closest to BTC's price when the
  hour starts, which makes it the same up/down format as the 15-minute markets, just 60 minutes long. Same tables,
  14 days of history. The Research Lab's calibration view has a market picker for all of them.
- **On start and every 6 hours**: 14 days of 1-minute exchange prices, settled Kalshi windows, and Kalshi's
  minute-by-minute YES bid/ask for every window (`kalshi1m`, used by the research lab), filling any gaps.

The stand-in copies how Kalshi settles: the average price over the 60 seconds before the window opens or closes.
It uses the 5-second samples when they exist, otherwise 1-minute prices.

Storage grows by about 2 MB per day for BTC, plus roughly 10 MB per day for the other 8 markets. Errors are logged to `recorder.log` (rotated at 1 MB, 3 old files kept);
crashes before logging starts go to `recorder-crash.log`.

## Troubleshooting

- **Badge says RECORDER STOPPED**: run `bash ~/btc-dashboard/status-mac.sh` and follow what it says. Usually
  running `bash ~/btc-dashboard/install-mac.sh` again fixes it.
- **The recorder stops when you quit Terminal**: it was started by hand, not by the background service. Run
  `install-mac.sh` again and check it prints OK.
- **"Python can't make secure (HTTPS) connections"**: open Applications → Python 3.x → double-click
  `Install Certificates.command`.
- **Research Lab says the learning model is "Not trained yet"**: run `python3 research/model.py status` in
  `~/btc-dashboard`. It shows whether it trained, and if not, why (from the recorder log).
  `python3 research/model.py train` trains it immediately.
- **Uptime is low / the recorder keeps stopping**: run `python3 ~/btc-dashboard/diagnose.py`. It says why
  for each gap. Usually it's sleep: keep the lid open and the Mac plugged in, or use a cloud server
  ([CLOUD-PLAN.md](CLOUD-PLAN.md)).
- **The page looks old after updating**: reload it (Cmd+Shift+R). The server now tells the browser to always fetch
  the newest page.
- **Badge says NO RECORDER**: `recorder.db` doesn't exist yet. Start the recorder (above).

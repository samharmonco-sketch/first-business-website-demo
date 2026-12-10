# Research lab

Tools for testing whether any rule could beat the KXBTC15M markets after fees. Everything reads
`../recorder.db`. They only read data and simulate trades: nothing here places orders.

Run all commands from the `btc-dashboard` folder:

```
cd ~/btc-dashboard
```

| Command | What it does |
|---|---|
| `python3 research/lab.py selftest` | Proves no rule can see future data |
| `python3 research/lab.py features` | Lists what a rule can use |
| `python3 research/lab.py calibrate` | How often Up really won at each YES price and time left. Saves `research/reports/calibration.html` |
| `python3 research/lab.py backtest --name "idea" --up "RULE" --down "RULE"` | Tests a rule on training data |
| `... --final` | Tests it on the holdout, **once** |
| `... --confirm` | Later: tests it on data that arrived after its holdout test |
| `python3 research/lab.py starters [--final]` | The 5 starter strategies, plus a no-idea baseline |
| `python3 research/lab.py runs` | Everything tested so far |
| `python3 research/lab.py improve [--final]` | Stage 2: picks the best starter on train data, tries 27 pre-declared variants, judges them over 4 time periods, then tests the chosen one once |
| `python3 weekly.py` | **Weekly report** in plain English (run it from `btc-dashboard`): recorder uptime and gaps, paper P&L vs expected, your calls vs break-even, standout calibration cells in every market and what changed since the last report, the idea pipeline, what was learned. Saved to the knowledge log and `research/reports/`. `--days 14` for another period |
| `python3 research/pipeline.py` | **Idea pipeline**: every idea and where it is. `test` tests new ones on training data, `show IDEA` shows one in full, `add` writes a new one (below) |
| `python3 research/knowledge.py` | **Knowledge log**: the latest entries. `note "text"` adds your own. Everything is in `research/FINDINGS.md` |
| `python3 research/model.py status` | Is the learning model trained and trading? If not, says why (from the recorder log). `train` trains it right now |
| `python3 research/history.py` | Builds `history.db` with all the history Kalshi has (about 2 months, ~25 minutes). Add `--db history.db` to any lab command to use it |

The dashboard's **RESEARCH LAB ↗** button (top left, next to the title) shows the calibration chart and the latest results.

## Idea pipeline: how a new idea gets tested

More ideas means more chances to find an edge, but also more chances to fool yourself: test 20 ideas and one
will look good by luck. The pipeline keeps it honest:

1. **Write it down first** (`research/ideas.py`, or `pipeline.py add`): the rules, the date, why it might work.
   The rules get a fingerprint; they can't be changed afterwards. A changed idea is a new idea.
2. **Test on training data only**: the oldest 70% of each market. For BTC it also stops before the period the
   lab's holdout tests used. The newest 30% (the holdout) is never read by the pipeline.
3. **The gate**, the same for every idea, decided before any test: at least 200 trades, a profit after fees,
   p under 0.05, and profitable in at least 3 of 4 time periods (so one lucky week can't carry it). Trades in the
   same 15 minutes on different coins count as ONE bet in the luck test, because coins move together.
4. **Lock and paper-trade**: an idea that passes is locked (a file appears in `research/locked/`) and paper-trades
   live next to Momentum and the learning model, in every market it covers. At most 5 at a time.
5. **Verdict at 500 settled paper trades**, like the locked strategies, but stricter: the 0.05 is split between all
   strategies paper-trading when it was locked (3 strategies → p under 0.017). "Not working" stops it and frees its slot.

The recorder does steps 2–5 by itself every hour. Every test, lock and verdict is written to the knowledge log.

To add an idea (one line):

```
python3 research/pipeline.py add --id my-idea --name "F My idea" --idea "what it does" --why "why it might work" --up "mins_left <= 3 and yes_ask <= 40 and z >= 0" --down "mins_left <= 3 and no_ask <= 40 and z <= 0" --markets 15m
```

`--markets`: `15m` (all 15-minute markets), `15m-not-btc`, or a list like `KXETH15M,KXSOL15M`. Then
`python3 research/pipeline.py test my-idea` (or wait for the recorder). New ideas use the latest 5-second price of
each minute (the locked strategies keep the slightly older one they were locked with).

## Knowledge log

`research/FINDINGS.md` records everything learned: each test, its result, what worked, what didn't and why. It is
rewritten from the database (table `findings`) after every backtest, idea test, lock, paper verdict, alert and
weekly report, so updating the code never loses what your Mac has learned. Don't edit it by hand (it gets
overwritten); add a note with `python3 research/knowledge.py note "..."`. The Research Lab shows the latest entries.

## Paper trading, live: two strategies side by side

The recorder paper-trades **two strategies** in real time. At the end of every minute it builds the same
inputs the backtest uses, checks each strategy, and logs each one's first trade per window.
**No orders are placed, ever.** The project has no Kalshi login and no order code.

The rules, yardsticks and verdict are **locked** in [`LOCKED-RULES-2026-12-09.md`](LOCKED-RULES-2026-12-09.md).
Any change ends the test. A changed version must start over under a new name.

1. **Momentum**: the fixed rule `PAPER` in `strategies.py`, the closest candidate from Stage 2.
2. **Learning model** (`model.py`): a logistic regression trained on 12 of the backtest inputs.
   - **Retraining.** The recorder retrains it once a day in the background, on finished, settled windows
     only (from `recorder.db`, plus `history.db` if you built it). A fit takes a few seconds and needs no
     extra installs.
   - **Trading.** It trades when its chance of Up/Down beats the ask plus the fee by at least 1¢.
   - **Not trading.** It stops trading if its last fit is more than 2 days old or was trained on less
     than 7 days of data.

How it works:
- **Prices.** Each trade records the backtest's price (the ask at the end of the minute) and the live fill
  (the ask a few seconds later). Profit uses the live fill, so any slippage shows up.
- **Expected.** Each strategy's result on data it was never tuned on, locked as fixed numbers.
  Momentum: +0.68¢ per trade (684 holdout trades). Learning model: +0.98¢ per trade (1,061 walk-forward
  trades, retrained daily).
- **Verdict.** "too early" until 500 settled trades. Then it is judged once, on the first 500 trades:
  "looking real" if profit after fees is above $0 and p < 0.025, otherwise "not working".
- **Alert.** With 30+ settled trades, if a strategy's live average falls more than 2 standard errors
  below its expectation:
  - the research button turns red ("⚠ PAPER BELOW BACKTEST");
  - the recorder logs a warning;
  - your Mac shows a notification, at most once a day per strategy.
- **Checked.**
  - Momentum: the live code made the same 476 trades as the backtest on 1,335 replayed windows.
  - Learning model: 2,702 of 2,702 live-path decisions matched the backtest.
  - The plain-Python model reproduces the numpy version's backtest exactly.

## Writing a rule

A rule is a condition checked at the end of every minute of every window:

```
python3 research/lab.py backtest --name "late leader" \
  --up   "dist >= 50 and mins_left < 5 and yes_ask < 80" \
  --down "dist <= -50 and mins_left < 5 and no_ask < 80"
```

- `--up` buys YES (Up) at the YES ask. `--down` buys NO (Down) at the NO ask (100 − YES bid). Give one or both.
- In each window, the first minute a rule fires (and that side has a seller) is the trade. At most one trade per window.
- Use feature names from `features`, numbers, `< <= > >= ==`, `and or not`, `+ - * /` and `abs()`, `min()`, `max()`.
  Prices are in cents and BTC amounts in dollars.

Each result shows: trades, win rate (with its 95% range), the break-even win rate at the prices paid, profit (1 contract per
trade, after fees), profit per trade, max drawdown, worst losing streak, a p-value, and a verdict:

| Verdict | Meaning |
|---|---|
| TOO FEW TRADES | Under 30 trades: means nothing |
| LOSES MONEY | Lost money after fees |
| LIKELY LUCK | Made money, but random rules would too, too often (p above the bar) |
| PROMISING, FEW TRADES | Passed the luck test with 30–99 trades: weak evidence |
| PASSES | Passed the luck test with 100+ trades, in this test |

## The honesty rules

1. **No future data.** Each minute only uses prices stamped at or before it. `selftest` checks random minutes with all later data hidden.
2. **Train / holdout split.** Windows are split by time: oldest 70% = train, newest 30% = holdout. Calibration and
   normal backtests only see train.
3. **Holdout once.** `--final` runs a strategy on the holdout once. The result is saved in `recorder.db`. Running it again shows the
   saved result instead, even under a different name. Change the rule and it counts as a new strategy.
4. **The bar rises.** The p-value needed is 0.05 divided by the number of strategies that have used the holdout. Try 20 ideas and one
   will look good by luck, so the 20th has to beat p < 0.0025.
5. **One trade per window**, at the real ask, after fees.

How to use it without fooling yourself: explore and adjust on train data as much as you like. When an idea looks good there, write it
down, run `--final` once, and accept the answer. Don't design the next idea by looking at holdout results. As the recorder keeps
collecting, `--confirm` tests surviving strategies on newer data they've never seen.

## Where the data comes from

- **Kalshi minute history** (`kalshi1m` table): YES bid/ask at the end of every minute of every window. The recorder downloads it in the
  background (about a minute for 14 days) and keeps it updated every 6 hours.
- **BTC price**: the median of Coinbase, Bitstamp and Kraken 1-minute closes, filled from the recorder's 5-second samples where needed.
- **Results**: Kalshi's official result for each window.

Findings so far:
- `FINDINGS-2026-12-08.md`: 14 days. None of the five starter strategies work.
- `FINDINGS-stage2-2026-12-08.md`: 68 days (Oct 1 – Dec 8). Still none, including an improved momentum strategy.
  The closest made +0.7¢ per trade on 684 unseen trades, well within luck.

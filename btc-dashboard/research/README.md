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
| `python3 research/history.py` | Builds `history.db` with all the history Kalshi has (about 2 months, ~25 minutes). Add `--db history.db` to any lab command to use it |

The dashboard's **RESEARCH LAB ↗** button (top left, next to the title) shows the calibration chart and the latest results.

## Paper trading, live (Stage 3)

The recorder paper-trades one strategy in real time: at the end of every minute it builds the same
inputs the backtest uses, checks the rule, and logs the first trade per window. **No orders are placed.**

- **Prices.** Each trade records the backtest's price (the ask at the end of the minute) and the live fill
  (the ask a few seconds later, when you could really have clicked). Profit uses the live fill, so any
  slippage shows up instead of being hidden.
- **Expected.** The yardstick is the strategy's backtest on the holdout (from `history.db` if you built it,
  otherwise `recorder.db`). It is frozen when paper trading starts.
- **Alert.** With 30+ settled paper trades, if the live average per trade falls more than 2 standard errors
  below the backtest, the dashboard's research button turns red ("⚠ PAPER BELOW BACKTEST"), the recorder
  logs a warning, and your Mac shows a notification (at most once a day).
- **Strategy.** It is set by `PAPER` in `research/strategies.py`. The default is momentum, the closest
  candidate from Stage 2. It is **not** a proven winner: no strategy passed. After changing it, run
  `bash install-mac.sh` to restart the recorder.
- **Checked.** I replayed 1,335 historical windows through the live code: it made the same 476 trades as
  the backtest, at the same minutes, sides and prices.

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

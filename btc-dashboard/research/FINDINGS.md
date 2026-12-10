# Knowledge log: what this project has learned

_Written automatically after every backtest, idea test, paper-trading verdict and weekly report (last update Dec 10 2026 07:46 PM). Hand edits are overwritten; add a note with `python3 research/knowledge.py note "..."`._

## What we know so far

- **Backtests run (this database):** 12 (holdout used by 6 strategies).
- **Idea pipeline:** 5 ideas written; 0 waiting for a test, 5 rejected on training data, 0 promising, 0 locked and paper-trading.
- **Paper-trading verdicts decided:** none yet (each needs 500 settled paper trades).
- **Bottom line so far:** no strategy has shown a real edge after fees on unseen data. Kalshi's prices are close to right; any edge, if it exists, is a cent or two per contract and needs thousands of trades to prove.

## Log (newest first)

### 2026-12-10 · Idea pipeline: E Price overreaction: rejected on training data

From minute 4: the YES price has dropped 20¢+ since the open but the coin is not really below the target (z ≥ −0.5). Buy the now-cheap side if it costs 40¢ or less (and the mirror for Down).

Training data only (Oct 01 – Dec 05, 9 markets): 4863 trades, -2.64¢ per trade (−$128.53 total), p = 0.999, profitable in 1 of 4 periods. REJECTED: failed profit after fees, p under 0.05 (unlikely to be luck), profitable in 3 of 4 time periods.

By market (best first): NEAR 424 trades +1.4¢; ETH 396 trades +0.8¢; ZEC 359 trades -0.1¢; BNB 483 trades -3.1¢ … worst: DOGE -4.1¢; SOL -6.8¢.

### 2026-12-10 · Idea pipeline: D Cheap side of a coin flip: rejected on training data

In the last 2 minutes, with the coin within 0.3 typical moves of the target (close to 50/50), buy a side that costs 30¢ or less.

Training data only (Oct 01 – Dec 05, 9 markets): 741 trades, -2.44¢ per trade (−$18.06 total), p = 0.951, profitable in 0 of 4 periods. REJECTED: failed profit after fees, p under 0.05 (unlikely to be luck), profitable in 3 of 4 time periods.

By market (best first): DOGE 78 trades +1.5¢; BNB 88 trades +0.8¢; ZEC 45 trades +0.5¢; NEAR 92 trades -0.9¢ … worst: HYPE -5.5¢; ETH -7.2¢.

### 2026-12-10 · Idea pipeline: C Slow repricing after the open: rejected on training data

Minutes 3–6: the coin has moved clearly (half a typical move) toward one side, but the Kalshi price has barely moved since the open (3¢ or less). Buy that side if it costs 65¢ or less.

Training data only (Oct 01 – Dec 05, 9 markets): 257 trades, +0.67¢ per trade (+$1.73 total), p = 0.421, profitable in 2 of 4 periods. REJECTED: failed p under 0.05 (unlikely to be luck), profitable in 3 of 4 time periods.

By market (best first): NEAR 44 trades +9.3¢; BNB 70 trades +6.8¢; DOGE 27 trades +5.3¢; HYPE 20 trades +1.4¢ … worst: BTC -14.3¢.

### 2026-12-10 · Idea pipeline: B Momentum on the other coins: rejected on training data

The Momentum rule (unchanged), but on ETH, SOL, XRP, DOGE, BNB, ZEC, HYPE and NEAR instead of BTC.

Training data only (Nov 25 – Dec 05, 8 markets): 2425 trades, -1.34¢ per trade (−$32.54 total), p = 0.875, profitable in 1 of 4 periods. REJECTED: failed profit after fees, p under 0.05 (unlikely to be luck), profitable in 3 of 4 time periods.

By market (best first): SOL 305 trades +3.6¢; DOGE 301 trades +1.2¢; HYPE 294 trades -1.0¢; XRP 317 trades -1.2¢ … worst: ETH -3.8¢; ZEC -4.7¢.

### 2026-12-10 · Idea pipeline: A Late favorite: rejected on training data

In the last 4 minutes, buy the side priced 75–92¢ when the simple model agrees it is at least that likely.

Training data only (Oct 01 – Dec 05, 9 markets): 1408 trades, -0.46¢ per trade (−$6.47 total), p = 0.677, profitable in 2 of 4 periods. REJECTED: failed profit after fees, p under 0.05 (unlikely to be luck), profitable in 3 of 4 time periods.

By market (best first): HYPE 96 trades +4.0¢; ETH 75 trades +3.4¢; SOL 82 trades +2.1¢; BNB 163 trades +1.6¢ … worst: BTC -2.0¢; NEAR -4.0¢.

### 2026-12-10 · Milestone: The Mac recorder was missing most of each day

About 2% of 5-second data on a weekday: the Mac was asleep most of the time, so Momentum made 3 paper trades in a day instead of ~33. Fixed going forward: the recorder keeps the Mac awake, a watchdog notifies after 5 minutes without data, `diagnose.py` explains every gap, and CLOUD-PLAN.md describes a $6/month always-on server. Lesson: paper results only mean something with high uptime; check the uptime badge before reading them.

### 2026-12-09 · Calibration: Calibration across 9 markets: nothing clearly mispriced

14 days of BTC, ETH, SOL, XRP, DOGE, BNB, ZEC, HYPE and NEAR 15-minute markets: 11 of 294 calibration cells flagged; about 15 would be flagged by luck alone. Single flagged cells (e.g. XRP at 70–80¢ with 10–6 minutes left) are ideas to test, not findings.

### 2026-12-09 · Milestone: Live decisions can use a price up to ~9 seconds old

The live feature code takes the FIRST 5-second sample of each minute's last 10 seconds instead of the latest. Example: a decision saw YES at 61¢ while the live ask was already 88¢ (the fill). Profit is still honest (it uses the real fill), but decisions rest on stale prices the backtest never had, which likely hurts the learning model. Not fixed: it would change the two locked strategies; waiting for a decision. New markets and ideas use the latest sample.

### 2026-12-09 · Milestone: Learning model locked and paper-traded next to Momentum

A logistic regression on 12 inputs, retrained daily on finished windows only. Walk-forward on 54 days: 1,061 trades, +0.98¢ per trade (p = 0.25, LIKELY LUCK). Its predictions overall were no better than Kalshi's own price. Rules, cutoff (1¢, chosen by trade frequency) and the 500-trade verdict are locked in LOCKED-RULES-2026-12-09.md. Realistic outlook written down before the test: 'not working' is the most likely verdict for both strategies.

### 2026-12-08 · Milestone: Stage 3: Momentum paper-traded live (no orders)

Momentum logs every trade it would make at the live ask. Its expectation is frozen at +0.68¢ per trade from the holdout; an alert fires if live results fall more than 2 standard errors below it after 30+ trades.

### 2026-12-08 · Milestone: Stage 2: on 68 days of history, no strategy beats fees on unseen data

Training Oct 1 – Nov 18 (4,517 windows), holdout Nov 18 – Dec 8 (1,936). Calibration: 4 of 38 cells flagged, about 1.9 expected by luck, so Kalshi's prices are close to right. Holdout: buying Up every window lost $70.87 (fees and spread); Momentum made +$4.65 over 684 trades (+0.7¢ per trade, p = 0.35: LIKELY LUCK); the other four lost. Trying 27 pre-declared momentum variants over 4 time periods picked the original settings, and every variant lost in the last period. Proving a +0.7¢ edge would take about 11,600 trades.

### 2026-12-08 · Milestone: Stage 1: on 14 days of data, none of the 5 starter strategies works

Holdout test (Dec 4–8) of momentum, distance vs volatility, late-window mispricing, fade extreme prices and mean reversion: all lost money after fees. The research lab's honesty rules were set up: train on the oldest 70%, test once on the newest 30%, no future data (checked by `lab.py selftest`), one trade per window.

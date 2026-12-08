# Stage 2: is there a strategy that beats fees on unseen data? No.

## Data
- 6,453 settled KXBTC15M windows, **Oct 1 – Dec 8, 2026** (68 days, about as far back as these markets go).
  Built with `python3 research/history.py`, in a separate `history.db`.
- Every window has Kalshi's minute-by-minute YES bid/ask, 1-minute BTC prices and Kalshi's official result.
- **Train:** oldest 70%, 4,517 windows, Oct 1 – Nov 18.
- **Holdout:** newest 30%, 1,936 windows, Nov 18 – Dec 8. Each strategy was tested on it once. Times are UTC.
- `selftest` passed: there is no look-ahead.
- Trades are 1 contract at the real ask, after Kalshi's fee, with at most one trade per window.

## Calibration (train only)
Kalshi's prices are close to accurate at every price level and time left.
- 4 of 38 cells are flagged, and about 2 would be by chance.
- Three of the flags point the same way: Up was slightly overpriced in mid-window.
- Up won only 48.2% of all windows in this period. So the flags most likely reflect BTC drifting down
  over these two months, not a lasting pricing flaw.

## The 5 starters

| Strategy | Train trades | Train ¢/trade | Holdout trades | Holdout win rate | Break-even | Holdout profit | ¢/trade | p | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| 0 Baseline: always buy Up | 4,517 | −3.7 | 1,936 | 47.8% | 51.4% | −$70.87 | −3.7 | 1.000 | LOSES MONEY |
| 1 Momentum | 1,428 | +0.3 | 684 | 47.1% | 46.4% | +$4.65 | +0.7 | 0.345 | LIKELY LUCK |
| 2 Distance vs volatility | 1,651 | −2.5 | 474 | 26.4% | 29.5% | −$14.60 | −3.1 | 0.959 | LOSES MONEY |
| 3 Late-window mispricing | 60 | −2.3 | 1 | | | | | | TOO FEW TRADES |
| 4 Fade extreme prices | 2,801 | −1.1 | 1,151 | 10.6% | 12.4% | −$21.06 | −1.8 | 0.979 | LOSES MONEY |
| 5 Mean reversion | 1,248 | −2.0 | 509 | 4.7% | 8.9% | −$21.51 | −4.2 | 1.000 | LOSES MONEY |

## Improving the best one (momentum), without overfitting
- **Grid:** 27 variants declared before the run. Minutes left ≤ 12/10/7, move ≥ 0.5/1/1.5 typical moves,
  price ≤ 60/70/80¢.
- **Judging:** only on training data, split into 4 time periods. A variant had to make money in 3 of the 4
  periods; among those, the best *worst* period wins.
- **Result:** the only variant that qualified was the original (10 / 1 / 70¢). No variant improved on it robustly.
- **Every** variant lost money in the most recent training period (late Oct – mid Nov). Whatever momentum
  once had is fading.
- Because the chosen rule equals the starter, its holdout result is the one above: +0.7¢ per trade,
  p = 0.345.

## The answer
**No.** No strategy here is profitable after fees on unseen data with 300+ trades in a way that
survives the luck test.

Momentum is the closest. On 684 unseen trades it made +$4.65, which is +0.7¢ per contract.
- The 95% range for its true edge is −2.7¢ to +4.0¢ per trade, so zero is well inside it.
- Telling a +0.7¢ edge apart from luck would take about 11,600 trades, roughly 11 months at its rate of
  about 34 trades a day.
- Even if the edge were real, it would earn under 1¢ per contract before slippage. Buying more than 1
  contract at the ask would likely erase it.

Why nothing works: the market is efficient at this scale. Kalshi's prices already reflect distance to
target, volatility and recent moves. On top of that, buying at the ask and paying the fee costs about
1–4¢ per trade, which is bigger than any pattern found.

## Caveats, honestly
- **Overlap with earlier data.** About 1,300 of the 1,936 holdout windows (Nov 24 – Dec 8) were already
  in the first 14-day sample, where I ran the same five fixed starters. Nothing was tuned on them: the
  starters and the 27-variant grids were written before this run, and the variant was chosen on
  Oct 1 – Nov 18 only. It is still a second look at that period, and it doesn't change the answer,
  since nothing passed.
- **The BTC price is approximate.** It is the median of Coinbase and Bitstamp 1-minute closes. Kalshi
  settles on a 60-second CF Benchmarks average.
- **Two months is one market regime.** A different period could behave differently. `--confirm` tests
  momentum on data newer than Dec 8 as it arrives.
- **Your own calls are a separate question.** This tested mechanical rules, not your judgment. The
  "My calls" panel answers that once you have 200+ calls.

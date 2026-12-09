# LOCKED paper-trading test, 2026-12-09

These rules were fixed on **December 9, 2026 (UTC; evening of Dec 8 in New York), before the learning model made its first paper trade**.
They must not change during the test. Any change, even a small one, ends this test. A changed version
becomes a **new test with a new name** (for example `model-v2`) and starts again from zero trades.

**No real orders, ever.** This version has no Kalshi login and no order code. Every trade is a paper trade
written to `recorder.db` (table `paper_trades`).

## The two strategies

### 1 Momentum (`strategies.PAPER`, already paper-trading since Stage 3)
- Up: `mins_left <= 10 and mom5_z >= 1 and yes_ask <= 70`
- Down: `mins_left <= 10 and mom5_z <= -1 and no_ask <= 70`

### 2 Learning model (`research/model.py`, key `model-v1`)
- **Model:** ridge logistic regression (L2 = 1.0 on standardized weights) that predicts "Up wins". It uses 12
  inputs computed by `engine.point`, the same feature code the backtests use:
  bias, logit(YES mid), logit(fair_up), z, mom5_z, mom1/vol1m, mom10_z, spread/10, mins_left/14,
  sin(hour), cos(hour), logit(YES mid) × mins_left/14.
- **Training data:** every window that has **already closed and settled** at the moment of training
  (`close_ts <= now`). The windows come from `recorder.db`, plus `history.db` if that file exists.
  Nothing from the future is used: the live features only read data stamped at or before the decision
  minute. This was checked: 2,702 of 2,702 live-path decisions are identical to the backtest.
- **Retraining:** once a day, by the recorder, in the background. The model does not trade if its last fit
  is older than 2 days or was trained on less than 7 days of windows.
- **Trade rule (disagreement cutoff = 1¢, chosen once):** at the end of each minute 1–14, p = the model's
  chance of Up in cents.
  - Buy **Up** if p − YES ask − fee ≥ **1¢**.
  - Otherwise buy **Down** if (100 − p) − NO ask − fee ≥ **1¢**.
  - Only the first signal counts: 1 contract per window.
- **How 1¢ was chosen.** The choice was based on **trade frequency only**: 1¢ is the strictest whole-cent
  cutoff that reaches 500 trades within about 6 weeks. In the walk-forward replay of the last 3 weeks:
  0¢ ≈ 53 trades/day, **1¢ ≈ 13/day**, 2¢ ≈ 2/day (about 8 months to 500), 3¢ ≈ 0.2/day.
  In fairness, an earlier scratch test had already shown profits at 2¢, 4¢ and 6¢. Profit at 1¢ was
  calculated only after 1¢ was chosen.

## Both strategies (shared rules)
- Prices: buy at the live ask a few seconds after the decision minute. Up = YES ask; Down = NO ask
  (100 − YES bid). Kalshi's fee is 7% × P × (1 − P), rounded up to the cent. A win pays 100¢. Profit and
  loss use the live fill price, not the backtest price.
- One trade per 15-minute window per strategy. No trade if nobody is selling that side.

## Expected results (the yardstick, frozen)
| | Expected per trade | sd | Trades/day | Based on |
|---|---|---|---|---|
| Momentum | **+0.68¢** | 44.6¢ | ~33 | 684 unseen holdout trades, Nov 18 – Dec 8 (p = 0.35, LIKELY LUCK) |
| Learning model | **+0.98¢** | 47.65¢ | ~20 (≈13 recently) | 1,061 walk-forward trades, retrained daily, Oct 16 – Dec 8 (p = 0.25, LIKELY LUCK) |

**Alert:** fires when live profit per trade falls clearly below expected: z = (live − expected) /
(sd/√n) < −2, after at least 30 settled trades. It shows on the page and as a Mac notification, at most
once a day.

## Success or failure (the verdict)
Each strategy gets exactly one of three labels on the Research Lab page:

- **TOO EARLY**: fewer than 500 settled paper trades.
- **LOOKING REAL**: judged on the **first 500 settled paper trades**, total profit after fees is
  **> $0** and the one-sided p-value (t-test that the average profit per trade is above 0) is
  **under 0.025**. The threshold is 0.05 split between the 2 strategies being tested.
- **NOT WORKING**: anything else at 500 trades. Either it lost money, or the profit could be luck.

The verdict uses only the first 500 trades and is then frozen. Checking it every day can't turn luck into
"looking real", and so trades after #500 can't change it.
For Momentum, every paper trade logged since it started counts, in order. Its rule has not changed.

## What to expect (said honestly, before the test)
- With about 47¢ of noise per trade, **an average of about 4¢ per trade is needed over 500 trades** to
  reach p < 0.025. If the true edge is about the size of the backtests (+0.7 to +1.0¢), the chance of
  "LOOKING REAL" is only **about 5–7%**. **"NOT WORKING" is the most likely result**, even if a small real
  edge exists.
- Time to 500 trades: Momentum about 2–3 weeks; Learning model about 4–6 weeks.
- Even "LOOKING REAL" would only mean "worth a longer test". It would not mean "safe to bet real money".

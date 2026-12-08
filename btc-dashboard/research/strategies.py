"""Five starter strategies, written down BEFORE looking at any results, with fixed settings.
(Tuning the numbers until the backtest looks good is the classic way to fool yourself.)

Each strategy has an "up" rule (buy YES) and a "down" rule (buy NO). In each window the first minute
where a rule fires and that side has a seller is the trade. See engine.FEATURES for the names.
"""
STARTERS = [
    dict(name="1 Momentum",
         idea="With 10 minutes or less left, follow a strong 5-minute move (1+ typical moves) if that side costs 70¢ or less.",
         up="mins_left <= 10 and mom5_z >= 1 and yes_ask <= 70",
         down="mins_left <= 10 and mom5_z <= -1 and no_ask <= 70"),
    dict(name="2 Distance vs volatility",
         idea="A simple model turns distance-to-target and volatility into a fair price. Buy a side when Kalshi "
              "sells it 10¢+ below that fair price (2+ minutes left).",
         up="mins_left >= 2 and fair_up - yes_ask >= 10",
         down="mins_left >= 2 and fair_down - no_ask >= 10"),
    dict(name="3 Late-window mispricing",
         idea="With 3 minutes or less left and BTC 1.5+ typical moves past the target, buy the leading side if it "
              "still costs 85¢ or less (the market under-prices a near-certain outcome).",
         up="mins_left <= 3 and z >= 1.5 and yes_ask <= 85",
         down="mins_left <= 3 and z <= -1.5 and no_ask <= 85"),
    dict(name="4 Fade extreme prices",
         idea="With 5+ minutes left, buy whichever side costs 15¢ or less (the market over-reacts to early moves).",
         up="mins_left >= 5 and yes_ask <= 15",
         down="mins_left >= 5 and no_ask <= 15"),
    dict(name="5 Mean reversion",
         idea="With 10 minutes or less left, bet against a sharp 5-minute move (2+ typical moves) if that side costs 60¢ or less.",
         up="mins_left <= 10 and mom5_z <= -2 and yes_ask <= 60",
         down="mins_left <= 10 and mom5_z >= 2 and no_ask <= 60"),
]

# Reference only (not one of the five): what fees alone do to a strategy with no idea at all.
BASELINE = dict(name="0 Baseline: always buy Up at minute 1",
                idea="No idea at all. Shows the cost of fees and the spread.",
                up="minute == 1", down=None)


# ---------------------------------------------------------------- improving a strategy (Stage 2)
# For each starter, a SMALL grid of variants declared up front (3 x 3 x 3 = 27). `lab.py improve` picks a
# variant using only training data, split into 4 time periods (walk-forward), and favours the variant
# whose WORST period is best. Then it gets one holdout test. Few knobs + robust choice = less overfitting.
GRIDS = {
    "1 Momentum": dict(
        up="mins_left <= {a} and mom5_z >= {b} and yes_ask <= {c}",
        down="mins_left <= {a} and mom5_z <= -{b} and no_ask <= {c}",
        a=[12, 10, 7], b=[0.5, 1, 1.5], c=[60, 70, 80]),
    "2 Distance vs volatility": dict(
        up="mins_left >= {a} and fair_up - yes_ask >= {b} and yes_ask <= {c}",
        down="mins_left >= {a} and fair_down - no_ask >= {b} and no_ask <= {c}",
        a=[2, 5, 8], b=[5, 10, 15], c=[50, 70, 90]),
    "3 Late-window mispricing": dict(
        up="mins_left <= {a} and z >= {b} and yes_ask <= {c}",
        down="mins_left <= {a} and z <= -{b} and no_ask <= {c}",
        a=[2, 3, 5], b=[0.75, 1, 1.5], c=[85, 90, 95]),
    "4 Fade extreme prices": dict(
        up="mins_left >= {a} and yes_ask <= {c} and mom5_z >= -{b}",
        down="mins_left >= {a} and no_ask <= {c} and mom5_z <= {b}",
        a=[3, 5, 8], b=[0.5, 1, 99], c=[10, 15, 20]),
    "5 Mean reversion": dict(
        up="mins_left <= {a} and mom5_z <= -{b} and yes_ask <= {c}",
        down="mins_left <= {a} and mom5_z >= {b} and no_ask <= {c}",
        a=[12, 10, 7], b=[1.5, 2, 2.5], c=[40, 60, 80]),
}


# ---------------------------------------------------------------- live paper trading (Stage 3)
# The strategy the recorder paper-trades in real time (no orders). Stage 2 found NO strategy that beats
# fees on unseen data; this is the closest candidate, paper-traded to test it on brand-new data.
# To paper-trade a different rule, change up/down here and restart the recorder (install-mac.sh).
PAPER = dict(name="1 Momentum (best candidate, NOT proven)",
             note="Stage 2: +0.7¢ per trade on 684 unseen trades, p = 0.35. Not significant.",
             up="mins_left <= 10 and mom5_z >= 1 and yes_ask <= 70",
             down="mins_left <= 10 and mom5_z <= -1 and no_ask <= 70")

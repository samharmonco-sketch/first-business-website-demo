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

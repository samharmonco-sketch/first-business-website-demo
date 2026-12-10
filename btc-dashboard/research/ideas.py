"""Strategy ideas, written down BEFORE they are tested. Once an idea is in the pipeline its rules are frozen:
research/pipeline.py stores a fingerprint of the rules and refuses to re-test or change them. A changed idea
is a NEW idea with a new name and a new date.

Each idea says what it is, why it might work, the exact rules, and which markets it trades. What counts as
success is the same for every idea (pipeline.GATE and the 500-trade paper verdict), so it can't be bent to fit.

"markets": "15m" = every 15-minute market the recorder saves (BTC, ETH, SOL, XRP, DOGE, BNB, ZEC, HYPE, NEAR,
and BCH/ADA/TON once they open); "15m-not-btc" = the same without BTC; or a list such as ["KXETH15M"].

Honest disclosure for the five seeds below: I had already looked at the calibration views (training data) when
writing them, so they are not completely "blind". The real test is live paper trading after they are locked.
"""

SEED = [
    dict(id="late-favorite", written="2026-12-10", markets="15m",
         name="A Late favorite",
         idea="In the last 4 minutes, buy the side priced 75–92¢ when the simple model agrees it is at least that likely.",
         why="Betting markets often underprice strong favorites and overprice long shots (the 'favorite–long-shot bias'): "
             "people like cheap lottery tickets. Late in a window the favorite usually wins, and if the cheap side is "
             "a bit too popular the favorite is a little too cheap. The model check avoids buying favorites the price "
             "data doesn't support.",
         up="mins_left <= 4 and yes_ask >= 75 and yes_ask <= 92 and fair_up >= yes_ask",
         down="mins_left <= 4 and no_ask >= 75 and no_ask <= 92 and fair_down >= no_ask"),
    dict(id="momentum-alts", written="2026-12-10", markets="15m-not-btc",
         name="B Momentum on the other coins",
         idea="The Momentum rule (unchanged), but on ETH, SOL, XRP, DOGE, BNB, ZEC, HYPE and NEAR instead of BTC.",
         why="BTC is the most watched market, so its prices catch up fastest. Smaller coins have fewer market makers; "
             "a fast move in the coin may take longer to show up in the Kalshi price, which is exactly what momentum "
             "needs. It reuses a rule written before seeing these markets, so there's nothing to overfit.",
         up="mins_left <= 10 and mom5_z >= 1 and yes_ask <= 70",
         down="mins_left <= 10 and mom5_z <= -1 and no_ask <= 70"),
    dict(id="slow-open", written="2026-12-10", markets="15m",
         name="C Slow repricing after the open",
         idea="Minutes 3–6: the coin has moved clearly (half a typical move) toward one side, but the Kalshi price has "
              "barely moved since the open (3¢ or less). Buy that side if it costs 65¢ or less.",
         why="Early in the window the book is thin and some prices are left over from the open ('anchoring'). If the "
             "coin has already moved but the price hasn't, the price may be late.",
         up="minute >= 3 and minute <= 6 and z >= 0.5 and yes_ask - yes_open <= 3 and yes_ask <= 65",
         down="minute >= 3 and minute <= 6 and z <= -0.5 and no_ask + yes_open <= 103 and no_ask <= 65"),
    dict(id="coinflip-cheap", written="2026-12-10", markets="15m",
         name="D Cheap side of a coin flip",
         idea="In the last 2 minutes, with the coin within 0.3 typical moves of the target (close to 50/50), buy a "
              "side that costs 30¢ or less.",
         why="Near the end, when the price is right at the target, small last-second moves decide everything. If one "
             "side is priced at 30¢ or less while the coin is basically on the line, the price may be overreacting to "
             "the last tick.",
         up="mins_left <= 2 and z >= -0.3 and z <= 0.3 and yes_ask <= 30",
         down="mins_left <= 2 and z >= -0.3 and z <= 0.3 and no_ask <= 30"),
    dict(id="overreaction", written="2026-12-10", markets="15m",
         name="E Price overreaction",
         idea="From minute 4: the YES price has dropped 20¢+ since the open but the coin is not really below the "
              "target (z ≥ −0.5). Buy the now-cheap side if it costs 40¢ or less (and the mirror for Down).",
         why="Big price swings sometimes come from one large order or a quote being pulled, not from the coin moving. "
             "When the price moves a lot more than the coin does, it may snap back.",
         up="minute >= 4 and yes_open - yes_ask >= 20 and z >= -0.5 and yes_ask <= 40",
         down="minute >= 4 and yes_ask - yes_open >= 20 and z <= 0.5 and no_ask <= 40"),
]

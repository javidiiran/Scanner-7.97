# NEXUS FUTURES

Kraken Futures market-intelligence and trend-ranking system.

## Engine 1 — Market Intelligence

- Full active Kraken Futures perpetual universe; one record per symbol, including explicit missing-data states.
- Closed 1h, 4h and 1d candles for BTC and every discovered perpetual.
- Daily ADX/DMI(14), Efficiency Ratio(7/14), directional persistence over seven days, 3/5/7-day returns, daily ATR%, EMA20 extension and a range/late-stage assessment.
- 1h/4h EMA, RSI, MACD, ADX, ATR, Bollinger, volume, OBV, structure and momentum.
- 24h quote-volume liquidity, funding/OI context, BTC-relative performance and correlation when available.
- Engine 1 supplies measurements and evidence; it does not select trades or issue orders.

## Engine 2 — Trend Intelligence Brain

- Evaluates every asset in the Engine 1 universe.
- Prioritizes persistent daily trends supported by ADX, ER and multi-day directional consistency.
- Looks for early 1h trend development or healthy mid-trend continuation in the daily direction.
- Excludes range/choppy, late/overextended, weak-persistence and insufficient-data cases.
- Ranks eligible assets using trend quality, timing, smoothness, liquidity and BTC-relative strength; returns up to ten.
- Liquidity influences ranking but cannot make a poor trend qualify by itself.
- Full per-asset decisions and rejection reasons remain in the output, not just the selected ten.

## Run

\`\`\`bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
python main.py --output-dir output
\`\`\`

The workflow tests on push and can be manually dispatched to produce Engine 1 context and Engine 2 top-ten JSON artifacts. It is not a continuous 24/7 service. Kraken public market data only; no order execution.

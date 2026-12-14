# NEXUS FUTURES

Kraken Futures market-intelligence system. Engine 1 is implemented; downstream engines consume its versioned JSON contract.

## Engine 1 — Market Intelligence

- Full active Kraken Futures perpetual universe; one asset record per listed active perpetual, including explicit missing/insufficient-data states.
- Closed 1h and 4h candles for BTC and each contract.
- Per timeframe: EMA20/50/200 (200 only when sufficient history exists), RSI14, MACD(12,26,9), DMI/ADX14, ATR14, Bollinger(20,2), volume ratio/OBV slope, momentum, swing structure and breakout state.
- Per asset: BTC-relative 24h return, rolling return correlation, cross-timeframe relationship, funding/OI/quote-volume context when ticker fields are provided.
- Market breadth, regime, return dispersion, relative performance, leaders and laggards.
- Engine 2, 3 and 4 handoff instructions. Market context is never a hard directional veto.

## Run locally

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
python main.py --output output/engine1_context.json
```

No keys or order permissions are used. Public market data only. The workflow runs tests on push and can be manually dispatched to produce a JSON artifact; it is not a continuous 24/7 service.

## Output

Schema: `nexus.engine1.context.v2`. Full per-contract analysis is under `assets[symbol]`; overall regime is under `market`; downstream instructions and record counts are under `handoff`.

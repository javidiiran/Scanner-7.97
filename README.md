# NEXUS FUTURES

A clean, modular Kraken Futures market-intelligence system. The repository currently implements **Engine 1 only**; Engines 2–4 are intentionally not present yet.

## Engine 1 — Market Intelligence

Builds a context snapshot from closed 1h candles across active Kraken Futures perpetual contracts and closed 1h/4h BTC candles. It reports BTC regime, market breadth, cross-sectional dispersion, BTC-relative strength/correlation, and optional derivatives context (open interest/funding when returned by the public ticker endpoint).

Engine 1 is **context, not a trade gate**. It does not emit BUY/SELL signals and does not place orders.

## Run

```bash
python -m pip install -r requirements.txt
python main.py --output output/engine1_context.json
```

Optional: `--max-assets N` limits the universe for a quick run. The default scans every active `PF_` perpetual returned by Kraken.

## Engine 1 output contract

JSON schema version: `nexus.engine1.context.v1`.

Top-level fields:
- `btc`: 1h and 4h direction, trend strength, momentum, ATR%, and recent structure.
- `market`: regime, breadth, dispersion, and BTC-relative participation.
- `assets`: per-contract direction, strength, 24h return, relative strength vs BTC, correlation, volume/OI/funding context.
- `leaders` / `laggards`: strongest / weakest contracts by BTC-relative 24h return.
- `data_quality`: universe size, successful candle fetches, missing data and closed-candle timestamp.

Engine 2 should consume this JSON contract as its market context. BTC direction and breadth are explanatory modifiers, never unconditional rejection rules.

## Data source

Public Kraken Futures endpoints only. No API key, account access, or order execution is used. See Kraken's [Futures ticker API](https://docs-legacy.kraken.com/api/docs/futures-api/trading/get-tickers/) and [Futures charts API](https://docs.kraken.com/api/docs/futures-api/charts/candles).

## Automation

The single GitHub Actions workflow runs tests on pushes and can be manually dispatched to create a fresh market-context artifact. It is not a 24/7 process.

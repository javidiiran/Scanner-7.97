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

## Engine 3 — Entry & Trade Planner

Engine 3 evaluates only the candidates selected by Engine 2. It revalidates the 1H direction, then checks closed 5M candles for a breakout, pullback-reclaim or healthy pullback continuation with volume confirmation. A ready plan contains a calculated structural limit-entry zone, stop-loss, TP1/TP2/TP3 at 1R/2R/3R, and a leverage estimate based on stop distance. If the setup is absent, invalidated, or lacks data, it reports that state instead of inventing a trade. Prices are based on closed candles and are not live execution quotes.

## Run locally

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
python main.py --output-dir output
```

Kraken public market data only; no order execution.

## Telegram reports and controls

The market-snapshot workflow runs Engines 1, 2 and 3 and sends the Engine 1 market report, Engine 2 ranked candidates, Engine 3 entry plans, then a completion message. It stores all report files as the `nexus-daily-market-and-top10` artifact (7-day retention).

Three Telegram buttons are provided:
- **📊 نمایش ۱۰ ارز برتر** reads the latest successful Engine 2 report.
- **🔄 اسکن کامل بازار** dispatches a fresh market-snapshot run.
- **🎯 گزارش نقاط ورود** reads the latest successful Engine 3 entry report.

### Telegram buttons through GitHub Actions

Telegram buttons use the same GitHub Actions workflow as the market scanner; no Render service or separate hosting is required.

- The single five-minute schedule runs the three engines and starts a Telegram long-poll listener for about 230 seconds.
- The listener receives `/start`, `/menu`, and all three button callbacks.
- The listener uses the workflow's `GITHUB_TOKEN` to read the latest report artifact and dispatch a fresh full scan.
- Pending Telegram updates are preserved between listener runs; the listener removes any stale webhook registration before polling.
- The listener job has Actions write permission; the market-snapshot job remains responsible for running Engines 1, 2 and 3.

Required repository secrets:
- `TELEGRAM_BOT_TOKEN`: Telegram bot token.
- `TELEGRAM_CHAT_ID`: allowed destination chat ID.

GitHub's scheduled jobs can start late. Therefore button callbacks are handled during the listener's polling window and any pending click is picked up by the next scheduled listener. This is the simple GitHub-only approach; it is not a continuously running 24/7 process.

## Multi-timeframe chart images in Engine 2 and Engine 3 reports

Every Engine 2 selected asset (up to ten) and every Engine 3 candidate receives its own PNG chart in Telegram. The same images are included in the downloadable workflow artifact and are sent again by the corresponding report button.

Each per-asset image contains:
- 1H price candlesticks: latest 50 closed candles.
- MACD 1H, 30M and 15M: latest 50 candles per timeframe, with both MACD and signal lines.
- RSI 1H (14): latest 50 candles, with 70/30 reference levels.
- 15M SMC-style bullish/bearish order-block zones projected onto the 1H price chart.

Indicator warm-up uses the full candle history fetched for each timeframe, while only the latest 50 closed candles are displayed. The SMC zones are algorithmically identified from 15M displacement and the preceding opposing candle; they are analytical zones, not exchange-verified order blocks. If a symbol's data is incomplete, its chart is still generated with the unavailable panel clearly marked.

<!-- [nexus-engine3-run] verify the GitHub-only Telegram listener and three-engine workflow -->

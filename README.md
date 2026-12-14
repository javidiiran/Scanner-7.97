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


## Telegram report

The daily scheduled/manual market snapshot sends a Persian Telegram report containing the selected up-to-ten candidates, direction, phase, score, weekly ADX/ER/persistence, 1h/4h alignment, ATR and selection reasons. It does not send an entry order or claim a live trade setup.

Configure these GitHub Actions repository secrets before enabling Telegram delivery:
- `TELEGRAM_BOT_TOKEN`: Telegram bot token.
- `TELEGRAM_CHAT_ID`: destination chat or channel ID. The bot must be allowed to post there.

The workflow saves the exact sent report as `engine2_telegram_report.txt` alongside the JSON artifacts. If the secrets are missing or Telegram rejects the message, the snapshot job fails visibly instead of silently claiming delivery.


## Telegram control buttons (experimental)

The report includes three inline buttons:
- **Show Top 10** reads the latest successful market-snapshot artifact; it does not start a new scan.
- **Full market scan** dispatches the existing workflow to run Engines 1 and 2.
- **Entry report** clearly reports that Engine 3 is not active yet.

A scheduled GitHub Actions poller checks Telegram callback queries every five minutes. It uses the repository's `GITHUB_TOKEN` with `actions: write` only for workflow dispatch. Configure repository Actions secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Polling has up to roughly five minutes of response latency and is experimental; it requires GitHub Actions schedules to be enabled.


## Engine 3 — Entry & Trade Planner

Engine 3 evaluates only the candidates selected by Engine 2. It revalidates the 1H direction, then checks closed 5M candles for a breakout or pullback-reclaim trigger with volume confirmation. A ready plan contains a reference entry, a structure-based stop with an ATR buffer, TP1/TP2/TP3 at 1R/2R/3R, and approximate 25x margin-return figures. If the setup is absent, invalidated, or lacks data, it reports that state instead of inventing a trade. Prices are based on closed candles and are not live execution quotes.

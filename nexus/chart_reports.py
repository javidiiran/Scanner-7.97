"""Per-asset multi-timeframe chart images for NEXUS Telegram reports.

Each image contains a 1H price chart with 15M SMC order-block zones,
three two-line MACD panels (1H/30M/15M), and 1H RSI. Each panel displays
the latest 50 closed candles; indicator warm-up uses the full fetched history.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle


INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}
VISIBLE_BARS = 50


def _number(value: Any) -> float | None:
    try:
        n = float(value)
        return n if n == n and abs(n) != float("inf") else None
    except (TypeError, ValueError):
        return None


def closed_candles(raw: list[dict], timeframe: str, now_ms: int | None = None) -> list[dict]:
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    interval = INTERVAL_MS[timeframe]
    rows = []
    for candle in raw or []:
        ts = _number(candle.get("time"))
        if ts is None:
            continue
        if ts < 10_000_000_000:
            ts *= 1000
        ts = int(ts)
        if ts + interval > now_ms:
            continue
        row = {"time": ts}
        for key in ("open", "high", "low", "close", "volume"):
            row[key] = _number(candle.get(key))
        if all(row[k] is not None for k in ("open", "high", "low", "close")):
            rows.append(row)
    return sorted({x["time"]: x for x in rows}.values(), key=lambda x: x["time"])


def ema_series(values: list[float], period: int) -> list[float | None]:
    if len(values) < period:
        return [None] * len(values)
    result: list[float | None] = [None] * (period - 1)
    current = sum(values[:period]) / period
    result.append(current)
    alpha = 2.0 / (period + 1.0)
    for value in values[period:]:
        current = alpha * value + (1.0 - alpha) * current
        result.append(current)
    return result


def macd_lines(values: list[float]) -> tuple[list[float | None], list[float | None]]:
    fast, slow = ema_series(values, 12), ema_series(values, 26)
    macd = [((a - b) if a is not None and b is not None else None)
            for a, b in zip(fast, slow)]
    valid_start = next((i for i, value in enumerate(macd) if value is not None), len(macd))
    signal_valid = ema_series([x for x in macd[valid_start:] if x is not None], 9)
    signal: list[float | None] = [None] * valid_start + signal_valid
    signal = [None] * (len(macd) - len(signal)) + signal
    return macd, signal


def rsi_series(values: list[float], period: int = 14) -> list[float | None]:
    if len(values) <= period:
        return [None] * len(values)
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    output: list[float | None] = [None] * period
    def value() -> float:
        if avg_loss == 0:
            return 100.0 if avg_gain else 50.0
        return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    output.append(value())
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        output.append(value())
    return output



def sma_series(values: list[float | None], period: int = 9) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1:i + 1]
        if all(x is not None for x in window):
            result[i] = sum(window) / period
    return result


def find_15m_order_blocks(candles: list[dict]) -> list[dict]:
    """Conservative displacement-based OB approximation, using closed 15M bars."""
    found: list[dict] = []
    for i in range(5, len(candles)):
        current = candles[i]
        prior_high = max(x["high"] for x in candles[i - 5:i])
        prior_low = min(x["low"] for x in candles[i - 5:i])
        bullish = current["close"] > current["open"] and current["close"] > prior_high
        bearish = current["close"] < current["open"] and current["close"] < prior_low
        if bullish:
            origin = next((candles[j] for j in range(i - 1, max(-1, i - 4), -1)
                           if candles[j]["close"] < candles[j]["open"]), None)
            if origin:
                found.append({"side": "bullish", "time": origin["time"],
                              "low": origin["low"], "high": origin["high"]})
        elif bearish:
            origin = next((candles[j] for j in range(i - 1, max(-1, i - 4), -1)
                           if candles[j]["close"] > candles[j]["open"]), None)
            if origin:
                found.append({"side": "bearish", "time": origin["time"],
                              "low": origin["low"], "high": origin["high"]})
    # Keep only recent, non-duplicate zones to avoid obscuring the 1H price chart.
    unique = []
    seen = set()
    for zone in reversed(found):
        key = (zone["side"], round(zone["low"], 10), round(zone["high"], 10))
        if key not in seen:
            unique.append(zone)
            seen.add(key)
        if len(unique) >= 4:
            break
    return list(reversed(unique))


def _plot_candles(ax, candles: list[dict]) -> None:
    shown = candles[-VISIBLE_BARS:]
    if not shown:
        ax.text(0.5, 0.5, "Candle data unavailable", ha="center", va="center",
                transform=ax.transAxes)
        return
    dates = [datetime.fromtimestamp(x["time"] / 1000, tz=timezone.utc) for x in shown]
    width = 0.62 / 24.0  # date-axis units: ~62% of one hourly candle
    for date, candle in zip(dates, shown):
        up = candle["close"] >= candle["open"]
        color = "#16a34a" if up else "#dc2626"
        ax.vlines(date, candle["low"], candle["high"], color=color, linewidth=1.0)
        bottom = min(candle["open"], candle["close"])
        height = max(abs(candle["close"] - candle["open"]), abs(candle["close"]) * 0.00002)
        ax.add_patch(Rectangle((mdates.date2num(date) - width / 2, bottom), width, height,
                               facecolor=color, edgecolor=color, linewidth=0.6))
    ax.set_xlim(dates[0], dates[-1] + (dates[-1] - dates[0]) / 30)


def _plot_macd(ax, candles: list[dict], timeframe: str) -> None:
    shown = candles[-VISIBLE_BARS:]
    if len(candles) < 35 or not shown:
        ax.text(0.5, 0.5, f"{timeframe} MACD unavailable (need at least 35 closed candles)",
                ha="center", va="center", transform=ax.transAxes)
        return
    values = [x["close"] for x in candles]
    macd, signal = macd_lines(values)
    offset = len(candles) - len(shown)
    dates = [datetime.fromtimestamp(x["time"] / 1000, tz=timezone.utc) for x in shown]
    line = macd[offset:]
    sig = signal[offset:]
    ax.plot(dates, line, label="MACD", linewidth=1.25)
    ax.plot(dates, sig, label="Signal", linewidth=1.1)
    ax.axhline(0, linewidth=0.7, alpha=0.55)
    ax.legend(loc="upper left", fontsize=7, ncol=2)
    ax.set_xlim(dates[0], dates[-1] + (dates[-1] - dates[0]) / 30)


def render_asset_chart(symbol: str, candles_by_tf: dict[str, list[dict]], output_path: str | Path) -> dict[str, Any]:
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    data = {tf: closed_candles(candles_by_tf.get(tf, []), tf, now_ms)
            for tf in ("1h", "30m", "15m")}
    fig, axes = plt.subplots(
        5, 1, figsize=(15, 15), sharex=False,
        gridspec_kw={"height_ratios": [1.0, 2.4, 1.1, 1.1, 1.1]},
    )
    fig.suptitle(f"{symbol} | NEXUS multi-timeframe technical chart", fontsize=15, fontweight="bold")
    rsi_ax, price_ax, macd1_ax, macd30_ax, macd15_ax = axes
    h1 = data["1h"]
    _plot_candles(price_ax, h1)
    price_ax.set_title("1H price | last 50 closed candles | 15M SMC order-block zones", loc="left", fontsize=10)
    if h1:
        x0 = datetime.fromtimestamp(h1[-VISIBLE_BARS]["time"] / 1000, tz=timezone.utc) if len(h1) >= VISIBLE_BARS else datetime.fromtimestamp(h1[0]["time"] / 1000, tz=timezone.utc)
        x1 = datetime.fromtimestamp(h1[-1]["time"] / 1000, tz=timezone.utc)
        zones = find_15m_order_blocks(data["15m"])
        for zone in zones:
            start = datetime.fromtimestamp(zone["time"] / 1000, tz=timezone.utc)
            if start < x0:
                start = x0
            if start > x1:
                continue
            color = "#16a34a" if zone["side"] == "bullish" else "#dc2626"
            start_num = mdates.date2num(start)
            end_num = mdates.date2num(x1)
            price_ax.add_patch(Rectangle(
                (start_num, zone["low"]), max(0.001, end_num - start_num),
                zone["high"] - zone["low"], facecolor=color, edgecolor=color,
                alpha=0.12, linewidth=0.8,
            ))
            price_ax.text(start, zone["high"], f"15M {zone['side']} OB",
                          fontsize=6, color=color, va="bottom")
        price_ax.legend(
            handles=[
                Rectangle((0, 0), 1, 1, color="#16a34a", alpha=0.25, label="15M Bullish OB"),
                Rectangle((0, 0), 1, 1, color="#dc2626", alpha=0.25, label="15M Bearish OB"),
            ], loc="upper left", fontsize=7, ncol=2
        )
    else:
        price_ax.text(0.5, 0.5, "1H price data unavailable", ha="center", va="center",
                      transform=price_ax.transAxes)
    for ax, tf in ((macd1_ax, "1h"), (macd30_ax, "30m"), (macd15_ax, "15m")):
        _plot_macd(ax, data[tf], tf.upper())
        ax.set_title(f"MACD {tf.upper()} | MACD line + Signal line | last 50 candles", loc="left", fontsize=9)
    h1_shown = h1[-VISIBLE_BARS:]
    if len(h1) > 14 and h1_shown:
        values = [x["close"] for x in h1]
        rsi = rsi_series(values)[-len(h1_shown):]
        dates = [datetime.fromtimestamp(x["time"] / 1000, tz=timezone.utc) for x in h1_shown]
        rsi_signal = sma_series(rsi_series(values), 9)[-len(h1_shown):]
        rsi_ax.plot(dates, rsi, label="RSI 14", linewidth=1.25)
        rsi_ax.plot(dates, rsi_signal, label="RSI Signal 9", linewidth=1.1, linestyle="--")
        rsi_ax.axhline(70, linestyle="--", linewidth=0.7)
        rsi_ax.axhline(30, linestyle="--", linewidth=0.7)
        rsi_ax.set_ylim(0, 100)
        rsi_ax.legend(loc="upper left", fontsize=7)
        rsi_ax.set_xlim(dates[0], dates[-1] + (dates[-1] - dates[0]) / 30)
    else:
        rsi_ax.text(0.5, 0.5, "1H RSI unavailable", ha="center", va="center",
                    transform=rsi_ax.transAxes)
    rsi_ax.set_title("RSI 1H (14) + Signal (SMA 9) | last 50 candles", loc="left", fontsize=9)
    for ax in axes:
        ax.grid(True, alpha=0.18)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M", tz=timezone.utc))
        ax.tick_params(axis="x", labelsize=7)
    fig.tight_layout(rect=(0, 0, 1, 0.975))
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=135, bbox_inches="tight")
    plt.close(fig)
    return {
        "symbol": symbol, "path": str(path),
        "closed_candles": {tf: len(rows) for tf, rows in data.items()},
        "visible_candles": VISIBLE_BARS,
        "smc_15m_order_blocks": len(find_15m_order_blocks(data["15m"])),
        "status": "ok" if all(len(data[tf]) >= VISIBLE_BARS for tf in data) else "partial_data",
    }


def build_market_charts(symbols: list[str], output_dir: str, client: Any | None = None) -> dict[str, dict[str, Any]]:
    from .market_data import KrakenPublicClient
    client = client or KrakenPublicClient()
    symbols = sorted(set(str(x) for x in symbols if x))
    one_h, fail_1h = client.get_many_1h(symbols, lookback_hours=240)
    thirty_m, fail_30m = client.get_many_30m(symbols, lookback_hours=120)
    fifteen_m, fail_15m = client.get_many_15m(symbols, lookback_hours=60)
    manifest = {}
    for symbol in symbols:
        manifest[symbol] = render_asset_chart(
            symbol,
            {"1h": one_h.get(symbol, []), "30m": thirty_m.get(symbol, []),
             "15m": fifteen_m.get(symbol, [])},
            Path(output_dir) / f"{symbol.replace('/', '_')}.png",
        )
        manifest[symbol]["fetch_failures"] = {
            "1h": symbol in fail_1h, "30m": symbol in fail_30m, "15m": symbol in fail_15m,
        }
    return manifest

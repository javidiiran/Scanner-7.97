#!/usr/bin/env python3
"""Scanner 7.97 — full Kraken Spot + Futures scanner.

Signal pipeline (closed candles only): the symbol's 1h LazyBear Impulse MACD
direction; EITHER a same-direction standard 1h MACD/Signal crossover within
one to five complete closed hourly candles OR a same-direction standard 15m
MACD/Signal crossover within one to ten complete closed 15m candles; BTC's
standard 1h MACD main-line slope; 1h exhaustion and late-trend checks (momentum
deceleration, MACD-gap compression, failed breakout, and weak-volume candle);
15m trend-exhaustion checks; a fresh 5m SQZMOM turn in the latest six closed bars;
ADX 5m/15m; 1h RSI fatigue; standard 5m MACD main-line slope; final 1m
Impulse MACD MD main-line slope; per-symbol cooldown; and a final BTC 4h
Overall Technical Rating direction check. Every rejection stops that symbol's
progression through the pipeline. SMC reporting/chart overlays
are independent and never authorize, block, or suppress Scanner 7.97 signals.
BTC and XAUT remain permanent independent scan symbols. Report numbering uses
Asia/Tehran.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import time
import tempfile
import fcntl
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

# ---------------------------------------------------------------------------
# Kraken Spot + Futures endpoints and scanner settings
# ---------------------------------------------------------------------------
BASE_URL = "https://futures.kraken.com"
CHARTS_URL = f"{BASE_URL}/api/charts/v1"
INSTRUMENTS_URL = f"{BASE_URL}/derivatives/api/v3/instruments"
TICKERS_URL = f"{BASE_URL}/derivatives/api/v3/tickers"
SPOT_BASE_URL = "https://api.kraken.com"
SPOT_ASSET_PAIRS_URL = f"{SPOT_BASE_URL}/0/public/AssetPairs"
SPOT_OHLC_URL = f"{SPOT_BASE_URL}/0/public/OHLC"
SPOT_TIMEFRAME_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
SQZ_TIMEFRAME = "5m"
TF_15M = "15m"
SQZ_INTERVAL_MS = 5 * 60 * 1000
INTERVAL_15M_MS = 15 * 60 * 1000
MACD_TIMEFRAME = "1h"
MACD_INTERVAL_MS = 60 * 60 * 1000
XAUT_SYMBOL = "PF_XAUTUSD"
IMPULSE_LENGTH = 34
IMPULSE_SIGNAL_LENGTH = 9
CANDLE_LIMIT = 500
WORKERS = max(2, min(20, int(os.getenv("SCAN_WORKERS", "10"))))
STATE_PATH = Path(os.getenv("STATE_PATH", "state.json"))
# New key isolates this version from earlier FVG-based Scanner 7 state.
STATE_KEY = "scanner797_independent_pending_baskets_v1"

# LazyBear SQZMOM source inputs. Histogram val uses KC length 20; the other
# inputs are retained here to document the exact source defaults.
BB_LENGTH = 20
BB_MULT = 2.0
KC_LENGTH = 20
KC_MULT = 1.5
USE_TRUE_RANGE = True


# ADX confirmation: standard Wilder DMI/ADX must exceed 20 on both 5m and 15m.
ADX_LENGTH = 14
ADX_MINIMUM = 20.0  # Signals require ADX strictly greater than 20.
DAILY_STRENGTH_LENGTH = 14
DAILY_INTERVAL_MS = 24 * 60 * 60 * 1000
SIGNAL_COOLDOWN_MS = 60 * 60 * 1000  # Per-symbol, shared BUY/SELL cooldown.

from zoneinfo import ZoneInfo

REPORT_TIMEZONE = ZoneInfo("Asia/Tehran")
PENDING_15M_MS = 30 * 60 * 1000
PENDING_RSI_MS = 60 * 60 * 1000
PENDING_FINAL_IMPULSE_MS = 60 * 60 * 1000
PENDING_TECHNICAL_RATINGS_MS = 30 * 60 * 1000
INTERVAL_1M_MS = 60 * 1000
INTERVAL_1H_MS = 60 * 60 * 1000

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S UTC",
)
LOG = logging.getLogger("scanner7.97")

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Scanner7.97-BTC-Impulse-MACD-Gates/1.0", "Accept": "application/json"})


@dataclass(frozen=True)
class Candle:
    time: int  # open timestamp in milliseconds
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


def request_json(url: str, params: dict | None = None, attempts: int = 4) -> dict:
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = SESSION.get(url, params=params, timeout=25)
            if response.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {response.status_code}")
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise RuntimeError("Kraken returned a non-object JSON payload")
            if payload.get("result") == "error":
                raise RuntimeError(str(payload))
            return payload
        except Exception as exc:  # retry transient API/network failures
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(1.0 + attempt * 1.5)
    raise RuntimeError(f"Request failed: {url}: {last_error}")


def get_instruments() -> list[dict]:
    payload = request_json(INSTRUMENTS_URL)
    instruments = payload.get("instruments", [])
    accepted_types = {"futures_inverse", "futures_vanilla", "flexible_futures"}
    result: list[dict] = []
    for item in instruments:
        symbol = str(item.get("symbol", "")).upper()
        kind = str(item.get("type", "")).lower()
        if not symbol or kind not in accepted_types:
            continue
        if item.get("tradeable") is False or item.get("suspended") is True:
            continue
        result.append(item)
    if not result:
        raise RuntimeError("Kraken returned no tradable Futures instruments")
    return result


def get_tickers() -> dict[str, dict]:
    payload = request_json(TICKERS_URL)
    return {
        str(row.get("symbol", "")).upper(): row
        for row in payload.get("tickers", [])
        if row.get("symbol")
    }


def get_spot_instruments() -> list[dict]:
    """Return every online Kraken Spot pair, with a collision-safe SPOT_ symbol namespace."""
    payload = request_json(SPOT_ASSET_PAIRS_URL)
    if payload.get("error"):
        raise RuntimeError(f"Kraken Spot AssetPairs error: {payload['error']}")
    result: list[dict] = []
    for pair_key, row in payload.get("result", {}).items():
        if not isinstance(row, dict):
            continue
        altname = str(row.get("altname", "")).strip().upper()
        status = str(row.get("status", "online")).lower()
        wsname = str(row.get("wsname", "")).strip()
        if not altname or not wsname or status != "online" or altname.endswith(".D"):
            continue
        result.append({"symbol": f"SPOT_{altname}", "pair": wsname,
                       "type": "spot", "market_type": "SPOT",
                       "spot_pair_key": str(pair_key)})
    if not result:
        raise RuntimeError("Kraken returned no online Spot pairs")
    return sorted(result, key=lambda row: row["symbol"])


def market_type_for_symbol(symbol: str) -> str:
    return "SPOT" if str(symbol).upper().startswith("SPOT_") else "FUTURES"


def normalize_market_scope(value: str | None) -> str:
    """Only the two user-selectable scopes are accepted; default keeps both markets."""
    return "futures" if str(value or "").strip().lower() == "futures" else "futures_spot"


def pick_btc_symbol(instruments: list[dict]) -> str:
    symbols = {str(row.get("symbol", "")).upper() for row in instruments}
    for candidate in ("PF_XBTUSD", "PI_XBTUSD", "FI_XBTUSD", "FF_XBTUSD", "PF_BTCUSD", "PI_BTCUSD"):
        if candidate in symbols:
            return candidate
    candidates = sorted(s for s in symbols if "XBT" in s or "BTC" in s)
    if not candidates:
        raise RuntimeError("Could not identify a BTC futures contract on Kraken")
    return candidates[0]


def _timestamp_ms(value: Any) -> int:
    stamp = int(float(value))
    # Kraken chart timestamps are normally milliseconds; tolerate seconds.
    return stamp * 1000 if stamp < 100_000_000_000 else stamp


def fetch_candles(symbol: str, timeframe: str, interval_ms: int) -> list[Candle]:
    """Fetch closed OHLC candles from the correct Kraken market for this symbol."""
    now_ms = int(time.time() * 1000)
    unique: dict[int, Candle] = {}
    if market_type_for_symbol(symbol) == "SPOT":
        pair = str(symbol).upper()[5:]
        minutes = SPOT_TIMEFRAME_MINUTES.get(timeframe)
        if minutes is None:
            raise ValueError(f"Unsupported Kraken Spot timeframe: {timeframe}")
        payload = request_json(SPOT_OHLC_URL, params={"pair": pair, "interval": minutes})
        if payload.get("error"):
            raise RuntimeError(f"Kraken Spot OHLC error for {symbol} {timeframe}: {payload['error']}")
        rows = next((v for k, v in payload.get("result", {}).items() if k != "last"), [])
        for row in rows:
            try:
                candle = Candle(_timestamp_ms(row[0]), float(row[1]), float(row[2]),
                                float(row[3]), float(row[4]), float(row[6] or 0))
                if not all(math.isfinite(v) for v in (candle.open,candle.high,candle.low,candle.close)):
                    continue
                if candle.high < max(candle.open,candle.close,candle.low) or candle.low > min(candle.open,candle.close,candle.high):
                    continue
                if candle.time + interval_ms <= now_ms:
                    unique[candle.time] = candle
            except (IndexError, TypeError, ValueError, OverflowError):
                continue
    else:
        payload = request_json(f"{CHARTS_URL}/trade/{symbol}/{timeframe}", params={"count": CANDLE_LIMIT})
        for row in payload.get("candles", []):
            try:
                candle = Candle(
                    time=_timestamp_ms(row["time"]), open=float(row["open"]),
                    high=float(row["high"]), low=float(row["low"]), close=float(row["close"]),
                    volume=float(row.get("volume", 0) or 0),
                )
                if not all(math.isfinite(v) for v in (candle.open,candle.high,candle.low,candle.close)):
                    continue
                if candle.high < max(candle.open,candle.close,candle.low) or candle.low > min(candle.open,candle.high,candle.close):
                    continue
                if candle.time + interval_ms <= now_ms:
                    unique[candle.time] = candle
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
    return [unique[key] for key in sorted(unique)]

def candle_is_stale(candle: Candle, interval_ms: int, now_ms: int | None = None) -> bool:
    """Allow at most one full bar of lag; reject future or older candles."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    expected_latest_open = (now_ms // interval_ms) * interval_ms - interval_ms
    lag_ms = expected_latest_open - candle.time
    return lag_ms < 0 or lag_ms > interval_ms


# ---------------------------------------------------------------------------
# SQZMOM_LB: exact LazyBear histogram `val` and bcolor semantics
# ---------------------------------------------------------------------------
def sma(values: list[float | None], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    for i in range(length - 1, len(values)):
        window = values[i - length + 1:i + 1]
        if all(value is not None for value in window):
            out[i] = sum(float(value) for value in window) / length
    return out


def rolling_extreme(values: list[float], length: int, highest: bool) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    fn = max if highest else min
    for i in range(length - 1, len(values)):
        out[i] = fn(values[i - length + 1:i + 1])
    return out


def linreg_endpoint(values: list[float | None], length: int) -> list[float | None]:
    """Equivalent to Pine linreg(source, length, 0)."""
    out: list[float | None] = [None] * len(values)
    x_mean = (length - 1) / 2.0
    denominator = sum((x - x_mean) ** 2 for x in range(length))
    for i in range(length - 1, len(values)):
        window = values[i - length + 1:i + 1]
        if any(value is None for value in window):
            continue
        y_mean = sum(float(value) for value in window) / length
        slope = sum((x - x_mean) * (float(window[x]) - y_mean) for x in range(length)) / denominator
        out[i] = y_mean + slope * (length - 1 - x_mean)
    return out


def sqzmom_histogram(candles: list[Candle]) -> list[float | None]:
    """LazyBear: linreg(close - avg(avg(highest, lowest), sma(close)), 20, 0)."""
    highs = [c.high for c in candles]
    lows = [c.low for c in candles]
    closes: list[float | None] = [c.close for c in candles]
    highest = rolling_extreme(highs, KC_LENGTH, True)
    lowest = rolling_extreme(lows, KC_LENGTH, False)
    close_average = sma(closes, KC_LENGTH)
    source: list[float | None] = [None] * len(candles)
    for i in range(len(candles)):
        if highest[i] is None or lowest[i] is None or close_average[i] is None:
            continue
        mid_hl = (float(highest[i]) + float(lowest[i])) / 2.0
        source[i] = closes[i] - ((mid_hl + float(close_average[i])) / 2.0)
    return linreg_endpoint(source, KC_LENGTH)


def histogram_color(value: float, previous: float) -> str:
    # Pine: val>0 ? (val>nz(val[1]) ? lime : green)
    #                 : (val<nz(val[1]) ? red : maroon)
    if value > 0.0:
        return "LIGHT_GREEN" if value > previous else "DARK_GREEN"
    return "LIGHT_RED" if value < previous else "DARK_RED"


def histogram_colors(histogram: list[float | None]) -> list[str | None]:
    colors: list[str | None] = [None] * len(histogram)
    for i, value in enumerate(histogram):
        if value is None:
            continue
        previous = histogram[i - 1] if i > 0 else None
        colors[i] = histogram_color(float(value), 0.0 if previous is None else float(previous))
    return colors


def sqzmom_direction_from_line(last_bars: list[float | None]) -> str | None:
    """Detect a fresh slope reversal over three or four CLOSED SQZMOM bars.

    BUY requires a prior falling segment followed by a rising latest segment;
    SELL requires a prior rising segment followed by a falling latest segment.
    The histogram's position relative to zero is irrelevant.
    """
    if len(last_bars) not in (3, 4) or any(value is None for value in last_bars):
        return None
    try:
        values = [float(value) for value in last_bars]
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(value) for value in values):
        return None
    slopes = [right-left for left,right in zip(values,values[1:])]
    # The reversal must be on the newest segment: prior segments may be
    # opposite or flat, but must not already have turned back earlier.
    if slopes[-1] > 0 and all(slope <= 0 for slope in slopes[:-1]) and any(slope < 0 for slope in slopes[:-1]):
        return "BUY"
    if slopes[-1] < 0 and all(slope >= 0 for slope in slopes[:-1]) and any(slope > 0 for slope in slopes[:-1]):
        return "SELL"
    return None


def adx_values(candles: list[Candle], length: int = ADX_LENGTH) -> list[float | None]:
    """Calculate standard Wilder ADX from the supplied candle timeframe."""
    n = len(candles)
    result: list[float | None] = [None] * n
    if n < (2 * length):
        return result

    plus_dm: list[float] = [0.0] * n
    minus_dm: list[float] = [0.0] * n
    true_range: list[float] = [0.0] * n
    for i in range(1, n):
        up_move = candles[i].high - candles[i - 1].high
        down_move = candles[i - 1].low - candles[i].low
        plus_dm[i] = up_move if up_move > down_move and up_move > 0 else 0.0
        minus_dm[i] = down_move if down_move > up_move and down_move > 0 else 0.0
        true_range[i] = max(
            candles[i].high - candles[i].low,
            abs(candles[i].high - candles[i - 1].close),
            abs(candles[i].low - candles[i - 1].close),
        )

    smoothed_tr: list[float | None] = [None] * n
    smoothed_plus: list[float | None] = [None] * n
    smoothed_minus: list[float | None] = [None] * n
    first = length
    smoothed_tr[first] = sum(true_range[1:first + 1])
    smoothed_plus[first] = sum(plus_dm[1:first + 1])
    smoothed_minus[first] = sum(minus_dm[1:first + 1])
    for i in range(first + 1, n):
        smoothed_tr[i] = float(smoothed_tr[i - 1]) - float(smoothed_tr[i - 1]) / length + true_range[i]
        smoothed_plus[i] = float(smoothed_plus[i - 1]) - float(smoothed_plus[i - 1]) / length + plus_dm[i]
        smoothed_minus[i] = float(smoothed_minus[i - 1]) - float(smoothed_minus[i - 1]) / length + minus_dm[i]

    dx: list[float | None] = [None] * n
    for i in range(first, n):
        tr = smoothed_tr[i]
        if tr is None or tr == 0:
            continue
        pdi = 100.0 * float(smoothed_plus[i]) / tr
        mdi = 100.0 * float(smoothed_minus[i]) / tr
        denominator = pdi + mdi
        if denominator:
            dx[i] = 100.0 * abs(pdi - mdi) / denominator

    seed_index = 2 * length - 1
    if seed_index >= n or any(v is None for v in dx[first:seed_index + 1]):
        return result
    result[seed_index] = sum(float(v) for v in dx[first:seed_index + 1]) / length
    for i in range(seed_index + 1, n):
        if dx[i] is not None and result[i - 1] is not None:
            result[i] = ((float(result[i - 1]) * (length - 1)) + float(dx[i])) / length
    return result


def detect_sqzmom_signal(candles: list[Candle]) -> tuple[str | None, list[str] | None, str | None]:
    """Use a fresh three/four-bar LazyBear slope reversal; zero-line position is irrelevant."""
    histogram = sqzmom_histogram(candles)
    sample = histogram[-4:] if len(histogram) >= 4 else histogram[-3:]
    direction = sqzmom_direction_from_line(sample)
    if direction is None and len(sample) == 4:
        direction = sqzmom_direction_from_line(sample[-3:])
    if direction is None:
        return None, None, None
    pattern = ["DOWN", "VALLEY", "UP"] if direction == "BUY" else ["UP", "PEAK", "DOWN"]
    return direction, pattern, None



def ema(values: list[float], length: int) -> list[float | None]:
    """Recursive EMA seeded with the first source value."""
    out: list[float | None] = [None] * len(values)
    if not values:
        return out
    alpha = 2.0 / (length + 1.0)
    previous = values[0]
    out[0] = previous
    for i in range(1, len(values)):
        previous = alpha * values[i] + (1.0 - alpha) * previous
        out[i] = previous
    return out


# ---------------------------------------------------------------------------
# Trend-exhaustion filter (15m, closed candles only)
# ---------------------------------------------------------------------------
EXHAUSTION_RSI_LENGTH = 14
EXHAUSTION_EMA_LENGTH = 20
EXHAUSTION_ATR_LENGTH = 14
EXHAUSTION_LOOKBACK = 30
EXHAUSTION_PIVOT_LEFT = 3
EXHAUSTION_PIVOT_RIGHT = 3
EXHAUSTION_MAX_PIVOT_AGE = 6
EXHAUSTION_ATR_DISTANCE = 1.5


def rsi_values(closes: list[float], length: int = EXHAUSTION_RSI_LENGTH) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= length:
        return out
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    avg_gain = sum(gains[:length]) / length
    avg_loss = sum(losses[:length]) / length
    out[length] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(length + 1, len(closes)):
        avg_gain = ((avg_gain * (length - 1)) + gains[i - 1]) / length
        avg_loss = ((avg_loss * (length - 1)) + losses[i - 1]) / length
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def atr_values(candles: list[Candle], length: int = EXHAUSTION_ATR_LENGTH) -> list[float | None]:
    out: list[float | None] = [None] * len(candles)
    if len(candles) < length:
        return out
    true_ranges = []
    for i, candle in enumerate(candles):
        previous_close = candles[i - 1].close if i else candle.close
        true_ranges.append(max(candle.high - candle.low,
                               abs(candle.high - previous_close),
                               abs(candle.low - previous_close)))
    current = sum(true_ranges[:length]) / length
    out[length - 1] = current
    for i in range(length, len(candles)):
        current = ((current * (length - 1)) + true_ranges[i]) / length
        out[i] = current
    return out


def _confirmed_pivots(values: list[float], left: int, right: int,
                      start: int, end: int, highest: bool) -> list[int]:
    pivots: list[int] = []
    for i in range(max(start, left), min(end, len(values) - right - 1) + 1):
        window = values[i-left:i+right+1]
        center = values[i]
        if highest:
            valid = center == max(window) and any(center > v for j, v in enumerate(window) if j != left)
        else:
            valid = center == min(window) and any(center < v for j, v in enumerate(window) if j != left)
        if valid:
            pivots.append(i)
    return pivots


def exhaustion_blocks_signal(candles: list[Candle], direction: str) -> bool:
    """True only when overextension and opposing confirmed RSI divergence coincide."""
    if direction not in ("BUY", "SELL") or len(candles) < 60:
        return False
    closes = [c.close for c in candles]
    ema_series = ema(closes, EXHAUSTION_EMA_LENGTH)
    atr_series = atr_values(candles)
    rsi_series = rsi_values(closes)
    last_ema, last_atr = ema_series[-1], atr_series[-1]
    if last_ema is None or last_atr is None or last_atr <= 0:
        return False
    distance = closes[-1] - float(last_ema)
    overextended = (distance >= EXHAUSTION_ATR_DISTANCE * float(last_atr)
                    if direction == "BUY" else
                    distance <= -EXHAUSTION_ATR_DISTANCE * float(last_atr))
    if not overextended:
        return False

    end = len(candles) - EXHAUSTION_PIVOT_RIGHT - 1
    start = max(EXHAUSTION_PIVOT_LEFT, len(candles) - EXHAUSTION_LOOKBACK)
    price_values = [c.high for c in candles] if direction == "BUY" else [c.low for c in candles]
    pivots = _confirmed_pivots(price_values, EXHAUSTION_PIVOT_LEFT,
                               EXHAUSTION_PIVOT_RIGHT, start, end,
                               highest=(direction == "BUY"))
    # The newest pivot must be recent and RSI must have a value at both pivots.
    pivots = [i for i in pivots if rsi_series[i] is not None]
    if len(pivots) < 2 or (len(candles) - 1 - pivots[-1]) > EXHAUSTION_MAX_PIVOT_AGE:
        return False
    older, newer = pivots[-2], pivots[-1]
    if direction == "BUY":
        return (price_values[newer] > price_values[older]
                and float(rsi_series[newer]) < float(rsi_series[older]))
    return (price_values[newer] < price_values[older]
            and float(rsi_series[newer]) > float(rsi_series[older]))


def smma(values: list[float], length: int) -> list[float | None]:
    """TradingView/Pine RMA-style SMMA, seeded with the first SMA window."""
    out: list[float | None] = [None] * len(values)
    if len(values) < length:
        return out
    seed = sum(values[:length]) / length
    out[length - 1] = seed
    previous = seed
    for i in range(length, len(values)):
        previous = (previous * (length - 1) + values[i]) / length
        out[i] = previous
    return out


def zlema(values: list[float], length: int) -> list[float | None]:
    """LazyBear's published ZLEMA: EMA(src) + (EMA(src) - EMA(EMA(src)))."""
    if not values or length < 1:
        return [None] * len(values)
    ema1 = ema(values, length)
    ema2 = ema([float(value) for value in ema1], length)
    return [float(first) + (float(first) - float(second))
            for first, second in zip(ema1, ema2)]


def impulse_macd_series(candles: list[Candle]) -> tuple[list[float | None], list[float | None]]:
    """LazyBear Impulse MACD (MD) and SMA signal using the actual ZLEMA formula.

    Source: hlc3; hi/lo: SMMA(34); mi: LazyBear ZLEMA(hlc3, 34),
    defined as EMA(src) + (EMA(src) - EMA(EMA(src))).
    MD = mi-hi when mi>hi, mi-lo when mi<lo, otherwise zero;
    Signal = SMA(MD, 9).
    """
    if not candles:
        return [], []
    source = [(c.high + c.low + c.close) / 3.0 for c in candles]
    hi = smma([c.high for c in candles], IMPULSE_LENGTH)
    lo = smma([c.low for c in candles], IMPULSE_LENGTH)
    mi = zlema(source, IMPULSE_LENGTH)

    # Preserve Pine/LazyBear warm-up na values. A bar before SMMA(34)
    # exists is NOT an MD=0 neutral bar; it is unavailable data.
    md: list[float | None] = []
    for i, value in enumerate(mi):
        if value is None or hi[i] is None or lo[i] is None:
            md.append(None)
        elif value > float(hi[i]):
            md.append(value - float(hi[i]))
        elif value < float(lo[i]):
            md.append(value - float(lo[i]))
        else:
            # This is a genuine LazyBear neutral bar: ZLEMA is inside SMMA bands.
            md.append(0.0)
    # Pine ta.sma(md, 9) remains na until nine consecutive valid MD values exist.
    signal_line = sma(md, IMPULSE_SIGNAL_LENGTH)
    return md, signal_line


def impulse_macd_valid_positions(
    md: list[float | None], signal: list[float | None]
) -> list[tuple[int, str]]:
    """Return indexed valid MD/Signal positions, skipping unavailable and exact neutral bars.

    MD == 0 is the only MD-zero neutral zone produced by LazyBear's formula.
    Exact MD == Signal bars are also ignored. No epsilon/tolerance is applied.
    """
    valid: list[tuple[int, str]] = []
    for index, (md_value, signal_value) in enumerate(zip(md, signal)):
        if md_value is None or signal_value is None:
            continue
        try:
            md_number = float(md_value)
            signal_number = float(signal_value)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(md_number) or not math.isfinite(signal_number):
            continue
        if md_number == 0.0 or md_number == signal_number:
            continue
        valid.append((index, "BUY" if md_number > signal_number else "SELL"))
    return valid


def _impulse_1m_reversal_confirmation_time(
    candles: list[Candle],
    md: list[float | None],
    signal_line: list[float | None],
    direction: str,
    since_ms: int,
    now_ms: int,
) -> int | None:
    """Return the close time of the first aligned 1m bar after an opposite bar,
    considering only fully closed 1m bars that opened after the pending wait began.
    """
    if direction not in ("BUY", "SELL"):
        return None
    first_open_after_start = (
        (int(since_ms) + INTERVAL_1M_MS - 1) // INTERVAL_1M_MS
    ) * INTERVAL_1M_MS
    opposite_seen = False
    for index, bar_direction in impulse_macd_valid_positions(md, signal_line):
        if index >= len(candles):
            continue
        candle = candles[index]
        if candle.time < first_open_after_start:
            continue
        close_time = candle.time + INTERVAL_1M_MS
        if close_time > int(now_ms):
            continue
        if bar_direction != direction:
            opposite_seen = True
        elif opposite_seen:
            return close_time
    return None


def _impulse_1m_direction_confirmation_time(
    candles: list[Candle],
    md: list[float | None],
    signal_line: list[float | None],
    direction: str,
    since_ms: int,
    now_ms: int,
) -> int | None:
    """Confirm main Impulse MACD (MD) slope using the latest two available
    CLOSED 1m observations within the latest five 1m candle slots. If a bar
    or MD value is missing, fall back to the next available closed bar.
    Normalize slope by elapsed candle time; Signal/histogram are not used.
    """
    if direction not in ("BUY", "SELL"):
        return None
    first_open = ((int(since_ms) + INTERVAL_1M_MS - 1) // INTERVAL_1M_MS) * INTERVAL_1M_MS
    limit = min(len(candles), len(md))
    latest_closed_open = (int(now_ms) // INTERVAL_1M_MS) * INTERVAL_1M_MS - INTERVAL_1M_MS
    window_start = latest_closed_open - 4 * INTERVAL_1M_MS
    available: list[tuple[int, float]] = []
    for i in range(limit):
        candle_open = int(candles[i].time)
        if candle_open < max(first_open, window_start) or candle_open > latest_closed_open:
            continue
        if candle_open + INTERVAL_1M_MS > int(now_ms) or md[i] is None:
            continue
        try:
            md_value = float(md[i])
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(md_value):
            continue
        available.append((candle_open, md_value))
    # Duplicate timestamps are not separate observations.
    by_time = {candle_time: value for candle_time, value in available}
    points = sorted(by_time.items())[-2:]
    if len(points) != 2:
        return None
    previous_time, previous_md = points[0]
    latest_time, latest_md = points[1]
    elapsed_ms = latest_time - previous_time
    if elapsed_ms <= 0:
        return None
    # Express the slope per minute so missing candle intervals are accounted for.
    slope_per_minute = (latest_md - previous_md) / (elapsed_ms / INTERVAL_1M_MS)
    if (direction == "BUY" and slope_per_minute > 0) or (
        direction == "SELL" and slope_per_minute < 0
    ):
        return latest_time + INTERVAL_1M_MS
    return None


def impulse_macd_neutral_positions(
    md: list[float | None], signal: list[float | None]
) -> dict[str, list[int]]:
    """Return exact neutral bar indices for chart highlighting (no epsilon)."""
    zero_positions: list[int] = []
    equal_positions: list[int] = []
    for index, (md_value, signal_value) in enumerate(zip(md, signal)):
        if md_value is None or signal_value is None:
            continue
        try:
            md_number = float(md_value)
            signal_number = float(signal_value)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(md_number) or not math.isfinite(signal_number):
            continue
        if md_number == 0.0:
            zero_positions.append(index)
        if md_number == signal_number:
            equal_positions.append(index)
    return {"md_zero": zero_positions, "md_equals_signal": equal_positions}


def _draw_impulse_neutral_zones(ax: Any, md: list[float],
                                signal: list[float | None]) -> None:
    """Visibly shade exact MD=0 and MD=Signal neutral runs on every Impulse chart."""
    neutral = impulse_macd_neutral_positions(md, signal)
    for key, color, label in (
        ("md_zero", "#78909C", "MD = 0 | neutral"),
        ("md_equals_signal", "#FFB74D", "MD = Signal | neutral"),
    ):
        positions = neutral[key]
        if not positions:
            continue
        runs: list[tuple[int, int]] = []
        start = previous = positions[0]
        for position in positions[1:]:
            if position == previous + 1:
                previous = position
                continue
            runs.append((start, previous))
            start = previous = position
        runs.append((start, previous))
        for run_index, (first, last) in enumerate(runs):
            ax.axvspan(first - 0.5, last + 0.5, color=color, alpha=0.20,
                       zorder=0, label=label if run_index == 0 else None)
        if key == "md_zero":
            ax.scatter(positions, [0.0] * len(positions), marker="s", s=34,
                       facecolors="none", edgecolors=color, linewidths=1.2,
                       zorder=4)
        else:
            ax.scatter(positions, [float(md[i]) for i in positions], marker="x",
                       s=38, color=color, linewidths=1.4, zorder=4)


def impulse_macd_transition_markers(
    md: list[float | None], signal: list[float | None]
) -> list[tuple[int, str]]:
    """Return every direction-change marker between consecutive valid bars."""
    valid = impulse_macd_valid_positions(md, signal)
    return [
        (valid[i][0], valid[i][1])
        for i in range(1, len(valid))
        if valid[i - 1][1] != valid[i][1]
    ]


def impulse_direction_from_values(md: list[float | None], signal: list[float | None],
                                  reference_price: float) -> str | None:
    """Return the latest valid MD/Signal position; no crossover is required.

    The reference_price argument is retained for call compatibility. MD==0
    and MD==Signal bars are skipped; the latest remaining position determines
    BUY (MD>Signal) or SELL (MD<Signal), even if prior bars had the same side.
    """
    valid = impulse_macd_valid_positions(md, signal)
    return valid[-1][1] if valid else None


def impulse_macd_direction(candles: list[Candle]) -> str | None:
    """Latest closed-candle LazyBear Impulse MACD line-position direction."""
    if len(candles) < IMPULSE_LENGTH + IMPULSE_SIGNAL_LENGTH + 2:
        return None
    md, signal_line = impulse_macd_series(candles)
    return impulse_direction_from_values(md, signal_line, candles[-1].close)


def symbol_macd_confirmation_direction(macd_1h_direction: str | None) -> str | None:
    """Only the symbol's latest closed 1h Impulse MACD line position confirms its signal direction."""
    return macd_1h_direction if macd_1h_direction in ("BUY", "SELL") else None


def _recent_aligned_hourly_crossover(
    candles: list[Candle], markers: list[tuple[int, str]],
    direction: str, now_ms: int
) -> bool:
    """Return whether the latest closed 1h crossover matches direction and is <=4h old."""
    if direction not in ("BUY", "SELL") or not markers:
        return False
    index, crossover_direction = markers[-1]
    if crossover_direction != direction or index < 0 or index >= len(candles):
        return False
    crossover_closed_at = candles[index].time + INTERVAL_1H_MS
    age_ms = int(now_ms) - crossover_closed_at
    return 0 <= age_ms <= 4 * INTERVAL_1H_MS


def has_recent_aligned_hourly_macd_crossover(
    candles: list[Candle], direction: str, now_ms: int | None = None
) -> bool:
    """Report-only 1h Impulse MD/Signal crossover label; never gates signal generation."""
    if len(candles) < IMPULSE_LENGTH + IMPULSE_SIGNAL_LENGTH + 2:
        return False
    md, signal_line = impulse_macd_series(candles)
    return _recent_aligned_hourly_crossover(
        candles, impulse_macd_transition_markers(md, signal_line), direction,
        int(time.time() * 1000) if now_ms is None else int(now_ms),
    )


# ---------------------------------------------------------------------------
# Price-change data and report formatting
# ---------------------------------------------------------------------------
def ticker_change_24h(ticker: dict | None) -> float | None:
    if not ticker:
        return None
    try:
        value = ticker.get("change24h")
        if value is not None:
            return float(value)
        last = ticker.get("last")
        open24 = ticker.get("open24h")
        if last is not None and open24 not in (None, 0, "0"):
            return (float(last) / float(open24) - 1.0) * 100.0
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return None


def _change_over_closed_bars(candles: list[Candle], periods: int, interval_ms: int) -> float | None:
    """Percent change over an exact number of contiguous, closed candles."""
    if periods < 1 or len(candles) < periods + 1:
        return None
    window = candles[-(periods + 1):]
    if any(window[i].time - window[i-1].time != interval_ms for i in range(1, len(window))):
        return None
    reference, latest = window[0].close, window[-1].close
    if not math.isfinite(reference) or not math.isfinite(latest) or reference <= 0:
        return None
    return (latest / reference - 1.0) * 100.0


def change_1h(candles: list[Candle]) -> float | None:
    """One-hour change from two contiguous closed 1h candles."""
    return _change_over_closed_bars(candles, 1, INTERVAL_1H_MS)


def fmt_pct(value: float | None) -> str:
    return "N/A" if value is None else f"{value:+.2f}%"


def sort_signals(items: list[dict[str, Any]], priority_direction: str) -> list[dict[str, Any]]:
    """Aligned direction first; BUY strongest gain and SELL largest drop first."""
    def rank(item: dict[str, Any]) -> tuple[int, int, int, float]:
        direction = item["direction"]
        value = item.get("change24h")
        aligned_rank = 0 if priority_direction in ("BUY", "SELL") and direction == priority_direction else 1
        direction_rank = 0 if direction == "BUY" else 1
        missing_rank = 1 if value is None else 0
        if value is None:
            movement_rank = 0.0
        elif direction == "BUY":
            movement_rank = -float(value)  # greatest positive change first
        else:
            movement_rank = float(value)   # most negative change first
        return aligned_rank, direction_rank, missing_rank, movement_rank
    return sorted(items, key=rank)



def analyze_hourly_market_phase(candles: list[Candle]) -> dict[str, Any]:
    """Analyze 1H regime/phase and MACD-location for reporting and end-phase gating."""
    unavailable = {
        "regime": "نامشخص", "phase": "نامشخص",
        "trend_score": None, "range_score": None,
        "macd_event": "بدون داده کافی", "detail": "داده کافی نیست",
    }
    # fetch_candles() already removes the still-forming candle.
    if len(candles) < 80:
        return unavailable

    closes = [c.close for c in candles]
    highs = [c.high for c in candles]
    lows = [c.low for c in candles]
    adx = adx_values(candles, 14)
    rsi = rsi_values(closes, 14)
    md, sig = impulse_macd_series(candles)
    if any(v is None for v in (adx[-1], adx[-4], rsi[-1], md[-1], sig[-1])):
        return unavailable

    lookback = 20
    travel = abs(closes[-1] - closes[-1-lookback])
    path = sum(abs(closes[i] - closes[i-1])
               for i in range(len(closes)-lookback, len(closes)))
    efficiency = travel / path if path > 0 else 0.0

    widths = []
    for end_idx in range(len(closes)-50, len(closes)+1):
        window = closes[end_idx-20:end_idx]
        if len(window) == 20:
            mean = sum(window) / 20.0
            variance = sum((x-mean)**2 for x in window) / 20.0
            widths.append(4.0 * math.sqrt(variance) / mean if mean else 0.0)
    baseline = sorted(widths[:-1])[len(widths[:-1])//2] if len(widths) > 2 else None
    compressed = bool(widths and baseline is not None and widths[-1] <= baseline * 1.10)

    adx_now, adx_prior = float(adx[-1]), float(adx[-4])
    range_score = ((35 if adx_now < 20 else 0)
                   + (35 if efficiency < 0.25 else 0)
                   + (30 if compressed else 0))
    hi, lo = max(highs[-48:]), min(lows[-48:])
    location = (closes[-1]-lo)/(hi-lo) if hi > lo else 0.5
    near_high, near_low = location >= 0.80, location <= 0.20

    histogram = [
        float(a)-float(b) if a is not None and b is not None else None
        for a, b in zip(md, sig)
    ]
    cross_age = None
    cross_direction = None
    for age in range(9):
        idx = len(histogram)-1-age
        if idx <= 0 or histogram[idx] is None or histogram[idx-1] is None:
            continue
        previous, current = float(histogram[idx-1]), float(histogram[idx])
        if previous <= 0 < current:
            cross_age, cross_direction = age, "bullish"
            break
        if previous >= 0 > current:
            cross_age, cross_direction = age, "bearish"
            break

    macd_event = "بدون تقاطع تازه"
    warning = ""
    if cross_age is not None and cross_age <= 3:
        if cross_direction == "bearish" and near_high:
            macd_event = "تقاطع نزولی نزدیک سقف"
            warning = "هشدار برگشت/تضعیف صعود؛ نیازمند تأیید قیمت"
        elif cross_direction == "bullish" and near_low:
            macd_event = "تقاطع صعودی نزدیک کف"
            warning = "هشدار برگشت/تضعیف نزول؛ نیازمند تأیید قیمت"
        elif cross_direction == "bullish" and near_high:
            macd_event = "تقاطع صعودی نزدیک سقف"
            warning = "شتاب صعودی/احتمال شکست؛ نه الزاماً برگشت"
        elif cross_direction == "bearish" and near_low:
            macd_event = "تقاطع نزولی نزدیک کف"
            warning = "شتاب نزولی/احتمال شکست کف؛ نه الزاماً برگشت"

    if range_score >= 65:
        return {
            "regime": "رنج", "phase": "بازار خنثی",
            "trend_score": 100-range_score, "range_score": range_score,
            "macd_event": macd_event,
            "detail": "ADX %.1f | ER %.2f | فشردگی نوسان %s | جایگاه %.0f%%" %
                      (adx_now, efficiency, "بله" if compressed else "خیر", location*100)
                      + ((" | " + warning) if warning else ""),
        }

    e20, e50 = ema(closes, 20), ema(closes, 50)
    bull = (e20[-1] is not None and e50[-1] is not None
            and e20[-1] > e50[-1] and e20[-1] > e20[-4])
    bear = (e20[-1] is not None and e50[-1] is not None
            and e20[-1] < e50[-1] and e20[-1] < e20[-4])
    hist_tail = [float(x) for x in histogram[-4:] if x is not None]
    if len(hist_tail) < 4:
        return unavailable
    hist_rising = hist_tail[-1] > hist_tail[-2] > hist_tail[-3]
    hist_falling = hist_tail[-1] < hist_tail[-2] < hist_tail[-3]
    macd_bull = float(md[-1]) > float(sig[-1])
    macd_bear = float(md[-1]) < float(sig[-1])

    # Early trend recognition: do not wait for EMA20/EMA50 alignment or a
    # high 1h ADX reading. Require price/EMA20 structure, EMA20 slope,
    # aligned Impulse MACD, a strengthening histogram, and minimum ER.
    ema20_rising = float(e20[-1]) > float(e20[-4])
    ema20_falling = float(e20[-1]) < float(e20[-4])
    early_bull = (
        not bull and closes[-1] > float(e20[-1]) and ema20_rising
        and macd_bull and hist_rising and efficiency >= 0.25
    )
    early_bear = (
        not bear and closes[-1] < float(e20[-1]) and ema20_falling
        and macd_bear and hist_falling and efficiency >= 0.25
    )
    early_direction = "صعودی" if early_bull else "نزولی" if early_bear else None
    direction = ("صعودی" if bull and macd_bull else
                 "نزولی" if bear and macd_bear else early_direction)
    weakening = (hist_falling if direction == "صعودی" else
                 hist_rising if direction == "نزولی" else False)
    rsi_now = float(rsi[-1])

    trend_score = min(100, (30 if adx_now >= 25 else 15 if adx_now >= 20 else 0)
                      + (25 if efficiency >= 0.45 else 12 if efficiency >= 0.30 else 0)
                      + (25 if direction else 0)
                      + (20 if ((hist_rising if direction == "صعودی" else hist_falling)
                                and direction) else 0))
    if direction is None:
        phase = "گذار / نامشخص"
    elif early_direction is not None:
        phase = "ابتدای روند"
    elif cross_age is not None and cross_age <= 4 and adx_now < 25:
        phase = "ابتدای روند"
    elif adx_now >= 22 and not weakening and efficiency >= 0.30:
        phase = "میانه روند"
    elif weakening and (adx_now < adx_prior
                        or (direction == "صعودی" and (rsi_now >= 68 or near_high))
                        or (direction == "نزولی" and (rsi_now <= 32 or near_low))):
        phase = "انتهای روند / احتمال فرسودگی"
    else:
        phase = "روند در حال شکل‌گیری"

    return {
        "regime": "روند " + direction if direction else "گذار / بدون جهت معتبر",
        "phase": phase, "trend_score": trend_score, "range_score": range_score,
        "macd_event": macd_event,
        "detail": "ADX %.1f | ER %.2f | RSI %.1f | جایگاه محدوده %.0f%%" %
                  (adx_now, efficiency, rsi_now, location*100)
                  + ((" | " + warning) if warning else ""),
    }

def compact_hourly_market_label(phase: dict[str, Any] | None) -> str:
    """Return concise Persian 1h direction and phase; never expose numeric scores."""
    if not isinstance(phase, dict):
        return "نامشخص - نامشخص"
    regime = str(phase.get("regime", "نامشخص"))
    if regime == "رنج":
        return "رنج -"
    if "صعودی" in regime:
        direction = "صعودی"
    elif "نزولی" in regime:
        direction = "نزولی"
    else:
        direction = "گذار"
    phase_name = str(phase.get("phase", "نامشخص"))
    if "ابتدای روند" in phase_name:
        stage = "ابتدای روند"
    elif "میانه روند" in phase_name:
        stage = "میانه روند"
    elif "انتهای روند" in phase_name:
        stage = "انتهای روند"
    elif "شکل‌گیری" in phase_name:
        stage = "در حال شکل‌گیری"
    elif "خنثی" in phase_name:
        stage = "خنثی"
    else:
        stage = "نامشخص"
    return f"{direction} - {stage}"


def build_report(report_number: int, btc_symbol: str, btc_data: dict[str, Any],
                 signals: list[dict[str, Any]], btc_rsi: float | None,
                 btc_ratings: dict[str, str] | None = None,
                 daily_strength_metrics: dict[str, dict[str, Any]] | None = None,
                 daily_adx_er_ranks: dict[str, dict[str, Any]] | None = None,
                  xaut_symbol: str = XAUT_SYMBOL,
                  xaut_data: dict[str, Any] | None = None,
                  include_signal_technical_details: bool = True) -> str:
    """Build the complete 7.97 text report. Telegram supports emphasis, not font colors."""
    lines = ["🔷 Scanner 7.97 | Kraken Spot + Futures",
             "SQZMOM 15m chart only | SQZMOM 5m turn → BTC 1h MACD direction + market/ADX/exhaustion → standard MACD 5m main-line slope → final 1m Impulse MACD main-line slope (two available closed bars in latest five)"]
    btc_direction = btc_data.get("macd_30m_direction") or "N/A"
    btc_has_final_signal = any(item.get("symbol") == btc_symbol for item in signals)
    btc_status = "FINAL SIGNAL" if btc_has_final_signal else "NO CONFIRMED SIGNAL"
    btc_market = (daily_strength_metrics or {}).get(str(btc_symbol).upper(), {})
    if not isinstance(btc_market, dict):
        btc_market = {}
    lines.extend(["", "━━ BTC STATUS ━━",
                  f"BTC: {btc_symbol} | {btc_status} | SQZMOM 15m line slope: {btc_data.get('sqz15_slope','N/A')}",
                  f"BTC standard MACD 1h slope (filter 3): {btc_data.get('macd_1h_filter_direction','N/A')}",
                  f"BTC Impulse MACD 1h (report-only): {btc_data.get('macd_1h_direction','N/A')}",
                  f"BTC Impulse MACD 30m (report-only): {btc_direction}",
                  f"BTC ADX 15m: {fmt_num(btc_data.get('adx_15m'))} | ER 15m: {fmt_num(btc_data.get('er_15m'))}",
                  f"BTC وضعیت بازار 1H: {compact_hourly_market_label({'regime': btc_market.get('market_regime'), 'phase': btc_market.get('market_phase')})} | Trend {fmt_num(btc_market.get('trend_score'))}/100 | Range {fmt_num(btc_market.get('range_score'))}/100",
                  f"RSI 1h: {btc_rsi:.2f}" if btc_rsi is not None else "RSI 1h: N/A"])
    rating_icons = {"BUY": "🟢", "SELL": "🔴", "NEUTRAL": "⚪", "N/A": "⚪"}
    lines.append("BTC Technical Ratings — " + " | ".join(
        f"{tf} {rating_icons.get(str((btc_ratings or {}).get(tf) or 'N/A').upper(), '⚪')}"
        for tf in ("5m", "15m", "30m", "1h", "4h", "1d")))
    if btc_rsi is not None and btc_rsi > 70:
        lines.append("🔴 𝗡𝗢 𝗕𝗨𝗬 — BTC RSI 1h is above 70 (informational warning)")
    elif btc_rsi is not None and btc_rsi < 30:
        lines.append("🔴 𝗡𝗢 𝗦𝗘𝗟𝗟 — BTC RSI 1h is below 30 (informational warning)")
    lines.append("BTC Impulse MACD (5m/15m/30m/1h/4h/1d): " + "/".join(
        str(btc_data.get(f"macd_{tf}_direction", "N/A"))
        for tf in ("5m", "15m", "30m", "1h", "4h", "1d")))
    xaut_data = xaut_data or {}
    xaut_signal = any(str(item.get("symbol","")).upper() == xaut_symbol.upper() for item in signals)
    xaut_market = (daily_strength_metrics or {}).get(str(xaut_symbol).upper(), {})
    if not isinstance(xaut_market, dict):
        xaut_market = {}
    lines.extend(["", "━━ XAUT / GOLD STATUS ━━",
                  f"XAUT: {xaut_symbol} | {'FINAL SIGNAL' if xaut_signal else 'MONITORED — NO CONFIRMED SIGNAL'}",
                  f"Impulse MACD 1h: {xaut_data.get('macd_1h_direction','N/A')} | RSI 1h: {fmt_num(xaut_data.get('rsi_1h'))}",
                  f"XAUT وضعیت بازار 1H: {compact_hourly_market_label({'regime': xaut_market.get('market_regime'), 'phase': xaut_market.get('market_phase')})} | Trend {fmt_num(xaut_market.get('trend_score'))}/100 | Range {fmt_num(xaut_market.get('range_score'))}/100",
                  f"SQZMOM 15m line slope: {xaut_data.get('sqz15_slope','N/A')}"])
    lines.extend(["", "━━ FINAL SIGNALS ━━"])
    if not signals:
        lines.append("No final BUY/SELL signals in this scan.")
    for item in signals:
        icon = "🟢" if item["direction"] == "BUY" else "🔴"
        # Telegram does not support colored font; the blue marker identifies the signal symbol.
        trend_tag = " | روند" if item.get("report_trend_label") else ""
        signal_line = (f"🔵 {item['symbol']} {icon}{trend_tag} | MARKET: {item.get('market_type') or market_type_for_symbol(item['symbol'])} | "
                       f"1h: {fmt_pct(item.get('change1h'))} | 24h: {fmt_pct(item.get('change24h'))} | 7d: {fmt_pct(item.get('change7d'))}")
        daily_rank = (daily_adx_er_ranks or {}).get(str(item["symbol"]).upper(), {})
        if isinstance(daily_rank, dict) and daily_rank.get("rank") and daily_rank.get("total"):
            daily_rank_text = (
                f"رتبه ADX/ER روزانه در بازار {item.get('market_type') or market_type_for_symbol(item['symbol'])}: "
                f"{daily_rank['rank']}/{daily_rank['total']} | ADX: {fmt_num(daily_rank.get('adx_1d'))} "
                f"| ER: {fmt_num(daily_rank.get('er_1d'))} | امتیاز: {fmt_num(daily_rank.get('daily_score'))}"
            )
        else:
            daily_rank_text = (
                f"رتبه ADX/ER روزانه در بازار {item.get('market_type') or market_type_for_symbol(item['symbol'])}: N/A"
            )
        lines.append(signal_line + " | " + daily_rank_text)
        if include_signal_technical_details:
            rating_values = item.get("report_technical_ratings", {})
            macd_values = item.get("report_impulse_macd", {})
            if not isinstance(rating_values, dict):
                rating_values = {}
            if not isinstance(macd_values, dict):
                macd_values = {}
            timeframe_order = ("5m", "15m", "30m", "1h", "4h", "1d")
            indicator_icons = {
                "BUY": "🟢", "STRONG_BUY": "🟢",
                "SELL": "🔴", "STRONG_SELL": "🔴",
                "NEUTRAL": "⚪", "N/A": "⚪", "NONE": "⚪",
            }
            lines.append("   Technical Ratings (5m→1d): " + " | ".join(
                f"{tf}: {indicator_icons.get(str(rating_values.get(tf, 'N/A')).upper(), '⚪')}"
                for tf in timeframe_order))
            lines.append("   Impulse MACD (5m→1d): " + " | ".join(
                f"{tf}: {indicator_icons.get(str(macd_values.get(tf, 'N/A')).upper(), '⚪')}"
                for tf in timeframe_order))
            phase = item.get("report_hourly_phase")
            if not isinstance(phase, dict):
                phase = {}
            lines.append("   وضعیت حرکتی همین ارز (1H): جهت %s | مرحله: %s" % (
                phase.get("regime") or "نامشخص", phase.get("phase") or "نامشخص"))
            lines.append("   قدرت روند: Trend %s/100 | Range %s/100 | MACD: %s | %s" % (
                phase.get("trend_score") if phase.get("trend_score") is not None else "N/A",
                phase.get("range_score") if phase.get("range_score") is not None else "N/A",
                phase.get("macd_event") or "نامشخص",
                phase.get("detail") or "داده کافی نیست"))
    return "\n".join(lines)


def fmt_num(value: Any) -> str:
    try:
        return f"{float(value):.2f}" if value is not None else "N/A"
    except (TypeError, ValueError):
        return "N/A"


def _format_price(value: Any) -> str:
    try:
        number = float(value)
        return f"{number:.10g}" if math.isfinite(number) and number > 0 else "N/A"
    except (TypeError, ValueError, OverflowError):
        return "N/A"


def _signal_history_key(item: dict[str, Any]) -> tuple[str, str, int]:
    return (str(item.get("symbol", "")).upper(), str(item.get("direction", "")).upper(),
            int(item.get("signal_time_ms", item.get("confirmed_at", 0)) or 0))


def _append_confirmed_signals_to_daily_history(
    scanner_state: dict[str, Any], signals: list[dict[str, Any]], today_tehran: str
) -> int:
    """Persist each newly confirmed signal exactly once, independently of Telegram delivery."""
    history = scanner_state.get("daily_signal_history")
    if not isinstance(history, list):
        history = []
    else:
        history = list(history)
    known = {_signal_history_key(item) for item in history if isinstance(item, dict)}
    for item in signals:
        try:
            stamp = int(item.get("confirmed_at", 0) or 0)
            if 0 < stamp < 100_000_000_000:
                stamp *= 1000
            symbol = str(item.get("symbol", "")).strip().upper()
            direction = str(item.get("direction", "")).strip().upper()
            if not symbol or direction not in ("BUY", "SELL") or stamp <= 0:
                LOG.error("Confirmed signal missing valid history fields: %s", item)
                continue
            signal_day = datetime.fromtimestamp(
                stamp / 1000, tz=timezone.utc
            ).astimezone(REPORT_TIMEZONE).date().isoformat()
            if signal_day != today_tehran:
                LOG.warning(
                    "Confirmed signal history date mismatch; not silently relabeling it: %s %s timestamp=%s date=%s today=%s",
                    symbol, direction, stamp, signal_day, today_tehran,
                )
                continue
            try:
                signal_price = float(item.get("signal_price"))
            except (TypeError, ValueError, OverflowError):
                LOG.error("Confirmed signal has no valid execution price; keeping it out of daily history: %s", item)
                continue
            if not math.isfinite(signal_price) or signal_price <= 0:
                LOG.error("Confirmed signal has invalid execution price; keeping it out of daily history: %s", item)
                continue
            record = {
                "symbol": symbol,
                "direction": direction,
                "market_type": item.get("market_type") or market_type_for_symbol(symbol),
                "signal_time_ms": stamp,
                "signal_price": signal_price,
                "report_technical_ratings": item.get("report_technical_ratings", {}),
                "report_impulse_macd": item.get("report_impulse_macd", {}),
                "report_hourly_phase": item.get("report_hourly_phase", {}),
            }
            key = _signal_history_key(record)
            if key not in known:
                history.append(record)
                known.add(key)
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            LOG.exception("Could not add confirmed signal to daily history: %s", exc)
    history.sort(key=lambda row: _signal_history_key(row)[2] if isinstance(row, dict) else 0)
    scanner_state["daily_signal_history_date_tehran"] = today_tehran
    scanner_state["daily_signal_history"] = history
    previous_count = (
        int(scanner_state.get("daily_signal_count", 0) or 0)
        if scanner_state.get("daily_signal_count_tehran_date") == today_tehran else 0
    )
    scanner_state["daily_signal_count_tehran_date"] = today_tehran
    scanner_state["daily_signal_count"] = max(previous_count, len(history))
    return len(history)


def _daily_signal_history_text(history: list[dict[str, Any]], current_prices: dict[str, float | None]) -> str:
    """Render every stored signal for today in strict chronological order."""
    today_tehran = datetime.now(REPORT_TIMEZONE).date()
    valid: list[dict[str, Any]] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        try:
            stamp = int(item.get("signal_time_ms", item.get("confirmed_at", 0)) or 0)
            if stamp <= 0:
                continue
            signal_day = datetime.fromtimestamp(
                stamp / 1000, tz=timezone.utc
            ).astimezone(REPORT_TIMEZONE).date()
            if signal_day == today_tehran:
                valid.append(item)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    valid.sort(key=lambda row: int(row.get("signal_time_ms", row.get("confirmed_at", 0)) or 0))
    if not valid:
        return ("📈 سیگنال‌های امروز: هنوز سیگنالی در تاریخچه ثبت نشده است.\n"
                "سیگنال‌های قبل از فعال‌شدن ثبت تاریخچه، از state فعلی قابل بازیابی نیستند.")
    lines = [f"📈 همه سیگنال‌های امروز — به ترتیب زمان صدور (تهران) | تعداد: {len(valid)}"]
    for index, item in enumerate(valid, 1):
        try:
            stamp = int(item.get("signal_time_ms", item.get("confirmed_at", 0)) or 0)
            local = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).astimezone(REPORT_TIMEZONE)
            clock = local.strftime("%H:%M:%S")
        except (TypeError, ValueError, OverflowError, OSError):
            clock = "--:--:--"
        symbol = str(item.get("symbol", "N/A")).upper()
        direction = str(item.get("direction", "N/A")).upper()
        market_type = str(item.get("market_type") or market_type_for_symbol(symbol))
        signal_price = item.get("signal_price")
        current_price = current_prices.get(symbol)
        issued = _format_price(signal_price)
        current = _format_price(current_price)
        direction_icon = "🟢" if direction == "BUY" else "🔴" if direction == "SELL" else "⚪"
        success_text = "N/A"
        try:
            issued_value = float(signal_price)
            current_value = float(current_price)
            if issued_value > 0 and issued_value == issued_value and current_value == current_value:
                raw_change_pct = ((current_value - issued_value) / issued_value) * 100.0
                if direction == "BUY":
                    success_pct = raw_change_pct
                elif direction == "SELL":
                    success_pct = -raw_change_pct
                else:
                    success_pct = None
                if success_pct is not None:
                    if success_pct > 0:
                        success_text = "🟢 +%.2f%%" % success_pct
                    elif success_pct < 0:
                        success_text = "🔴 %.2f%%" % success_pct
                    else:
                        success_text = "⚪ 0.00%"
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            pass
        signal_marker = direction_icon
        lines.append(
            f"{index}. {clock} | {symbol} | {market_type} | {signal_marker} {direction} | "
            f"موفقیت لحظه‌ای سیگنال: {success_text} | قیمت صدور: {issued} | قیمت فعلی: {current}"
        )
    return "\n".join(lines)


def _fetch_latest_market_price(symbol: str) -> tuple[str, float | None]:
    """Fetch the current market ticker price (not the previous closed 1m candle)."""
    try:
        if market_type_for_symbol(symbol) == "SPOT":
            pair = str(symbol).upper()[5:]
            payload = request_json(f"{SPOT_BASE_URL}/0/public/Ticker", params={"pair": pair})
            if payload.get("error"):
                raise RuntimeError(f"Kraken Spot Ticker error: {payload['error']}")
            result = payload.get("result", {})
            ticker = next((row for row in result.values() if isinstance(row, dict)), None)
            raw_price = ticker.get("c", [None])[0] if ticker else None
        else:
            payload = request_json(TICKERS_URL)
            ticker = next(
                (row for row in payload.get("tickers", [])
                 if str(row.get("symbol", "")).upper() == str(symbol).upper()),
                None,
            )
            raw_price = ticker.get("last") if ticker else None
        price = float(raw_price)
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"Invalid ticker price: {raw_price}")
        return symbol, price
    except Exception as exc:
        LOG.warning("Live ticker price unavailable for manual report %s: %s", symbol, exc)
        return symbol, None

def _daily_history_keys_for_date(history: list[dict[str, Any]], report_date: str) -> set[tuple[str, str, int]]:
    """Return unique signal identities actually eligible for the requested Tehran date."""
    keys: set[tuple[str, str, int]] = set()
    for item in history:
        if not isinstance(item, dict):
            continue
        key = _signal_history_key(item)
        stamp = key[2]
        if stamp <= 0:
            continue
        try:
            signal_date = datetime.fromtimestamp(
                stamp / 1000, tz=timezone.utc
            ).astimezone(REPORT_TIMEZONE).date().isoformat()
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if signal_date == report_date:
            keys.add(key)
    return keys


def _clear_reported_daily_signals(report_date: str, reported_keys: set[tuple[str, str, int]]) -> int:
    """Clear only signals confirmed as included in the delivered report, preserving newer arrivals."""
    state = load_state()
    data = state[STATE_KEY]
    history = data.get("daily_signal_history", [])
    if not isinstance(history, list):
        history = []
    before = len(history)
    remaining = [
        item for item in history
        if not isinstance(item, dict) or _signal_history_key(item) not in reported_keys
    ]
    cleared = before - len(remaining)
    if cleared != len(reported_keys):
        LOG.error(
            "Daily history reset aborted: report contained %d unique signals but only %d matching records remain in state.",
            len(reported_keys), cleared,
        )
        return 0
    data["daily_signal_history"] = remaining
    data["daily_signal_history_date_tehran"] = report_date
    data["daily_signal_count_tehran_date"] = report_date
    data["daily_signal_count"] = len(remaining)
    data["daily_signal_history_reset_generation"] = int(
        data.get("daily_signal_history_reset_generation", 0) or 0
    ) + 1
    # A stale scan process may save an older snapshot after this report. The
    # generation marker makes it retain only signals newer than this report's
    # last included signal, while preserving any signals created during send.
    data["daily_signal_history_reset_at_ms"] = max(
        (key[2] for key in reported_keys), default=int(time.time() * 1000) - 1
    ) + 1
    save_state(state)
    LOG.info(
        "Verified daily report for %s; cleared %d reported signals and retained %d newer signals.",
        report_date, cleared, len(remaining),
    )
    return cleared


def _last_cycle_filter_report_text(scanner_state: dict[str, Any]) -> str:
    """Render actual last-cycle funnel counters, separated by market."""
    stats = scanner_state.get("last_cycle_filter_rejections", {})
    if not isinstance(stats, dict) or not stats:
        return "📊 جدول فیلترها: هنوز چرخه کامل اسکن برای ثبت آمار وجود ندارد."

    total = int(stats.get("symbols_scanned", 0) or 0)
    errors = int(stats.get("data_errors", 0) or 0)
    spot = int(stats.get("spot_symbols_scanned", 0) or 0)
    futures = int(stats.get("futures_symbols_scanned", 0) or 0)
    lines = [
        "📊 قیف واقعی آخرین چرخه اسکن",
        "هر ردیف: ورودی | ردشده | خروجی",
        f"کل نمادهای درخواستی: {total} | خطای دریافت/اعتبار داده: {errors}",
        f"Spot نمادهای اسکن‌شده: {spot}",
        f"Futures نمادهای اسکن‌شده: {futures}",
    ]
    validation = stats.get("filter_flow_validation", {})
    if isinstance(validation, dict) and validation.get("status"):
        lines.extend(["", f"اعتبارسنجی زنجیره فیلترها: {validation.get('status')}"])
        for problem in validation.get("errors", [])[:12]:
            lines.append(f"⚠ {problem}")

    market_flows = stats.get("filter_flow_by_market", {})
    if isinstance(market_flows, dict) and market_flows:
        by_market = stats.get("by_market", {}) or {}
        for market, title in (("SPOT", "🟦 SPOT"), ("FUTURES", "🟨 FUTURES")):
            market_stats = by_market.get(market, {}) or {}
            lines.extend([
                "",
                title,
                f"نمادهای ورودی بازار: {int(market_stats.get('symbols_scanned', 0) or 0)} | "
                f"خطای داده: {int(market_stats.get('data_errors', 0) or 0)}",
                "فیلتر | ورودی | ردشده | خروجی",
            ])
            flow = market_flows.get(market, [])
            if not isinstance(flow, list):
                flow = []
            for row in flow:
                if not isinstance(row, dict):
                    continue
                lines.append(
                    f"{row.get('stage', 'فیلتر')} | "
                    f"{int(row.get('input', 0) or 0)} | "
                    f"{int(row.get('rejected', 0) or 0)} | "
                    f"{int(row.get('passed', 0) or 0)}"
                    + (f" | انتظار: {int(row.get('waiting', 0) or 0)}"
                       if int(row.get("waiting", 0) or 0) else "")
                )
        lines.extend([
            "",
            "منشأ ورودی صف ۱ دقیقه‌ای:",
            f"Spot تازه: {int((by_market.get('SPOT', {}) or {}).get('final1m_fresh_input', 0) or 0)} | "
            f"انتقالی: {int((by_market.get('SPOT', {}) or {}).get('final1m_carryover_input', 0) or 0)}",
            f"Futures تازه: {int((by_market.get('FUTURES', {}) or {}).get('final1m_fresh_input', 0) or 0)} | "
            f"انتقالی: {int((by_market.get('FUTURES', {}) or {}).get('final1m_carryover_input', 0) or 0)}",
            "ورودی صف ۱ دقیقه‌ای شامل نامزدهای چرخه جاری و موارد انتقال‌یافته از چرخه قبل است؛ "
            "به همین دلیل ورودی کل این مرحله می‌تواند از خروجی فیلتر قبلی بیشتر باشد.",
        ])
    else:
        lines.extend(["", "فیلتر | ورودی | ردشده | خروجی"])
        for row in stats.get("filter_flow", []):
            if isinstance(row, dict):
                lines.append(
                    f"{row.get('stage', 'فیلتر')} | "
                    f"{int(row.get('input', 0) or 0)} | "
                    f"{int(row.get('rejected', 0) or 0)} | "
                    f"{int(row.get('passed', 0) or 0)}"
                )
    stamp = scanner_state.get("last_cycle_filter_rejections_at_ms")
    if stamp:
        lines.extend([
            "",
            "زمان ثبت: "
            + datetime.fromtimestamp(int(stamp) / 1000, tz=timezone.utc)
              .astimezone(REPORT_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
            + " تهران",
        ])
    return "\n".join(lines)


def send_manual_daily_report() -> int:
    """Send today's signal history and the last completed filter funnel; never clear history."""
    state = load_state()
    scanner_state = state[STATE_KEY]
    today = datetime.now(REPORT_TIMEZONE).date().isoformat()
    history = scanner_state.get("daily_signal_history", [])
    if not isinstance(history, list):
        history = []
    expected_keys = _daily_history_keys_for_date(history, today)
    symbols = sorted({str(item.get("symbol", "")).upper()
                      for item in history if isinstance(item, dict) and item.get("symbol")
                      and _signal_history_key(item) in expected_keys})
    current_prices: dict[str, float | None] = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(_fetch_latest_market_price, symbol): symbol for symbol in symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                returned_symbol, price = future.result()
                current_prices[returned_symbol] = price
            except Exception as exc:
                current_prices[symbol] = None
                LOG.warning("Manual report price lookup failed for %s: %s", symbol, exc)
    history_text = _daily_signal_history_text(history, current_prices)
    count_match = re.search(r"تعداد:\s*(\d+)", history_text)
    reported_count = int(count_match.group(1)) if count_match else (0 if "هنوز سیگنالی" in history_text else -1)
    if reported_count != len(expected_keys):
        LOG.error(
            "Daily report completeness check failed: expected %d unique signals, report contains %d; history was preserved.",
            len(expected_keys), reported_count,
        )
        return 1
    filter_text = _last_cycle_filter_report_text(scanner_state)
    lines = [
        f"📋 گزارش دستی Scanner 7.97 | {today} | تهران",
        "",
        history_text,
        "",
        filter_text,
        "",
        "تاریخچه سیگنال‌ها پس از گزارش دستی حفظ شد؛ حذف فقط با دکمه حذف سیگنال‌های روزانه انجام می‌شود.",
    ]
    delivered = send_telegram("\n".join(lines))
    if not delivered:
        LOG.error("Manual report delivery was not confirmed; daily history was preserved.")
        return 1
    LOG.info(
        "Manual report delivered with %d daily signals and the persisted last-cycle filter funnel; daily history preserved.",
        len(expected_keys),
    )
    return 0


def stale_data_report(stale_symbols: list[str]) -> str:
    shown = ", ".join(stale_symbols[:20])
    if len(stale_symbols) > 20:
        shown += f", and {len(stale_symbols) - 20} more"
    return (
        "Scanner 7.97 | DATA DELAY - SIGNALS WITHHELD\n"
        "No BUY or SELL signals are being reported because the latest closed "
        "5-minute SQZMOM/ADX, 15-minute ADX/exhaustion, or 30-minute Impulse MACD candle data is more than one full candle "
        "behind the latest expected closed candle.\n"
        f"Delayed symbols: {shown}\n"
        "Scanning will resume when candle data is current."
    )


# ---------------------------------------------------------------------------
# State and Telegram
# ---------------------------------------------------------------------------
def load_state() -> dict:
    """Load signal queues and history; legacy market-selection fields are intentionally ignored."""
    if not STATE_PATH.exists():
        state = {"schema_version":797, STATE_KEY:{
            "signal_cooldowns_until":{}, "pending_rsi_fatigue":{},
            "pending_final_impulse1m":{},
            "final_confirmation_pipeline_version":7, "last_initial_sqzmom5_candle":{}, "last_sqzmom5_turn_candle":{},
            "last_smc_backfill_trigger_ms":0, "daily_signal_history_date_tehran":None,
            "daily_signal_history":[], "daily_signal_history_reset_generation":0, "last_cycle_filter_rejections":{},
            "last_cycle_filter_rejections_at_ms":None, "report_date_tehran":None,
            "report_counter_tehran":0, "initial_status_report_sent":False,
            "initial_status_report_visible_sent":False, "daily_signal_count_tehran_date":None,
            "daily_signal_count":0}}
        state["_daily_signal_history_reset_generation_at_load"] = 0
        return state
    try:
        raw_state = STATE_PATH.read_text(encoding="utf-8")
        try:
            state = json.loads(raw_state)
        except json.JSONDecodeError:
            # Recover a valid leading JSON object if a prior workflow appended
            # the literal two-character sequence "\\n" after the document.
            decoder = json.JSONDecoder()
            stripped = raw_state.lstrip()
            state, end = decoder.raw_decode(stripped)
            trailing = stripped[end:]
            if trailing.strip() not in ("", r"\n"):
                raise
            LOG.warning("Recovered state.json from a valid JSON document with trailing escape noise.")
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not read state file {STATE_PATH}: {exc}") from exc
    if not isinstance(state,dict):
        raise RuntimeError("state.json must contain a JSON object")
    data=state.setdefault(STATE_KEY,{})
    # Obsolete queues must never be restored, even from a state already marked v7.
    data.pop("pending_final_impulse5", None)
    data.pop("pending_technical_ratings", None)
    # Purge the former daily symbol lists and permanent user exclusions.
    for legacy_key in (
        "basket_hour_utc", "daily_basket", "daily_basket_complete",
        "daily_trend_basket", "daily_trend_basket_complete",
        "daily_trend_basket_selection_version", "daily_mover_basket",
        "daily_mover_basket_complete", "daily_mover_basket_hour_utc",
        "daily_mover_changes", "daily_strength_metrics",
        "permanently_excluded_symbols",
    ):
        data.pop(legacy_key, None)
    defaults={"signal_cooldowns_until":{}, "pending_rsi_fatigue":{},
        "pending_final_impulse1m":{},
        "final_confirmation_pipeline_version":0, "last_initial_sqzmom5_candle":{}, "last_sqzmom5_turn_candle":{},
        "last_smc_backfill_trigger_ms":0, "daily_signal_history_date_tehran":None,
        "daily_signal_history":[], "daily_signal_history_reset_generation":0, "last_cycle_filter_rejections":{},
        "last_cycle_filter_rejections_at_ms":None, "report_date_tehran":None,
        "report_counter_tehran":0, "initial_status_report_sent":False,
        "initial_status_report_visible_sent":False, "daily_signal_count_tehran_date":None,
        "daily_signal_count":0}
    for key,value in defaults.items(): data.setdefault(key,value)
    if int(data.get("final_confirmation_pipeline_version",0) or 0) < 5:
        data["pending_final_impulse1m"] = {}
        data["final_confirmation_pipeline_version"] = 5
    if int(data.get("final_confirmation_pipeline_version",0) or 0) < 7:
        # Drop obsolete 15m-Impulse and Technical-Ratings queues. The new
        # 5m MACD-slope gate is immediate; only final 1m confirmation remains queued.
        data.pop("pending_final_impulse5", None)
        data.pop("pending_technical_ratings", None)
        data["pending_final_impulse1m"] = {}
        data["final_confirmation_pipeline_version"] = 7
    for key in ("signal_cooldowns_until","pending_rsi_fatigue",
        "pending_final_impulse1m",
        "last_initial_sqzmom5_candle","last_sqzmom5_turn_candle"):
        if not isinstance(data.get(key),dict): data[key]={}
    if not isinstance(data.get("daily_signal_history"),list): data["daily_signal_history"]=[]
    if not isinstance(data.get("last_cycle_filter_rejections"),dict): data["last_cycle_filter_rejections"]={}
    # Daily signal history is scoped to the Tehran calendar day. The first
    # state load after midnight starts a fresh daily report/history automatically.
    today_tehran = datetime.now(REPORT_TIMEZONE).date().isoformat()
    if data.get("daily_signal_history_date_tehran") != today_tehran:
        data["daily_signal_history"] = []
        data["daily_signal_history_date_tehran"] = today_tehran
    if data.get("daily_signal_count_tehran_date") != today_tehran:
        data["daily_signal_count"] = 0
        data["daily_signal_count_tehran_date"] = today_tehran
    state["schema_version"]=797
    state["_daily_signal_history_reset_generation_at_load"] = int(
        data.get("daily_signal_history_reset_generation", 0) or 0
    )
    return state


def save_state(state: dict) -> None:
    """Atomically persist state while honoring a daily-history reset during an active scan."""
    STATE_PATH.parent.mkdir(parents=True,exist_ok=True)
    with STATE_PATH.with_suffix(".lock").open("a+",encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(),fcntl.LOCK_EX)
        try:
            current=state.setdefault(STATE_KEY,{})
            try:
                persisted=json.loads(STATE_PATH.read_text(encoding="utf-8"))
                persisted_data=persisted.get(STATE_KEY,{}) if isinstance(persisted,dict) else {}
            except (OSError,json.JSONDecodeError):
                persisted_data={}
            persisted_generation=int(persisted_data.get("daily_signal_history_reset_generation",0) or 0)
            loaded_generation=int(state.get("_daily_signal_history_reset_generation_at_load",
                                            current.get("daily_signal_history_reset_generation",0)) or 0)
            if persisted_generation>loaded_generation:
                today=datetime.now(REPORT_TIMEZONE).date().isoformat()
                reset_at_ms=int(persisted_data.get("daily_signal_history_reset_at_ms",0) or 0)
                history=current.get("daily_signal_history",[])
                if not isinstance(history,list):
                    history=[]
                # Keep only signals confirmed after the user's reset click. This
                # also prevents later saves in the same scan cycle from restoring
                # the pre-reset snapshot.
                history=[item for item in history if isinstance(item,dict)
                         and _signal_history_key(item)[2] >= reset_at_ms > 0]
                current["daily_signal_history_reset_generation"]=persisted_generation
                current["daily_signal_history_reset_at_ms"]=reset_at_ms
                current["daily_signal_history"]=history
                current["daily_signal_history_date_tehran"]=today
                current["daily_signal_count_tehran_date"]=today
                current["daily_signal_count"]=len(history)
            state_to_write=dict(state)
            state_to_write.pop("_daily_signal_history_reset_generation_at_load",None)
            tmp=STATE_PATH.with_suffix(STATE_PATH.suffix+".tmp")
            tmp.write_text(json.dumps(state_to_write,ensure_ascii=False,indent=2),encoding="utf-8")
            tmp.replace(STATE_PATH)
        finally:
            fcntl.flock(lock_handle.fileno(),fcntl.LOCK_UN)

def send_telegram(message: str) -> bool:
    """Return True only when Telegram confirms delivery of every message chunk."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        LOG.warning("Telegram secrets are not configured; no delivery confirmed")
        LOG.info("REPORT NOT SENT\n%s", message)
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks: list[str] = []
    current = ""
    for line in message.splitlines():
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > 3900 and current:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)

    keyboard = [
        [
            {"text": "▶ START SCAN", "callback_data": "scanner797_start"},
            {"text": "■ STOP SCAN", "callback_data": "scanner797_stop"},
        ],
        [{"text": "📋 MANUAL REPORT", "callback_data": "scanner797_manual_report"}],
        [{"text": "🗑 حذف سیگنال های روزانه", "callback_data": "scanner797_clear_daily_signals"}],
        [
            {"text": "فیوچرز", "callback_data": "scanner797_market_futures"},
            {"text": "فیوچرز اسپات", "callback_data": "scanner797_market_both"},
        ],
    ]
    reply_markup = {"inline_keyboard": keyboard}
    try:
        controls_payload = {
            "chat_id": chat_id,
            "text": "🎛 کنترل‌های اسکنر ۷۹۷ | دکمه‌های گزارش زیر",
            "disable_web_page_preview": True,
            "reply_markup": reply_markup,
        }
        controls_response = SESSION.post(url, json=controls_payload, timeout=25)
        controls_response.raise_for_status()
        controls_result = controls_response.json()
        if not controls_result.get("ok"):
            raise RuntimeError(f"Telegram rejected controls message: {controls_result}")

        for chunk in chunks:
            payload = {
                "chat_id": chat_id,
                "text": chunk,
                "disable_web_page_preview": True,
            }
            response = SESSION.post(url, json=payload, timeout=25)
            response.raise_for_status()
            result = response.json()
            if not result.get("ok"):
                raise RuntimeError(f"Telegram rejected message: {result}")
    except Exception as exc:
        LOG.error("Telegram delivery was not confirmed: %s", exc)
        return False
    return True


def _draw_candles(ax, candles: list[Candle], start_index: int = 0) -> None:
    """Draw simple OHLC candles without requiring mplfinance."""
    from matplotlib.patches import Rectangle

    for index, candle in enumerate(candles, start=start_index):
        rising = candle.close >= candle.open
        color = "#26A69A" if rising else "#EF5350"
        ax.vlines(index, candle.low, candle.high, color=color, linewidth=1.0, zorder=2)
        body_low = min(candle.open, candle.close)
        body_height = abs(candle.close - candle.open)
        if body_height == 0:
            body_height = max(abs(candle.close) * 0.00005, 1e-8)
        ax.add_patch(Rectangle((index - 0.32, body_low), 0.64, body_height,
                               facecolor=color, edgecolor=color, linewidth=0.8, zorder=3))


def _format_chart_time_axis(ax, candles: list[Candle]) -> None:
    count = len(candles)
    if not count:
        return
    tick_count = min(8, count)
    positions = sorted(set(round(i * (count - 1) / max(tick_count - 1, 1))
                           for i in range(tick_count)))
    labels = [datetime.fromtimestamp(candles[pos].time / 1000, tz=timezone.utc).strftime("%m-%d %H:%M")
              for pos in positions]
    ax.set_xticks(positions)
    ax.set_xticklabels(labels, rotation=20, ha="right", fontsize=8)
    ax.set_xlim(-1, count)



# ---------------------------------------------------------------------------
# Scanner 10.3 LuxAlgo SMC Order Block calculation (chart rendering only).
# These functions are intentionally isolated from every signal/pending filter.
# ---------------------------------------------------------------------------
SMC_INTERNAL_ENABLED = True
SMC_SWING_ENABLED = True
SMC_INTERNAL_LENGTH = 5
SMC_SWING_LENGTH = 50
SMC_OB_ATR_LENGTH = 200
SMC_OB_FILTER = "ATR"
SMC_OB_MITIGATION = "HIGHLOW"
SMC_OB_DISPLAY_COUNT = 5
SMC_COLORS = {
    ("internal", 1): "#3179F5", ("internal", -1): "#F77C80",
    ("swing", 1): "#1848CC", ("swing", -1): "#B22833",
}

@dataclass
class _SMCOrderBlock:
    # Keep LuxAlgo's raw parsedHighs/parsedLows ordering, including its
    # deliberate high-volatility swap, exactly as Scanner 10.3 does.
    bar_high: float
    bar_low: float
    bias: int
    source_index: int
    created_index: int


def _smc_true_ranges(candles: list[Candle]) -> list[float]:
    out = []
    for i, candle in enumerate(candles):
        out.append(candle.high-candle.low if i == 0 else max(
            candle.high-candle.low,
            abs(candle.high-candles[i-1].close),
            abs(candle.low-candles[i-1].close)))
    return out


def _smc_rma(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < length:
        return out
    current = sum(values[:length]) / length
    out[length-1] = current
    for i in range(length, len(values)):
        current = (current*(length-1)+values[i])/length
        out[i] = current
    return out


def _smc_pine_leg_values(candles: list[Candle], length: int) -> list[int]:
    n=len(candles); legs=[0]*n; state=0
    highs=[x.high for x in candles]; lows=[x.low for x in candles]
    for i in range(n):
        if i >= length:
            pivot_i=i-length
            recent_high=max(highs[i-length+1:i+1])
            recent_low=min(lows[i-length+1:i+1])
            new_leg_high=highs[pivot_i]>recent_high
            new_leg_low=lows[pivot_i]<recent_low
            if new_leg_high: state=0
            elif new_leg_low: state=1
        legs[i]=state
    return legs


def _smc_pine_pivot_levels(candles: list[Candle], length: int):
    legs=_smc_pine_leg_values(candles,length)
    highs=[x.high for x in candles]; lows=[x.low for x in candles]
    out_high=[None]*len(candles); out_low=[None]*len(candles)
    pivot_high=None; pivot_low=None; previous_leg=legs[0] if legs else 0
    for i in range(1,len(candles)):
        if legs[i] != previous_leg:
            candidate=i-length
            if candidate>=0:
                if legs[i]==1: pivot_low=lows[candidate]
                else: pivot_high=highs[candidate]
        previous_leg=legs[i]
        out_high[i]=pivot_high; out_low[i]=pivot_low
    if out_high:
        out_high[0]=None; out_low[0]=None
    return out_high,out_low


def _smc_build_order_blocks(candles: list[Candle], length=SMC_INTERNAL_LENGTH, kind="internal"):
    """Port Scanner 10.3 LuxAlgo structure gating, OB extraction and mitigation."""
    n=len(candles)
    if n < max(SMC_OB_ATR_LENGTH,length)+2:
        return []
    atr=_smc_rma(_smc_true_ranges(candles),SMC_OB_ATR_LENGTH)
    parsed_high=[]; parsed_low=[]
    for i,bar in enumerate(candles):
        high_volatility=atr[i] is not None and (bar.high-bar.low)>=2.0*atr[i]
        parsed_high.append(bar.low if high_volatility else bar.high)
        parsed_low.append(bar.high if high_volatility else bar.low)
    legs=_smc_pine_leg_values(candles,length)
    if kind == "internal":
        swing_high_levels,swing_low_levels=_smc_pine_pivot_levels(candles,SMC_SWING_LENGTH)
    else:
        swing_high_levels=swing_low_levels=None
    pivot_high=None; pivot_low=None
    pivot_high_index=-1; pivot_low_index=-1
    pivot_high_crossed=False; pivot_low_crossed=False
    active=[]; previous_leg=legs[0]
    for i in range(1,n):
        if legs[i] != previous_leg:
            candidate=i-length
            if candidate>=0:
                if legs[i]==1:
                    pivot_low=candles[candidate].low
                    pivot_low_index=candidate
                    pivot_low_crossed=False
                else:
                    pivot_high=candles[candidate].high
                    pivot_high_index=candidate
                    pivot_high_crossed=False
        previous_leg=legs[i]
        high_extra=(kind != "internal" or
                    (pivot_high is not None and swing_high_levels[i] is not None
                     and pivot_high != swing_high_levels[i]))
        low_extra=(kind != "internal" or
                   (pivot_low is not None and swing_low_levels[i] is not None
                    and pivot_low != swing_low_levels[i]))
        if (high_extra and pivot_high is not None and not pivot_high_crossed
                and candles[i-1].close<=pivot_high and candles[i].close>pivot_high):
            pivot_high_crossed=True
            if i>pivot_high_index:
                idx=min(range(max(0,pivot_high_index),i),key=lambda k:parsed_low[k])
                active.insert(0,_SMCOrderBlock(parsed_high[idx],parsed_low[idx],1,idx,i))
                if len(active)>100: active.pop()
        if (low_extra and pivot_low is not None and not pivot_low_crossed
                and candles[i-1].close>=pivot_low and candles[i].close<pivot_low):
            pivot_low_crossed=True
            if i>pivot_low_index:
                idx=max(range(max(0,pivot_low_index),i),key=lambda k:parsed_high[k])
                active.insert(0,_SMCOrderBlock(parsed_high[idx],parsed_low[idx],-1,idx,i))
                if len(active)>100: active.pop()
        survivors=[]
        for ob in active:
            invalid=(ob.bias==-1 and candles[i].high>ob.bar_high) or (ob.bias==1 and candles[i].low<ob.bar_low)
            if not invalid: survivors.append(ob)
        active=survivors
    return [(kind,ob) for ob in active[:SMC_OB_DISPLAY_COUNT]]


def _smc_build_all_boxes(candles: list[Candle]):
    boxes=[]
    if SMC_INTERNAL_ENABLED:
        boxes.extend(_smc_build_order_blocks(candles,SMC_INTERNAL_LENGTH,"internal"))
    if SMC_SWING_ENABLED:
        boxes.extend(_smc_build_order_blocks(candles,SMC_SWING_LENGTH,"swing"))
    return boxes


def _smc_price_bounds(ob: _SMCOrderBlock):
    return min(ob.bar_high,ob.bar_low),max(ob.bar_high,ob.bar_low)


def _smc_visible_boxes(boxes, candles: list[Candle], visible_bars=50):
    if not candles: return []
    view=candles[-visible_bars:]
    lows=[bar.low for bar in view]; highs=[bar.high for bar in view]
    span=max(max(highs)-min(lows),max(highs)*0.001)
    y_min=min(lows)-span*0.08; y_max=max(highs)+span*0.08
    visible=[]
    for kind,ob in boxes:
        lo,hi=_smc_price_bounds(ob)
        if math.isfinite(lo) and math.isfinite(hi) and hi>y_min and lo<y_max:
            visible.append((kind,ob))
    return visible


def _draw_smc_boxes_10_3(ax, candles_all: list[Candle], visible_start: int, visible_bars=50):
    """Draw exact active Internal/Swing OB boxes from Scanner 10.3 on the price axis."""
    from matplotlib.patches import Rectangle
    boxes=_smc_build_all_boxes(candles_all)
    visible=_smc_visible_boxes(boxes,candles_all,visible_bars)
    for kind,ob in visible:
        lo,hi=_smc_price_bounds(ob)
        if not (math.isfinite(lo) and math.isfinite(hi)) or hi<=lo:
            continue
        left=max(0,min(visible_bars-1,ob.source_index-visible_start))
        color=SMC_COLORS.get((kind,ob.bias),"#9CA3AF")
        ax.add_patch(Rectangle((left-0.42,lo),visible_bars-0.16-(left-0.42),hi-lo,
                               facecolor=color,edgecolor=color,alpha=0.28,linewidth=1.15,zorder=1))
        label=f"{kind.upper()} {'BULLISH' if ob.bias==1 else 'BEARISH'}"
        ax.text(visible_bars-0.8,(lo+hi)/2,label,color=color,fontsize=7,ha="right",va="center",
                bbox={"facecolor":"#111827","edgecolor":"none","alpha":0.72,"pad":1.2},zorder=5)
    return len(visible)


def create_btc_chart_images(btc_symbol: str, output_dir: str) -> tuple[str, str]:
    """Create BTC 30m+Impulse MACD and 1h+RSI charts from the latest 50 closed candles."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    candles_30m_all = fetch_candles(btc_symbol, "30m", 30 * 60 * 1000)
    candles_1h_all = fetch_candles(btc_symbol, "1h", 60 * 60 * 1000)
    warmup_needed = max(IMPULSE_LENGTH + IMPULSE_SIGNAL_LENGTH + 20, EXHAUSTION_RSI_LENGTH + 20)
    if len(candles_30m_all) < warmup_needed or len(candles_1h_all) < warmup_needed:
        raise RuntimeError(
            f"Insufficient closed BTC chart history (30m={len(candles_30m_all)}, 1h={len(candles_1h_all)})"
        )

    # Calculate indicators on the full fetched history, then display the last 50 bars.
    visible_30m = candles_30m_all[-50:]
    visible_1h = candles_1h_all[-50:]
    macd_all, macd_signal_all = impulse_macd_series(candles_30m_all)
    macd_values = macd_all[-50:]
    macd_signal_values = macd_signal_all[-50:]
    if len(macd_values) != 50 or len(macd_signal_values) != 50 or any(v is None for v in macd_values) or any(v is None for v in macd_signal_values):
        raise RuntimeError("Could not calculate 50 complete BTC Impulse MACD points")

    rsi_all = rsi_values([c.close for c in candles_1h_all], EXHAUSTION_RSI_LENGTH)
    valid_rsi = [float(value) for value in rsi_all if value is not None]
    rsi_ema_valid = ema(valid_rsi, 9)
    rsi_signal_all: list[float | None] = [None] * (len(rsi_all) - len(valid_rsi)) + rsi_ema_valid
    rsi_values_visible = rsi_all[-50:]
    rsi_signal_visible = rsi_signal_all[-50:]
    if len(rsi_values_visible) != 50 or any(v is None for v in rsi_values_visible) or any(v is None for v in rsi_signal_visible):
        raise RuntimeError("Could not calculate 50 complete BTC RSI and RSI-signal points")

    plt.rcParams.update({"font.size": 9, "axes.grid": True, "grid.alpha": 0.22})

    # Chart 1: 50 closed 30m BTC candles with Impulse MACD and its signal line.
    fig, (price_ax, macd_ax) = plt.subplots(
        2, 1, figsize=(13, 8), sharex=True,
        gridspec_kw={"height_ratios": [3, 1.25]}, constrained_layout=True
    )
    _draw_candles(price_ax, visible_30m)
    btc_box_count = _draw_smc_boxes_10_3(price_ax, candles_30m_all, len(candles_30m_all)-50, 50)
    price_ax.set_title(f"{btc_symbol} | 30-minute | Last 50 closed candles | LuxAlgo Internal + Swing OBs ({btc_box_count})", fontsize=13, weight="bold")
    price_ax.set_ylabel("Price (USD)")
    price_ax.grid(True, alpha=0.2)
    x30 = list(range(50))
    macd_ax.plot(x30, macd_values, color="#2962FF", linewidth=1.5, label="MD", zorder=2)
    macd_ax.plot(x30, macd_signal_values, color="#FF6D00", linewidth=1.5, label="Signal", zorder=2)
    _draw_impulse_neutral_zones(macd_ax, macd_values, macd_signal_values)
    btc_offset = len(candles_30m_all) - 50
    btc_markers = [
        (index - btc_offset, direction)
        for index, direction in impulse_macd_transition_markers(macd_all, macd_signal_all)
        if btc_offset <= index < btc_offset + 50
    ]
    for marker_direction, marker, marker_color in (
        ("BUY", "^", "#00C853"), ("SELL", "v", "#D50000")
    ):
        selected = [(index, macd_values[index]) for index, direction in btc_markers
                    if direction == marker_direction]
        if selected:
            macd_ax.scatter(
                [item[0] for item in selected], [item[1] for item in selected],
                marker=marker, color=marker_color, s=75, zorder=5,
                label=f"{marker_direction} direction change",
            )
    macd_ax.axhline(0, color="#888888", linewidth=0.8, alpha=0.8)
    macd_ax.set_ylabel("Impulse MD")
    macd_ax.legend(loc="upper left", ncol=2, frameon=False)
    _format_chart_time_axis(macd_ax, visible_30m)
    path_30m = str(Path(output_dir) / "btc_30m_macd.png")
    fig.savefig(path_30m, dpi=120, bbox_inches="tight")
    plt.close(fig)

    # Chart 2: 50 closed 1h BTC candles with RSI(14) and its EMA(9) signal line.
    fig, (price_ax, rsi_ax) = plt.subplots(
        2, 1, figsize=(13, 8), sharex=True,
        gridspec_kw={"height_ratios": [3, 1.25]}, constrained_layout=True
    )
    _draw_candles(price_ax, visible_1h)
    price_ax.set_title(f"{btc_symbol} | 1-hour | Last 50 closed candles", fontsize=13, weight="bold")
    price_ax.set_ylabel("Price (USD)")
    price_ax.grid(True, alpha=0.2)
    x1h = list(range(50))
    rsi_ax.plot(x1h, [float(v) for v in rsi_values_visible], color="#7E57C2", linewidth=1.6, label="RSI (14)")
    rsi_ax.plot(x1h, [float(v) for v in rsi_signal_visible], color="#FBC02D", linewidth=1.5, label="RSI Signal (EMA 9)")
    rsi_ax.axhline(70, color="#EF5350", linestyle="--", linewidth=0.8, alpha=0.8)
    rsi_ax.axhline(50, color="#888888", linestyle=":", linewidth=0.8, alpha=0.8)
    rsi_ax.axhline(30, color="#26A69A", linestyle="--", linewidth=0.8, alpha=0.8)
    rsi_ax.set_ylim(0, 100)
    rsi_ax.set_ylabel("RSI")
    rsi_ax.legend(loc="upper left", ncol=2, frameon=False)
    _format_chart_time_axis(rsi_ax, visible_1h)
    path_1h = str(Path(output_dir) / "btc_1h_rsi.png")
    fig.savefig(path_1h, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return path_30m, path_1h


def _draw_15m_smc_boxes_on_1h(ax, candles_15m_all: list[Candle],
                                candles_1h_visible: list[Candle]) -> int:
    """Project active 15m Internal/Swing order blocks onto the visible 1h price chart."""
    from matplotlib.patches import Rectangle

    if not candles_15m_all or not candles_1h_visible:
        return 0
    boxes = _smc_build_all_boxes(candles_15m_all)
    if not boxes:
        return 0
    first_visible_ms = candles_1h_visible[0].time
    visible_lows = [bar.low for bar in candles_1h_visible]
    visible_highs = [bar.high for bar in candles_1h_visible]
    span = max(max(visible_highs) - min(visible_lows), max(visible_highs) * 0.001)
    y_min = min(visible_lows) - span * 0.08
    y_max = max(visible_highs) + span * 0.08
    times_1h = [bar.time for bar in candles_1h_visible]
    drawn = 0
    for kind, ob in boxes:
        lo, hi = _smc_price_bounds(ob)
        if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= y_min or lo >= y_max:
            continue
        if ob.source_index < 0 or ob.source_index >= len(candles_15m_all):
            continue
        source_time = candles_15m_all[ob.source_index].time
        # Find the 1h candle containing the source 15m candle; older active
        # blocks remain visible from the left edge of the displayed window.
        left = 0
        for index, candle_time in enumerate(times_1h):
            if candle_time <= source_time:
                left = index
            else:
                break
        color = SMC_COLORS.get((kind, ob.bias), "#9CA3AF")
        ax.add_patch(Rectangle((left - 0.42, lo), 49.8 - (left - 0.42), hi - lo,
                               facecolor=color, edgecolor=color, alpha=0.25,
                               linewidth=1.1, zorder=1))
        label = f"15m {kind.upper()} {'BULL' if ob.bias == 1 else 'BEAR'}"
        ax.text(49.0, (lo + hi) / 2, label, color=color, fontsize=7,
                ha="right", va="center",
                bbox={"facecolor": "#111827", "edgecolor": "none",
                      "alpha": 0.72, "pad": 1.1}, zorder=5)
        drawn += 1
    return drawn


def create_composite_symbol_chart(symbol: str, output_dir: str, filename: str,
                                  signal_direction: str | None = None) -> str:
    """Create one five-panel image: 1h price+15m SMC, 1h RSI, and 1h/15m/5m Impulse MACD."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    specs = (
        ("1h", INTERVAL_1H_MS),
        ("15m", INTERVAL_15M_MS),
        ("5m", 5 * 60 * 1000),
    )
    histories: dict[str, list[Candle]] = {}
    for timeframe, interval_ms in specs:
        candles = fetch_candles(symbol, timeframe, interval_ms)
        warmup = max(50, IMPULSE_LENGTH + IMPULSE_SIGNAL_LENGTH + 20,
                     EXHAUSTION_RSI_LENGTH + 20)
        if len(candles) < warmup:
            raise RuntimeError(f"Insufficient {timeframe} chart history for {symbol}: {len(candles)} candles")
        if candle_is_stale(candles[-1], interval_ms):
            raise RuntimeError(f"Latest closed {timeframe} chart candle is stale for {symbol}")
        histories[timeframe] = candles

    candles_1h_all = histories["1h"]
    candles_15m_all = histories["15m"]
    candles_5m_all = histories["5m"]
    visible_1h = candles_1h_all[-50:]
    visible_15m = candles_15m_all[-50:]
    visible_5m = candles_5m_all[-50:]

    impulse_series = {}
    for timeframe, candles in (("1h", candles_1h_all),
                               ("15m", candles_15m_all),
                               ("5m", candles_5m_all)):
        md_all, signal_all = impulse_macd_series(candles)
        md, signal = md_all[-50:], signal_all[-50:]
        if len(md) != 50 or len(signal) != 50 or any(v is None for v in md) or any(v is None for v in signal):
            raise RuntimeError(f"Could not calculate 50 complete {timeframe} Impulse MACD points for {symbol}")
        impulse_series[timeframe] = (md, signal)

    rsi_all = rsi_values([c.close for c in candles_1h_all], EXHAUSTION_RSI_LENGTH)
    valid_rsi = [float(value) for value in rsi_all if value is not None]
    rsi_ema_valid = ema(valid_rsi, 9)
    rsi_signal_all: list[float | None] = [None] * (len(rsi_all) - len(valid_rsi)) + rsi_ema_valid
    rsi_visible = rsi_all[-50:]
    rsi_signal_visible = rsi_signal_all[-50:]
    if (len(rsi_visible) != 50 or any(v is None for v in rsi_visible)
            or any(v is None for v in rsi_signal_visible)):
        raise RuntimeError(f"Could not calculate 50 complete 1h RSI and signal points for {symbol}")

    plt.rcParams.update({"font.size": 9, "axes.grid": True, "grid.alpha": 0.22})
    fig, axes = plt.subplots(
        5, 1, figsize=(14, 19), sharex=False,
        gridspec_kw={"height_ratios": [3.8, 1.3, 1.3, 1.3, 1.3]},
        constrained_layout=True,
    )
    price_ax, impulse_1h_ax, rsi_ax, impulse_15m_ax, impulse_5m_ax = axes
    x = list(range(50))

    _draw_candles(price_ax, visible_1h)
    smc_count = _draw_15m_smc_boxes_on_1h(price_ax, candles_15m_all, visible_1h)
    direction_label = f" | SIGNAL {signal_direction}" if signal_direction in ("BUY", "SELL") else ""
    price_ax.set_title(
        f"{symbol} | 1H PRICE + 15M SMC INTERNAL/SWING ORDER BLOCKS ({smc_count}){direction_label} | 50 CLOSED CANDLES",
        fontsize=12, weight="bold")
    price_ax.set_ylabel("Price")
    price_ax.grid(True, alpha=0.2)
    _format_chart_time_axis(price_ax, visible_1h)

    for ax, timeframe in ((impulse_1h_ax, "1h"),
                          (impulse_15m_ax, "15m"),
                          (impulse_5m_ax, "5m")):
        md, signal = impulse_series[timeframe]
        ax.plot(x, md, color="#2962FF", linewidth=1.45, label=f"Impulse MD ({timeframe})")
        ax.plot(x, [float(v) for v in signal], color="#FF6D00", linewidth=1.4, label="Impulse Signal")
        _draw_impulse_neutral_zones(ax, md, signal)
        ax.axhline(0, color="#888888", linewidth=0.8, alpha=0.8)
        ax.set_ylabel("Impulse")
        ax.legend(loc="upper left", ncol=2, frameon=False)
        candles_for_tf = histories[timeframe][-50:]
        _format_chart_time_axis(ax, candles_for_tf)

    rsi_ax.plot(x, [float(v) for v in rsi_visible], color="#7E57C2",
                linewidth=1.55, label="RSI (14) — 1h")
    rsi_ax.plot(x, [float(v) for v in rsi_signal_visible], color="#FBC02D",
                linewidth=1.45, label="RSI Signal (EMA 9)")
    rsi_ax.axhline(70, color="#EF5350", linestyle="--", linewidth=0.8, alpha=0.8)
    rsi_ax.axhline(50, color="#888888", linestyle=":", linewidth=0.8, alpha=0.8)
    rsi_ax.axhline(30, color="#26A69A", linestyle="--", linewidth=0.8, alpha=0.8)
    rsi_ax.set_ylim(0, 100)
    rsi_ax.set_ylabel("RSI")
    rsi_ax.set_title("1H RSI (14) + RSI SIGNAL (EMA 9)", loc="left", fontsize=9)
    rsi_ax.legend(loc="upper left", ncol=2, frameon=False)
    _format_chart_time_axis(rsi_ax, visible_1h)

    path = str(Path(output_dir) / filename)
    fig.savefig(path, dpi=140, bbox_inches="tight")
    plt.close(fig)
    return path


def send_telegram_report_with_images(message: str, image_items: list[tuple[str, str]]) -> bool:
    """Send chart photos first and the complete searchable text report last."""
    valid_images: list[tuple[str, str]] = []
    for path, caption in image_items:
        fp = Path(path)
        try:
            if not fp.is_file() or fp.stat().st_size < 1000:
                raise RuntimeError("missing or undersized PNG")
            with fp.open("rb") as handle:
                if handle.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise RuntimeError("invalid PNG signature")
            valid_images.append((path, caption))
        except Exception as exc:
            # A broken chart for one symbol must never suppress the text report
            # or the charts belonging to other independent symbols.
            LOG.warning("Chart skipped for %s only; text report continues: %s", path, exc)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        LOG.warning("Telegram secrets are not configured; no delivery confirmed")
        return False

    photo_url = f"https://api.telegram.org/bot{token}/sendPhoto"
    for path, caption in valid_images:
        delivered = False
        for attempt in range(2):
            try:
                with open(path, "rb") as handle:
                    response = SESSION.post(photo_url, data={"chat_id": chat_id, "caption": caption[:1000]},
                        files={"photo": (Path(path).name, handle, "image/png")}, timeout=90)
                response.raise_for_status()
                if not response.json().get("ok"):
                    raise RuntimeError("Telegram sendPhoto returned ok=false")
                delivered = True
                break
            except Exception as exc:
                LOG.warning("Photo send failed (%s, attempt %d): %s", path, attempt + 1, exc)
                if attempt == 0:
                    time.sleep(2)
        if not delivered:
            LOG.warning("Photo delivery failed for %s; text report will still be sent last.", path)

    # Send the complete report AFTER the photos so it is the latest visible Telegram message.
    text_delivered = send_telegram(message)
    if not text_delivered:
        LOG.error("Chart photos may have been delivered, but the final text report was not confirmed.")
        return False
    LOG.info("Telegram text report delivered after %d chart photo(s).", len(valid_images))
    return True

def _active_signal_cooldowns(cooldowns: dict[str, Any], now_ms: int) -> dict[str, int]:
    """Return only unexpired per-symbol cooldowns, normalizing persisted values."""
    active: dict[str, int] = {}
    for symbol, until in cooldowns.items():
        try:
            expiry = int(until)
        except (TypeError, ValueError, OverflowError):
            continue
        if expiry > now_ms:
            active[str(symbol).upper()] = expiry
    return active


def _filter_signals_by_cooldown(
    items: list[dict[str, Any]], cooldowns: dict[str, int]
) -> list[dict[str, Any]]:
    """BUY and SELL share the same cooldown key for each symbol."""
    return [item for item in items if str(item.get("symbol", "")).upper() not in cooldowns]



# ---------------------------------------------------------------------------
# Native Technical Ratings — calculated only from closed Kraken Futures candles.
# Formula/conditions are ported from TradingView TechnicalRating v3 (2024-11-29),
# © TradingView, MPL-2.0: https://www.mozilla.org/en-US/MPL/2.0/ .
# No TradingView API, ticker resolution, or symbol search is used.
# ---------------------------------------------------------------------------

def _wma(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    denom = length * (length + 1) / 2
    for i in range(length - 1, len(values)):
        window = values[i-length+1:i+1]
        out[i] = sum(v * (j + 1) for j, v in enumerate(window)) / denom
    return out


def _rolling_mean_deviation(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    for i in range(length - 1, len(values)):
        window = values[i-length+1:i+1]
        mean = sum(window) / length
        out[i] = sum(abs(v - mean) for v in window) / length
    return out


def _rolling_midpoint(candles: list[Candle], length: int) -> list[float | None]:
    highs = rolling_extreme([c.high for c in candles], length, True)
    lows = rolling_extreme([c.low for c in candles], length, False)
    return [((float(h) + float(l)) / 2.0) if h is not None and l is not None else None
            for h, l in zip(highs, lows)]


def _stoch_series(candles: list[Candle], length: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(candles)
    for i in range(length - 1, len(candles)):
        highest = max(c.high for c in candles[i-length+1:i+1])
        lowest = min(c.low for c in candles[i-length+1:i+1])
        span = highest - lowest
        out[i] = None if span == 0 else 100.0 * (candles[i].close - lowest) / span
    return out


def _stoch_rsi_series(closes: list[float], rsi_length: int = 14,
                      stoch_length: int = 14) -> list[float | None]:
    rsis = rsi_values(closes, rsi_length)
    out: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if i < stoch_length - 1:
            continue
        window = rsis[i-stoch_length+1:i+1]
        if any(v is None for v in window):
            continue
        low, high = min(float(v) for v in window), max(float(v) for v in window)
        out[i] = None if high == low else 100.0 * (float(rsis[i]) - low) / (high - low)
    return out


def _dmi_series(candles: list[Candle], length: int = 14) -> tuple[list[float | None], list[float | None]]:
    n = len(candles)
    plus = [0.0] * n
    minus = [0.0] * n
    tr = [0.0] * n
    for i in range(1, n):
        up = candles[i].high - candles[i-1].high
        down = candles[i-1].low - candles[i].low
        plus[i] = up if up > down and up > 0 else 0.0
        minus[i] = down if down > up and down > 0 else 0.0
        tr[i] = max(candles[i].high-candles[i].low,
                    abs(candles[i].high-candles[i-1].close),
                    abs(candles[i].low-candles[i-1].close))
    psm: list[float | None] = [None] * n
    msm: list[float | None] = [None] * n
    tsm: list[float | None] = [None] * n
    if n > length:
        psm[length] = sum(plus[1:length+1])
        msm[length] = sum(minus[1:length+1])
        tsm[length] = sum(tr[1:length+1])
        for i in range(length+1, n):
            psm[i] = float(psm[i-1]) - float(psm[i-1])/length + plus[i]
            msm[i] = float(msm[i-1]) - float(msm[i-1])/length + minus[i]
            tsm[i] = float(tsm[i-1]) - float(tsm[i-1])/length + tr[i]
    pdi: list[float | None] = [None] * n
    mdi: list[float | None] = [None] * n
    for i in range(n):
        if tsm[i] is not None and float(tsm[i]) > 0:
            pdi[i] = 100.0 * float(psm[i]) / float(tsm[i])
            mdi[i] = 100.0 * float(msm[i]) / float(tsm[i])
    return pdi, mdi


def _rating_status(score: float | None) -> str:
    if score is None or not math.isfinite(score):
        return "N/A"
    return "BUY" if score > 0.1 else "SELL" if score < -0.1 else "NEUTRAL"


def _technical_rating_adx_value(adx_now: float, adx_previous: float,
                                 plus_di: float, minus_di: float) -> float:
    """TradingView Technical Ratings ADX(14,14): buy on rising ADX, sell on falling ADX."""
    if adx_now > 20.0 and adx_now > adx_previous and plus_di > minus_di:
        return 1.0
    if adx_now > 20.0 and adx_now < adx_previous and plus_di < minus_di:
        return -1.0
    return 0.0


def calculate_technical_rating(candles: list[Candle]) -> str:
    """Return TradingView-style Overall Technical Rating from closed OHLCV bars."""
    if len(candles) < 260:
        return "N/A"
    close = [c.close for c in candles]
    high = [c.high for c in candles]
    low = [c.low for c in candles]
    volume = [max(0.0, c.volume) for c in candles]
    price = close[-1]
    ma_ratings: list[float] = []
    other_ratings: list[float] = []

    def add_rating(target: list[float], value: float | None) -> None:
        if value is not None and math.isfinite(float(value)):
            target.append(float(value))

    # 15 Moving Average ratings: SMA/EMA 10,20,30,50,100,200 + HMA9 + VWMA20 + Ichimoku.
    for length in (10, 20, 30, 50, 100, 200):
        series = sma(close, length)
        add_rating(ma_ratings, math.copysign(1.0, price-float(series[-1])) if series[-1] is not None and price != float(series[-1]) else 0.0 if series[-1] is not None else None)
    for length in (10, 20, 30, 50, 100, 200):
        series = ema(close, length)
        add_rating(ma_ratings, math.copysign(1.0, price-float(series[-1])) if series[-1] is not None and price != float(series[-1]) else 0.0 if series[-1] is not None else None)
    wma_half = _wma(close, 4)
    wma_full = _wma(close, 9)
    hma_source = [2.0*float(a)-float(b) if a is not None and b is not None else 0.0
                  for a,b in zip(wma_half,wma_full)]
    hma = _wma(hma_source, 3)
    add_rating(ma_ratings, math.copysign(1.0, price-float(hma[-1])) if hma[-1] is not None and price != float(hma[-1]) else 0.0 if hma[-1] is not None else None)
    vwma: list[float | None] = [None] * len(close)
    for i in range(19, len(close)):
        vol_sum = sum(volume[i-19:i+1])
        if vol_sum > 0:
            vwma[i] = sum(close[j]*volume[j] for j in range(i-19,i+1))/vol_sum
    add_rating(ma_ratings, math.copysign(1.0, price-float(vwma[-1])) if vwma[-1] is not None and price != float(vwma[-1]) else 0.0 if vwma[-1] is not None else None)

    conversion = _rolling_midpoint(candles, 9)
    base = _rolling_midpoint(candles, 26)
    span_b = _rolling_midpoint(candles, 52)
    span_a: list[float | None] = [None] * len(close)
    for i in range(len(close)):
        if conversion[i] is not None and base[i] is not None:
            span_a[i] = (float(conversion[i])+float(base[i]))/2.0
    cloud_index = len(close)-1-26
    if cloud_index >= 0 and all(x[cloud_index] is not None for x in (span_a,span_b)) and all(x[-1] is not None for x in (conversion,base)):
        lead1, lead2 = float(span_a[cloud_index]), float(span_b[cloud_index])
        con, bas = float(conversion[-1]), float(base[-1])
        bull = lead1 > lead2 and bas > lead1 and con > bas and price > con
        bear = lead1 < lead2 and bas < lead1 and con < bas and price < con
        add_rating(ma_ratings, 1.0 if bull else -1.0 if bear else 0.0)

    # 11 oscillator ratings, using TradingView TechnicalRating v3 conditions.
    rsi = rsi_values(close, 14)
    if len(rsi) > 1 and rsi[-1] is not None and rsi[-2] is not None:
        add_rating(other_ratings, 1.0 if rsi[-1] < 30 and rsi[-2] < rsi[-1] else -1.0 if rsi[-1] > 70 and rsi[-2] > rsi[-1] else 0.0)

    raw_stoch = _stoch_series(candles,14)
    k_stoch = sma(raw_stoch,3)
    d_stoch = sma([float(v) if v is not None else None for v in k_stoch],3)
    if k_stoch[-1] is not None and d_stoch[-1] is not None:
        add_rating(other_ratings, 1.0 if k_stoch[-1] < 20 and d_stoch[-1] < 20 and k_stoch[-1] > d_stoch[-1] else -1.0 if k_stoch[-1] > 80 and d_stoch[-1] > 80 and k_stoch[-1] < d_stoch[-1] else 0.0)

    typical = [(h+l+c)/3.0 for h,l,c in zip(high,low,close)]
    cci_sma = sma(typical,20)
    cci_dev = _rolling_mean_deviation(typical,20)
    cci = [((typical[i]-float(cci_sma[i]))/(0.015*float(cci_dev[i])))
           if cci_sma[i] is not None and cci_dev[i] is not None and cci_dev[i] > 0 else None
           for i in range(len(close))]
    if cci[-1] is not None and cci[-2] is not None:
        add_rating(other_ratings, 1.0 if cci[-1] < -100 and cci[-1] > cci[-2] else -1.0 if cci[-1] > 100 and cci[-1] < cci[-2] else 0.0)

    adx = adx_values(candles,14)
    pdi, mdi = _dmi_series(candles,14)
    if adx[-1] is not None and adx[-2] is not None and pdi[-1] is not None and mdi[-1] is not None:
        add_rating(other_ratings, _technical_rating_adx_value(
            float(adx[-1]), float(adx[-2]), float(pdi[-1]), float(mdi[-1])
        ))

    hl2 = [(h+l)/2.0 for h,l in zip(high,low)]
    ao_fast, ao_slow = sma(hl2,5), sma(hl2,34)
    ao = [float(a)-float(b) if a is not None and b is not None else None for a,b in zip(ao_fast,ao_slow)]
    if len(ao)>=3 and all(v is not None for v in ao[-3:]):
        a0,a1,a2 = float(ao[-1]),float(ao[-2]),float(ao[-3])
        bull = (a1 <= 0 < a0) or (a0 > 0 and a1 > 0 and a0 > a1 and a2 > a1)
        bear = (a1 >= 0 > a0) or (a0 < 0 and a1 < 0 and a0 < a1 and a2 < a1)
        add_rating(other_ratings, 1.0 if bull else -1.0 if bear else 0.0)

    if len(close)>10:
        momentum_now, momentum_prev = close[-1]-close[-11], close[-2]-close[-12]
        add_rating(other_ratings, 1.0 if momentum_now > momentum_prev else -1.0 if momentum_now < momentum_prev else 0.0)

    macd_line = [float(a)-float(b) for a,b in zip(ema(close,12),ema(close,26))]
    macd_signal = ema(macd_line,9)
    if macd_signal[-1] is not None:
        add_rating(other_ratings, 1.0 if macd_line[-1] > macd_signal[-1] else -1.0 if macd_line[-1] < macd_signal[-1] else 0.0)

    stoch_rsi_raw = _stoch_rsi_series(close,14,14)
    k_srsi = sma(stoch_rsi_raw,3)
    d_srsi = sma([float(v) if v is not None else None for v in k_srsi],3)
    ema50 = ema(close,50)
    if k_srsi[-1] is not None and d_srsi[-1] is not None and ema50[-1] is not None:
        down_trend, up_trend = price < float(ema50[-1]), price > float(ema50[-1])
        add_rating(other_ratings, 1.0 if down_trend and k_srsi[-1] < 20 and d_srsi[-1] < 20 and k_srsi[-1] > d_srsi[-1] else -1.0 if up_trend and k_srsi[-1] > 80 and d_srsi[-1] > 80 and k_srsi[-1] < d_srsi[-1] else 0.0)

    wr: list[float | None] = [None] * len(close)
    for i in range(13,len(close)):
        hh=max(high[i-13:i+1]); ll=min(low[i-13:i+1])
        wr[i] = None if hh == ll else -100.0*(hh-close[i])/(hh-ll)
    if wr[-1] is not None and wr[-2] is not None:
        add_rating(other_ratings, 1.0 if wr[-1] < -80 and wr[-1] > wr[-2] else -1.0 if wr[-1] > -20 and wr[-1] < wr[-2] else 0.0)

    ema13 = ema(close,13)
    if ema13[-1] is not None and ema13[-2] is not None and ema50[-1] is not None:
        bull_power, bear_power = high[-1]-float(ema13[-1]), low[-1]-float(ema13[-1])
        bull_prev, bear_prev = high[-2]-float(ema13[-2]), low[-2]-float(ema13[-2])
        up_trend, down_trend = price > float(ema50[-1]), price < float(ema50[-1])
        add_rating(other_ratings, 1.0 if up_trend and bear_power < 0 and bear_power > bear_prev else -1.0 if down_trend and bull_power > 0 and bull_power < bull_prev else 0.0)

    bp: list[float] = []
    tr: list[float] = []
    for i,candle in enumerate(candles):
        prev_close = candles[i-1].close if i else candle.close
        bp.append(candle.close-min(candle.low,prev_close))
        tr.append(max(candle.high,candles[i-1].close if i else candle.close)-min(candle.low,candles[i-1].close if i else candle.close))
    uo = None
    if len(close)>=28:
        def ratio(length: int) -> float | None:
            den=sum(tr[-length:])
            return None if den == 0 else sum(bp[-length:])/den
        r7, r14, r28 = ratio(7), ratio(14), ratio(28)
        if r7 is not None and r14 is not None and r28 is not None:
            uo = 100.0*(4.0*r7+2.0*r14+r28)/7.0
    if uo is not None:
        add_rating(other_ratings, 1.0 if uo > 70 else -1.0 if uo < 30 else 0.0)

    ma_score = sum(ma_ratings)/len(ma_ratings) if ma_ratings else None
    other_score = sum(other_ratings)/len(other_ratings) if other_ratings else None
    if ma_score is None and other_score is None:
        return "N/A"
    total_score = ((ma_score or 0.0)+(other_score or 0.0))/2.0 if ma_score is not None and other_score is not None else (ma_score if ma_score is not None else other_score)
    return _rating_status(total_score)


def fetch_technical_ratings(symbols: list[str], bundles: dict[str, dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Calculate Overall Technical Ratings locally from each symbol's closed Kraken candles."""
    result: dict[str, dict[str, str]] = {}
    timeframe_keys = {"5m":"c5", "15m":"c15", "30m":"c30", "1h":"c1h"}
    for raw_symbol in dict.fromkeys(str(s).upper() for s in symbols):
        bundle = bundles.get(raw_symbol, {})
        ratings: dict[str, str] = {}
        for timeframe, key in timeframe_keys.items():
            candles = bundle.get(key, [])
            try:
                ratings[timeframe] = calculate_technical_rating(candles) if len(candles) >= 260 else "N/A"
            except Exception as exc:
                ratings[timeframe] = "N/A"
                LOG.warning("Technical Ratings failed for %s %s; only this symbol/timeframe is skipped: %s",
                            raw_symbol, timeframe, exc)
        result[raw_symbol] = ratings
        if any(value == "N/A" for value in ratings.values()):
            LOG.warning("Native Technical Ratings incomplete for %s: %s", raw_symbol,
                        "/".join(ratings.get(tf,"N/A") for tf in ("5m","15m","30m","1h")))
    return result


def fetch_signal_reporting_indicators(symbol: str, bundle: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Fetch/calculate report-only Technical Ratings and LazyBear Impulse MACD from 5m to 1d."""
    timeframe_specs = (
        ("5m", "c5", SQZ_INTERVAL_MS),
        ("15m", "c15", INTERVAL_15M_MS),
        ("30m", "c30", 30 * 60 * 1000),
        ("1h", "c1h", INTERVAL_1H_MS),
        ("4h", "c4h", 4 * 60 * 60 * 1000),
        ("1d", "c1d", DAILY_INTERVAL_MS),
    )
    ratings: dict[str, str] = {}
    macd: dict[str, str] = {}
    for timeframe, bundle_key, interval_ms in timeframe_specs:
        try:
            candles = bundle.get(bundle_key)
            needs_refresh = (
                not candles
                or len(candles) < 260
                or candle_is_stale(candles[-1], interval_ms)
            )
            if needs_refresh:
                refreshed = fetch_candles(symbol, timeframe, interval_ms)
                if refreshed and (not candles or len(refreshed) >= len(candles)):
                    candles = refreshed
                    bundle[bundle_key] = candles
                elif candles is None:
                    candles = []
                    bundle[bundle_key] = candles
            if not candles or candle_is_stale(candles[-1], interval_ms):
                ratings[timeframe] = "N/A"
                macd[timeframe] = "N/A"
                continue
            try:
                # Technical Ratings needs 260 closed bars; Impulse MACD has a
                # shorter warm-up and should remain reportable when fewer bars exist.
                ratings[timeframe] = calculate_technical_rating(candles) if len(candles) >= 260 else "N/A"
            except Exception as exc:
                ratings[timeframe] = "N/A"
                LOG.warning("Signal report Technical Ratings unavailable for %s %s: %s", symbol, timeframe, exc)
            try:
                macd[timeframe] = impulse_macd_direction(candles) or "N/A"
            except Exception as exc:
                macd[timeframe] = "N/A"
                LOG.warning("Signal report Impulse MACD unavailable for %s %s: %s", symbol, timeframe, exc)
        except Exception as exc:
            ratings[timeframe] = "N/A"
            macd[timeframe] = "N/A"
            LOG.warning("Signal report indicators unavailable for %s %s: %s", symbol, timeframe, exc)
    return ratings, macd


def fetch_btc_reporting_technical_ratings(
    btc_symbol: str,
    btc_bundle: dict[str, Any],
    existing_ratings: dict[str, str],
) -> dict[str, str]:
    """Return BTC 1h/4h/1d All Technical Ratings; 4h is also the final signal gate."""
    ratings = dict(existing_ratings)
    timeframe_specs = (
        ("1h", btc_bundle.get("c1h"), INTERVAL_1H_MS),
        ("4h", btc_bundle.get("c4h"), 4 * 60 * 60 * 1000),
        ("1d", None, 24 * 60 * 60 * 1000),
    )
    for timeframe, candles, interval_ms in timeframe_specs:
        try:
            if candles is None:
                candles = fetch_candles(btc_symbol, timeframe, interval_ms)
                btc_bundle[f"c{timeframe}"] = candles
            if len(candles) < 260:
                ratings[timeframe] = "N/A"
                LOG.warning("BTC %s Technical Ratings unavailable: only %d closed candles",
                            timeframe, len(candles))
                continue
            if candle_is_stale(candles[-1], interval_ms):
                ratings[timeframe] = "N/A"
                LOG.warning("BTC %s Technical Ratings unavailable: latest closed candle is stale",
                            timeframe)
                continue
            ratings[timeframe] = calculate_technical_rating(candles)
        except Exception as exc:
            ratings[timeframe] = "N/A"
            LOG.warning("BTC %s Technical Ratings report value unavailable: %s", timeframe, exc)
    return ratings


def _ratings_conflict(direction: str, ratings: dict[str, str]) -> list[str]:
    """Strict alignment gate: 5m/15m/30m/1h ratings must all equal the signal direction."""
    expected = str(direction).upper()
    return [tf for tf in ("5m", "15m", "30m", "1h")
            if str(ratings.get(tf, "N/A")).upper() != expected]


def _btc_ratings_consensus(ratings: dict[str, str]) -> str | None:
    """Return BUY/SELL only when BTC All ratings agree on 15m, 30m and 1h."""
    values = [str(ratings.get(tf, "N/A")).upper() for tf in ("15m", "30m", "1h")]
    if values[0] in ("BUY", "SELL") and values.count(values[0]) == 3:
        return values[0]
    return None


def _btc_4h_technical_rating_blocks_signal(direction: str, rating: str) -> bool:
    """Fail closed on unavailable BTC 4h rating; neutral is not an opposing direction."""
    expected = str(direction or "").upper()
    actual = str(rating or "N/A").upper()
    if expected not in ("BUY", "SELL"):
        return True
    if actual not in ("BUY", "SELL", "NEUTRAL"):
        return True
    return actual in ("BUY", "SELL") and actual != expected


def fetch_symbol_bundle(symbol: str) -> tuple[str, dict[str, Any]]:
    """Fetch closed candles once per symbol for all independent 7.97 stages."""
    try:
        c5 = fetch_candles(symbol, "5m", SQZ_INTERVAL_MS)
        c15 = fetch_candles(symbol, "15m", INTERVAL_15M_MS)
        c30 = fetch_candles(symbol, "30m", 30 * 60 * 1000)
        c1h = fetch_candles(symbol, "1h", INTERVAL_1H_MS)
        if min(len(c5), len(c15), len(c30), len(c1h)) < 60:
            return symbol, {"reason": "insufficient_history"}
        for candles, interval, tf in ((c5,SQZ_INTERVAL_MS,"5m"),(c15,INTERVAL_15M_MS,"15m"),
                                      (c30,30*60*1000,"30m"),(c1h,INTERVAL_1H_MS,"1h")):
            if candle_is_stale(candles[-1], interval):
                return symbol, {"reason":"stale_candles", "timeframe":tf}
        h1 = rsi_values([c.close for c in c1h], 14)
        rsi1h = float(h1[-1]) if h1 and h1[-1] is not None else None
        histogram15 = sqzmom_histogram(c15)
        colors15 = histogram_colors(histogram15)
        sqz15_color = colors15[-1] if colors15 else None
        sqz15_previous = histogram15[-2] if len(histogram15) >= 2 else None
        sqz15_latest = histogram15[-1] if histogram15 else None
        sqz15_slope = ("UP" if sqz15_previous is not None and sqz15_latest is not None and sqz15_latest > sqz15_previous
                       else "DOWN" if sqz15_previous is not None and sqz15_latest is not None and sqz15_latest < sqz15_previous
                       else "FLAT/NA")
        impulse1h = impulse_macd_direction(c1h)
        return symbol, {"reason":"ok", "c5":c5, "c15":c15, "c30":c30, "c1h":c1h,
                        "rsi_1h":rsi1h, "sqz5":detect_sqzmom_signal(c5),
                        "sqz15_previous": sqz15_previous, "sqz15_latest": sqz15_latest,
                        "sqz15_color": sqz15_color,
                        "sqz15_slope": sqz15_slope,
                        "macd_1h_direction": impulse1h,
                        "macd_15m_direction":impulse_macd_direction(c15) or "N/A",
                        "macd_5m_direction":impulse_macd_direction(c5) or "N/A"}
    except Exception as exc:
        LOG.warning("Market %s skipped: %s", symbol, exc)
        return symbol, {"reason":"fetch_or_analysis_error", "error":str(exc)}


def macd_line_slope_direction(candles: list[Candle], interval_ms: int) -> str | None:
    """Direction of the standard MACD main line slope across the latest two
    consecutive CLOSED candles. No signal-line crossover is required.
    """
    if len(candles) < 27 or interval_ms <= 0:
        return None
    previous, latest = candles[-2], candles[-1]
    if int(latest.time) - int(previous.time) != int(interval_ms):
        return None
    closes = [float(c.close) for c in candles]
    fast = ema(closes, 12)
    slow = ema(closes, 26)
    if any(v is None for v in (fast[-2], fast[-1], slow[-2], slow[-1])):
        return None
    previous_line = float(fast[-2]) - float(slow[-2])
    latest_line = float(fast[-1]) - float(slow[-1])
    if not math.isfinite(previous_line) or not math.isfinite(latest_line):
        return None
    if latest_line > previous_line:
        return "BUY"
    if latest_line < previous_line:
        return "SELL"
    return None


def macd_line_slope_confirms(candles: list[Candle], direction: str,
                             interval_ms: int) -> bool:
    """True only when the standard MACD main-line slope matches the signal."""
    return direction in ("BUY", "SELL") and macd_line_slope_direction(
        candles, interval_ms
    ) == direction


def _standard_macd_crossover_age_from_series(
    candles: list[Candle], macd_line: list[float | None],
    signal_line: list[float | None], direction: str, interval_ms: int,
    opportunity_bars: int = 5,
) -> int | None:
    """Closed-bar age of the latest standard MACD crossover, counting only
    complete candles AFTER the crossover candle. The crossover candle is age 0.
    Used for the 1h five-bar and 15m ten-bar confirmation windows.
    """
    if direction not in ("BUY", "SELL") or interval_ms <= 0 or opportunity_bars < 1:
        return None
    limit = min(len(candles), len(macd_line), len(signal_line))
    if limit < 2:
        return None
    latest_cross: tuple[int, str] | None = None
    for i in range(1, limit):
        if int(candles[i].time) - int(candles[i - 1].time) != interval_ms:
            continue
        values = (macd_line[i - 1], signal_line[i - 1], macd_line[i], signal_line[i])
        if any(value is None for value in values):
            continue
        try:
            previous_diff = float(macd_line[i - 1]) - float(signal_line[i - 1])
            current_diff = float(macd_line[i]) - float(signal_line[i])
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(previous_diff) or not math.isfinite(current_diff):
            continue
        if previous_diff <= 0.0 < current_diff:
            latest_cross = (i, "BUY")
        elif previous_diff >= 0.0 > current_diff:
            latest_cross = (i, "SELL")
    if latest_cross is None:
        return None
    cross_index, cross_direction = latest_cross
    if cross_direction != direction:
        return None
    age = limit - 1 - cross_index
    if age < 1 or age > opportunity_bars:
        return None
    # The entire post-cross opportunity window must consist of consecutive
    # closed candles; a missing interval does not count as an opportunity bar.
    if any(int(candles[i].time) - int(candles[i - 1].time) != interval_ms
           for i in range(cross_index + 1, limit)):
        return None
    return age


def standard_macd_crossover_age(
    candles: list[Candle], direction: str, interval_ms: int,
    opportunity_bars: int = 5,
) -> int | None:
    """Return 1..opportunity_bars closed bars since a same-direction standard MACD crossover."""
    if len(candles) < 35:
        return None
    closes = [float(c.close) for c in candles]
    fast = ema(closes, 12)
    slow = ema(closes, 26)
    macd_line = [
        float(fast_value) - float(slow_value)
        if fast_value is not None and slow_value is not None else None
        for fast_value, slow_value in zip(fast, slow)
    ]
    if any(value is None for value in macd_line):
        return None
    signal_line = ema([float(value) for value in macd_line], 9)
    return _standard_macd_crossover_age_from_series(
        candles, macd_line, signal_line, direction, interval_ms, opportunity_bars
    )


def _impulse_15m_confirms(impulse_direction: str | None, signal_direction: str) -> bool:
    """The closed 15m Impulse MACD direction is a mandatory confirmation gate."""
    return signal_direction in ("BUY", "SELL") and impulse_direction == signal_direction


def _has_live_pending_direction(pending15: dict[str, Any], pending_rsi: dict[str, Any],
                                symbol: str, direction: str, now_ms: int) -> bool:
    """Prevent repeated same-direction 5m events from resetting a live wait timer."""
    for queue in (pending15, pending_rsi):
        entry = queue.get(symbol)
        if not isinstance(entry, dict) or entry.get("direction") != direction:
            continue
        try:
            if int(entry.get("expires_at", 0) or 0) > now_ms:
                return True
        except (TypeError, ValueError, OverflowError):
            continue
    return False


def _hourly_phase_blocks_signal(phase: dict[str, Any], direction: str) -> bool:
    """Reject only when the candidate continues the same 1H trend classified as exhausted."""
    if direction not in ("BUY", "SELL"):
        return False
    if phase.get("phase") != "انتهای روند / احتمال فرسودگی":
        return False
    expected_regime = "روند صعودی" if direction == "BUY" else "روند نزولی"
    return phase.get("regime") == expected_regime


def _market_phase_blocks_signal(phase: dict[str, Any], direction: str) -> bool:
    """Allow aligned early/forming/established trends; reject range, unknown and transition."""
    if direction not in ("BUY", "SELL"):
        return True
    expected_regime = "روند صعودی" if direction == "BUY" else "روند نزولی"
    if phase.get("regime") != expected_regime:
        return True
    return str(phase.get("phase", "")) in (
        "گذار / نامشخص", "بازار خنثی", "نامشخص", "داده کافی نیست"
    )


def hourly_late_trend_flags(candles: list[Candle], direction: str) -> dict[str, bool]:
    """Detect four independent 1h late-trend warnings using CLOSED candles only.

    Momentum fade: three directionally aligned candle bodies shrink strictly,
    with the latest body no more than half the first.
    MACD compression: the signed MACD/Signal gap contracts on three bars and
    the latest gap is <= 0.10 ATR(14).
    Failed breakout: the latest bar pierces the prior 20-bar extreme but closes
    back inside that range.
    Weak-volume candle: volume falls on three bars, latest volume <=70% of the
    first, and latest real body is <=25% of its full range.
    """
    flags = {
        "momentum_deceleration": False,
        "macd_gap_contraction": False,
        "failed_breakout": False,
        "weak_volume_candle": False,
    }
    if direction not in ("BUY", "SELL") or len(candles) < 35:
        return flags

    last3 = candles[-3:]
    signed_bodies = [
        (bar.close - bar.open) if direction == "BUY" else (bar.open - bar.close)
        for bar in last3
    ]
    if (all(value > 0 for value in signed_bodies)
            and signed_bodies[0] > signed_bodies[1] > signed_bodies[2]
            and signed_bodies[2] <= 0.5 * signed_bodies[0]):
        flags["momentum_deceleration"] = True

    closes = [float(bar.close) for bar in candles]
    fast, slow = ema(closes, 12), ema(closes, 26)
    macd = [float(a) - float(b) for a, b in zip(fast, slow)]
    signal = ema(macd, 9)
    atr = atr_values(candles, 14)[-1]
    if atr is not None and float(atr) > 0 and all(value is not None for value in signal[-3:]):
        signed_gaps = [
            ((macd[i] - float(signal[i])) if direction == "BUY"
             else (float(signal[i]) - macd[i]))
            for i in range(len(candles) - 3, len(candles))
        ]
        if (all(value > 0 for value in signed_gaps)
                and signed_gaps[0] > signed_gaps[1] > signed_gaps[2]
                and signed_gaps[2] <= 0.10 * float(atr)):
            flags["macd_gap_contraction"] = True

    previous_20 = candles[-21:-1]
    if len(previous_20) == 20:
        if direction == "BUY":
            prior_extreme = max(bar.high for bar in previous_20)
            flags["failed_breakout"] = (
                candles[-1].high > prior_extreme and candles[-1].close < prior_extreme
            )
        else:
            prior_extreme = min(bar.low for bar in previous_20)
            flags["failed_breakout"] = (
                candles[-1].low < prior_extreme and candles[-1].close > prior_extreme
            )

    volumes = [max(0.0, float(bar.volume)) for bar in last3]
    latest_range = max(0.0, last3[-1].high - last3[-1].low)
    latest_body = abs(last3[-1].close - last3[-1].open)
    if (volumes[0] > 0 and volumes[0] > volumes[1] > volumes[2]
            and volumes[2] <= 0.70 * volumes[0]
            and latest_range > 0 and latest_body <= 0.25 * latest_range):
        flags["weak_volume_candle"] = True
    return flags


def hourly_late_trend_blocks_signal(candles: list[Candle], direction: str) -> bool:
    """Reject a failed breakout immediately, or two simultaneous late-trend warnings."""
    flags = hourly_late_trend_flags(candles, direction)
    return flags["failed_breakout"] or sum(
        flags[name] for name in (
            "momentum_deceleration", "macd_gap_contraction", "weak_volume_candle"
        )
    ) >= 2


def hourly_trend_exhaustion_blocks_signal(candles: list[Candle], direction: str) -> bool:
    """Block only a signal that continues the same 1H trend after it is classified as exhausted.

    Missing/insufficient 1H analysis is fail-open; an opposite-direction signal
    is not rejected by the exhaustion of the prior trend.
    """
    if direction not in ("BUY", "SELL") or len(candles) < 80:
        return False
    return _hourly_phase_blocks_signal(analyze_hourly_market_phase(candles), direction)


def _adx_gate_blocks_signal(a5s: list[float | None], a15s: list[float | None],
                            phase: dict[str, Any]) -> bool:
    """Keep the normal >20 ADX gate; allow earlier trend entries with rising ADX >=15."""
    if not a5s or not a15s or a5s[-1] is None or a15s[-1] is None:
        return True
    a5, a15 = float(a5s[-1]), float(a15s[-1])
    if phase.get("phase") == "ابتدای روند":
        prior5 = float(a5s[-4]) if len(a5s) >= 4 and a5s[-4] is not None else None
        prior15 = float(a15s[-4]) if len(a15s) >= 4 and a15s[-4] is not None else None
        rising = ((prior5 is not None and a5 > prior5)
                  or (prior15 is not None and a15 > prior15))
        return a5 < 15.0 or a15 < 15.0 or not rising
    return a5 <= ADX_MINIMUM or a15 <= ADX_MINIMUM


def _downstream_filters(bundle: dict[str, Any], direction: str,
                        btc_macd_1h_direction: str | None = None) -> tuple[bool, dict[str, Any]]:
    """Apply the BTC 1h MACD direction and existing market/ADX/exhaustion gates."""
    c5, c15, c1h = bundle["c5"], bundle["c15"], bundle["c1h"]
    phase = analyze_hourly_market_phase(c1h)
    a5s, a15s = adx_values(c5), adx_values(c15)
    a5 = a5s[-1] if a5s else None
    a15 = a15s[-1] if a15s else None
    metrics = {
        "adx_5m": round(a5,4) if a5 is not None else None,
        "adx_15m": round(a15,4) if a15 is not None else None,
        "market_regime": phase.get("regime"), "market_phase": phase.get("phase"),
        "btc_macd_1h_direction": btc_macd_1h_direction or "N/A",
        "market_direction_blocked": False, "hourly_exhaustion_blocked": False,
        "adx_blocked": False, "btc_macd_1h_blocked": False, "exhaustion_blocked": False,
    }
    # Market regime/phase is informational only and never rejects a signal.
    if hourly_trend_exhaustion_blocks_signal(c1h, direction):
        metrics["hourly_exhaustion_blocked"] = True
        return False, metrics
    if _adx_gate_blocks_signal(a5s, a15s, phase):
        metrics["adx_blocked"] = True
        return False, metrics
    # Filter 3: BTC standard MACD main-line direction on 1h must align.
    # This is a slope-direction check, not a crossover/recross requirement.
    if btc_macd_1h_direction != direction:
        metrics["btc_macd_1h_blocked"] = True
        return False, metrics
    if exhaustion_blocks_signal(c15, direction):
        metrics["exhaustion_blocked"] = True
        return False, metrics
    return True, metrics



def _rsi_is_fatigued(rsi: float | None, direction: str) -> bool:
    return rsi is not None and ((direction == "BUY" and rsi > 70) or
                                (direction == "SELL" and rsi < 30))


def _next_report_number(scanner_state: dict[str, Any]) -> tuple[str, int]:
    today = datetime.now(REPORT_TIMEZONE).date().isoformat()
    if scanner_state.get("report_date_tehran") == today:
        return today, int(scanner_state.get("report_counter_tehran", 0)) + 1
    return today, 1


def _ordered_signals(items: list[dict[str, Any]], btc_direction: str | None = None) -> list[dict[str, Any]]:
    """Sort by each signal's own direction and movement; BTC is not a dependency."""
    return sort_signals(items, "N/A")


def _record_funnel_count(stage_counts: dict[str, Any], key: str, market_type: str, amount: int = 1) -> None:
    """Record a real gate event globally and in its independent Spot/Futures bucket."""
    amount = int(amount)
    if amount <= 0:
        return
    stage_counts[key] = int(stage_counts.get(key, 0) or 0) + amount
    market = "SPOT" if str(market_type).upper() == "SPOT" else "FUTURES"
    by_market = stage_counts.setdefault("by_market", {"SPOT": {}, "FUTURES": {}})
    bucket = by_market.setdefault(market, {})
    bucket[key] = int(bucket.get(key, 0) or 0) + amount


def _sequential_filter_flow(stage_counts: dict[str, Any], market_type: str | None = None) -> list[tuple[str, int, int, int, int]]:
    """Return only counters recorded at actual gate entry/reject/exit points."""
    if market_type is not None:
        stage_counts = (stage_counts.get("by_market", {}) or {}).get(
            "SPOT" if str(market_type).upper() == "SPOT" else "FUTURES", {}
        )
    stages = [
        ("Impulse MACD 1h", "impulse_1h", "symbol_impulse_1h_rejected"),
        ("MACD crossover windows", "crossover", "symbol_macd_crossover_windows_rejected"),
        ("BTC MACD 1h", "btc_macd_1h", "btc_macd_1h_rejected"),
        ("1h exhaustion", "hourly_exhaustion", "hourly_exhaustion_rejected"),
        ("1h late-trend", "hourly_late_trend", "hourly_late_trend_rejected"),
        ("15m exhaustion", "exhaustion_15m", "exhaustion_rejected"),
        ("SQZMOM 5m", "sqzmom5", "sqzmom5_rejected"),
        ("ADX 5m/15m", "adx", "adx_rejected"),
        ("RSI 1h", "rsi", "rsi_rejected"),
        ("MACD 5m slope", "macd_5m_slope", "macd_5m_slope_rejected"),
    ]
    flow: list[tuple[str, int, int, int, int]] = []
    for label, key, rejected_key in stages:
        entered = int(stage_counts.get(key + "_input", 0) or 0)
        rejected = int(stage_counts.get(rejected_key, 0) or 0)
        passed = int(stage_counts.get(key + "_passed", 0) or 0)
        flow.append((label, entered, rejected, passed, 0))
    flow.append((
        "Impulse MACD 1m confirmation",
        int(stage_counts.get("final1m_input", 0) or 0),
        int(stage_counts.get("final1m_rejected", 0) or 0),
        int(stage_counts.get("final1m_confirmed", 0) or 0),
        int(stage_counts.get("final1m_waiting", 0) or 0),
    ))
    flow.append((
        "60m cooldown",
        int(stage_counts.get("cooldown_input", 0) or 0),
        int(stage_counts.get("cooldown_blocked", 0) or 0),
        int(stage_counts.get("cooldown_passed", 0) or 0), 0,
    ))
    flow.append((
        "BTC Technical Rating 4h",
        int(stage_counts.get("btc_technical_rating_4h_input", 0) or 0),
        int(stage_counts.get("btc_technical_rating_4h_rejected", 0) or 0)
        + int(stage_counts.get("btc_technical_rating_4h_unavailable", 0) or 0),
        int(stage_counts.get("btc_technical_rating_4h_passed", 0) or 0), 0,
    ))
    return flow


def _validate_filter_funnel(
    flow: list[tuple[str, int, int, int, int]],
    stage_counts: dict[str, Any] | None = None,
    *,
    include_async_stages: bool = True,
) -> list[str]:
    """Validate conservation and exact handoff for every stage in the real funnel."""
    problems: list[str] = []
    synchronous_count = min(10, len(flow))
    for index, row in enumerate(flow[:synchronous_count]):
        label, entered, rejected, passed, waiting = row
        if entered != rejected + passed + waiting:
            problems.append(
                f"{label}: input {entered} != rejected {rejected} + passed {passed} + waiting {waiting}"
            )
        if index and entered != flow[index - 1][3]:
            problems.append(
                f"{label}: input {entered} != previous output {flow[index - 1][3]}"
            )
    if include_async_stages:
        if len(flow) < 13:
            problems.append(f"Expected 13 funnel stages; received {len(flow)}")
        else:
            for index in (10, 11, 12):
                label, entered, rejected, passed, waiting = flow[index]
                if entered != rejected + passed + waiting:
                    problems.append(
                        f"{label}: input {entered} != rejected {rejected} + passed {passed} + waiting {waiting}"
                    )
                if index > 10 and entered != flow[index - 1][3]:
                    problems.append(
                        f"{label}: input {entered} != previous output {flow[index - 1][3]}"
                    )
            if stage_counts is not None:
                fresh = int(stage_counts.get("final1m_fresh_input", 0) or 0)
                carryover = int(stage_counts.get("final1m_carryover_input", 0) or 0)
                if fresh != flow[9][3]:
                    problems.append(
                        f"1m fresh input {fresh} != MACD 5m slope output {flow[9][3]}"
                    )
                if flow[10][1] != fresh + carryover:
                    problems.append(
                        f"1m total input {flow[10][1]} != fresh {fresh} + carry-over {carryover}"
                    )
    if stage_counts is not None and "symbols_scanned" in stage_counts:
        scanned = int(stage_counts.get("symbols_scanned", 0) or 0)
        data_errors = int(stage_counts.get("data_errors", 0) or 0)
        expected_valid = max(0, scanned - data_errors)
        actual_first_input = flow[0][1] if flow else 0
        if actual_first_input != expected_valid:
            problems.append(
                f"First filter input {actual_first_input} != scanned {scanned} - data errors {data_errors}"
            )
    return problems


def _weekly_change_pct(candles: list[Candle], current_price: Any) -> float | None:
    """Current price versus the close seven daily candles before the latest close."""
    if len(candles) < 8:
        return None
    recent = candles[-8:]
    if any(recent[i].time - recent[i - 1].time != 24 * 60 * 60 * 1000
           for i in range(1, len(recent))):
        return None
    try:
        price = float(current_price)
        reference = float(recent[0].close)
        if not math.isfinite(price) or not math.isfinite(reference) or price <= 0 or reference <= 0:
            return None
        return (price / reference - 1.0) * 100.0
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None


def _timeframe_efficiency_ratio(candles: list[Candle], length: int = DAILY_STRENGTH_LENGTH) -> float | None:
    """Kaufman ER on the latest length closed price changes of any timeframe."""
    if len(candles) < length + 1:
        return None
    recent = candles[-(length + 1):]
    path = sum(abs(recent[i].close - recent[i - 1].close) for i in range(1, len(recent)))
    if not math.isfinite(path) or path <= 0:
        return 0.0 if path == 0 else None
    net = abs(recent[-1].close - recent[0].close)
    return max(0.0, min(1.0, net / path))


def _daily_efficiency_ratio(candles: list[Candle], length: int = DAILY_STRENGTH_LENGTH) -> float | None:
    """Kaufman ER on the latest length contiguous closed daily price changes."""
    if len(candles) < length + 1:
        return None
    recent = candles[-(length + 1):]
    if any(recent[i].time - recent[i - 1].time != DAILY_INTERVAL_MS for i in range(1, len(recent))):
        return None
    return _timeframe_efficiency_ratio(recent, length)


def _daily_strength_score(adx_1d: float, er_1d: float) -> float:
    """Equal-weight score: ADX (0-100) and Kaufman ER (0-1), both on 0-100 scale."""
    adx_score = max(0.0, min(100.0, float(adx_1d)))
    er_score = max(0.0, min(1.0, float(er_1d))) * 100.0
    return (adx_score + er_score) / 2.0


def _fetch_weekly_and_daily_strength(symbol: str, ticker: dict) -> tuple[str, float | None, dict[str, float] | None]:
    """Fetch one daily history per contract for both weekly and daily-strength rankings."""
    try:
        daily = fetch_candles(symbol, "1d", DAILY_INTERVAL_MS)
        weekly = _weekly_change_pct(daily, ticker.get("last") or ticker.get("markPrice"))
        adx_series = adx_values(daily, DAILY_STRENGTH_LENGTH)
        adx_1d = adx_series[-1] if adx_series else None
        er_1d = _daily_efficiency_ratio(daily, DAILY_STRENGTH_LENGTH)
        recent_adx = daily[-(2 * DAILY_STRENGTH_LENGTH):]
        history_ok = (
            len(recent_adx) == 2 * DAILY_STRENGTH_LENGTH
            and all(recent_adx[i].time - recent_adx[i - 1].time == DAILY_INTERVAL_MS
                    for i in range(1, len(recent_adx)))
            and not candle_is_stale(daily[-1], DAILY_INTERVAL_MS)
        )
        metrics = None
        if history_ok and adx_1d is not None and er_1d is not None:
            metrics = {
                "adx_1d": float(adx_1d),
                "er_1d": float(er_1d),
                "daily_score": _daily_strength_score(float(adx_1d), float(er_1d)),
            }
        return symbol, weekly, metrics
    except Exception as exc:
        LOG.warning("Daily ranking data unavailable for %s: %s", symbol, exc)
        return symbol, None, None


def _rank_daily_strength_by_market(
    metrics_by_symbol: dict[str, dict[str, float] | None]
) -> dict[str, dict[str, Any]]:
    """Rank symbols by daily ADX+ER score independently inside Spot and Futures."""
    grouped: dict[str, list[tuple[str, dict[str, float]]]] = {"SPOT": [], "FUTURES": []}
    for raw_symbol, metrics in metrics_by_symbol.items():
        if not isinstance(metrics, dict):
            continue
        try:
            score = float(metrics["daily_score"])
            adx = float(metrics["adx_1d"])
            er = float(metrics["er_1d"])
            if not all(math.isfinite(value) for value in (score, adx, er)):
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        symbol = str(raw_symbol).upper()
        grouped[market_type_for_symbol(symbol)].append((symbol, {
            "daily_score": score, "adx_1d": adx, "er_1d": er,
        }))
    ranked: dict[str, dict[str, Any]] = {}
    for market, members in grouped.items():
        members.sort(key=lambda pair: (-pair[1]["daily_score"], pair[0]))
        total = len(members)
        for position, (symbol, metrics) in enumerate(members, 1):
            ranked[symbol] = {"rank": position, "total": total, **metrics, "market_type": market}
    return ranked


def _should_send_report(final_signals: list[dict[str, Any]], initial_status_report_sent: bool,
                        manual_report: bool = False) -> bool:
    """Send every real signal report, the initial status, or an explicitly requested manual report."""
    return bool(final_signals) or not initial_status_report_sent or manual_report



def _find_recent_sqzmom_turn(
    histogram: list[float | None],
    candle_times: list[int],
    allowed_direction: str,
    trigger_ms: int,
    lookback: int = 6,
) -> tuple[str, list[str], int] | None:
    """Find the newest 3-bar slope reversal whose turn is inside the 5m lookback."""
    if allowed_direction not in ("BUY","SELL") or lookback <= 0:
        return None
    # Caller supplies only CLOSED 5m candles. The lookback is exclusively a
    # 5m rule; scan every possible three-bar turn ending within the last N bars.
    eligible=list(range(len(candle_times)))
    for index in reversed(eligible[-lookback:]):
        if index < 2:
            continue
        direction = (
            sqzmom_direction_from_line(histogram[index-3:index+1])
            if index >= 3 else None
        )
        if direction is None:
            direction=sqzmom_direction_from_line(histogram[index-2:index+1])
        if direction != allowed_direction:
            continue
        pattern=["DOWN","VALLEY","UP"] if direction=="BUY" else ["UP","PEAK","DOWN"]
        return direction,pattern,int(candle_times[index])
    return None

def _purge_opposite_pending_directions(queues: list[dict], allowed_direction: str) -> int:
    removed=0
    for queue in queues:
        for symbol,entry in list(queue.items()):
            direction=str(entry.get("direction","")).upper() if isinstance(entry,dict) else ""
            if direction!=allowed_direction: queue.pop(symbol,None); removed+=1
    return removed

def run(manual_report: bool = False, report_only: bool = False) -> int:
    # The Telegram MANUAL REPORT button must execute a fresh scan so its funnel
    # describes this run. Only the scheduled 23:50 delivery is report-only.
    if report_only:
        return send_manual_daily_report()
    state = load_state()
    scanner_state = state[STATE_KEY]
    now_ms = int(time.time() * 1000)
    cooldowns = _active_signal_cooldowns(scanner_state.get("signal_cooldowns_until", {}), now_ms)
    pending_rsi = scanner_state.setdefault("pending_rsi_fatigue", {})
    pending_rsi.clear()  # RSI fatigue is an immediate rejection, never a waiting queue.
    pending_final_1m = scanner_state.setdefault("pending_final_impulse1m", {})
    today_tehran = datetime.now(REPORT_TIMEZONE).date().isoformat()
    if scanner_state.get("daily_signal_history_date_tehran") != today_tehran:
        scanner_state["daily_signal_history_date_tehran"] = today_tehran
        scanner_state["daily_signal_history"] = []
    last_initial = scanner_state.setdefault("last_initial_sqzmom5_candle", {})
    last_sqzmom5_turn = scanner_state.setdefault("last_sqzmom5_turn_candle", {})

    market_scope = normalize_market_scope(os.getenv("SCAN_MARKET_SCOPE", "futures_spot"))
    futures_instruments = get_instruments()
    spot_instruments = get_spot_instruments() if market_scope == "futures_spot" else []
    try:
        btc_symbol = pick_btc_symbol(futures_instruments)
    except Exception as exc:
        btc_symbol = "PF_XBTUSD"
        LOG.warning("BTC reference Futures contract unavailable; scanning all available markets: %s", exc)
    futures_symbols = {str(row.get("symbol","")).upper() for row in futures_instruments}
    spot_symbols = {str(row.get("symbol","")).upper() for row in spot_instruments}
    signal_symbols = futures_symbols | spot_symbols | {btc_symbol, XAUT_SYMBOL}
    symbols = sorted(signal_symbols)
    market_types = {symbol:market_type_for_symbol(symbol) for symbol in symbols}
    LOG.info("MARKET SCOPE=%s | Spot=%d symbols | Futures=%d symbols | total=%d; no selection lists or symbol caps",
             market_scope, len(spot_symbols),len(futures_symbols),len(symbols))

    bundles: dict[str, dict[str, Any]] = {}
    errors = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(fetch_symbol_bundle, symbol): symbol for symbol in symbols}
        for future in as_completed(futures):
            requested_symbol = futures[future]
            try:
                symbol, data = future.result()
            except Exception as exc:
                # A worker-level failure must never abort processing of the
                # remaining members of the BTC + weekly-mover scan universe.
                symbol = requested_symbol
                data = {"reason": "fetch_or_analysis_error", "error": str(exc)}
                LOG.warning("Market %s skipped after isolated worker failure: %s",
                            symbol, exc)
            bundles[symbol] = data
            if data.get("reason") != "ok":
                errors += 1

    # Rank the complete active scan universe by closed daily ADX+ER, separately
    # inside Spot and Futures. Symbols without valid daily history remain N/A.
    daily_metrics_by_symbol: dict[str, dict[str, float] | None] = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        daily_jobs = {
            pool.submit(_fetch_weekly_and_daily_strength, symbol, {}): symbol
            for symbol in symbols
        }
        for future in as_completed(daily_jobs):
            symbol = daily_jobs[future]
            try:
                returned_symbol, _weekly_change, metrics = future.result()
                daily_metrics_by_symbol[returned_symbol] = metrics
            except Exception as exc:
                daily_metrics_by_symbol[symbol] = None
                LOG.warning("Daily ADX/ER rank unavailable for %s: %s", symbol, exc)
    daily_adx_er_ranks = _rank_daily_strength_by_market(daily_metrics_by_symbol)
    LOG.info("Daily ADX/ER ranking ready: Spot=%d Futures=%d",
             sum(1 for row in daily_adx_er_ranks.values() if row.get("market_type") == "SPOT"),
             sum(1 for row in daily_adx_er_ranks.values() if row.get("market_type") == "FUTURES"))

    failed_symbols = {
        symbol: str(bundles.get(symbol, {}).get("reason") or "missing_bundle")
        for symbol in symbols
        if not bundles.get(symbol) or bundles[symbol].get("reason") != "ok"
    }
    if failed_symbols:
        LOG.warning("Unavailable symbols this cycle: %d/%d; all are retried next cycle",
                    len(failed_symbols),len(symbols))

    stale = [s for s,d in bundles.items() if d.get("reason") == "stale_candles"]
    if stale:
        LOG.warning("Skipping stale symbols individually: %s", ",".join(stale[:20]))

    # Compute the 1h market regime for every tradable instrument; no ranking lists exist.
    daily_strength_metrics: dict[str, dict[str, Any]] = {}
    hourly_market_metrics: dict[str, dict[str, float | None]] = {}
    # Calculate and expose the same 1h market regime/strength for every scanned
    # instrument, including the permanently monitored BTC and XAUT references.
    for symbol in sorted(signal_symbols):
        data = bundles.get(symbol, {})
        candles_1h = data.get("c1h") if data.get("reason") == "ok" else None
        if not candles_1h:
            hourly_market_metrics[symbol] = {"adx": None, "er": None, "hourly_score": None}
            display_metrics = daily_strength_metrics.setdefault(symbol, {})
            if isinstance(display_metrics, dict):
                display_metrics.update({
                    "market_regime": "نامشخص", "market_phase": "داده کافی نیست",
                    "trend_score": None, "range_score": None,
                })
            continue
        adx_series_1h = adx_values(candles_1h, ADX_LENGTH)
        adx_1h = adx_series_1h[-1] if adx_series_1h else None
        er_1h = _timeframe_efficiency_ratio(candles_1h, DAILY_STRENGTH_LENGTH)
        hourly_market_metrics[symbol] = {
            "adx": round(float(adx_1h), 2) if adx_1h is not None else None,
            "er": round(float(er_1h) * 100.0, 2) if er_1h is not None else None,
            "hourly_score": _daily_strength_score(float(adx_1h), float(er_1h))
                if adx_1h is not None and er_1h is not None else None,
        }
        try:
            phase = analyze_hourly_market_phase(candles_1h)
            hourly_market_metrics[symbol].update({
                "market_regime": phase.get("regime"),
                "market_phase": phase.get("phase"),
                "trend_score": phase.get("trend_score"),
                "range_score": phase.get("range_score"),
            })
            display_metrics = daily_strength_metrics.setdefault(symbol, {})
            if isinstance(display_metrics, dict):
                display_metrics.update({
                    "market_regime": phase.get("regime"),
                    "market_phase": phase.get("phase"),
                    "trend_score": phase.get("trend_score"),
                    "range_score": phase.get("range_score"),
                })
        except Exception as exc:
            LOG.warning("1h market direction/strength unavailable for symbol %s: %s", symbol, exc)
            hourly_market_metrics[symbol].update({
                "market_regime": "نامشخص", "market_phase": "داده کافی نیست",
                "trend_score": None, "range_score": None,
            })
            display_metrics = daily_strength_metrics.setdefault(symbol, {})
            if isinstance(display_metrics, dict):
                display_metrics.update({
                    "market_regime": "نامشخص", "market_phase": "داده کافی نیست",
                    "trend_score": None, "range_score": None,
                })

    stage_counts = {
        "by_market": {"SPOT": {}, "FUTURES": {}},
        "symbol_impulse_1h_rejected": 0, "symbol_macd_crossover_windows_rejected": 0,
        "btc_macd_1h_rejected": 0, "hourly_exhaustion_rejected": 0,
        "hourly_late_trend_rejected": 0, "exhaustion_rejected": 0,
        "sqzmom5_events": 0, "sqzmom5_rejected": 0, "adx_rejected": 0,
        "rsi_rejected": 0, "macd_5m_slope_rejected": 0,
        "macd_5m_slope_confirmed": 0, "cooldown_blocked": 0,
        **{key + suffix: 0 for key in (
            "impulse_1h", "crossover", "btc_macd_1h", "hourly_exhaustion",
            "hourly_late_trend", "exhaustion_15m", "sqzmom5", "adx", "rsi",
            "macd_5m_slope"
        ) for suffix in ("_input", "_passed")},
        "final1m_input": 0, "cooldown_input": 0, "cooldown_passed": 0,
        "btc_technical_rating_4h_passed": 0,
        "final1m_waiting": 0, "final1m_confirmed": 0, "final1m_rejected": 0,
        "btc_technical_rating_4h_rejected": 0,
        "btc_technical_rating_4h_unavailable": 0,
        "data_errors": errors, "symbols_scanned": len(symbols),
        "spot_symbols_scanned": len(spot_symbols), "futures_symbols_scanned": len(futures_symbols),
    }

    # SMC reports and chart overlays run independently. They do not authorize
    # or constrain the 7.97 signal engine.
    final_candidates: dict[str, dict[str, Any]] = {}
    btc_bundle = bundles.get(btc_symbol, {})
    btc_c1h = btc_bundle.get("c1h", []) if btc_bundle.get("reason") == "ok" else []
    btc_macd_1h_direction = macd_line_slope_direction(btc_c1h, INTERVAL_1H_MS)

    # Every symbol advances through the same strictly sequential filter chain.
    for symbol, data in bundles.items():
        if symbol not in signal_symbols or data.get("reason") != "ok":
            continue

        # FILTER 1 — every valid bundle enters here and nowhere else.
        _record_funnel_count(stage_counts, "impulse_1h_input", market_types.get(symbol, "FUTURES"))
        direction = str(data.get("macd_1h_direction") or "").upper()
        if direction not in ("BUY", "SELL"):
            _record_funnel_count(stage_counts, "symbol_impulse_1h_rejected", market_types.get(symbol, "FUTURES"))
            continue
        _record_funnel_count(stage_counts, "impulse_1h_passed", market_types.get(symbol, "FUTURES"))

        # FILTER 2 — only FILTER 1 passers enter.
        _record_funnel_count(stage_counts, "crossover_input", market_types.get(symbol, "FUTURES"))
        crossover_age_1h = standard_macd_crossover_age(
            data.get("c1h") or [], direction, INTERVAL_1H_MS, opportunity_bars=5
        )
        crossover_age_15m = standard_macd_crossover_age(
            data.get("c15") or [], direction, INTERVAL_15M_MS, opportunity_bars=10
        )
        if crossover_age_1h is None and crossover_age_15m is None:
            _record_funnel_count(stage_counts, "symbol_macd_crossover_windows_rejected", market_types.get(symbol, "FUTURES"))
            continue
        _record_funnel_count(stage_counts, "crossover_passed", market_types.get(symbol, "FUTURES"))

        # FILTER 3 — only FILTER 2 passers enter.
        _record_funnel_count(stage_counts, "btc_macd_1h_input", market_types.get(symbol, "FUTURES"))
        if btc_macd_1h_direction != direction:
            _record_funnel_count(stage_counts, "btc_macd_1h_rejected", market_types.get(symbol, "FUTURES"))
            continue
        _record_funnel_count(stage_counts, "btc_macd_1h_passed", market_types.get(symbol, "FUTURES"))

        # FILTER 5 — reject late/exhausted moves on the symbol's 1h and 15m.
        c1h = data.get("c1h") or []
        c15 = data.get("c15") or []
        phase = analyze_hourly_market_phase(c1h)
        _record_funnel_count(stage_counts, "hourly_exhaustion_input", market_types.get(symbol, "FUTURES"))
        if hourly_trend_exhaustion_blocks_signal(c1h, direction):
            _record_funnel_count(stage_counts, "hourly_exhaustion_rejected", market_types.get(symbol, "FUTURES"))
            continue
        _record_funnel_count(stage_counts, "hourly_exhaustion_passed", market_types.get(symbol, "FUTURES"))
        _record_funnel_count(stage_counts, "hourly_late_trend_input", market_types.get(symbol, "FUTURES"))
        if hourly_late_trend_blocks_signal(c1h, direction):
            _record_funnel_count(stage_counts, "hourly_late_trend_rejected", market_types.get(symbol, "FUTURES"))
            LOG.info("1h late-trend warning filter rejected: %s %s flags=%s",
                     symbol, direction, hourly_late_trend_flags(c1h, direction))
            continue
        _record_funnel_count(stage_counts, "hourly_late_trend_passed", market_types.get(symbol, "FUTURES"))
        _record_funnel_count(stage_counts, "exhaustion_15m_input", market_types.get(symbol, "FUTURES"))
        if exhaustion_blocks_signal(c15, direction):
            _record_funnel_count(stage_counts, "exhaustion_rejected", market_types.get(symbol, "FUTURES"))
            continue
        _record_funnel_count(stage_counts, "exhaustion_15m_passed", market_types.get(symbol, "FUTURES"))

        # SQZMOM 15m is calculated for chart/report visualization only; it is not a signal gate.

        # FILTER 6 — a fresh direction-matching SQZMOM turn in the six latest
        # closed 5m candles; only a newly observed turn can create a candidate.
        _record_funnel_count(stage_counts, "sqzmom5_input", market_types.get(symbol, "FUTURES"))
        c5 = data.get("c5") or []
        historical_turn = _find_recent_sqzmom_turn(
            sqzmom_histogram(c5), [int(c.time) for c in c5],
            direction, now_ms, lookback=6
        )
        if historical_turn is None:
            _record_funnel_count(stage_counts, "sqzmom5_rejected", market_types.get(symbol, "FUTURES"))
            continue
        turn_direction, pattern, candle_time = historical_turn
        previous_time = int(last_sqzmom5_turn.get(symbol, 0) or 0)
        if turn_direction != direction or candle_time <= previous_time:
            _record_funnel_count(stage_counts, "sqzmom5_rejected", market_types.get(symbol, "FUTURES"))
            continue
        last_sqzmom5_turn[symbol] = candle_time
        _record_funnel_count(stage_counts, "sqzmom5_events", market_types.get(symbol, "FUTURES"))
        _record_funnel_count(stage_counts, "sqzmom5_passed", market_types.get(symbol, "FUTURES"))

        # FILTER 7 — ADX 5m and 15m. Market phase only adjusts the early-trend
        # ADX threshold; market regime itself is not a separate rejection gate.
        _record_funnel_count(stage_counts, "adx_input", market_types.get(symbol, "FUTURES"))
        a5s, a15s = adx_values(c5), adx_values(c15)
        if _adx_gate_blocks_signal(a5s, a15s, phase):
            _record_funnel_count(stage_counts, "adx_rejected", market_types.get(symbol, "FUTURES"))
            continue
        _record_funnel_count(stage_counts, "adx_passed", market_types.get(symbol, "FUTURES"))

        # FILTER 8 — only ADX passers enter.
        _record_funnel_count(stage_counts, "rsi_input", market_types.get(symbol, "FUTURES"))
        if data.get("rsi_1h") is None or _rsi_is_fatigued(data.get("rsi_1h"), direction):
            _record_funnel_count(stage_counts, "rsi_rejected", market_types.get(symbol, "FUTURES"))
            LOG.info("Signal rejected permanently by 1h RSI: %s %s RSI=%s",
                     symbol, direction, data.get("rsi_1h"))
            continue
        _record_funnel_count(stage_counts, "rsi_passed", market_types.get(symbol, "FUTURES"))

        # FILTER 9 — standard 5m MACD main-line slope must agree.
        _record_funnel_count(stage_counts, "macd_5m_slope_input", market_types.get(symbol, "FUTURES"))
        if not macd_line_slope_confirms(c5, direction, SQZ_INTERVAL_MS):
            _record_funnel_count(stage_counts, "macd_5m_slope_rejected", market_types.get(symbol, "FUTURES"))
            LOG.info("5m MACD main-line slope rejected: %s %s", symbol, direction)
            continue
        _record_funnel_count(stage_counts, "macd_5m_slope_confirmed", market_types.get(symbol, "FUTURES"))
        _record_funnel_count(stage_counts, "macd_5m_slope_passed", market_types.get(symbol, "FUTURES"))

        final_candidates[symbol] = {
            "symbol": symbol,
            "direction": direction,
            "market_type": market_types.get(symbol, market_type_for_symbol(symbol)),
            "sqzmom5_pattern": pattern,
            "candle_time": candle_time,
            "change1h": change_1h(c15),
            "hourly_macd_crossover_age": (
                crossover_age_1h if crossover_age_1h is not None else crossover_age_15m
            ),
            "rsi_1h": data.get("rsi_1h"),
            "market_regime": phase.get("regime"),
            "market_phase": phase.get("phase"),
        }

    # FILTER 10 — final closed 1m Impulse MACD MD main-line slope confirmation.
    # Cooldown is deliberately later, after this final technical confirmation.
    aligned_signals = list(final_candidates.values())
    for candidate in aligned_signals:
        symbol = str(candidate.get("symbol", "")).upper()
        direction = str(candidate.get("direction", "")).upper()
        existing = pending_final_1m.get(symbol)
        pending_now = int(time.time() * 1000)
        if (isinstance(existing, dict)
                and str(existing.get("direction", "")).upper() == direction
                and int(existing.get("expires_at", 0) or 0) > pending_now):
            existing["candidate"] = candidate
        else:
            pending_final_1m[symbol] = {
                "direction": direction,
                "created_at": pending_now,
                "expires_at": pending_now + PENDING_FINAL_IMPULSE_MS,
                "candidate": candidate,
                "confirmed_at": None,
                "signal_price": None,
            }

    final_signals = []
    fresh_final1m_symbols = set(final_candidates)
    for symbol, entry in list(pending_final_1m.items()):
        if not isinstance(entry, dict):
            _record_funnel_count(stage_counts, "final1m_input", market_types.get(symbol, "FUTURES"))
            _record_funnel_count(
                stage_counts,
                "final1m_fresh_input" if symbol in fresh_final1m_symbols else "final1m_carryover_input",
                market_types.get(symbol, "FUTURES"),
            )
            pending_final_1m.pop(symbol, None)
            _record_funnel_count(stage_counts, "final1m_rejected", market_types.get(symbol, "FUTURES"))
            continue
        if symbol not in signal_symbols:
            continue
        _record_funnel_count(stage_counts, "final1m_input", market_types.get(symbol, "FUTURES"))
        _record_funnel_count(
            stage_counts,
            "final1m_fresh_input" if symbol in fresh_final1m_symbols else "final1m_carryover_input",
            market_types.get(symbol, "FUTURES"),
        )
        direction = str(entry.get("direction", "")).upper()
        candidate = entry.get("candidate")
        if direction not in ("BUY", "SELL") or not isinstance(candidate, dict):
            pending_final_1m.pop(symbol, None)
            _record_funnel_count(stage_counts, "final1m_rejected", market_types.get(symbol, "FUTURES"))
            continue
        completion_deadline = int(entry.get("expires_at", 0) or 0)
        if completion_deadline <= 0 or int(time.time() * 1000) >= completion_deadline:
            pending_final_1m.pop(symbol, None)
            _record_funnel_count(stage_counts, "final1m_rejected", market_types.get(symbol, "FUTURES"))
            LOG.info("Final 1m confirmation queue expired after its 60-minute window: %s %s", symbol, direction)
            continue
        confirmed_at = entry.get("confirmed_at")
        signal_price = entry.get("signal_price")
        # Recover legacy/interrupted queue entries that already have a confirmation
        # timestamp but lost the matching execution price before state persistence.
        if confirmed_at is None or signal_price is None:
            try:
                candles_1m = fetch_candles(symbol, "1m", INTERVAL_1M_MS)
                if len(candles_1m) < IMPULSE_LENGTH + IMPULSE_SIGNAL_LENGTH + 2 or candle_is_stale(candles_1m[-1], INTERVAL_1M_MS):
                    _record_funnel_count(stage_counts, "final1m_waiting", market_types.get(symbol, "FUTURES"))
                    continue
                md_1m, signal_1m = impulse_macd_series(candles_1m)
                if confirmed_at is None:
                    confirmed_at = _impulse_1m_direction_confirmation_time(
                        candles_1m, md_1m, signal_1m, direction,
                        int(entry.get("created_at", now_ms) or now_ms), int(time.time() * 1000),
                    )
                    if confirmed_at is None:
                        _record_funnel_count(stage_counts, "final1m_waiting", market_types.get(symbol, "FUTURES"))
                        latest_direction = impulse_direction_from_values(md_1m, signal_1m, candles_1m[-1].close)
                        LOG.info("Final 1m Impulse MACD direction still pending: %s %s latest=%s",
                                 symbol, direction, latest_direction or "NEUTRAL")
                        continue
                confirmed_at = int(confirmed_at)
                if 0 < confirmed_at < 100_000_000_000:
                    confirmed_at *= 1000
                matching = next((bar for bar in candles_1m
                                 if int(bar.time) + INTERVAL_1M_MS == confirmed_at), None)
                if matching is None:
                    _record_funnel_count(stage_counts, "final1m_waiting", market_types.get(symbol, "FUTURES"))
                    LOG.warning("Confirmed 1m candle not present for %s at %s; retaining pending signal",
                                symbol, confirmed_at)
                    continue
                signal_price = float(matching.close)
                if not math.isfinite(signal_price) or signal_price <= 0:
                    _record_funnel_count(stage_counts, "final1m_waiting", market_types.get(symbol, "FUTURES"))
                    LOG.warning("Invalid confirmed 1m close for %s at %s; retaining pending signal",
                                symbol, confirmed_at)
                    continue
                entry["confirmed_at"] = confirmed_at
                entry["signal_price"] = signal_price
                LOG.info("Final 1m Impulse MACD confirmation price secured: %s %s at %s price=%s",
                         symbol, direction, confirmed_at, signal_price)
            except Exception as exc:
                _record_funnel_count(stage_counts, "final1m_waiting", market_types.get(symbol, "FUTURES"))
                LOG.warning("Final 1m Impulse check unavailable for %s; keep waiting: %s", symbol, exc)
                continue
        try:
            confirmed_at = int(confirmed_at)
            signal_price = float(signal_price)
        except (TypeError, ValueError, OverflowError):
            _record_funnel_count(stage_counts, "final1m_waiting", market_types.get(symbol, "FUTURES"))
            LOG.warning("Final signal missing timestamp/price; retaining pending entry: %s", symbol)
            continue
        if (not math.isfinite(signal_price) or signal_price <= 0 or confirmed_at <= 0
                or confirmed_at > completion_deadline):
            pending_final_1m.pop(symbol, None)
            _record_funnel_count(stage_counts, "final1m_rejected", market_types.get(symbol, "FUTURES"))
            LOG.warning("Final signal has invalid timestamp/price; discarding invalid pending entry: %s", symbol)
            continue
        candidate["confirmed_at"] = confirmed_at
        candidate["signal_price"] = signal_price
        final_signals.append(candidate)
        # Confirmation is a one-shot transition: consume the 1m queue entry
        # immediately so the same signal cannot be emitted again next cycle.
        pending_final_1m.pop(symbol, None)
        _record_funnel_count(stage_counts, "final1m_confirmed", market_types.get(symbol, "FUTURES"))

    # FILTER 11 — per-symbol cooldown is checked only after final 1m confirmation.
    signals_before_cooldown = list(final_signals)
    final_signals = _filter_signals_by_cooldown(final_signals, cooldowns)
    cooldown_passed_symbols = {str(item.get("symbol", "")).upper() for item in final_signals}
    for item in signals_before_cooldown:
        sym = str(item.get("symbol", "")).upper()
        mkt = market_types.get(sym, "FUTURES")
        _record_funnel_count(stage_counts, "cooldown_input", mkt)
        _record_funnel_count(stage_counts, "cooldown_passed" if sym in cooldown_passed_symbols else "cooldown_blocked", mkt)

    # FILTER 12 — the final signal gate: BTC 4h Overall Technical Rating.
    # It is calculated once per cycle from closed 4h BTC candles and applied
    # to every signal after all symbol-specific confirmations and cooldown.
    btc4h_input_signals = list(final_signals)
    for item in btc4h_input_signals:
        _record_funnel_count(stage_counts, "btc_technical_rating_4h_input",
                             market_types.get(str(item.get("symbol", "")).upper(), "FUTURES"))
    btc_4h_technical_rating = "N/A"
    if final_signals:
        try:
            btc_4h_candles = fetch_candles(btc_symbol, "4h", 4 * 60 * 60 * 1000)
            btc_bundle = bundles.setdefault(btc_symbol, {})
            btc_bundle["c4h"] = btc_4h_candles
            if (len(btc_4h_candles) >= 260
                    and btc_4h_candles
                    and not candle_is_stale(btc_4h_candles[-1], 4 * 60 * 60 * 1000)):
                btc_4h_technical_rating = calculate_technical_rating(btc_4h_candles)
            else:
                LOG.warning("Final BTC 4h Technical Rating unavailable: insufficient or stale closed candles (%d)",
                            len(btc_4h_candles))
        except Exception as exc:
            LOG.warning("Final BTC 4h Technical Rating fetch/calculation failed: %s", exc)

        if btc_4h_technical_rating not in ("BUY", "SELL", "NEUTRAL"):
            for item in final_signals:
                _record_funnel_count(stage_counts, "btc_technical_rating_4h_unavailable",
                                     market_types.get(str(item.get("symbol", "")).upper(), "FUTURES"))
            LOG.warning("All final signals rejected: BTC 4h Technical Rating is unavailable")
            final_signals = []
            stage_counts["btc_technical_rating_4h_passed"] = 0
        else:
            passed_btc_4h = []
            for item in final_signals:
                direction = str(item.get("direction", "")).upper()
                if _btc_4h_technical_rating_blocks_signal(direction, btc_4h_technical_rating):
                    _record_funnel_count(
                        stage_counts, "btc_technical_rating_4h_rejected",
                        market_types.get(str(item.get("symbol", "")).upper(), "FUTURES"),
                    )
                    LOG.info("Final signal rejected by BTC 4h Technical Rating: %s %s BTC_4H=%s",
                             item.get("symbol"), direction, btc_4h_technical_rating)
                    continue
                item["btc_technical_rating_4h"] = btc_4h_technical_rating
                passed_btc_4h.append(item)
            final_signals = passed_btc_4h
            for item in final_signals:
                _record_funnel_count(stage_counts, "btc_technical_rating_4h_passed",
                                     market_types.get(str(item.get("symbol", "")).upper(), "FUTURES"))
            LOG.info("Final BTC 4h Technical Rating gate: rating=%s passed=%d rejected=%d",
                     btc_4h_technical_rating, len(final_signals),
                     stage_counts["btc_technical_rating_4h_rejected"])

    # No SMC authorization is consulted here: SMC reporting is independent.
    # BTC ADX/ER remain informational; BTC 1h MACD direction is the explicit filter 3.
    btc_bundle_for_gate = bundles.get(btc_symbol)
    btc_c15_for_gate = (btc_bundle_for_gate.get("c15")
                        if isinstance(btc_bundle_for_gate, dict)
                        and btc_bundle_for_gate.get("reason") == "ok" else None)
    btc_adx_series = adx_values(btc_c15_for_gate) if btc_c15_for_gate else []
    btc_adx_15m = btc_adx_series[-1] if btc_adx_series else None
    btc_er_15m = _timeframe_efficiency_ratio(btc_c15_for_gate) if btc_c15_for_gate else None

    # The legacy 15m pending queue was removed; SQZMOM 15m is informational only.
    stage_counts["pending_15m"] = 0
    stage_counts["pending_final1m"] = sum(
        1 for entry in pending_final_1m.values()
        if isinstance(entry, dict) and entry.get("confirmed_at") is None
    )
    stage_counts["data_errors"] = errors
    stage_counts["final_signals"] = len(final_signals)
    for market in ("SPOT", "FUTURES"):
        market_symbols = [symbol for symbol in symbols if market_types.get(symbol) == market]
        market_errors = sum(
            1 for symbol in market_symbols
            if bundles.get(symbol, {}).get("reason") != "ok"
        )
        market_bucket = stage_counts["by_market"].setdefault(market, {})
        market_bucket["symbols_scanned"] = len(market_symbols)
        market_bucket["data_errors"] = market_errors
    stage_counts["filter_flow"] = [
        {"stage": label, "input": entered, "rejected": rejected,
         "passed": passed, "waiting": waiting}
        for label, entered, rejected, passed, waiting in _sequential_filter_flow(stage_counts)
    ]
    stage_counts["filter_flow_by_market"] = {
        market: [
            {"stage": label, "input": entered, "rejected": rejected,
             "passed": passed, "waiting": waiting}
            for label, entered, rejected, passed, waiting
            in _sequential_filter_flow(stage_counts, market)
        ]
        for market in ("SPOT", "FUTURES")
    }
    validation_errors: list[str] = []
    market_validation: dict[str, list[str]] = {}
    for market in ("SPOT", "FUTURES"):
        market_bucket = stage_counts["by_market"].get(market, {})
        market_flow = _sequential_filter_flow(stage_counts, market)
        problems = _validate_filter_funnel(market_flow, market_bucket)
        market_validation[market] = problems
        validation_errors.extend(f"{market}: {problem}" for problem in problems)
    aggregate_problems = _validate_filter_funnel(
        _sequential_filter_flow(stage_counts), stage_counts
    )
    validation_errors.extend(f"TOTAL: {problem}" for problem in aggregate_problems)
    stage_counts["filter_flow_validation"] = {
        "status": "PASS" if not validation_errors else "FAIL",
        "errors": validation_errors,
        "by_market": market_validation,
    }
    if validation_errors:
        LOG.error("Filter funnel reconciliation FAILED: %s", " | ".join(validation_errors))
    else:
        LOG.info("Filter funnel reconciliation PASSED for Spot, Futures and total scan.")
    scanner_state["last_cycle_filter_rejections"] = dict(stage_counts)
    scanner_state["last_cycle_filter_rejections_at_ms"] = now_ms
    LOG.info("Signal pipeline this cycle: %s", stage_counts)
    # Use a separate visibility marker so the one-time status report is resent
    # once after changing delivery order; preserve the older state marker.
    initial_status_report_sent = scanner_state.get("initial_status_report_visible_sent") is True
    if not _should_send_report(final_signals, initial_status_report_sent, manual_report):
        scanner_state["signal_cooldowns_until"] = cooldowns
        scanner_state["pending_rsi_fatigue"] = pending_rsi
        scanner_state["pending_final_impulse1m"] = pending_final_1m
        scanner_state["last_initial_sqzmom5_candle"] = last_initial
        save_state(state)
        LOG.info("No final BUY/SELL signals after initial report; Telegram report suppressed.")
        return 0
    if not final_signals:
        if manual_report:
            LOG.info("Manual report requested: preparing full status report without requiring BUY/SELL signals.")
        else:
            LOG.info("First-run initialization: preparing one full-market status report without signal entries.")
    btc_data = bundles.get(btc_symbol)
    if not btc_data or btc_data.get("reason") != "ok":
        LOG.warning("BTC data unavailable: continuing all symbol signal processing without BTC priority")
        btc_data = {"reason":"unavailable", "macd_30m_direction":None,
                    "macd_5m_direction":"N/A", "rsi_1h":None,
                    "sqz15_previous":None, "sqz15_latest":None, "sqz15_slope":"N/A"}
    btc_data["adx_15m"] = btc_adx_15m
    btc_data["er_15m"] = btc_er_15m
    btc_data["macd_1h_filter_direction"] = macd_line_slope_direction(
        btc_data.get("c1h") or [], INTERVAL_1H_MS
    ) or "N/A"
    btc_macd_direction = btc_data.get("macd_30m_direction")
    for item in final_signals:
        item["market_type"] = market_types.get(str(item.get("symbol", "")).upper(),
                                               market_type_for_symbol(item.get("symbol", "")))
    # Collect per-symbol snapshots first; daily-change sorting must run only
    # after change24h has been populated for every confirmed signal.
    ordered = list(final_signals)
    # Always collect the six-timeframe report-only indicators for every confirmed signal,
    # including when the report was requested manually. These values never gate signals.
    for item in ordered:
        symbol = str(item.get("symbol", "")).upper()
        symbol_bundle = bundles.get(symbol, {})
        try:
            signal_ratings, signal_macd = fetch_signal_reporting_indicators(symbol, symbol_bundle)
        except Exception as exc:
            LOG.warning("Signal technical detail collection failed for %s: %s", symbol, exc)
            signal_ratings = {tf: "N/A" for tf in ("5m", "15m", "30m", "1h", "4h", "1d")}
            signal_macd = dict(signal_ratings)
        item["report_technical_ratings"] = signal_ratings
        item["report_impulse_macd"] = signal_macd
        item["change1h"] = _change_over_closed_bars(symbol_bundle.get("c1h", []), 1, INTERVAL_1H_MS)
        item["change24h"] = _change_over_closed_bars(symbol_bundle.get("c1h", []), 24, INTERVAL_1H_MS)
        item["change7d"] = _change_over_closed_bars(symbol_bundle.get("c1d", []), 7, DAILY_INTERVAL_MS)
        try:
            hourly_candles = symbol_bundle.get("c1h")
            if (not hourly_candles or len(hourly_candles) < 80
                    or candle_is_stale(hourly_candles[-1], INTERVAL_1H_MS)):
                refreshed_hourly = fetch_candles(symbol, "1h", INTERVAL_1H_MS)
                if refreshed_hourly:
                    hourly_candles = refreshed_hourly
                    symbol_bundle["c1h"] = refreshed_hourly
            item["report_hourly_phase"] = analyze_hourly_market_phase(hourly_candles or [])
        except Exception as exc:
            LOG.warning("1H market phase analysis failed for %s: %s", symbol, exc)
            item["report_hourly_phase"] = {
                "regime": "نامشخص", "phase": "نامشخص",
                "trend_score": None, "range_score": None,
                "macd_event": "بدون داده کافی", "detail": "خطا در تحلیل",
            }
        item["report_trend_label"] = has_recent_aligned_hourly_macd_crossover(
            hourly_candles or [], str(item.get("direction", "")).upper()
        )
    # BUY: positive strongest to zero, then negative nearest zero outward.
    # SELL: negative strongest to zero, then positive nearest zero outward.
    ordered = _ordered_signals(final_signals)
    # Persist confirmed signals after report snapshots are attached. Historical records
    # lacking snapshots stay N/A; current values are never backfilled into old signals.
    _append_confirmed_signals_to_daily_history(scanner_state, final_signals, today_tehran)
    save_state(state)

    # BTC 4h Technical Rating was already applied as the final signal gate.
    # This helper now supplies the remaining BTC reporting timeframes.
    btc_existing_ratings = fetch_technical_ratings(
        [btc_symbol], bundles
    ).get(btc_symbol, {})
    btc_report_ratings = fetch_btc_reporting_technical_ratings(
        btc_symbol, btc_data, btc_existing_ratings
    )

    # BTC reporting-only Impulse MACD timeframes and RSI warning.
    btc_macd_by_tf = {
        "5m": btc_data.get("macd_5m_direction", "N/A"),
        "15m": impulse_macd_direction(btc_data.get("c15") or []) or "N/A",
        "30m": btc_macd_direction or "N/A",
    }
    if btc_data.get("reason") == "ok":
        for tf, interval in (("1h",INTERVAL_1H_MS),("4h",4*60*60*1000),("1d",24*60*60*1000)):
            try:
                c = btc_data.get("c1h") if tf == "1h" else btc_data.get(f"c{tf}")
                if c is None:
                    c = fetch_candles(btc_symbol, tf, interval)
                btc_macd_by_tf[tf] = impulse_macd_direction(c) or "N/A"
            except Exception as exc:
                LOG.warning("BTC %s MACD report value unavailable: %s", tf, exc)
                btc_macd_by_tf[tf] = "N/A"
    else:
        btc_macd_by_tf.update({"1h":"N/A", "4h":"N/A", "1d":"N/A"})
    btc_data.update({f"macd_{tf}_direction":value for tf,value in btc_macd_by_tf.items()})

    # Signal reports are intentionally unnumbered; only Scanner 1 SMC reports
    # receive the Tehran-day sequential report number.
    message = build_report(
        0, btc_symbol, btc_data, ordered,
        btc_data.get("rsi_1h"), btc_report_ratings,
        daily_strength_metrics=daily_strength_metrics,
        daily_adx_er_ranks=daily_adx_er_ranks,
        xaut_symbol=XAUT_SYMBOL,
        xaut_data=bundles.get(XAUT_SYMBOL, {}),
        include_signal_technical_details=True,
    )
    if manual_report:
        message = (
            f"📋 گزارش دستی Scanner 7.97 | {datetime.now(REPORT_TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')} تهران\n"
            "وضعیت آخرین چرخه و جزئیات سیگنال‌های تأییدشده:\n\n"
            + message
        )
    today_tehran = datetime.now(REPORT_TIMEZONE).date().isoformat()
    previous_daily_count = (int(scanner_state.get("daily_signal_count", 0) or 0)
                            if scanner_state.get("daily_signal_count_tehran_date") == today_tehran else 0)
    projected_daily_count = len([item for item in scanner_state.get("daily_signal_history", []) if isinstance(item, dict) and _signal_history_key(item)[2] > 0 and datetime.fromtimestamp(_signal_history_key(item)[2] / 1000, tz=timezone.utc).astimezone(REPORT_TIMEZONE).date().isoformat() == today_tehran])
    if manual_report:
        message += "\n\nSignals recorded today (Tehran): " + str(projected_daily_count)
    # Build a non-duplicated projected daily history. Persist it before Telegram
    # delivery so a temporary Telegram failure cannot erase a newly issued signal.
    daily_history = scanner_state.get("daily_signal_history", [])
    if not isinstance(daily_history, list):
        daily_history = []
    # Keep only entries whose original issue timestamp belongs to today's Tehran date.
    projected_history = []
    for history_item in daily_history:
        if not isinstance(history_item, dict):
            continue
        try:
            history_stamp = int(history_item.get("signal_time_ms", history_item.get("confirmed_at", 0)) or 0)
            history_day = datetime.fromtimestamp(
                history_stamp / 1000, tz=timezone.utc
            ).astimezone(REPORT_TIMEZONE).date().isoformat() if history_stamp > 0 else None
            if history_day == today_tehran:
                projected_history.append(history_item)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    history_keys = {_signal_history_key(item) for item in projected_history if isinstance(item, dict)}
    for item in ordered:
        record = {
            "symbol": str(item.get("symbol", "")).upper(),
            "direction": str(item.get("direction", "")).upper(),
            "market_type": item.get("market_type") or market_type_for_symbol(item.get("symbol", "")),
            "signal_time_ms": int(item.get("confirmed_at", 0) or 0),
            "signal_price": item.get("signal_price"),
            "report_technical_ratings": item.get("report_technical_ratings", {}),
            "report_impulse_macd": item.get("report_impulse_macd", {}),
            "report_hourly_phase": item.get("report_hourly_phase", {}),
        }
        key = _signal_history_key(record)
        try:
            signal_day = datetime.fromtimestamp(key[2] / 1000, tz=timezone.utc).astimezone(REPORT_TIMEZONE).date().isoformat()
        except (ValueError, OverflowError, OSError):
            signal_day = None
        if key[0] and key[2] > 0 and signal_day == today_tehran:
            existing_record = next(
                (row for row in projected_history
                 if isinstance(row, dict) and _signal_history_key(row) == key),
                None,
            )
            if existing_record is None:
                projected_history.append(record)
                history_keys.add(key)
            else:
                existing_record.update({
                    "report_technical_ratings": record["report_technical_ratings"],
                    "report_impulse_macd": record["report_impulse_macd"],
                    "report_hourly_phase": record["report_hourly_phase"],
                })

    if manual_report:
        current_prices: dict[str, float | None] = {}
        history_symbols = sorted({str(item.get("symbol", "")).upper()
                                  for item in projected_history if isinstance(item, dict) and item.get("symbol")})
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            price_futures = {pool.submit(_fetch_latest_market_price, symbol): symbol
                             for symbol in history_symbols}
            for future in as_completed(price_futures):
                symbol = price_futures[future]
                try:
                    returned_symbol, price = future.result()
                    current_prices[returned_symbol] = price
                except Exception as exc:
                    current_prices[symbol] = None
                    LOG.warning("Manual-report current price skipped for %s: %s", symbol, exc)
        message += "\n\n" + _daily_signal_history_text(projected_history, current_prices)
        message += "\n\n" + _last_cycle_filter_report_text({
            "last_cycle_filter_rejections": stage_counts,
            "last_cycle_filter_rejections_at_ms": now_ms,
        })

    scanner_state["daily_signal_history_date_tehran"] = today_tehran
    scanner_state["daily_signal_history"] = projected_history
    scanner_state["last_cycle_filter_rejections"] = dict(stage_counts)
    scanner_state["last_cycle_filter_rejections_at_ms"] = now_ms
    save_state(state)

    if not ordered and not initial_status_report_sent:
        message = "🟦 INITIAL START / FULL MARKET STATUS REPORT — NO SIGNALS YET\n\n" + message

    # A manual report is a text-first operational report: do not delay its
    # filter funnel behind per-symbol chart uploads. Automatic reports retain
    # their existing independent BTC/XAUT/signal chart delivery.
    if manual_report:
        delivered = send_telegram(message)
    else:
        try:
            with tempfile.TemporaryDirectory(prefix="scanner797_charts_") as chart_dir:
                images: list[tuple[str,str]] = []
                # One identical five-panel composite for permanent BTC/XAUT status
                # and every signal symbol. The 1h price pane carries projected 15m SMC OBs.
                signal_by_symbol = {str(item["symbol"]).upper(): str(item.get("direction", "")).upper()
                                    for item in ordered}
                chart_symbols = [btc_symbol, XAUT_SYMBOL]
                chart_symbols.extend(str(item["symbol"]).upper() for item in ordered
                                     if str(item["symbol"]).upper() not in {btc_symbol.upper(), XAUT_SYMBOL})
                for chart_symbol in dict.fromkeys(chart_symbols):
                    direction = signal_by_symbol.get(chart_symbol.upper())
                    try:
                        safe_name = chart_symbol.replace("/", "_").replace(":", "_")
                        path = create_composite_symbol_chart(
                            chart_symbol, chart_dir, f"{safe_name}_five_panel.png", direction)
                        caption = (f"{chart_symbol} | 1h Price + 15m SMC | 1h RSI | 1h/15m/5m Impulse MACD"
                                   + (f" | {direction}" if direction in ("BUY", "SELL") else ""))
                        images.append((path, caption))
                    except Exception as exc:
                        # A failed chart for one symbol never suppresses other assets/signals.
                        LOG.warning("Five-panel chart skipped for %s; continuing report: %s",
                                    chart_symbol, exc)
                # SMC chart overlays are informational; Telegram delivery is independent.
                delivered = send_telegram_report_with_images(message, images)
        except Exception as exc:
            LOG.exception("Scanner 7.97 report/chart pipeline failed: %s", exc)
            delivered = False

    if delivered:
        sent_at_ms = int(time.time() * 1000)
        for item in ordered:
            symbol = str(item["symbol"]).upper()
            cooldowns[symbol] = sent_at_ms + SIGNAL_COOLDOWN_MS
            pending_final_1m.pop(symbol, None)
        scanner_state["daily_signal_history_date_tehran"] = today_tehran
        scanner_state["daily_signal_history"] = projected_history
        scanner_state["daily_signal_count_tehran_date"] = today_tehran
        scanner_state["daily_signal_count"] = projected_daily_count
        if not initial_status_report_sent:
            scanner_state["initial_status_report_sent"] = True
            scanner_state["initial_status_report_visible_sent"] = True
            LOG.info("INITIAL_STATUS_REPORT_VISIBLE_SENT: first-run report delivered after charts; future no-signal reports will be suppressed.")
        LOG.info("REPORT_SENT number=%s date_tehran=%s signals=%d pending_rsi=%d errors=%d",
                 report_number, report_date, len(ordered), len(pending_rsi), errors)
    else:
        LOG.warning("Report delivery incomplete; report counter and new cooldowns were not advanced")

    scanner_state["signal_cooldowns_until"] = cooldowns
    scanner_state["pending_rsi_fatigue"] = pending_rsi
    scanner_state["pending_final_impulse1m"] = pending_final_1m
    scanner_state["last_initial_sqzmom5_candle"] = last_initial
    save_state(state)
    if manual_report and not delivered:
        LOG.error("Manual report was not delivered; returning failure so the runner retries the full manual-report scan.")
        return 1
    return 0


# ---------------------------------------------------------------------------
# Small self-tests: run with `python scanner.py --self-test`.
# ---------------------------------------------------------------------------
def _self_test() -> None:
    global STATE_PATH
    flow_test_counts = {}
    flow_fixture = [
        ("impulse_1h", 20, 2, 18), ("crossover", 18, 3, 15),
        ("btc_macd_1h", 15, 4, 11), ("hourly_exhaustion", 11, 1, 10),
        ("hourly_late_trend", 10, 2, 8), ("exhaustion_15m", 8, 1, 7),
        ("sqzmom5", 7, 5, 2), ("adx", 2, 1, 1), ("rsi", 1, 0, 1),
        ("macd_5m_slope", 1, 0, 1),
    ]
    for key, entered, rejected, passed in flow_fixture:
        flow_test_counts[key + "_input"] = entered
        flow_test_counts[key + "_rejected"] = rejected
        flow_test_counts[key + "_passed"] = passed
    flow_test_counts.update({
        "final1m_input": 2, "final1m_fresh_input": 1,
        "final1m_carryover_input": 1, "final1m_rejected": 0,
        "final1m_confirmed": 1, "final1m_waiting": 1,
        "cooldown_input": 1, "cooldown_blocked": 0, "cooldown_passed": 1,
        "btc_technical_rating_4h_input": 1,
        "btc_technical_rating_4h_rejected": 0,
        "btc_technical_rating_4h_unavailable": 0,
        "btc_technical_rating_4h_passed": 1,
    })
    flow_test_counts["symbol_impulse_1h_rejected"] = 2
    flow_test_counts["symbol_macd_crossover_windows_rejected"] = 3
    flow_test_counts["exhaustion_rejected"] = 1
    flow_test = _sequential_filter_flow(flow_test_counts)
    assert flow_test[0] == ("Impulse MACD 1h", 20, 2, 18, 0)
    assert flow_test[6] == ("SQZMOM 5m", 7, 5, 2, 0)
    assert _validate_filter_funnel(flow_test, flow_test_counts) == []
    for index in range(1, 10):
        assert flow_test[index][1] == flow_test[index - 1][3]
    assert flow_test[10][1] == flow_test[10][2] + flow_test[10][3] + flow_test[10][4]
    assert flow_test[11][1] == flow_test[10][3]
    assert flow_test[12][1] == flow_test[11][3]

    # Rejected candidates cannot be counted as the next filter's input.
    broken_fixture = dict(flow_test_counts)
    broken_fixture["crossover_input"] += 1
    assert any("previous output" in problem
               for problem in _validate_filter_funnel(
                   _sequential_filter_flow(broken_fixture), broken_fixture))

    # Spot and Futures are separate full funnels, not merged or estimated.
    market_flow_test = {"by_market": {"SPOT": {}, "FUTURES": {}}}
    for market, multiplier in (("SPOT", 1), ("FUTURES", 2)):
        for key, value in flow_test_counts.items():
            if isinstance(value, int) and value > 0:
                _record_funnel_count(market_flow_test, key, market, value * multiplier)
    spot_bucket = market_flow_test["by_market"]["SPOT"]
    futures_bucket = market_flow_test["by_market"]["FUTURES"]
    spot_flow = _sequential_filter_flow(market_flow_test, "SPOT")
    futures_flow = _sequential_filter_flow(market_flow_test, "FUTURES")
    assert spot_flow[0] == ("Impulse MACD 1h", 20, 2, 18, 0)
    assert futures_flow[0] == ("Impulse MACD 1h", 40, 4, 36, 0)
    assert _validate_filter_funnel(spot_flow, spot_bucket) == []
    assert _validate_filter_funnel(futures_flow, futures_bucket) == []
    broken_market = dict(spot_bucket)
    broken_market["final1m_fresh_input"] += 1
    assert _validate_filter_funnel(spot_flow, broken_market)

    report_flows = {
        market: [
            {"stage": label, "input": entered, "rejected": rejected,
             "passed": passed, "waiting": waiting}
            for label, entered, rejected, passed, waiting in flow
        ]
        for market, flow in (("SPOT", spot_flow), ("FUTURES", futures_flow))
    }
    funnel_report = _last_cycle_filter_report_text({
        "last_cycle_filter_rejections": {
            "symbols_scanned": 60, "data_errors": 0,
            "spot_symbols_scanned": 20, "futures_symbols_scanned": 40,
            "by_market": market_flow_test["by_market"],
            "filter_flow_by_market": report_flows,
            "filter_flow_validation": {"status": "PASS", "errors": []},
        }
    })
    assert "Impulse MACD 1h | 20 | 2 | 18" in funnel_report
    assert "اعتبارسنجی زنجیره فیلترها: PASS" in funnel_report
    assert "\\n" not in funnel_report and "\n" in funnel_report
    # Backfill examines the six latest closed candles available at activation,
    # including the latest closed candle rather than excluding it by trigger time.
    hist=[None,None,3.0,2.0,1.0,2.0,3.0,4.0,3.0,2.0,3.0]
    stamps=[i*SQZ_INTERVAL_MS for i in range(len(hist))]
    assert _find_recent_sqzmom_turn(hist,stamps,"BUY",7*SQZ_INTERVAL_MS,lookback=6) == (
        "BUY",["DOWN","VALLEY","UP"],10*SQZ_INTERVAL_MS
    )
    assert _find_recent_sqzmom_turn(hist,stamps,"SELL",7*SQZ_INTERVAL_MS,lookback=6) == (
        "SELL",["UP","PEAK","DOWN"],8*SQZ_INTERVAL_MS
    )
    assert _find_recent_sqzmom_turn(hist,stamps,"BUY",4*SQZ_INTERVAL_MS,lookback=1) == (
        "BUY",["DOWN","VALLEY","UP"],10*SQZ_INTERVAL_MS
    )
    assert sqzmom_direction_from_line([2.0, 1.0, 2.0]) == "BUY"
    assert sqzmom_direction_from_line([-2.0, -1.0, -2.0]) == "SELL"
    assert sqzmom_direction_from_line([4.0, 3.0, 3.0, 3.5]) == "BUY"
    assert sqzmom_direction_from_line([5.0, 4.0, 5.0, 6.0]) is None
    assert sqzmom_direction_from_line([1.0, 2.0, 2.0, 1.5]) == "SELL"
    assert sqzmom_direction_from_line([2.0, 1.0, 0.5]) is None
    assert sqzmom_direction_from_line([-2.0, -1.0, -0.5]) is None
    assert sqzmom_direction_from_line([4.0, 3.0, 2.0, 1.0]) is None
    assert _impulse_15m_confirms("BUY", "BUY")
    assert _impulse_15m_confirms("SELL", "SELL")
    assert not _impulse_15m_confirms("N/A", "BUY")
    assert not _impulse_15m_confirms("SELL", "BUY")
    # Impulse confirmation is position-based; zero/equality bars are skipped, no crossover required.
    assert impulse_direction_from_values([2.0, 2.2, -2.4], [1.0, 1.1, -1.2], 100.0) == "SELL"
    assert impulse_direction_from_values([-2.0, -2.2, 2.4], [-1.0, -1.1, 1.2], 100.0) == "BUY"
    assert impulse_direction_from_values([2.0, 2.2, 2.4], [1.0, 1.1, 1.2], 100.0) == "BUY"
    assert impulse_direction_from_values([1.0, 0.0, 2.0, 3.0], [0.5, 0.1, 2.0, 4.0], 100.0) == "SELL"
    assert impulse_direction_from_values([1.0, 0.0, 2.0], [0.5, 0.1, 1.0], 100.0) == "BUY"
    assert impulse_direction_from_values([1.0, 1.1, 1.2], [1.0, 1.1, 1.2], 100.0) is None
    assert impulse_direction_from_values([1.0, 1.1, 1.2], [0.0, 0.4, 0.0], 100.0) == "BUY"
    assert impulse_macd_transition_markers(
        [1.0, 0.0, 2.0, -2.0, -3.0, 4.0],
        [0.5, 0.1, 2.0, -1.0, -2.0, 3.0],
    ) == [(3, "SELL"), (5, "BUY")]
    # LazyBear ZLEMA is EMA(src) + (EMA(src) - EMA(EMA(src))).
    zsource = [1.0, 2.0, 3.0, 4.0, 5.0]
    e1 = ema(zsource, 4)
    e2 = ema([float(value) for value in e1], 4)
    assert zlema(zsource, 4) == [2.0 * float(a) - float(b) for a, b in zip(e1, e2)]
    synthetic = [Candle(i * 1_800_000, 100+i, 102+i, 99+i, 101+i) for i in range(120)]
    range_test = [Candle(i * INTERVAL_1H_MS, 100+math.sin(i*0.8), 101+math.sin(i*0.8), 99+math.sin(i*0.8), 100+math.sin(i*0.8), 100) for i in range(120)]
    range_phase = analyze_hourly_market_phase(range_test)
    assert 0 <= range_phase["range_score"] <= 100
    assert range_phase["regime"] in ("رنج", "روند صعودی", "روند نزولی", "گذار / بدون جهت معتبر", "نامشخص")
    assert compact_hourly_market_label({"regime":"روند صعودی","phase":"ابتدای روند","trend_score":75}) == "صعودی - ابتدای روند"
    assert compact_hourly_market_label({"regime":"روند نزولی","phase":"انتهای روند / احتمال فرسودگی","trend_score":55}) == "نزولی - انتهای روند"
    assert hourly_trend_exhaustion_blocks_signal(
        range_test, "BUY"
    ) is False  # range/unknown regimes must not be mistaken for an exhausted uptrend
    exhausted_up = {"regime":"روند صعودی","phase":"انتهای روند / احتمال فرسودگی"}
    exhausted_down = {"regime":"روند نزولی","phase":"انتهای روند / احتمال فرسودگی"}
    assert _hourly_phase_blocks_signal(exhausted_up, "BUY")
    assert not _hourly_phase_blocks_signal(exhausted_up, "SELL")
    assert _hourly_phase_blocks_signal(exhausted_down, "SELL")
    assert not _hourly_phase_blocks_signal(exhausted_down, "BUY")
    assert not _hourly_phase_blocks_signal(
        {"regime":"روند صعودی","phase":"میانه روند"}, "BUY"
    )
    # Early directional trends are accepted; the opposite direction is not.
    assert not _market_phase_blocks_signal({"regime":"روند صعودی","phase":"ابتدای روند"}, "BUY")
    assert _market_phase_blocks_signal({"regime":"روند صعودی","phase":"ابتدای روند"}, "SELL")
    assert not _market_phase_blocks_signal({"regime":"روند نزولی","phase":"ابتدای روند"}, "SELL")
    assert not _market_phase_blocks_signal({"regime":"روند صعودی","phase":"میانه روند"}, "BUY")
    assert _market_phase_blocks_signal({"regime":"رنج","phase":"بازار خنثی"}, "BUY")
    assert _market_phase_blocks_signal({"regime":"گذار / بدون جهت معتبر","phase":"گذار / نامشخص"}, "SELL")
    # Early trend: lower ADX is acceptable only when both timeframes clear 15
    # and at least one is rising; established trends keep the original >20 gate.
    assert not _adx_gate_blocks_signal(
        [14.0, 15.0, 16.0, 17.0], [15.0, 15.2, 15.4, 15.5],
        {"phase":"ابتدای روند"})
    assert _adx_gate_blocks_signal(
        [14.0, 14.5, 14.8, 14.9], [16.0, 16.0, 16.0, 16.0],
        {"phase":"ابتدای روند"})
    assert not _adx_gate_blocks_signal(
        [20.5], [21.0], {"phase":"میانه روند"})
    assert _adx_gate_blocks_signal(
        [20.5], [20.0], {"phase":"میانه روند"})
    assert not _market_phase_blocks_signal({"regime":"روند صعودی","phase":"انتهای روند / احتمال فرسودگی"}, "BUY")
    assert _hourly_phase_blocks_signal(exhausted_up, "BUY")
    assert compact_hourly_market_label({"regime":"رنج","phase":"بازار خنثی","range_score":80}) == "رنج -"
    assert compact_hourly_market_label({"regime":"نامشخص"}) == "گذار - نامشخص"
    md_series, signal_series = impulse_macd_series(synthetic)
    assert len(md_series) == len(synthetic) and len(signal_series) == len(synthetic)
    # LazyBear SMMA(34) warm-up is unavailable, not falsely painted as MD=0.
    assert all(value is None for value in md_series[:IMPULSE_LENGTH-1])
    assert md_series[IMPULSE_LENGTH-1] is not None
    # SMA(MD, 9) becomes valid only after nine real MD values (bars 34..42).
    assert all(value is None for value in signal_series[:IMPULSE_LENGTH+IMPULSE_SIGNAL_LENGTH-2])
    assert signal_series[IMPULSE_LENGTH+IMPULSE_SIGNAL_LENGTH-2] is not None
    assert signal_series[-1] is not None and math.isfinite(float(signal_series[-1]))
    assert _rsi_is_fatigued(70.01, "BUY")
    assert not _rsi_is_fatigued(70.0, "BUY")
    assert _rsi_is_fatigued(29.99, "SELL")
    assert not _rsi_is_fatigued(30.0, "SELL")
    assert _ratings_conflict("BUY", {"5m":"SELL", "15m":"BUY", "30m":"BUY", "1h":"BUY"}) == ["5m"]
    assert _ratings_conflict("BUY", {"5m":"BUY", "15m":"BUY", "30m":"BUY", "1h":"SELL", "4h":"N/A", "1d":"NEUTRAL"}) == ["1h"]
    assert _ratings_conflict("BUY", {"5m":"SELL", "15m":"NEUTRAL", "30m":"BUY", "1h":"BUY"}) == ["5m", "15m"]
    assert _ratings_conflict("SELL", {"5m":"BUY", "15m":"SELL", "30m":"SELL", "1h":"BUY"}) == ["5m", "1h"]
    assert _ratings_conflict("BUY", {"5m":"SELL", "15m":"BUY", "30m":"BUY", "1h":"N/A"}) == ["5m", "1h"]
    assert _btc_ratings_consensus({"5m":"SELL","15m":"BUY","30m":"BUY","1h":"BUY"}) == "BUY"
    assert _btc_ratings_consensus({"5m":"BUY","15m":"SELL","30m":"SELL","1h":"SELL"}) == "SELL"
    assert _btc_ratings_consensus({"5m":"SELL","15m":"BUY","30m":"SELL","1h":"BUY"}) is None
    assert _btc_ratings_consensus({"5m":"BUY","15m":"BUY","30m":"BUY","1h":"NEUTRAL"}) is None
    assert _btc_ratings_consensus({"5m":"N/A","15m":"N/A","30m":"N/A","1h":"N/A"}) is None
    test_rating_candles = [Candle(i*300000,100+i*0.1,102+i*0.1,99+i*0.1,101+i*0.1,10) for i in range(320)]
    assert calculate_technical_rating(test_rating_candles) in ("BUY","SELL","NEUTRAL")
    assert _rating_status(0.5) == "BUY" and _rating_status(0.1) == "NEUTRAL"
    assert _rating_status(-0.5) == "SELL" and _rating_status(-0.1) == "NEUTRAL"
    assert _technical_rating_adx_value(25, 24, 30, 20) == 1.0
    assert _technical_rating_adx_value(24, 25, 20, 30) == -1.0
    assert _technical_rating_adx_value(25, 24, 20, 30) == 0.0
    assert _should_send_report([], False) is True
    assert _should_send_report([], True) is False
    assert _should_send_report([], True, manual_report=True) is True
    assert _should_send_report([{"symbol":"ETH","direction":"BUY"}], True, manual_report=True) is True
    assert _should_send_report([{"symbol":"ETH","direction":"BUY"}], True) is True
    er_test = [Candle(i * DAILY_INTERVAL_MS, 1.0, 1.0, 1.0, float(i + 1)) for i in range(15)]
    assert abs(_daily_efficiency_ratio(er_test, 14) - 1.0) < 1e-12
    assert _daily_strength_score(40.0, 0.8) == 60.0
    assert _daily_strength_score(20.0, 0.2) == 20.0
    rank_test = _rank_daily_strength_by_market({
        "PF_AUSD":{"daily_score":80.0,"adx_1d":70.0,"er_1d":0.9},
        "PF_BUSD":{"daily_score":40.0,"adx_1d":30.0,"er_1d":0.5},
        "SPOT_AUSD":{"daily_score":60.0,"adx_1d":50.0,"er_1d":0.7},
    })
    assert rank_test["PF_AUSD"]["rank"] == 1 and rank_test["PF_AUSD"]["total"] == 2
    assert rank_test["PF_BUSD"]["rank"] == 2 and rank_test["PF_BUSD"]["total"] == 2
    assert rank_test["SPOT_AUSD"]["rank"] == 1 and rank_test["SPOT_AUSD"]["total"] == 1
    test_now = 1_000_000
    active = _active_signal_cooldowns({"BTC":test_now+SIGNAL_COOLDOWN_MS,"OLD":test_now},test_now)
    assert list(active) == ["BTC"]
    assert _filter_signals_by_cooldown([{"symbol":"BTC"},{"symbol":"ETH"}],active) == [{"symbol":"ETH"}]
    ordered_test = _ordered_signals([
        {"symbol":"A","direction":"BUY","change24h":1.0},
        {"symbol":"B","direction":"SELL","change24h":-2.0},
    ], "SELL")
    ordered_test_opposite_btc = _ordered_signals([
        {"symbol":"A","direction":"BUY","change24h":1.0},
        {"symbol":"B","direction":"SELL","change24h":-2.0},
    ], "BUY")
    assert ordered_test == ordered_test_opposite_btc
    assert ordered_test[0]["direction"] == "BUY"
    buy_order = _ordered_signals([
        {"symbol":"A","direction":"BUY","change24h":-4.0},
        {"symbol":"B","direction":"BUY","change24h":8.0},
        {"symbol":"C","direction":"BUY","change24h":0.0},
        {"symbol":"D","direction":"BUY","change24h":2.0},
        {"symbol":"E","direction":"BUY","change24h":-0.5},
    ])
    assert [item["change24h"] for item in buy_order] == [8.0,2.0,0.0,-0.5,-4.0]
    sell_order = _ordered_signals([
        {"symbol":"A","direction":"SELL","change24h":4.0},
        {"symbol":"B","direction":"SELL","change24h":-8.0},
        {"symbol":"C","direction":"SELL","change24h":0.0},
        {"symbol":"D","direction":"SELL","change24h":-2.0},
        {"symbol":"E","direction":"SELL","change24h":0.5},
    ])
    assert [item["change24h"] for item in sell_order] == [-8.0,-2.0,0.0,0.5,4.0]
    # 15m confirmation and RSI queues have separate state namespaces and expiries.
    st = {"pending_sqzmom15":{"ETH":{"expires_at":test_now+PENDING_15M_MS}},
          "pending_rsi_fatigue":{"BTC":{"expires_at":test_now+PENDING_RSI_MS}}}
    assert st["pending_sqzmom15"]["ETH"]["expires_at"]-test_now == 30*60*1000
    assert st["pending_rsi_fatigue"]["BTC"]["expires_at"]-test_now == 60*60*1000
    st["pending_final_impulse5"] = {"ETH":{"direction":"BUY", "created_at":test_now,
        "expires_at":test_now+PENDING_FINAL_IMPULSE_MS, "ready":False}}
    assert st["pending_final_impulse5"]["ETH"]["expires_at"]-test_now == 60*60*1000
    assert PENDING_TECHNICAL_RATINGS_MS == 30*60*1000
    st["pending_technical_ratings"] = {"ETH":{"direction":"BUY","created_at":test_now,
        "expires_at":test_now+PENDING_TECHNICAL_RATINGS_MS}}
    assert st["pending_technical_ratings"]["ETH"]["expires_at"]-test_now == 30*60*1000
    assert impulse_direction_from_values([2.0,2.1,2.2],[1.0,1.1,1.2],100.0) == "BUY"
    assert impulse_direction_from_values([-2.0,-2.1,-2.2],[-1.0,-1.1,-1.2],100.0) == "SELL"
    assert impulse_macd_neutral_positions([0.0,2.0,3.0,0.0],[1.0,2.0,3.0,0.0]) == {
        "md_zero":[0,3], "md_equals_signal":[1,2,3]}
    assert impulse_direction_from_values([2.0,0.0,-2.0],[1.0,0.0,-1.0],100.0) == "SELL"
    assert impulse_macd_transition_markers([2.0,0.0,-2.0],[1.0,0.0,-1.0]) == [(2,"SELL")]
    # Report-only trend tag: latest closed 1h crossover must match and be <=4h old.
    cross_candles = [Candle(i*INTERVAL_1H_MS, 1, 1, 1, 1) for i in range(4)]
    cross_now = cross_candles[-1].time + 4 * INTERVAL_1H_MS
    assert _recent_aligned_hourly_crossover(cross_candles, [(2, "SELL")], "SELL", cross_now)
    assert not _recent_aligned_hourly_crossover(cross_candles, [(2, "SELL")], "BUY", cross_now)
    assert not _recent_aligned_hourly_crossover(
        cross_candles, [(2, "SELL")], "SELL", cross_now + INTERVAL_1H_MS
    )
    assert not _recent_aligned_hourly_crossover(cross_candles, [(2, "BUY"), (3, "SELL")],
                                                "BUY", cross_now)
    # Standard MACD main-line slope helper: it uses the two latest closed
    # bars, requires contiguous timestamps, and does not require a crossover.
    rising_macd_candles = [
        Candle(i*SQZ_INTERVAL_MS, 100.0 + 0.03*i*i,
               100.0 + 0.03*i*i, 100.0 + 0.03*i*i,
               100.0 + 0.03*i*i)
        for i in range(40)
    ]
    falling_macd_candles = [
        Candle(i*SQZ_INTERVAL_MS, 200.0 - 0.03*i*i,
               200.0 - 0.03*i*i, 200.0 - 0.03*i*i,
               200.0 - 0.03*i*i)
        for i in range(40)
    ]
    assert macd_line_slope_direction(rising_macd_candles, SQZ_INTERVAL_MS) == "BUY"
    assert macd_line_slope_direction(falling_macd_candles, SQZ_INTERVAL_MS) == "SELL"
    assert macd_line_slope_confirms(rising_macd_candles, "BUY", SQZ_INTERVAL_MS)
    assert not macd_line_slope_confirms(rising_macd_candles, "SELL", SQZ_INTERVAL_MS)
    assert not _btc_4h_technical_rating_blocks_signal("BUY", "BUY")
    assert _btc_4h_technical_rating_blocks_signal("BUY", "SELL")
    assert not _btc_4h_technical_rating_blocks_signal("BUY", "NEUTRAL")
    assert not _btc_4h_technical_rating_blocks_signal("SELL", "SELL")
    assert _btc_4h_technical_rating_blocks_signal("SELL", "BUY")
    assert not _btc_4h_technical_rating_blocks_signal("SELL", "NEUTRAL")
    assert _btc_4h_technical_rating_blocks_signal("BUY", "N/A")
    assert _btc_4h_technical_rating_blocks_signal("SELL", "N/A")

    late_trend_test = [
        Candle(i * INTERVAL_1H_MS, 100.0, 101.0, 99.0, 100.0, 100.0)
        for i in range(35)
    ]
    late_trend_test[-1] = Candle(
        late_trend_test[-1].time, 100.0, 102.0, 99.0, 100.5, 50.0
    )
    late_flags = hourly_late_trend_flags(late_trend_test, "BUY")
    assert late_flags["failed_breakout"]
    assert hourly_late_trend_blocks_signal(late_trend_test, "BUY")
    assert not hourly_late_trend_blocks_signal(late_trend_test[:20], "BUY")
    fading_volume_test = [
        Candle(i * INTERVAL_1H_MS, 100.0, 101.0, 99.0, 100.0, 100.0)
        for i in range(35)
    ]
    fading_volume_test[-3] = Candle(32 * INTERVAL_1H_MS, 100.0, 111.0, 99.0, 110.0, 100.0)
    fading_volume_test[-2] = Candle(33 * INTERVAL_1H_MS, 110.0, 116.0, 109.0, 115.0, 80.0)
    fading_volume_test[-1] = Candle(34 * INTERVAL_1H_MS, 115.0, 120.0, 112.0, 117.0, 60.0)
    fading_flags = hourly_late_trend_flags(fading_volume_test, "BUY")
    assert fading_flags["momentum_deceleration"]
    assert fading_flags["weak_volume_candle"]
    assert hourly_late_trend_blocks_signal(fading_volume_test, "BUY")

    # The standard 1h MACD opportunity window counts five FULL closed bars
    # after the crossover candle; age 0 and age 6 are both invalid.
    hourly_test_candles = [Candle(i*INTERVAL_1H_MS, 1, 1, 1, 1) for i in range(9)]
    assert _standard_macd_crossover_age_from_series(
        hourly_test_candles[:4], [-2,-1,1,2], [0,0,0,0], "BUY", INTERVAL_1H_MS
    ) == 1
    assert _standard_macd_crossover_age_from_series(
        hourly_test_candles[:8], [-2,-1,1,2,2,2,2,2], [0]*8, "BUY", INTERVAL_1H_MS
    ) == 5
    assert _standard_macd_crossover_age_from_series(
        hourly_test_candles[:9], [-2,-1,1,2,2,2,2,2,2], [0]*9, "BUY", INTERVAL_1H_MS
    ) is None
    assert _standard_macd_crossover_age_from_series(
        hourly_test_candles[:3], [-2,-1,1], [0,0,0], "BUY", INTERVAL_1H_MS
    ) is None
    assert _standard_macd_crossover_age_from_series(
        hourly_test_candles[:6], [-2,-1,1,2,2,-1], [0]*6, "BUY", INTERVAL_1H_MS
    ) is None
    broken_macd_candles = list(rising_macd_candles)
    broken_macd_candles[-1] = Candle(broken_macd_candles[-1].time + SQZ_INTERVAL_MS,
        200, 200, 200, 200)
    assert macd_line_slope_direction(broken_macd_candles, SQZ_INTERVAL_MS) is None

    test_candles = [Candle(i*INTERVAL_1M_MS, 1, 1, 1, 1) for i in range(6)]
    zero_signal = [0.0] * 6
    # Final 1m gate uses the main MD line slope across the latest two
    # available CLOSED bars within the latest five 1m slots.
    assert _impulse_1m_direction_confirmation_time(
        test_candles, [0,0,0,4,5,6], [0,0,0,100,-100,100], "BUY",
        3 * INTERVAL_1M_MS, 6 * INTERVAL_1M_MS,
    ) == 6 * INTERVAL_1M_MS
    assert _impulse_1m_direction_confirmation_time(
        test_candles, [0,0,0,6,5,4], [0,0,0,-100,100,-100], "SELL",
        3 * INTERVAL_1M_MS, 6 * INTERVAL_1M_MS,
    ) == 6 * INTERVAL_1M_MS
    # Wrong-direction and flat slopes do not confirm.
    assert _impulse_1m_direction_confirmation_time(
        test_candles, [0,0,0,5,4,3], zero_signal, "BUY",
        3 * INTERVAL_1M_MS, 6 * INTERVAL_1M_MS,
    ) is None
    assert _impulse_1m_direction_confirmation_time(
        test_candles, [0,0,0,3,3,3], zero_signal, "BUY",
        3 * INTERVAL_1M_MS, 6 * INTERVAL_1M_MS,
    ) is None
    # If the latest candle has no MD value, fall back to the prior two
    # available observations in the five-slot window and normalize by time.
    assert _impulse_1m_direction_confirmation_time(
        test_candles, [0,0,0,4,5,None], zero_signal, "BUY",
        3 * INTERVAL_1M_MS, 6 * INTERVAL_1M_MS,
    ) == 5 * INTERVAL_1M_MS
    # A missing candle row is also tolerated when two valid points remain.
    gap_candles = [test_candles[0], test_candles[1], test_candles[2],
                   test_candles[3], test_candles[5]]
    gap_md = [0,0,0,4,6]
    assert _impulse_1m_direction_confirmation_time(
        gap_candles, gap_md, zero_signal, "BUY",
        3 * INTERVAL_1M_MS, 6 * INTERVAL_1M_MS,
    ) == 6 * INTERVAL_1M_MS
    # Only one valid post-entry observation is insufficient.
    assert _impulse_1m_direction_confirmation_time(
        test_candles, [0,0,0,None,5,None], zero_signal, "BUY",
        3 * INTERVAL_1M_MS, 6 * INTERVAL_1M_MS,
    ) is None
    # The currently forming last bar is ignored; the two latest CLOSED bars
    # (indices 3 and 4) determine confirmation.
    assert _impulse_1m_direction_confirmation_time(
        test_candles, [0,0,0,4,5,1], zero_signal, "BUY",
        3 * INTERVAL_1M_MS, 5 * INTERVAL_1M_MS,
    ) == 5 * INTERVAL_1M_MS
    # Separate legacy helper coverage: ignore pre-entry bars and require
    # an opposite valid MD/Signal state followed by a fresh aligned state.
    test_md = [2.0, 0.5, 0.5, 2.0, 2.0, 2.0]
    test_signal = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
    # Pre-entry bars are ignored; aligned-first requires opposite then aligned.
    assert _impulse_1m_reversal_confirmation_time(
        test_candles, test_md, test_signal, "BUY",
        INTERVAL_1M_MS, 6*INTERVAL_1M_MS,
    ) == 4*INTERVAL_1M_MS
    # Opposite-first confirms on the first subsequent aligned closed bar.
    assert _impulse_1m_reversal_confirmation_time(
        test_candles, test_md, test_signal, "BUY",
        2*INTERVAL_1M_MS, 6*INTERVAL_1M_MS,
    ) == 4*INTERVAL_1M_MS
    # Without an opposite -> aligned sequence, there is no confirmation.
    assert _impulse_1m_reversal_confirmation_time(
        test_candles, test_md[:2], test_signal[:2], "BUY",
        0, 2*INTERVAL_1M_MS,
    ) is None
    # A same-direction live pending entry must retain its original expiry.
    assert _has_live_pending_direction(
        {"ETH":{"direction":"BUY","expires_at":test_now+PENDING_15M_MS}},
        {}, "ETH", "BUY", test_now)
    assert not _has_live_pending_direction(
        {"ETH":{"direction":"BUY","expires_at":test_now+PENDING_15M_MS}},
        {}, "ETH", "SELL", test_now)
    assert not _has_live_pending_direction(
        {"ETH":{"direction":"BUY","expires_at":test_now}},
        {}, "ETH", "BUY", test_now)
    today, number = _next_report_number({"report_date_tehran":"2000-01-01","report_counter_tehran":99})
    assert number == 1 and len(today) == 10

    market_report = build_report(
        12, "PF_XBTUSD", {"macd_30m_direction":"N/A"},
        [{"symbol":"SPOT_XBTUSD","direction":"BUY","market_type":"SPOT"}], None,
    )
    assert "MARKET: SPOT" in market_report
    ranked_market_report = build_report(
        13, "PF_XBTUSD", {"macd_30m_direction":"N/A"},
        [{"symbol":"PF_AUSD","direction":"BUY","market_type":"FUTURES"}], None,
        daily_adx_er_ranks={"PF_AUSD":{"rank":2,"total":15,"adx_1d":42.0,"er_1d":0.7,"daily_score":56.0,"market_type":"FUTURES"}},
    )
    assert "رتبه ADX/ER روزانه در بازار FUTURES: 2/15" in ranked_market_report
    assert "DAILY BASKETS" not in market_report
    assert "24H +5 — TOP DAILY GAINERS" not in market_report

    history_test_time = datetime.now(REPORT_TIMEZONE).replace(
        hour=11, minute=45, second=0, microsecond=0
    )
    history_test_stamp = int(history_test_time.timestamp() * 1000)
    history_test = [{"symbol":"PF_TESTUSD", "direction":"BUY",
                     "signal_time_ms":history_test_stamp,
                     "signal_price":0.00012345,
                     "report_technical_ratings":{"5m":"BUY","15m":"SELL","30m":"NEUTRAL","1h":"BUY","4h":"SELL","1d":"N/A"},
                     "report_impulse_macd":{"5m":"SELL","15m":"BUY","30m":"BUY","1h":"NEUTRAL","4h":"SELL","1d":"BUY"}}]
    history_state = {"daily_signal_history": []}
    history_added = _append_confirmed_signals_to_daily_history(
        history_state,
        [{"symbol":"PF_TESTUSD","direction":"BUY",
          "confirmed_at":int(datetime.now(REPORT_TIMEZONE).timestamp()*1000),
          "signal_price":0.00012345}],
        datetime.now(REPORT_TIMEZONE).date().isoformat(),
    )
    assert history_added == 1
    assert history_state["daily_signal_history"][0]["signal_price"] == 0.00012345
    invalid_history_state = {"daily_signal_history": []}
    invalid_history_added = _append_confirmed_signals_to_daily_history(
        invalid_history_state,
        [{"symbol":"PF_TESTUSD","direction":"BUY",
          "confirmed_at":int(datetime.now(REPORT_TIMEZONE).timestamp()*1000),
          "signal_price":None}],
        datetime.now(REPORT_TIMEZONE).date().isoformat(),
    )
    assert invalid_history_added == 0 and not invalid_history_state["daily_signal_history"]
    history_text = _daily_signal_history_text(history_test, {"PF_TESTUSD":0.00023456})
    assert "قیمت صدور: 0.00012345" in history_text
    assert "قیمت فعلی: 0.00023456" in history_text
    assert "PF_TESTUSD" in history_text and "11:45:00" in history_text
    assert "موفقیت لحظه‌ای سیگنال: 🟢 +90.00%" in history_text
    assert "وضعیت حرکتی همین ارز" not in history_text
    assert "Technical Ratings (5m→1d)" not in history_text
    assert "Impulse MACD (5m→1d)" not in history_text
    adverse_buy_text = _daily_signal_history_text(
        [{"symbol":"PF_BUYUSD","direction":"BUY","signal_time_ms":history_test_stamp,"signal_price":100.0}],
        {"PF_BUYUSD":99.0},
    )
    adverse_sell_text = _daily_signal_history_text(
        [{"symbol":"PF_SELLUSD","direction":"SELL","signal_time_ms":history_test_stamp,"signal_price":100.0}],
        {"PF_SELLUSD":101.0},
    )
    assert "موفقیت لحظه‌ای سیگنال: 🔴 -1.00%" in adverse_buy_text
    assert "موفقیت لحظه‌ای سیگنال: 🔴 -1.00%" in adverse_sell_text
    report_signal_test = {"symbol":"PF_TESTUSD", "direction":"BUY",
        "report_technical_ratings":{"5m":"BUY","15m":"BUY","30m":"BUY","1h":"SELL","4h":"NEUTRAL","1d":"N/A"},
        "report_impulse_macd":{"5m":"BUY","15m":"SELL","30m":"BUY","1h":"BUY","4h":"SELL","1d":"N/A"},
        "report_hourly_phase":{"regime":"روند صعودی","phase":"ابتدای روند","trend_score":72,"range_score":20,"macd_event":"تقاطع نزولی نزدیک سقف","detail":"هشدار برگشت/تضعیف صعود"}}
    report_text = build_report(1, "PF_XBTUSD", {"reason":"unavailable"}, [report_signal_test], None,
                               include_signal_technical_details=True)
    assert "Technical Ratings (5m→1d)" in report_text and "1d: ⚪" in report_text
    second_report_signal = {
        "symbol":"PF_SECONDUSD", "direction":"SELL",
        "report_technical_ratings":{"5m":"SELL","15m":"SELL","30m":"SELL","1h":"SELL","4h":"SELL","1d":"SELL"},
        "report_impulse_macd":{"5m":"SELL","15m":"SELL","30m":"SELL","1h":"SELL","4h":"SELL","1d":"SELL"},
    }
    multi_signal_report = build_report(
        3, "PF_XBTUSD", {"reason":"unavailable"},
        [report_signal_test, second_report_signal], None,
    )
    assert "PF_TESTUSD" in multi_signal_report and "PF_SECONDUSD" in multi_signal_report
    assert multi_signal_report.count("Technical Ratings (5m→1d)") == 2
    assert multi_signal_report.count("Impulse MACD (5m→1d)") == 2
    assert "Impulse MACD (5m→1d)" in report_text and "4h: 🔴" in report_text
    assert "وضعیت حرکتی همین ارز (1H): جهت روند صعودی | مرحله: ابتدای روند" in report_text
    assert "قدرت روند: Trend 72/100 | Range 20/100" in report_text
    assert "تقاطع نزولی نزدیک سقف" in report_text
    missing_detail_signal = {"symbol":"PF_NODATAUSD","direction":"SELL"}
    missing_detail_report = build_report(
        2, "PF_XBTUSD", {"reason":"unavailable"}, [missing_detail_signal], None,
    )
    assert "Technical Ratings (5m→1d): 5m: ⚪ | 15m: ⚪ | 30m: ⚪ | 1h: ⚪ | 4h: ⚪ | 1d: ⚪" in missing_detail_report
    assert "Impulse MACD (5m→1d): 5m: ⚪ | 15m: ⚪ | 30m: ⚪ | 1h: ⚪ | 4h: ⚪ | 1d: ⚪" in missing_detail_report
    assert "وضعیت حرکتی همین ارز (1H): جهت نامشخص | مرحله: نامشخص" in missing_detail_report
    manual_style_text = build_report(
        1, "PF_XBTUSD", {"reason":"unavailable"}, [report_signal_test], None,
        include_signal_technical_details=False,
    )
    assert "Technical Ratings (5m→1d)" not in manual_style_text
    assert "Impulse MACD (5m→1d)" not in manual_style_text
    assert market_type_for_symbol("SPOT_XBTUSD") == "SPOT"
    assert market_type_for_symbol("PF_XBTUSD") == "FUTURES"
    assert normalize_market_scope("futures") == "futures"
    assert normalize_market_scope("futures_spot") == "futures_spot"
    assert normalize_market_scope("invalid") == "futures_spot"
    assert SPOT_TIMEFRAME_MINUTES["4h"] == 240
    assert _format_price(0.000000123456) == "1.23456e-07"

    # A reset clicked during an active scan must not allow its stale snapshot
    # to restore old daily signals; signals issued after the reset remain valid.
    original_state_path = STATE_PATH
    try:
        with tempfile.TemporaryDirectory() as directory:
            STATE_PATH = Path(directory) / "state.json"
            state = load_state()
            today = datetime.now(REPORT_TIMEZONE).date().isoformat()
            old_stamp = int(time.time() * 1000) - 10_000
            new_stamp = int(time.time() * 1000) + 10_000
            old_signal = {"symbol": "PF_OLDUSD", "direction": "BUY", "signal_time_ms": old_stamp}
            new_signal = {"symbol": "PF_NEWUSD", "direction": "SELL", "signal_time_ms": new_stamp}
            state[STATE_KEY]["daily_signal_history"] = [old_signal]
            state[STATE_KEY]["daily_signal_history_date_tehran"] = today
            save_state(state)
            persisted = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            persisted_data = persisted[STATE_KEY]
            persisted_data["daily_signal_history"] = []
            persisted_data["daily_signal_history_reset_generation"] = 1
            persisted_data["daily_signal_history_reset_at_ms"] = int(time.time() * 1000)
            persisted_data["daily_signal_count"] = 0
            STATE_PATH.write_text(json.dumps(persisted), encoding="utf-8")
            state[STATE_KEY]["daily_signal_history"] = [old_signal, new_signal]
            save_state(state)
            after_reset = json.loads(STATE_PATH.read_text(encoding="utf-8"))[STATE_KEY]
            assert [item["symbol"] for item in after_reset["daily_signal_history"]] == ["PF_NEWUSD"]
            assert after_reset["daily_signal_history_reset_generation"] == 1
            assert after_reset["daily_signal_count"] == 1
    finally:
        STATE_PATH = original_state_path

    # A verified daily report clears only its included signals and preserves
    # any signal that arrived after the report snapshot.
    original_load_state, original_save_state = globals()["load_state"], globals()["save_state"]
    try:
        report_now = int(time.time() * 1000)
        report_old = {"symbol":"PF_REPORTEDUSD","direction":"BUY","signal_time_ms":report_now - 5000}
        arrived_later = {"symbol":"PF_LATERUSD","direction":"SELL","signal_time_ms":report_now}
        fake_state = {STATE_KEY: {
            "daily_signal_history":[report_old, arrived_later],
            "daily_signal_history_date_tehran":today,
            "daily_signal_count_tehran_date":today,
            "daily_signal_count":2,
            "daily_signal_history_reset_generation":4,
        }}
        saved = {"called":False}
        globals()["load_state"] = lambda: fake_state
        def capture_save(state_to_save):
            saved["called"] = True
        globals()["save_state"] = capture_save
        cleared = _clear_reported_daily_signals(
            today, {_signal_history_key(report_old)}
        )
        assert cleared == 1 and saved["called"]
        assert fake_state[STATE_KEY]["daily_signal_history"] == [arrived_later]
        assert fake_state[STATE_KEY]["daily_signal_count"] == 1
        assert fake_state[STATE_KEY]["daily_signal_history_reset_generation"] == 5
        assert fake_state[STATE_KEY]["daily_signal_history_reset_at_ms"] == report_old["signal_time_ms"] + 1
    finally:
        globals()["load_state"] = original_load_state
        globals()["save_state"] = original_save_state
    print("Scanner 7.97 self-tests: OK")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        _self_test()
    else:
        try:
            sys.exit(run(manual_report="--manual-report" in sys.argv,
                             report_only="--report-only" in sys.argv))
        except Exception:
            LOG.exception("Scanner 7.97 failed")
            sys.exit(1)
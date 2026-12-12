"""
Scanner 1 - Independent SMC Order-Block first-close breakout alerts.

The LuxAlgo SMC Order Block extraction below is ported from the user's
Scanner 10.3 implementation. FVGs are disabled. Technical Ratings are
calculated only as informational text inside the SMC report; they never gate,
modify, delay, or authorize an SMC event.

Only fully closed 15-minute Kraken Futures candles are evaluated.
A breakout is eligible only on the first closed candle AFTER the box's
creation candle: BUY closes above a valid bullish/blue box; SELL closes
below a valid bearish/red box.
"""
from __future__ import annotations

import logging
import math
import os
import time
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Callable, Optional

from config import BTC_SYMBOL, XAUT_SYMBOL

from services.market_data import (
    get_all_tickers,
    get_all_tradeable_symbols,
    get_candles,
    get_rating_candles,
)
from services.telegram import send_message, send_ordered_images
from indicators.macd import calculate_impulse_macd
from indicators.technical_ratings import calculate_technical_ratings


LOG = logging.getLogger("scanner1.smc")
TEHRAN_TZ = ZoneInfo("Asia/Tehran")

TF = "15m"
INTERVAL_MS = 900_000
CANDLE_LIMIT = 5000
MIN_CANDLES = 220
SMC_OB_ATR_LENGTH = 200
SMC_INTERNAL_ENABLED = True
SMC_SWING_ENABLED = True
SMC_INTERNAL_LENGTH = 5
SMC_SWING_LENGTH = 50
SMC_OB_DISPLAY_COUNT = 5
SMC_MAX_ACTIVE_OBS = 100
SMC_SCAN_WORKERS = max(
    2,
    min(24, int(os.getenv("SMC_SCAN_WORKERS", "12"))),
)


@dataclass(frozen=True)
class Candle:
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass
class OrderBlock:
    # Preserve LuxAlgo's raw parsedHighs/parsedLows order, including its
    # deliberate high-volatility swap. Do not normalize these fields.
    bar_high: float
    bar_low: float
    bias: int
    source_index: int
    created_index: int


def true_ranges(candles: list[Candle]) -> list[float]:
    values = []
    for index, candle in enumerate(candles):
        if index == 0:
            values.append(candle.high - candle.low)
        else:
            previous_close = candles[index - 1].close
            values.append(max(
                candle.high - candle.low,
                abs(candle.high - previous_close),
                abs(candle.low - previous_close),
            ))
    return values


def rma(values: list[float], length: int) -> list[Optional[float]]:
    output: list[Optional[float]] = [None] * len(values)
    if len(values) < length:
        return output

    current = sum(values[:length]) / length
    output[length - 1] = current
    for index in range(length, len(values)):
        current = (
            current * (length - 1) + values[index]
        ) / length
        output[index] = current
    return output


def pine_leg_values(
    candles: list[Candle],
    length: int,
) -> list[int]:
    """Port LuxAlgo's leg(size) pivot-state calculation on closed candles."""
    count = len(candles)
    legs = [0] * count
    state = 0
    highs = [candle.high for candle in candles]
    lows = [candle.low for candle in candles]

    for index in range(count):
        if index >= length:
            pivot_index = index - length
            recent_high = max(highs[index - length + 1:index + 1])
            recent_low = min(lows[index - length + 1:index + 1])
            new_leg_high = highs[pivot_index] > recent_high
            new_leg_low = lows[pivot_index] < recent_low

            if new_leg_high:
                state = 0
            elif new_leg_low:
                state = 1

        legs[index] = state

    return legs


def pine_pivot_levels(
    candles: list[Candle],
    length: int,
) -> tuple[list[Optional[float]], list[Optional[float]]]:
    """Return current LuxAlgo pivot-high/low values on every chart bar."""
    legs = pine_leg_values(candles, length)
    highs = [candle.high for candle in candles]
    lows = [candle.low for candle in candles]
    output_high: list[Optional[float]] = [None] * len(candles)
    output_low: list[Optional[float]] = [None] * len(candles)
    pivot_high = None
    pivot_low = None
    previous_leg = legs[0] if legs else 0

    for index in range(1, len(candles)):
        if legs[index] != previous_leg:
            candidate = index - length
            if candidate >= 0:
                if legs[index] == 1:
                    pivot_low = lows[candidate]
                else:
                    pivot_high = highs[candidate]

        previous_leg = legs[index]
        output_high[index] = pivot_high
        output_low[index] = pivot_low

    if output_high:
        output_high[0] = None
        output_low[0] = None

    return output_high, output_low


def build_order_blocks(
    candles: list[Candle],
    length: int = SMC_INTERNAL_LENGTH,
    kind: str = "internal",
) -> list[tuple[str, OrderBlock]]:
    """
    Port Scanner 10.3 LuxAlgo structure gating, OB extraction, storage,
    HIGHLOW mitigation and newest-five display selection.
    """
    count = len(candles)
    if count < max(SMC_OB_ATR_LENGTH, length) + 2:
        return []

    atr = rma(true_ranges(candles), SMC_OB_ATR_LENGTH)
    parsed_high = []
    parsed_low = []

    for index, candle in enumerate(candles):
        high_volatility = (
            atr[index] is not None
            and (candle.high - candle.low) >= 2.0 * atr[index]
        )
        # LuxAlgo deliberately swaps these parsed values on high-volatility bars.
        parsed_high.append(
            candle.low if high_volatility else candle.high
        )
        parsed_low.append(
            candle.high if high_volatility else candle.low
        )

    legs = pine_leg_values(candles, length)

    if kind == "internal":
        swing_high_levels, swing_low_levels = pine_pivot_levels(
            candles,
            SMC_SWING_LENGTH,
        )
    else:
        swing_high_levels = swing_low_levels = None

    pivot_high = None
    pivot_low = None
    pivot_high_index = -1
    pivot_low_index = -1
    pivot_high_crossed = False
    pivot_low_crossed = False
    active: list[OrderBlock] = []
    previous_leg = legs[0]

    for index in range(1, count):
        if legs[index] != previous_leg:
            candidate = index - length
            if candidate >= 0:
                if legs[index] == 1:
                    pivot_low = candles[candidate].low
                    pivot_low_index = candidate
                    pivot_low_crossed = False
                else:
                    pivot_high = candles[candidate].high
                    pivot_high_index = candidate
                    pivot_high_crossed = False

        previous_leg = legs[index]

        # LuxAlgo's mandatory internal confluence gate:
        # internal pivot must differ from current swing pivot.
        high_extra = (
            kind != "internal"
            or (
                pivot_high is not None
                and swing_high_levels[index] is not None
                and pivot_high != swing_high_levels[index]
            )
        )
        low_extra = (
            kind != "internal"
            or (
                pivot_low is not None
                and swing_low_levels[index] is not None
                and pivot_low != swing_low_levels[index]
            )
        )

        # Structure break stores the extremal parsed candle from pivot bar
        # up to (excluding) the current structure-break candle.
        if (
            high_extra
            and pivot_high is not None
            and not pivot_high_crossed
            and candles[index - 1].close <= pivot_high
            and candles[index].close > pivot_high
        ):
            pivot_high_crossed = True
            if index > pivot_high_index:
                source_index = min(
                    range(max(0, pivot_high_index), index),
                    key=lambda item: parsed_low[item],
                )
                active.insert(0, OrderBlock(
                    parsed_high[source_index],
                    parsed_low[source_index],
                    1,
                    source_index,
                    index,
                ))
                if len(active) > SMC_MAX_ACTIVE_OBS:
                    active.pop()

        if (
            low_extra
            and pivot_low is not None
            and not pivot_low_crossed
            and candles[index - 1].close >= pivot_low
            and candles[index].close < pivot_low
        ):
            pivot_low_crossed = True
            if index > pivot_low_index:
                source_index = max(
                    range(max(0, pivot_low_index), index),
                    key=lambda item: parsed_high[item],
                )
                active.insert(0, OrderBlock(
                    parsed_high[source_index],
                    parsed_low[source_index],
                    -1,
                    source_index,
                    index,
                ))
                if len(active) > SMC_MAX_ACTIVE_OBS:
                    active.pop()

        # Scanner 10.3 HIGHLOW mitigation is strict and preserves raw fields.
        survivors = []
        for block in active:
            invalid = (
                block.bias == -1
                and candles[index].high > block.bar_high
            ) or (
                block.bias == 1
                and candles[index].low < block.bar_low
            )
            if not invalid:
                survivors.append(block)
        active = survivors

    return [
        (kind, block)
        for block in active[:SMC_OB_DISPLAY_COUNT]
    ]


def build_all_smc_boxes(
    candles: list[Candle],
) -> list[tuple[str, OrderBlock]]:
    """Build only the valid Internal and Swing OB boxes; FVG is disabled."""
    boxes: list[tuple[str, OrderBlock]] = []

    if SMC_INTERNAL_ENABLED:
        boxes.extend(build_order_blocks(
            candles,
            SMC_INTERNAL_LENGTH,
            "internal",
        ))

    if SMC_SWING_ENABLED:
        boxes.extend(build_order_blocks(
            candles,
            SMC_SWING_LENGTH,
            "swing",
        ))

    return boxes


def ob_price_bounds(block: OrderBlock) -> tuple[float, float]:
    """Geometric price interval, independent of LuxAlgo's raw field order."""
    return (
        min(block.bar_high, block.bar_low),
        max(block.bar_high, block.bar_low),
    )


def first_post_creation_breakout(
    block: OrderBlock,
    candles: list[Candle],
) -> Optional[tuple[int, str]]:
    """
    Return the first post-creation closed candle that closes beyond the box.

    The box-creation candle is never eligible. The first breakout must also
    be the latest closed candle in this scan cycle; older historical breaks
    are not replayed as fresh alerts.
    """
    if not candles or block.created_index >= len(candles) - 1:
        return None

    low, high = ob_price_bounds(block)
    for index in range(block.created_index + 1, len(candles)):
        candle = candles[index]
        if block.bias == 1 and candle.close > high:
            return (index, "BUY")
        if block.bias == -1 and candle.close < low:
            return (index, "SELL")

    return None


def _fetch_closed_15m_candles(symbol: str) -> list[Candle]:
    """
    Fetch full SMC history, but verify the live edge independently.

    Kraken's large historical chart response can lag its short recent-window
    response. Use a fresh recent-window request as the authoritative live
    edge, merge it with the long history by candle timestamp, and never use
    an unfinished or stale candle as a breakout trigger.
    """
    last_error = None

    for attempt in range(1, 4):
        try:
            # Fetch enough history for the existing LuxAlgo OB extraction.
            history_rows = get_candles(
                symbol=symbol,
                timeframe=TF,
                limit=CANDLE_LIMIT,
                closed_only=True,
            )

            # Independently verify the latest closed candle with a much
            # smaller request, avoiding reliance on the large chart response.
            recent_rows = get_candles(
                symbol=symbol,
                timeframe=TF,
                limit=max(MIN_CANDLES + 20, 300),
                closed_only=True,
            )

            def to_candle(row: dict) -> Candle:
                return Candle(
                    time=int(row["time"]),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row.get("volume", 0.0) or 0.0),
                )

            history = [to_candle(row) for row in history_rows]
            recent = [to_candle(row) for row in recent_rows]

            if len(history) < MIN_CANDLES:
                raise RuntimeError(
                    f"{symbol}: insufficient closed 15m history ({len(history)})"
                )
            if len(recent) < MIN_CANDLES:
                raise RuntimeError(
                    f"{symbol}: insufficient recent closed 15m candles ({len(recent)})"
                )

            now_ms = int(time.time() * 1000)
            expected_latest = (
                (now_ms // INTERVAL_MS) * INTERVAL_MS
                - INTERVAL_MS
            )
            recent_latest = max(candle.time for candle in recent)
            delay_ms = expected_latest - recent_latest
            # Up to three complete 15m candles of lag are acceptable.
            # Any amount beyond three candles (even a partial fourth candle) is rejected.
            delay_candles = (
                0 if delay_ms <= 0
                else math.ceil(delay_ms / INTERVAL_MS)
            )

            if delay_ms < 0:
                raise RuntimeError(
                    f"{symbol}: future-dated 15m candle "
                    f"(latest={recent_latest}, expected={expected_latest})"
                )
            if delay_candles > 3:
                raise RuntimeError(
                    f"{symbol}: delayed recent 15m candles "
                    f"(latest={recent_latest}, expected={expected_latest}, "
                    f"delay_min={delay_ms / 60000:.1f}, "
                    f"delay_candles={delay_candles}; maximum_allowed=3)"
                )

            # The short-window response is authoritative at the live edge.
            # Merge it into the long history so a lagging large response
            # cannot hide the latest closed BTC candle.
            merged = {candle.time: candle for candle in history}
            merged.update({candle.time: candle for candle in recent})
            candles = sorted(merged.values(), key=lambda item: item.time)

            if len(candles) < MIN_CANDLES:
                raise RuntimeError(
                    f"{symbol}: insufficient merged closed 15m candles ({len(candles)})"
                )

            # Older Kraken history can contain missing intervals even when
            # the live window is healthy. A gap anywhere in 5,000 candles
            # must not disable BTC SMC indefinitely: retain only the newest
            # contiguous segment, while still requiring enough closed bars
            # for the 200-period ATR and LuxAlgo structure calculations.
            gap_positions = []
            for index in range(1, len(candles)):
                previous = candles[index - 1]
                current = candles[index]
                if current.time <= previous.time:
                    raise RuntimeError(
                        f"{symbol}: non-increasing 15m candle timestamps"
                    )
                if current.time - previous.time != INTERVAL_MS:
                    gap_positions.append(index)

            if gap_positions:
                last_gap = gap_positions[-1]
                discarded = last_gap
                candles = candles[last_gap:]
                LOG.warning(
                    "%s: ignored %d older 15m candles before historical gap; "
                    "using newest contiguous segment (%d candles)",
                    symbol,
                    discarded,
                    len(candles),
                )

            if len(candles) < MIN_CANDLES:
                raise RuntimeError(
                    f"{symbol}: newest contiguous 15m segment is too short "
                    f"after candle gap ({len(candles)}; need {MIN_CANDLES})"
                )

            LOG.info(
                "%s: SMC 15m data verified; latest_closed=%s; "
                "large_history_latest=%s; recent_window_latest=%s; "
                "contiguous_candles=%d",
                symbol,
                datetime.fromtimestamp(recent_latest / 1000, tz=timezone.utc).isoformat(),
                datetime.fromtimestamp(max(c.time for c in history) / 1000, tz=timezone.utc).isoformat(),
                datetime.fromtimestamp(recent_latest / 1000, tz=timezone.utc).isoformat(),
                len(candles),
            )
            return candles

        except RuntimeError as exc:
            last_error = exc
            if attempt == 3:
                raise
            LOG.warning(
                "%s; retrying independent recent-window verification (%d/3)",
                exc,
                attempt + 1,
            )
            time.sleep(2)

    raise RuntimeError(
        str(last_error) if last_error else
        f"{symbol}: closed 15m candle fetch failed"
    )


def _chart_candles_from_rows(rows: list[dict]) -> list[Candle]:
    """Convert Kraken OHLC rows to the Candle objects required by price plotting."""
    return [
        Candle(
            time=int(row["time"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0) or 0.0),
        )
        for row in rows
    ]


def _create_smc_50_candle_chart(
    symbol: str,
    candles: list[Candle],
    boxes: list[tuple[str, OrderBlock]],
    direction: str,
    impulse_candles: Optional[list[dict]] = None,
    impulse_15m_candles: Optional[list[dict]] = None,
    impulse_5m_candles: Optional[list[dict]] = None,
    smc_candles: Optional[list[Candle]] = None,
) -> str:
    """Render 1h price with time-projected 15m SMC boxes and four indicator panels."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    visible_count = 50
    start = max(0, len(candles) - visible_count)
    visible = candles[start:]
    if len(visible) < visible_count:
        raise ValueError(f"{symbol}: fewer than 50 closed candles for SMC chart")

    fig, axes = plt.subplots(
        5, 1, figsize=(14, 19), dpi=140,
        gridspec_kw={"height_ratios": [3.8, 1.3, 1.3, 1.3, 1.3]},
        constrained_layout=True,
    )
    ax, impulse_1h_ax, rsi_ax, impulse_15m_ax, impulse_5m_ax = axes
    try:
        for x, candle in enumerate(visible):
            rising = candle.close >= candle.open
            candle_color = "#159447" if rising else "#d93636"
            ax.vlines(x, candle.low, candle.high, color=candle_color, linewidth=1.0, zorder=3)
            body_low = min(candle.open, candle.close)
            body_height = abs(candle.close - candle.open)
            if body_height == 0:
                body_height = max((candle.high - candle.low) * 0.002, 1e-12)
            ax.add_patch(Rectangle(
                (x - 0.32, body_low),
                0.64,
                body_height,
                facecolor=candle_color,
                edgecolor=candle_color,
                linewidth=0.8,
                zorder=4,
            ))

        # SMC boxes are calculated on 15m candles and projected by timestamp
        # onto the 1h price axis; their source/creation indices are never treated
        # as 1h candle indices.
        source_smc = smc_candles or candles
        visible_hour_times = [int(item.time) for item in visible]
        def _hour_index_for_time(stamp):
            matches = [i for i, hour_stamp in enumerate(visible_hour_times)
                       if hour_stamp <= int(stamp)]
            return matches[-1] if matches else None

        for kind, block in boxes:
            if block.created_index >= len(source_smc):
                continue
            breakout = first_post_creation_breakout(block, source_smc)
            created_time = int(source_smc[block.created_index].time)
            box_start = _hour_index_for_time(created_time)
            if box_start is None:
                continue
            breakout_index = breakout[0] if breakout is not None else None
            if breakout_index is not None:
                breakout_time = int(source_smc[breakout_index].time)
                box_end = _hour_index_for_time(breakout_time)
                if box_end is None:
                    continue
            else:
                box_end = len(visible) - 1
            if box_start > box_end:
                continue

            box_low, box_high = ob_price_bounds(block)
            box_color = "#1687ff" if block.bias == 1 else "#e53935"
            kind_label = "Internal" if kind == "internal" else "Swing"
            ax.add_patch(Rectangle(
                (box_start - 0.35, box_low),
                max(0.7, box_end - box_start + 0.7),
                box_high - box_low,
                facecolor=box_color,
                edgecolor=box_color,
                linewidth=1.2,
                alpha=0.16,
                zorder=1,
            ))
            ax.text(
                box_start + 0.2,
                box_high,
                f"{kind_label} {'Bullish' if block.bias == 1 else 'Bearish'} OB",
                fontsize=7,
                color=box_color,
                va="bottom",
                zorder=5,
            )

            # Mark the exact first closed candle that broke this box.
            if breakout is not None:
                marker_x = box_end
                marker_y = visible[marker_x].close
                ax.scatter(
                    [marker_x],
                    [marker_y],
                    marker="^" if breakout[1] == "BUY" else "v",
                    s=55,
                    color=box_color,
                    edgecolors="black",
                    linewidths=0.45,
                    zorder=7,
                    label=f"{kind_label} {breakout[1]} breakout",
                )

        tick_positions = list(range(0, len(visible), 5))
        tick_labels = [
            datetime.fromtimestamp(visible[i].time / 1000, tz=timezone.utc).strftime("%m-%d %H:%M")
            for i in tick_positions
        ]
        ax.set_xticks(tick_positions)
        ax.set_xticklabels(tick_labels, rotation=35, ha="right")
        ax.set_title(
            f"{symbol} | 1h Price + Valid 15m SMC Order Blocks | "
            f"Last 50 closed 1h candles | {direction}"
        )
        ax.set_xlabel("UTC time (1h candles)")
        ax.set_ylabel("Price")
        ax.grid(True, alpha=0.22)

        def _draw_impulse_panel(panel_ax, source_candles, timeframe):
            if not source_candles or len(source_candles) < 43:
                panel_ax.text(0.5, 0.5, f"Impulse MACD {timeframe} unavailable",
                              ha="center", va="center", transform=panel_ax.transAxes)
                panel_ax.set_axis_off()
                return
            highs = [float(item["high"]) for item in source_candles]
            lows = [float(item["low"]) for item in source_candles]
            closes = [float(item["close"]) for item in source_candles]
            md, signal_line, histogram = calculate_impulse_macd(
                highs=highs, lows=lows, closes=closes,
                length_ma=34, length_signal=9,
            )
            first = max(0, len(source_candles) - 50)
            xx = list(range(len(source_candles) - first))
            visible_md = md[first:]
            visible_signal = signal_line[first:]
            panel_ax.plot(xx, visible_md, linewidth=1.5, label=f"Impulse MD ({timeframe})")
            panel_ax.plot(xx, visible_signal, linewidth=1.3, label="Impulse Signal")
            panel_ax.axhline(0, linewidth=0.8, alpha=0.6)
            panel_ax.set_title(f"Impulse MACD {timeframe} | MD + Signal", loc="left", fontsize=9)
            panel_ax.set_ylabel("Impulse")
            panel_ax.grid(True, alpha=0.22)
            panel_ax.legend(loc="upper left", ncol=2, fontsize=8)

        _draw_impulse_panel(impulse_1h_ax, impulse_candles, "1h")

        # RSI 1h and its EMA(9) signal line, based on the same closed hourly candles.
        if impulse_candles and len(impulse_candles) >= 30:
            closes_1h = [float(item["close"]) for item in impulse_candles]
            period = 14
            changes = [closes_1h[i] - closes_1h[i - 1] for i in range(1, len(closes_1h))]
            gains = [max(value, 0.0) for value in changes]
            losses = [max(-value, 0.0) for value in changes]
            rsi_all = [None] * len(closes_1h)
            avg_gain = sum(gains[:period]) / period
            avg_loss = sum(losses[:period]) / period
            if len(closes_1h) > period:
                rsi_all[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
                for i in range(period + 1, len(closes_1h)):
                    avg_gain = (avg_gain * (period - 1) + gains[i - 1]) / period
                    avg_loss = (avg_loss * (period - 1) + losses[i - 1]) / period
                    rsi_all[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
            valid = [float(value) for value in rsi_all if value is not None]
            signal_valid = []
            if valid:
                alpha = 2.0 / 10.0
                current = valid[0]
                for value in valid:
                    current = alpha * value + (1.0 - alpha) * current
                    signal_valid.append(current)
            rsi_signal_all = [None] * (len(rsi_all) - len(valid)) + signal_valid
            first = max(0, len(closes_1h) - 50)
            xx = list(range(len(closes_1h) - first))
            rsi_visible = rsi_all[first:]
            rsi_sig_visible = rsi_signal_all[first:]
            if all(value is not None for value in rsi_visible + rsi_sig_visible):
                rsi_ax.plot(xx, [float(v) for v in rsi_visible], linewidth=1.5, label="RSI (14)")
                rsi_ax.plot(xx, [float(v) for v in rsi_sig_visible], linewidth=1.3, label="RSI Signal (EMA 9)")
                rsi_ax.axhline(70, linestyle="--", linewidth=0.8, alpha=0.7)
                rsi_ax.axhline(50, linestyle=":", linewidth=0.8, alpha=0.6)
                rsi_ax.axhline(30, linestyle="--", linewidth=0.8, alpha=0.7)
                rsi_ax.set_ylim(0, 100)
                rsi_ax.set_ylabel("RSI")
                rsi_ax.set_title("RSI 1h (14) + Signal EMA(9)", loc="left", fontsize=9)
                rsi_ax.grid(True, alpha=0.22)
                rsi_ax.legend(loc="upper left", ncol=2, fontsize=8)
            else:
                rsi_ax.text(0.5, 0.5, "RSI 1h unavailable", ha="center", va="center",
                            transform=rsi_ax.transAxes)
                rsi_ax.set_axis_off()
        else:
            rsi_ax.text(0.5, 0.5, "RSI 1h unavailable", ha="center", va="center",
                        transform=rsi_ax.transAxes)
            rsi_ax.set_axis_off()

        _draw_impulse_panel(impulse_15m_ax, impulse_15m_candles, "15m")
        _draw_impulse_panel(impulse_5m_ax, impulse_5m_candles, "5m")

        descriptor, path = tempfile.mkstemp(prefix="scanner1_smc_50c_", suffix=".png")
        os.close(descriptor)
        fig.savefig(path, format="png", bbox_inches="tight")
        return path
    finally:
        plt.close(fig)


def create_report_chart(
    symbol: str,
    direction: str = "STATUS",
) -> str:
    """
    Build the common report chart for any symbol:
    latest 50 closed 15m price candles with valid SMC boxes above,
    and visual-only 1h Impulse MACD in the lower panel.
    """
    # Report images need enough recent history to calculate the SMC
    # ATR/structure, but do not need the scanner's full 5,000-candle
    # detection window. Keep this chart-only fetch bounded and independent
    # from the live breakout scanner's data path.
    rows = get_candles(
        symbol=symbol,
        timeframe=TF,
        limit=max(MIN_CANDLES + 20, 300),
        closed_only=True,
    )
    candles = [
        Candle(
            time=int(row["time"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0) or 0.0),
        )
        for row in rows
    ]
    # A report chart only needs 50 closed price candles. SMC boxes are
    # calculated from whatever history Kraken returned; a short history may
    # yield fewer/no boxes, but must not suppress the price chart itself.
    if len(candles) < 50:
        raise RuntimeError(
            f"{symbol}: fewer than 50 closed 15m candles for report chart "
            f"({len(candles)})"
        )

    # Do not reject report-only history for gaps. Kraken can omit intervals
    # with no trades; the available closed candles are still chartable.
    boxes = build_all_smc_boxes(candles)

    # Impulse MACD is a visual-only lower panel. Its data/API failure must
    # never prevent the primary 15m price + SMC chart from being delivered.
    impulse_candles = None
    try:
        impulse_candles = get_candles(
            symbol=symbol,
            timeframe="1h",
            limit=300,
            closed_only=True,
        )
    except Exception:
        LOG.exception(
            "%s: could not fetch visual-only 1h Impulse MACD candles; "
            "creating the price/SMC chart without that panel",
            symbol,
        )
    return _create_smc_50_candle_chart(
        symbol=symbol,
        candles=candles,
        boxes=boxes,
        direction=direction,
        impulse_candles=impulse_candles,
    )


def _scan_symbol(
    symbol: str,
    required_direction: Optional[str] = None,
    lookback: int = 1,
) -> Optional[dict]:
    """
    Each symbol is evaluated independently across its latest closed 15m
    candles. A direction constraint is optional and is not used by the
    independent Scanner 7.97 SMC reporting loop.
    """
    candles = _fetch_closed_15m_candles(symbol)
    boxes = build_all_smc_boxes(candles)
    if not boxes:
        return None

    latest_index = len(candles) - 1
    first_eligible_index = max(0, latest_index - max(1, int(lookback)) + 1)
    candidates = []

    for kind, block in boxes:
        breakout = first_post_creation_breakout(block, candles)
        if breakout is None:
            continue

        breakout_index, direction = breakout
        if breakout_index < first_eligible_index:
            continue
        if required_direction and direction != required_direction:
            continue

        breakout_candle = candles[breakout_index]
        low, high = ob_price_bounds(block)
        distance = (
            breakout_candle.close - high
            if direction == "BUY"
            else low - breakout_candle.close
        )
        creation_time = candles[block.created_index].time
        source_time = candles[block.source_index].time
        event_id = (
            f"{kind}:{block.bias}:{source_time}:"
            f"{creation_time}:{breakout_candle.time}"
        )

        candidates.append({
            "symbol": symbol,
            "direction": direction,
            "kind": kind,
            "bias": block.bias,
            "low": low,
            "high": high,
            "close": breakout_candle.close,
            "candle_time": breakout_candle.time,
            "creation_time": creation_time,
            "event_id": event_id,
            "distance": distance,
        })

    if not candidates:
        return None

    # One event per symbol per cycle: nearest breakout boundary first,
    # then the newest-created box if distances are equal.
    candidates.sort(
        key=lambda item: (
            item["distance"],
            -item["creation_time"],
        )
    )
    selected = candidates[0]
    # Carry chart inputs out of the worker; Matplotlib rendering is done
    # sequentially by the engine to avoid concurrent pyplot access.
    selected["_chart_candles"] = candles
    selected["_chart_boxes"] = boxes
    return selected


def _format_utc(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(
        timestamp_ms / 1000,
        tz=timezone.utc,
    ).strftime("%Y-%m-%d %H:%M:%S UTC")


def _format_percent(value: Optional[float]) -> str:
    if value is None:
        return "ناموجود"
    return f"{value:+.2f}%"


RATINGS_TIMEFRAMES = ("5m", "15m", "30m", "1h", "4h", "1d")


def _format_smc_rating(result: Optional[dict]) -> str:
    """Format one informational Technical Rating; never used as a filter."""
    if not result:
        return "ناموجود"
    rating = str(result.get("all_rating", "UNAVAILABLE")).upper()
    labels = {
        "STRONG_BUY": "🟢 خرید قوی",
        "BUY": "🟢 خرید",
        "NEUTRAL": "⚪ خنثی",
        "SELL": "🔴 فروش",
        "STRONG_SELL": "🔴 فروش قوی",
    }
    label = labels.get(rating, "ناموجود")
    score = result.get("overall_score")
    try:
        return f"{label} ({float(score):+.3f})" if score is not None else label
    except (TypeError, ValueError):
        return label


def _format_smc_rating_lines(results: dict[tuple[str, str], Optional[dict]], symbol: str) -> list[str]:
    return [
        f"  {timeframe}: {_format_smc_rating(results.get((symbol, timeframe)))}"
        for timeframe in RATINGS_TIMEFRAMES
    ]


def _build_smc_technical_ratings(symbols: list[str]) -> dict[str, list[str]]:
    """Calculate informational six-timeframe ratings, grouped by symbol for inline display."""
    ordered_symbols = list(dict.fromkeys(symbol for symbol in symbols if symbol))
    results: dict[tuple[str, str], Optional[dict]] = {}

    def calculate_one(symbol: str, timeframe: str):
        candles = get_rating_candles(symbol, timeframe)
        return calculate_technical_ratings(candles)

    tasks = [(symbol, timeframe) for symbol in ordered_symbols for timeframe in RATINGS_TIMEFRAMES]
    with ThreadPoolExecutor(
        max_workers=min(8, max(1, len(tasks))),
        thread_name_prefix="scanner1-smc-ratings",
    ) as executor:
        futures = {
            executor.submit(calculate_one, symbol, timeframe): (symbol, timeframe)
            for symbol, timeframe in tasks
        }
        for future in as_completed(futures):
            symbol, timeframe = futures[future]
            try:
                results[(symbol, timeframe)] = future.result()
            except Exception as exc:
                LOG.warning(
                    "%s informational Technical Rating unavailable for %s: %s",
                    symbol, timeframe, exc,
                )
                results[(symbol, timeframe)] = None

    return {
        symbol: _format_smc_rating_lines(results, symbol)
        for symbol in ordered_symbols
    }


def _build_alert_message(
    btc_event: dict,
    altcoin_events: list[dict],
    ratings_by_symbol: Optional[dict[str, list[str]]] = None,
    report_number: int = 1,
) -> str:
    """Build a BTC-triggered SMC report with recent other-symbol events as secondary sections."""
    ratings_by_symbol = ratings_by_symbol or {}
    digits = str(report_number).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    primary = btc_event
    is_buy = primary["direction"] == "BUY"
    marker = "🟢" if is_buy else "🔴"
    box_color = "آبی / صعودی" if is_buy else "قرمز / نزولی"
    box_kind = "Internal Order Block" if primary["kind"] == "internal" else "Swing Order Block"

    lines = [
        f"📦 SCANNER 7.97 | گزارش مستقل SMC شماره {digits}",
        "SMC ORDER-BLOCK BREAKOUT",
        "فقط کندل‌های بسته‌شده ۱۵ دقیقه‌ای",
        "محرک گزارش: شکست معتبر باکس بیت‌کوین؛ آلت‌کوین‌ها فقط بخش‌های تکمیلی هستند",
        "",
        f"{marker} {primary['direction']} | {primary['symbol']}",
        f"نوع باکس: {box_kind} | رنگ: {box_color}",
        f"محدوده باکس: {primary['low']:.10g} تا {primary['high']:.10g}",
        f"قیمت بسته‌شدن کندل شکست: {primary['close']:.10g}",
        f"زمان تشکیل باکس: {_format_utc(primary['creation_time'])}",
        f"زمان کندل شکست: {_format_utc(primary['candle_time'])}",
    ]
    if primary["symbol"] in ratings_by_symbol:
        lines.append("تکنیکال ریت اطلاعاتی:")
        lines.extend(ratings_by_symbol[primary["symbol"]])

    if "PF_XAUTUSD" in ratings_by_symbol and primary["symbol"] != "PF_XAUTUSD":
        lines.extend(["", "🟡 PF_XAUTUSD | طلا (اطلاعاتی، بدون نقش در محرک SMC)",
                      "تکنیکال ریت اطلاعاتی:", *ratings_by_symbol["PF_XAUTUSD"]])

    lines.extend([
        "",
        f"📋 سایر ارزهای دارای شکست جدید SMC در سه کندل بسته‌شده اخیر ({len(altcoin_events)} نماد)",
        "شکست‌های سایر ارزها در سه کندل بسته‌شده اخیر صرفاً به‌عنوان اطلاعات تکمیلی نمایش داده می‌شوند؛ جهت آن‌ها محدود به جهت بیت‌کوین نیست.",
    ])
    for index, event in enumerate(altcoin_events, start=1):
        event_marker = "🟢" if event["direction"] == "BUY" else "🔴"
        lines.extend([
            f"\n{index}. {event_marker} {event['direction']} | {event['symbol']}",
            f"تغییر روزانه: {_format_percent(event.get('change24h'))} | "
            f"ساعتی: {_format_percent(event.get('change1h'))}",
            f"نوع باکس: {'Internal Order Block' if event['kind'] == 'internal' else 'Swing Order Block'} | "
            f"محدوده: {event['low']:.10g} تا {event['high']:.10g}",
            f"قیمت بسته‌شدن شکست: {event['close']:.10g}",
            f"زمان تشکیل باکس: {_format_utc(event['creation_time'])}",
            f"زمان کندل شکست: {_format_utc(event['candle_time'])}",
        ])
        if event["symbol"] in ratings_by_symbol:
            lines.append("تکنیکال ریت اطلاعاتی:")
            lines.extend(ratings_by_symbol[event["symbol"]])

    if not altcoin_events:
        lines.append("در این چرخه، شکست جدید دیگری در سه کندل بسته‌شده اخیر پیدا نشد.")

    lines.extend([
        "",
        "فهرست شامل تمام نمادهای دارای رویداد جدید است؛ محدودیت تعداد برای متن گزارش وجود ندارد.",
        "تکنیکال ریت صرفاً اطلاعاتی است و هیچ نقشی در تأیید یا رد شکست SMC ندارد.",
        "گزارش فقط با شکست SMC بیت‌کوین صادر می‌شود؛ رویدادهای آلت‌کوین به‌تنهایی محرک گزارش نیستند.",
        "این گزارش مستقل از سیگنال معاملاتی BTC و موتور سیگنال 7.97 است.",
    ])
    return "\n".join(lines).strip()


def _attach_market_changes(events: list[dict]) -> None:
    """Attach Kraken 24h ticker change and closed-candle 1h change."""
    ticker_changes = {}
    try:
        for ticker in get_all_tickers():
            symbol = str(ticker.get("symbol", "")).upper()
            raw_change = ticker.get("change24h")
            if not symbol or raw_change is None:
                continue
            try:
                value = float(raw_change)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                ticker_changes[symbol] = value
    except Exception:
        LOG.exception("Could not retrieve Kraken ticker changes for SMC report")

    def one_hour_change(symbol: str) -> Optional[float]:
        try:
            candles = get_candles(
                symbol=symbol,
                timeframe="5m",
                limit=13,
                closed_only=True,
            )
            if len(candles) < 13:
                return None
            previous = float(candles[-13]["close"])
            current = float(candles[-1]["close"])
            if not math.isfinite(previous) or not math.isfinite(current) or previous == 0:
                return None
            return (current - previous) / previous * 100.0
        except Exception:
            LOG.exception("Could not calculate 1h change for %s", symbol)
            return None

    for event in events:
        event["change24h"] = ticker_changes.get(event["symbol"])
    with ThreadPoolExecutor(
        max_workers=SMC_SCAN_WORKERS,
        thread_name_prefix="scanner1-smc-change",
    ) as executor:
        futures = {
            executor.submit(one_hour_change, event["symbol"]): event
            for event in events
        }
        for future in as_completed(futures):
            futures[future]["change1h"] = future.result()


def _run_btc_smc_breakout_engine(
    state: dict,
    save_state: Callable[[dict], None],
    state_lock,
) -> bool:
    """
    Scanner-1 SMC trigger sequence adapted to Scanner 7.97 reporting:

    1. Scan BTC first, using only its latest fully closed 15m candle.
    2. If BTC has no new first-close OB breakout, stop immediately. Do not
       fetch or scan the altcoin universe and do not send a report.
    3. After a valid BTC event, scan other tradeable Futures symbols for
       first-close OB breakouts in the SAME direction within their latest
       three fully closed 15m candles.
    4. BTC is the sole report trigger. Altcoins are supplementary only.
    5. XAUT is always included as a status/chart reference, even without
       its own qualifying breakout.
    6. No SMC time cooldown: the engine scans continuously. Event IDs prevent
       duplicate reports. A newly delivered BTC report renews the separate
       7.97 one-hour authorization window.
    """
    smc_state = state.setdefault("smc", {})
    last_alerted = smc_state.setdefault("last_alerted_event", {})

    # STEP 1 — BTC is always checked first and alone can authorize a report.
    try:
        btc_event = _scan_symbol(BTC_SYMBOL, required_direction=None, lookback=1)
    except Exception as exc:
        LOG.warning("SMC BTC trigger scan failed: %s", exc)
        return False

    if not btc_event:
        LOG.info(
            "SMC report suppressed: BTC has no new valid OB breakout on the "
            "latest closed 15m candle; altcoin universe was not scanned"
        )
        return False

    if last_alerted.get(BTC_SYMBOL) == btc_event["event_id"]:
        LOG.info("SMC BTC event already reported; duplicate suppressed: %s", btc_event["event_id"])
        return False

    # STEP 2 — Only after BTC authorization, discover and scan other Futures.
    try:
        symbols = get_all_tradeable_symbols()
    except Exception:
        LOG.exception("Could not retrieve tradeable Futures symbols after BTC SMC trigger")
        symbols = []

    altcoin_symbols = list(dict.fromkeys(
        symbol for symbol in symbols if symbol and symbol != BTC_SYMBOL
    ))
    LOG.info(
        "BTC SMC %s trigger confirmed on latest closed 15m candle; "
        "scanning %d other Futures symbols for same-direction events in "
        "their latest three closed 15m candles",
        btc_event["direction"], len(altcoin_symbols),
    )

    other_events: list[dict] = []
    failures = 0
    if altcoin_symbols:
        with ThreadPoolExecutor(
            max_workers=SMC_SCAN_WORKERS,
            thread_name_prefix="scanner797-smc-after-btc",
        ) as executor:
            futures = {
                executor.submit(
                    _scan_symbol,
                    symbol,
                    btc_event["direction"],
                    3,
                ): symbol
                for symbol in altcoin_symbols
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    event = future.result()
                    if event and last_alerted.get(symbol) != event["event_id"]:
                        other_events.append(event)
                except Exception as exc:
                    failures += 1
                    LOG.warning("SMC post-BTC scan skipped %s: %s", symbol, exc)

    # BTC + same-direction altcoin events only. XAUT is a reference symbol,
    # not an independent trigger and not a reason to create a report.
    events = [btc_event, *other_events]
    _attach_market_changes(events)
    other_events.sort(
        key=lambda item: (
            item.get("change24h") is None,
            -(item.get("change24h") or 0.0),
            item["symbol"],
        )
    )

    LOG.info(
        "Scanner-1 SMC sequence completed: BTC trigger confirmed; "
        "%d/%d other symbols checked; %d errors; %d same-direction "
        "breakouts found in the latest three closed 15m candles",
        len(altcoin_symbols) - failures,
        len(altcoin_symbols),
        failures,
        len(other_events),
    )

    # Charts: BTC, XAUT always, and up to five qualifying altcoins.
    chart_events = [btc_event, *other_events[:5]]
    if not any(event["symbol"] == XAUT_SYMBOL for event in chart_events):
        try:
            xaut_candles = _fetch_closed_15m_candles(XAUT_SYMBOL)
            chart_events.append({
                "symbol": XAUT_SYMBOL,
                "direction": "NEUTRAL",
                "_chart_candles": xaut_candles,
                "_chart_boxes": build_all_smc_boxes(xaut_candles),
            })
        except Exception:
            LOG.exception("Could not prepare the always-included XAUT SMC status chart")

    # Preserve the Scanner 7.97 chart layout. SMC boxes are calculated from
    # closed 15m candles and projected by timestamp onto the 1h price chart.
    for event in chart_events:
        chart_candles = event.pop("_chart_candles", [])
        chart_boxes = event.pop("_chart_boxes", [])
        try:
            price_1h_rows = get_candles(
                symbol=event["symbol"], timeframe="1h", limit=300, closed_only=True,
            )
            price_1h_candles = _chart_candles_from_rows(price_1h_rows)
            impulse_15m_candles = get_candles(
                symbol=event["symbol"], timeframe="15m", limit=300, closed_only=True,
            )
            impulse_5m_candles = get_candles(
                symbol=event["symbol"], timeframe="5m", limit=300, closed_only=True,
            )
            event["chart_path"] = _create_smc_50_candle_chart(
                symbol=event["symbol"],
                candles=price_1h_candles,
                boxes=chart_boxes,
                direction=event["direction"],
                impulse_candles=price_1h_rows,
                impulse_15m_candles=impulse_15m_candles,
                impulse_5m_candles=impulse_5m_candles,
                smc_candles=chart_candles,
            )
        except Exception:
            LOG.exception("Could not create 50-candle SMC chart for %s", event["symbol"])
            event["chart_path"] = None

    ratings_symbols = list(dict.fromkeys([
        BTC_SYMBOL, XAUT_SYMBOL, *[event["symbol"] for event in other_events[:10]],
    ]))
    try:
        ratings_by_symbol = _build_smc_technical_ratings(ratings_symbols)
    except Exception:
        LOG.exception("Could not build informational Technical Ratings")
        ratings_by_symbol = {}

    today_tehran = datetime.now(TEHRAN_TZ).date().isoformat()
    current_smc_state = state.setdefault("smc", {})
    previous_report_count = (
        int(current_smc_state.get("scanner797_report_number_tehran", 0) or 0)
        if current_smc_state.get("scanner797_report_date_tehran") == today_tehran else 0
    )
    smc_report_number = previous_report_count + 1
    digits = str(smc_report_number).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    message = _build_alert_message(
        btc_event, other_events, ratings_by_symbol, smc_report_number
    )

    image_items = [
        {
            "symbol": event["symbol"],
            "path": event.get("chart_path"),
            "caption": (
                f"گزارش مستقل SMC شماره {digits} | "
                f"{'🟢' if event['direction'] == 'BUY' else '🔴' if event['direction'] == 'SELL' else '⚪'} "
                f"{event['direction']} | {event['symbol']} | "
                "SMC 15m boxes on 1h price | 1h RSI | Impulse MACD 1h/15m/5m"
            ),
        }
        for event in chart_events
        if event.get("chart_path") and os.path.isfile(event["chart_path"])
    ]

    # Deliver the BTC-authorized text report first. Persist event IDs only
    # after Telegram confirms delivery, so failed sends can be retried.
    send_message(message)
    delivered_at_ms = int(time.time() * 1000)
    with state_lock:
        smc_state = state.setdefault("smc", {})
        last_alerted = smc_state.setdefault("last_alerted_event", {})
        for event in events:
            last_alerted[event["symbol"]] = event["event_id"]
        smc_state["last_reported_direction"] = btc_event["direction"]
        smc_state["scanner797_last_triggered_ms"] = delivered_at_ms
        smc_state["scanner797_active_until_ms"] = delivered_at_ms + 60 * 60 * 1000
        smc_state["scanner797_report_date_tehran"] = today_tehran
        smc_state["scanner797_report_number_tehran"] = smc_report_number
        smc_state["scanner797_report_id"] = f"{today_tehran}-{smc_report_number}"
        save_state(state)

    try:
        if image_items:
            send_ordered_images(image_items)
    except Exception:
        LOG.exception("SMC text report was delivered, but one or more charts failed.")
    finally:
        for item in image_items:
            path = item.get("path")
            if path and os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    LOG.warning("Could not remove temporary SMC chart: %s", path)

    LOG.info(
        "BTC-authorized Scanner-1 SMC report #%d delivered; "
        "%d same-direction recent symbol events; 7.97 authorization renewed for 60 minutes",
        smc_report_number, len(other_events),
    )
    return True


def run_smc_breakout_engine(
    state: dict,
    save_state: Callable[[dict], None],
    state_lock,
) -> bool:
    """Run the BTC-triggered SMC report engine; return True only after report delivery."""
    try:
        return bool(_run_btc_smc_breakout_engine(state, save_state, state_lock))
    except Exception:
        LOG.exception("BTC-triggered SMC engine failed")
        return False



from __future__ import annotations
import argparse, base64, json, os, time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
import requests
from nexus.engine1 import MarketIntelligenceEngine, write_report
from nexus.engine2 import TrendIntelligenceEngine
from nexus.engine3 import EntryTradePlanner
from nexus.chart_reports import build_market_charts, closed_candles, macd_lines, rsi_series
from nexus.signal_archive import build_recommendation_events, load_merge_and_persist
from nexus.latest_results import save_latest_results
from nexus.asset_history import build_asset_snapshot, load_merge_and_persist as persist_asset_snapshot, selected_list_age_minutes
from nexus.cycle_state import load_cycle_state, save_cycle_state, previous_active_assets

HIGH_SCORE_ALERT_THRESHOLD = 80.0


PHASE_FA = {
    "leader_wave2_early": "شروع موج دوم پس از بازیابی از فرسودگی",
    "emerging_trend": "شروع روند تازه",
    "early_trend": "ابتدای روند",
    "healthy_mid_trend": "میانه سالم روند",
    "early_confirmation": "تأیید اولیه روند",
    "not_qualified": "واجد شرایط نیست",
}



TECHNICAL_TIMEFRAMES = ("5m", "15m", "30m", "1h", "4h", "1d")


def refresh_live_ticker_prices(context: dict[str, Any]) -> dict[str, Any]:
    """Refresh ticker prices immediately before Engine 2 selection and recommendation capture."""
    from nexus.market_data import KrakenPublicClient
    tickers = KrakenPublicClient().get_perpetual_tickers()
    latest = {
        str(item.get("symbol") or "").upper(): item
        for item in tickers if item.get("symbol")
    }
    if not latest or len(latest) < max(1, int(len(context.get("assets") or {}) * 0.5)):
        raise RuntimeError("Fresh Kraken ticker snapshot is incomplete; refusing to rank or archive recommendations at stale prices.")
    updated = 0
    for symbol, asset in (context.get("assets") or {}).items():
        ticker = latest.get(str(symbol).upper())
        try:
            price = float(ticker.get("last")) if ticker else None
        except (TypeError, ValueError):
            price = None
        asset["last_price"] = price if price is not None and price > 0 else None
        asset["last_price_source"] = "fresh_ticker_before_engine2" if asset["last_price"] else None
        if asset["last_price"] is not None:
            updated += 1
    context["price_refresh_at"] = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc
    ).isoformat()
    context["price_refresh_count"] = updated
    return context


def build_six_timeframe_analysis(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch only TradingView Recommend.All classifications for all six agreed timeframes."""
    from nexus.technical_ratings import fetch_technical_ratings
    fetched = fetch_technical_ratings(symbols)
    output: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        source = fetched.get(symbol, {})
        output[symbol] = {}
        ratings = source.get("ratings") or {}
        for tf in TECHNICAL_TIMEFRAMES:
            rating = ratings.get(tf)
            output[symbol][tf] = {
                "status": "ok" if rating in ("BULLISH", "BEARISH", "NEUTRAL") else "unavailable",
                "all_rating": rating or "UNAVAILABLE",
                "direction": "صعودی" if rating == "BULLISH" else "نزولی" if rating == "BEARISH" else "خنثی" if rating == "NEUTRAL" else "نامشخص",
                "source": source.get("source", "TradingView Recommend.All"),
                "ticker": source.get("ticker"),
            }
    return output

def format_six_tf_line(analysis: dict[str, Any]) -> str:
    """Return exactly six direction dots in fixed order: 5m, 15m, 30m, 1h, 4h, 1d."""
    labels = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "🟡"}
    return "".join(
        labels.get((analysis.get(tf) or {}).get("all_rating"), "⚪")
        for tf in TECHNICAL_TIMEFRAMES
    )

def format_technical_rating_detail(value: dict[str, Any] | None) -> str:
    ratings = value or {}
    if isinstance(ratings.get("ratings"), dict):
        ratings = ratings["ratings"]
    labels = {"BULLISH": "صعودی", "BEARISH": "نزولی", "NEUTRAL": "خنثی"}
    return " | ".join(
        f"{tf}={labels.get(str(ratings.get(tf) or '').upper(), 'ناموجود')}"
        for tf in TECHNICAL_TIMEFRAMES
    )


def format_six_alignment_line(
    item: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Six dots show whether each timeframe rating aligns with the BTC-permitted asset direction."""
    symbol = str(item.get("symbol") or "")
    ratings = item.get("technical_rating") or {}
    if isinstance(ratings.get("ratings"), dict):
        ratings = ratings["ratings"]
    if not ratings and (six_tf or {}).get(symbol):
        ratings = {
            tf: ((six_tf or {}).get(symbol, {}).get(tf) or {}).get("all_rating")
            for tf in TECHNICAL_TIMEFRAMES
        }
    direction = item.get("direction")
    expected = "BULLISH" if direction == "bullish" else "BEARISH" if direction == "bearish" else None
    opposite = "BEARISH" if expected == "BULLISH" else "BULLISH" if expected == "BEARISH" else None
    dots = {"aligned": "🟢", "conflict": "🔴", "neutral": "🟡", "missing": "⚪"}
    output = []
    for tf in TECHNICAL_TIMEFRAMES:
        value = str(ratings.get(tf) or "").upper()
        if value == "NEUTRAL":
            output.append(dots["neutral"])
        elif expected and value == expected:
            output.append(dots["aligned"])
        elif opposite and value == opposite:
            output.append(dots["conflict"])
        else:
            output.append(dots["missing"])
    return "".join(output)


def format_asset_summary(item: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None) -> str:
    """One canonical asset identity line shared by every NEXUS list/report."""
    direction = item.get("direction")
    circle = "🟢" if direction == "bullish" else "🔴" if direction == "bearish" else "⚪"
    symbol = item.get("symbol", "نامشخص")
    score = item.get("score", item.get("candidate_score"))
    score_text = f"{float(score):.1f}/100" if isinstance(score, (int, float)) else "ناموجود"
    hourly = item.get("hourly") or {}
    daily = item.get("daily") or {}
    hour_change = hourly.get("return_1h_pct")
    day_change = item.get("daily_return_24h_pct", daily.get("return_24h_pct"))
    def pct(value: Any) -> str:
        return f"{float(value):+.2f}%" if isinstance(value, (int, float)) else "ناموجود"
    rating_source = (six_tf or {}).get(symbol)
    dots = format_six_alignment_line(item, six_tf)
    rank = item.get("rank")
    rank_text = f" | رتبه {rank}" if rank is not None else ""
    rating_detail = item.get("technical_rating") or {}
    if not rating_detail and rating_source is not None:
        rating_detail = {tf: (rating_source.get(tf) or {}).get("all_rating") for tf in TECHNICAL_TIMEFRAMES}
    # Canonical row order in every report: direction dot, symbol, daily change,
    # hourly change, six aligned timeframe dots, then the detailed Technical Rating.
    return (f"{circle} {symbol} | رشد روزانه: {pct(day_change)} | رشد ساعتی: {pct(hour_change)} | "
            f"شش دایره هم‌سویی [5m,15m,30m,1h,4h,1d]: {dots} | "
            f"Technical Rating ALL: {format_technical_rating_detail(rating_detail)}"
            f"{rank_text} | امتیاز {score_text}")


def format_market_asset_summary(
    symbol: str, snapshot: dict[str, Any] | None,
    six_tf: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Use the same direction-first identity row for BTC, XAUT and ranked assets."""
    snapshot = snapshot or {}
    daily = snapshot.get("daily_trend") or {}
    frames = snapshot.get("timeframes") or {}
    h1 = frames.get("1h") or {}
    direction = daily.get("direction")
    if direction not in ("bullish", "bearish"):
        direction = h1.get("direction")
    circle = "🟢" if direction == "bullish" else "🔴" if direction == "bearish" else "⚪"
    stage = daily.get("trend_stage") or h1.get("trend_stage") or "unknown"
    stage_fa = {
        "developing": "ابتدای روند", "persistent": "میانه روند سالم",
        "late_or_extended": "انتهای روند/کشیده", "range_or_choppy": "رنج",
        "neutral": "خنثی", "strong_trend": "روند قوی", "developing_trend": "روند در حال شکل‌گیری",
        "weak_or_range": "ضعیف/رنج", "mixed": "ترکیبی",
    }.get(stage, stage)
    hourly_change = ((h1.get("momentum_pct") or {}).get("1bar"))
    daily_change = daily.get("return_24h_pct")
    rating = snapshot.get("technical_rating") or {}
    item = {
        "symbol": symbol, "direction": direction, "technical_rating": rating,
        "hourly": {"return_1h_pct": hourly_change},
        "daily_return_24h_pct": daily_change,
    }
    dots = format_six_alignment_line(item, six_tf)
    rating_detail = format_technical_rating_detail(rating)
    if rating_detail.endswith("ناموجود") and six_tf and six_tf.get(symbol):
        rating_detail = format_technical_rating_detail({
            tf: (six_tf[symbol].get(tf) or {}).get("all_rating") for tf in TECHNICAL_TIMEFRAMES
        })
    score = h1.get("trend_score")
    score_text = f"{float(score):+.0f}/100" if isinstance(score, (int, float)) else "ناموجود"
    price = snapshot.get("last_price", snapshot.get("last_closed_price"))
    direction_fa = {"bullish": "صعودی", "bearish": "نزولی"}.get(direction, "نامشخص")
    def pct(value: Any) -> str:
        return f"{float(value):+.2f}%" if isinstance(value, (int, float)) else "ناموجود"
    return (
        f"{circle} {symbol} | جهت روزانه: {direction_fa} "
        f"| مرحله: {stage_fa} | امتیاز روند 1H: {score_text} | شش دایره هم‌سویی [5m,15m,30m,1h,4h,1d]: {dots} | "
        f"Technical Rating ALL: {rating_detail} | رشد ۱ساعته: {pct(hourly_change)} | "
        f"رشد ۲۴ساعته: {pct(daily_change)} | قیمت: {price if price is not None else 'ناموجود'}"
    )


def format_btc_regime_report_lines(btc: dict[str, Any] | None, include_smc: bool = True) -> list[str]:
    """Show daily BTC scan permission first, followed by intraday BTC context."""
    btc = btc or {}
    regime = btc.get("regime_analysis") or {}
    frames = regime.get("timeframes") or {}
    legacy = btc.get("timeframes") or {}
    h1 = frames.get("1h") or legacy.get("1h") or {}
    h4 = frames.get("4h") or legacy.get("4h") or {}

    def direction_text(frame: dict[str, Any]) -> str:
        value = frame.get("direction_fa") or frame.get("direction") or "نامشخص"
        return {"bullish": "صعودی", "bearish": "نزولی", "neutral": "خنثی",
                "unknown": "نامشخص"}.get(value, value)

    def phase_text(frame: dict[str, Any]) -> str:
        value = frame.get("stage_fa") or frame.get("trend_lifecycle_stage_fa")
        if value:
            return str(value)
        raw = frame.get("stage") or frame.get("trend_lifecycle_stage") or frame.get("trend_stage") or "نامشخص"
        return {"early": "ابتدای روند", "middle": "میانه روند", "late": "انتهای روند",
                "range": "رنج", "transition": "گذار نامطمئن", "developing": "ابتدای روند",
                "persistent": "میانه روند", "late_or_extended": "انتهای روند",
                "range_or_choppy": "رنج"}.get(raw, raw)

    def strength_text(frame: dict[str, Any]) -> str:
        score = frame.get("trend_score")
        strength = frame.get("trend_strength_fa") or "ناموجود"
        return f"{strength} ({score})" if score is not None else str(strength)

    confidence = h1.get("confidence")
    confidence_text = f"{confidence}/100" if confidence is not None else "ناموجود"
    daily = btc.get("daily_trend") or {}
    daily_direction = {"bullish": "صعودی", "bearish": "نزولی", "neutral": "خنثی"}.get(daily.get("direction"), "نامشخص")
    daily_stage = {"developing": "ابتدای روند", "persistent": "میانه روند",
                   "late_or_extended": "انتهای روند", "range_or_choppy": "رنج",
                   "neutral": "خنثی"}.get(daily.get("trend_stage"), "نامشخص")
    lines = [
        f"روند روزانه BTC: {daily_direction} | مرحله: {daily_stage}",
        f"روند 1H BTC: {direction_text(h1)} | مرحله: {phase_text(h1)} | قدرت: {strength_text(h1)} | اطمینان: {confidence_text}",
        f"تأیید 4H BTC: {direction_text(h4)} | مرحله: {phase_text(h4)} | قدرت: {strength_text(h4)}",
    ]
    if include_smc:
        box = btc.get("smc_15m_latest_box") or {}
        lines.append(f"SMC Box 15M آخرین رنگ: {box.get('color_fa', 'نامشخص')}")
    return lines


def build_market_context_header(
    context: dict[str, Any] | None,
    six_tf: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Shared market and BTC context placed before every engine report."""
    context = context or {}
    market = context.get("market") or {}
    btc = context.get("btc") or {}
    btc_tf = btc.get("timeframes") or {}
    daily = btc.get("daily_trend") or {}
    state = market.get("market_state", market.get("regime", "range"))
    state_label = {
        "strong_bullish": "صعودی قدرتمند",
        "strong_bearish": "نزولی قدرتمند",
        "range": "رنج بازار؛ مجوز جهت‌دار فقط با روند معتبر BTC",
    }.get(state, "رنج بازار؛ مجوز جهت‌دار فقط با روند معتبر BTC")
    h1, h4 = btc_tf.get("1h") or {}, btc_tf.get("4h") or {}
    daily_direction = {"bullish": "صعودی", "bearish": "نزولی", "neutral": "خنثی"}.get(daily.get("direction"), "نامشخص")
    daily_stage = {"developing": "ابتدای روند", "persistent": "میانه روند",
                   "late_or_extended": "انتهای روند", "range_or_choppy": "رنج",
                   "neutral": "خنثی"}.get(daily.get("trend_stage"), "نامشخص")
    return [
        "🌍 وضعیت بازار و روند غالب",
        f"بازار: {state_label} | پهنا: صعودی {market.get('bullish_count', 0)} "
        f"({market.get('bullish_pct', 0)}%)، نزولی {market.get('bearish_count', 0)} "
        f"({market.get('bearish_pct', 0)}%)، خنثی {market.get('neutral_count', 0)}",
        "━━ وضعیت بیت‌کوین (BTC) ━━",
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        *format_btc_regime_report_lines(btc),
        "━━ وضعیت طلا (XAUT) ━━",
        format_market_asset_summary("PF_XAUTUSD", (context.get("assets") or {}).get("PF_XAUTUSD"), six_tf),
        "",
    ]


def build_engine1_report(context: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None) -> str:
    market = context.get("market") or {}
    btc = context.get("btc") or {}
    btc_tf = btc.get("timeframes") or {}
    btc_daily = btc.get("daily_trend") or {}
    lines = [
        "🌐 NEXUS FUTURES | موتور اول: گزارش هوشمندی بازار",
        "✅ اسکن موتور اول کامل شد.",
        f"زمان تولید: {context.get('generated_at', 'نامشخص')}",
        f"تعداد قراردادهای دائمی: {market.get('perpetual_universe_count', 0)}",
        f"داده 1H معتبر: {market.get('contracts_with_sufficient_1h_data', 0)} | داده ناکافی: {market.get('contracts_without_sufficient_1h_data', 0)}",
        f"جهت غالب بازار: {('صعودی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bullish' else 'نزولی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bearish' else 'بدون جهت غالب / رنج')}",
        f"مرحله روند بازار: {('روند صعودی قدرتمند' if market.get('market_phase') == 'strong_bullish_trend' else 'روند نزولی قدرتمند' if market.get('market_phase') == 'strong_bearish_trend' else 'رنج یا گذار')}",
        f"پهنای بازار: صعودی {market.get('bullish_count', 0)} ({market.get('bullish_pct', 0)}%) | نزولی {market.get('bearish_count', 0)} ({market.get('bearish_pct', 0)}%) | خنثی {market.get('neutral_count', 0)}",
        "",
        "BTC:",
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        *format_btc_regime_report_lines(btc),
        "طلا XAUT:",
        format_market_asset_summary("PF_XAUTUSD", (context.get("assets") or {}).get("PF_XAUTUSD"), six_tf),
        "",
        "رهبران قدرت نسبی در برابر BTC:",
    ]
    for item in (context.get("leaders") or [])[:15]:
        symbol = item.get("symbol", "?")
        dots = format_six_tf_line((six_tf or {}).get(symbol, {}))
        lines.append(f"• {symbol} | {dots}")
    lines.extend(["", "این موتور فقط وضعیت و زمینه بازار را تحلیل می‌کند و سیگنال ورود صادر نمی‌کند."])
    return "\n".join(lines)


def build_market_state_change_report(
    previous_state: str,
    context: dict[str, Any],
    six_tf: dict[str, dict[str, Any]],
) -> str:
    market = context.get("market") or {}
    current_state = market.get("market_state", market.get("regime", "range"))
    labels = {        "strong_bullish": "صعودی قدرتمند",
        "strong_bearish": "نزولی قدرتمند",
        "range": "رنج / بدون جهت غالب",
    }
    btc = context.get("btc") or {}
    btc_tfs = btc.get("timeframes") or {}
    xaut = (context.get("assets") or {}).get("PF_XAUTUSD") or {}
    xaut_tfs = xaut.get("timeframes") or {}
    def trend_line(source: dict[str, Any], timeframe: str) -> str:
        item = source.get(timeframe) or {}
        direction = item.get("direction", "نامشخص")
        score = item.get("trend_score")
        return f"{timeframe}: {direction} | قدرت {score if score is not None else 'ناموجود'}"
    xaut_price = xaut.get("last_price")
    bullish_pct = float(market.get("bullish_pct") or 0.0)
    bearish_pct = float(market.get("bearish_pct") or 0.0)
    net_breadth = bullish_pct - bearish_pct
    universe_count = market.get("perpetual_universe_count", 0)
    return "\n".join([
        "🔔 NEXUS FUTURES | تغییر وضعیت رژیم بازار",
        f"وضعیت قبلی: {labels.get(previous_state, previous_state)}",
        f"وضعیت جدید: {labels.get(current_state, current_state)}",
        f"زمان تشخیص: {context.get('generated_at', 'نامشخص')}",
        "",
        "📊 شاخص‌های عددی بازار:",
        f"تعداد قراردادهای بررسی‌شده: {universe_count}",
        f"پهنای صعودی: {market.get('bullish_count', 0)} ({bullish_pct:.1f}%) | پهنای نزولی: {market.get('bearish_count', 0)} ({bearish_pct:.1f}%) | خنثی: {market.get('neutral_count', 0)}",
        f"شاخص خالص پهنای بازار (صعودی منهای نزولی): {net_breadth:+.1f} واحد درصد",
        "",
        "بیت‌کوین (BTC):",
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        *format_btc_regime_report_lines(btc, include_smc=False),
        "",
        "طلا (XAUT):",
        format_market_asset_summary("PF_XAUTUSD", xaut, six_tf),
        trend_line(xaut_tfs, "1h"),
        trend_line(xaut_tfs, "4h"),
        "",
        "این پیام فقط هنگام تغییر واقعی یکی از سه وضعیت بازار ارسال می‌شود.",
    ])


def build_telegram_report(ranked: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None, market_context: dict[str, Any] | None = None, previous_scan_at: str | None = None) -> str:
    """Create a concise Persian Telegram report with evidence for every selected asset."""
    selected = ranked.get("selected_top_20") or ranked.get("selected_top_10") or []
    market = (market_context or {}).get("market") or {}
    btc = (market_context or {}).get("btc") or {}
    btc_tf = btc.get("timeframes") or {}
    btc_daily = btc.get("daily_trend") or {}
    permitted_direction = {"صعودی": "bullish", "نزولی": "bearish"}.get(btc_daily.get("direction"), btc_daily.get("direction"))
    if permitted_direction in ("bullish", "bearish"):
        selected = [x for x in selected if x.get("direction") == permitted_direction]
    else:
        selected = []
    xaut = ((market_context or {}).get("assets") or {}).get("PF_XAUTUSD") or {}
    xaut_tf = xaut.get("timeframes") or {}
    lines = [
        "🧠 NEXUS FUTURES | گزارش مغز روند",
        "🌍 نمای کلی بازار پیش از فهرست بیست ارز",
        f"جهت غالب بازار: {('صعودی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bullish' else 'نزولی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bearish' else 'بدون جهت غالب / رنج')}",
        f"مرحله روند بازار: {('روند صعودی قدرتمند' if market.get('market_phase') == 'strong_bullish_trend' else 'روند نزولی قدرتمند' if market.get('market_phase') == 'strong_bearish_trend' else 'رنج یا گذار')}",
        f"پهنای بازار: صعودی {market.get('bullish_count', 0)} ({market.get('bullish_pct', 0)}%) | نزولی {market.get('bearish_count', 0)} ({market.get('bearish_pct', 0)}%) | خنثی {market.get('neutral_count', 0)}",
        "━━ بیت‌کوین (BTC) ━━",
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        *format_btc_regime_report_lines(btc),
        "━━ طلا (XAUT) ━━",
        format_market_asset_summary("PF_XAUTUSD", xaut, six_tf),
        f"زمان تشکیل فهرست جدید: {ranked.get('generated_at', 'نامشخص')}",
        (
            f"⚠️ فهرست قبلی {selected_list_age_minutes(previous_scan_at):.0f} دقیقه عمر داشت و از حد ۳۰ دقیقه عبور کرده بود؛ در این چرخه از نو اسکن و جایگزین شد."
            if selected_list_age_minutes(previous_scan_at) is not None and selected_list_age_minutes(previous_scan_at) > 30
            else f"فهرست قبلی در این چرخه به‌روزرسانی شد؛ عمر پیش از بازسازی: {selected_list_age_minutes(previous_scan_at):.0f} دقیقه."
            if selected_list_age_minutes(previous_scan_at) is not None
            else "این نخستین فهرست ثبت‌شده است یا زمان فهرست قبلی موجود نیست."
        ),
        "",
        f"ارزیابی کل بازار: {ranked.get('universe_count', 0)} ارز | واجد شرایط: {ranked.get('eligible_count', 0)} | انتخاب نهایی: {len(selected)} از ۲۰",
        "مجوز اصلی انتخاب بیست ارز فقط روند روزانه BTC است: جهت صعودی/نزولی معتبر در ابتدای یا میانه روند. رنج، خنثی، انتهای روند یا داده قدیمی/نامعتبر، انتخاب را متوقف می‌کند. BTC در 1H/4H مجوز مستقل صادر نمی‌کند. همه ارزهای منتخب باید دقیقاً هم‌جهت با جهت مجاز روزانه BTC باشند.",
        "توجه: این فهرست نامزد بررسی ورود است، نه دستور معامله.",
        "",
        "📋 فهرست بیست ارز منتخب | تحلیل تکنیکال و دلایل انتخاب:",
    ]
    high_score_items = [
        item for item in selected
        if isinstance(item.get("score"), (int, float))
        and item["score"] >= HIGH_SCORE_ALERT_THRESHOLD
    ]
    if high_score_items:
        high_score_names = "، ".join(
            f"{item.get('symbol', 'نامشخص')} ({item['score']:.1f})"
            for item in high_score_items
        )
        lines.extend([
            "",
            f"🔥 هشدار امتیاز بسیار بالا (حداقل {HIGH_SCORE_ALERT_THRESHOLD:.0f}/100)",
            f"ارزهای واجد هشدار: {high_score_names}",
            "",
        ])
    if not selected:
        lines.append("امروز ارزی واجد شرایط انتخاب نشد؛ برای تکمیل فهرست، ارز رنج یا فرسوده اضافه نشده است.")
    for item in selected:
        daily = item.get("daily") or {}
        hourly = item.get("hourly") or {}
        direction = "صعودی" if item.get("direction") == "bullish" else "نزولی" if item.get("direction") == "bearish" else "خنثی"
        phase = PHASE_FA.get(item.get("phase"), item.get("phase", "نامشخص"))
        er7, er14 = daily.get("efficiency_ratio_7d"), daily.get("efficiency_ratio_14d")
        consistency, adx = daily.get("directional_consistency_7d"), daily.get("adx14")
        ret7, atr = daily.get("return_7d_pct"), daily.get("atr_pct")
        def fmt(value, suffix="", digits=2):
            return "ناموجود" if value is None else f"{value:.{digits}f}{suffix}"
        evidence = item.get("evidence") or []
        reasons = []
        if "multi_day_adx_er_persistence_confirmed" in evidence:
            reasons.append("قدرت و پایداری روند چندروزه با ADX/ER")
        if "daily_directional_trend_is_eligible" in evidence:
            reasons.append("جهت روزانه معتبر و قابل پیگیری")
        if "daily_leader_recovered_from_exhaustion_and_new_wave_is_early" in evidence:
            reasons.append("رهبر روزانه از فرسودگی عبور کرده و موج تازه‌اش در ابتدای مسیر است")
        if "1h_trend_is_developing_in_daily_direction" in evidence:
            reasons.append("روند ۱ساعته در جهت روند روزانه تازه در حال شکل‌گیری است")
        if "1h_trend_is_established_and_aligned" in evidence:
            reasons.append("روند ۱ساعته سالم و هم‌جهت با ۴ساعته/روزانه است")
        if "emerging_1h_4h_trend_allowed_before_daily_confirmation" in evidence:
            reasons.append("شروع روند در ۱ساعته و ۴ساعته؛ پیش از تأیید کامل روزانه")
        if item.get("daily_leader"):
            reasons.append("در گروه رهبران مثبت/منفی ۲۴ساعته بررسی ویژه شده است")
        lines.extend([
            format_asset_summary(item, six_tf) + f" | جهت: {direction}",
            f"مرحله: {phase}",
            "",
        ])
    lines.extend([
        "ترتیب شش دایره Technical Rating ALL: 5m، 15m، 30m، 1h، 4h، 1d.",
        "موتور دوم فقط رتبه‌بندی و انتخاب نامزد انجام می‌دهد؛ برنامه ورود هر ۲۰ نامزد در دکمه مستقل «نقطه ورود» ارائه می‌شود.",
    ])
    return "\n".join(lines)



HIGH_SCORE_ALERT_THRESHOLD = 80.0


def build_entry_report(
    result: dict[str, Any],
    six_tf: dict[str, dict[str, Any]] | None = None,
    market_context: dict[str, Any] | None = None,
) -> str:
    lines = build_market_context_header(market_context, six_tf) + [
        "🎯 NEXUS FUTURES | موتور سوم: برنامه ورود و معامله",
        f"نامزدهای بررسی‌شده از موتور دوم: {result.get('candidate_count', 0)} | ستاپ‌های آماده ورود: {result.get('setup_ready_count', 0)} | موارد منتظر تأیید 5M: {result.get('waiting_confirmation_count', 0)}",
        "این گزارش دستی خروجی آخرین چرخه موتور سوم را برای تمام ۲۰ نامزد نشان می‌دهد؛ وضعیت آماده/منتظر/نامعتبر جداگانه درج شده و به رسیدن قیمت به محدوده ورود وابسته نیست.",
        "ترتیب گزارش: ابتدا تمام ارزهای SETUP_READY و سپس سایر ارزهای منتخب موتور دوم؛ گزارش مستقیماً از snapshot کامل موتور سوم خوانده می‌شود.",
        "سطوح ساختاری بر پایه آخرین کندل بسته‌شده محاسبه می‌شوند؛ قیمت زنده جداگانه درج شده و باید هنگام اجرا دوباره بررسی شود.",
        "اهرم پایه برنامه 10x است؛ اگر فاصله حد ضرر ریسک مارجین را از سقف 30٪ عبور دهد، ستاپ در 10x رد می‌شود.",
        "خرید: حد ضرر زیر کف ساختاری 1H؛ فروش: حد ضرر بالای سقف ساختاری 1H. TPها از سقف‌ها/کف‌های پیش‌روی تأییدشده در 1H استخراج می‌شوند و ضریب ثابت ندارند.",
        "",
    ]
    all_plans = result.get("plans") or []
    daily_gate_direction = ((market_context or {}).get("btc") or {}).get("daily_trend", {}).get("direction")
    daily_gate_direction = {"صعودی": "bullish", "نزولی": "bearish"}.get(daily_gate_direction, daily_gate_direction)
    if daily_gate_direction in ("bullish", "bearish"):
        all_plans = [
            p for p in all_plans
            if p.get("direction", "bullish" if p.get("side") == "long" else "bearish" if p.get("side") == "short" else None)
            == daily_gate_direction
        ]
    else:
        all_plans = []
    # Reorder presentation only: retain every same-direction Engine 3 plan and all its fields.
    plans = sorted(all_plans, key=lambda plan: plan.get("status") != "setup_ready")
    if not all_plans:
        lines.append("موتور دوم نامزدی برای بررسی ورود انتخاب نکرده است.")
    elif not any(plan.get("status") == "setup_ready" for plan in all_plans):
        lines.append("هنوز هیچ‌یک از نامزدهای موتور دوم به وضعیت SETUP_READY نرسیده است؛ جزئیات همهٔ نامزدها در ادامه آمده است.")
    else:
        lines.append("✅ ابتدا ستاپ‌های آماده ورود (SETUP_READY)")
    for index, plan in enumerate(plans, 1):
        if index > 1 and plan.get("status") != "setup_ready" and plans[index - 2].get("status") == "setup_ready":
            lines.extend(["", "📋 سایر ارزهای منتخب موتور دوم | وضعیت و جزئیات کامل"])

        direction = "خرید 🟢" if plan.get("side") == "long" else "فروش 🔴" if plan.get("side") == "short" else "بدون جهت"
        symbol = plan.get("symbol", "نامشخص")
        dots = format_six_tf_line((six_tf or {}).get(symbol, {}))
        phase_value = plan.get("phase") or plan.get("candidate_phase")
        phase_label = PHASE_FA.get(phase_value, phase_value or "نامشخص")
        lines.append(format_asset_summary(plan, six_tf) + f" | مرحله: {phase_label} | {direction} | وضعیت: {plan.get('status', 'نامشخص')}")
        if plan.get("entry") is not None and plan.get("stop_loss") is not None:
            live_distance = plan.get("distance_live_to_entry_pct")
            live_distance_text = f"{live_distance:.3f}%" if isinstance(live_distance, (int, float)) else "ناموجود"
            targets = plan.get("targets") or {}
            margin = plan.get("estimated_margin_gain_pct_at_10x") or {}
            planned = plan.get("plan_status") == "provisional_structural_plan"
            target_text = " | ".join(f"TP{i} {targets[f'tp{i}']:.8g}" for i in range(1, 5) if f"tp{i}" in targets)
            lines.extend([
                f"وضعیت برنامه: {'سطوح محاسبه شده؛ هنوز تأیید ورود صادر نشده' if planned else plan.get('plan_status', 'محاسبه شده')}",
                f"قیمت مرجع آخرین کندل 5M: {plan.get('current_reference_price', 0):.8g}",
                f"قیمت زنده فعلی: {plan.get('live_price') if plan.get('live_price') is not None else 'ناموجود'} | فاصله قیمت زنده تا ورود: {live_distance_text} | داخل محدوده ورود: {'بله' if plan.get('live_price_inside_entry_zone') else 'خیر/نامشخص'}",
                f"کف/سقف ۵دقیقه‌ای محاسبه‌شده: کف {plan.get('swing_low_5m', plan.get('swing_reference', 0)):.8g} | سقف {plan.get('swing_high_5m', plan.get('swing_reference', 0)):.8g} | سطح مرجع ورود: {plan.get('swing_reference', 0):.8g} ({plan.get('swing_reference_type', 'ساختار اخیر')})",
                f"کف/سقف ساختاری ۱ساعته: کف {plan.get('hourly_structural_floor_1h', 0):.8g} | سقف {plan.get('hourly_structural_ceiling_1h', 0):.8g}",
                f"ورود Limit بهینه: {plan['entry']:.8g} | محدوده: {plan.get('entry_zone', {}).get('low', plan['entry']):.8g} تا {plan.get('entry_zone', {}).get('high', plan['entry']):.8g}",
                f"فاصله ورود از کف/سقف ساختاری: {plan.get('distance_entry_from_swing_pct', 0):.3f}% | فاصله قیمت مرجع 5M تا ورود: {plan.get('distance_to_entry_pct', 0):.3f}%",
                f"حد ضرر بر اساس کف/سقف 1H: {plan['stop_loss']:.8g} ({plan.get('stop_reference', 'ساختار 1H')}) | سطح ساختاری مبنا: {plan.get('stop_structure_level_1h', 0):.8g} | حاشیه ATR: {plan.get('stop_atr_buffer_1h', 0):.8g} | فاصله SL: {plan.get('risk_pct_price', 0):.2f}%",
                f"حد سودهای ساختاری 1H: {target_text if target_text else 'مقاومت/حمایت تأییدشدهٔ پیش‌رو پیدا نشد؛ هدف عددی جعل نشد.'}",
                f"فاصله ساختاری اهداف از ورود: {' | '.join(f'{key.upper()} {value:.2f}%' for key, value in (plan.get('target_distances_pct') or {}).items()) or 'ناموجود؛ بدون ضریب ثابت'}",
            ])
            if plan.get("recommended_leverage") is not None:
                lines.append(f"اهرم پیشنهادی: {plan['recommended_leverage']}x | زیان مارجین تا SL: {plan.get('margin_loss_pct_at_recommended_leverage', 0):.1f}%")
            if plan.get("estimated_margin_gain_pct_at_recommended_leverage"):
                gains = plan["estimated_margin_gain_pct_at_recommended_leverage"]
                lines.append(f"بازده مارجین در اهرم پیشنهادی: TP1 {gains.get('tp1', 0):.1f}% | TP2 {gains.get('tp2', 0):.1f}% | TP3 {gains.get('tp3', 0):.1f}%")
            if margin:
                lines.append(f"بازده مارجین در اهرم ثابت 10x: TP1 {margin.get('tp1', 0):.1f}% | TP2 {margin.get('tp2', 0):.1f}% | TP3 {margin.get('tp3', 0):.1f}%")
            lines.append(f"تأیید 5M: روند {'تأیید' if plan.get('five_minute_trend_confirmed') else 'تأیید نشده'} | حجم {'تأیید' if plan.get('five_minute_volume_confirmed') else 'تأیید نشده'} | محرک: {plan.get('trigger') or 'هنوز تشکیل نشده'}")
            if plan.get("risk_warning"):
                lines.append("⚠️ " + plan["risk_warning"])
            if planned:
                lines.append("⏳ این سطوح برنامه‌ریزی اولیه‌اند؛ تا تأیید 5M و رسیدن قیمت به محدوده Limit، ورود قطعی نیست.")
        else:
            lines.append("علت: " + plan.get("reason", "داده یا ساختار کافی برای محاسبه سطوح ورود وجود ندارد."))
        lines.append("")
    lines.append("این گزارش پیشنهاد اجرایی خودکار یا ارسال سفارش نیست؛ فقط برنامه تحلیلی است.")
    return "\n".join(lines)


def telegram_keyboard() -> dict[str, Any]:
    return {"inline_keyboard": [
        [{"text": "📊 لیست ۲۰ ارز", "callback_data": "show_top20"}],
        [{"text": "🎯 نقطه ورود و تحلیل کامل ۲۰ ارز", "callback_data": "entry_points"}],
        [{"text": "🔄 اسکن کامل بازار", "callback_data": "full_scan"}],
        [{"text": "📚 آرشیو سیگنال‌های نهایی", "callback_data": "signal_archive"}],
    ]}


def send_telegram_report(message: str, token: str, chat_id: str) -> None:
    if not token or not chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID repository secrets")
    chunks = []
    remaining = message
    while len(remaining) > 3800:
        split = remaining.rfind("\n\n", 0, 3800)
        if split < 1000:
            split = remaining.rfind("\n", 0, 3800)
        if split < 1:
            split = 3800
        chunks.append(remaining[:split])
        remaining = remaining[split:].lstrip()
    if remaining:
        chunks.append(remaining)
    for index, chunk in enumerate(chunks):
        payload = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
        if index == len(chunks) - 1:
            payload["reply_markup"] = telegram_keyboard()
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json=payload,
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram API rejected report: {payload}")


def send_telegram_photo(path: str, caption: str, token: str, chat_id: str) -> None:
    if not token or not chat_id:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID repository secrets")
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with open(path, "rb") as photo:
                response = requests.post(
                    f"https://api.telegram.org/bot{token}/sendPhoto",
                    data={"chat_id": chat_id, "caption": caption[:1000]},
                    files={"photo": photo},
                    timeout=45,
                )
            if response.status_code == 429 and attempt < 2:
                retry_after = response.json().get("parameters", {}).get("retry_after", 2)
                time.sleep(min(10, max(1, int(retry_after))))
                continue
            response.raise_for_status()
            payload = response.json()
            if not payload.get("ok"):
                raise RuntimeError(f"Telegram sendPhoto failed: {payload}")
            return
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise
    if last_error:
        raise last_error


def send_engine2_charts(manifest: dict[str, Any], ranked: dict[str, Any], six_tf: dict[str, dict[str, Any]], token: str, chat_id: str) -> None:
    for item in (ranked.get("selected_top_20") or []):
        symbol = item.get("symbol", "")
        chart = manifest.get(symbol) or {}
        path = chart.get("path")
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Chart image missing for Engine 2 asset {symbol}")
        phase = PHASE_FA.get(item.get("phase"), item.get("phase", "نامشخص"))
        caption = f"🧠 موتور دوم | {format_asset_summary(item, six_tf)} | مرحله: {phase}"
        send_telegram_photo(path, caption, token, chat_id)


def send_engine3_charts(manifest: dict[str, Any], entry_result: dict[str, Any], six_tf: dict[str, dict[str, Any]], token: str, chat_id: str) -> None:
    # Keep Engine 3's internal plans intact; publish charts only for confirmed setups.
    for plan in (entry_result.get("plans") or []):
        if plan.get("status") != "setup_ready":
            continue
        symbol = plan.get("symbol", "")
        chart = manifest.get(symbol) or {}
        path = chart.get("path")
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Chart image missing for Engine 3 asset {symbol}")
        status = plan.get("status", "نامشخص")
        caption = f"🎯 موتور سوم | {format_asset_summary(plan, six_tf)} | وضعیت: {status}"
        if plan.get("entry") is not None and plan.get("stop_loss") is not None:
            targets = plan.get("targets") or {}
            caption += (
                f" | Entry: {plan['entry']:.8g}"
                f" | SL: {plan['stop_loss']:.8g}"
                f" | TP1: {targets.get('tp1', 0):.8g}"
                f" | TP2: {targets.get('tp2', 0):.8g}"
                f" | TP3: {targets.get('tp3', 0):.8g}"
                + (f" | TP4: {targets['tp4']:.8g}" if "tp4" in targets else "")
                + f" | Status: {status}"
            )
        else:
            caption += f" | {plan.get('reason', 'داده کافی برای محاسبه سطوح وجود ندارد.')}"
        send_telegram_photo(path, caption, token, chat_id)


def main():
    parser = argparse.ArgumentParser(description="NEXUS FUTURES — three-engine market scan and canonical top-twenty handoff")
    parser.add_argument("--output-dir", default="output")
    args = parser.parse_args()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    github_token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    os.makedirs(args.output_dir, exist_ok=True)

    cycle_state, state_sha = load_cycle_state(github_token, repository)
    # Every execution performs one complete fresh market scan.

    context = MarketIntelligenceEngine().run()
    # The market scan can take several minutes; refresh live prices immediately
    # before ranking so every recommendation can be archived at its signal price.
    refresh_live_ticker_prices(context)
    context_path = os.path.join(args.output_dir, "engine1_context.json")
    trend_path = os.path.join(args.output_dir, "engine2_top20.json")
    telegram_path = os.path.join(args.output_dir, "engine2_telegram_report.txt")
    entry_path = os.path.join(args.output_dir, "engine3_entry_plans.json")
    entry_report_path = os.path.join(args.output_dir, "engine3_entry_report.txt")
    write_report(context, context_path)
    ranked = TrendIntelligenceEngine().run(context)
    btc_daily_direction = ((context.get("btc") or {}).get("daily_trend") or {}).get("direction")
    btc_daily_direction = {"صعودی": "bullish", "نزولی": "bearish"}.get(btc_daily_direction, btc_daily_direction)
    if btc_daily_direction in ("bullish", "bearish"):
        ranked["selected_top_20"] = [
            item for item in (ranked.get("selected_top_20") or ranked.get("selected_top_10") or [])
            if item.get("direction") == btc_daily_direction
        ][:20]
    else:
        ranked["selected_top_20"] = []
    # Keep the legacy key as an alias so older consumers never fall back to a
    # stale/opposite-direction list; both keys carry the same 20-item maximum.
    ranked["selected_top_10"] = ranked["selected_top_20"]
    ranked["generated_at"] = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc
    ).isoformat()
    # Only the previous Engine 2 selected list defines an active recommendation.
    # The full technical scan universe must never be treated as already selected.
    previous_active = previous_active_assets(cycle_state)
    recommendation_events = build_recommendation_events(ranked, context, previous_active)
    signal_archive = load_merge_and_persist(recommendation_events, github_token, repository)
    archive_output_path = os.path.join(args.output_dir, "signal_archive.json")
    with open(archive_output_path, "w", encoding="utf-8") as f:
        json.dump(signal_archive, f, ensure_ascii=False, indent=2)
    with open(trend_path, "w", encoding="utf-8") as f:
        json.dump(ranked, f, ensure_ascii=False, indent=2)
    entry_result = EntryTradePlanner().run(ranked)
    candidate_by_symbol = {str(item.get("symbol")): item for item in (ranked.get("selected_top_20") or ranked.get("selected_top_10") or [])}
    for plan in entry_result.get("plans") or []:
        candidate = candidate_by_symbol.get(str(plan.get("symbol") or ""), {})
        for field in ("score", "rank", "technical_rating", "hourly", "daily", "daily_return_24h_pct", "phase"):
            if candidate.get(field) is not None:
                plan[field] = candidate[field]
    with open(entry_path, "w", encoding="utf-8") as f:
        json.dump(entry_result, f, ensure_ascii=False, indent=2)
    chart_dir = os.path.join(args.output_dir, "charts")
    chart_symbols = [x.get("symbol") for x in ranked.get("selected_top_20") or ranked.get("selected_top_10", []) if x.get("symbol")]
    context_chart_symbols = ["PF_XBTUSD", "PF_XAUTUSD"]
    chart_manifest = build_market_charts(list(dict.fromkeys(context_chart_symbols + chart_symbols)), chart_dir)
    leader_symbols = [
        item.get("symbol") for item in (context.get("leaders") or [])[:15]
        if item.get("symbol")
    ]
    technical_symbols = list(dict.fromkeys(context_chart_symbols + chart_symbols + leader_symbols))
    six_tf_analysis = build_six_timeframe_analysis(technical_symbols)
    six_tf_path = os.path.join(args.output_dir, "six_timeframe_technical.json")
    with open(six_tf_path, "w", encoding="utf-8") as f:
        json.dump(six_tf_analysis, f, ensure_ascii=False, indent=2)
    chart_manifest_path = os.path.join(args.output_dir, "chart_manifest.json")
    with open(chart_manifest_path, "w", encoding="utf-8") as f:
        json.dump(chart_manifest, f, ensure_ascii=False, indent=2)

    # Persist this cycle's refreshed selection and its first hourly asset observations.
    scan_at = ranked.get("generated_at") or context.get("generated_at") or __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
    asset_snapshot = build_asset_snapshot(ranked, context, six_tf_analysis)
    asset_history = persist_asset_snapshot(asset_snapshot, github_token, repository)
    asset_history_path = os.path.join(args.output_dir, "selected_assets_hourly.json")
    with open(asset_history_path, "w", encoding="utf-8") as f:
        json.dump(asset_history, f, ensure_ascii=False, indent=2)

    current_market_state = (context.get("market") or {}).get("market_state", "range")
    previous_market_state = cycle_state.get("last_market_state")
    market_state_changed = (
        previous_market_state in ("strong_bullish", "strong_bearish", "range")
        and current_market_state != previous_market_state
    )
    active_selected_assets = {
        item["symbol"]: item["direction"]
        for item in (ranked.get("selected_top_20") or ranked.get("selected_top_10") or [])
        if item.get("symbol") and item.get("direction") in ("bullish", "bearish")
    }
    next_state = {
        **{key: value for key, value in cycle_state.items()
           if key not in ("technical_analysis", "previous_scan_symbols", "last_cycle_type")},
        "schema_version": "nexus.full-scan-state.v3",
        "last_cycle_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "last_scan_at": scan_at,
        "last_market_state": current_market_state,
        "last_market_state_change_at": scan_at if market_state_changed else cycle_state.get("last_market_state_change_at"),
        "active_selected_assets": active_selected_assets,
        "previous_selected_symbols": list(active_selected_assets),
    }

    engine1_report = build_engine1_report(context, six_tf_analysis)
    report = build_telegram_report(ranked, six_tf_analysis, context, cycle_state.get("last_scan_at"))
    entry_report = build_entry_report(entry_result, six_tf_analysis, context)
    engine1_report_path = os.path.join(args.output_dir, "engine1_telegram_report.txt")
    with open(engine1_report_path, "w", encoding="utf-8") as f:
        f.write(engine1_report)
    with open(telegram_path, "w", encoding="utf-8") as f:
        f.write(report)
    with open(entry_report_path, "w", encoding="utf-8") as f:
        f.write(entry_report)

    # Publish one durable, atomic snapshot only after all three engines and reports
    # are complete. Telegram buttons read this snapshot, never transient run files.
    # One self-contained package for this completed cycle, including exact PNG bytes.
    engine2_chart_symbols = list(dict.fromkeys(
        item.get("symbol") for item in (ranked.get("selected_top_10") or [])
        if item.get("symbol")
    ))
    engine3_chart_symbols = list(dict.fromkeys(
        plan.get("symbol") for plan in (entry_result.get("plans") or [])        if plan.get("status") == "setup_ready" and plan.get("symbol")
    ))
    package_chart_symbols = list(dict.fromkeys(
        context_chart_symbols + engine2_chart_symbols + engine3_chart_symbols
    ))
    chart_images: dict[str, str] = {}
    durable_chart_manifest: dict[str, dict[str, Any]] = {}
    for symbol in package_chart_symbols:
        chart = chart_manifest.get(symbol) or {}
        chart_path = chart.get("path")
        if not chart_path or not os.path.isfile(chart_path):
            raise RuntimeError(f"Cannot save a complete latest-cycle package: chart missing for {symbol}")
        with open(chart_path, "rb") as image_file:
            chart_images[symbol] = base64.b64encode(image_file.read()).decode("ascii")
        durable_chart_manifest[symbol] = {key: value for key, value in chart.items() if key != "path"}

    latest_snapshot = {
        "schema_version": "nexus.latest-results.v2",
        "completed_at": scan_at,
        "market_state": current_market_state,
        "engine1_report": engine1_report,
        "engine2_report": report,
        "engine3_report": entry_report,
        "engine1_context": context,
        "engine2": ranked,
        "engine3": entry_result,
        "six_timeframe_technical": six_tf_analysis,
        "chart_manifest": durable_chart_manifest,
        "chart_images": chart_images,
        "engine2_chart_symbols": engine2_chart_symbols,
        "engine3_chart_symbols": engine3_chart_symbols,
        "package_chart_symbols": package_chart_symbols,
    }
    latest_snapshot_sha = save_latest_results(
        latest_snapshot, github_token, repository
    )
    if market_state_changed:
        transition_report = build_market_state_change_report(
            previous_market_state, context, six_tf_analysis
        )
        send_telegram_report(transition_report, token, chat_id)
    state_sha = save_cycle_state(next_state, state_sha, github_token, repository)

    # Deliver the consolidated full-cycle report before optional chart uploads.
    # It already contains market breadth, BTC/XAUT context, each selected asset's
    # BUY/SELL direction, and six-timeframe Technical Rating ALL. A chart delivery
    # failure must never leave the user with only a partial technical update.
    send_telegram_report(report, token, chat_id)

    for symbol, label in (("PF_XBTUSD", "BTC"), ("PF_XAUTUSD", "طلا XAUT")):
        chart = chart_manifest.get(symbol) or {}
        path = chart.get("path")
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Market context chart missing for {symbol}")
        dots = format_six_tf_line(six_tf_analysis.get(symbol, {}))
        send_telegram_photo(path, f"🌍 نمای کلی بازار | {label} | {dots} | پیش از فهرست بیست ارز منتخب", token, chat_id)
    send_engine2_charts(chart_manifest, ranked, six_tf_analysis, token, chat_id)
    # Engine 3 plans are delivered manually through the dedicated entry-points button.
    # Automatic final signals are emitted only by independent_runner after live zone touch.
    send_telegram_report(
        "✅ چرخه کامل NEXUS به پایان رسید. بازار و فهرست نامزدهای ابتدای روند دوباره از نو ارزیابی شدند؛ چرخه بعد نیز اسکن و انتخاب تازه انجام می‌دهد.",
        token, chat_id,
    )
    print(json.dumps({
        "status": "ok", "cycle": "full_market_rescan", "next_cycle": "full_market_rescan",
        "telegram_status": "sent",
        "engine1_schema": context["schema_version"],
        "engine2_schema": ranked["schema_version"],
        "engine3_schema": entry_result["schema_version"],
        "universe": ranked["universe_count"], "eligible": ranked["eligible_count"],
        "selected": ranked["selected_count"], "entry_ready": entry_result["setup_ready_count"],
        "top_symbols": [x["symbol"] for x in ranked["selected_top_10"]],
        "engine1_output": context_path, "engine2_output": trend_path,
        "engine3_output": entry_path, "entry_report": entry_report_path,
        "chart_manifest": chart_manifest_path, "chart_count": len(chart_manifest),
        "six_tf_analysis": six_tf_path, "signal_archive": archive_output_path,
        "selected_assets_hourly_archive": asset_history_path,
        "new_recommendation_entries": len(recommendation_events),
        "market_state_changed": market_state_changed,
        "telegram_report": telegram_path, "state_sha": state_sha,
        "latest_results_sha": latest_snapshot_sha,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
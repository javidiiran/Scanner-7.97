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
TF_LOOKBACK_HOURS = {"5m": 72, "15m": 120, "30m": 240, "1h": 480, "4h": 1440, "1d": 7200}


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
    """Calculate full 26-vote Technical Ratings concurrently on six closed-candle timeframes."""
    from nexus.market_data import KrakenPublicClient
    from nexus.technical_ratings import calculate_technical_rating
    client = KrakenPublicClient(workers=2)
    fetchers = {
        "5m": client.get_many_5m, "15m": client.get_many_15m,
        "30m": client.get_many_30m, "1h": client.get_many_1h,
        "4h": client.get_many_4h,
        "1d": lambda syms, lookback_hours: client.get_many_1d(
            syms, lookback_days=max(1, lookback_hours // 24)
        ),
    }
    now_ms = int(__import__("datetime").datetime.now(__import__("datetime").timezone.utc).timestamp() * 1000)
    def fetch_timeframe(tf: str, fetch: Any) -> tuple[str, dict[str, list[dict]], set[str]]:
        raw, failures = fetch(symbols, lookback_hours=TF_LOOKBACK_HOURS[tf])
        failed = set(failures)
        # 220 closed bars match the validated Scanner 1 warm-up for all 26 components.
        # Retry only deficient symbols once instead of repeating two full rounds.
        retry = sorted(
            symbol for symbol in symbols
            if symbol in failed or len(closed_candles(raw.get(symbol, []), tf, now_ms)) < 220
        )
        if retry:
            retry_raw, retry_failures = fetch(retry, lookback_hours=TF_LOOKBACK_HOURS[tf])
            raw.update(retry_raw)
            failed.difference_update(retry)
            failed.update(retry_failures)
            failed.update(symbol for symbol in retry if not retry_raw.get(symbol))
        return tf, raw, failed

    raw_by_tf: dict[str, dict[str, list[dict]]] = {}
    failed_by_tf: dict[str, set[str]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(fetch_timeframe, tf, fetch) for tf, fetch in fetchers.items()]
        for future in futures:
            tf, raw, failed = future.result()
            raw_by_tf[tf] = raw
            failed_by_tf[tf] = failed

    output = {}
    for symbol in symbols:
        output[symbol] = {}
        for tf in TECHNICAL_TIMEFRAMES:
            candles = closed_candles(raw_by_tf[tf].get(symbol, []), tf, now_ms)
            rating = calculate_technical_rating(candles)
            if rating.get("status") != "ok":
                rating["status"] = "fetch_error" if symbol in failed_by_tf[tf] else "insufficient_data"
                rating["direction"] = "نامشخص"
                rating["closed_candles"] = len(candles)
            output[symbol][tf] = rating
    return output

def format_six_tf_line(analysis: dict[str, Any]) -> str:
    """Show MA, OSC and combined ALL ratings, including an explicit reason for missing data."""
    labels = {
        "STRONG_BUY": ("خریدقوی", "🟢🟢"),
        "BUY": ("خرید", "🟢"),
        "NEUTRAL": ("خنثی", "🟡"),
        "SELL": ("فروش", "🔴"),
        "STRONG_SELL": ("فروش‌قوی", "🔴🔴"),
    }
    parts = []
    for tf in TECHNICAL_TIMEFRAMES:
        item = analysis.get(tf) or {}
        if item.get("status") != "ok":
            if item.get("status") == "insufficient_data" and item.get("closed_candles") is not None:
                parts.append(
                    f"{tf}: ⚪ تاریخچه ناکافی {item.get('closed_candles', 0)}/"
                    f"{item.get('required_candles', 220)}"
                )
            elif item.get("status") == "fetch_error":
                parts.append(f"{tf}: ⚪ خطای دریافت داده")
            else:
                parts.append(f"{tf}: ⚪ داده ناموجود")
            continue
        def rating_part(score_key: str, rating_key: str) -> str:
            rating = item.get(rating_key, "UNAVAILABLE")
            label, icon = labels.get(rating, ("نامشخص", "⚪"))
            score = item.get(score_key)
            value = f"{float(score):+.2f}" if score is not None else "—"
            return f"{icon}{label} {value}"
        parts.append(
            f"{tf} [MA: {rating_part('ma_score', 'ma_rating')} | "
            f"OSC: {rating_part('osc_score', 'osc_rating')} | "
            f"ALL: {rating_part('all_score', 'all_rating')} ]"
        )
    return " | ".join(parts)


def format_btc_regime_report_lines(btc: dict[str, Any] | None, include_smc: bool = True) -> list[str]:
    """Format the independent BTC regime analysis; never infer a live value when absent."""
    btc = btc or {}
    regime = btc.get("regime_analysis") or {}
    regime_tfs = regime.get("timeframes") or {}
    legacy_tfs = btc.get("timeframes") or {}
    h1 = regime_tfs.get("1h") or {}
    h4 = regime_tfs.get("4h") or {}
    legacy_h1 = legacy_tfs.get("1h") or {}
    legacy_h4 = legacy_tfs.get("4h") or {}

    def direction_fa(item: dict[str, Any]) -> str:
        value = item.get("direction_fa") or item.get("direction") or "نامشخص"
        return {"bullish": "صعودی", "bearish": "نزولی", "neutral": "خنثی",
                "unknown": "نامشخص"}.get(value, value)

    def confidence(item: dict[str, Any], fallback: dict[str, Any]) -> str:
        value = item.get("confidence")
        if value is None:
            value = fallback.get("trend_confidence")
        if value is None:
            return "اطمینان ناموجود"
        label = item.get("confidence_label_fa") or "تحلیلی"
        return f"اطمینان {float(value):.0f}/100 ({label})"

    h1_direction = direction_fa(h1 or legacy_h1)
    h1_stage = (h1.get("stage_fa") or "نامشخص") if h1 and h1.get("status") != "ok" else (
        h1.get("stage_fa") or legacy_h1.get("trend_lifecycle_stage_fa") or "نامشخص")
    h1_strength = (h1.get("trend_strength_fa") or "نامشخص") if h1 and h1.get("status") != "ok" else (
        h1.get("trend_strength_fa") or legacy_h1.get("trend_strength_fa") or legacy_h1.get("trend_score") or "نامشخص")
    h1_confidence = confidence(h1, legacy_h1)
    h4_direction = direction_fa(h4 or legacy_h4)
    h4_stage = (h4.get("stage_fa") or "نامشخص") if h4 and h4.get("status") != "ok" else (
        h4.get("stage_fa") or legacy_h4.get("trend_stage") or "نامشخص")
    h4_strength = (h4.get("trend_strength_fa") or "نامشخص") if h4 and h4.get("status") != "ok" else (
        h4.get("trend_strength_fa") or legacy_h4.get("trend_score") or "نامشخص")
    h4_confidence = confidence(h4, legacy_h4)
    lines = [
        f"روند 1H: {h1_direction} | جهت کلی بیت‌کوین | مرحله: {h1_stage} | قدرت: {h1_strength} | {h1_confidence}",
        f"زمینه اصلی بیت‌کوین 4H: {h4_direction} | مرحله: {h4_stage} | قدرت: {h4_strength} | {h4_confidence}",
    ]
    if include_smc:
        box = btc.get("smc_15m_latest_box") or {}
        lines.append(f"SMC Box 15M آخرین رنگ: {box.get('color_fa', 'نامشخص')}")
    evidence = h1.get("evidence_fa") or []
    if evidence:
        lines.append("شواهد تشخیص 1H: " + "، ".join(evidence[:5]))
    if h1.get("status") not in (None, "ok"):
        lines.append("کیفیت تشخیص 1H: داده یا تاریخچه کافی نیست؛ جهت/مرحله قطعی اعلام نشود.")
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
        "range": "رنج؛ هر دو جهت مجاز",
    }.get(state, "رنج؛ هر دو جهت مجاز")
    h1, h4 = btc_tf.get("1h") or {}, btc_tf.get("4h") or {}
    return [
        "🌍 وضعیت بازار و روند غالب",
        f"بازار: {state_label} | پهنا: صعودی {market.get('bullish_count', 0)} "
        f"({market.get('bullish_pct', 0)}%)، نزولی {market.get('bearish_count', 0)} "
        f"({market.get('bearish_pct', 0)}%)، خنثی {market.get('neutral_count', 0)}",
        "━━ وضعیت بیت‌کوین (BTC) ━━",
        *format_btc_regime_report_lines(btc),
        f"روزانه: {daily.get('direction', 'نامشخص')} | مرحله {daily.get('trend_stage', 'نامشخص')}",
        "تکنیکال ریت شش‌تایم‌فریمی BTC: "
        + format_six_tf_line((six_tf or {}).get("PF_XBTUSD", {})),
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
        *format_btc_regime_report_lines(btc),
        f"روند روزانه: {btc_daily.get('direction', 'نامشخص')} | مرحله: {btc_daily.get('trend_stage', 'نامشخص')}",
        f"BTC | تکنیکال ریت (5m، 15m، 30m، 1h، 4h، 1d): {format_six_tf_line((six_tf or {}).get('PF_XBTUSD', {}))}",
        f"طلا XAUT | تکنیکال ریت (5m، 15m، 30m، 1h، 4h، 1d): {format_six_tf_line((six_tf or {}).get('PF_XAUTUSD', {}))}",
        "",
        "رهبران قدرت نسبی در برابر BTC:",
    ]
    for item in (context.get("leaders") or [])[:15]:
        symbol = item.get("symbol", "?")
        dots = format_six_tf_line((six_tf or {}).get(symbol, {}))
        lines.append(f"• {symbol} | تکنیکال ریت: {dots}")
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
        *format_btc_regime_report_lines(btc, include_smc=False),
        f"تکنیکال ریت شش‌تایم‌فریمی: {format_six_tf_line(six_tf.get('PF_XBTUSD', {}))}",
        "",
        "طلا (XAUT):",
        f"قیمت: {xaut_price if xaut_price is not None else 'ناموجود'}",
        trend_line(xaut_tfs, "1h"),
        trend_line(xaut_tfs, "4h"),
        f"تکنیکال ریت شش‌تایم‌فریمی: {format_six_tf_line(six_tf.get('PF_XAUTUSD', {}))}",
        "",
        "این پیام فقط هنگام تغییر واقعی یکی از سه وضعیت بازار ارسال می‌شود.",
    ])


def build_telegram_report(ranked: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None, market_context: dict[str, Any] | None = None, previous_scan_at: str | None = None) -> str:
    """Create a concise Persian Telegram report with evidence for every selected asset."""
    selected = ranked.get("selected_top_10") or []
    market = (market_context or {}).get("market") or {}
    btc = (market_context or {}).get("btc") or {}
    btc_tf = btc.get("timeframes") or {}
    btc_daily = btc.get("daily_trend") or {}
    xaut = ((market_context or {}).get("assets") or {}).get("PF_XAUTUSD") or {}
    xaut_tf = xaut.get("timeframes") or {}
    complete_ratings = 0
    for selected_item in selected:
        selected_tf = (six_tf or {}).get(selected_item.get("symbol", "")) or {}
        if all((selected_tf.get(tf) or {}).get("status") == "ok"
               for tf in TECHNICAL_TIMEFRAMES):
            complete_ratings += 1
    lines = [
        "🧠 NEXUS FUTURES | گزارش مغز روند",
        "🌍 نمای کلی بازار پیش از فهرست ده ارز",
        f"جهت غالب بازار: {('صعودی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bullish' else 'نزولی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bearish' else 'بدون جهت غالب / رنج')}",
        f"مرحله روند بازار: {('روند صعودی قدرتمند' if market.get('market_phase') == 'strong_bullish_trend' else 'روند نزولی قدرتمند' if market.get('market_phase') == 'strong_bearish_trend' else 'رنج یا گذار')}",
        f"پهنای بازار: صعودی {market.get('bullish_count', 0)} ({market.get('bullish_pct', 0)}%) | نزولی {market.get('bearish_count', 0)} ({market.get('bearish_pct', 0)}%) | خنثی {market.get('neutral_count', 0)}",
        "━━ بیت‌کوین (BTC) ━━",
        *format_btc_regime_report_lines(btc),
        f"روند روزانه BTC: {btc_daily.get('direction', 'نامشخص')} | مرحله: {btc_daily.get('trend_stage', 'نامشخص')}",
        "شش تایم‌فریم BTC: " + format_six_tf_line((six_tf or {}).get("PF_XBTUSD", {})),
        "━━ طلا (XAUT) ━━",
        f"قیمت: {xaut.get('last_price', 'ناموجود')} | روند 1H: {(xaut_tf.get('1h') or {}).get('direction', 'نامشخص')} | روند 4H: {(xaut_tf.get('4h') or {}).get('direction', 'نامشخص')}",
        "شش تایم‌فریم XAUT: " + format_six_tf_line((six_tf or {}).get("PF_XAUTUSD", {})),
        f"زمان تشکیل فهرست جدید: {ranked.get('generated_at', 'نامشخص')}",
        (
            f"⚠️ فهرست قبلی {selected_list_age_minutes(previous_scan_at):.0f} دقیقه عمر داشت و از حد ۳۰ دقیقه عبور کرده بود؛ در این چرخه از نو اسکن و جایگزین شد."
            if selected_list_age_minutes(previous_scan_at) is not None and selected_list_age_minutes(previous_scan_at) > 30
            else f"فهرست قبلی در این چرخه به‌روزرسانی شد؛ عمر پیش از بازسازی: {selected_list_age_minutes(previous_scan_at):.0f} دقیقه."
            if selected_list_age_minutes(previous_scan_at) is not None
            else "این نخستین فهرست ثبت‌شده است یا زمان فهرست قبلی موجود نیست."
        ),
        "",
        f"ارزیابی کل بازار: {ranked.get('universe_count', 0)} ارز | واجد شرایط: {ranked.get('eligible_count', 0)} | انتخاب نهایی: {len(selected)} از ۱۰",
        f"پوشش تکنیکال ریت فهرست منتخب: {complete_ratings}/{len(selected)} ارز با هر شش تایم‌فریم کامل؛ کمبود تاریخچه از خطای دریافت جداگانه نمایش داده می‌شود.",
        "قاعده اصلی انتخاب: فقط ابتدای روند تازه در 1H با تأیید هم‌جهت 4H؛ در بازار قدرتمند فقط هم‌جهت با بازار، و در رنج هر دو جهت. روند میانی، دیرهنگام یا فرسوده حذف می‌شود. امتیاز و نقدشوندگی فقط پس از عبور از این شروط اثر دارند.",
        "توجه: این فهرست نامزد بررسی ورود است، نه دستور معامله.",
        "",
        "📋 فهرست ده ارز منتخب | تحلیل تکنیکال و دلایل انتخاب:",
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
            f"{item.get('rank', '-')}. {'🟢' if item.get('direction') == 'bullish' else '🔴' if item.get('direction') == 'bearish' else '⚪'} {item.get('symbol', 'نامشخص')} | جهت: {direction} | امتیاز {item.get('score', 0):.1f}/100",
            f"مرحله: {phase}",
            "تکنیکال ریت: " + format_six_tf_line((six_tf or {}).get(item.get("symbol", ""), {})),
            "",
        ])
    lines.extend([
        "موتور دوم فقط رتبه‌بندی و انتخاب نامزد انجام می‌دهد.",
        "نقطه ورود، حد ضرر و حد سود در گزارش جداگانه موتور سوم ارائه می‌شود.",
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
        "ترتیب گزارش: ابتدا تمام ارزهای SETUP_READY و سپس سایر ارزهای منتخب موتور دوم؛ همهٔ جزئیات محاسبه‌شدهٔ قبلی برای هر دو گروه حفظ می‌شود.",
        "قیمت‌ها بر پایه آخرین کندل بسته‌شده‌اند؛ پیش از اجرا باید قیمت زنده و اعتبار ساختار دوباره بررسی شود.",
        "اهرم پایه برنامه 10x است؛ اگر فاصله حد ضرر ریسک مارجین را از سقف 30٪ عبور دهد، ستاپ در 10x رد می‌شود.",
        "خرید: حد ضرر زیر کف ساختاری 1H؛ فروش: حد ضرر بالای سقف ساختاری 1H. TPها از سقف‌ها/کف‌های پیش‌روی تأییدشده در 1H استخراج می‌شوند و ضریب ثابت ندارند.",
        "",
    ]
    all_plans = result.get("plans") or []
    # Reorder presentation only: retain every Engine 3 plan and all its fields.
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
        lines.append(f"{index}. {symbol} | تکنیکال ریت: {dots} | {direction} | وضعیت: {plan.get('status', 'نامشخص')}")
        if plan.get("entry") is not None and plan.get("stop_loss") is not None:
            targets = plan.get("targets") or {}
            margin = plan.get("estimated_margin_gain_pct_at_10x") or {}
            planned = plan.get("plan_status") == "provisional_structural_plan"
            target_text = " | ".join(f"TP{i} {targets[f'tp{i}']:.8g}" for i in range(1, 5) if f"tp{i}" in targets)
            lines.extend([
                f"وضعیت برنامه: {'سطوح محاسبه شده؛ هنوز تأیید ورود صادر نشده' if planned else plan.get('plan_status', 'محاسبه شده')}",
                f"قیمت مرجع آخرین کندل 5M: {plan.get('current_reference_price', 0):.8g}",
                f"کف/سقف ساختاری 5M: {plan.get('swing_reference', 0):.8g} ({plan.get('swing_reference_type', 'ساختار اخیر')})",
                f"ورود Limit بهینه: {plan['entry']:.8g} | محدوده: {plan.get('entry_zone', {}).get('low', plan['entry']):.8g} تا {plan.get('entry_zone', {}).get('high', plan['entry']):.8g}",
                f"فاصله ورود از کف/سقف ساختاری: {plan.get('distance_entry_from_swing_pct', 0):.3f}% | فاصله قیمت فعلی تا ورود: {plan.get('distance_to_entry_pct', 0):.3f}%",
                f"حد ضرر بر اساس کف/سقف 1H: {plan['stop_loss']:.8g} ({plan.get('stop_reference', 'ساختار 1H')}) | فاصله SL: {plan.get('risk_pct_price', 0):.2f}%",
                f"حد سودهای ساختاری 1H: {target_text if target_text else 'مقاومت/حمایت تأییدشدهٔ پیش‌رو پیدا نشد؛ هدف عددی جعل نشد.'}",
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
    return {"inline_keyboard": [        [{"text": "📊 نمایش ۱۰ ارز برتر", "callback_data": "show_top10"}],
        [{"text": "🔄 اسکن کامل بازار", "callback_data": "full_scan"}],
        [{"text": "🎯 گزارش نقاط ورود", "callback_data": "entry_report"}],
        [{"text": "📚 گزارش دستی همه پیشنهادها", "callback_data": "manual_report"}],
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
    for item in ranked.get("selected_top_10") or []:
        symbol = item.get("symbol", "")
        chart = manifest.get(symbol) or {}
        path = chart.get("path")
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Chart image missing for Engine 2 asset {symbol}")
        direction = "صعودی" if item.get("direction") == "bullish" else "نزولی"
        phase = PHASE_FA.get(item.get("phase"), item.get("phase", "نامشخص"))
        dots = format_six_tf_line(six_tf.get(symbol, {}))
        caption = f"🧠 موتور دوم | {item.get('rank', '-')}. {symbol} | تکنیکال ریت: {dots} | {direction} | {phase} | امتیاز {item.get('score', 0):.1f}/100"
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
        dots = format_six_tf_line(six_tf.get(symbol, {}))
        caption = f"🎯 موتور سوم | {symbol} | تکنیکال ریت: {dots} | وضعیت: {status}"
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
    parser = argparse.ArgumentParser(description="NEXUS FUTURES — repeated full-market scans and fresh top-ten selection")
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
    trend_path = os.path.join(args.output_dir, "engine2_top10.json")
    telegram_path = os.path.join(args.output_dir, "engine2_telegram_report.txt")
    entry_path = os.path.join(args.output_dir, "engine3_entry_plans.json")
    entry_report_path = os.path.join(args.output_dir, "engine3_entry_report.txt")
    write_report(context, context_path)
    ranked = TrendIntelligenceEngine().run(context)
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
    with open(entry_path, "w", encoding="utf-8") as f:
        json.dump(entry_result, f, ensure_ascii=False, indent=2)
    chart_dir = os.path.join(args.output_dir, "charts")
    chart_symbols = [x.get("symbol") for x in ranked.get("selected_top_10", []) if x.get("symbol")]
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
        for item in (ranked.get("selected_top_10") or [])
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
    # BUY/SELL direction, and six-timeframe Technical Rating. A chart delivery
    # failure must never leave the user with only a partial technical update.
    send_telegram_report(report, token, chat_id)

    for symbol, label in (("PF_XBTUSD", "BTC"), ("PF_XAUTUSD", "طلا XAUT")):
        chart = chart_manifest.get(symbol) or {}
        path = chart.get("path")
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Market context chart missing for {symbol}")
        dots = format_six_tf_line(six_tf_analysis.get(symbol, {}))
        send_telegram_photo(path, f"🌍 نمای کلی بازار | {label} | تکنیکال ریت: {dots} | پیش از فهرست ده ارز منتخب", token, chat_id)
    send_engine2_charts(chart_manifest, ranked, six_tf_analysis, token, chat_id)
    send_telegram_report(entry_report, token, chat_id)
    send_engine3_charts(chart_manifest, entry_result, six_tf_analysis, token, chat_id)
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
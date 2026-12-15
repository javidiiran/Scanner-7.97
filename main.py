from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any

import requests


PHASE_FA = {
    "leader_wave2_early": "شروع موج دوم پس از بازیابی از فرسودگی",
    "emerging_trend": "شروع روند تازه",
    "early_trend": "ابتدای روند",
    "healthy_mid_trend": "میانه سالم روند",
    "early_confirmation": "تأیید اولیه روند",
    "not_qualified": "واجد شرایط نیست",
}



TECHNICAL_TIMEFRAMES = ("5m", "15m", "30m", "1h", "4h", "1d")


def selected_list_age_minutes(scan_at: str | None, now: datetime | None = None) -> float | None:
    if not scan_at:
        return None
    try:
        formed = datetime.fromisoformat(str(scan_at).replace("Z", "+00:00"))
        if formed.tzinfo is None:
            formed = formed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0.0, (current - formed).total_seconds() / 60.0)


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

def format_six_alignment_line(
    item: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Six dots show raw Technical Rating ALL direction: bullish green, bearish red."""
    symbol = str(item.get("symbol") or "")
    ratings = item.get("technical_rating") or {}
    if isinstance(ratings.get("ratings"), dict):
        ratings = ratings["ratings"]
    if not ratings and (six_tf or {}).get(symbol):
        ratings = {
            tf: ((six_tf or {}).get(symbol, {}).get(tf) or {}).get("all_rating")
            for tf in TECHNICAL_TIMEFRAMES
        }
    # Raw Technical Rating ALL direction: BUY/BULLISH=green, SELL/BEARISH=red.
    labels = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "🟡"}
    output = [
        labels.get(str(ratings.get(timeframe) or "").upper(), "⚪")
        for timeframe in TECHNICAL_TIMEFRAMES
    ]
    return "".join(output)


def format_asset_summary(item: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None) -> str:
    """Canonical minimal asset row: direction, symbol, daily/hourly change, six TR-ALL dots only."""
    direction = item.get("direction")
    circle = "🟢" if direction == "bullish" else "🔴" if direction == "bearish" else "⚪"
    symbol = item.get("symbol", "نامشخص")
    score = item.get("score")
    score_text = f" | امتیاز: {float(score):.1f}" if isinstance(score, (int, float)) else ""
    hourly = item.get("hourly") or {}
    daily = item.get("daily") or {}
    hour_change = hourly.get("return_1h_pct")
    day_change = item.get("daily_return_24h_pct", daily.get("return_24h_pct"))
    def pct(value: Any) -> str:
        return f"{float(value):+.2f}%" if isinstance(value, (int, float)) else "ناموجود"
    dots = format_six_alignment_line(item, six_tf)
    return (f"{circle} {symbol}{score_text} | رشد روزانه: {pct(day_change)} | "
            f"رشد ساعتی: {pct(hour_change)} | Technical Rating ALL [5m,15m,30m,1h,4h,1d]: {dots}")


def format_market_asset_summary(
    symbol: str, snapshot: dict[str, Any] | None,
    six_tf: dict[str, dict[str, Any]] | None = None,
) -> str:
    """BTC/XAUT row with the common asset format plus their daily trend phase."""
    snapshot = snapshot or {}
    daily = snapshot.get("daily_trend") or {}
    frames = snapshot.get("timeframes") or {}
    h1 = frames.get("1h") or {}
    direction = daily.get("direction")
    direction = {"صعودی": "bullish", "نزولی": "bearish", "خنثی": "neutral"}.get(direction, direction)
    item = {
        "symbol": symbol, "direction": direction,
        "technical_rating": snapshot.get("technical_rating") or {},
        "hourly": {"return_1h_pct": (h1.get("momentum_pct") or {}).get("1bar")},
        "daily_return_24h_pct": daily.get("return_24h_pct"),
    }
    raw_stage = daily.get("trend_stage")
    stage_fa = {
        "developing": "ابتدای روند", "early": "ابتدای روند", "ابتدا": "ابتدای روند",
        "persistent": "میانه روند سالم", "middle": "میانه روند سالم", "میانه روند": "میانه روند سالم",
        "late_or_extended": "انتهای روند/کشیده", "late": "انتهای روند/کشیده",
        "range_or_choppy": "رنج", "range": "رنج", "neutral": "خنثی",
    }.get(raw_stage, "نامشخص")
    direction_fa = {"bullish": "صعودی", "bearish": "نزولی", "neutral": "خنثی"}.get(direction, "نامشخص")
    return f"{format_asset_summary(item, six_tf)} | روند روزانه: {direction_fa} | مرحله: {stage_fa}"


def format_btc_regime_report_lines(btc: dict[str, Any] | None, include_smc: bool = False) -> list[str]:
    """Report only BTC daily direction and lifecycle stage, without other technical indicators."""
    daily = (btc or {}).get("daily_trend") or {}
    raw_direction = daily.get("direction")
    direction = {"bullish": "صعودی", "bearish": "نزولی", "neutral": "خنثی",
                 "صعودی": "صعودی", "نزولی": "نزولی", "خنثی": "خنثی"}.get(raw_direction, "نامشخص")
    stage = {
        "developing": "ابتدای روند", "early": "ابتدای روند", "ابتدا": "ابتدای روند",
        "persistent": "میانه روند سالم", "middle": "میانه روند سالم", "میانه روند": "میانه روند سالم",
        "late_or_extended": "انتهای روند/کشیده", "late": "انتهای روند/کشیده",
        "range_or_choppy": "رنج", "range": "رنج", "neutral": "خنثی",
    }.get(daily.get("trend_stage"), "نامشخص")
    return [f"روند روزانه BTC: {direction} | مرحله: {stage}"]


def build_market_context_header(
    context: dict[str, Any] | None,
    six_tf: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Shared market and BTC context placed before every engine report."""
    context = context or {}
    market = context.get("market") or {}
    btc = context.get("btc") or {}
    daily = btc.get("daily_trend") or {}
    state = market.get("market_state", market.get("regime", "range"))
    state_label = {
        "strong_bullish": "صعودی قدرتمند",
        "strong_bearish": "نزولی قدرتمند",
        "range": "رنج بازار؛ مجوز جهت‌دار فقط با روند معتبر BTC",
    }.get(state, "رنج بازار؛ مجوز جهت‌دار فقط با روند معتبر BTC")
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
        lines.append(format_asset_summary(item, six_tf))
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
    xaut = (context.get("assets") or {}).get("PF_XAUTUSD") or {}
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

        "",
        "این پیام فقط هنگام تغییر واقعی یکی از سه وضعیت بازار ارسال می‌شود.",
    ])


def build_telegram_report(ranked: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None, market_context: dict[str, Any] | None = None, previous_scan_at: str | None = None) -> str:
    """Create a concise Persian Telegram report with evidence for every selected asset."""
    selected = ranked.get("selected_top_20") or []
    market = (market_context or {}).get("market") or {}
    btc = (market_context or {}).get("btc") or {}
    btc_daily = btc.get("daily_trend") or {}
    permitted_direction = {"صعودی": "bullish", "نزولی": "bearish"}.get(btc_daily.get("direction"), btc_daily.get("direction"))
    if permitted_direction in ("bullish", "bearish"):
        selected = [x for x in selected if x.get("direction") == permitted_direction]
    else:
        selected = []
    xaut = ((market_context or {}).get("assets") or {}).get("PF_XAUTUSD") or {}
    lines = [
        "🧠 NEXUS FUTURES | گزارش مغز روند",
        *format_btc_regime_report_lines(btc),
        "━━ بیت‌کوین (BTC) ━━",
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        "━━ طلا (XAUT) ━━",
        format_market_asset_summary("PF_XAUTUSD", xaut, six_tf),
        "🌍 نمای کلی بازار",
        f"جهت غالب بازار: {('صعودی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bullish' else 'نزولی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bearish' else 'بدون جهت غالب / رنج')}",
        f"مرحله روند بازار: {('روند صعودی قدرتمند' if market.get('market_phase') == 'strong_bullish_trend' else 'روند نزولی قدرتمند' if market.get('market_phase') == 'strong_bearish_trend' else 'رنج یا گذار')}",
        f"پهنای بازار: صعودی {market.get('bullish_count', 0)} ({market.get('bullish_pct', 0)}%) | نزولی {market.get('bearish_count', 0)} ({market.get('bearish_pct', 0)}%) | خنثی {market.get('neutral_count', 0)}",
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
        "📋 فهرست بیست ارز منتخب:",
    ]
    if not selected:
        lines.append("امروز ارزی واجد شرایط انتخاب نشد؛ برای تکمیل فهرست، ارز رنج یا فرسوده اضافه نشده است.")
    for item in selected:
        lines.append(format_asset_summary(item, six_tf))
    lines.extend([
        "Technical Rating ALL فقط با شش دایره جهت‌دار نمایش داده می‌شود: 5m، 15m، 30m، 1h، 4h، 1d.",
        "موتور دوم فهرست نامزدها را انتخاب می‌کند؛ برنامه ورود هر نامزد در دکمه مستقل «نقطه ورود» ارائه می‌شود.",
    ])
    return "\n".join(lines)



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

        symbol = plan.get("symbol", "نامشخص")
        lines.append(format_asset_summary(plan, six_tf) + f" | وضعیت ستاپ: {plan.get('status', 'نامشخص')}")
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
                f"حد ضرر بر اساس کف/سقف 1H: {plan['stop_loss']:.8g} ({plan.get('stop_reference', 'ساختار 1H')}) | فاصله SL: {plan.get('risk_pct_price', 0):.2f}%",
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
            lines.append(f"وضعیت تأیید ورود 5M: {'تکمیل شده' if plan.get('five_minute_trend_confirmed') and plan.get('five_minute_volume_confirmed') else 'در انتظار تکمیل'}")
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

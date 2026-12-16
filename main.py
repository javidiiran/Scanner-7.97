from __future__ import annotations

from datetime import datetime, timezone
from typing import Any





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
    """Canonical asset row: direction, symbol, optional score, daily/hourly change, six TR-ALL dots only."""
    direction = item.get("direction")
    circle = "🟢" if direction == "bullish" else "🔴" if direction == "bearish" else "⚪"
    symbol = item.get("symbol", "نامشخص")
    hourly = item.get("hourly") or {}
    daily = item.get("daily") or {}
    hour_change = hourly.get("return_1h_pct")
    day_change = item.get("daily_return_24h_pct", daily.get("return_24h_pct"))
    def pct(value: Any) -> str:
        return f"{float(value):+.2f}%" if isinstance(value, (int, float)) else "ناموجود"
    dots = format_six_alignment_line(item, six_tf)
    score = item.get("score")
    score_text = f" | امتیاز: {float(score):.1f}" if isinstance(score, (int, float)) else ""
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
        "این گزارش دستی خروجی آخرین چرخه موتور سوم را برای تمام نامزدهای فهرست موتور دوم نشان می‌دهد؛ وضعیت آماده/منتظر/نامعتبر جداگانه درج شده و به رسیدن قیمت به محدوده ورود وابسته نیست.",
        "ترتیب گزارش دقیقاً مطابق فهرست canonical موتور دوم است؛ وضعیت و جزئیات هر ستاپ کنار همان ارز نمایش داده می‌شود.",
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
    # Preserve the exact canonical Engine 2 order in the manual Engine 3 report.
    plans = list(all_plans)
    if not all_plans:
        lines.append("موتور دوم نامزدی برای بررسی ورود انتخاب نکرده است.")
    elif not any(plan.get("status") == "setup_ready" for plan in all_plans):
        lines.append("همهٔ نامزدها به همان ترتیب فهرست موتور دوم نمایش داده می‌شوند؛ وضعیت هر ستاپ کنار نام ارز درج شده است.")
    else:
        lines.append("📋 برنامهٔ ورود همهٔ نامزدها | دقیقاً به ترتیب فهرست موتور دوم")
    for plan in plans:
        symbol = plan.get("symbol", "نامشخص")
        status = str(plan.get("status") or "unknown")
        status_fa = {
            "setup_ready": "ستاپ آماده؛ منتظر لمس محدوده ورود",
            "waiting_confirmation": "در انتظار تأیید",
            "insufficient_data": "داده ناکافی",
            "data_fetch_failed": "خطای دریافت داده از Kraken",
            "invalidated": "شرایط فعلی نامعتبر",
            "expired": "منقضی",
            "signal_issued": "سیگنال قبلاً صادر شده",
            "no_setup": "ستاپ تشکیل نشده",
        }.get(status, "در حال پایش")
        lines.append(format_asset_summary(plan, six_tf) + f" | وضعیت ستاپ: {status_fa}")
        if plan.get("entry") is not None and plan.get("stop_loss") is not None:
            live_distance = plan.get("distance_live_to_entry_pct")
            live_distance_text = f"{live_distance:.3f}%" if isinstance(live_distance, (int, float)) else "ناموجود"
            targets = plan.get("targets") or {}
            margin = plan.get("estimated_margin_gain_pct_at_10x") or {}
            plan_status = str(plan.get("plan_status") or "calculated")
            planned = plan_status == "provisional_structural_plan"
            plan_status_fa = {
                "provisional_structural_plan": "برنامه اولیه؛ منتظر تأیید ورود",
                "confirmed_5m_trigger": "تأیید ستاپ 5M تکمیل شده؛ منتظر لمس قیمت",
                "risk_too_wide_for_10x": "ریسک حد ضرر بیش از سقف مجاز",
                "calculated": "سطوح محاسبه شده",
                "setup_ready": "آماده ورود",
                "waiting_confirmation": "در انتظار تأیید",
                "insufficient_data": "داده ناکافی",
                "invalidated": "نامعتبر",
                "expired": "منقضی",
            }.get(plan_status, "سطوح محاسبه شده")
            target_text = " | ".join(f"TP{i} {targets[f'tp{i}']:.8g}" for i in range(1, 5) if f"tp{i}" in targets)
            lines.extend([
                f"وضعیت برنامه: {plan_status_fa}",
                f"قیمت مرجع آخرین کندل 5M: {plan.get('current_reference_price', 0):.8g}",
                f"قیمت زنده فعلی: {plan.get('live_price') if plan.get('live_price') is not None else 'ناموجود'} | فاصله قیمت زنده تا ورود: {live_distance_text} | داخل محدوده ورود: {'بله' if plan.get('live_price_inside_entry_zone') else 'خیر/نامشخص'}",
                f"کف/سقف ۵دقیقه‌ای محاسبه‌شده: کف {plan.get('swing_low_5m', plan.get('swing_reference', 0)):.8g} | سقف {plan.get('swing_high_5m', plan.get('swing_reference', 0)):.8g} | سطح مرجع ورود: {plan.get('swing_reference', 0):.8g}",
                f"کف/سقف ساختاری ۱ساعته: کف {plan.get('hourly_structural_floor_1h', 0):.8g} | سقف {plan.get('hourly_structural_ceiling_1h', 0):.8g}",
                f"ورود Limit بهینه: {plan['entry']:.8g} | محدوده: {plan.get('entry_zone', {}).get('low', plan['entry']):.8g} تا {plan.get('entry_zone', {}).get('high', plan['entry']):.8g}",
                f"فاصله ورود از کف/سقف ساختاری: {plan.get('distance_entry_from_swing_pct', 0):.3f}% | فاصله قیمت مرجع 5M تا ورود: {plan.get('distance_to_entry_pct', 0):.3f}%",
                f"حد ضرر بر اساس کف/سقف 1H: {plan['stop_loss']:.8g} (ساختار 1H) | فاصله SL: {plan.get('risk_pct_price', 0):.2f}%",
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
            volume_ratio = plan.get("volume_ratio_5m")
            volume_floor = plan.get("volume_confirmation_floor")
            if isinstance(volume_ratio, (int, float)):
                floor_text = f"{volume_floor:.2f}x" if isinstance(volume_floor, (int, float)) else "نامشخص"
                volume_status = "تأیید شد" if plan.get("five_minute_volume_confirmed") else "تأیید نشد"
                lines.append(f"حجم 5M: {volume_ratio:.2f}x میانگین | حداقل لازم: {floor_text} | وضعیت: {volume_status}")
            else:
                lines.append("حجم 5M: ناموجود | وضعیت: تأیید نشده")
            setup_status = "تکمیل شده" if status in ("setup_ready", "signal_issued") else "در انتظار تکمیل"
            lines.append(f"وضعیت تأیید ستاپ موتور سوم: {setup_status}")
            signal_gate_labels = {
                "signal_issued": "سیگنال نهایی صادر شده",
                "live_entry_zone_touched_checking_btc": "محدوده ورود لمس شده؛ بررسی نهایی BTC",
                "waiting_for_live_entry_zone": "ستاپ آماده؛ منتظر رسیدن قیمت زنده به محدوده ورود",
                "waiting_for_5m_setup_confirmation": "منتظر تأیید ستاپ و حجم 5M",
                "waiting_for_safe_pullback_zone": "منتظر تشکیل محدوده اصلاحی ایمن",
                "waiting_for_structural_target": "منتظر هدف ساختاری معتبر 1H",
                "live_ticker_unavailable": "قیمت زنده در دسترس نیست",
                "invalidated": "ستاپ نامعتبر شده",
            }
            gate_status = plan.get("signal_gate_status")
            if gate_status:
                lines.append(f"وضعیت دروازه سیگنال: {signal_gate_labels.get(str(gate_status), str(gate_status))}")
            if plan.get("signal_gate_reason"):
                lines.append(f"دلیل وضعیت سیگنال: {plan['signal_gate_reason']}")
            if plan.get("risk_warning"):
                lines.append("⚠️ در اهرم 10x، فاصله حد ضرر از بودجه ریسک برنامه‌ریزی بیشتر است اما از سقف رد عبور نکرده؛ کارمزد، لغزش قیمت و مارجین نگهداری در این برآورد لحاظ نشده‌اند.")
            if planned:
                lines.append("⏳ این سطوح برنامه‌ریزی اولیه‌اند؛ تا تأیید 5M و رسیدن قیمت به محدوده Limit، ورود قطعی نیست.")
        else:
            reason_fa = {
                "insufficient_data": "دادهٔ کافی برای محاسبهٔ معتبر سطوح ورود موجود نیست.",
                "data_fetch_failed": "داده کندل از Kraken دریافت نشد؛ در این چرخه ستاپ محاسبه نشده است.",
                "invalidated": "شرایط فعلی با جهت نامزد هم‌سو نیست.",
                "expired": "مهلت پایش ورود پایان یافته است.",
                "waiting_confirmation": "در انتظار تکمیل شرایط تأیید ورود.",
                "no_setup": "هنوز ستاپ معتبر ورود تشکیل نشده است.",
                "signal_issued": "برای این نامزد قبلاً سیگنال صادر شده است.",
                "setup_ready": "شرایط ستاپ آماده است؛ هنوز لمس محدودهٔ ورود لازم است.",
            }.get(status, "نامزد همچنان پایش می‌شود؛ شرایط ورود کامل نشده است.")
            lines.append("وضعیت: " + reason_fa)
        lines.append("")
    lines.append("این گزارش پیشنهاد اجرایی خودکار یا ارسال سفارش نیست؛ فقط برنامه تحلیلی است.")
    return "\n".join(lines)

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any





TECHNICAL_TIMEFRAMES = ("5m", "15m", "30m", "1h", "4h", "1d")


def tehran_timestamp(value: str | None) -> str:
    if not value:
        return "نامشخص"
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return "نامشخص"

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
    priority_badges = (
        ("🟡" if item.get("daily_mover_top10_aligned") else "")
        + ("🟣" if item.get("daily_adx_er_top10") else "")
    )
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
    components = item.get("components") or {}
    daily_points = components.get("daily_adx_er_and_directional_movement_25pct")
    daily_points_text = (f" | امتیاز ADX+ER و حرکت هم‌جهت روزانه: {float(daily_points):.1f}/25"
                         if isinstance(daily_points, (int, float)) else "")
    setup = item.get("entry_setup") or {}
    setup_type = setup.get("type")
    setup_fa = {
        "aligned_hourly_breakout": "آماده شکست ساعتی هم‌جهت",
        "pullback_reversal_from_favourable_hourly_zone": "برگشت از کف/سقف ساعتی",
    }.get(setup_type)
    setup_text = f" | وضعیت ستاپ: {setup_fa}" if setup_fa else ""
    return (f"{priority_badges}{circle} {symbol}{score_text}{daily_points_text}{setup_text} | رشد روزانه: {pct(day_change)} | "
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


def _btc_report_frame(btc: dict[str, Any], timeframe: str) -> dict[str, Any]:
    """Resolve BTC daily/4H/1H trend data across the available snapshot schemas."""
    regime = btc.get("regime") or btc.get("regime_analysis") or {}
    if timeframe == "1d":
        return btc.get("daily_trend") or btc.get("daily") or {}
    if timeframe == "4h":
        return (btc.get("four_hour_trend") or btc.get("four_hour")
                or regime.get("4h") or (regime.get("timeframes") or {}).get("4h")
                or (btc.get("timeframes") or {}).get("4h") or {})
    return (regime.get("1h") or (regime.get("timeframes") or {}).get("1h")
            or (btc.get("timeframes") or {}).get("1h") or {})


def _btc_report_direction(frame: dict[str, Any]) -> str:
    raw = frame.get("direction_fa") or frame.get("direction")
    return {"bullish": "صعودی", "bearish": "نزولی", "neutral": "خنثی",
            "صعودی": "صعودی", "نزولی": "نزولی", "خنثی": "خنثی"}.get(raw, "نامشخص")


def _btc_report_stage(frame: dict[str, Any]) -> str:
    raw = frame.get("stage") or frame.get("trend_stage") or frame.get("trend_lifecycle_stage")
    normalized = {
        "developing": "ابتدای روند", "early": "ابتدای روند", "early_trend": "ابتدای روند",
        "persistent": "میانه روند سالم", "middle": "میانه روند سالم", "mid": "میانه روند",
        "late_or_extended": "انتهای روند/کشیده", "late": "انتهای روند/کشیده",
        "range_or_choppy": "رنج", "range": "رنج", "neutral": "خنثی",
        "transition": "گذار / بدون روند معتبر", "mixed": "مختلط / بدون روند غالب",
        "strong_trend": "روند قدرتمند",
    }
    if raw in normalized:
        return normalized[raw]
    for key in ("trend_stage_fa", "stage_fa", "trend_lifecycle_stage_fa"):
        value = frame.get(key)
        if isinstance(value, str) and value:
            return value
    return "نامشخص"


def format_btc_regime_report_lines(btc: dict[str, Any] | None, include_smc: bool = False) -> list[str]:
    """Always report BTC daily, 4H and 1H direction and lifecycle stage in that order."""
    btc_data = btc or {}
    return [
        f"روند {label} BTC: {_btc_report_direction(_btc_report_frame(btc_data, timeframe))} | "
        f"مرحله: {_btc_report_stage(_btc_report_frame(btc_data, timeframe))}"
        for timeframe, label in (("1d", "روزانه"), ("4h", "چهارساعته"), ("1h", "یک‌ساعته"))
    ]


def format_final_direction_permission_lines(
    gate: dict[str, Any] | None,
    btc: dict[str, Any] | None = None,
) -> list[str]:
    """Report the scanner's actual permission; legacy mother scanner uses its daily BTC gate."""
    gate = gate or {}
    btc_data = btc or {}
    permission_frame = _btc_report_frame(btc_data, str(gate.get("timeframe") or "1d").lower())
    direction_raw = gate.get("direction") or permission_frame.get("direction")
    direction = {"bullish": "صعودی", "bearish": "نزولی",
                 "صعودی": "صعودی", "نزولی": "نزولی"}.get(direction_raw, "بدون جهت مجاز")
    timeframe = str(gate.get("timeframe") or "1d").lower()
    timeframe_label = {"1h": "یک‌ساعته", "4h": "چهارساعته", "1d": "روزانه"}.get(timeframe, "نامشخص")
    stage_raw = gate.get("stage") or permission_frame.get("stage") or permission_frame.get("trend_stage")
    stage = gate.get("stage_fa") or _btc_report_stage({"stage": stage_raw})
    active = gate.get("active")
    if active is None:
        # Lifecycle stage is informational only; a directional daily trend grants permission.
        active = direction in ("صعودی", "نزولی")
    status = "فعال" if active and direction != "بدون جهت مجاز" else "بسته"
    return [f"جهت مجاز نهایی برای کل فهرست: {direction} | مجوز {timeframe_label} BTC: {status} | مرحله (اطلاعاتی): {stage}"]


def build_market_context_header(
    context: dict[str, Any] | None,
    six_tf: dict[str, dict[str, Any]] | None = None,
    btc_gate: dict[str, Any] | None = None,
) -> list[str]:
    """Shared report header: final permission, BTC 1D/4H/1H, then market details."""
    context = context or {}
    market = context.get("market") or {}
    btc = context.get("btc") or {}
    gate = btc_gate or context.get("btc_gate") or {}
    state = market.get("market_state", market.get("regime", "range"))
    state_label = {
        "strong_bullish": "صعودی قدرتمند",
        "strong_bearish": "نزولی قدرتمند",
        "range": "رنج بازار؛ مجوز جهت‌دار فقط با روند معتبر BTC",
    }.get(state, "رنج بازار؛ مجوز جهت‌دار فقط با روند معتبر BTC")
    return [
        *format_final_direction_permission_lines(gate, btc),
        *format_btc_regime_report_lines(btc),
        "🌍 وضعیت بازار و روند غالب",
        f"بازار: {state_label} | پهنا: صعودی {market.get('bullish_count', 0)} "
        f"({market.get('bullish_pct', 0)}%)، نزولی {market.get('bearish_count', 0)} "
        f"({market.get('bearish_pct', 0)}%)، خنثی {market.get('neutral_count', 0)}",
        "━━ وضعیت بیت‌کوین (BTC) ━━",
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        "━━ وضعیت طلا (XAUT) ━━",
        format_market_asset_summary("PF_XAUTUSD", (context.get("assets") or {}).get("PF_XAUTUSD"), six_tf),
        "",
    ]
def build_engine1_report(context: dict[str, Any], six_tf: dict[str, dict[str, Any]] | None = None) -> str:
    market = context.get("market") or {}
    btc = context.get("btc") or {}
    btc_daily = btc.get("daily_trend") or {}
    lines = [
        *format_final_direction_permission_lines(context.get("btc_gate"), btc),
        *format_btc_regime_report_lines(btc),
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
        *format_final_direction_permission_lines(context.get("btc_gate"), btc),
        *format_btc_regime_report_lines(btc),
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
    gate = ranked.get("btc_gate") or (market_context or {}).get("btc_gate") or {}
    permitted_direction_raw = gate.get("direction") or btc_daily.get("direction")
    permitted_direction = {"صعودی": "bullish", "نزولی": "bearish"}.get(permitted_direction_raw, permitted_direction_raw)
    if permitted_direction in ("bullish", "bearish"):
        selected = [x for x in selected if x.get("direction") == permitted_direction]
    else:
        selected = []
    xaut = ((market_context or {}).get("assets") or {}).get("PF_XAUTUSD") or {}
    lines = [
        *format_final_direction_permission_lines(gate, btc),
        *format_btc_regime_report_lines(btc),
        "🧠 NEXUS FUTURES | گزارش مغز روند",
        "━━ بیت‌کوین (BTC) ━━",
        format_market_asset_summary("PF_XBTUSD", btc, six_tf),
        "━━ طلا (XAUT) ━━",
        format_market_asset_summary("PF_XAUTUSD", xaut, six_tf),
        "🌍 نمای کلی بازار",
        f"جهت غالب بازار: {('صعودی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bullish' else 'نزولی قدرتمند' if market.get('market_state', market.get('regime')) == 'strong_bearish' else 'بدون جهت غالب / رنج')}",
        f"مرحله روند بازار: {('روند صعودی قدرتمند' if market.get('market_phase') == 'strong_bullish_trend' else 'روند نزولی قدرتمند' if market.get('market_phase') == 'strong_bearish_trend' else 'رنج یا گذار')}",
        f"پهنای بازار: صعودی {market.get('bullish_count', 0)} ({market.get('bullish_pct', 0)}%) | نزولی {market.get('bearish_count', 0)} ({market.get('bearish_pct', 0)}%) | خنثی {market.get('neutral_count', 0)}",
        f"زمان تشکیل فهرست جدید (تهران): {tehran_timestamp(ranked.get('generated_at'))}",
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
    plans = list(result.get("plans") or [])
    daily = (((market_context or {}).get("btc") or {}).get("daily_trend") or {})
    daily_direction = {"bullish": "صعودی", "bearish": "نزولی",
                       "neutral": "خنثی", "صعودی": "صعودی", "نزولی": "نزولی"}.get(
                           daily.get("direction"), "نامشخص")
    lines = build_market_context_header(market_context, six_tf, result.get("btc_gate")) + [
        "🎯 NEXUS FUTURES | موتور سوم: ستاپ معاملاتی همه نامزدها",
        f"زمان محاسبه و به‌روزرسانی ستاپ‌ها (تهران): {result.get('checked_at_tehran') or tehran_timestamp(result.get('checked_at'))}",
        f"نامزدهای بررسی‌شده: {result.get('candidate_count', len(plans))} | ردیف‌های برنامه: {len(plans)} | ورود+حدضرر: {result.get('planned_level_count', 0)}/{len(plans)} | هدف ساختاری: {result.get('structural_target_count', 0)}/{len(plans)} | برنامه کامل: {result.get('fully_planned_count', 0)}/{len(plans)} | ستاپ‌های آماده نهایی: {result.get('setup_ready_count', 0)}",
        f"جهت روزانه BTC: {daily_direction} | صدور سیگنال فقط به سه تأیید ۱۵M، ۵M و یک‌دقیقه، به‌علاوه هم‌جهتی نهایی BTC وابسته است.",
        "برای هر نامزد، نقطه ورود بهینه، محدوده برنامه‌ریزی، حد ضرر ساختاری ۱۵ دقیقه و اهداف ساختاری ۱ ساعته پیش از تریگر محاسبه می‌شوند.",
        "با بسته‌شدن تریگر ۱۵M، ارز وارد سبد تأیید یک‌ساعته می‌شود؛ در این مهلت فقط هم‌جهتی ۵M و تأیید یک‌دقیقه بررسی می‌شوند. پس از تکمیل هر دو، فقط جهت روزانه BTC کنترل و سیگنال فوراً صادر می‌شود؛ پایان مهلت یک‌ساعته سبد را می‌بندد.",
        "حد ضرر ۱۵دقیقه و اهداف ساختاری ۱ساعته در صورت موجود بودن محاسبه و گزارش می‌شوند؛ نبود یا نامعتبر بودن آن‌ها شرط رد سیگنال نیست. نسبت سود به ریسک و زیان مارجین در 10x نیز فقط اطلاعاتی‌اند؛ شرط ورود لمس محدوده برنامه‌ریزی نیست.",
        "ترتیب ارزها دقیقاً مطابق فهرست موتور دوم است؛ اگر کمتر از ۲۰ ارز واجد شرایط باشند، فهرست با ارز نامعتبر پُر نمی‌شود.",
        "",
    ]
    if not plans:
        lines.append("در آخرین snapshot موتور سوم برنامه‌ای برای نمایش وجود ندارد؛ وضعیت مجوز BTC و تازگی handoff موتور دوم را بررسی کنید.")
        return "\n".join(lines)

    lines.append("📋 برنامه معاملاتی اولیه و وضعیت تأیید هر ارز")
    status_labels = {
        "setup_ready": "سیگنال نهایی صادر شده",
        "waiting_confirmation": "در انتظار مرحله بعدی تأیید",
        "insufficient_data": "داده ناکافی",
        "data_fetch_failed": "خطای دریافت داده از Kraken",
        "invalidated": "شرط ساختاری/جهتی نامعتبر",
        "expired": "منقضی",
        "signal_issued": "سیگنال نهایی صادر شده",
        "no_setup": "ستاپ تشکیل نشده",
    }
    gate_labels = {
        "waiting_for_15m_trigger": "منتظر تریگر ۱۵ دقیقه",
        "waiting_for_5m_alignment": "تریگر ۱۵ دقیقه فعال؛ منتظر هم‌جهتی ۵ دقیقه",
        "waiting_for_1m_macd_alignment": "۱۵ و ۵ دقیقه تأیید؛ منتظر هم‌جهتی یک دقیقه",
        "waiting_for_two_post_trigger_confirmations": "تریگر ۱۵ دقیقه فعال؛ منتظر دو تأیید ۵ دقیقه و MACD یک‌دقیقه در سبد یک‌ساعته",
        "waiting_for_final_btc_gate": "تمام شروط فنی تکمیل؛ منتظر تأیید نهایی جهت روزانه BTC",
        "waiting_for_btc_daily_direction": "سه تأیید فنی کامل؛ منتظر هم‌جهتی جهت روزانه BTC",
        "waiting_for_valid_live_risk_geometry": "سه تأیید فنی و جهت BTC کامل؛ حد ضرر/هدف ساختاری در قیمت زنده معتبر نیست",
        "swing_box_exit": "قیمت زنده از باکس ثابت سویینگ ۱ساعته خارج شده؛ نامزد از پایش فعال موتور سوم حذف شد",
        "three_technical_confirmations_and_btc_daily_alignment": "سه تأیید فنی و جهت روزانه BTC کامل؛ سیگنال صادر شده",
        "waiting_for_structural_target": "هدف ساختاری معتبر هنوز پیدا نشده",
        "waiting_for_15m_swing": "کف/سقف حفاظتی معتبر ۱۵ دقیقه هنوز در دسترس نیست",
        "waiting_for_valid_live_entry_price": "قیمت زنده خارج از محدوده معتبر بین حد ضرر و هدف است؛ ورود بازار فعلاً معتبر نیست",
        "live_ticker_unavailable": "قیمت زنده از Kraken در دسترس نیست",
        "invalidated": "شرط ساختاری یا جهت بازار نقض شده",
        "signal_issued": "سیگنال نهایی صادر شده",
        "one_hour_duplicate_signal_cooldown": "سیگنال مشابه همین ارز و جهت در یک ساعت اخیر صادر شده؛ نامزد و برنامه ورود حفظ شده و فقط صدور مجدد موقتاً متوقف است",
    }
    for index, plan in enumerate(plans, 1):
        status = str(plan.get("status") or "unknown")
        side = "خرید (BUY)" if plan.get("side") == "long" else "فروش (SELL)" if plan.get("side") == "short" else "بدون جهت"
        lines.append("")
        lines.append(f"{index}) {format_asset_summary(plan, six_tf)}")
        lines.append(f"جهت برنامه: {side} | وضعیت: {status_labels.get(status, 'در حال پایش')}")
        planned_entry = plan.get("planned_entry", plan.get("entry"))
        zone = plan.get("planned_entry_zone") or plan.get("entry_zone") or {}
        if isinstance(planned_entry, (int, float)):
            zone_low = zone.get("low", planned_entry)
            zone_high = zone.get("high", planned_entry)
            lines.append(f"ورود بهینه اولیه: {planned_entry:.8g} | محدوده برنامه‌ریزی: {zone_low:.8g} تا {zone_high:.8g}")
        reference = plan.get("current_reference_price")
        live = plan.get("live_price")
        if isinstance(reference, (int, float)):
            lines.append(f"قیمت مرجع فعلی محاسبه: {reference:.8g}" +
                         (f" | قیمت زنده فعلی: {live:.8g}" if isinstance(live, (int, float)) else ""))
        stop = plan.get("stop_loss")
        stop_level = plan.get("stop_structure_level_15m")
        if isinstance(stop, (int, float)):
            lines.append(f"حد ضرر ساختاری ۱۵M: {stop:.8g}" +
                         (f" | سطح کف/سقف مبنا: {stop_level:.8g}" if isinstance(stop_level, (int, float)) else ""))
        else:
            lines.append("حد ضرر: هنوز کف/سقف معتبر ۱۵ دقیقه قابل محاسبه نیست.")
        targets = plan.get("targets") or {}
        target_text = " | ".join(
            f"TP{i}: {targets[key]:.8g}" for i, key in enumerate(("tp1", "tp2", "tp3", "tp4"), 1)
            if isinstance(targets.get(key), (int, float))
        )
        lines.append(f"اهداف ساختاری ۱H: {target_text or 'مقاومت/حمایت ساختاری معتبر در سمت معامله هنوز شناسایی نشده است.'}")
        if isinstance(plan.get("risk_pct_price"), (int, float)):
            lines.append(f"ریسک تا حد ضرر: {plan['risk_pct_price']:.3f}% قیمت | زیان مارجین در 10x: {plan.get('margin_loss_pct_at_recommended_leverage', 0):.2f}%")
        rr = plan.get("risk_reward") or {}
        if rr:
            lines.append("نسبت سود به ریسک: " + " | ".join(f"{key.upper()} {value:.2f}R" for key, value in rr.items()))
        lines.append(f"وضعیت تریگر: {gate_labels.get(str(plan.get('signal_gate_status')), str(plan.get('signal_gate_status') or plan.get('reason') or 'در انتظار بررسی'))}")
        checks = plan.get("condition_status") or {}
        signal_is_final = status == "signal_issued" or plan.get("signal_gate_status") == "signal_issued"
        trigger_data = plan.get("15m_trigger") or {}
        align5_data = plan.get("5m_alignment") or {}
        macd1_data = plan.get("1m_macd_alignment") or {}
        trigger_ok = bool(trigger_data.get("confirmed", signal_is_final))
        align5_ok = bool(align5_data.get("confirmed", signal_is_final))
        macd1_ok = bool(macd1_data.get("confirmed", signal_is_final))
        lines.append(
            "تأییدهای مرحله‌ای: ۱۵M " + ("✓" if trigger_ok else "…")
            + " | ۵M " + ("✓" if align5_ok else "…")
            + " | هم‌جهتی ۱ دقیقه " + ("✓" if macd1_ok else "…")
        )
        lines.append(
            "آخرین وضعیت تحقق: "
            + ("تریگر ۱۵M ✓" if trigger_ok else "عدم تریگر ۱۵M ✗")
            + " | " + ("تأیید ۵M ✓" if align5_ok else "عدم تأیید ۵M ✗")
            + " | " + ("MACD یک‌دقیقه ✓" if macd1_ok else "عدم تأیید یک‌دقیقه ✗")
        )
        lines.append(
            "اعتبار ورود بازار: "
            + ("✓ قیمت زنده معتبر" if checks.get("live_market_entry_validated", plan.get("live_entry_confirmed", signal_is_final))
               else "✗ هنوز تأیید نشده")
            + " | هدف ساختاری: "
            + ("✓" if checks.get("structural_target_available", bool(plan.get("targets"))) else "✗")
            + " | حد ضرر: "
            + ("✓" if checks.get("protective_stop_available", isinstance(plan.get("stop_loss"), (int, float))) else "✗")
        )
        lines.append(
            "مجوز نهایی BTC: "
            + ("فعال و هم‌جهت ✓" if checks.get("btc_direction_matches", signal_is_final) else
               "بسته/ناهم‌جهت ✗")
        )
        if checks.get("candidate_seconds_remaining") is not None:
            lines.append(
                f"زمان باقی‌مانده پنجره ۵ ساعته: {int(checks['candidate_seconds_remaining'])} ثانیه"
            )
        if checks.get("trigger_basket_seconds_remaining") is not None:
            lines.append(
                f"زمان باقی‌مانده سبد مستقل یک‌ساعته پس از تریگر: {int(checks['trigger_basket_seconds_remaining'])} ثانیه"
            )
        basket_status = plan.get("triggered_basket_status")
        if basket_status:
            basket_labels = {
                "awaiting_5m_and_1m_alignment": "تریگر ۱۵M وارد سبد یک‌ساعته شده؛ در انتظار تکمیل تأییدها",
                "expired": "مهلت سبد یک‌ساعته پایان یافت",
                "invalidated": "سبد تریگر به‌علت برگشت مومنتوم/تغییر جهت باطل شد",
            }
            lines.append(f"سبد تأیید پس از تریگر ۱۵M: {basket_labels.get(basket_status, basket_status)}")
            confirmations = plan.get("triggered_basket_confirmations") or {}
            if confirmations:
                lines.append(
                    f"وضعیت سبد: ۵M {'✓' if confirmations.get('5m_aligned') else '…'}"
                    f" | تأیید یک‌دقیقه {'✓' if confirmations.get('1m_macd_aligned') else '…'}"
                    f" | زمان باقی‌مانده: {int(confirmations.get('remaining_seconds') or 0)} ثانیه"
                )
            if plan.get("15m_trigger_started_at"):
                lines.append(f"زمان شروع سبد: {plan['15m_trigger_started_at']}")
        if plan.get("entry_status") == "live_market_entry_confirmed":
            lines.append(f"قیمت ورود نهایی بازار: {plan.get('live_entry_price', plan.get('entry'))}")
        if status == "insufficient_data":
            lines.append("دادهٔ کافی برای محاسبهٔ معتبر سطوح ورود موجود نیست.")
        elif status == "data_fetch_failed":
            lines.append("داده کندل از Kraken دریافت نشد؛ در این چرخه ستاپ محاسبه نشده است.")
        if plan.get("reason"):
            reason_fa = {
                "The provisional entry is not safely beyond the 15M protective stop.": "ورود برنامه‌ریزی‌شده در سمت امن حد ضرر ساختاری ۱۵ دقیقه قرار ندارد؛ ستاپ رد شد.",
                "No intact 1H structural target exists beyond the provisional entry.": "هدف ساختاری معتبر ۱ ساعته در سمت معامله پیدا نشد؛ تا تعیین هدف، سیگنال صادر نمی‌شود.",
                "15M structural stop exceeds the 30% margin-risk ceiling at 10x.": "فاصله حد ضرر ۱۵ دقیقه‌ای از سقف ریسک ۳۰٪ مارجین در اهرم ۱۰ بیشتر است؛ ستاپ رد شد.",
                "1H trend or inherited 4H context no longer supports this direction.": "روند ۱ ساعته یا تأیید ۴ ساعته دیگر از جهت نامزد پشتیبانی نمی‌کند؛ ستاپ رد شد.",
            }.get(str(plan["reason"]), str(plan["reason"]))
            lines.append(f"توضیح: {reason_fa}")
        if plan.get("signal_gate_reason") and plan.get("signal_gate_reason") != plan.get("reason"):
            lines.append(f"توضیح وضعیت دروازه: {plan['signal_gate_reason']}")
    return "\n".join(lines)

from __future__ import annotations
import argparse, json, os
from typing import Any
import requests
from nexus.engine1 import MarketIntelligenceEngine, write_report
from nexus.engine2 import TrendIntelligenceEngine
from nexus.engine3 import EntryTradePlanner
from nexus.chart_reports import build_market_charts

PHASE_FA = {
    "leader_wave2_early": "شروع موج دوم پس از بازیابی از فرسودگی",
    "emerging_trend": "شروع روند تازه",
    "early_trend": "ابتدای روند",
    "healthy_mid_trend": "میانه سالم روند",
    "early_confirmation": "تأیید اولیه روند",
}


def build_engine1_report(context: dict[str, Any]) -> str:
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
        f"وضعیت کلی بازار: {market.get('regime', 'نامشخص')}",
        f"پهنای بازار: صعودی {market.get('bullish_count', 0)} ({market.get('bullish_pct', 0)}%) | نزولی {market.get('bearish_count', 0)} ({market.get('bearish_pct', 0)}%) | خنثی {market.get('neutral_count', 0)}",
        "",
        "BTC:",
        f"1H: {(btc_tf.get('1h') or {}).get('direction', 'نامشخص')} | قدرت {(btc_tf.get('1h') or {}).get('trend_score', 'ناموجود')}",
        f"4H: {(btc_tf.get('4h') or {}).get('direction', 'نامشخص')} | قدرت {(btc_tf.get('4h') or {}).get('trend_score', 'ناموجود')}",
        f"روند روزانه: {btc_daily.get('direction', 'نامشخص')} | مرحله: {btc_daily.get('trend_stage', 'نامشخص')}",
        "",
        "رهبران قدرت نسبی در برابر BTC:",
    ]
    for item in (context.get("leaders") or [])[:8]:
        lines.append(f"• {item.get('symbol', '?')} | اختلاف مومنتوم: {((item.get('relative_strength_vs_btc') or {}).get('momentum_24h_difference_pct'))}")
    lines.extend(["", "این موتور فقط وضعیت و زمینه بازار را تحلیل می‌کند و سیگنال ورود صادر نمی‌کند."])
    return "\n".join(lines)


def build_telegram_report(ranked: dict[str, Any]) -> str:
    """Create a concise Persian Telegram report with evidence for every selected asset."""
    selected = ranked.get("selected_top_10") or []
    lines = [
        "🧠 NEXUS FUTURES | گزارش مغز روند",
        f"ارزیابی کل بازار: {ranked.get('universe_count', 0)} ارز",
        f"واجد شرایط: {ranked.get('eligible_count', 0)} | انتخاب نهایی: {len(selected)} از ۱۰",
        "",
        "معیار انتخاب: سابقه روند جهت‌دار و کم‌نوسان هفته، شروع موج تازه، هم‌جهتی 1H/4H و نقدشوندگی.",
        "توجه: این فهرست نامزد بررسی ورود است، نه دستور معامله.",
        "",
    ]
    if not selected:
        lines.append("امروز ارزی واجد شرایط انتخاب نشد؛ برای تکمیل فهرست، ارز رنج یا فرسوده اضافه نشده است.")
    for item in selected:
        daily = item.get("daily") or {}
        hourly = item.get("hourly") or {}
        direction = "صعودی 🟢" if item.get("direction") == "bullish" else "نزولی 🔴"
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
            f"{item.get('rank', '-')}. {item.get('symbol', 'نامشخص')} | {direction} | امتیاز {item.get('score', 0):.1f}/100",
            f"مرحله: {phase}",
            f"هفته: ADX {fmt(adx)} | ER7 {fmt(er7)} | ER14 {fmt(er14)} | ثبات جهت {fmt(consistency * 100 if consistency is not None else None, '%')} | بازده ۷روزه {fmt(ret7, '%')}",
            f"تایم‌فریم: 1H {hourly.get('direction', 'نامشخص')} | 4H {hourly.get('four_hour_direction', 'نامشخص')} | ATR روزانه {fmt(atr, '%')}",
            "دلایل: " + ("؛ ".join(reasons) if reasons else "هم‌جهتی و امتیاز ترکیبی روند"),
            "",
        ])
    lines.extend([
        "موتور دوم فقط رتبه‌بندی و انتخاب نامزد انجام می‌دهد.",
        "نقطه ورود، حد ضرر و حد سود در گزارش جداگانه موتور سوم ارائه می‌شود.",
    ])
    return "\n".join(lines)


def build_entry_report(result: dict[str, Any]) -> str:
    lines = [
        "🎯 NEXUS FUTURES | موتور سوم: برنامه ورود و معامله",
        f"نامزد بررسی‌شده: {result.get('candidate_count', 0)} | ستاپ آماده: {result.get('setup_ready_count', 0)}",
        "قیمت‌ها بر پایه آخرین کندل بسته‌شده‌اند؛ پیش از اجرا باید قیمت زنده و اعتبار ساختار دوباره بررسی شود.",
        "اهرم 25x فقط مقایسه‌ای است؛ موتور ضریب پیشنهادی را با توجه به فاصله SL محاسبه می‌کند.",
        "قیمت ورود، Limit محاسبه‌شده نزدیک کف/سقف اصلاح است؛ تا رسیدن قیمت، وضعیت انتظار است.",
        "",
    ]
    plans = result.get("plans") or []
    if not plans:
        lines.append("موتور دوم نامزدی برای بررسی ورود انتخاب نکرده است.")
    for index, plan in enumerate(plans, 1):
        direction = "خرید 🟢" if plan.get("side") == "long" else "فروش 🔴" if plan.get("side") == "short" else "بدون جهت"
        lines.append(f"{index}. {plan.get('symbol', 'نامشخص')} | {direction} | وضعیت: {plan.get('status', 'نامشخص')}")
        if plan.get("status") == "setup_ready":
            targets = plan.get("targets") or {}
            margin = plan.get("estimated_margin_gain_pct_at_25x") or {}
            lines.extend([
                f"قیمت فعلی مرجع: {plan.get('current_reference_price', plan['entry']):.8g}",
                f"محدوده ورود Limit: {plan.get('entry_zone', {}).get('low', plan['entry']):.8g} تا {plan.get('entry_zone', {}).get('high', plan['entry']):.8g}",
                f"قیمت ورود محاسبه‌شده: {plan['entry']:.8g} | وضعیت: {plan.get('entry_status', 'منتظر بررسی')}",
                f"حد ضرر ساختاری: {plan['stop_loss']:.8g} | فاصله ریسک قیمت: {plan['risk_pct_price']:.2f}%",
                f"TP1: {targets['tp1']:.8g} | TP2: {targets['tp2']:.8g} | TP3: {targets['tp3']:.8g}",
                f"اهرم پیشنهادی: {plan.get('recommended_leverage', 10)}x | زیان مارجین تا SL: {plan.get('margin_loss_pct_at_recommended_leverage', 0):.1f}%",
                f"بازده مارجین در اهرم پیشنهادی: TP1 {plan.get('estimated_margin_gain_pct_at_recommended_leverage', {}).get('tp1', 0):.1f}% | TP2 {plan.get('estimated_margin_gain_pct_at_recommended_leverage', {}).get('tp2', 0):.1f}% | TP3 {plan.get('estimated_margin_gain_pct_at_recommended_leverage', {}).get('tp3', 0):.1f}%",
                f"مقایسه بازده در 25x: TP1 {margin['tp1']:.1f}% | TP2 {margin['tp2']:.1f}% | TP3 {margin['tp3']:.1f}%",
                f"محرک 5M: {plan.get('trigger')} | نسبت ریسک/بازده: 1:1 / 1:2 / 1:3",
            ])
            if plan.get("risk_warning"):
                lines.append("⚠️ " + plan["risk_warning"])
        else:
            lines.append("علت: " + plan.get("reason", "ستاپ معتبر تشکیل نشده است."))
        lines.append("")
    lines.append("این گزارش پیشنهاد اجرایی خودکار یا ارسال سفارش نیست؛ فقط برنامه تحلیلی است.")
    return "\n".join(lines)


def telegram_keyboard() -> dict[str, Any]:
    return {"inline_keyboard": [
        [{"text": "📊 نمایش ۱۰ ارز برتر", "callback_data": "show_top10"}],
        [{"text": "🔄 اسکن کامل بازار", "callback_data": "full_scan"}],
        [{"text": "🎯 گزارش نقاط ورود", "callback_data": "entry_report"}],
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
    with open(path, "rb") as photo:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data={"chat_id": chat_id, "caption": caption[:1000]},
            files={"photo": photo},
            timeout=45,
        )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram sendPhoto failed: {payload}")


def send_engine2_charts(manifest: dict[str, Any], ranked: dict[str, Any], token: str, chat_id: str) -> None:
    for item in ranked.get("selected_top_10") or []:
        symbol = item.get("symbol", "")
        chart = manifest.get(symbol) or {}
        path = chart.get("path")
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Chart image missing for Engine 2 asset {symbol}")
        direction = "صعودی" if item.get("direction") == "bullish" else "نزولی"
        phase = PHASE_FA.get(item.get("phase"), item.get("phase", "نامشخص"))
        caption = f"🧠 موتور دوم | {item.get('rank', '-')}. {symbol} | {direction} | {phase} | امتیاز {item.get('score', 0):.1f}/100"
        send_telegram_photo(path, caption, token, chat_id)


def send_engine3_charts(manifest: dict[str, Any], entry_result: dict[str, Any], token: str, chat_id: str) -> None:
    for plan in entry_result.get("plans") or []:
        symbol = plan.get("symbol", "")
        chart = manifest.get(symbol) or {}
        path = chart.get("path")
        if not path or not os.path.isfile(path):
            raise RuntimeError(f"Chart image missing for Engine 3 asset {symbol}")
        status = plan.get("status", "نامشخص")
        caption = f"🎯 موتور سوم | {symbol} | وضعیت: {status}"
        if status == "setup_ready":
            caption += (
                f" | Entry: {plan.get('entry', 0):.8g}"
                f" | SL: {plan.get('stop_loss', 0):.8g}"
                f" | TP1: {plan.get('targets', {}).get('tp1', 0):.8g}"
                f" | TP2: {plan.get('targets', {}).get('tp2', 0):.8g}"
                f" | TP3: {plan.get('targets', {}).get('tp3', 0):.8g}"
                f" | Leverage: {plan.get('recommended_leverage', 0)}x"
            )
        else:
            caption += f" | {plan.get('reason', 'ستاپ معتبر تشکیل نشده است.')}"
        send_telegram_photo(path, caption, token, chat_id)


def main():
    parser = argparse.ArgumentParser(description="NEXUS FUTURES — Engines 1, 2 and 3")
    parser.add_argument("--output-dir", default="output")
    args = parser.parse_args()
    context = MarketIntelligenceEngine().run()
    os.makedirs(args.output_dir, exist_ok=True)
    context_path = os.path.join(args.output_dir, "engine1_context.json")
    trend_path = os.path.join(args.output_dir, "engine2_top10.json")
    telegram_path = os.path.join(args.output_dir, "engine2_telegram_report.txt")
    entry_path = os.path.join(args.output_dir, "engine3_entry_plans.json")
    entry_report_path = os.path.join(args.output_dir, "engine3_entry_report.txt")
    write_report(context, context_path)
    ranked = TrendIntelligenceEngine().run(context)
    with open(trend_path, "w", encoding="utf-8") as f:
        json.dump(ranked, f, ensure_ascii=False, indent=2)
    entry_result = EntryTradePlanner().run(ranked)
    with open(entry_path, "w", encoding="utf-8") as f:
        json.dump(entry_result, f, ensure_ascii=False, indent=2)
    chart_dir = os.path.join(args.output_dir, "charts")
    chart_symbols = [x.get("symbol") for x in ranked.get("selected_top_10", []) if x.get("symbol")]
    chart_manifest = build_market_charts(chart_symbols, chart_dir)
    chart_manifest_path = os.path.join(args.output_dir, "chart_manifest.json")
    with open(chart_manifest_path, "w", encoding="utf-8") as f:
        json.dump(chart_manifest, f, ensure_ascii=False, indent=2)
    engine1_report = build_engine1_report(context)
    report = build_telegram_report(ranked)
    entry_report = build_entry_report(entry_result)
    engine1_report_path = os.path.join(args.output_dir, "engine1_telegram_report.txt")
    with open(engine1_report_path, "w", encoding="utf-8") as f:
        f.write(engine1_report)
    with open(telegram_path, "w", encoding="utf-8") as f:
        f.write(report)
    with open(entry_report_path, "w", encoding="utf-8") as f:
        f.write(entry_report)
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    send_telegram_report(engine1_report, token, chat_id)
    send_telegram_report(report, token, chat_id)
    send_engine2_charts(chart_manifest, ranked, token, chat_id)
    send_telegram_report(entry_report, token, chat_id)
    send_engine3_charts(chart_manifest, entry_result, token, chat_id)
    send_telegram_report(
        "✅ اسکن کامل NEXUS به پایان رسید. گزارش موتور اول، ۱۰ ارز برتر موتور دوم و نقاط ورود موتور سوم ارسال شدند.",
        token, chat_id,
    )
    print(json.dumps({
        "status": "ok", "telegram_status": "sent",
        "engine1_schema": context["schema_version"],
        "engine2_schema": ranked["schema_version"],
        "engine3_schema": entry_result["schema_version"],
        "universe": ranked["universe_count"], "eligible": ranked["eligible_count"],
        "selected": ranked["selected_count"], "entry_ready": entry_result["setup_ready_count"],
        "top_symbols": [x["symbol"] for x in ranked["selected_top_10"]],
        "engine1_output": context_path, "engine2_output": trend_path,
        "engine3_output": entry_path, "entry_report": entry_report_path,\n        "chart_manifest": chart_manifest_path, "chart_count": len(chart_manifest),
        "telegram_report": telegram_path,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()

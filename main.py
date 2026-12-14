from __future__ import annotations
import argparse, json, os
from typing import Any
import requests
from nexus.engine1 import MarketIntelligenceEngine, write_report
from nexus.engine2 import TrendIntelligenceEngine


PHASE_FA = {
    "leader_wave2_early": "شروع موج دوم پس از بازیابی از فرسودگی",
    "emerging_trend": "شروع روند تازه",
    "early_trend": "ابتدای روند",
    "healthy_mid_trend": "میانه سالم روند",
    "early_confirmation": "تأیید اولیه روند",
}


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
        er7 = daily.get("efficiency_ratio_7d")
        er14 = daily.get("efficiency_ratio_14d")
        consistency = daily.get("directional_consistency_7d")
        adx = daily.get("adx14")
        ret7 = daily.get("return_7d_pct")
        atr = daily.get("atr_pct")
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
        "نقطه ورود، حد ضرر و حد سود در موتور سوم بررسی خواهد شد.",
    ])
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
    # Keep a safety margin below Telegram's 4096-character message limit.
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


def main():
    parser=argparse.ArgumentParser(description="NEXUS FUTURES — Engines 1 and 2")
    parser.add_argument("--output-dir",default="output")
    args=parser.parse_args()
    context=MarketIntelligenceEngine().run()
    os.makedirs(args.output_dir,exist_ok=True)
    context_path=os.path.join(args.output_dir,"engine1_context.json")
    trend_path=os.path.join(args.output_dir,"engine2_top10.json")
    telegram_path=os.path.join(args.output_dir,"engine2_telegram_report.txt")
    write_report(context,context_path)
    ranked=TrendIntelligenceEngine().run(context)
    with open(trend_path,"w",encoding="utf-8") as f:
        json.dump(ranked,f,ensure_ascii=False,indent=2)
    report=build_telegram_report(ranked)
    with open(telegram_path,"w",encoding="utf-8") as f:
        f.write(report)
    send_telegram_report(
        report, os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        os.environ.get("TELEGRAM_CHAT_ID", ""),
    )
    print(json.dumps({
        "status":"ok","telegram_status":"sent",
        "engine1_schema":context["schema_version"],
        "engine2_schema":ranked["schema_version"],
        "universe":ranked["universe_count"],"eligible":ranked["eligible_count"],
        "selected":ranked["selected_count"],
        "top_symbols":[x["symbol"] for x in ranked["selected_top_10"]],
        "engine1_output":context_path,"engine2_output":trend_path,
        "telegram_report":telegram_path,
    },ensure_ascii=False))


if __name__=="__main__": main()

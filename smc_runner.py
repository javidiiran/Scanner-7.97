#!/usr/bin/env python3
from __future__ import annotations
import json, logging, os, sys, threading, time
from pathlib import Path
from services.smc_breakout import (
    Candle, _chart_candles_from_rows, _create_smc_50_candle_chart,
    run_smc_breakout_engine, _build_alert_message,
)
LOG=logging.getLogger("scanner797.smc")
STATE_PATH=Path(os.getenv("SMC_STATE_PATH","smc_state.json"))
SCAN_INTERVAL_SECONDS=max(10,int(os.getenv("SMC_SCAN_INTERVAL_SECONDS","120")))
ACTIVE_WINDOW_MS=60*60*1000
STATE_LOCK=threading.RLock()
def load_state():
    try:
        value=json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value,dict) else {}
    except (FileNotFoundError,json.JSONDecodeError): return {}
def save_state(state):
    STATE_PATH.parent.mkdir(parents=True,exist_ok=True)
    tmp=STATE_PATH.with_suffix(STATE_PATH.suffix+".tmp")
    tmp.write_text(json.dumps(state,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(STATE_PATH)
def gate_snapshot(state,now_ms=None):
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    smc=state.get("smc",{}) if isinstance(state,dict) else {}
    if not isinstance(smc,dict): smc={}
    direction=str(smc.get("last_reported_direction","")).upper()
    until=int(smc.get("scanner797_active_until_ms",0) or 0)
    active=direction in ("BUY","SELL") and until>now_ms
    return {"active":active,"direction":direction if active else None,"active_until_ms":until}
def run_forever():
    state=load_state()
    LOG.info("BTC SMC engine active without time cooldown; interval=%ss",SCAN_INTERVAL_SECONDS)
    while True:
        try:
            if run_smc_breakout_engine(state,save_state,STATE_LOCK):
                delivered=int(time.time()*1000)
                with STATE_LOCK:
                    smc=state.setdefault("smc",{})
                    direction=str(smc.get("last_reported_direction","")).upper()
                    if direction in ("BUY","SELL"):
                        smc["scanner797_last_triggered_ms"]=delivered
                        smc["scanner797_active_until_ms"]=delivered+ACTIVE_WINDOW_MS
                        save_state(state)
                        LOG.warning("New SMC %s delivered; 7.97 authorization renewed for 60 minutes",direction)
        except KeyboardInterrupt: return 0
        except Exception: LOG.exception("SMC scan failed; independent loop continues")
        time.sleep(SCAN_INTERVAL_SECONDS)
if __name__=="__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"),format="%(asctime)s %(levelname)s %(message)s")
    if "--self-test" in sys.argv:
        assert gate_snapshot({"smc":{"last_reported_direction":"BUY","scanner797_active_until_ms":2000}},1000)["active"]
        assert not gate_snapshot({"smc":{"last_reported_direction":"BUY","scanner797_active_until_ms":1000}},1000)["active"]
        assert gate_snapshot({"smc":{"last_reported_direction":"SELL","scanner797_active_until_ms":2000}},1000)["direction"]=="SELL"
        assert not gate_snapshot({"smc":{"last_reported_direction":"WAIT","scanner797_active_until_ms":2000}},1000)["active"]

        independent_event = {
            "symbol": "PF_TESTUSD", "direction": "SELL", "kind": "internal",
            "low": 99.0, "high": 101.0, "close": 98.0,
            "creation_time": 1_700_000_000_000, "candle_time": 1_700_000_900_000,
        }
        independent_message = _build_alert_message(independent_event, [], {}, 7)
        assert "گزارش مستقل SMC" in independent_message
        assert "PF_TESTUSD" in independent_message
        assert "گزارش فقط با شکست SMC بیت‌کوین صادر می‌شود" in independent_message
        assert "مستقل از سیگنال معاملاتی BTC و موتور سیگنال 7.97" in independent_message

        # Regression test: the report chart receives Candle objects for its
        # price panel while the original OHLC rows remain available to indicators.
        rows = [
            {"time": i * 3_600_000, "open": 100+i, "high": 102+i,
             "low": 99+i, "close": 101+i, "volume": 10+i}
            for i in range(60)
        ]
        chart_candles = _chart_candles_from_rows(rows)
        assert len(chart_candles) == 60 and isinstance(chart_candles[-1], Candle)
        assert chart_candles[-1].close == float(rows[-1]["close"])
        chart_path = _create_smc_50_candle_chart(
            symbol="SELFTEST", candles=chart_candles, boxes=[],
            direction="BUY", impulse_candles=rows,
            impulse_15m_candles=rows, impulse_5m_candles=rows,
        )
        assert os.path.isfile(chart_path) and os.path.getsize(chart_path) > 0
        os.remove(chart_path)
        print("Embedded SMC gate and chart self-tests: OK")
    else: sys.exit(run_forever())

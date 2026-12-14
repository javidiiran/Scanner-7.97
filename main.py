from __future__ import annotations
import argparse, json
from nexus.engine1 import MarketIntelligenceEngine, write_report

def main():
    parser=argparse.ArgumentParser(description="NEXUS FUTURES — Engine 1")
    parser.add_argument("--output",default="output/engine1_context.json")
    args=parser.parse_args()
    report=MarketIntelligenceEngine().run()
    write_report(report,args.output)
    print(json.dumps({"status":"ok","output":args.output,"schema_version":report["schema_version"],
        "market_regime":report["market"]["regime"],"universe":report["market"]["perpetual_universe_count"],
        "records_emitted":report["data_quality"]["asset_records_emitted"],
        "btc_1h":report["btc"]["timeframes"]["1h"]["direction"],
        "btc_4h":report["btc"]["timeframes"]["4h"]["direction"]},ensure_ascii=False))

if __name__=="__main__": main()

from __future__ import annotations
import argparse, json, os
from nexus.engine1 import MarketIntelligenceEngine, write_report
from nexus.engine2 import TrendIntelligenceEngine

def main():
    parser=argparse.ArgumentParser(description="NEXUS FUTURES — Engines 1 and 2")
    parser.add_argument("--output-dir",default="output")
    args=parser.parse_args()
    context=MarketIntelligenceEngine().run()
    os.makedirs(args.output_dir,exist_ok=True)
    context_path=os.path.join(args.output_dir,"engine1_context.json")
    trend_path=os.path.join(args.output_dir,"engine2_top10.json")
    write_report(context,context_path)
    ranked=TrendIntelligenceEngine().run(context)
    with open(trend_path,"w",encoding="utf-8") as f:
        json.dump(ranked,f,ensure_ascii=False,indent=2)
    print(json.dumps({
        "status":"ok","engine1_schema":context["schema_version"],
        "engine2_schema":ranked["schema_version"],
        "universe":ranked["universe_count"],"eligible":ranked["eligible_count"],
        "selected":ranked["selected_count"],
        "top_symbols":[x["symbol"] for x in ranked["selected_top_10"]],
        "engine1_output":context_path,"engine2_output":trend_path
    },ensure_ascii=False))

if __name__=="__main__": main()

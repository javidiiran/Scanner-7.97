from __future__ import annotations
import argparse
import json
from nexus.engine1 import MarketIntelligenceEngine, write_report


def main() -> None:
    parser = argparse.ArgumentParser(description="NEXUS FUTURES — Engine 1 market intelligence")
    parser.add_argument("--output", default="output/engine1_context.json")
    args = parser.parse_args()
    report = MarketIntelligenceEngine().run()
    write_report(report, args.output)
    print(json.dumps({"status": "ok", "output": args.output, "schema_version": report["schema_version"],
                      "regime": report["market"]["regime"],
                      "perpetual_universe_count": report["market"]["perpetual_universe_count"],
                      "per_symbol_messages": report["engine2_handoff"]["per_symbol_messages"],
                      "btc_1h": report["btc"]["1h"]["direction"],
                      "btc_4h": report["btc"]["4h"]["direction"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

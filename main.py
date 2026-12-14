from __future__ import annotations
import argparse
import json
from nexus.engine1 import MarketIntelligenceEngine, write_report


def main() -> None:
    parser = argparse.ArgumentParser(description="NEXUS FUTURES — Engine 1 market intelligence")
    parser.add_argument("--output", default="output/engine1_context.json")
    parser.add_argument("--max-assets", type=int, default=None, help="Optional smaller universe for a quick diagnostic run")
    args = parser.parse_args()
    report = MarketIntelligenceEngine().run(max_assets=args.max_assets)
    write_report(report, args.output)
    print(json.dumps({"status": "ok", "output": args.output, "schema_version": report["schema_version"],
                      "regime": report["market"]["regime"], "contracts_analyzed": report["market"]["contracts_analyzed"],
                      "btc_1h": report["btc"]["1h"]["direction"], "btc_4h": report["btc"]["4h"]["direction"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

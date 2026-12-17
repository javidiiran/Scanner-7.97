import base64
import gzip
import json
import os
import unittest
from pathlib import Path


class BTCAltcoinStructureResearch(unittest.TestCase):
    def test_inspect_live_snapshot_schema(self):
        path = Path("data/engine1_latest.json")
        self.assertTrue(path.exists(), "Engine 1 snapshot is not present in checkout")
        wrapper = json.loads(path.read_text(encoding="utf-8"))
        payload = gzip.decompress(base64.b64decode(wrapper["data"]))
        data = json.loads(payload)
        assets = data.get("assets") or {}
        if isinstance(assets, list):
            rows = assets
        else:
            rows = list(assets.values())
        print("\nBTC_ALT_RESEARCH_SCHEMA")
        print(json.dumps({
            "generated_at": data.get("generated_at"),
            "top_keys": list(data.keys()),
            "btc_keys": list((data.get("btc") or {}).keys()),
            "assets_count": len(rows),
            "asset_sample": {
                "symbol": (rows[0] or {}).get("symbol") if rows else None,
                "keys": list((rows[0] or {}).keys()) if rows else [],
                "candle_count": len((rows[0] or {}).get("discovery_1h_candles") or []) if rows else 0,
            },
            "btc_candle_count": len((data.get("btc") or {}).get("discovery_1h_candles") or []),
        }, ensure_ascii=False))
        self.assertGreater(len(rows), 0)


if __name__ == "__main__":
    unittest.main()

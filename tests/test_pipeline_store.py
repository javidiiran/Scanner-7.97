import unittest

from nexus.pipeline_store import decode_value, encode_value


class PipelineStorageTests(unittest.TestCase):
    def test_compressed_handoff_round_trips_unicode_json(self):
        value = {
            "schema_version": "nexus.test.v1",
            "btc": {"direction": "bearish", "stage_fa": "ابتدای روند"},
            "assets": [{"symbol": "PF_XBTUSD", "score": 82.5}],
        }
        stored = encode_value(value, compress=True)
        self.assertEqual(stored["_nexus_storage_encoding"], "gzip+base64")
        self.assertLess(len(stored["data"]), len(str(value).encode("utf-8")) * 2)
        self.assertEqual(decode_value(stored), value)

    def test_uncompressed_handoff_remains_backward_compatible(self):
        value = {"schema_version": "legacy", "value": 7}
        self.assertEqual(encode_value(value), value)
        self.assertEqual(decode_value(value), value)


if __name__ == "__main__":
    unittest.main()

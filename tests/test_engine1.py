import unittest
from nexus.engine1 import (_closed_candles,_correlation,_rsi,_macd,_dmi_adx,
                           _bollinger,_snapshot,_structure)


def candles_from_closes(closes):
    return [{"time":i*3600000,"open":x-.2,"high":x+.6,"low":x-.6,"close":x,
             "volume":100+i} for i,x in enumerate(closes)]


class EngineOneTests(unittest.TestCase):
    def test_closed_candles_excludes_live_bar(self):
        now=1_800_000_000_000
        raw=[{"time":now-7_200_000,"open":"10","high":"12","low":"9","close":"11","volume":"5"},
             {"time":now-1_800_000,"open":"11","high":"13","low":"10","close":"12","volume":"6"}]
        rows=_closed_candles(raw,3600,now)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["close"],11.0)

    def test_correlation(self):
        self.assertAlmostEqual(_correlation(list(range(1,13)),[2*x for x in range(1,13)]),1.0)

    def test_rsi_bounds(self):
        self.assertEqual(_rsi([float(x) for x in range(30)]),100.0)
        self.assertEqual(_rsi([float(30-x) for x in range(30)]),0.0)

    def test_macd_available_after_warmup(self):
        m=_macd([100+i for i in range(80)])
        self.assertIsNotNone(m["histogram"])
        self.assertGreater(m["line"],0)

    def test_dmi_adx(self):
        c=candles_from_closes([100+i for i in range(80)])
        d=_dmi_adx(c)
        self.assertGreater(d["plus_di"],d["minus_di"])
        self.assertIsNotNone(d["adx"])

    def test_bollinger(self):
        b=_bollinger([100+i for i in range(30)])
        self.assertGreater(b["upper"],b["middle"])
        self.assertGreater(b["middle"],b["lower"])

    def test_structure(self):
        self.assertEqual(_structure(candles_from_closes([100+i for i in range(25)]))["state"],
                         "higher_highs_higher_lows")

    def test_snapshot_has_two_timeframes_and_indicators(self):
        c1=candles_from_closes([100+i*.3 for i in range(90)])
        c4=candles_from_closes([100+i for i in range(80)])
        snap=_snapshot("PF_TESTUSD",c1,c4,[.001]*89,20.0,{"volumeQuote":"1000","fundingRate":"0.0001"})
        self.assertIn("1h",snap["timeframes"])
        self.assertIn("4h",snap["timeframes"])
        self.assertIn("dmi_adx14",snap["timeframes"]["1h"])
        self.assertEqual(snap["data_status"],"ok")
        self.assertEqual(snap["derivatives"]["funding_context"],"positive")

    def test_missing_data_record_is_still_possible(self):
        snap=_snapshot("PF_EMPTY",[],[],[],None,{})
        self.assertEqual(snap["symbol"],"PF_EMPTY")
        self.assertEqual(snap["data_status"],"candle_fetch_failed_or_empty")


if __name__=="__main__":
    unittest.main()

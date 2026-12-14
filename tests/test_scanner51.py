import unittest
from unittest.mock import patch
import scanner5_engine as engine


class Scanner51ArchitectureTests(unittest.TestCase):
    def test_one_engine_three_stages_and_no_btc_window_gate(self):
        self.assertEqual(len(engine.STAGES), 3)
        self.assertFalse(hasattr(engine, "_btc_gate"))
        self.assertFalse(hasattr(engine, "BTC_WINDOW_MS"))
        self.assertFalse(hasattr(engine, "FINAL_WINDOW_MS"))
        self.assertFalse(hasattr(engine, "_newest_reversal_cross"))

    def test_five_minute_filter_result_is_persisted(self):
        source=open(engine.__file__,encoding="utf-8").read()
        self.assertIn('new_entries[symbol].get("macd_signal_slope_5m")',source)
        self.assertIn('entry_state = dict(previous)',source)

    def test_mixed_slope_direction(self):
        buy=[0,1,0,1,0,1,0,1,0,1,2]
        sell=[1,0,1,0,1,0,1,0,1,0,-1]
        self.assertTrue(engine._mixed_slope_pattern(buy,"BUY")[0])
        self.assertTrue(engine._mixed_slope_pattern(sell,"SELL")[0])
        self.assertFalse(engine._mixed_slope_pattern(buy,"SELL")[0])

    def test_one_engine_scans_both_basket_directions(self):
        shared={"basket_snapshot_at_ms":1,"directional_baskets":{
            "BUY":{"movers":[("PF_UP",5.0,{"six_hour_change":5.0})],"adx_er":[],"daily_movers":[]},
            "SELL":{"movers":[("PF_DOWN",-5.0,{"six_hour_change":-5.0})],"adx_er":[],"daily_movers":[]}},
            "six_hour_universe_cache":{"complete":True,"metrics":{},"failed":[]},"basket_refresh_done":True}
        def fake_cycle(state,tickers,side):
            d=side["scan_direction"]; symbol="PF_UP" if d=="BUY" else "PF_DOWN"
            return state,[],[{"symbol":symbol,"direction":d}],{
                "funnel":{name:{"entered":0,"passed":0,"rejected":0} for name in engine.STAGES},
                "data_error_symbols":[],"chain_checks":{"basket_to_macd15m":True}},{"active":True,"direction":d}
        with patch.object(engine,"_run_direction_cycle",side_effect=fake_cycle) as call:
            result=engine.run_engine_cycle({}, {}, shared)
        self.assertEqual(call.call_count,2)
        self.assertEqual({x["direction"] for x in result[2]},{"BUY","SELL"})
        self.assertEqual({x["symbol"] for x in result[2]},{"PF_UP","PF_DOWN"})


if __name__=="__main__":
    unittest.main()

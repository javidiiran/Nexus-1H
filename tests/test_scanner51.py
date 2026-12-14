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
        # The same symbol may legitimately be present in both directional
        # aggregates when different initial source baskets assign opposite sides.
        shared={"basket_snapshot_at_ms":1,"basket_ready":True,"directional_baskets":{
            "BUY":{"movers":[("PF_BOTH",5.0,{"six_hour_change":5.0})],
                   "adx_er":[("PF_BOTH",10.0,{"six_hour_change":5.0,"score":10.0})],
                   "daily_movers":[("PF_BUY",3.0,{"daily_change":3.0})]},
            "SELL":{"movers":[("PF_BOTH",-5.0,{"six_hour_change":-5.0})],
                    "adx_er":[],"daily_movers":[("PF_SELL",-3.0,{"daily_change":-3.0})]}},
            "six_hour_universe_cache":{"complete":True,"metrics":{},"failed":[]},"basket_refresh_done":True}
        def fake_cycle(state,tickers,side):
            d=side["scan_direction"]
            return state,[],[{"symbol":"PF_BOTH","direction":d}],{
                "funnel":{name:{"entered":0,"passed":0,"rejected":0} for name in engine.STAGES},
                "data_error_symbols":[],"chain_checks":{"basket_to_macd15m":True}},{"active":True,"direction":d}
        with patch.object(engine,"_run_direction_cycle",side_effect=fake_cycle) as call:
            result=engine.run_engine_cycle({}, {}, shared)
        self.assertEqual(call.call_count,2)
        self.assertEqual([(x["symbol"],x["direction"]) for x in result[2]],
                         [("PF_BOTH","BUY"),("PF_BOTH","SELL")])

    def test_same_direction_source_duplicates_are_one_scan_membership(self):
        # Duplicate entries across the three initial source lists merge once
        # in BUY, with all source labels retained by the single membership.
        shared={"basket_snapshot_at_ms":1,"directional_baskets":{
            "BUY":{"movers":[("PF_DUP",5.0,{"six_hour_change":5.0,"score":4.0})],
                   "adx_er":[("PF_DUP",4.0,{"six_hour_change":5.0,"score":4.0})],
                   "daily_movers":[("PF_DUP",2.0,{"daily_change":2.0})]},
            "SELL":{"movers":[],"adx_er":[],"daily_movers":[]}},
            "six_hour_universe_cache":{"complete":True,"metrics":{},"failed":[]},"basket_refresh_done":True}
        with patch.object(engine,"_run_direction_cycle") as call:
            engine.run_engine_cycle({}, {}, shared)
        buy_state=call.call_args_list[0].args[0]
        self.assertEqual(len(buy_state.get("last_basket", [])),1)
        self.assertEqual(buy_state["last_basket"][0]["symbol"],"PF_DUP")

    def test_failed_universe_fetch_is_not_marked_complete(self):
        source=open(engine.__file__,encoding="utf-8").read()
        self.assertIn('cache["complete"] = not pending and not cache["failed"]',source)
        self.assertIn('failed_retry_after_ms',source)


if __name__=="__main__":
    unittest.main()

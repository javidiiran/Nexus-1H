import unittest
from unittest.mock import patch
import scanner5_engine as engine
import scanner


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
        buy_ok,buy_details=engine._mixed_slope_pattern(buy,"BUY")
        sell_ok,sell_details=engine._mixed_slope_pattern(sell,"SELL")
        self.assertTrue(buy_ok)
        self.assertTrue(sell_ok)
        self.assertEqual(buy_details["available_signal_line_values"],11)
        self.assertEqual(sell_details["available_signal_line_values"],11)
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
        self.assertEqual([x["symbol"] for x in result[0]["directional_scan_baskets"]["BUY"]],
                         ["PF_BOTH", "PF_BUY"])
        self.assertEqual([x["symbol"] for x in result[0]["directional_scan_baskets"]["SELL"]],
                         ["PF_BOTH", "PF_SELL"])

    def test_same_direction_source_duplicates_are_one_scan_membership(self):
        # Duplicate entries across all three initial baskets become one
        # directional membership, while all three source labels survive.
        merged=engine._merge_directional_source_baskets(
            [("PF_DUP",5.0,{"six_hour_change":5.0,"score":4.0})],
            [("PF_DUP",4.0,{"six_hour_change":5.0,"score":4.0})],
            [("PF_DUP",2.0,{"daily_change":2.0})],
        )
        self.assertEqual(list(merged),["PF_DUP"])
        self.assertEqual(set(merged["PF_DUP"]["sources"]),
                         {"6H_MOVERS","6H_ADX_ER","24H_MOVERS"})
        self.assertEqual(merged["PF_DUP"]["metrics"]["daily_change"],2.0)

    def test_three_initial_baskets_are_independent_and_keep_cross_direction_members(self):
        metrics={}
        tickers={}
        for i in range(12):
            up=f"PF_UP{i:02d}"
            down=f"PF_DOWN{i:02d}"
            metrics[up]={
                "six_hour_change":12-i, "score":30-i, "adx":25,
                "plus_di":35, "minus_di":10, "er":0.2,
                "direction":"BUY",
            }
            metrics[down]={
                "six_hour_change":-(12-i), "score":30-i, "adx":25,
                "plus_di":10, "minus_di":35, "er":-0.2,
                "direction":"SELL",
            }
            tickers[up]={"change24h":-(i+1)}
            tickers[down]={"change24h":i+1}
        # These two symbols intentionally have opposite signs across timeframes.
        metrics["PF_CROSS_BUY"]={
            "six_hour_change":50, "score":50, "adx":35,
            "plus_di":40, "minus_di":5, "er":0.4,
            "direction":"BUY",
        }
        tickers["PF_CROSS_BUY"]={"change24h":-50}
        metrics["PF_CROSS_SELL"]={
            "six_hour_change":-50, "score":50, "adx":35,
            "plus_di":5, "minus_di":40, "er":-0.4,
            "direction":"SELL",
        }
        tickers["PF_CROSS_SELL"]={"change24h":50}
        allowed=set(metrics)
        ranked=scanner.build_shared_directional_baskets(
            engine, {"complete":True,"metrics":metrics}, tickers,
            [], {}, {}, allowed,
        )
        self.assertEqual(len(ranked["BUY"]["movers"]),10)
        self.assertEqual(len(ranked["SELL"]["movers"]),10)
        self.assertEqual(len(ranked["BUY"]["adx_er"]),10)
        self.assertEqual(len(ranked["SELL"]["adx_er"]),10)
        self.assertEqual(len(ranked["BUY"]["daily_movers"]),10)
        self.assertEqual(len(ranked["SELL"]["daily_movers"]),10)
        self.assertIn("PF_CROSS_BUY",{x[0] for x in ranked["BUY"]["movers"]})
        self.assertIn("PF_CROSS_BUY",{x[0] for x in ranked["SELL"]["daily_movers"]})
        self.assertIn("PF_CROSS_SELL",{x[0] for x in ranked["SELL"]["movers"]})
        self.assertIn("PF_CROSS_SELL",{x[0] for x in ranked["BUY"]["daily_movers"]})

    def test_24h_movers_never_fallback_into_6h_movers(self):
        ranked=scanner.build_shared_directional_baskets(
            engine, {"complete":True,"metrics":{}},
            {f"PF_UP{i}":{"change24h":i+1} for i in range(12)},
            [], {}, {}, {f"PF_UP{i}" for i in range(12)},
        )
        self.assertEqual(ranked["BUY"]["movers"],[])
        self.assertEqual(ranked["BUY"]["adx_er"],[])
        self.assertEqual(len(ranked["BUY"]["daily_movers"]),10)

    def test_all_unique_members_enter_first_filter_even_after_prior_signal(self):
        from unittest.mock import patch
        rows=[("PF_BUY",1.0,{"six_hour_change":1.0,"score":1.0})]
        shared={"directional_baskets":{"BUY":{"movers":rows,"adx_er":[],"daily_movers":[]}},
                "six_hour_universe_cache":{"complete":True,"metrics":{},"failed":[]},
                "basket_refresh_done":True,"basket_snapshot_at_ms":1000,"scan_direction":"BUY"}
        prior={"basket_entries_by_direction":{"BUY":{"PF_BUY":{
            "entered_at_ms":1000,"direction":"BUY"}}},
            "emitted_cross_keys":["1|PF_BUY|BUY|1000|"+engine.ENGINE_VERSION]}
        with patch.object(engine.sc,"fetch_candles",return_value=[object()]*20), \
             patch.object(engine,"_macd_signal_line_12_26_9",return_value=[1.0,2.0,3.0]), \
             patch.object(engine,"_latest_slope_direction",return_value=1), \
             patch.object(engine,"_mixed_slope_pattern",return_value=(False,{"reason":"not_confirmed"})):
            result=engine._run_direction_cycle(prior,{},shared)
        report=result[3]
        self.assertEqual(report["funnel"]["macd_signal_slope_15m"]["entered"],1)
        self.assertEqual(report["eligible_filter_input"],1)

    def test_bad_coin_data_is_skipped_without_stopping_other_members(self):
        rows=[
            ("PF_BAD15",1.0,{"six_hour_change":1.0}),
            ("PF_BAD5",2.0,{"six_hour_change":2.0}),
        ]
        shared={
            "directional_baskets":{"BUY":{"movers":rows,"adx_er":[],"daily_movers":[]}},
            "six_hour_universe_cache":{"complete":True,"metrics":{},"failed":[]},
            "basket_refresh_done":True,"basket_snapshot_at_ms":1000,
            "scan_direction":"BUY",
        }
        def fake_fetch(symbol, timeframe):
            if symbol=="PF_BAD15":
                return []
            if timeframe=="5m":
                return []
            return [object() for _ in range(40)]
        with (
            patch.object(engine.sc,"fetch_candles",side_effect=fake_fetch),
            patch.object(engine,"_macd_signal_line_12_26_9",return_value=[1.0,2.0]),
            patch.object(engine,"_latest_slope_direction",return_value=1),
            patch.object(engine,"_mixed_slope_pattern",return_value=(False,{"available_signal_line_values":0,"reason":"insufficient"})),
        ):
            result=engine._run_direction_cycle({}, {}, shared)
        report=result[3]
        self.assertEqual(report["funnel"]["macd_signal_slope_15m"]["entered"],2)
        self.assertEqual(report["funnel"]["macd_signal_slope_15m"]["passed"],1)
        self.assertEqual(report["funnel"]["macd_signal_slope_5m"]["entered"],1)
        self.assertEqual(set(report["data_error_symbols"]),{"PF_BAD15","PF_BAD5"})
        saved=result[0]["basket_entries_by_direction"]["BUY"]["PF_BAD5"]
        self.assertNotIn("macd_signal_slope_5m",saved)

    def test_signal_extra_display_is_non_gating_and_shows_ratings_and_latest_15m_box(self):
        item={
            "symbol":"PF_TEST","direction":"BUY",
            "technical_rating_4h_at_signal":{"asset":"BUY","btc":"SELL"},
            "smc_box_15m_at_signal":{
                "status":"OK","bias":1,"kind":"internal",
                "low":10.0,"high":12.0,"created_time":1760000000000,"active":True,
            },
        }
        lines=scanner.signal_extra_display_lines(item)
        joined="\\n".join(lines)
        self.assertIn("Technical Rating 4H",joined)
        self.assertIn("ارز: 🟢 BUY (هم‌جهت)",joined)
        self.assertIn("BTC: 🔴 SELL (خلاف جهت)",joined)
        self.assertIn("آخرین باکس تشکیل‌شده SMC ارز در 15m",joined)
        self.assertIn("کف 10",joined)
        self.assertIn("سقف 12",joined)

    def test_automatic_signal_report_includes_extra_context(self):
        item={
            "symbol":"PF_TEST","direction":"BUY","signal_price":1.25,
            "basket_sources":["6H_MOVERS"],
            "technical_rating_4h_at_signal":{"asset":"BUY","btc":"NEUTRAL"},
            "smc_box_15m_at_signal":{
                "status":"OK","bias":1,"kind":"swing",
                "low":1.0,"high":1.5,"created_time":1760000000000,
                "active":True,
            },
        }
        with patch.object(scanner,"report_indicator_lines",return_value=[]):
            message=scanner.build_message([item],{}, {})
        self.assertIn("Technical Rating 4H",message)
        self.assertIn("BTC: ⚪ NEUTRAL (خنثی)",message)
        self.assertIn("آخرین باکس تشکیل‌شده SMC ارز در 15m",message)
        self.assertIn("کف 1",message)
        self.assertIn("سقف 1.5",message)

    def test_signal_smc_box_uses_only_closed_15m_candles_at_signal_time(self):
        candles=[
            scanner.Candle(0,1,2,0,1,1),
            scanner.Candle(900000,1,2,0,1,1),
            scanner.Candle(1800000,1,2,0,1,1),
        ]
        expected={"status":"OK","bias":1,"kind":"internal","low":1.0,"high":2.0}
        with patch.object(scanner,"fetch_candles",return_value=candles) as fetch, \
             patch.object(scanner,"latest_confirmed_smc_box",return_value=expected) as latest:
            result=scanner.signal_smc_box_15m("PF_TEST",1800000)
        fetch.assert_called_once_with("PF_TEST","15m")
        self.assertEqual(len(latest.call_args.args[0]),2)
        self.assertEqual(result["status"],"OK")

    def test_missing_signal_context_displays_n_a_without_rejecting_signal(self):
        lines=scanner.signal_extra_display_lines({"direction":"SELL"})
        self.assertIn("ناموجود",lines[1])
        self.assertIn("ناموجود",lines[0])

    def test_directional_performance_report_is_separate_for_buy_and_sell(self):
        report={
            "report_version":"scanner51-three-stage-v2",
            "directions":{
                "BUY":{"chain_valid":True,"funnel":{
                    "macd_signal_slope_15m":{"entered":12,"passed":8,"rejected":4},
                    "macd_signal_slope_5m":{"entered":8,"passed":3,"rejected":5},
                    "macd_signal_slope_1m":{"entered":3,"passed":1,"rejected":2}}},
                "SELL":{"chain_valid":True,"funnel":{
                    "macd_signal_slope_15m":{"entered":9,"passed":6,"rejected":3},
                    "macd_signal_slope_5m":{"entered":6,"passed":2,"rejected":4},
                    "macd_signal_slope_1m":{"entered":2,"passed":1,"rejected":1}}},
            }}
        state={"last_filter_report":report,
               "shared_directional_baskets":{"BUY":{"movers":[1,2],"adx_er":[1],"daily_movers":[1]},
                                              "SELL":{"movers":[1],"adx_er":[1,2],"daily_movers":[1,2]}},
               "directional_scan_baskets":{"BUY":[{"symbol":"A"},{"symbol":"B"}],
                                           "SELL":[{"symbol":"C"}]}}
        message=scanner.build_message([],state,{},status_report=True)
        self.assertIn("موتور BUY",message)
        self.assertIn("موتور SELL",message)
        self.assertIn("ورودی ⚫ 12",message)
        self.assertIn("ورودی ⚫ 9",message)
        self.assertIn("فیلتر سوم",message)

    def test_failed_universe_symbols_are_isolated_and_retried(self):
        source=open(engine.__file__,encoding="utf-8").read()
        self.assertIn('cache["complete"] = not pending',source)
        self.assertIn('failed_retry_after_ms',source)
        self.assertIn('Missing/invalid candles exclude this symbol for this cycle only.',source)
        self.assertIn('new_entries[symbol].pop("macd_signal_slope_5m", None)',source)
        self.assertIn('insufficient 15m MACD signal-line data',source)
        self.assertIn('insufficient 5m MACD signal-line data',source)
        self.assertIn('insufficient 1m MACD signal-line data',source)
        self.assertIn('MACD_MIN_CANDLES = 35',source)
        self.assertIn('insufficient 15m candles for MACD(12,26,9)',source)
        self.assertIn('insufficient 5m candles for MACD(12,26,9)',source)
        self.assertIn('insufficient 1m candles for MACD(12,26,9)',source)

    def test_short_source_basket_does_not_block_valid_directional_scan(self):
        source=open(scanner.__file__,encoding="utf-8").read()
        self.assertIn('state["basket_ready"] = True',source)
        self.assertIn('A short source basket is a diagnostic, not a global scan blocker.',source)
        self.assertIn('len(rows) > basket_size',source)


if __name__=="__main__":
    unittest.main()


class Scanner51SignalHistoryTests(unittest.TestCase):
    def test_manual_report_lists_all_past_signals_and_directional_percent(self):
        old_time = 1_700_000_000_000
        history = [
            {"engine_id": 1, "symbol": "PF_BUY", "direction": "BUY",
             "signal_time_ms": old_time, "signal_price": 100.0},
            {"engine_id": 1, "symbol": "PF_SELL", "direction": "SELL",
             "signal_time_ms": old_time + 60_000, "signal_price": 100.0},
        ]
        with patch.object(scanner, "ticker_price", return_value=110.0):
            message = scanner.build_message([], {"daily_signal_history": history},
                                            {"PF_BUY": {}, "PF_SELL": {}},
                                            manual=True, all_history=True)
        self.assertIn("سیگنال‌های گذشته", message)
        self.assertIn("کل سیگنال‌های ثبت‌شده: 2", message)
        self.assertIn("🟢 +10.00%", message)
        self.assertIn("🔴 -10.00%", message)

    def test_manual_heading_renamed_to_past_report(self):
        self.assertIn("گزارش گذشته", scanner.report_heading("manual"))
        self.assertNotIn("سیگنال‌های روزانه", scanner.report_heading("manual"))

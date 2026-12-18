from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nexus.market_data import KrakenPublicClient
from nexus.fatigue_guard import evaluate_hourly_fatigue

SYMBOLS = [
    "PF_ETHUSD","PF_SOLUSD","PF_HYPEUSD","PF_ZECUSD","PF_XRPUSD",
    "PF_NEARUSD","PF_ADAUSD","PF_TAOUSD","PF_LTCUSD","PF_XMRUSD",
    "PF_ENAUSD","PF_RIVERUSD","PF_STRKUSD","PF_DOTUSD","PF_SUIUSD",
    "PF_PEPEUSD","PF_LINKUSD","PF_AAVEUSD","PF_NOTUSD","PF_XAUTUSD",
    "PF_PUMPUSD","PF_ALGOUSD","PF_TRUMPUSD","PF_ICPUSD","PF_QNTUSD",
    "PF_INJUSD","PF_FARTCOINUSD","PF_ARBUSD","PF_UNIUSD","PF_AVAXUSD",
    "PF_XLMUSD","PF_FILUSD","PF_FETUSD","PF_WLDUSD","PF_WIFUSD",
    "PF_PENGUUSD","PF_TRXUSD","PF_APTUSD","PF_DASHUSD","PF_ONDOUSD",
    "PF_BCHUSD","PF_ZROUSD","PF_CRVUSD","PF_SEIUSD","PF_NIGHTUSD",
    "PF_ETCUSD","PF_LDOUSD","PF_OPUSD","PF_RAYUSD","PF_PONSUSD",
]

def normalize(raw):
    rows = []
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    for c in raw:
        try:
            t = int(float(c.get("time", 0)))
            if t < 10_000_000_000:
                t *= 1000
            if t + 3_600_000 > now_ms:
                continue
            row = {"time": t}
            for k in ("open","high","low","close","volume"):
                row[k] = float(c.get(k, 0) or 0)
            if row["high"] < max(row["open"],row["close"],row["low"]):
                continue
            if row["low"] > min(row["open"],row["close"],row["high"]):
                continue
            rows.append(row)
        except (TypeError,ValueError):
            continue
    unique = {x["time"]:x for x in rows}
    return [unique[k] for k in sorted(unique)]

def ema_last(values, n=20):
    if len(values) < n:
        return None
    a = 2/(n+1)
    v = sum(values[:n])/n
    out = [v]
    for x in values[n:]:
        v = a*x+(1-a)*v
        out.append(v)
    return out[-1]

def main():
    lookback = int(os.getenv("FATIGUE_REPLAY_LOOKBACK_HOURS","96"))
    eval_hours = int(os.getenv("FATIGUE_REPLAY_EVAL_HOURS","24"))
    client = KrakenPublicClient(timeout=25, workers=6)
    candles, failures = client.get_many_1h(SYMBOLS, lookback_hours=lookback)
    now_ms = int(datetime.now(timezone.utc).timestamp()*1000)
    eval_after = now_ms - eval_hours*3_600_000
    bars_out, coin_out = [], []
    for symbol in SYMBOLS:
        rows = normalize(candles.get(symbol, []))
        if len(rows) < 60:
            coin_out.append({"symbol":symbol,"bars":len(rows),"status":"insufficient_history"})
            continue
        first_block = None
        blocked_count = 0
        bullish_bars = 0
        for i in range(55, len(rows)):
            bar = rows[i]
            if bar["time"] < eval_after:
                continue
            hist = rows[:i+1]
            closes = [x["close"] for x in hist]
            e20 = ema_last(closes,20)
            e20_prev = ema_last(closes[:-1],20)
            # Replay only where a bullish 1H leg is still the operative context.
            bullish_context = (len(closes)>=13 and closes[-1] > closes[-13]
                               and e20 is not None and e20_prev is not None and e20 >= e20_prev)
            if not bullish_context:
                continue
            bullish_bars += 1
            result = evaluate_hourly_fatigue(hist, "bullish")
            if result.get("blocked"):
                blocked_count += 1
                if first_block is None:
                    first_block = (i, result)
            future6 = rows[i+1:min(len(rows),i+7)]
            future12 = rows[i+1:min(len(rows),i+13)]
            atr = result.get("atr14") or 0
            def metrics(future):
                if not future or atr <= 0:
                    return {}
                peak = max(x["high"] for x in future)
                trough = min(x["low"] for x in future)
                return {
                    "future_peak_up_atr": round((peak-bar["close"])/atr,3),
                    "future_drawdown_from_peak_atr": round((peak-trough)/atr,3),
                    "future_close_return_atr": round((future[-1]["close"]-bar["close"])/atr,3),
                }
            item = {
                "symbol":symbol,
                "time_utc":datetime.fromtimestamp(bar["time"]/1000,timezone.utc).isoformat(),
                "close":bar["close"],"bullish_context":True,
                "score":result.get("score"),"status":result.get("status"),
                "blocked":bool(result.get("blocked")),
                "reversal_confirmed":bool(result.get("reversal_confirmed")),
                "rsi14":result.get("rsi14"),
                "extension_atr":result.get("extension_atr_diagnostic_only"),
                "components":json.dumps(result.get("components",{}),sort_keys=True),
                **{f"next6_{k}":v for k,v in metrics(future6).items()},
                **{f"next12_{k}":v for k,v in metrics(future12).items()},
            }
            bars_out.append(item)
        if first_block:
            i, result = first_block
            bar=rows[i]
            future=rows[i+1:min(len(rows),i+13)]
            atr=result.get("atr14") or 0
            peak=max((x["high"] for x in future),default=bar["close"])
            trough=min((x["low"] for x in future),default=bar["close"])
            coin_out.append({
                "symbol":symbol,"bars":len(rows),"bullish_context_bars":bullish_bars,
                "blocked_bars":blocked_count,
                "first_block_utc":datetime.fromtimestamp(bar["time"]/1000,timezone.utc).isoformat(),
                "first_block_score":result.get("score"),
                "first_block_status":result.get("status"),
                "first_block_reversal":result.get("reversal_confirmed"),
                "first_block_components":result.get("components"),
                "next12_peak_up_atr":round((peak-bar["close"])/atr,3) if atr else None,
                "next12_peak_to_trough_atr":round((peak-trough)/atr,3) if atr else None,
            })
        else:
            coin_out.append({"symbol":symbol,"bars":len(rows),"bullish_context_bars":bullish_bars,
                             "blocked_bars":0,"first_block_utc":None,"first_block_score":None})
    out=Path("artifacts/hourly-fatigue-replay")
    out.mkdir(parents=True,exist_ok=True)
    raw_out = [{"symbol": symbol, **row} for symbol in SYMBOLS for row in normalize(candles.get(symbol, []))]\n    for name, rows in (("raw_ohlcv.csv",raw_out),("coin_summary.csv",coin_out),("bar_replay.csv",bars_out)):
        if rows:
            with (out/name).open("w",newline="",encoding="utf-8") as f:
                w=csv.DictWriter(f,fieldnames=list(rows[0].keys()))
                w.writeheader(); w.writerows(rows)
    blocked=[x for x in coin_out if x.get("first_block_utc")]
    timely=[x for x in blocked if (x.get("next12_peak_up_atr") or 0)<=0.75
            and (x.get("next12_peak_to_trough_atr") or 0)>=1.0]
    summary={
        "study":"NEXUS 1H directional fatigue guard causal replay",
        "generated_at_utc":datetime.now(timezone.utc).isoformat(),
        "symbols_requested":len(SYMBOLS),"symbols_fetched":len(candles),
        "fetch_failures":failures,"lookback_hours":lookback,
        "evaluation_window_hours":eval_hours,
        "closed_hourly_bars_evaluated":len(bars_out),
        "coins_with_bullish_context":sum(1 for x in coin_out if x.get("bullish_context_bars",0)>0),
        "coins_blocked_at_least_once":len(blocked),
        "coins_with_first_block_near_local_exhaustion_proxy":len(timely),
        "timing_proxy_definition":"First block during rising 1H context; next 12h peak extension <=0.75 ATR and peak-to-trough range >=1 ATR. This is a timing diagnostic, not proof of optimality.",
        "fatigue_method":"directional_convergent_exhaustion_v2_closed_1h",
        "thresholds":{"convergent_block_score":55,"minimum_independent_evidence_groups":2,"confirmed_reversal":"independent block","ema_extension":"diagnostic only"},
        "coin_summary":coin_out,
        "raw_ohlcv_export":"raw_ohlcv.csv contains the same fixed-universe historical OHLCV used for reproducible offline threshold tuning.",\n        "limitations":[
            "Only the fixed 50-symbol comparison universe is tested, not every Kraken contract.",
            "Bullish context proxy is positive 12h close change with non-falling EMA20; this approximates the live 1H direction gate.",
            "The score is replayed causally on each closed candle using only candles available at that time.",
            "Future 12h prices are used only to grade timing after the decision, never to calculate the fatigue score.",
            "This tests the fatigue guard alone; it does not reconstruct every other Engine 2 eligibility gate or guarantee top-20 membership."
        ]
    }
    (out/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in summary.items() if k!="coin_summary"},indent=2))
    print("FIRST BLOCKS")
    for x in blocked:
        print(json.dumps(x,ensure_ascii=False))

if __name__=="__main__":
    main()

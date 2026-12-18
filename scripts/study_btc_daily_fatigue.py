from __future__ import annotations
import csv, json, statistics
from datetime import datetime, timezone
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from nexus.market_data import KrakenPublicClient
from nexus.fatigue_guard import evaluate_hourly_fatigue
from nexus.btc_regime import _classify_timeframe

SYMBOLS = [
"PF_ETHUSD","PF_SOLUSD","PF_HYPEUSD","PF_ZECUSD","PF_XRPUSD","PF_NEARUSD","PF_ADAUSD","PF_TAOUSD","PF_LTCUSD","PF_XMRUSD",
"PF_ENAUSD","PF_RIVERUSD","PF_STRKUSD","PF_DOTUSD","PF_SUIUSD","PF_PEPEUSD","PF_LINKUSD","PF_AAVEUSD","PF_NOTUSD","PF_XAUTUSD",
"PF_PUMPUSD","PF_ALGOUSD","PF_TRUMPUSD","PF_ICPUSD","PF_QNTUSD","PF_INJUSD","PF_FARTCOINUSD","PF_ARBUSD","PF_UNIUSD","PF_AVAXUSD",
"PF_XLMUSD","PF_FILUSD","PF_FETUSD","PF_WLDUSD","PF_WIFUSD","PF_PENGUUSD","PF_TRXUSD","PF_APTUSD","PF_DASHUSD","PF_ONDOUSD",
"PF_BCHUSD","PF_ZROUSD","PF_CRVUSD","PF_SEIUSD","PF_NIGHTUSD","PF_ETCUSD","PF_LDOUSD","PF_OPUSD","PF_RAYUSD","PF_PONSUSD"]
HOUR=3600000; DAY=24*HOUR

def normalize(raw, interval):
    now=int(datetime.now(timezone.utc).timestamp()*1000); rows=[]
    for c in raw:
        try:
            t=int(float(c.get("time",0))); t=t*1000 if t<10_000_000_000 else t
            if t+interval>now: continue
            x={"time":t}
            for k in ("open","high","low","close","volume"): x[k]=float(c.get(k,0) or 0)
            if x["high"]<max(x["open"],x["close"],x["low"]) or x["low"]>min(x["open"],x["close"],x["high"]): continue
            rows.append(x)
        except (TypeError,ValueError): pass
    return [dict({ "time":t },**{k:v for k,v in x.items() if k!="time"}) for t,x in sorted({x["time"]:x for x in rows}.items())]

def main():
    client=KrakenPublicClient(timeout=25,workers=8)
    # 35 days of 1H and 300 days of 1D so the production regime classifier has its full EMA200 warm-up.
    hourly, hf=client.get_many_1h(["PF_XBTUSD"],lookback_hours=24*35)
    daily, df=client.get_many_1d(["PF_XBTUSD"],lookback_days=300)
    assets, af=client.get_many_1h(SYMBOLS,lookback_hours=24*35)
    btc1=normalize(hourly.get("PF_XBTUSD",[]),HOUR)
    btcD=normalize(daily.get("PF_XBTUSD",[]),DAY)
    asset_rows={s:normalize(assets.get(s,[]),HOUR) for s in SYMBOLS}
    if len(btc1)<250 or len(btcD)<220: raise RuntimeError(f"BTC history insufficient: 1h={len(btc1)} 1d={len(btcD)}")
    eval_after=int(datetime.now(timezone.utc).timestamp()*1000)-24*27*HOUR
    daily_cache={}
    btc_hour_state={}
    for i,b in enumerate(btc1):
        if b["time"]<eval_after or i<220: continue
        state=_classify_timeframe(btc1[:i+1])
        btc_hour_state[b["time"]]=state.get("direction","unknown")
    daily_by_close=[(x["time"]+DAY,i) for i,x in enumerate(btcD)]
    aligned_rows=[]; btc_daily_events=[]
    for close_time,i in daily_by_close:
        if close_time<eval_after-2*DAY or i<220: continue
        hist=btcD[:i+1]
        trend=_classify_timeframe(hist)
        direction=trend.get("direction","unknown")
        fatigue=evaluate_hourly_fatigue(hist,direction)
        daily_cache[close_time]={"direction":direction,"fatigue":fatigue,"trend":trend}
        if fatigue.get("blocked"):
            btc_daily_events.append({"daily_close_utc":datetime.fromtimestamp(close_time/1000,timezone.utc).isoformat(),"daily_direction":direction,"score":fatigue.get("score"),"groups":fatigue.get("evidence_groups"),"reversal":fatigue.get("reversal_confirmed")})
    # For every closed 1H timestamp, pair BTC's current 1H regime with the latest completed BTC daily fatigue state.
    daily_closes=sorted(daily_cache)
    for t,bdir in btc_hour_state.items():
        eligible=[x for x in daily_closes if x<=t]
        if not eligible: continue
        dc=max(eligible); dstate=daily_cache[dc]
        ddir=dstate["direction"]; dfat=dstate["fatigue"]
        # daily fatigue is only relevant when the daily trend direction agrees with the active 1H BTC direction.
        global_block=bool(bdir in ("bullish","bearish") and ddir==bdir and dfat.get("blocked"))
        aligned=[]
        for sym,rows in asset_rows.items():
            idx=next((j for j,x in enumerate(rows) if x["time"]==t),None)
            if idx is None or idx<220: continue
            hist=rows[:idx+1]
            ar=_classify_timeframe(hist)
            adir=ar.get("direction","unknown")
            if adir!=bdir or bdir not in ("bullish","bearish"): continue
            afat=evaluate_hourly_fatigue(hist,bdir)
            future=rows[idx+1:idx+13]
            if len(future)<6: continue
            atr=afat.get("atr14") or 0
            peak=max(x["high"] for x in future); trough=min(x["low"] for x in future)
            if atr<=0: continue
            if bdir=="bullish":
                ext=(peak-rows[idx]["close"])/atr; adverse=(rows[idx]["close"]-trough)/atr
            else:
                ext=(rows[idx]["close"]-trough)/atr; adverse=(peak-rows[idx]["close"])/atr
            aligned.append({"symbol":sym,"asset_fatigue":bool(afat.get("blocked")),"asset_score":afat.get("score"),"next12_favorable_atr":round(ext,3),"next12_adverse_atr":round(adverse,3)})
        if not aligned: continue
        n=len(aligned); nfat=sum(x["asset_fatigue"] for x in aligned)
        aligned_rows.append({"time_utc":datetime.fromtimestamp(t/1000,timezone.utc).isoformat(),"btc_1h_direction":bdir,"btc_1d_direction":ddir,"btc_1d_fatigue":bool(dfat.get("blocked")),"btc_1d_fatigue_score":dfat.get("score"),"btc_global_gate":global_block,"aligned_assets":n,"aligned_asset_fatigue_count":nfat,"aligned_asset_fatigue_rate":round(nfat/n,4),"median_next12_favorable_atr":round(statistics.median(x["next12_favorable_atr"] for x in aligned),3),"median_next12_adverse_atr":round(statistics.median(x["next12_adverse_atr"] for x in aligned),3),"assets":aligned})
    active=[x for x in aligned_rows if x["btc_1h_direction"] in ("bullish","bearish")]
    gated=[x for x in active if x["btc_global_gate"]]
    open_rows=[x for x in active if not x["btc_global_gate"]]
    def med(rows,key): return round(statistics.median([x[key] for x in rows]),3) if rows else None
    summary={
      "study":"BTC daily fatigue global gate vs per-coin aligned 1H fatigue",
      "generated_at_utc":datetime.now(timezone.utc).isoformat(),"universe":len(SYMBOLS),
      "btc_1h_bars":len(btc1),"btc_1d_bars":len(btcD),"evaluation_days":27,
      "hourly_market_observations":len(active),"btc_daily_fatigue_gate_observations":len(gated),
      "btc_daily_gate_rate":round(len(gated)/len(active),4) if active else None,
      "median_aligned_coin_fatigue_rate_when_btc_daily_gate_on":med(gated,"aligned_asset_fatigue_rate"),
      "median_aligned_coin_fatigue_rate_when_btc_daily_gate_off":med(open_rows,"aligned_asset_fatigue_rate"),
      "median_next12_favorable_atr_when_gate_on":med(gated,"median_next12_favorable_atr"),
      "median_next12_favorable_atr_when_gate_off":med(open_rows,"median_next12_favorable_atr"),
      "median_next12_adverse_atr_when_gate_on":med(gated,"median_next12_adverse_atr"),
      "median_next12_adverse_atr_when_gate_off":med(open_rows,"median_next12_adverse_atr"),
      "daily_btc_fatigue_events":btc_daily_events,
      "limitations":["The fixed 50-symbol universe is a proxy for the scanner's candidate universe; other Engine 2 filters are not reconstructed.","BTC 1H direction is computed with the production BTC regime classifier on closed candles; BTC 1D fatigue uses the current production fatigue guard on closed daily candles.","Asset fatigue is evaluated directionally on each coin's 1H candles only when its production 1H regime agrees with BTC 1H.","Forward 12h movement grades decisions only; it is not used by either classifier.","The daily gate is hypothetical and has not been installed in Engine 2."]
    }
    out=Path("artifacts/btc-daily-fatigue-study"); out.mkdir(parents=True,exist_ok=True)
    (out/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    with (out/"hourly_panel.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=[k for k in active[0] if k!="assets"]); w.writeheader(); w.writerows([{k:v for k,v in x.items() if k!="assets"} for x in active])
    with (out/"coin_panel.csv").open("w",newline="",encoding="utf-8") as f:
        rows=[{"time_utc":x["time_utc"],"btc_1h_direction":x["btc_1h_direction"],"btc_1d_fatigue":x["btc_1d_fatigue"],**a} for x in active for a in x["assets"]]
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print(json.dumps(summary,indent=2))
if __name__=="__main__": main()

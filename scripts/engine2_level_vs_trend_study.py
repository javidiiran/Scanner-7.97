"""Research-only comparison of current level-gated and trend-only Engine 2 admission."""
from __future__ import annotations
import csv,json,os,sys
from collections import Counter
from datetime import datetime,timezone
from pathlib import Path
from statistics import median
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from nexus.engine2 import _hourly_swing_zone,_e2_atr,_e2_dmi_adx,_e2_efficiency_ratio
from nexus.market_data import KrakenPublicClient
BTC="PF_XBTUSD"
SYMBOLS="""PF_ETHUSD PF_SOLUSD PF_HYPEUSD PF_ZECUSD PF_XRPUSD PF_NEARUSD PF_ADAUSD PF_TAOUSD PF_LTCUSD PF_XMRUSD PF_ENAUSD PF_RIVERUSD PF_STRKUSD PF_DOTUSD PF_SUIUSD PF_PEPEUSD PF_LINKUSD PF_AAVEUSD PF_NOTUSD PF_XAUTUSD PF_PUMPUSD PF_ALGOUSD PF_TRUMPUSD PF_ICPUSD PF_QNTUSD PF_INJUSD PF_FARTCOINUSD PF_ARBUSD PF_UNIUSD PF_AVAXUSD PF_XLMUSD PF_FILUSD PF_FETUSD PF_WLDUSD PF_WIFUSD PF_PENGUUSD PF_TRXUSD PF_APTUSD PF_DASHUSD PF_ONDOUSD PF_BCHUSD PF_ZROUSD PF_CRVUSD PF_SEIUSD PF_NIGHTUSD PF_ETCUSD PF_LDOUSD PF_OPUSD PF_RAYUSD PF_PONSUSD""".split()
OUT=Path(os.getenv("STUDY_OUTPUT_DIR","artifacts/engine2-comparison"));OUT.mkdir(parents=True,exist_ok=True)
def norm(raw,iv):
 out=[]
 for x in raw:
  try:
   t=int(float(x["time"]));t=t if t>=10_000_000_000 else t*1000
   r={"time":t,**{k:float(x[k]) for k in ("open","high","low","close")},"volume":float(x.get("volume") or 0)}
   if r["high"]<max(r["open"],r["close"],r["low"]) or r["low"]>min(r["open"],r["close"],r["high"]):continue
   if t+iv>int(datetime.now(timezone.utc).timestamp()*1000):continue
   out.append(r)
  except (KeyError,TypeError,ValueError):pass
 return [v for _,v in sorted({r["time"]:r for r in out}.items())]
def ema(v,p):
 if len(v)<p:return None
 z=sum(v[:p])/p;a=2/(p+1)
 for x in v[p:]:z=a*x+(1-a)*z
 return z
def direction(rows,asof,iv):
 c=[r for r in rows if r["time"]+iv<=asof]
 if len(c)<55:return None,0.
 v=[r["close"] for r in c];e20,e50=ema(v,20),ema(v,50);atr=_e2_atr(c,14)
 if e20 is None or e50 is None or not atr:return None,0.
 dmi=_e2_dmi_adx(c,14);er=_e2_efficiency_ratio(v,14) or 0.;adx=dmi.get("adx") or 0.
 dr="bullish" if v[-1]>e20 and e20>e50 else "bearish" if v[-1]<e20 and e20<e50 else None
 score=min(1.,adx/40)*30+min(1.,er)*45+min(2.,abs(e20-e50)/atr)*12.5
 return dr,score
def outcome(bars,i,dr,atr):
 out={}
 base=bars[i]["close"]
 for h in (6,12,24):
  f=bars[i+1:i+h+1]
  if len(f)<h:out[f"ret{h}"]=None;continue
  out[f"ret{h}"]=round((f[-1]["close"]/base-1)*(1 if dr=="bullish" else -1)*100,4)
  mfe=max((x["high"]-base if dr=="bullish" else base-x["low"]) for x in f)/atr
  mae=max((base-x["low"] if dr=="bullish" else x["high"]-base) for x in f)/atr
  out[f"mfe{h}_atr"]=round(mfe,3);out[f"mae{h}_atr"]=round(mae,3)
 return out
def main():
 cli=KrakenPublicClient(timeout=25,workers=8);syms=[BTC]+SYMBOLS
 h1raw,h1fail=cli.get_many_1h(syms,240);h4raw,h4fail=cli.get_many_4h(syms,1440);d1raw,d1fail=cli.get_many_1d(syms,90)
 h1={s:norm(h1raw.get(s,[]),3600000) for s in syms};h4={s:norm(h4raw.get(s,[]),14400000) for s in syms};d1={s:norm(d1raw.get(s,[]),86400000) for s in syms}
 if not d1.get(BTC):raise RuntimeError("BTC daily history unavailable")
 observations=[];snapshots=0
 for n,b in enumerate(h1[BTC]):
  if n%6:continue
  asof=b["time"]+3600000;btcdir,_=direction(d1[BTC],asof,86400000)
  if not btcdir:continue
  rows=[]
  for sym in SYMBOLS:
   bars=h1.get(sym,[])
   i=next((j for j in range(len(bars)-1,-1,-1) if bars[j]["time"]+3600000==asof),None)
   if i is None or i+24>=len(bars):continue
   h4dir,h4score=direction(h4.get(sym,[]),asof,14400000)
   if h4dir!=btcdir:continue
   hist=bars[:i+1];atr=_e2_atr(hist,14)
   if not atr or len(hist)<72:continue
   asset={"symbol":sym,"last_price":hist[-1]["close"],"last_closed_price":hist[-1]["close"],"discovery_1h_candles":hist,"timeframes":{"1h":{"status":"ok","atr14":atr}}}
   z=_hourly_swing_zone(asset,btcdir);zoneok=z.get("qualified") is True
   daily_bars=[r for r in d1.get(sym,[]) if r["time"]+86400000<=asof]
   daily_adx_er=0.0;daily_alignment=None
   if len(daily_bars)>=29:
    ddmi=_e2_dmi_adx(daily_bars,14);der=_e2_efficiency_ratio([r["close"] for r in daily_bars],14)
    daily_alignment=(ddmi.get("plus_di") or 0)>(ddmi.get("minus_di") or 0) if btcdir=="bullish" else (ddmi.get("minus_di") or 0)>(ddmi.get("plus_di") or 0)
    daily_adx_er=50*min(1.0,(ddmi.get("adx") or 0)/40)+50*min(1.0,der or 0)*(1.0 if daily_alignment else 0.0)
   shape_ok=z.get("pivot_shape")==("lower_high" if btcdir=="bearish" else "higher_low")
   rows.append({"time_utc":datetime.fromtimestamp(asof/1000,tz=timezone.utc).isoformat(),"symbol":sym,"direction":btcdir,"price":hist[-1]["close"],"daily_adx_er_priority":round(daily_adx_er,3),"daily_di_aligned":daily_alignment,"h4_score":round(h4score,3),"zone_qualified":zoneok,"pivot_shape":z.get("pivot_shape"),"correct_pivot_sequence":shape_ok,"pivot_sequence_latest_price":z.get("pivot_sequence_latest_price"),"pivot_sequence_in_selected_zone":z.get("pivot_sequence_in_selected_zone"),"zone_level":z.get("level"),"zone_low":z.get("zone_low"),"zone_high":z.get("zone_high"),"zone_atr":z.get("atr"),"zone_distance_atr":z.get("distance_atr"),"zone_reason":z.get("reason"),**outcome(bars,i,btcdir,atr)})
  if not rows:continue
  snapshots+=1
  rank_key=lambda x:(x["daily_adx_er_priority"],x["h4_score"])
  for model,chosen in (("current_zone_gate",sorted((x for x in rows if x["zone_qualified"] and x["correct_pivot_sequence"]),key=rank_key,reverse=True)[:20]),("trend_only_no_zone_gate",sorted(rows,key=rank_key,reverse=True)[:20])):
   for rank,x in enumerate(chosen,1):observations.append({"model":model,"rank":rank,**x})
 summary={"study":"50 coin Engine2 current zone gate vs trend-only","generated_at_utc":datetime.now(timezone.utc).isoformat(),"universe_size":len(SYMBOLS),"symbols_requested":len(syms),"h1_fetched":len(h1raw),"h4_fetched":len(h4raw),"daily_fetched":len(d1raw),"fetch_failures":{"1h":h1fail,"4h":h4fail,"1d":d1fail},"lookback":{"1h_hours":240,"4h_hours":1440,"btc_daily_days":90},"btc_daily_and_coin_4h_direction":"closed candle EMA20/EMA50 trend proxy; bullish if close>EMA20>EMA50, bearish if close<EMA20<EMA50","ranking":"daily directionally aligned ADX+ER first, then 4h trend score; production model additionally requires a qualified 1h zone and a lower-high SELL / higher-low BUY pivot sequence whose latest pivot is within the selected zone expanded by 0.20 ATR","pivot_zone_tolerance_atr":0.20,"snapshots":snapshots,"models":{},"limitations":["EMA20/EMA50 is a historical proxy, not the live Engine 1 daily stage classifier or production 4h direction calculation.","Research ranker uses daily directionally aligned ADX+ER first and 4h trend score second; daily OHLCV history and 4h EMA20/EMA50 direction remain historical proxies, not the exact live Engine 1 feed.","Forward returns start at selection-hour close; not Engine 3 fills, slippage, fees or net PnL.","No live Engine 2/3 code changed."]}
 for m in ("current_zone_gate","trend_only_no_zone_gate"):
  a=[x for x in observations if x["model"]==m]
  def avg(k):
   v=[x[k] for x in a if x.get(k) is not None];return round(sum(v)/len(v),4) if v else None
  def med(k):
   v=[x[k] for x in a if x.get(k) is not None];return round(median(v),3) if v else None
  summary["models"][m]={"selected_observations":len(a),"unique_symbols":len(set(x["symbol"] for x in a)),"avg_per_snapshot":round(len(a)/max(1,snapshots),2),"avg_directional_return_pct":{"6h":avg("ret6"),"12h":avg("ret12"),"24h":avg("ret24")},"positive_return_pct":{"6h":round(100*sum(x["ret6"]>0 for x in a if x.get("ret6") is not None)/max(1,sum(x.get("ret6") is not None for x in a)),2),"12h":round(100*sum(x["ret12"]>0 for x in a if x.get("ret12") is not None)/max(1,sum(x.get("ret12") is not None for x in a)),2),"24h":round(100*sum(x["ret24"]>0 for x in a if x.get("ret24") is not None)/max(1,sum(x.get("ret24") is not None for x in a)),2)},"median_mfe_24h_atr":med("mfe24_atr"),"median_mae_24h_atr":med("mae24_atr")}
 (OUT/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
 with (OUT/"observations.csv").open("w",newline="",encoding="utf-8") as f:
  w=csv.DictWriter(f,fieldnames=list(observations[0]) if observations else ["model","time_utc","symbol"]);w.writeheader();w.writerows(observations)
 print(json.dumps(summary,indent=2),flush=True)
if __name__=="__main__":main()

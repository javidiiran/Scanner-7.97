import base64, gzip, json, statistics, unittest
from pathlib import Path

def num(x, default=0.0):
    try: return float(x)
    except (TypeError, ValueError): return default

def candles(asset):
    rows = asset.get("discovery_1h_candles") or []
    return sorted([r for r in rows if all(k in r for k in ("time","open","high","low","close"))], key=lambda r:int(r["time"]))

def atr(rows, i, period=14):
    tr=[]
    for j in range(max(1,i-period+1),i+1):
        a,b=rows[j],rows[j-1]
        tr.append(max(a["high"]-a["low"],abs(a["high"]-b["close"]),abs(a["low"]-b["close"])))
    return sum(tr)/len(tr) if tr else 0

def events(asset):
    rows=candles(asset); out={"bearish":[],"bullish":[]}
    if len(rows)<60:return out
    hi=[]; lo=[]; last={"bearish":-99,"bullish":-99}
    for i in range(20,len(rows)):
        p=i-3
        if p>=3:
            b=rows[p]; left=rows[p-3:p]; right=rows[p+1:p+4]
            if b["high"]>max(x["high"] for x in left) and b["high"]>=max(x["high"] for x in right): hi.append((b["high"],p))
            if b["low"]<min(x["low"] for x in left) and b["low"]<=min(x["low"] for x in right): lo.append((b["low"],p))
        a=atr(rows,i)
        if a<=0:continue
        b,prev=rows[i],rows[i-1]
        hi=[z for z in hi if i-z[1]<=120 and b["close"]<=z[0]+.2*a]
        lo=[z for z in lo if i-z[1]<=120 and b["close"]>=z[0]-.2*a]
        uw=b["high"]-max(b["open"],b["close"]); lw=min(b["open"],b["close"])-b["low"]
        bear= b["close"]<b["open"] and b["close"]<prev["close"] and (uw>=.1*a or b["open"]-b["close"]>=.1*a)
        bull= b["close"]>b["open"] and b["close"]>prev["close"] and (lw>=.1*a or b["close"]-b["open"]>=.1*a)
        if bear and any(b["high"]>=z[0]-.25*a and b["low"]<=z[0]+.25*a and b["close"]<z[0] for z in hi) and i-last["bearish"]>=3:
            out["bearish"].append(i); last["bearish"]=i
        if bull and any(b["low"]<=z[0]+.25*a and b["high"]>=z[0]-.25*a and b["close"]>z[0] for z in lo) and i-last["bullish"]>=3:
            out["bullish"].append(i); last["bullish"]=i
    return out

class BTCAltcoinStructureResearch(unittest.TestCase):
    def test_btc_level_events_as_altcoin_confirmation_window(self):
        w=json.loads(Path("data/engine1_latest.json").read_text())
        d=json.loads(gzip.decompress(base64.b64decode(w["data"])))
        btc=d["btc"]; bc=candles(btc); be=events(btc)
        assets=list((d.get("assets") or {}).values())
        assets=[a for a in assets if a.get("symbol") not in ("PF_XBTUSD","PF_BTCUSD")]
        assets.sort(key=lambda a:num((a.get("derivatives") or {}).get("quote_volume_24h")),reverse=True)
        chosen=assets[:50]
        btimes=[int(x["time"]) for x in bc]
        chosen=[a for a in chosen if len(candles(a))>=120 and int(candles(a)[-1]["time"])==btimes[-1]]
        ae={a["symbol"]:events(a) for a in chosen}
        evs=sorted([("bearish",i) for i in be["bearish"]]+[("bullish",i) for i in be["bullish"]],key=lambda x:x[1])
        paired=[]
        for item in evs:
            if not paired or item[1]-paired[-1][1]>=7:paired.append(item)
        rows=[]
        for direction,i in paired:
            lags=[]
            for e in ae.values():
                future=[j-i for j in e[direction] if i<=j<=i+6]
                if future:lags.append(min(future))
            rows.append((direction,i,lags))
        event_rate=sum(len(x[2]) for x in rows)/(len(rows)*len(chosen)) if rows and chosen else 0
        event_mean=statistics.mean(len(x[2]) for x in rows) if rows else 0
        event_idx=[i for _,i in paired]
        controls=[]
        for direction in ("bearish","bullish"):
            for i in range(24,len(bc)-7,7):
                if all(abs(i-j)>6 for j in event_idx):
                    controls.append((direction,i))
        control_hits=[]
        for direction,i in controls:
            control_hits.append(sum(any(i<=j<=i+6 for j in e[direction]) for e in ae.values()))
        control_rate=sum(control_hits)/(len(control_hits)*len(chosen)) if control_hits and chosen else 0
        per_coin=sorted([(s, sum(any(i<=j<=i+6 for j in e[direction]) for direction,i in paired)) for s,e in ae.items()], key=lambda x:x[1], reverse=True)
        report={
          "generated_at":d.get("generated_at"),"window_hours":len(bc),"universe_assets":len(assets),"selected_liquid_assets":len(chosen),
          "btc_daily_direction":(btc.get("daily_trend") or {}).get("direction"),
          "btc_latest_1h_direction":((btc.get("timeframes") or {}).get("1h") or {}).get("direction"),
          "btc_resistance_rejection_events":len(be["bearish"]),"btc_support_bounce_events":len(be["bullish"]),
          "btc_event_windows":len(rows),"avg_alt_same_direction_confirmations_per_btc_event":round(event_mean,3),
          "event_alt_coin_rate":round(event_rate,4),"control_windows":len(controls),"control_alt_coin_rate":round(control_rate,4),
          "relative_lift":round(event_rate/control_rate,3) if control_rate else None,
          "lag_0":sum(1 for _,_,ls in rows for x in ls if x==0),
          "lag_1_2":sum(1 for _,_,ls in rows for x in ls if 1<=x<=2),
          "lag_3_6":sum(1 for _,_,ls in rows for x in ls if 3<=x<=6),
          "top_coins_by_confirmations":per_coin[:12],
          "method":"causal 3-left/3-right 1h pivots; touch within 0.25 ATR plus directional rejection; BTC event opens 6h window; 50 highest-24h-quote-volume Kraken Futures assets",
          "caveat":"Exploratory one-snapshot study, 239h only; overlapping structure and market-wide shocks can confound results; not out-of-sample validation."
        }
        print("\nBTC_ALTCOIN_STRUCTURE_EVENT_STUDY")
        print(json.dumps(report,ensure_ascii=False))
        self.assertGreaterEqual(len(chosen),30)

if __name__=="__main__":unittest.main()

"""TradingView-style Technical Ratings computed locally from closed Kraken Futures candles.

Each timeframe has 15 moving-average votes and 11 oscillator votes.
MA = sum(votes)/15, OSC = sum(votes)/11, ALL = (MA + OSC)/2.
"""
from __future__ import annotations

from math import sqrt
from typing import Any

def _sma(v: list[float], n: int) -> float | None:
    return sum(v[-n:]) / n if len(v) >= n else None

def _ema_series(v: list[float], n: int) -> list[float | None]:
    if len(v) < n:
        return [None] * len(v)
    out: list[float | None] = [None] * (n - 1)
    cur = sum(v[:n]) / n
    out.append(cur)
    alpha = 2.0 / (n + 1)
    for x in v[n:]:
        cur = alpha * x + (1 - alpha) * cur
        out.append(cur)
    return out

def _rma(v: list[float], n: int) -> list[float | None]:
    if len(v) < n:
        return [None] * len(v)
    out: list[float | None] = [None] * (n - 1)
    cur = sum(v[:n]) / n
    out.append(cur)
    for x in v[n:]:
        cur = (cur * (n - 1) + x) / n
        out.append(cur)
    return out

def _vote(value: float | None, positive: bool = True) -> int:
    if value is None:
        return 0
    return (1 if value > 0 else -1 if value < 0 else 0) * (1 if positive else -1)

def _classify(score: float) -> str:
    if score > 0.5:
        return "STRONG_BUY"
    if score >= 0.1:
        return "BUY"
    if score >= -0.1:
        return "NEUTRAL"
    if score >= -0.5:
        return "SELL"
    return "STRONG_SELL"

def calculate_technical_rating(candles: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate all 26 component votes from at least 220 fully closed OHLCV candles."""
    rows = candles or []
    if len(rows) < 220:
        return {"status": "insufficient_data", "direction": "نامشخص",
                "rating": "UNAVAILABLE", "ma_score": None, "osc_score": None,
                "all_score": None, "ma_votes": 0, "osc_votes": 0,
                "required_candles": 220, "closed_candles": len(rows)}
    close = [float(x["close"]) for x in rows]
    high = [float(x["high"]) for x in rows]
    low = [float(x["low"]) for x in rows]
    volume = [float(x.get("volume") or 0) for x in rows]
    last = close[-1]
    ma: list[int] = []
    # 12 classic SMA/EMA components: periods 10, 20, 30, 50, 100, 200.
    for n in (10, 20, 30, 50, 100, 200):
        for series in (_ema_series(close, n),):
            current = series[-1]
            previous = series[-2] if len(series) > 1 else None
            ma.append(1 if current is not None and previous is not None and last > current and current > previous
                      else -1 if current is not None and previous is not None and last < current and current < previous else 0)
        avg = _sma(close, n)
        prior = sum(close[-n-1:-1]) / n if len(close) >= n + 1 else None
        ma.append(1 if avg is not None and prior is not None and last > avg and avg > prior
                  else -1 if avg is not None and prior is not None and last < avg and avg < prior else 0)
    # Hull MA(9).
    def wma(values: list[float], n: int) -> float | None:
        if len(values) < n: return None
        window = values[-n:]
        denom = n * (n + 1) / 2
        return sum(x * (i + 1) for i, x in enumerate(window)) / denom
    half, full = 4, 9
    diff = [2 * wma(close[:i+1], half) - wma(close[:i+1], full)
            for i in range(len(close)) if i >= full - 1]
    hull = wma([x for x in diff if x is not None], 3)
    prev_diff = [2 * wma(close[:i+1], half) - wma(close[:i+1], full)
                 for i in range(len(close)-1) if i >= full - 1]
    prev_hull = wma([x for x in prev_diff if x is not None], 3)
    ma.append(1 if hull is not None and prev_hull is not None and last > hull and hull > prev_hull
              else -1 if hull is not None and prev_hull is not None and last < hull and hull < prev_hull else 0)
    # VWMA(20).
    v20 = sum(c*v for c, v in zip(close[-20:], volume[-20:])) / sum(volume[-20:]) if sum(volume[-20:]) > 0 else None
    v20_prev = sum(c*v for c, v in zip(close[-21:-1], volume[-21:-1])) / sum(volume[-21:-1]) if sum(volume[-21:-1]) > 0 else None
    ma.append(1 if v20 is not None and v20_prev is not None and last > v20 and v20 > v20_prev
              else -1 if v20 is not None and v20_prev is not None and last < v20 and v20 < v20_prev else 0)
    # Ichimoku: conversion(9), base(26), span B(52), projected cloud compared with price.
    def midpoint(n: int) -> float:
        return (max(high[-n:]) + min(low[-n:])) / 2
    tenkan, kijun, span_b = midpoint(9), midpoint(26), midpoint(52)
    span_a = (tenkan + kijun) / 2
    cloud_top, cloud_bottom = max(span_a, span_b), min(span_a, span_b)
    ma.append(1 if last > cloud_top and tenkan > kijun
              else -1 if last < cloud_bottom and tenkan < kijun else 0)
    # 11 oscillators.
    osc: list[int] = []
    # RSI(14), Wilder smoothing.
    changes = [close[i] - close[i-1] for i in range(1, len(close))]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    ag, al = _rma(gains, 14)[-1], _rma(losses, 14)[-1]
    rsi = 100 if al == 0 and ag else 50 if al == 0 else 100 - 100/(1 + ag/al)
    osc.append(1 if rsi < 30 else -1 if rsi > 70 else 0)
    # Stochastic(14,3).
    hh, ll = max(high[-14:]), min(low[-14:])
    stoch_k = 50 if hh == ll else 100 * (last-ll)/(hh-ll)
    osc.append(1 if stoch_k < 20 else -1 if stoch_k > 80 else 0)
    # CCI(20).
    tp = [(h+l+c)/3 for h,l,c in zip(high,low,close)]
    tp20 = tp[-20:]; mean_tp = sum(tp20)/20
    md = sum(abs(x-mean_tp) for x in tp20)/20
    cci = 0 if md == 0 else (tp[-1]-mean_tp)/(0.015*md)
    osc.append(1 if cci < -100 else -1 if cci > 100 else 0)
    # ADX(14) direction from +DI/-DI, only when ADX confirms trend strength.
    tr=[]; plus=[]; minus=[]
    for i in range(1,len(rows)):
        up=high[i]-high[i-1]; down=low[i-1]-low[i]
        plus.append(up if up>down and up>0 else 0.0)
        minus.append(down if down>up and down>0 else 0.0)
        tr.append(max(high[i]-low[i],abs(high[i]-close[i-1]),abs(low[i]-close[i-1])))
    atr=_rma(tr,14)[-1]; pdi=100*(_rma(plus,14)[-1]/atr) if atr else 0
    mdi=100*(_rma(minus,14)[-1]/atr) if atr else 0
    sm_tr, sm_plus, sm_minus = _rma(tr,14), _rma(plus,14), _rma(minus,14)
    dx=[]
    for t,p,m in zip(sm_tr,sm_plus,sm_minus):
        if t is None or p is None or m is None:
            continue
        pdi_i, mdi_i = (100*p/t if t else 0), (100*m/t if t else 0)
        dx.append(100*abs(pdi_i-mdi_i)/(pdi_i+mdi_i) if pdi_i+mdi_i else 0)
    adx_values=_rma(dx,14); adx=adx_values[-1] if adx_values and adx_values[-1] is not None else 0
    osc.append(1 if adx >= 20 and pdi > mdi else -1 if adx >= 20 and mdi > pdi else 0)
    # Awesome Oscillator(5,34).
    median=[(h+l)/2 for h,l in zip(high,low)]
    ao=_sma(median,5)-_sma(median,34)
    osc.append(_vote(ao))
    # Momentum(10).
    osc.append(_vote(last-close[-11]))
    # MACD(12,26,9).
    fast,slow=_ema_series(close,12),_ema_series(close,26)
    macd=[(a-b) if a is not None and b is not None else None for a,b in zip(fast,slow)]
    valid=[x for x in macd if x is not None]
    sig=_ema_series(valid,9)[-1]
    osc.append(_vote(valid[-1]-sig if sig is not None else None))
    # Stochastic RSI(14).
    rsi_series=[]
    rsi_full=_rma(gains,14); loss_full=_rma(losses,14)
    for g,l in zip(rsi_full,loss_full):
        if g is None or l is None:
            rsi_series.append(None)
        else:
            rsi_series.append(100 if l == 0 and g else 50 if l == 0 else 100-100/(1+g/l))
    valid_rsi=[x for x in rsi_series[-14:] if x is not None]
    srsi=50 if not valid_rsi or max(valid_rsi)==min(valid_rsi) else 100*(valid_rsi[-1]-min(valid_rsi))/(max(valid_rsi)-min(valid_rsi))
    osc.append(1 if srsi < 20 else -1 if srsi > 80 else 0)
    # Williams %R(14).
    wr=-100 if hh==ll else -100*(hh-last)/(hh-ll)
    osc.append(1 if wr < -80 else -1 if wr > -20 else 0)
    # Bull/Bear Power(13): directional balance of bull and bear power.
    ema13=_ema_series(close,13)[-1]
    bull=high[-1]-ema13 if ema13 is not None else 0
    bear=low[-1]-ema13 if ema13 is not None else 0
    osc.append(1 if bull+bear > 0 else -1 if bull+bear < 0 else 0)
    # Ultimate Oscillator(7,14,28).
    bp=[]; tr_u=[]
    for i in range(len(rows)):
        prev=close[i-1] if i else close[i]
        bp.append(close[i]-min(low[i],prev))
        tr_u.append(max(high[i],prev)-min(low[i],prev))
    def avg_ratio(n: int) -> float:
        den=sum(tr_u[-n:])
        return sum(bp[-n:])/den if den else 0.5
    ult=100*(4*avg_ratio(7)+2*avg_ratio(14)+avg_ratio(28))/7
    osc.append(1 if ult < 30 else -1 if ult > 70 else 0)
    ma_score=sum(ma)/15
    osc_score=sum(osc)/11
    all_score=(ma_score+osc_score)/2
    rating=_classify(all_score)
    direction="صعودی" if all_score >= 0.1 else "نزولی" if all_score <= -0.1 else "خنثی"
    return {"status":"ok","direction":direction,"rating":rating,
            "ma_rating":_classify(ma_score),"osc_rating":_classify(osc_score),
            "all_rating":rating,
            "ma_score":round(ma_score,4),"osc_score":round(osc_score,4),
            "all_score":round(all_score,4),"ma_votes":sum(ma),
            "osc_votes":sum(osc),"ma_components":15,"osc_components":11,
            "closed_candles":len(rows),"rsi14":round(rsi,2),
            "adx14":round(adx,2),"updated_at":rows[-1].get("time")}

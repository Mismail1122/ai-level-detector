"""
BTC AI Level Detector v4.38 + Paper Trading Demo
Windows desktop market-analysis & simulated paper-trading tool using public Binance USD-M Futures data.
No real API keys, no account access, no real order execution. Educational / simulation only.
"""
import threading
import winsound
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import os
import csv
from datetime import datetime
import requests
import pandas as pd
import numpy as np
import matplotlib
matplotlib.use("TkAgg")
from matplotlib.figure import Figure
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

API = "https://fapi.binance.com"
DEFAULT_SYMBOL = "BTCUSDT"
ALLOWED_SYMBOLS = ("BTCUSDT", "ETHUSDT", "AVAXUSDT", "XAUUSDT")
TICKER_SYMBOLS = ALLOWED_SYMBOLS

SYMBOL = DEFAULT_SYMBOL
TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"]
REFRESH_MS = 30_000
S = requests.Session()
S.headers.update({"User-Agent": "BTC-AI-Level-Detector/4.38"})

CANDLE_CACHE = {}


def get_json(path, params=None):
    r = S.get(API + path, params=params, timeout=18)
    r.raise_for_status()
    return r.json()


def _fetch_raw_klines(symbol, tf, limit, end_time=None):
    names = ["ot", "open", "high", "low", "close", "volume", "ct", "qv", "trades", "taker_buy", "taker_qv", "ignore"]
    batches = []
    remaining = limit
    cur_end = end_time
    while remaining > 0:
        batch_size = min(1500, remaining)
        params = {"symbol": symbol, "interval": tf, "limit": batch_size}
        if cur_end is not None:
            params["endTime"] = cur_end
        raw = get_json("/fapi/v1/klines", params)
        if not raw:
            break
        batches.append(raw)
        remaining -= len(raw)
        if len(raw) < batch_size:
            break
        cur_end = int(raw[0][0]) - 1
    if not batches:
        return pd.DataFrame(columns=names + ["time"])
    merged = []
    for b in reversed(batches):
        merged.extend(b)
    d = pd.DataFrame(merged, columns=names)
    d = d.drop_duplicates(subset=["ot"]).sort_values("ot").reset_index(drop=True)
    for c in ["open", "high", "low", "close", "volume", "taker_buy", "qv"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d["time"] = pd.to_datetime(d["ot"], unit="ms", utc=True).dt.tz_convert(None)
    return d


def candles(tf, limit=4400, symbol=None):
    symbol = symbol or SYMBOL
    key = (symbol, tf)
    cached = CANDLE_CACHE.get(key)
    if cached is not None and len(cached) >= min(limit, 500):
        recent = _fetch_raw_klines(symbol, tf, limit=120)
        if not recent.empty:
            combined = pd.concat([cached, recent], ignore_index=True)
            combined = combined.drop_duplicates(subset=["ot"], keep="last").sort_values("ot").tail(limit).reset_index(drop=True)
            CANDLE_CACHE[key] = combined
            return combined.copy()
    d = _fetch_raw_klines(symbol, tf, limit=limit)
    if not d.empty:
        CANDLE_CACHE[key] = d.tail(limit).reset_index(drop=True)
    return d.copy()


def market_snapshot(symbol=None):
    symbol = symbol or SYMBOL
    p = get_json("/fapi/v1/ticker/price", {"symbol": symbol})
    prem = get_json("/fapi/v1/premiumIndex", {"symbol": symbol})
    oi = get_json("/fapi/v1/openInterest", {"symbol": symbol})
    return {
        "symbol": symbol,
        "price": float(p["price"]),
        "mark": float(prem["markPrice"]),
        "funding": float(prem.get("lastFundingRate", 0)),
        "oi": float(oi.get("openInterest", 0)),
    }


def indicators(d):
    d = d.copy()
    d["ema20"] = d.close.ewm(span=20, adjust=False).mean()
    d["ema50"] = d.close.ewm(span=50, adjust=False).mean()
    prev = d.close.shift(1)
    tr = pd.concat([d.high - d.low, (d.high - prev).abs(), (d.low - prev).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(14).mean()
    d["atr_pct"] = d["atr"] / d.close
    return d


def confirmed_pivots(d, left=3, right=3):
    highs, lows = [], []
    h, l = d.high.to_numpy(), d.low.to_numpy()
    last_closed = len(d) - 2
    for i in range(left, last_closed - right + 1):
        hw, lw = h[i - left:i + right + 1], l[i - left:i + right + 1]
        if h[i] == hw.max() and np.count_nonzero(hw == h[i]) == 1:
            highs.append({"i": i, "p": float(h[i]), "t": d.time.iloc[i]})
        if l[i] == lw.min() and np.count_nonzero(lw == l[i]) == 1:
            lows.append({"i": i, "p": float(l[i]), "t": d.time.iloc[i]})
    return highs, lows


def merge_price_clusters(items, tolerance):
    groups = []
    for item in sorted(items, key=lambda x: x["p"]):
        if groups and item["p"] - np.median([x["p"] for x in groups[-1]]) <= tolerance:
            groups[-1].append(item)
        else:
            groups.append([item])
    out = []
    for g in groups:
        by_time = sorted(g, key=lambda x: x["i"])
        independent, last_i = [], -10_000
        min_separation = 4
        for item in by_time:
            if item["i"] - last_i >= min_separation:
                independent.append(item)
                last_i = item["i"]
        vals = [x["p"] for x in g]
        out.append({
            "mid": float(np.median(vals)),
            "low": float(min(vals)),
            "high": float(max(vals)),
            "touches": len(independent),
            "pivot_count": len(g),
            "last_i": max(x["i"] for x in g),
            "first_i": min(x["i"] for x in g),
        })
    return out


def _reaction_zone(d, pivot, side, atr):
    i = pivot["i"]
    row = d.iloc[i]
    if side == "Resistance":
        lo, hi = float(max(row.open, row.close)), float(row.high)
    else:
        lo, hi = float(row.low), float(min(row.open, row.close))
    pad = max(atr * 0.035, float(row.close) * 0.00004)
    if hi - lo < atr * 0.10:
        if side == "Resistance":
            lo = max(float(row.low), hi - atr * 0.10)
        else:
            hi = min(float(row.high), lo + atr * 0.10)
    return max(0.0, lo - pad), hi + pad


def _zone_reaction_stats(d, lo, hi, pivot_i, side, atr, live_price=None):
    end = len(d) - 2
    touches, reactions, invalid = 0, [], False
    last_touch = -10_000
    highs, lows = d.high.to_numpy(), d.low.to_numpy()
    closes, opens = d.close.to_numpy(), d.open.to_numpy()
    volumes = d.volume.to_numpy()
    vol_ref = float(np.nanmedian(volumes[max(0, pivot_i - 30):pivot_i + 1])) if len(volumes) else 0.0
    ref_price = float(live_price) if live_price is not None and np.isfinite(live_price) and live_price > 0 else float(closes[end])
    for j in range(pivot_i + 2, end + 1):
        if side == "Resistance":
            hard_break = closes[j] > hi + atr * 0.45 and ref_price > hi + atr * 3.5
            sustained_break = (
                closes[j] > hi + atr * 0.35
                and (j + 1 <= end and closes[j + 1] > hi + atr * 0.30)
                and ref_price > hi + atr * 3.5
            )
            if hard_break or sustained_break:
                invalid = True
                break
        if side == "Support":
            hard_break = closes[j] < lo - atr * 1.25 and ref_price < lo - atr * 4.5
            sustained_break = (
                closes[j] < lo - atr * 0.25
                and (j + 1 <= end and closes[j + 1] < lo - atr * 0.25)
                and ref_price <= hi
            )
            if hard_break or sustained_break:
                invalid = True
                break
        intersects = lows[j] <= hi and highs[j] >= lo
        if not intersects or j - last_touch < 3:
            continue
        last_touch = j
        touches += 1
        future_end = min(end, j + 5)
        if side == "Resistance":
            rejected = closes[j] < lo and (max(highs[j:future_end + 1]) - closes[future_end]) >= atr * 0.45
            wick = max(0.0, highs[j] - max(opens[j], closes[j]))
        else:
            rejected = closes[j] > hi and (closes[future_end] - min(lows[j:future_end + 1])) >= atr * 0.45
            wick = max(0.0, min(opens[j], closes[j]) - lows[j])
        vol_factor = min(1.5, volumes[j] / vol_ref) if vol_ref > 0 else 1.0
        reactions.append((1.0 if rejected else 0.0) + min(1.0, wick / max(atr, 1e-9)) * 0.35 + min(0.5, vol_factor * 0.20))
    return touches, reactions, invalid


def _cluster_zone_candidates(candidates, tolerance):
    out = []
    for side in ("Support", "Resistance"):
        items = sorted([z for z in candidates if z["kind"] == side], key=lambda z: z["mid"])
        groups = []
        for z in items:
            if groups and z["low"] <= groups[-1]["high"] + tolerance:
                g = groups[-1]
                if z["mid"] - g["mid"] <= tolerance * 1.8:
                    g["members"].append(z)
                    g["low"] = min(g["low"], z["low"])
                    g["high"] = max(g["high"], z["high"])
                    g["mid"] = float(np.median([m["mid"] for m in g["members"]]))
                    continue
            groups.append({"kind": side, "low": z["low"], "high": z["high"], "mid": z["mid"], "members": [z]})
        for g in groups:
            ms = g["members"]
            touches = sum(m["touches"] for m in ms)
            reactions = sum(m["reaction_score"] for m in ms)
            recency = max(m["recency"] for m in ms)
            prominence = max(m["prominence"] for m in ms)
            score = min(100, int(22 + min(len(ms), 4) * 7 + min(touches, 5) * 6 +
                              min(reactions, 5) * 5 + recency * 12 + prominence * 8))
            g.update({
                "touches": touches,
                "pivot_count": len(ms),
                "reaction_score": round(reactions, 1),
                "age": min(m["age"] for m in ms),
                "recency": recency,
                "strength": score,
                "grade": "MAJOR" if score >= 82 else ("STRONG" if score >= 65 else "NORMAL"),
                "atr": float(np.median([m["atr"] for m in ms])),
                "tf_source_width": g["high"] - g["low"],
                "last_i": max(m["last_i"] for m in ms),
            })
            out.append(g)
    return out


def analyze(d, live_price, tf="15m"):
    d = indicators(d)
    if len(d) < 12:
        return {
            "df": d, "price": live_price, "atr": live_price * 0.001, "ema20": live_price, "ema50": live_price,
            "bias": "NEUTRAL / MIXED", "structure": "Insufficient data", "choch": False, "bull_bos": False,
            "bear_bos": False, "sweep_high": False, "sweep_low": False,
            "zones": [], "supports": [], "resistances": [], "bsl": [], "ssl": [], "supply": None, "demand": None,
            "last_high": np.nan, "last_low": np.nan, "closed": live_price,
        }
    closed, prev_closed = d.iloc[-2], d.iloc[-3]
    atr = float(closed.atr) if pd.notna(closed.atr) else float((d.high - d.low).tail(14).mean())
    atr = max(atr, live_price * 0.0005)
    highs, lows = confirmed_pivots(d, left=3, right=3)
    fresh_highs, fresh_lows = confirmed_pivots(d, left=2, right=2)
    fresh_cut = max(0, len(d) - 80)

    def _merge_pivots(base_pivs, fresh_pivs):
        merged_map = {p["i"]: dict(p, fresh=False) for p in base_pivs}
        for fp in fresh_pivs:
            if fp["i"] >= fresh_cut and fp["i"] not in merged_map:
                merged_map[fp["i"]] = dict(fp, fresh=True)
        return [merged_map[k] for k in sorted(merged_map.keys())]

    highs = _merge_pivots(highs, fresh_highs)
    lows = _merge_pivots(lows, fresh_lows)

    if tf == "1m":
        lookback_bars, support_age_cap = 360, 240
    elif tf == "5m":
        lookback_bars, support_age_cap = 340, 240
    elif tf == "15m":
        lookback_bars, support_age_cap = 320, 240
    elif tf == "1h":
        lookback_bars, support_age_cap = 600, 420
    elif tf == "4h":
        lookback_bars, support_age_cap = 720, 600
    else:
        lookback_bars, support_age_cap = 400, 365

    recent_cut = max(0, len(d) - lookback_bars)
    res_pivots = [(p, "Resistance") for p in highs if p["i"] >= recent_cut][-140:]
    sup_pivots = [(p, "Support") for p in lows if p["i"] >= recent_cut][-140:]
    pivots = sorted(res_pivots + sup_pivots, key=lambda x: x[0]["i"])
    candidates = []
    for p, side in pivots[-280:]:
        pivot_atr = float(d.atr.iloc[p["i"]]) if pd.notna(d.atr.iloc[p["i"]]) else atr
        pivot_atr = max(pivot_atr, float(d.close.iloc[p["i"]]) * 0.00035)
        lo, hi = _reaction_zone(d, p, side, pivot_atr)
        touches, reactions, invalid = _zone_reaction_stats(d, lo, hi, p["i"], side, pivot_atr, live_price=live_price)
        if invalid:
            continue
        age = max(0, (len(d) - 2) - p["i"])
        if side == "Support" and age > support_age_cap:
            continue
        recency = max(0.10, 1.0 - age / max(lookback_bars, 1))
        a = max(0, p["i"] - 8)
        b = min(len(d) - 1, p["i"] + 9)
        if side == "Resistance":
            local_base = float(np.nanmin(d.low.iloc[a:b + 1]))
            prominence = min(1.0, max(0.0, (p["p"] - local_base) / (atr * 2.5)))
        else:
            local_top = float(np.nanmax(d.high.iloc[a:b + 1]))
            prominence = min(1.0, max(0.0, (local_top - p["p"]) / (atr * 2.5)))
        if touches == 0 and age > 90 and prominence < 0.40:
            continue
        candidates.append({
            "kind": side, "low": lo, "high": hi, "mid": (lo + hi) / 2,
            "touches": touches, "reaction_score": sum(reactions), "age": age,
            "recency": recency, "prominence": prominence, "last_i": p["i"], "atr": pivot_atr,
        })

    tolerance = max(atr * 0.12, live_price * 0.00012)
    zones = _cluster_zone_candidates(candidates, tolerance)
    support_cap = live_price * 0.025
    resistance_cap = max(atr * 22.0, live_price * 0.07)
    supports_all = sorted(
        [z for z in zones if z["kind"] == "Support" and z["low"] <= live_price + atr * 0.20 and abs(live_price - z["mid"]) <= support_cap],
        key=lambda z: (abs(live_price - z["mid"]), -z["strength"]),
    )[:6]
    resistances_all = sorted(
        [z for z in zones if z["kind"] == "Resistance" and z["high"] >= live_price - atr * 0.20 and abs(z["mid"] - live_price) <= resistance_cap],
        key=lambda z: (abs(live_price - z["mid"]), -z["strength"]),
    )[:6]
    supports = supports_all[:6]
    resistances = resistances_all[:6]
    zones = supports + resistances

    e20, e50, c = float(closed.ema20), float(closed.ema50), float(closed.close)
    if c > e20 > e50:
        bias = "BULLISH"
    elif c < e20 < e50:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL / MIXED"

    last_hi = highs[-1]["p"] if highs else np.nan
    last_lo = lows[-1]["p"] if lows else np.nan
    bull_bos = np.isfinite(last_hi) and float(prev_closed.close) <= last_hi < c
    bear_bos = np.isfinite(last_lo) and float(prev_closed.close) >= last_lo > c
    prior_bias = "BULLISH" if float(prev_closed.close) > float(prev_closed.ema20) > float(prev_closed.ema50) else (
        "BEARISH" if float(prev_closed.close) < float(prev_closed.ema20) < float(prev_closed.ema50) else "MIXED"
    )
    if bull_bos:
        structure = "Bullish BOS"
    elif bear_bos:
        structure = "Bearish BOS"
    elif np.isfinite(last_hi) and c > last_hi:
        structure = "Above last swing high"
    elif np.isfinite(last_lo) and c < last_lo:
        structure = "Below last swing low"
    else:
        structure = "Range / mixed structure"

    choch = (bull_bos and prior_bias == "BEARISH") or (bear_bos and prior_bias == "BULLISH")
    sweep_high = bool(np.isfinite(last_hi) and float(closed.high) > last_hi and c < last_hi)
    sweep_low = bool(np.isfinite(last_lo) and float(closed.low) < last_lo and c > last_lo)

    tol = max(atr * 0.18, live_price * 0.0002)
    hclusters = merge_price_clusters([{"i": x["i"], "p": x["p"]} for x in highs if x["i"] >= recent_cut], tol)
    lclusters = merge_price_clusters([{"i": x["i"], "p": x["p"]} for x in lows if x["i"] >= recent_cut], tol)
    bsl = sorted([z for z in hclusters if z["touches"] >= 2 and (len(d) - 2 - z["last_i"]) <= 160], key=lambda z: (z["touches"], z["last_i"]), reverse=True)[:3]
    ssl = sorted([z for z in lclusters if z["touches"] >= 2 and (len(d) - 2 - z["last_i"]) <= 160], key=lambda z: (z["touches"], z["last_i"]), reverse=True)[:3]

    supply = demand = None
    if highs:
        r = d.iloc[highs[-1]["i"]]
        supply = (float(max(r.open, r.close)), float(r.high))
    if lows:
        r = d.iloc[lows[-1]["i"]]
        demand = (float(r.low), float(min(r.open, r.close)))

    return {
        "df": d, "price": live_price, "atr": atr, "ema20": e20, "ema50": e50,
        "bias": bias, "structure": structure, "choch": choch, "bull_bos": bull_bos,
        "bear_bos": bear_bos, "sweep_high": sweep_high, "sweep_low": sweep_low,
        "zones": zones, "supports": supports, "resistances": resistances,
        "bsl": bsl, "ssl": ssl, "supply": supply, "demand": demand,
        "last_high": last_hi, "last_low": last_lo, "closed": c,
    }


def build_mtf_levels(data, live_price):
    weights = {"1m": 0.5, "5m": 0.75, "15m": 1.0, "1h": 1.5, "4h": 2.0, "1d": 2.5}
    items = []
    for tf, result in data.items():
        for z in result.get("zones", []):
            items.append({
                "tf": tf, "kind": z["kind"], "mid": float(z["mid"]), "low": float(z["low"]),
                "high": float(z["high"]), "touches": int(z["touches"]),
                "strength": int(z["strength"]), "atr": float(z.get("atr", result["atr"])),
                "weight": weights.get(tf, 1.0), "reaction_score": float(z.get("reaction_score", 0)),
            })
    combined = []
    for kind in ("Support", "Resistance"):
        side = sorted([x for x in items if x["kind"] == kind], key=lambda x: x["mid"])
        groups = []
        for x in side:
            tol = max(min(x["atr"], float(np.median([y["atr"] for y in groups[-1]]))) * 0.08, live_price * 0.00008) if groups else 0
            if groups and x["low"] <= max(y["high"] for y in groups[-1]) + tol:
                groups[-1].append(x)
            else:
                groups.append([x])
        for group in groups:
            by_tf = {}
            for x in group:
                old = by_tf.get(x["tf"])
                if old is None or (x["strength"], x["touches"]) > (old["strength"], old["touches"]):
                    by_tf[x["tf"]] = x
            chosen = list(by_tf.values())
            total = sum(x["weight"] for x in chosen)
            mid = sum(x["mid"] * x["weight"] for x in chosen) / max(total, 1e-9)
            lows = [x["low"] for x in chosen]
            highs = [x["high"] for x in chosen]
            raw_lo, raw_hi = min(lows), max(highs)
            atr = float(np.median([x["atr"] for x in chosen]))
            max_width = max(atr * 0.85, live_price * 0.0007)
            if raw_hi - raw_lo > max_width:
                half = max_width / 2
                lo, hi = mid - half, mid + half
            else:
                lo, hi = raw_lo, raw_hi
            tfs = [tf for tf in TIMEFRAMES if tf in by_tf]
            touches = sum(x["touches"] for x in chosen)
            avg_strength = sum(x["strength"] * x["weight"] for x in chosen) / max(total, 1e-9)
            reaction = sum(x["reaction_score"] for x in chosen)
            htf_count = sum(1 for tf in tfs if tf in ("1h", "4h", "1d"))
            score = min(100, int(avg_strength * 0.48 + min(touches, 8) * 3 + min(reaction, 5) * 2 + min(total, 8) * 2))
            grade = "MAJOR" if (len(tfs) >= 2 and htf_count >= 1 and score >= 70) or ("1d" in tfs and score >= 74) else (
                "STRONG" if htf_count >= 1 or score >= 68 else "NORMAL"
            )
            combined.append({
                "kind": kind, "mid": mid, "low": lo, "high": hi, "timeframes": tfs,
                "tf_label": "/".join(tfs), "touches": touches, "score": score, "grade": grade,
                "distance": abs(mid - live_price), "atr": atr, "reaction_score": round(reaction, 1),
                "merged_count": len(chosen),
            })
    return sorted(combined, key=lambda z: (z["distance"], -z["score"]))


def select_chart_levels(levels, live_price, max_each_side=3):
    selected = []
    min_gap = max(live_price * 0.0012, 1e-8)
    for kind in ("Resistance", "Support"):
        side = [z for z in levels if z["kind"] == kind]
        if kind == "Support":
            max_dist = max(float(live_price) * 0.035, 1e-8)
            near_side = [z for z in side if float(z.get("distance", abs(float(z.get("mid", live_price)) - float(live_price)))) <= max_dist]
            if near_side:
                side = near_side
            side.sort(key=lambda z: (z["distance"], -z["score"]))
            max_keep = max_each_side
        else:
            grade_factor = {"MAJOR": 0.78, "STRONG": 0.88, "NORMAL": 1.0}
            side.sort(key=lambda z: (z["distance"] * grade_factor.get(z["grade"], 1.0), -z["score"]))
            max_keep = max_each_side

        kept = []
        for z in side:
            if all(abs(z["mid"] - k["mid"]) >= min_gap for k in kept):
                kept.append(z)
            if len(kept) >= max_keep:
                break
        selected.extend(sorted(kept, key=lambda z: z["mid"]))
    return selected


def trade_plan(a):
    p, atr = a["price"], a["atr"]
    bar = a["df"].iloc[-2]
    if a["bias"] == "BEARISH" and a["resistances"]:
        z = a["resistances"][0]
        lo, hi = z["low"] - 0.12 * atr, z["high"] + 0.12 * atr
        reject = float(bar.high) >= lo and float(bar.close) < float(bar.open) and float(bar.close) < z["mid"]
        if lo <= p <= hi and reject:
            entry = (lo + hi) / 2
            sl = hi + 0.45 * atr
            risk = sl - entry
            return {
                "side": "SHORT", "status": "CONFIRMED REJECTION (rule-based)", "entry": (lo, hi),
                "sl": sl, "tps": [entry - risk, entry - 1.5 * risk, entry - 2 * risk, entry - 3 * risk],
                "rr": "1R / 1.5R / 2R / 3R", "note": "Bearish trend + closed-candle rejection at nearest resistance.",
            }
        return {
            "side": "SHORT WATCH", "status": "WAIT FOR RETEST", "entry": (lo, hi), "sl": None, "tps": [],
            "note": "Wait for price to revisit resistance and print a confirmed bearish rejection.",
        }
    if a["bias"] == "BULLISH" and a["supports"]:
        z = a["supports"][0]
        lo, hi = z["low"] - 0.12 * atr, z["high"] + 0.12 * atr
        reject = float(bar.low) <= hi and float(bar.close) > float(bar.open) and float(bar.close) > z["mid"]
        if lo <= p <= hi and reject:
            entry = (lo + hi) / 2
            sl = lo - 0.45 * atr
            risk = entry - sl
            return {
                "side": "LONG", "status": "CONFIRMED REJECTION (rule-based)", "entry": (lo, hi),
                "sl": sl, "tps": [entry + risk, entry + 1.5 * risk, entry + 2 * risk, entry + 3 * risk],
                "rr": "1R / 1.5R / 2R / 3R", "note": "Bullish trend + closed-candle rejection at nearest support.",
            }
        return {
            "side": "LONG WATCH", "status": "WAIT FOR RETEST", "entry": (lo, hi), "sl": None, "tps": [],
            "note": "Wait for price to revisit support and print a confirmed bullish rejection.",
        }
    return {
        "side": "WAIT", "status": "NO SETUP", "entry": None, "sl": None, "tps": [],
        "note": "Mixed trend or no nearby zone. No forced trade.",
    }

AUTO_TRADE_SYMBOLS = ("BTCUSDT", "ETHUSDT", "AVAXUSDT")
AUTO_TRADE_NOTIONAL_USD = 1000.0
AUTO_TRADE_LEVERAGE = 20


def analyze_symbol_mtf(symbol, tf_limit_map=None):
    tf_limit_map = tf_limit_map or {
        "1m": 600,
        "5m": 600,
        "15m": 800,
        "1h": 1200,
        "4h": 600,
        "1d": 400,
    }
    snap = market_snapshot(symbol)
    live_price = float(snap["price"])
    sym_data = {}
    for tf in TIMEFRAMES:
        lim = tf_limit_map.get(tf, 600)
        sym_data[tf] = analyze(candles(tf, limit=lim, symbol=symbol), live_price, tf=tf)
    return snap, sym_data


def evaluate_15m_auto_signal(sym, sym_data):
    """
    Checks 15m confirmed rejection / confirmation setup for LONG or SHORT.
    Returns dict with side, price, sl, tp, entry_zone, signal_key, detail when confirmed.
    """
    p15 = sym_data.get("15m")
    if not p15 or p15.get("df") is None or len(p15["df"]) < 5:
        return None
    plan = trade_plan(p15)
    side = plan.get("side", "")
    status = plan.get("status", "")
    if side not in ("LONG", "SHORT") or "CONFIRMED" not in status:
        return None

    df15 = p15["df"]
    closed_bar = df15.iloc[-2]
    closed_ot = int(closed_bar["ot"]) if "ot" in df15.columns else len(df15)
    price = float(p15.get("price", 0.0))
    if price <= 0:
        return None

    sl_val = plan.get("sl")
    tps_list = plan.get("tps") or []
    tp1_val = float(tps_list[0]) if len(tps_list) > 0 else None
    sl_float = float(sl_val) if sl_val is not None else None

    qty = AUTO_TRADE_NOTIONAL_USD / price
    signal_key = (sym, side, closed_ot)
    detail = (
        f"15m {side} CONFIRMED @ {nfmt(price)} | Notional ${AUTO_TRADE_NOTIONAL_USD:,.0f} ({AUTO_TRADE_LEVERAGE}x, Qty {qty:.4f})"
        + (f" | SL {nfmt(sl_float)}" if sl_float else "")
        + (f" | TP1 {nfmt(tp1_val)}" if tp1_val else "")
    )
    return {
        "symbol": sym,
        "side": side,
        "order_side": "BUY" if side == "LONG" else "SELL",
        "price": price,
        "qty": qty,
        "leverage": AUTO_TRADE_LEVERAGE,
        "sl": sl_float,
        "tp": tp1_val,
        "closed_ot": closed_ot,
        "signal_key": signal_key,
        "detail": detail,
    }


def backtest_ema(d, fee=0.0005, max_hold=48):
    x = indicators(d).iloc[:-1].copy().reset_index(drop=True)
    trades = []
    i = 55
    while i < len(x) - 2:
        prev, cur = x.iloc[i - 1], x.iloc[i]
        long_sig = prev.ema20 <= prev.ema50 and cur.ema20 > cur.ema50
        short_sig = prev.ema20 >= prev.ema50 and cur.ema20 < cur.ema50
        if not (long_sig or short_sig) or pd.isna(cur.atr):
            i += 1
            continue
        side = 1 if long_sig else -1
        entry = float(x.close.iloc[i + 1])
        atr = float(cur.atr)
        stop = entry - side * 1.2 * atr
        target = entry + side * 2.0 * 1.2 * atr
        exit_price, reason, exit_i = entry, "TIME", min(i + max_hold, len(x) - 1)
        for j in range(i + 1, min(i + max_hold + 1, len(x))):
            row = x.iloc[j]
            if side == 1:
                hit_sl, hit_tp = row.low <= stop, row.high >= target
            else:
                hit_sl, hit_tp = row.high >= stop, row.low <= target
            if hit_sl and hit_tp:
                exit_price, reason, exit_i = stop, "SL (same candle ambiguity)", j
                break
            if hit_sl:
                exit_price, reason, exit_i = stop, "SL", j
                break
            if hit_tp:
                exit_price, reason, exit_i = target, "TP", j
                break
            exit_price, exit_i = float(row.close), j
        gross = side * (exit_price - entry) / entry
        net = gross - 2 * fee
        trades.append({"net": net, "reason": reason, "side": side})
        i = exit_i + 1
    if not trades:
        return {"n": 0, "win": 0.0, "net": 0.0, "avg": 0.0, "pf": 0.0}
    vals = np.array([t["net"] for t in trades])
    wins = vals[vals > 0].sum()
    losses = -vals[vals < 0].sum()
    return {
        "n": len(vals), "win": float((vals > 0).mean() * 100),
        "net": float(vals.sum() * 100), "avg": float(vals.mean() * 100),
        "pf": float(wins / losses) if losses > 0 else float("inf"),
    }


def nfmt(v):
    return f"{v:,.1f}" if v is not None and np.isfinite(v) else "—"


ALERT_LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alerts_log.csv")


def record_alert_entry(symbol, tf, price, alert_type, detail):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    file_exists = os.path.exists(ALERT_LOG_FILE) and os.path.getsize(ALERT_LOG_FILE) > 0
    with open(ALERT_LOG_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(["timestamp", "symbol", "tf", "price", "alert_type", "detail"])
        writer.writerow([now_str, symbol, tf, f"{float(price):.4f}", alert_type, detail])
    return now_str, alert_type, detail


def play_alert_sound():
    try:
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        pass


class PaperTradingEngine:
    """Simulated demo futures account with liquidation, TP/SL editing, averaging/add-buy, and margin top-up."""

    def __init__(self, initial_balance=100_000.0, maint_margin_rate=0.005):
        self.initial_balance = float(initial_balance)
        self.maint_margin_rate = float(maint_margin_rate)
        self.reset(initial_balance)

    def reset(self, initial_balance=None):
        if initial_balance is not None:
            self.initial_balance = float(initial_balance)
        self.cash_balance = float(self.initial_balance)
        self.realized_pnl = 0.0
        self.positions = []
        self.pending_orders = []
        self.history = []
        self.order_history = []
        self.balance_history = []
        self.activity_log = []
        self._next_id = 1
        self._record_balance(0.0, "RESET / INIT", f"Initial balance ${self.initial_balance:,.2f}")
        self._log_activity("ACCOUNT", f"Demo account initialized with ${self.initial_balance:,.2f}")

    def _log_activity(self, category, message):
        self.activity_log.insert(0, {
            "time": datetime.now().strftime("%H:%M:%S"),
            "category": category,
            "message": message,
        })
        self.activity_log = self.activity_log[:120]

    def _record_balance(self, delta, event, note=""):
        self.balance_history.insert(0, {
            "time": datetime.now().strftime("%H:%M:%S"),
            "event": event,
            "delta": float(delta),
            "balance": float(self.cash_balance),
            "note": note,
        })
        self.balance_history = self.balance_history[:120]

    def _record_order_event(self, oid, symbol, side, order_type, qty, price, status, tp=None, sl=None):
        self.order_history.insert(0, {
            "id": oid,
            "time": datetime.now().strftime("%H:%M:%S"),
            "symbol": symbol,
            "side": side,
            "order_type": order_type,
            "qty": float(qty),
            "price": float(price),
            "status": status,
            "tp": tp,
            "sl": sl,
        })
        self.order_history = self.order_history[:120]

    def _gen_id(self, prefix):
        oid = f"{prefix}-{self._next_id:04d}"
        self._next_id += 1
        return oid

    def position_pnl(self, pos, cur_price):
        side_mult = 1.0 if pos["side"] == "BUY" else -1.0
        return side_mult * (float(cur_price) - float(pos["entry_price"])) * float(pos["qty"])

    def liquidation_price(self, pos):
        qty = float(pos.get("qty", 0.0))
        entry = float(pos.get("entry_price", 0.0))
        margin = float(pos.get("margin", 0.0))
        if qty <= 0 or entry <= 0:
            return None
        mmr = float(pos.get("mmr", self.maint_margin_rate))
        notional = entry * qty
        buffer_val = max(0.0, margin - mmr * notional)
        price_delta = buffer_val / qty
        if pos["side"] == "BUY":
            return max(0.0, entry - price_delta)
        else:
            return entry + price_delta

    def total_unrealized_pnl(self, prices_by_symbol):
        tot = 0.0
        for p in self.positions:
            cp = prices_by_symbol.get(p["symbol"], p["entry_price"])
            tot += self.position_pnl(p, cp)
        return tot

    def total_margin_locked(self):
        return sum(p["margin"] for p in self.positions) + sum(o["margin"] for o in self.pending_orders)

    def available_balance(self, prices_by_symbol=None):
        return max(0.0, self.cash_balance)

    def equity(self, prices_by_symbol):
        return self.cash_balance + self.total_margin_locked() + self.total_unrealized_pnl(prices_by_symbol)

    def place_order(self, symbol, side, order_type, qty, leverage, market_price, limit_price=None, tp=None, sl=None):
        side = side.upper()
        order_type = order_type.upper()
        qty = float(qty)
        leverage = max(1, min(125, int(leverage)))
        market_price = float(market_price)

        if qty <= 0 or market_price <= 0:
            return False, "Invalid order quantity or price."

        exec_price = market_price if order_type == "MARKET" else float(limit_price)
        if exec_price <= 0:
            return False, "Invalid limit price."

        notional = qty * exec_price
        margin_req = notional / leverage
        if margin_req > self.cash_balance + 1e-6:
            return False, f"Insufficient demo balance. Required margin: ${margin_req:,.2f}, Available: ${self.cash_balance:,.2f}"

        tp_val = float(tp) if tp not in (None, "", 0) and float(tp) > 0 else None
        sl_val = float(sl) if sl not in (None, "", 0) and float(sl) > 0 else None

        if order_type == "LIMIT":
            oid = self._gen_id("ORD")
            self.cash_balance -= margin_req
            self.pending_orders.append({
                "id": oid,
                "symbol": symbol,
                "side": side,
                "order_type": "LIMIT",
                "qty": qty,
                "leverage": leverage,
                "limit_price": exec_price,
                "margin": margin_req,
                "tp": tp_val,
                "sl": sl_val,
                "created_at": datetime.now().strftime("%H:%M:%S"),
            })
            self._record_order_event(oid, symbol, side, "LIMIT", qty, exec_price, "OPEN / WORKING", tp_val, sl_val)
            self._record_balance(-margin_req, "LIMIT MARGIN", f"{oid} {symbol} {side} {qty:g} @ {nfmt(exec_price)}")
            self._log_activity("ORDER", f"Placed LIMIT {side} {symbol} {qty:g} @ {nfmt(exec_price)} ({leverage}x)")
            return True, f"Limit {side} order {oid} placed @ {nfmt(exec_price)} ({leverage}x)"

        pid = self._gen_id("POS")
        self.cash_balance -= margin_req
        self.positions.append({
            "id": pid,
            "symbol": symbol,
            "side": side,
            "qty": qty,
            "leverage": leverage,
            "entry_price": exec_price,
            "margin": margin_req,
            "tp": tp_val,
            "sl": sl_val,
            "mmr": self.maint_margin_rate,
            "opened_at": datetime.now().strftime("%H:%M:%S"),
        })
        self._record_order_event(pid, symbol, side, "MARKET", qty, exec_price, "FILLED", tp_val, sl_val)
        self._record_balance(-margin_req, "POS MARGIN", f"{pid} {symbol} {side} {qty:g} @ {nfmt(exec_price)}")
        self._log_activity("FILL", f"Opened {side} {symbol} {qty:g} @ {nfmt(exec_price)} ({leverage}x), Margin ${margin_req:,.2f}")
        return True, f"{side} position {pid} opened @ {nfmt(exec_price)} ({leverage}x)"

    def update_tp_sl(self, pos_id, tp=None, sl=None):
        for p in self.positions:
            if p["id"] == pos_id:
                p["tp"] = float(tp) if tp not in (None, "", 0) and float(tp) > 0 else None
                p["sl"] = float(sl) if sl not in (None, "", 0) and float(sl) > 0 else None
                return True, "TP / SL updated."
        for o in self.pending_orders:
            if o["id"] == pos_id:
                o["tp"] = float(tp) if tp not in (None, "", 0) and float(tp) > 0 else None
                o["sl"] = float(sl) if sl not in (None, "", 0) and float(sl) > 0 else None
                return True, "Pending order TP / SL updated."
        return False, "Order / position not found."

    def add_margin(self, pos_id, extra_margin):
        extra_margin = float(extra_margin)
        if extra_margin <= 0:
            return False, "Margin amount must be greater than zero."
        if extra_margin > self.cash_balance + 1e-6:
            return False, f"Insufficient available balance (${self.cash_balance:,.2f})."
        for p in self.positions:
            if p["id"] == pos_id:
                self.cash_balance -= extra_margin
                p["margin"] = float(p["margin"]) + extra_margin
                new_liq = self.liquidation_price(p)
                return True, f"Added ${extra_margin:,.2f} margin. New Liq: {nfmt(new_liq)}"
        return False, "Position not found."

    def add_position_qty(self, pos_id, add_qty, market_price, leverage=None):
        add_qty = float(add_qty)
        market_price = float(market_price)
        if add_qty <= 0 or market_price <= 0:
            return False, "Invalid quantity or market price."
        for p in self.positions:
            if p["id"] == pos_id:
                lev = int(leverage) if leverage is not None else int(p.get("leverage", 20))
                lev = max(1, min(125, lev))
                extra_margin = (add_qty * market_price) / lev
                if extra_margin > self.cash_balance + 1e-6:
                    return False, f"Insufficient balance. Need ${extra_margin:,.2f}, Avail ${self.cash_balance:,.2f}"
                old_qty = float(p["qty"])
                old_entry = float(p["entry_price"])
                new_qty = old_qty + add_qty
                new_entry = ((old_qty * old_entry) + (add_qty * market_price)) / new_qty
                self.cash_balance -= extra_margin
                p["qty"] = new_qty
                p["entry_price"] = new_entry
                p["margin"] = float(p["margin"]) + extra_margin
                p["leverage"] = lev
                new_liq = self.liquidation_price(p)
                return True, f"Added {add_qty:g} @ {nfmt(market_price)}. Avg Entry: {nfmt(new_entry)}, Liq: {nfmt(new_liq)}"
        return False, "Position not found."

    def close_position(self, pos_id, exit_price, reason="MANUAL"):
        for idx, p in enumerate(self.positions):
            if p["id"] == pos_id:
                pos = self.positions.pop(idx)
                pnl = self.position_pnl(pos, exit_price)
                self.realized_pnl += pnl
                returned_cash = max(0.0, float(pos["margin"]) + pnl)
                self.cash_balance += returned_cash
                self._record_balance(returned_cash, f"CLOSE ({reason})", f"{pos['symbol']} {pos['side']} PnL {pnl:+,.2f}")
                self._log_activity("CLOSE", f"Closed {pos['symbol']} {pos['side']} @ {nfmt(exit_price)} ({reason}) | PnL {pnl:+,.2f}")
                self.history.insert(0, {
                    "id": pos["id"],
                    "symbol": pos["symbol"],
                    "side": pos["side"],
                    "qty": pos["qty"],
                    "leverage": pos["leverage"],
                    "entry_price": pos["entry_price"],
                    "exit_price": float(exit_price),
                    "pnl": pnl,
                    "reason": reason,
                    "closed_at": datetime.now().strftime("%H:%M:%S"),
                })
                self.history = self.history[:60]
                return True, pnl
        return False, 0.0

    def cancel_order(self, order_id):
        for idx, o in enumerate(self.pending_orders):
            if o["id"] == order_id:
                rem = self.pending_orders.pop(idx)
                self.cash_balance += rem["margin"]
                self._record_order_event(rem["id"], rem["symbol"], rem["side"], "LIMIT", rem["qty"], rem["limit_price"], "CANCELED", rem.get("tp"), rem.get("sl"))
                self._record_balance(rem["margin"], "ORDER CANCELED", f"{rem['id']} {rem['symbol']} margin released")
                self._log_activity("ORDER", f"Canceled order {rem['id']} ({rem['symbol']} {rem['side']})")
                return True
        return False

    def on_price_tick(self, prices_by_symbol):
        events = []
        still_pending = []
        for o in self.pending_orders:
            cp = prices_by_symbol.get(o["symbol"])
            if cp is None:
                still_pending.append(o)
                continue
            triggered = (o["side"] == "BUY" and cp <= o["limit_price"]) or (o["side"] == "SELL" and cp >= o["limit_price"])
            if triggered:
                pid = self._gen_id("POS")
                self.positions.append({
                    "id": pid,
                    "symbol": o["symbol"],
                    "side": o["side"],
                    "qty": o["qty"],
                    "leverage": o["leverage"],
                    "entry_price": o["limit_price"],
                    "margin": o["margin"],
                    "tp": o["tp"],
                    "sl": o["sl"],
                    "mmr": self.maint_margin_rate,
                    "opened_at": datetime.now().strftime("%H:%M:%S"),
                })
                self._record_order_event(o["id"], o["symbol"], o["side"], "LIMIT", o["qty"], o["limit_price"], "FILLED", o.get("tp"), o.get("sl"))
                self._log_activity("FILL", f"Limit order {o['id']} filled: {o['symbol']} {o['side']} @ {nfmt(o['limit_price'])}")
                events.append(f"Limit filled: {o['symbol']} {o['side']} @ {nfmt(o['limit_price'])}")
            else:
                still_pending.append(o)
        self.pending_orders = still_pending

        for p in list(self.positions):
            cp = prices_by_symbol.get(p["symbol"])
            if cp is None:
                continue
            liq = self.liquidation_price(p)
            tp = p.get("tp")
            sl = p.get("sl")
            hit_reason = None
            if p["side"] == "BUY":
                if liq is not None and liq > 0 and cp <= liq:
                    hit_reason = "LIQ HIT"
                elif tp is not None and cp >= tp:
                    hit_reason = "TP HIT"
                elif sl is not None and cp <= sl:
                    hit_reason = "SL HIT"
            else:
                if liq is not None and cp >= liq:
                    hit_reason = "LIQ HIT"
                elif tp is not None and cp <= tp:
                    hit_reason = "TP HIT"
                elif sl is not None and cp >= sl:
                    hit_reason = "SL HIT"
            if hit_reason:
                ok, pnl = self.close_position(p["id"], cp, reason=hit_reason)
                if ok:
                    events.append(f"{hit_reason}: {p['symbol']} {p['side']} PnL {pnl:+,.2f}")
        return events


class Detector:
    def __init__(self, root):
        self.root = root
        root.title("AI Level Detector v4.38 — Paper Trading Demo")
        root.geometry("1620x980")
        root.minsize(1160, 760)
        root.configure(bg="#0b111a")

        self.data = {}
        self.snap = None
        self.busy = False
        self.backtests = {}
        self.symbols = list(ALLOWED_SYMBOLS)
        self.symbol = DEFAULT_SYMBOL
        self.requested_symbol = DEFAULT_SYMBOL
        self.latest_prices = {}

        self.paper = PaperTradingEngine(initial_balance=100_000.0)
        self.default_leverage = 20

        self.view_xlim = None
        self.view_ylim = None
        self.drag_mode = None
        self.drag_start = None
        self._last_df = None
        self._last_visible = []
        self._last_chart_right = 120
        self._crosshair_h = None
        self._crosshair_v = None
        self._crosshair_lbl = None
        self._badge_artists = []
        self._last_entry_trigger_key = None
        self._entry_trigger_lock = threading.Lock()
        self.auto_trade_enabled = tk.BooleanVar(value=True)
        self._triggered_15m_signals = set()
        self._auto_trade_lock = threading.Lock()
        self.saved_alerts = []
        self.alert_banner_var = None
        self.alert_banner_lbl = None
        self.alert_banner_frame = None

        self.build()
        root.after(400, self.refresh)

    def _format_price_val(self, val):
        if val is None or not np.isfinite(val):
            return "—"
        if val >= 1000:
            return f"{val:,.1f}"
        if val >= 10:
            return f"{val:,.2f}"
        if val >= 0.1:
            return f"{val:,.4f}"
        return f"{val:,.5f}"

    def build(self):
        top = tk.Frame(self.root, bg="#0b111a")
        top.pack(fill="x", padx=12, pady=(4, 2))
        tk.Label(top, text="AI LEVEL DETECTOR", bg="#0b111a", fg="#f4f8fc", font=("Segoe UI", 12, "bold")).pack(side="left")
        tk.Label(top, text="  v4.38 • Demo Paper Trading", bg="#0b111a", fg="#72c7ff", font=("Segoe UI", 8, "bold")).pack(side="left", padx=6)
        self.status = tk.Label(top, text="Connecting…", bg="#0b111a", fg="#f5c451", font=("Segoe UI", 8, "bold"))
        self.status.pack(side="right")

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Dark.TCombobox", fieldbackground="#1c293a", background="#243447",
                        foreground="#f3f7fb", arrowcolor="#8ec5fc", bordercolor="#354861",
                        lightcolor="#243447", darkcolor="#243447", padding=(2, 1))
        style.map("Dark.TCombobox", fieldbackground=[("readonly", "#1c293a")], foreground=[("readonly", "#f3f7fb")])

        self.alert_banner_var = tk.StringVar(value="AUTO-TRADE (15m $1000 @ 20x): Watching BTCUSDT, ETHUSDT, AVAXUSDT for LONG / SHORT confirmation...")
        self.alert_banner_frame = tk.Frame(self.root, bg="#152232", highlightbackground="#2c4966", highlightthickness=1)
        self.alert_banner_frame.pack(fill="x", padx=12, pady=(0, 2))
        tk.Label(self.alert_banner_frame, text="LIVE ENTRY ALERTS", bg="#1c3048", fg="#ffd166",
                 font=("Segoe UI", 7, "bold"), padx=6, pady=1).pack(side="left")
        self.alert_banner_lbl = tk.Label(self.alert_banner_frame, textvariable=self.alert_banner_var,
                                         bg="#152232", fg="#dce8f5", font=("Consolas", 8, "bold"), anchor="w", padx=6, pady=1)
        self.alert_banner_lbl.pack(side="left", fill="x", expand=True)
        tk.Button(self.alert_banner_frame, text="Clear", command=self.clear_alert_banner,
                  bg="#26384d", fg="#dce8f5", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="right", padx=(3, 4), pady=1)

        controls = tk.Frame(self.root, bg="#101722")
        controls.pack(fill="x", padx=12, pady=(1, 2))

        left_ctrl = tk.Frame(controls, bg="#101722")
        left_ctrl.pack(side="left", fill="x")

        tk.Label(left_ctrl, text="Symbol:", bg="#101722", fg="#c9d6e3", font=("Segoe UI", 8, "bold")).pack(side="left")
        self.symbol_var = tk.StringVar(value=DEFAULT_SYMBOL)
        self.symbol_combo = ttk.Combobox(left_ctrl, textvariable=self.symbol_var, values=list(ALLOWED_SYMBOLS),
                                           width=9, state="readonly", style="Dark.TCombobox", font=("Segoe UI", 8, "bold"))
        self.symbol_combo.pack(side="left", padx=(3, 6))
        self.symbol_combo.bind("<<ComboboxSelected>>", self.change_symbol)

        tk.Label(left_ctrl, text="TF:", bg="#101722", fg="#c9d6e3", font=("Segoe UI", 8, "bold")).pack(side="left")
        self.tf = tk.StringVar(value="1h")
        self.combo = ttk.Combobox(left_ctrl, textvariable=self.tf, values=TIMEFRAMES,
                                width=4, state="readonly", style="Dark.TCombobox", font=("Segoe UI", 8, "bold"))
        self.combo.pack(side="left", padx=(3, 6))
        self.combo.bind("<<ComboboxSelected>>", self.on_tf_change)

        tk.Button(left_ctrl, text="BUY / LONG", command=lambda: self.open_trade_popup("BUY"),
                  bg="#188862", fg="#ffffff", activebackground="#1fa376", activeforeground="#ffffff",
                  relief="flat", font=("Segoe UI", 8, "bold"), padx=7, pady=1, cursor="hand2").pack(side="left", padx=(0, 4))
        tk.Button(left_ctrl, text="SELL / SHORT", command=lambda: self.open_trade_popup("SELL"),
                  bg="#c93b4b", fg="#ffffff", activebackground="#e04859", activeforeground="#ffffff",
                  relief="flat", font=("Segoe UI", 8, "bold"), padx=7, pady=1, cursor="hand2").pack(side="left", padx=(0, 6))

        self.btn = tk.Button(left_ctrl, text="Refresh", command=self.refresh, bg="#254c73", fg="#ffffff",
                             activebackground="#2f6091", activeforeground="#ffffff", relief="flat",
                             font=("Segoe UI", 8, "bold"), padx=7, pady=1, cursor="hand2")
        self.btn.pack(side="left", padx=(0, 6))

        chk_cfg = dict(bg="#101722", selectcolor="#1b2838", activebackground="#101722",
                       font=("Segoe UI", 8, "bold"), highlightthickness=0, bd=0, padx=2, pady=0)
        self.show_emas = tk.BooleanVar(value=True)
        tk.Checkbutton(left_ctrl, text="EMAs", variable=self.show_emas, command=self.draw, fg="#6cc2ff", **chk_cfg).pack(side="left", padx=1)
        self.sound_alert = tk.BooleanVar(value=True)
        tk.Checkbutton(left_ctrl, text="Alert", variable=self.sound_alert, fg="#ffd166", **chk_cfg).pack(side="left", padx=1)
        self.show_liq = tk.BooleanVar(value=True)
        tk.Checkbutton(left_ctrl, text="BSL/SSL", variable=self.show_liq, command=self.draw, fg="#c4a7ff", **chk_cfg).pack(side="left", padx=1)
        self.show_sr = tk.BooleanVar(value=True)
        tk.Checkbutton(left_ctrl, text="S/R", variable=self.show_sr, command=self.draw, fg="#72e0b5", **chk_cfg).pack(side="left", padx=1)
        tk.Checkbutton(left_ctrl, text="Auto 15m", variable=self.auto_trade_enabled, fg="#38bdf8", **chk_cfg).pack(side="left", padx=1)

        tk.Button(left_ctrl, text="Reset", command=self.reset_view,
                  bg="#2a5a8a", fg="#ffffff", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="left", padx=(4, 3))
        tk.Button(left_ctrl, text="Report", command=self.save_report,
                  bg="#2d4157", fg="#f0f5fa", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="left", padx=(0, 3))
        tk.Button(left_ctrl, text="PNG", command=self.save_chart_png,
                  bg="#26597a", fg="#ffffff", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="left", padx=(0, 3))

        price_box = tk.Frame(controls, bg="#152232", highlightbackground="#2c4966", highlightthickness=1)
        price_box.pack(side="right", padx=(4, 0))
        self.price = tk.Label(price_box, text=f"{self.symbol}: —", bg="#152232", fg="#55e2ad",
                              font=("Segoe UI", 9, "bold"), padx=7, pady=1)
        self.price.pack()

        self.v_pane = tk.PanedWindow(
            self.root, orient="vertical", bg="#1b2a3d", sashwidth=7, sashrelief="raised", bd=0
        )
        self.v_pane.pack(fill="both", expand=True, padx=14, pady=(4, 6))

        upper_container = tk.Frame(self.v_pane, bg="#101722")
        bottom_dock = tk.Frame(self.v_pane, bg="#111924", highlightbackground="#28384d", highlightthickness=1)

        self.v_pane.add(upper_container, stretch="always", minsize=240)
        self.v_pane.add(bottom_dock, stretch="never", minsize=95, height=168)

        pane = tk.PanedWindow(upper_container, orient="horizontal", bg="#101722", sashwidth=6, bd=0)
        pane.pack(fill="both", expand=True)
        left = tk.Frame(pane, bg="#172231")
        right = tk.Frame(pane, bg="#172231", width=420)
        pane.add(left, stretch="always")
        pane.add(right, minsize=360, width=420)

        self._build_paper_tab(bottom_dock)

        hint_bar = tk.Frame(left, bg="#1d2b3c")
        hint_bar.pack(fill="x", padx=5, pady=(5, 0))
        tk.Label(hint_bar,
                 text="Scroll = Zoom  •  Left-Drag = Pan  •  Drag Right Price Axis ↑↓ = Scale Price  •  Double-Click = Reset",
                 bg="#1d2b3c", fg="#b8cde0", font=("Segoe UI", 9)).pack(side="left", padx=8, pady=3)
        self.cursor_lbl = tk.Label(hint_bar, text="Cursor: —", bg="#1d2b3c", fg="#72e0b5", font=("Consolas", 9, "bold"))
        self.cursor_lbl.pack(side="right", padx=10, pady=3)

        chart_body = tk.Frame(left, bg="#172231")
        chart_body.pack(fill="both", expand=True, padx=5, pady=(3, 5))

        self.fig = Figure(figsize=(9, 6), dpi=100, facecolor="#0e1622")
        self.ax = self.fig.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.fig, master=chart_body)
        self.canvas_widget = self.canvas.get_tk_widget()
        self.canvas_widget.pack(fill="both", expand=True)

        self.canvas.mpl_connect("scroll_event", self.on_scroll)
        self.canvas.mpl_connect("button_press_event", self.on_mouse_press)
        self.canvas.mpl_connect("motion_notify_event", self.on_mouse_move)
        self.canvas.mpl_connect("button_release_event", self.on_mouse_release)

        right_hdr = tk.Frame(right, bg="#141e2c", padx=10, pady=6)
        right_hdr.pack(fill="x", padx=6, pady=(6, 0))
        tk.Label(right_hdr, text="MARKET ANALYSIS", bg="#141e2c", fg="#72c7ff", font=("Segoe UI", 10, "bold")).pack(side="left")

        tab_analysis = tk.Frame(right, bg="#111a26")
        tab_analysis.pack(fill="both", expand=True, padx=6, pady=(2, 6))

        self.txt = tk.Text(tab_analysis, bg="#111a26", fg="#dce5ee", insertbackground="white",
                           relief="flat", wrap="word", font=("Consolas", 9), padx=11, pady=9,
                           spacing1=1, spacing3=2, borderwidth=0)
        report_scroll = ttk.Scrollbar(tab_analysis, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=report_scroll.set)
        self.txt.pack(side="left", fill="both", expand=True)
        report_scroll.pack(side="right", fill="y")
        self.txt.tag_configure("section", foreground="#72c7ff", font=("Consolas", 9, "bold"), spacing1=8, spacing3=3)
        self.txt.tag_configure("label", foreground="#91a6bb")
        self.txt.tag_configure("value", foreground="#edf3f8")
        self.txt.tag_configure("bull", foreground="#55d6a5")
        self.txt.tag_configure("bear", foreground="#ff7180")
        self.txt.tag_configure("warn", foreground="#f5c451")
        self.txt.tag_configure("muted", foreground="#8193a6")
        self.txt.tag_configure("major", foreground="#ffd166", font=("Consolas", 9, "bold"))
        self.txt.configure(state="disabled")

    def _build_paper_tab(self, parent):
        style = ttk.Style(self.root)
        style.configure("Compact.Treeview", rowheight=19, font=("Consolas", 8))
        style.configure("Compact.Treeview.Heading", font=("Segoe UI", 8, "bold"), padding=(2, 1))

        top_bar = tk.Frame(parent, bg="#141c27", padx=8, pady=3, highlightbackground="#263447", highlightthickness=1)
        top_bar.pack(fill="x")

        tk.Label(top_bar, text="Paper Trading", bg="#141c27", fg="#f1f5f9", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Label(top_bar, text=" ↕", bg="#141c27", fg="#7e94ab", font=("Segoe UI", 8)).pack(side="left", padx=2)

        self.acct_badge_var = tk.StringVar(value="demo1133  100,000.00 USD")
        acct_box = tk.Frame(top_bar, bg="#1c2636", highlightbackground="#33455e", highlightthickness=1, padx=6, pady=1)
        acct_box.pack(side="left", padx=(6, 6))
        tk.Label(acct_box, textvariable=self.acct_badge_var, bg="#1c2636", fg="#e2e8f0", font=("Consolas", 8, "bold")).pack(side="left")

        tk.Button(top_bar, text="Reset", command=self.reset_paper_account,
                  bg="#243246", fg="#cbd5e1", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="right", padx=(3, 0))
        tk.Button(top_bar, text="+ Sell", command=lambda: self.open_trade_popup("SELL"),
                  bg="#b93848", fg="#ffffff", relief="flat", font=("Segoe UI", 7, "bold"), padx=7, pady=1, cursor="hand2").pack(side="right", padx=(3, 0))
        tk.Button(top_bar, text="+ Buy", command=lambda: self.open_trade_popup("BUY"),
                  bg="#167c5a", fg="#ffffff", relief="flat", font=("Segoe UI", 7, "bold"), padx=7, pady=1, cursor="hand2").pack(side="right")

        metrics_bar = tk.Frame(parent, bg="#0f1620", padx=8, pady=2)
        metrics_bar.pack(fill="x")

        m_cfg = dict(bg="#0f1620", font=("Consolas", 8))
        self.lbl_upnl = tk.Label(metrics_bar, text="Unrealized PnL +0.00", fg="#55d6a5", **m_cfg)
        self.lbl_upnl.pack(side="left", padx=(0, 10))
        self.lbl_rpnl = tk.Label(metrics_bar, text="Realized PnL +0.00", fg="#94a3b8", **m_cfg)
        self.lbl_rpnl.pack(side="left", padx=(0, 10))
        self.lbl_eq = tk.Label(metrics_bar, text="Equity 100,000.00", fg="#f1f5f9", **m_cfg)
        self.lbl_eq.pack(side="left", padx=(0, 10))
        self.lbl_mgn = tk.Label(metrics_bar, text="Account margin 0.00", fg="#cbd5e1", **m_cfg)
        self.lbl_mgn.pack(side="left", padx=(0, 10))
        self.lbl_avail = tk.Label(metrics_bar, text="Available funds 100,000.00", fg="#cbd5e1", **m_cfg)
        self.lbl_avail.pack(side="left")

        sub_nav = tk.Frame(parent, bg="#121a26", padx=6, pady=2, highlightbackground="#223042", highlightthickness=1)
        sub_nav.pack(fill="x")

        self.pt_subtab_var = tk.StringVar(value="Positions")
        self._pt_tab_buttons = {}
        subtabs = [
            ("Positions", "Positions"),
            ("Orders", "Orders"),
            ("Order history", "Order history"),
            ("Balance history", "Balance history"),
            ("Activity log", "Activity log"),
            ("Trade history", "Trade history"),
        ]
        for key, label in subtabs:
            btn = tk.Button(
                sub_nav, text=label, command=lambda k=key: self._select_paper_subtab(k),
                bg="#121a26", fg="#9fb2c7", activebackground="#1e2b3d", activeforeground="#ffffff",
                relief="flat", font=("Segoe UI", 8, "bold"), padx=6, pady=1, cursor="hand2"
            )
            btn.pack(side="left", padx=1)
            self._pt_tab_buttons[key] = btn

        table_container = tk.Frame(parent, bg="#111a26")
        table_container.pack(fill="both", expand=True, padx=6, pady=(2, 1))
        self._pt_subtab_frames = {}

        f_pos = tk.Frame(table_container, bg="#111a26")
        self._pt_subtab_frames["Positions"] = f_pos
        pos_cols = ("symbol", "side", "qty", "avg_price", "tp", "sl", "liq_price", "last_price", "upnl", "upnl_pct")
        self.pos_tree = ttk.Treeview(f_pos, columns=pos_cols, show="headings", height=2, style="Compact.Treeview")
        pos_headers = {
            "symbol": ("Symbol", 90),
            "side": ("Side", 52),
            "qty": ("Quantity", 64),
            "avg_price": ("Avg fill price", 84),
            "tp": ("Take profit", 80),
            "sl": ("Stop loss", 80),
            "liq_price": ("Liq. price", 84),
            "last_price": ("Last price", 82),
            "upnl": ("Unrealized PnL", 88),
            "upnl_pct": ("Unrealized PnL %", 92),
        }
        for col, (h_txt, w) in pos_headers.items():
            self.pos_tree.heading(col, text=h_txt)
            self.pos_tree.column(col, width=w, anchor="center")
        self.pos_tree.pack(fill="both", expand=True)
        self.pos_tree.bind("<<TreeviewSelect>>", self.on_position_selected)

        f_ord = tk.Frame(table_container, bg="#111a26")
        self._pt_subtab_frames["Orders"] = f_ord
        ord_cols = ("id", "symbol", "side", "type", "qty", "price", "tp", "sl", "lev")
        self.ord_tree = ttk.Treeview(f_ord, columns=ord_cols, show="headings", height=2, style="Compact.Treeview")
        for col, h_txt, w in [
            ("id", "Order ID", 68), ("symbol", "Symbol", 86), ("side", "Side", 54),
            ("type", "Type", 64), ("qty", "Qty", 66), ("price", "Limit Price", 86),
            ("tp", "Take profit", 78), ("sl", "Stop loss", 78), ("lev", "Lev", 46)
        ]:
            self.ord_tree.heading(col, text=h_txt)
            self.ord_tree.column(col, width=w, anchor="center")
        self.ord_tree.pack(fill="both", expand=True)

        f_oh = tk.Frame(table_container, bg="#111a26")
        self._pt_subtab_frames["Order history"] = f_oh
        oh_cols = ("time", "id", "symbol", "side", "type", "qty", "price", "status")
        self.ord_hist_tree = ttk.Treeview(f_oh, columns=oh_cols, show="headings", height=2, style="Compact.Treeview")
        for col, h_txt, w in [
            ("time", "Time", 68), ("id", "ID", 66), ("symbol", "Symbol", 84),
            ("side", "Side", 54), ("type", "Type", 64), ("qty", "Qty", 66),
            ("price", "Price", 84), ("status", "Status", 95)
        ]:
            self.ord_hist_tree.heading(col, text=h_txt)
            self.ord_hist_tree.column(col, width=w, anchor="center")
        self.ord_hist_tree.pack(fill="both", expand=True)

        f_bh = tk.Frame(table_container, bg="#111a26")
        self._pt_subtab_frames["Balance history"] = f_bh
        bh_cols = ("time", "event", "delta", "balance", "note")
        self.bal_hist_tree = ttk.Treeview(f_bh, columns=bh_cols, show="headings", height=2, style="Compact.Treeview")
        for col, h_txt, w in [
            ("time", "Time", 68), ("event", "Event", 110), ("delta", "Change", 92),
            ("balance", "Cash Balance", 104), ("note", "Details", 160)
        ]:
            self.bal_hist_tree.heading(col, text=h_txt)
            self.bal_hist_tree.column(col, width=w, anchor="center")
        self.bal_hist_tree.pack(fill="both", expand=True)

        f_al = tk.Frame(table_container, bg="#111a26")
        self._pt_subtab_frames["Activity log"] = f_al
        al_cols = ("time", "category", "message")
        self.act_log_tree = ttk.Treeview(f_al, columns=al_cols, show="headings", height=2, style="Compact.Treeview")
        for col, h_txt, w in [
            ("time", "Time", 72), ("category", "Type", 82), ("message", "Activity", 360)
        ]:
            self.act_log_tree.heading(col, text=h_txt)
            self.act_log_tree.column(col, width=w, anchor="w" if col == "message" else "center")
        self.act_log_tree.pack(fill="both", expand=True)

        f_th = tk.Frame(table_container, bg="#111a26")
        self._pt_subtab_frames["Trade history"] = f_th
        th_cols = ("time", "symbol", "side", "qty", "entry", "exit", "pnl", "reason")
        self.hist_tree = ttk.Treeview(f_th, columns=th_cols, show="headings", height=2, style="Compact.Treeview")
        for col, h_txt, w in [
            ("time", "Time", 66), ("symbol", "Symbol", 82), ("side", "Side", 54),
            ("qty", "Qty", 60), ("entry", "Entry", 78), ("exit", "Exit", 78),
            ("pnl", "Realized PnL", 92), ("reason", "Reason", 84)
        ]:
            self.hist_tree.heading(col, text=h_txt)
            self.hist_tree.column(col, width=w, anchor="center")
        self.hist_tree.pack(fill="both", expand=True)

        act_bar = tk.Frame(parent, bg="#111a26", padx=6, pady=2)
        act_bar.pack(fill="x", pady=(0, 3))

        self.pos_detail_lbl = tk.Label(
            act_bar, text="Select a row to edit TP/SL, add margin/qty, or close.",
            bg="#111a26", fg="#9fb2c7", font=("Consolas", 8), anchor="w"
        )
        self.pos_detail_lbl.pack(side="left", fill="x", expand=True, padx=(0, 6))

        tk.Button(act_bar, text="✎ TP/SL", command=self.open_edit_tp_sl_popup,
                  bg="#243347", fg="#e2e8f0", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="left", padx=(0, 3))
        tk.Button(act_bar, text="+ Add Buy", command=self.open_add_buy_popup,
                  bg="#1b3954", fg="#7dd3fc", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="left", padx=(0, 3))
        tk.Button(act_bar, text="+ Margin", command=self.open_add_margin_popup,
                  bg="#3a2d18", fg="#fcd34d", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="left", padx=(0, 3))
        tk.Button(act_bar, text="✕ Close", command=self.close_or_cancel_selected,
                  bg="#4a1d24", fg="#fda4af", relief="flat", font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2").pack(side="right")

        self._select_paper_subtab("Positions")
        self.refresh_paper_ui()

    def _select_paper_subtab(self, name):
        self.pt_subtab_var.set(name)
        for key, btn in getattr(self, "_pt_tab_buttons", {}).items():
            if key == name:
                btn.config(bg="#f1f5f9", fg="#0f172a")
            else:
                btn.config(bg="#121a26", fg="#9fb2c7")
        for key, frame in getattr(self, "_pt_subtab_frames", {}).items():
            if key == name:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

    def close_or_cancel_selected(self):
        cur_tab = self.pt_subtab_var.get()
        if cur_tab == "Orders":
            self.cancel_selected_order()
        else:
            self.close_selected_position()

    def open_edit_tp_sl_popup(self):
        pos = self._get_selected_position()
        if not pos:
            return
        cp = self.latest_prices.get(pos["symbol"], float(pos["entry_price"]))
        win = tk.Toplevel(self.root)
        win.title(f"Edit TP / SL — {pos['id']} ({pos['symbol']})")
        win.geometry("340x240")
        win.configure(bg="#131d2b")
        win.transient(self.root)
        win.grab_set()

        tk.Label(win, text=f"{pos['symbol']} {pos['side']}  •  Entry: {self._format_price_val(pos['entry_price'])}",
                 bg="#131d2b", fg="#55e2ad", font=("Segoe UI", 10, "bold")).pack(pady=(12, 4))
        liq = self.paper.liquidation_price(pos)
        tk.Label(win, text=f"Live: {self._format_price_val(cp)}  |  Liquidation: {self._format_price_val(liq)}",
                 bg="#131d2b", fg="#ff8a95", font=("Consolas", 9, "bold")).pack(pady=(0, 8))

        tp_var = tk.StringVar(value=f"{pos['tp']}" if pos.get("tp") else "")
        sl_var = tk.StringVar(value=f"{pos['sl']}" if pos.get("sl") else "")

        r1 = tk.Frame(win, bg="#131d2b")
        r1.pack(fill="x", padx=18, pady=5)
        tk.Label(r1, text="Take Profit (TP):", bg="#131d2b", fg="#55d6a5", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(r1, textvariable=tp_var, width=15, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        r2 = tk.Frame(win, bg="#131d2b")
        r2.pack(fill="x", padx=18, pady=5)
        tk.Label(r2, text="Stop Loss (SL):", bg="#131d2b", fg="#ff7180", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(r2, textvariable=sl_var, width=15, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        tk.Label(win, text="Leave blank or 0 to remove TP or SL.", bg="#131d2b", fg="#8ea3b8", font=("Segoe UI", 8)).pack(pady=(2, 8))

        def save_levels():
            raw_tp = tp_var.get().strip()
            raw_sl = sl_var.get().strip()
            try:
                tp_val = float(raw_tp) if raw_tp else None
                sl_val = float(raw_sl) if raw_sl else None
            except ValueError:
                messagebox.showerror("Invalid Number", "Enter valid numeric values for TP and SL.", parent=win)
                return
            ok, msg = self.paper.update_tp_sl(pos["id"], tp=tp_val, sl=sl_val)
            if ok:
                self.refresh_paper_ui()
                win.destroy()
            else:
                messagebox.showwarning("Update Failed", msg, parent=win)

        tk.Button(win, text="Save TP / SL", command=save_levels,
                  bg="#2563eb", fg="#ffffff", relief="flat", font=("Segoe UI", 9, "bold"), padx=12, pady=5, cursor="hand2").pack(pady=4)

    def open_add_buy_popup(self):
        pos = self._get_selected_position()
        if not pos:
            return
        cp = float(self.latest_prices.get(pos["symbol"], float(pos["entry_price"])))
        if cp <= 0:
            messagebox.showwarning("Price Unavailable", "Market price for this symbol is not loaded yet.")
            return

        win = tk.Toplevel(self.root)
        win.title(f"Add Qty / Average In — {pos['id']} ({pos['symbol']})")
        win.geometry("360x270")
        win.configure(bg="#131d2b")
        win.transient(self.root)
        win.grab_set()

        cur_liq = self.paper.liquidation_price(pos)
        tk.Label(win, text=f"{pos['symbol']} {pos['side']}  •  Current Qty: {pos['qty']:g}",
                 bg="#131d2b", fg="#55e2ad", font=("Segoe UI", 10, "bold")).pack(pady=(10, 4))
        tk.Label(win, text=f"Avg Entry: {self._format_price_val(pos['entry_price'])}  |  Market: {self._format_price_val(cp)}",
                 bg="#131d2b", fg="#dce5ee", font=("Consolas", 9)).pack(pady=2)
        tk.Label(win, text=f"Current Liq: {self._format_price_val(cur_liq)}",
                 bg="#131d2b", fg="#ff8a95", font=("Consolas", 9, "bold")).pack(pady=(0, 6))

        add_qty_var = tk.StringVar(value=f"{pos['qty']:g}")
        lev_var = tk.IntVar(value=int(pos.get("leverage", self.default_leverage)))

        r_q = tk.Frame(win, bg="#131d2b")
        r_q.pack(fill="x", padx=18, pady=4)
        tk.Label(r_q, text="Additional Qty:", bg="#131d2b", fg="#c9d6e3", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(r_q, textvariable=add_qty_var, width=14, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        r_l = tk.Frame(win, bg="#131d2b")
        r_l.pack(fill="x", padx=18, pady=4)
        tk.Label(r_l, text="Leverage (x):", bg="#131d2b", fg="#ffd166", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(r_l, textvariable=lev_var, width=14, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        prev_lbl = tk.Label(win, text="", bg="#1a2738", fg="#b8cde0", font=("Consolas", 8), justify="left", padx=8, pady=6)
        prev_lbl.pack(fill="x", padx=18, pady=6)

        def calc_preview(*_):
            try:
                aq = max(0.0, float(add_qty_var.get()))
                lv = max(1, min(125, int(lev_var.get())))
                add_mgn = (aq * cp) / lv
                tot_q = float(pos["qty"]) + aq
                new_e = ((float(pos["qty"]) * float(pos["entry_price"])) + (aq * cp)) / max(tot_q, 1e-9)
                sim_pos = dict(pos, qty=tot_q, entry_price=new_e, margin=float(pos["margin"]) + add_mgn)
                new_liq = self.paper.liquidation_price(sim_pos)
                l1 = f"Add Margin: ${add_mgn:,.2f} | New Entry: {self._format_price_val(new_e)}"
                l2 = f"New Liq: {self._format_price_val(new_liq)} | Avail: ${self.paper.cash_balance:,.2f}"
                prev_lbl.config(text=l1 + "\n" + l2)
            except Exception:
                prev_lbl.config(text="Enter valid numeric values.")

        add_qty_var.trace_add("write", calc_preview)
        lev_var.trace_add("write", calc_preview)
        calc_preview()

        def confirm_add():
            try:
                aq = float(add_qty_var.get())
                lv = int(lev_var.get())
            except ValueError:
                messagebox.showerror("Invalid Input", "Enter valid numbers.", parent=win)
                return
            ok, msg = self.paper.add_position_qty(pos["id"], aq, cp, leverage=lv)
            if ok:
                self.refresh_paper_ui()
                win.destroy()
                messagebox.showinfo("Position Scaled", msg)
            else:
                messagebox.showwarning("Failed", msg, parent=win)

        tk.Button(win, text="Confirm Add Qty", command=confirm_add,
                  bg="#0e7490", fg="#ffffff", relief="flat", font=("Segoe UI", 9, "bold"), padx=12, pady=5, cursor="hand2").pack(pady=4)

    def open_add_margin_popup(self):
        pos = self._get_selected_position()
        if not pos:
            return

        win = tk.Toplevel(self.root)
        win.title(f"Add Margin — {pos['id']} ({pos['symbol']})")
        win.geometry("350x240")
        win.configure(bg="#131d2b")
        win.transient(self.root)
        win.grab_set()

        cur_liq = self.paper.liquidation_price(pos)
        tk.Label(win, text=f"{pos['symbol']} {pos['side']}  •  Margin: ${pos['margin']:,.2f}",
                 bg="#131d2b", fg="#ffd166", font=("Segoe UI", 10, "bold")).pack(pady=(12, 4))
        tk.Label(win, text=f"Current Liq: {self._format_price_val(cur_liq)}  |  Avail: ${self.paper.cash_balance:,.2f}",
                 bg="#131d2b", fg="#dce5ee", font=("Consolas", 9)).pack(pady=(0, 8))

        mgn_var = tk.StringVar(value=f"{max(50.0, round(pos['margin'] * 0.25, 2)):.2f}")

        r_m = tk.Frame(win, bg="#131d2b")
        r_m.pack(fill="x", padx=18, pady=5)
        tk.Label(r_m, text="Extra Margin ($):", bg="#131d2b", fg="#c9d6e3", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(r_m, textvariable=mgn_var, width=14, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        liq_prev = tk.Label(win, text="", bg="#1a2738", fg="#55e2ad", font=("Consolas", 9), padx=8, pady=5)
        liq_prev.pack(fill="x", padx=18, pady=8)

        def calc_liq(*_):
            try:
                em = max(0.0, float(mgn_var.get()))
                sim_pos = dict(pos, margin=float(pos["margin"]) + em)
                n_liq = self.paper.liquidation_price(sim_pos)
                liq_prev.config(text=f"Updated Liquidation Price: {self._format_price_val(n_liq)}")
            except Exception:
                liq_prev.config(text="Enter a valid margin amount.")

        mgn_var.trace_add("write", calc_liq)
        calc_liq()

        def confirm_mgn():
            try:
                em = float(mgn_var.get())
            except ValueError:
                messagebox.showerror("Invalid Input", "Enter a valid margin amount.", parent=win)
                return
            ok, msg = self.paper.add_margin(pos["id"], em)
            if ok:
                self.refresh_paper_ui()
                win.destroy()
                messagebox.showinfo("Margin Added", msg)
            else:
                messagebox.showwarning("Failed", msg, parent=win)

        tk.Button(win, text="Add Margin", command=confirm_mgn,
                  bg="#b45309", fg="#ffffff", relief="flat", font=("Segoe UI", 9, "bold"), padx=12, pady=5, cursor="hand2").pack(pady=4)

    def open_trade_popup(self, default_side="BUY"):
        cur_price = float(self.snap["price"]) if self.snap else float(self.latest_prices.get(self.symbol, 0.0))
        if cur_price <= 0:
            messagebox.showwarning("Price not ready", "Wait for live market price to load first.")
            return

        win = tk.Toplevel(self.root)
        win.title(f"Paper Trade Order — {self.symbol}")
        win.geometry("380x470")
        win.configure(bg="#131d2b")
        win.transient(self.root)
        win.grab_set()

        side_var = tk.StringVar(value=default_side)
        type_var = tk.StringVar(value="MARKET")
        lev_var = tk.IntVar(value=self.default_leverage)
        qty_var = tk.StringVar(value="0.10" if self.symbol in ("BTCUSDT", "XAUUSDT") else "10")
        limit_var = tk.StringVar(value=f"{cur_price:.2f}")
        tp_enabled = tk.BooleanVar(value=False)
        sl_enabled = tk.BooleanVar(value=False)
        tp_var = tk.StringVar(value=f"{cur_price * (1.015 if default_side == 'BUY' else 0.985):.2f}")
        sl_var = tk.StringVar(value=f"{cur_price * (0.990 if default_side == 'BUY' else 1.010):.2f}")

        tk.Label(win, text=f"{self.symbol}  •  Live: {self._format_price_val(cur_price)}",
                 bg="#131d2b", fg="#55e2ad", font=("Segoe UI", 11, "bold")).pack(pady=(10, 6))

        side_frame = tk.Frame(win, bg="#131d2b")
        side_frame.pack(fill="x", padx=16, pady=4)
        btn_buy = tk.Radiobutton(side_frame, text="BUY / LONG", variable=side_var, value="BUY", indicatoron=0,
                                   bg="#188862", fg="#ffffff", selectcolor="#105c42", font=("Segoe UI", 9, "bold"), pady=5)
        btn_sell = tk.Radiobutton(side_frame, text="SELL / SHORT", variable=side_var, value="SELL", indicatoron=0,
                                    bg="#c93b4b", fg="#ffffff", selectcolor="#87222d", font=("Segoe UI", 9, "bold"), pady=5)
        btn_buy.pack(side="left", expand=True, fill="x", padx=(0, 4))
        btn_sell.pack(side="left", expand=True, fill="x", padx=(4, 0))

        type_frame = tk.Frame(win, bg="#131d2b")
        type_frame.pack(fill="x", padx=16, pady=4)
        tk.Label(type_frame, text="Order Type:", bg="#131d2b", fg="#c9d6e3", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Radiobutton(type_frame, text="Market", variable=type_var, value="MARKET", bg="#131d2b", fg="#e6eff8", selectcolor="#1b2838").pack(side="left", padx=10)
        tk.Radiobutton(type_frame, text="Limit", variable=type_var, value="LIMIT", bg="#131d2b", fg="#e6eff8", selectcolor="#1b2838").pack(side="left", padx=6)

        lev_frame = tk.Frame(win, bg="#131d2b")
        lev_frame.pack(fill="x", padx=16, pady=4)
        tk.Label(lev_frame, text="Leverage:", bg="#131d2b", fg="#ffd166", font=("Segoe UI", 9, "bold")).pack(side="left")
        lev_val_lbl = tk.Label(lev_frame, text=f"{lev_var.get()}x", bg="#131d2b", fg="#ffd166", font=("Consolas", 10, "bold"))
        lev_val_lbl.pack(side="right")

        scale = tk.Scale(win, from_=1, to=100, orient="horizontal", variable=lev_var,
                         bg="#131d2b", fg="#dce5ee", troughcolor="#223347", highlightthickness=0,
                         command=lambda v: (lev_val_lbl.config(text=f"{int(float(v))}x"), recalc_info()))
        scale.pack(fill="x", padx=16)

        row_qty = tk.Frame(win, bg="#131d2b")
        row_qty.pack(fill="x", padx=16, pady=4)
        tk.Label(row_qty, text="Units / Qty:", bg="#131d2b", fg="#c9d6e3", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(row_qty, textvariable=qty_var, width=14, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        row_lim = tk.Frame(win, bg="#131d2b")
        row_lim.pack(fill="x", padx=16, pady=4)
        tk.Label(row_lim, text="Limit Price:", bg="#131d2b", fg="#c9d6e3", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(row_lim, textvariable=limit_var, width=14, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        row_tp = tk.Frame(win, bg="#131d2b")
        row_tp.pack(fill="x", padx=16, pady=3)
        tk.Checkbutton(row_tp, text="Take Profit", variable=tp_enabled, bg="#131d2b", fg="#55d6a5", selectcolor="#1b2838", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(row_tp, textvariable=tp_var, width=14, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        row_sl = tk.Frame(win, bg="#131d2b")
        row_sl.pack(fill="x", padx=16, pady=3)
        tk.Checkbutton(row_sl, text="Stop Loss", variable=sl_enabled, bg="#131d2b", fg="#ff7180", selectcolor="#1b2838", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Entry(row_sl, textvariable=sl_var, width=14, bg="#1b293b", fg="#ffffff", insertbackground="white", font=("Consolas", 10)).pack(side="right")

        info_lbl = tk.Label(win, text="", bg="#1a2738", fg="#b8cde0", font=("Consolas", 9), justify="left", padx=10, pady=6)
        info_lbl.pack(fill="x", padx=16, pady=8)

        def recalc_info(*_):
            try:
                q = max(0.0, float(qty_var.get()))
                lp = float(limit_var.get()) if type_var.get() == "LIMIT" else cur_price
                lv = max(1, int(lev_var.get()))
                val_usd = q * max(lp, 0.0)
                mgn = val_usd / lv
                avail = self.paper.available_balance(self.latest_prices)
                info_lbl.config(
                    text=f"Position Value: ${val_usd:,.2f}\nMargin ({lv}x):  ${mgn:,.2f}\nAvail Demo:    ${avail:,.2f}"
                )
            except Exception:
                info_lbl.config(text="Enter valid numeric values.")

        qty_var.trace_add("write", recalc_info)
        limit_var.trace_add("write", recalc_info)
        type_var.trace_add("write", recalc_info)
        recalc_info()

        def submit_order():
            try:
                q = float(qty_var.get())
                lv = int(lev_var.get())
                lim_p = float(limit_var.get()) if type_var.get() == "LIMIT" else None
                tp_p = float(tp_var.get()) if tp_enabled.get() else None
                sl_p = float(sl_var.get()) if sl_enabled.get() else None
            except ValueError:
                messagebox.showerror("Invalid Input", "Please enter valid numbers for quantity and prices.", parent=win)
                return

            self.default_leverage = lv
            ok, msg = self.paper.place_order(
                symbol=self.symbol,
                side=side_var.get(),
                order_type=type_var.get(),
                qty=q,
                leverage=lv,
                market_price=cur_price,
                limit_price=lim_p,
                tp=tp_p,
                sl=sl_p,
            )
            if ok:
                self.refresh_paper_ui()
                win.destroy()
                messagebox.showinfo("Demo Order Executed", msg)
            else:
                messagebox.showwarning("Order Rejected", msg, parent=win)

        tk.Button(win, text="SUBMIT DEMO ORDER", command=submit_order,
                  bg="#2563eb", fg="#ffffff", relief="flat", font=("Segoe UI", 10, "bold"), pady=7, cursor="hand2").pack(fill="x", padx=16, pady=(2, 10))

    def _get_selected_position(self):
        sel = self.pos_tree.selection()
        if not sel:
            messagebox.showwarning("No Position Selected", "Please select an open position first.")
            return None
        idx = self.pos_tree.index(sel[0])
        if 0 <= idx < len(self.paper.positions):
            return self.paper.positions[idx]
        return None

    def on_position_selected(self, event=None):
        sel = self.pos_tree.selection()
        if not sel:
            return
        idx = self.pos_tree.index(sel[0])
        if 0 <= idx < len(self.paper.positions):
            p = self.paper.positions[idx]
            liq = self.paper.liquidation_price(p)
            tp_s = self._format_price_val(p["tp"]) if p.get("tp") else "—"
            sl_s = self._format_price_val(p["sl"]) if p.get("sl") else "—"
            self.pos_detail_lbl.config(
                text=(f"{p['id']} {p['symbol']} {p['side']} | Qty:{p['qty']:g} | Lev:{p['leverage']}x | "
                      f"Mgn:${p['margin']:,.2f} | Liq:{self._format_price_val(liq)} | TP:{tp_s} SL:{sl_s}")
            )

    def close_selected_position(self):
        sel = self.pos_tree.selection()
        if not sel:
            return
        idx = self.pos_tree.index(sel[0])
        if not (0 <= idx < len(self.paper.positions)):
            return
        p = self.paper.positions[idx]
        pos_id, sym = p["id"], p["symbol"]
        cp = self.latest_prices.get(sym, float(self.snap["price"]) if self.snap else float(p["entry_price"]))
        if cp <= 0:
            return
        ok, pnl = self.paper.close_position(pos_id, cp, reason="MANUAL CLOSE")
        if ok:
            self.refresh_paper_ui()

    def cancel_selected_order(self):
        sel = self.ord_tree.selection()
        if not sel:
            return
        idx = self.ord_tree.index(sel[0])
        if 0 <= idx < len(self.paper.pending_orders):
            oid = self.paper.pending_orders[idx]["id"]
            if self.paper.cancel_order(oid):
                self.refresh_paper_ui()

    def reset_paper_account(self):
        if messagebox.askyesno("Reset Demo Account", "Reset demo balance back to $100,000.00 and clear open positions/history?"):
            self.paper.reset(100_000.0)
            self.refresh_paper_ui()

    def refresh_paper_ui(self):
        eq = self.paper.equity(self.latest_prices)
        av = self.paper.available_balance(self.latest_prices)
        mgn_used = self.paper.total_margin_locked()
        upnl = self.paper.total_unrealized_pnl(self.latest_prices)
        rpnl = self.paper.realized_pnl

        if hasattr(self, "acct_badge_var"):
            self.acct_badge_var.set(f"demo1133  {eq:,.2f} USD")
        self.lbl_upnl.config(text=f"Unrealized PnL {upnl:+,.2f}", fg="#ef5350" if upnl < 0 else "#55d6a5")
        self.lbl_rpnl.config(text=f"Realized PnL {rpnl:+,.2f}", fg="#ef5350" if rpnl < 0 else "#55d6a5")
        self.lbl_eq.config(text=f"Equity {eq:,.2f}")
        self.lbl_mgn.config(text=f"Account margin {mgn_used:,.2f}")
        self.lbl_avail.config(text=f"Available funds {av:,.2f}")

        if hasattr(self, "_pt_tab_buttons"):
            p_cnt = len(self.paper.positions)
            o_cnt = len(self.paper.pending_orders)
            self._pt_tab_buttons["Positions"].config(text=f"Positions {p_cnt}" if p_cnt else "Positions")
            self._pt_tab_buttons["Orders"].config(text=f"Orders {o_cnt}" if o_cnt else "Orders")

        selected_pos_id = None
        sel_items = self.pos_tree.selection()
        if sel_items:
            s_idx = self.pos_tree.index(sel_items[0])
            if 0 <= s_idx < len(self.paper.positions):
                selected_pos_id = self.paper.positions[s_idx]["id"]

        for tree in (
            self.pos_tree, self.ord_tree, self.ord_hist_tree,
            self.bal_hist_tree, self.act_log_tree, self.hist_tree
        ):
            for item in tree.get_children():
                tree.delete(item)

        reselect_iid = None
        for p in self.paper.positions:
            entry = float(p["entry_price"])
            qty = float(p["qty"])
            cp = float(self.latest_prices.get(p["symbol"], entry))
            pnl = self.paper.position_pnl(p, cp)
            margin_used = max(float(p.get("margin", 0.0)), 1e-9)
            pnl_pct = (pnl / margin_used) * 100.0
            tp_txt = self._format_price_val(p["tp"]) if p.get("tp") else "—"
            sl_txt = self._format_price_val(p["sl"]) if p.get("sl") else "—"
            liq_val = self.paper.liquidation_price(p)
            liq_txt = self._format_price_val(liq_val) if liq_val is not None else "—"
            side_lbl = "Long" if p["side"] == "BUY" else "Short"
            iid = self.pos_tree.insert("", "end", values=(
                p["symbol"], side_lbl, f"{qty:g}",
                self._format_price_val(entry), tp_txt, sl_txt, liq_txt,
                self._format_price_val(cp), f"{pnl:+,.2f}", f"{pnl_pct:+.2f}%"
            ))
            if selected_pos_id and p["id"] == selected_pos_id:
                reselect_iid = iid

        if reselect_iid:
            self.pos_tree.selection_set(reselect_iid)
            self.on_position_selected()

        for o in self.paper.pending_orders:
            tp_txt = self._format_price_val(o["tp"]) if o.get("tp") else "—"
            sl_txt = self._format_price_val(o["sl"]) if o.get("sl") else "—"
            side_lbl = "Long" if o["side"] == "BUY" else "Short"
            self.ord_tree.insert("", "end", values=(
                o["id"], o["symbol"], side_lbl, o["order_type"], f"{o['qty']:g}",
                self._format_price_val(o["limit_price"]), tp_txt, sl_txt, f"{o['leverage']}x"
            ))

        for oh in self.paper.order_history[:30]:
            side_lbl = "Long" if oh["side"] == "BUY" else "Short"
            self.ord_hist_tree.insert("", "end", values=(
                oh["time"], oh["id"], oh["symbol"], side_lbl, oh["order_type"],
                f"{oh['qty']:g}", self._format_price_val(oh["price"]), oh["status"]
            ))

        for bh in self.paper.balance_history[:30]:
            self.bal_hist_tree.insert("", "end", values=(
                bh["time"], bh["event"], f"{bh['delta']:+,.2f}",
                f"{bh['balance']:,.2f}", bh["note"]
            ))

        for al in self.paper.activity_log[:40]:
            self.act_log_tree.insert("", "end", values=(
                al["time"], al["category"], al["message"]
            ))

        for h in self.paper.history[:30]:
            side_lbl = "Long" if h["side"] == "BUY" else "Short"
            self.hist_tree.insert("", "end", values=(
                h.get("closed_at", "—"), h["symbol"], side_lbl, f"{h['qty']:g}",
                self._format_price_val(h["entry_price"]), self._format_price_val(h["exit_price"]),
                f"{h['pnl']:+,.2f}", h["reason"]
            ))

    def _init_ticker_canvas(self):
        if not getattr(self, "ticker_canvas", None):
            return
        self.ticker_canvas.delete("all")
        self.ticker_items = []
        x_cur = 16.0
        for sym in TICKER_SYMBOLS:
            ids = []
            x_start = x_cur
            t_sym = self.ticker_canvas.create_text(x_cur, 13, text=sym, fill="#eef4fa", font=("Consolas", 9, "bold"), anchor="w")
            ids.append(t_sym)
            bb_s = self.ticker_canvas.bbox(t_sym)
            x_cur = (bb_s[2] + 6) if bb_s else (x_cur + 72)

            t_pct = self.ticker_canvas.create_text(x_cur, 13, text="0.00%", fill="#8ea3b8", font=("Consolas", 9, "bold"), anchor="w")
            ids.append(t_pct)
            bb_p = self.ticker_canvas.bbox(t_pct)
            x_cur = (bb_p[2] + 6) if bb_p else (x_cur + 56)

            t_pr = self.ticker_canvas.create_text(x_cur, 13, text="—", fill="#8ea3b8", font=("Consolas", 9), anchor="w")
            ids.append(t_pr)
            bb_r = self.ticker_canvas.bbox(t_pr)
            x_cur = (bb_r[2] + 34) if bb_r else (x_cur + 65)

            w = max(x_cur - x_start, 95.0)
            self.ticker_items.append((sym, ids, w))

    def _update_ticker_data(self):
        def fetch_tickers():
            updates = {}
            for sym in TICKER_SYMBOLS:
                try:
                    t24 = get_json("/fapi/v1/ticker/24hr", {"symbol": sym})
                    last_p = float(t24.get("lastPrice", 0.0))
                    chg_pct = float(t24.get("priceChangePercent", 0.0))
                    updates[sym] = (last_p, chg_pct)
                except Exception:
                    pass
            if updates:
                self.root.after(0, lambda u=updates: self._apply_ticker_updates(u))
        threading.Thread(target=fetch_tickers, daemon=True).start()

    def _apply_ticker_updates(self, updates):
        if not getattr(self, "ticker_canvas", None):
            return
        for sym, (lp, _) in updates.items():
            if lp > 0:
                self.latest_prices[sym] = lp
        events = self.paper.on_price_tick(self.latest_prices)
        if events:
            self.refresh_paper_ui()
        if self.auto_trade_enabled.get():
            self._run_auto_15m_trades()

        self.ticker_canvas.delete("all")
        new_list = []
        x_cur = 16.0
        for sym in TICKER_SYMBOLS:
            ids = []
            x_start = x_cur
            t_sym = self.ticker_canvas.create_text(x_cur, 13, text=sym, fill="#eef4fa", font=("Consolas", 9, "bold"), anchor="w")
            ids.append(t_sym)
            bb_s = self.ticker_canvas.bbox(t_sym)
            x_cur = (bb_s[2] + 6) if bb_s else (x_cur + 72)

            if sym in updates:
                lp, pct = updates[sym]
                sign = "+" if pct >= 0 else ""
                p_col = "#36d399" if pct >= 0 else "#f87171"
                t_pct = self.ticker_canvas.create_text(x_cur, 13, text=f"{sign}{pct:.2f}%", fill=p_col, font=("Consolas", 9, "bold"), anchor="w")
                ids.append(t_pct)
                bb_p = self.ticker_canvas.bbox(t_pct)
                x_cur = (bb_p[2] + 6) if bb_p else (x_cur + 56)

                t_pr = self.ticker_canvas.create_text(x_cur, 13, text=self._format_price_val(lp), fill="#8ea3b8", font=("Consolas", 9), anchor="w")
                ids.append(t_pr)
                bb_r = self.ticker_canvas.bbox(t_pr)
                x_cur = (bb_r[2] + 34) if bb_r else (x_cur + 75)
            else:
                t_na = self.ticker_canvas.create_text(x_cur, 13, text="—", fill="#8ea3b8", font=("Consolas", 9), anchor="w")
                ids.append(t_na)
                bb_n = self.ticker_canvas.bbox(t_na)
                x_cur = (bb_n[2] + 34) if bb_n else (x_cur + 50)

            w = max(x_cur - x_start, 90.0)
            new_list.append((sym, ids, w))
        self.ticker_items = new_list

    def _animate_ticker(self):
        if getattr(self, "ticker_canvas", None) and self.ticker_items:
            cw = max(self.ticker_canvas.winfo_width(), 500)
            step = -1.25
            for _, ids, w in self.ticker_items:
                if not ids:
                    continue
                for tid in ids:
                    self.ticker_canvas.move(tid, step, 0)
                first_coords = self.ticker_canvas.coords(ids[0])
                if first_coords and first_coords[0] + w < 0:
                    rightmost = 0.0
                    for _, o_ids, o_w in self.ticker_items:
                        if o_ids:
                            c0 = self.ticker_canvas.coords(o_ids[0])
                            if c0:
                                rightmost = max(rightmost, c0[0] + o_w)
                    target_x = max(rightmost, float(cw))
                    dx = target_x - first_coords[0]
                    for tid in ids:
                        self.ticker_canvas.move(tid, dx, 0)
        self.root.after(30, self._animate_ticker)

    def save_chart_png(self):
        if not self.data:
            messagebox.showinfo("Chart empty", "No chart available to save yet.")
            return
        fname = f"{self.symbol}_{self.tf.get()}_chart_{datetime.now().strftime('%Y%m%d_%H%M')}.png"
        path = filedialog.asksaveasfilename(defaultextension=".png", initialfile=fname,
                                          filetypes=[("PNG Image", "*.png"), ("All files", "*.*")])
        if path:
            self.fig.savefig(path, dpi=150, facecolor=self.fig.get_facecolor())
            messagebox.showinfo("Saved", f"Chart saved to:\n{path}")

    def save_report(self):
        content = self.txt.get("1.0", "end").strip()
        if not content:
            messagebox.showinfo("Report empty", "No market report available to save yet.")
            return
        fname = f"{self.symbol}_{self.tf.get()}_report_{datetime.now().strftime('%Y%m%d_%H%M')}.txt"
        path = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=fname,
                                          filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content + "\n")
            messagebox.showinfo("Saved", f"Report saved to:\n{path}")

    def on_tf_change(self, event=None):
        self.view_xlim = None
        self.view_ylim = None
        self.draw()

    def reset_view(self):
        self.view_xlim = None
        self.view_ylim = None
        self.draw()

    def zoom_chart(self, x_factor, y_factor, center_x=None, center_y=None):
        if not self.data:
            return
        x0, x1 = self.ax.get_xlim()
        y0, y1 = self.ax.get_ylim()
        cx = center_x if center_x is not None else (x0 + x1) * 0.5
        cy = center_y if center_y is not None else (y0 + y1) * 0.5

        new_w = max(18.0, min(4400.0, (x1 - x0) * x_factor))
        rel_x = (cx - x0) / max(x1 - x0, 1e-9)
        nx0 = cx - rel_x * new_w
        nx1 = nx0 + new_w

        min_y_span = max(float(self.data[self.tf.get()]["price"]) * 0.0008, 1.0)
        max_y_span = max(float(self.data[self.tf.get()]["price"]) * 0.65, 100.0)
        new_h = max(min_y_span, min(max_y_span, (y1 - y0) * y_factor))
        rel_y = (cy - y0) / max(y1 - y0, 1e-9)
        ny0 = cy - rel_y * new_h
        ny1 = ny0 + new_h

        self.view_xlim = (nx0, nx1)
        self.view_ylim = (ny0, ny1)
        self.ax.set_xlim(self.view_xlim)
        self.ax.set_ylim(self.view_ylim)
        self._relayout_labels_and_ticks()
        self.canvas.draw_idle()

    def zoom_price_only(self, y_factor, center_y=None):
        if not self.data:
            return
        y0, y1 = self.ax.get_ylim()
        cy = center_y if center_y is not None else (y0 + y1) * 0.5
        min_y_span = max(float(self.data[self.tf.get()]["price"]) * 0.0008, 1.0)
        max_y_span = max(float(self.data[self.tf.get()]["price"]) * 0.65, 100.0)
        new_h = max(min_y_span, min(max_y_span, (y1 - y0) * y_factor))
        rel_y = (cy - y0) / max(y1 - y0, 1e-9)
        ny0 = cy - rel_y * new_h
        ny1 = ny0 + new_h
        self.view_ylim = (ny0, ny1)
        self.ax.set_ylim(self.view_ylim)
        self._relayout_labels_and_ticks()
        self.canvas.draw_idle()

    def _is_on_right_price_axis(self, event):
        bbox = self.ax.get_position()
        fig_w = self.fig.bbox.width
        ax_right_px = bbox.x1 * fig_w
        return event.x is not None and event.x >= ax_right_px - 4

    def on_scroll(self, event):
        if not self.data or event.x is None or event.y is None:
            return
        zoom_in = (event.button == "up")
        x_fac = 0.82 if zoom_in else 1.22
        y_fac = 0.85 if zoom_in else 1.18
        if self._is_on_right_price_axis(event):
            cy = event.ydata if event.ydata is not None else sum(self.ax.get_ylim()) * 0.5
            self.zoom_price_only(y_fac, center_y=cy)
        else:
            cx = event.xdata if event.xdata is not None else sum(self.ax.get_xlim()) * 0.5
            cy = event.ydata if event.ydata is not None else sum(self.ax.get_ylim()) * 0.5
            self.zoom_chart(x_fac, y_fac, center_x=cx, center_y=cy)

    def on_mouse_press(self, event):
        if not self.data or event.button != 1:
            return
        if event.dblclick:
            self.reset_view()
            return
        x0, x1 = self.ax.get_xlim()
        y0, y1 = self.ax.get_ylim()
        if self._is_on_right_price_axis(event):
            self.drag_mode = "yscale"
            self.canvas_widget.config(cursor="sb_v_double_arrow")
        elif event.inaxes == self.ax:
            self.drag_mode = "pan"
            self.canvas_widget.config(cursor="fleur")
        else:
            return
        self.drag_start = (event.x, event.y, x0, x1, y0, y1)

    def on_mouse_move(self, event):
        if not self.data:
            return
        if event.inaxes == self.ax and event.xdata is not None and event.ydata is not None:
            if not self.drag_mode:
                self.canvas_widget.config(cursor="sb_v_double_arrow" if self._is_on_right_price_axis(event) else "crosshair")
            idx = int(round(event.xdata))
            ts_str = ""
            if self._last_df is not None and 0 <= idx < len(self._last_df):
                ts_str = "  |  " + self._last_df.time.iloc[idx].strftime("%Y-%m-%d %H:%M")
            self.cursor_lbl.config(text=f"Price: {nfmt(event.ydata)}{ts_str}")
            self._update_crosshair(event.xdata, event.ydata)
        elif not self.drag_mode:
            self.canvas_widget.config(cursor="sb_v_double_arrow" if self._is_on_right_price_axis(event) else "")
            self._hide_crosshair()

        if not self.drag_mode or not self.drag_start or event.x is None or event.y is None:
            return

        sx, sy, x0, x1, y0, y1 = self.drag_start
        bbox = self.ax.get_position()
        ax_w_px = max(bbox.width * self.fig.bbox.width, 1.0)
        ax_h_px = max(bbox.height * self.fig.bbox.height, 1.0)
        dx_px = event.x - sx
        dy_px = event.y - sy

        if self.drag_mode == "pan":
            dx_data = (dx_px / ax_w_px) * (x1 - x0)
            dy_data = (dy_px / ax_h_px) * (y1 - y0)
            self.view_xlim = (x0 - dx_data, x1 - dx_data)
            self.view_ylim = (y0 - dy_data, y1 - dy_data)
            self.ax.set_xlim(self.view_xlim)
            self.ax.set_ylim(self.view_ylim)
            self._relayout_labels_and_ticks()
            self.canvas.draw_idle()
        elif self.drag_mode == "yscale":
            scale = max(0.15, min(6.0, float(np.exp(-dy_px / 140.0))))
            mid_y = (y0 + y1) * 0.5
            half_h = max(1.0, (y1 - y0) * 0.5 * scale)
            self.view_ylim = (mid_y - half_h, mid_y + half_h)
            self.ax.set_ylim(self.view_ylim)
            self._relayout_labels_and_ticks()
            self.canvas.draw_idle()

    def on_mouse_release(self, event):
        if self.drag_mode:
            self.drag_mode = None
            self.drag_start = None
            self.canvas_widget.config(cursor="crosshair" if event.inaxes == self.ax else "")

    def _update_crosshair(self, x, y):
        if self._crosshair_h is None or self._crosshair_h.axes != self.ax:
            self._crosshair_h = self.ax.axhline(y, color="#4a7bb0", linestyle="--", linewidth=0.7, alpha=0.75, zorder=9)
            self._crosshair_v = self.ax.axvline(x, color="#4a7bb0", linestyle="--", linewidth=0.7, alpha=0.75, zorder=9)
            x1 = self.ax.get_xlim()[1]
            self._crosshair_lbl = self.ax.text(
                x1, y, f" {nfmt(y)} ", color="white", fontsize=8, fontweight="bold",
                va="center", ha="left", clip_on=False,
                bbox=dict(facecolor="#2d5a88", edgecolor="#2d5a88", boxstyle="square,pad=0.2"), zorder=10
            )
        else:
            self._crosshair_h.set_ydata([y, y])
            self._crosshair_v.set_xdata([x, x])
            x1 = self.ax.get_xlim()[1]
            self._crosshair_lbl.set_position((x1, y))
            self._crosshair_lbl.set_text(f" {nfmt(y)} ")
            self._crosshair_h.set_visible(True)
            self._crosshair_v.set_visible(True)
            self._crosshair_lbl.set_visible(True)
        self.canvas.draw_idle()

    def _hide_crosshair(self):
        if self._crosshair_h is not None and self._crosshair_h.axes == self.ax:
            self._crosshair_h.set_visible(False)
            self._crosshair_v.set_visible(False)
            if self._crosshair_lbl is not None:
                self._crosshair_lbl.set_visible(False)
            self.canvas.draw_idle()

    def _relayout_labels_and_ticks(self):
        if self._last_df is None:
            return
        d = self._last_df
        x0, x1 = self.ax.get_xlim()
        y0, y1 = self.ax.get_ylim()
        start_i = max(0, int(np.floor(x0)))
        end_i = min(len(d) - 1, int(np.ceil(x1)))
        if end_i > start_i:
            ticks = np.linspace(start_i, end_i, min(8, end_i - start_i + 1), dtype=int)
            fmt = "%Y-%m-%d" if (end_i - start_i) > 350 else "%m-%d %H:%M"
            self.ax.set_xticks(ticks)
            self.ax.set_xticklabels([d.time.iloc[i].strftime(fmt) for i in ticks], rotation=15, ha="right")

        if self._last_visible and len(self._badge_artists) == len(self._last_visible):
            badge_x = x1 + (x1 - x0) * 0.008
            for z, txt_obj in zip(self._last_visible, self._badge_artists):
                mid_y = float(z["mid"])
                txt_obj.set_position((badge_x, mid_y))
                txt_obj.set_visible(y0 <= mid_y <= y1)

    def change_symbol(self, event=None):
        global SYMBOL
        candidate = self.symbol_var.get().strip().upper()
        if candidate not in ALLOWED_SYMBOLS or candidate == self.symbol:
            return
        self.symbol = candidate
        SYMBOL = candidate
        self.requested_symbol = candidate
        self.data = {}
        self.snap = None
        self.view_xlim = None
        self.view_ylim = None
        self.status.config(text=f"Loading {candidate}…", fg="#f5c451")
        self.refresh()

    def refresh(self, scan_all=False):
        if self.busy:
            return
        self.busy = True
        requested = self.symbol
        self.requested_symbol = requested
        self.btn.config(state="disabled", bg="#1f3b59")
        self.status.config(text=f"Updating {requested}…", fg="#f5c451")
        threading.Thread(target=self.load_all, args=(requested,), daemon=True).start()

    def load_all(self, requested):
        results, errors = {}, {}
        try:
            snap = market_snapshot(requested)
            data = {}
            for tf in TIMEFRAMES:
                lim = 4400 if tf == "1h" else (2400 if tf in ("1m", "5m", "15m") else (1200 if tf == "4h" else 400))
                data[tf] = analyze(candles(tf, limit=lim, symbol=requested), snap["price"], tf=tf)
            bt = {tf: backtest_ema(data[tf]["df"]) for tf in TIMEFRAMES}
            results[requested] = (data, snap, bt)
        except Exception as e:
            errors[requested] = str(e)
        self.root.after(0, lambda: self.loaded_all(results, errors, requested))

    def loaded_all(self, results, errors, requested):
        if requested in results:
            data, snap, bt = results[requested]
            self.loaded(data, snap, bt, requested)
        else:
            self.failed(errors.get(requested, "Unknown data error"), requested)

    def _evaluate_entry_trigger(self, sym, data):
        p15 = data.get("15m")
        if not p15:
            return None
        plan = trade_plan(p15)
        side = plan.get("side", "")
        status = plan.get("status", "")
        if side in ("LONG", "SHORT") and "CONFIRMED" in status:
            price = float(p15.get("price", 0.0))
            sl_val = plan.get("sl")
            tps_list = plan.get("tps") or []
            tp1_val = tps_list[0] if len(tps_list) > 0 else None
            trigger_key = (sym, side, round(price, 2), round(float(sl_val), 2) if sl_val is not None else None)
            detail_str = f"15m {side} ENTRY @ {nfmt(price)}" + (f" | SL {nfmt(sl_val)}" if sl_val else "") + (f" | TP1 {nfmt(tp1_val)}" if tp1_val else "")
            return trigger_key, price, detail_str
        return None

    def _on_entry_triggered_event(self, sym, tf_cur, price, alert_type, detail_msg):
        try:
            ts_s, at_s, _ = record_alert_entry(sym, tf_cur, price, alert_type, detail_msg)
        except Exception:
            return

        def _apply_ui():
            self.saved_alerts.insert(0, (ts_s, sym, tf_cur, price, at_s))
            self.saved_alerts = self.saved_alerts[:30]
            self._update_alert_banner(ts_s, sym, tf_cur, price, at_s)
            if self.data and self.snap:
                self.report()
            if self.sound_alert.get():
                play_alert_sound()

        self.root.after(0, _apply_ui)

    def _dispatch_entry_trigger_for_symbol(self, sym, data):
        found = self._evaluate_entry_trigger(sym, data)
        if not found:
            return
        trigger_key, price, alert_type = found
        with self._entry_trigger_lock:
            if trigger_key == self._last_entry_trigger_key:
                return
            self._last_entry_trigger_key = trigger_key
        self._on_entry_triggered_event(sym, "15m", price, alert_type, f"{sym} {alert_type}")

    def _check_alerts(self, symbol, data):
        self._dispatch_entry_trigger_for_symbol(symbol, data)
        self._run_auto_15m_trades(current_symbol=symbol, current_data=data)

    def _run_auto_15m_trades(self, current_symbol=None, current_data=None):
        if not self.auto_trade_enabled.get():
            return

        def worker():
            executed_msgs = []
            for sym in AUTO_TRADE_SYMBOLS:
                try:
                    if current_symbol == sym and current_data is not None and "15m" in current_data:
                        p = float(self.latest_prices.get(sym, current_data["15m"].get("price", 0.0)))
                        sym_data = current_data
                    else:
                        snap_s, sym_data = analyze_symbol_mtf(sym, tf_limit_map={"15m": 800})
                        p = float(snap_s["price"])

                    if p > 0:
                        self.latest_prices[sym] = p

                    sig = evaluate_15m_auto_signal(sym, sym_data)
                    if not sig:
                        continue

                    with self._auto_trade_lock:
                        if sig["signal_key"] in self._triggered_15m_signals:
                            continue
                        self._triggered_15m_signals.add(sig["signal_key"])

                    def _place_on_main(s=sig):
                        ok, msg = self.paper.place_order(
                            symbol=s["symbol"],
                            side=s["order_side"],
                            order_type="MARKET",
                            qty=s["qty"],
                            leverage=s["leverage"],
                            market_price=s["price"],
                            tp=s["tp"],
                            sl=s["sl"],
                        )
                        if ok:
                            summary = (
                                f"AUTO {s['side']} {s['symbol']} @ {nfmt(s['price'])} "
                                f"($1,000 @ 20x, Qty {s['qty']:.4f})"
                            )
                            executed_msgs.append(summary)
                            try:
                                record_alert_entry(s["symbol"], "15m", s["price"], f"AUTO_{s['side']}", s["detail"])
                            except Exception:
                                pass
                            self.saved_alerts.insert(0, (
                                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                s["symbol"],
                                "15m",
                                s["price"],
                                f"AUTO {s['side']} ($1k @ 20x)",
                            ))
                            self.saved_alerts = self.saved_alerts[:30]
                            if self.alert_banner_var:
                                self.alert_banner_var.set("AUTO-ORDER: " + summary)
                            self.refresh_paper_ui()
                            if self.data and self.snap:
                                self.report()
                            if self.sound_alert.get():
                                play_alert_sound()
                        else:
                            with self._auto_trade_lock:
                                self._triggered_15m_signals.discard(s["signal_key"])
                            if self.alert_banner_var:
                                self.alert_banner_var.set(f"AUTO-ORDER SKIPPED ({s['symbol']}): {msg}")

                    self.root.after(0, _place_on_main)
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def _update_alert_banner(self, ts_s, sym, tf_cur, price, at_s):
        if not self.alert_banner_var:
            return
        short_t = ts_s.split(" ")[-1] if " " in ts_s else ts_s
        self.alert_banner_var.set(f"[{short_t}] {sym} {tf_cur} @ {nfmt(price)} — {at_s}")

    def clear_alert_banner(self):
        if self.alert_banner_var:
            self.alert_banner_var.set("AUTO-TRADE (15m $1000 @ 20x): Watching BTCUSDT, ETHUSDT, AVAXUSDT for LONG / SHORT confirmation...")

    def failed(self, err, symbol):
        self.busy = False
        self.btn.config(state="normal", bg="#254c73")
        self.status.config(text=f"{symbol} connection error", fg="#ff7777")
        messagebox.showerror("Binance data error", f"Unable to fetch {symbol} public market data.\n\n{err}")
        self.schedule()

    def loaded(self, data, snap, bt, symbol):
        self.data, self.snap, self.backtests = data, snap, bt
        self.latest_prices[symbol] = float(snap["price"])
        events = self.paper.on_price_tick(self.latest_prices)
        if events:
            self.alert_banner_var.set("PAPER: " + " | ".join(events[-2:]))
        self.busy = False
        self.btn.config(state="normal", bg="#254c73")
        self.status.config(text=f"Live • {symbol} • Updated " + datetime.now().strftime("%H:%M:%S"), fg="#5ee0ad")
        self.price.config(text=f"{symbol}: {nfmt(snap['price'])} USDT")
        self._update_ticker_data()
        self._check_alerts(symbol, data)
        self.draw()
        self.refresh_paper_ui()
        self.schedule()

    def schedule(self):
        self.root.after(REFRESH_MS, lambda: self.refresh(False))

    def draw(self):
        if not self.data:
            return
        tf = self.tf.get()
        a = self.data[tf]
        d = a["df"].tail(4400).reset_index(drop=True)
        self._last_df = d
        self._crosshair_h = self._crosshair_v = self._crosshair_lbl = None

        ax = self.ax
        ax.clear()
        ax.set_facecolor("#121d2b")
        ax.grid(True, color="#1f2f44", linewidth=.65, alpha=.9)
        ax.yaxis.tick_right()
        ax.yaxis.set_label_position("right")

        visible = []
        if self.show_sr.get():
            mtf_levels = build_mtf_levels(self.data, a["price"])
            active_zones = [
                {
                    "kind": z["kind"],
                    "mid": float(z["mid"]),
                    "low": float(z["low"]),
                    "high": float(z["high"]),
                    "timeframes": [tf],
                    "tf_label": tf,
                    "touches": int(z["touches"]),
                    "score": min(100, int(z["strength"]) + 6),
                    "grade": z["grade"],
                    "distance": abs(float(z["mid"]) - float(a["price"])),
                    "atr": float(z.get("atr", a["atr"])),
                    "reaction_score": float(z.get("reaction_score", 0.0)),
                    "merged_count": 1,
                }
                for z in a.get("zones", [])
            ]
            combined_levels = []
            for kind in ("Support", "Resistance"):
                side_items = sorted(
                    [x for x in (active_zones + mtf_levels) if x["kind"] == kind],
                    key=lambda x: x["mid"],
                )
                groups = []
                for item in side_items:
                    tol = max(float(a["atr"]) * 0.14, float(a["price"]) * 0.00018)
                    if groups and item["low"] <= max(g_item["high"] for g_item in groups[-1]) + tol:
                        groups[-1].append(item)
                    else:
                        groups.append([item])
                for grp in groups:
                    tfs = []
                    for t_name in TIMEFRAMES:
                        if any(t_name in (g_item.get("timeframes") or ([g_item["tf_label"]] if g_item.get("tf_label") else [])) for g_item in grp):
                            tfs.append(t_name)
                    if tf not in tfs and any(g_item.get("tf_label") == tf for g_item in grp):
                        tfs.insert(0, tf)
                    best = max(grp, key=lambda g_item: (1 if tf in (g_item.get("timeframes") or []) else 0, g_item["score"], g_item["touches"]))
                    low_val = min(float(g_item["low"]) for g_item in grp)
                    high_val = max(float(g_item["high"]) for g_item in grp)
                    mid_val = float(best["mid"])
                    max_w = max(float(a["atr"]) * 0.85, float(a["price"]) * 0.00075)
                    if high_val - low_val > max_w:
                        low_val = max(low_val, mid_val - max_w * 0.5)
                        high_val = min(high_val, mid_val + max_w * 0.5)
                    tf_lbl = "/".join(tfs) if tfs else best.get("tf_label", tf)
                    grade_val = "MAJOR" if ("MAJOR" in [g_item["grade"] for g_item in grp] or (tf in tfs and len(tfs) >= 2 and best["score"] >= 70)) else (
                        "STRONG" if ("STRONG" in [g_item["grade"] for g_item in grp] or tf in tfs or best["score"] >= 68) else "NORMAL"
                    )
                    combined_levels.append({
                        "kind": kind,
                        "mid": mid_val,
                        "low": low_val,
                        "high": high_val,
                        "timeframes": tfs or [tf],
                        "tf_label": tf_lbl,
                        "touches": max(int(g_item["touches"]) for g_item in grp),
                        "score": max(int(g_item["score"]) for g_item in grp),
                        "grade": grade_val,
                        "distance": abs(mid_val - float(a["price"])),
                    })
            sup_pool = [z for z in combined_levels if z["kind"] == "Support"]
            if len(sup_pool) < 3:
                for t_name, res_item in self.data.items():
                    for z in res_item.get("supports", []):
                        sup_pool.append({
                            "kind": "Support",
                            "mid": float(z["mid"]),
                            "low": float(z["low"]),
                            "high": float(z["high"]),
                            "timeframes": [t_name],
                            "tf_label": t_name,
                            "touches": int(z["touches"]),
                            "score": int(z["strength"]),
                            "grade": z["grade"],
                            "distance": abs(float(z["mid"]) - float(a["price"])),
                        })
            sup_candidates = sorted(
                [z for z in sup_pool if float(z["mid"]) <= float(a["price"]) * 1.02],
                key=lambda z: (z["distance"], -z["score"]),
            )
            if len(sup_candidates) < 3:
                sup_fallback = sorted(
                    [z for z in sup_pool if z not in sup_candidates],
                    key=lambda z: (z["distance"], -z["score"]),
                )
                sup_candidates = (sup_candidates + sup_fallback)[:3]
            else:
                sup_candidates = sup_candidates[:3]

            res_candidates = sorted(
                [z for z in combined_levels if z["kind"] == "Resistance" and z["distance"] <= max(float(a["atr"]) * 16.0, float(a["price"]) * 0.05)],
                key=lambda z: (z["distance"], -z["score"]),
            )[:3]

            nearby = sup_candidates + res_candidates
            visible = sorted(select_chart_levels(nearby, a["price"], max_each_side=3), key=lambda z: z["mid"])
        self._last_visible = visible

        zone_start = 0
        chart_right = len(d) + 12
        self._last_chart_right = chart_right

        if self.show_sr.get():
            for z in visible:
                is_res = z["kind"] == "Resistance"
                color = "#ff5c72" if is_res else "#18c28d"
                mid_color = "#ff8fa0" if is_res else "#5ee6b8"
                ax.fill_between([zone_start, chart_right + 120], z["low"], z["high"], color=color, alpha=.18, zorder=0, linewidth=0)
                ax.hlines(z["mid"], zone_start, chart_right + 120, color=mid_color, linewidth=1.05, alpha=.92, zorder=1)

        idx_arr = np.arange(len(d), dtype=float)
        opens_arr = d.open.to_numpy(dtype=float)
        highs_arr = d.high.to_numpy(dtype=float)
        lows_arr = d.low.to_numpy(dtype=float)
        closes_arr = d.close.to_numpy(dtype=float)

        wick_segs = np.stack([np.column_stack([idx_arr, lows_arr]), np.column_stack([idx_arr, highs_arr])], axis=1)
        ax.add_collection(LineCollection(wick_segs, colors="#9cb3c9", linewidths=0.75, zorder=3))

        min_body = float(a["price"]) * 0.000012
        body_bottoms = np.minimum(opens_arr, closes_arr)
        body_tops = np.maximum(opens_arr, closes_arr)
        body_tops = np.where(body_tops - body_bottoms < min_body, body_bottoms + min_body, body_tops)
        polys = np.stack([
            np.column_stack([idx_arr - 0.28, body_bottoms]),
            np.column_stack([idx_arr + 0.28, body_bottoms]),
            np.column_stack([idx_arr + 0.28, body_tops]),
            np.column_stack([idx_arr - 0.28, body_tops]),
        ], axis=1)
        face_colors = ["#26a69a" if c >= o else "#ef5350" for o, c in zip(opens_arr, closes_arr)]
        ax.add_collection(PolyCollection(polys, facecolors=face_colors, edgecolors=face_colors, linewidths=0.65, zorder=4))

        if self.show_emas.get() and "ema20" in d.columns and "ema50" in d.columns:
            ax.plot(idx_arr, d["ema20"].to_numpy(dtype=float), color="#4fc3f7", linewidth=1.05, alpha=0.9, label="EMA20", zorder=5)
            ax.plot(idx_arr, d["ema50"].to_numpy(dtype=float), color="#ffb74d", linewidth=1.1, alpha=0.9, label="EMA50", zorder=5)
            ax.legend(loc="upper left", fontsize=8, facecolor="#162335", edgecolor="#2b3f59", labelcolor="#e6eff8", framealpha=0.92)

        ax.axhline(float(a["price"]), color="#ffd54f", linestyle=":", linewidth=.9, alpha=.85, zorder=2)

        default_bars = 120 if tf in ("15m", "1h") else 100
        recent_slice = d.tail(default_bars)
        lower_x, upper_x = self.view_xlim if self.view_xlim else (max(0, len(d) - default_bars), len(d) + 8)
        if self.view_ylim:
            lower_y, upper_y = self.view_ylim
        else:
            y_vals = [float(recent_slice.low.min()), float(recent_slice.high.max()), float(a["price"])]
            for z in visible:
                y_vals.extend([float(z["low"]), float(z["high"])])
            y_min, y_max = min(y_vals), max(y_vals)
            y_pad = max(float(a["atr"]) * 0.40, (y_max - y_min) * 0.06, float(a["price"]) * 0.0003)
            lower_y, upper_y = y_min - y_pad, y_max + y_pad

        ax.set_xlim(lower_x, upper_x)
        ax.set_ylim(lower_y, upper_y)

        self._badge_artists = []
        badge_x = upper_x + (upper_x - lower_x) * 0.008
        if self.show_sr.get():
            for z in visible:
                is_res = z["kind"] == "Resistance"
                color = "#df5362" if is_res else "#16a77c"
                side = "R" if is_res else "S"
                label = f"{side} {z['low']:,.1f}–{z['high']:,.1f} {z['grade']} ({z['tf_label']})"
                txt_obj = ax.text(badge_x, z["mid"], label, color="#ff8a95" if is_res else "#5ce0b8",
                                  fontsize=7, va="center", ha="left", clip_on=False,
                                  bbox=dict(facecolor="#152131", edgecolor=color, boxstyle="round,pad=0.20", alpha=.97, linewidth=.8), zorder=7)
                self._badge_artists.append(txt_obj)

        self._relayout_labels_and_ticks()
        ax.set_title(f"{self.symbol} Perpetual • {tf} • {a['bias']} • {a['price']:,.1f}", color="#eef4fa", fontsize=11, fontweight="bold", pad=10)
        ax.tick_params(colors="#a7bdd1", labelsize=9)
        self.fig.subplots_adjust(left=0.03, right=0.73, top=0.92, bottom=0.11)
        self.canvas.draw()
        self.report()

    def report(self):
        if not self.data or not self.snap:
            return
        tf = self.tf.get()
        a = self.data[tf]
        price = float(self.snap["price"])
        mtf = build_mtf_levels(self.data, price)
        plan = trade_plan(self.data["15m"])
        rows = []

        def section(title):
            rows.append((title, "section"))

        def line(text, tag="value"):
            rows.append((text, tag))

        def zone_line(prefix, z, tag):
            distance = (float(z["mid"]) / price - 1.0) * 100.0
            rows.append((f"{prefix} {nfmt(z['low'])}–{nfmt(z['high'])}  {distance:+.2f}%  {z['grade']}  {z['tf_label']} (S:{z['score']})", tag))

        section("MARKET")
        bias_tag = "bull" if a["bias"] == "BULLISH" else ("bear" if a["bias"] == "BEARISH" else "warn")
        funding_val = float(self.snap.get("funding", 0.0)) * 100.0
        oi_val = float(self.snap.get("oi", 0.0))
        fund_tag = "bull" if funding_val > 0.02 else ("bear" if funding_val < -0.02 else "value")
        line(f"{self.symbol}  {nfmt(price)} USDT  •  {tf}", "major")
        line(f"{a['bias']}  |  {a['structure']}", bias_tag)
        line(f"Funding {funding_val:+.4f}%  |  OI {oi_val:,.0f}", fund_tag)

        section("MULTI-TF BIAS (1M / 5M / 15M / 1H / 4H / 1D)")
        for t_item in TIMEFRAMES:
            b_val = self.data[t_item]["bias"]
            b_tag = "bull" if b_val == "BULLISH" else ("bear" if b_val == "BEARISH" else "warn")
            line(f"{t_item:<4} {b_val}", b_tag)

        section("TREND")
        e20, e50, atr = float(a["ema20"]), float(a["ema50"]), float(a["atr"])
        line(f"EMA20 {nfmt(e20)}  |  EMA50 {nfmt(e50)}  |  ATR {nfmt(atr)}")

        section("SUPPLY ZONES  •  RESISTANCE")
        supply = sorted(
            [z for z in mtf if z["kind"] == "Resistance" and z["mid"] >= price - atr * 0.20],
            key=lambda z: (z["distance"], -z["score"]),
        )[:3]
        if supply:
            for z in supply:
                tag = "major" if z["grade"] == "MAJOR" else ("bear" if z["grade"] == "STRONG" else "value")
                zone_line("S", z, tag)
        else:
            line("No confirmed supply zone nearby", "muted")

        section("DEMAND ZONES  •  SUPPORT")
        demand_pool = [z for z in mtf if z["kind"] == "Support"]
        if len(demand_pool) < 3:
            for t_name, res_item in self.data.items():
                for z in res_item.get("supports", []):
                    demand_pool.append({
                        "kind": "Support",
                        "mid": float(z["mid"]),
                        "low": float(z["low"]),
                        "high": float(z["high"]),
                        "timeframes": [t_name],
                        "tf_label": t_name,
                        "touches": int(z["touches"]),
                        "score": int(z["strength"]),
                        "grade": z["grade"],
                        "distance": abs(float(z["mid"]) - price),
                    })
        demand = sorted(
            [z for z in demand_pool if z["mid"] <= price + max(atr * 2.0, price * 0.02)],
            key=lambda z: (z["distance"], -z["score"]),
        )[:3]
        if len(demand) < 3:
            extra_demand = sorted(
                [z for z in demand_pool if z not in demand],
                key=lambda z: (z["distance"], -z["score"]),
            )
            demand = (demand + extra_demand)[:3]
        if demand:
            for z in demand:
                tag = "major" if z["grade"] == "MAJOR" else ("bull" if z["grade"] == "STRONG" else "value")
                zone_line("D", z, tag)
        else:
            line("No confirmed demand zone nearby", "warn")

        section("15M TRADE PLAN")
        side = plan["side"]
        side_tag = "bull" if "LONG" in side else ("bear" if "SHORT" in side else "warn")
        line(f"{side}  |  {plan['status']}", side_tag)
        if plan.get("entry"):
            line(f"TRIGGER ZONE  {nfmt(plan['entry'][0])} – {nfmt(plan['entry'][1])}", "value")
        if plan.get("sl") is not None:
            line(f"INVALIDATION / SL  {nfmt(plan['sl'])}", "bear")
            targets = plan.get("tps", [])
            if targets:
                line("TARGETS  " + " / ".join(nfmt(v) for v in targets[:3]), "bull")
        else:
            line(plan.get("note", "Wait for a confirmed setup"), "muted")

        section("MULTI-TF EMA20/50 BACKTEST")
        line("TF    Win%   PF     Net%    Trades", "label")
        any_bt = False
        for t_item in TIMEFRAMES:
            b_item = self.backtests.get(t_item)
            if b_item and b_item.get("n", 0) > 0:
                any_bt = True
                pf_s = "∞" if not np.isfinite(b_item["pf"]) else f"{b_item['pf']:.2f}"
                r_tag = "bull" if b_item["net"] >= 0 else "bear"
                line(f"{t_item:<5} {b_item['win']:>4.0f}%  {pf_s:>5}  {b_item['net']:>+6.1f}%  {b_item['n']:>5}", r_tag)
        if not any_bt:
            line("No closed backtest signals", "muted")

        section("LIQUIDITY & POOLS")
        high_sweep = "High sweep active" if a["sweep_high"] else "No high sweep"
        low_sweep = "Low sweep active" if a["sweep_low"] else "No low sweep"
        line(f"{high_sweep}  |  {low_sweep}", "warn" if a["sweep_high"] or a["sweep_low"] else "muted")
        bsl_list = a.get("bsl", [])[:2]
        ssl_list = a.get("ssl", [])[:2]
        if bsl_list:
            for b_item in bsl_list:
                b_dist = (float(b_item["mid"]) / price - 1.0) * 100.0
                line(f"BSL  {nfmt(b_item['mid'])} ({b_dist:+.2f}%)  Touches:{b_item['touches']}", "bear")
        else:
            line("No nearby BSL pool", "muted")
        if ssl_list:
            for s_item in ssl_list:
                s_dist = (float(s_item["mid"]) / price - 1.0) * 100.0
                line(f"SSL  {nfmt(s_item['mid'])} ({s_dist:+.2f}%)  Touches:{s_item['touches']}", "bull")
        else:
            line("No nearby SSL pool", "muted")

        section("RECENT SAVED ALERTS")
        if self.saved_alerts:
            for ts_s, sym_s, tf_s, pr_s, at_s in self.saved_alerts[:6]:
                short_t = ts_s.split(" ")[-1]
                r_tag = "bull" if "LONG" in at_s or "Support" in at_s else ("bear" if "SHORT" in at_s or "Resistance" in at_s else "warn")
                line(f"[{short_t}] {sym_s} {tf_s} @ {nfmt(pr_s)} — {at_s}", r_tag)
        else:
            line("No new alerts logged yet", "muted")
        line(f"Log file: {os.path.basename(ALERT_LOG_FILE)}", "muted")
        line("Public Binance data • No account access • No orders placed", "muted")

        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        for text_value, tag in rows:
            self.txt.insert("end", text_value + "\n", tag)
        self.txt.configure(state="disabled")
        self.txt.yview_moveto(0)


if __name__ == "__main__":
    root = tk.Tk()
    app = Detector(root)
    root.mainloop()

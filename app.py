import os
import csv
from datetime import datetime
from flask import Flask, jsonify, request, send_from_directory
import requests
import pandas as pd
import numpy as np

SPOT_BASES = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
]
FAPI_BASE = "https://fapi.binance.com"

ALLOWED_SYMBOLS = ("BTCUSDT", "ETHUSDT", "AVAXUSDT", "XAUUSDT")
TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ALERT_LOG_FILE = os.path.join(BASE_DIR, "alerts_log.csv")

app = Flask(__name__, static_folder=os.path.join(BASE_DIR, "static"), static_url_path="/static")
S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 AI-Level-Detector-PWA/1.0"})

CANDLE_CACHE = {}
LAST_TRIGGER_KEY = None


def get_json_from_bases(bases, path, params=None, timeout=12):
    last_err = None
    for base in bases:
        try:
            r = S.get(base + path, params=params, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_err = e
    raise last_err if last_err else RuntimeError(f"Failed request for {path}")


def get_live_price(symbol):
    try:
        data = get_json_from_bases(SPOT_BASES, "/api/v3/ticker/price", {"symbol": symbol}, timeout=10)
        if isinstance(data, dict) and "price" in data:
            return float(data["price"])
    except Exception:
        pass

    try:
        r = S.get(FAPI_BASE + "/fapi/v1/ticker/price", params={"symbol": symbol}, timeout=10)
        r.raise_for_status()
        return float(r.json()["price"])
    except Exception:
        key_15m = (symbol, "15m")
        cached = CANDLE_CACHE.get(key_15m)
        if cached is not None and not cached.empty:
            return float(cached["close"].iloc[-1])
        raise RuntimeError(f"Unable to fetch live price for {symbol}")


def get_futures_metrics(symbol):
    funding = 0.0
    oi = 0.0
    try:
        prem = S.get(FAPI_BASE + "/fapi/v1/premiumIndex", params={"symbol": symbol}, timeout=8)
        prem.raise_for_status()
        funding = float(prem.json().get("lastFundingRate", 0.0) or 0.0)
    except Exception:
        funding = 0.0

    try:
        o_res = S.get(FAPI_BASE + "/fapi/v1/openInterest", params={"symbol": symbol}, timeout=8)
        o_res.raise_for_status()
        oi = float(o_res.json().get("openInterest", 0.0) or 0.0)
    except Exception:
        oi = 0.0

    return funding, oi


def fetch_klines(symbol, tf, limit=600):
    names = ["ot", "open", "high", "low", "close", "volume", "ct", "qv", "trades", "taker_buy", "taker_qv", "ignore"]
    req_limit = min(1000, int(limit))
    try:
        raw = get_json_from_bases(SPOT_BASES, "/api/v3/klines", {"symbol": symbol, "interval": tf, "limit": req_limit}, timeout=12)
    except Exception:
        r = S.get(FAPI_BASE + "/fapi/v1/klines", params={"symbol": symbol, "interval": tf, "limit": req_limit}, timeout=12)
        r.raise_for_status()
        raw = r.json()

    if not raw:
        return pd.DataFrame(columns=names + ["time"])
    d = pd.DataFrame(raw, columns=names)
    d = d.drop_duplicates(subset=["ot"]).sort_values("ot").reset_index(drop=True)
    for c in ["open", "high", "low", "close", "volume"]:
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d["time"] = pd.to_datetime(d["ot"], unit="ms", utc=True).dt.tz_convert(None)
    return d


def get_candles(symbol, tf, limit=600):
    key = (symbol, tf)
    cached = CANDLE_CACHE.get(key)
    try:
        if cached is not None and len(cached) >= min(limit, 200):
            recent = fetch_klines(symbol, tf, limit=80)
            if not recent.empty:
                merged = pd.concat([cached, recent], ignore_index=True)
                merged = merged.drop_duplicates(subset=["ot"], keep="last").sort_values("ot").tail(limit).reset_index(drop=True)
                CANDLE_CACHE[key] = merged
                return merged.copy()
        d = fetch_klines(symbol, tf, limit=limit)
        if not d.empty:
            CANDLE_CACHE[key] = d.tail(limit).reset_index(drop=True)
        return d.copy()
    except Exception:
        if cached is not None and not cached.empty:
            return cached.copy()
        return pd.DataFrame(columns=["ot", "open", "high", "low", "close", "volume", "time"])


def indicators(d):
    d = d.copy()
    d["ema20"] = d.close.ewm(span=20, adjust=False).mean()
    d["ema50"] = d.close.ewm(span=50, adjust=False).mean()
    prev = d.close.shift(1)
    tr = pd.concat([d.high - d.low, (d.high - prev).abs(), (d.low - prev).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(14).mean()
    return d


def confirmed_pivots(d, left=3, right=3):
    highs, lows = [], []
    h, l = d.high.to_numpy(), d.low.to_numpy()
    last_closed = len(d) - 2
    for i in range(left, last_closed - right + 1):
        hw, lw = h[i - left:i + right + 1], l[i - left:i + right + 1]
        if h[i] == hw.max() and np.count_nonzero(hw == h[i]) == 1:
            highs.append({"i": i, "p": float(h[i])})
        if l[i] == lw.min() and np.count_nonzero(lw == l[i]) == 1:
            lows.append({"i": i, "p": float(l[i])})
    return highs, lows


def analyze_tf(d, live_price, tf):
    if d is None or len(d) < 12:
        return {
            "bias": "NEUTRAL / MIXED", "structure": "Insufficient data",
            "price": live_price, "atr": live_price * 0.001,
            "zones": [], "supports": [], "resistances": [], "candles": []
        }
    d = indicators(d)
    closed, prev_closed = d.iloc[-2], d.iloc[-3]
    atr = float(closed.atr) if pd.notna(closed.atr) else float((d.high - d.low).tail(14).mean())
    atr = max(atr, live_price * 0.0005)
    highs, lows = confirmed_pivots(d, left=3, right=3)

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

    zones = []
    for p in highs[-15:]:
        hi = p["p"]
        lo = max(0.0, hi - max(atr * 0.25, live_price * 0.0003))
        zones.append({"kind": "Resistance", "low": lo, "high": hi, "mid": (lo + hi) / 2, "strength": 72, "touches": 2, "atr": atr})
    for p in lows[-15:]:
        lo = p["p"]
        hi = lo + max(atr * 0.25, live_price * 0.0003)
        zones.append({"kind": "Support", "low": lo, "high": hi, "mid": (lo + hi) / 2, "strength": 72, "touches": 2, "atr": atr})

    supports = sorted([z for z in zones if z["kind"] == "Support" and z["mid"] <= live_price * 1.02], key=lambda z: abs(live_price - z["mid"]))[:4]
    resistances = sorted([z for z in zones if z["kind"] == "Resistance" and z["mid"] >= live_price * 0.98], key=lambda z: abs(live_price - z["mid"]))[:4]

    recent_candles = [
        {"open": float(r.open), "high": float(r.high), "low": float(r.low), "close": float(r.close)}
        for _, r in d.tail(120).iterrows()
    ]
    return {
        "bias": bias, "structure": structure, "price": live_price, "atr": atr,
        "supports": supports, "resistances": resistances, "zones": supports + resistances,
        "df_last2": (d.iloc[-2],), "candles": recent_candles
    }


def build_mtf_levels(tf_map, live_price):
    out = []
    for tf, res in tf_map.items():
        for z in res.get("zones", []):
            grade = "MAJOR" if tf in ("4h", "1d") else ("STRONG" if tf in ("1h", "15m") else "NORMAL")
            out.append({
                "kind": z["kind"], "low": z["low"], "high": z["high"], "mid": z["mid"],
                "tf_label": tf, "grade": grade, "distance": abs(z["mid"] - live_price)
            })
    return sorted(out, key=lambda x: x["distance"])


def trade_plan_15m(a):
    if not a.get("df_last2"):
        return {"side": "WAIT", "status": "NO DATA", "sl": None, "tps": []}
    p, atr = a["price"], a["atr"]
    bar = a["df_last2"][0]
    if a["bias"] == "BEARISH" and a["resistances"]:
        z = a["resistances"][0]
        lo, hi = z["low"] - 0.12 * atr, z["high"] + 0.12 * atr
        reject = float(bar.high) >= lo and float(bar.close) < float(bar.open) and float(bar.close) < z["mid"]
        if lo <= p <= hi and reject:
            entry = (lo + hi) / 2
            sl = hi + 0.45 * atr
            risk = sl - entry
            return {"side": "SHORT", "status": "CONFIRMED REJECTION", "sl": sl, "tps": [entry - risk, entry - 1.5 * risk, entry - 2 * risk]}
        return {"side": "SHORT WATCH", "status": "WAIT FOR RETEST", "sl": None, "tps": []}
    if a["bias"] == "BULLISH" and a["supports"]:
        z = a["supports"][0]
        lo, hi = z["low"] - 0.12 * atr, z["high"] + 0.12 * atr
        reject = float(bar.low) <= hi and float(bar.close) > float(bar.open) and float(bar.close) > z["mid"]
        if lo <= p <= hi and reject:
            entry = (lo + hi) / 2
            sl = lo - 0.45 * atr
            risk = entry - sl
            return {"side": "LONG", "status": "CONFIRMED REJECTION", "sl": sl, "tps": [entry + risk, entry + 1.5 * risk, entry + 2 * risk]}
        return {"side": "LONG WATCH", "status": "WAIT FOR RETEST", "sl": None, "tps": []}
    return {"side": "WAIT", "status": "NO SETUP", "sl": None, "tps": []}


def log_alert_if_new(symbol, price, plan):
    global LAST_TRIGGER_KEY
    if plan.get("side") in ("LONG", "SHORT") and "CONFIRMED" in plan.get("status", ""):
        key = (symbol, plan["side"], round(float(price), 2))
        if key != LAST_TRIGGER_KEY:
            LAST_TRIGGER_KEY = key
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            exists = os.path.exists(ALERT_LOG_FILE) and os.path.getsize(ALERT_LOG_FILE) > 0
            detail = f"15m {plan['side']} ENTRY @ {price:.2f}"
            with open(ALERT_LOG_FILE, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if not exists:
                    w.writerow(["timestamp", "symbol", "tf", "price", "detail"])
                w.writerow([now_s, symbol, "15m", f"{price:.4f}", detail])


def recent_alerts(limit=10):
    if not os.path.exists(ALERT_LOG_FILE):
        return []
    rows = []
    with open(ALERT_LOG_FILE, "r", encoding="utf-8") as f:
        r = csv.DictReader(f)
        for row in r:
            rows.append(row)
    return list(reversed(rows))[:limit]


@app.route("/")
def root():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/market")
def api_market():
    sym = request.args.get("symbol", "BTCUSDT").upper()
    if sym not in ALLOWED_SYMBOLS:
        sym = "BTCUSDT"

    try:
        live_price = get_live_price(sym)
        funding, oi = get_futures_metrics(sym)

        tf_map = {}
        limits = {"1m": 300, "5m": 300, "15m": 300, "1h": 500, "4h": 400, "1d": 250}
        for tf in TIMEFRAMES:
            tf_map[tf] = analyze_tf(get_candles(sym, tf, limit=limits[tf]), live_price, tf)

        plan15 = trade_plan_15m(tf_map["15m"])
        log_alert_if_new(sym, live_price, plan15)

        clean_tfs = {}
        for tf, res in tf_map.items():
            clean_tfs[tf] = {k: v for k, v in res.items() if k != "df_last2"}

        return jsonify({
            "symbol": sym,
            "price": live_price,
            "funding": funding,
            "oi": oi,
            "updated": datetime.now().strftime("%H:%M:%S"),
            "timeframes": clean_tfs,
            "mtf_levels": build_mtf_levels(tf_map, live_price),
            "plan_15m": plan15,
            "alerts": recent_alerts(10),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)

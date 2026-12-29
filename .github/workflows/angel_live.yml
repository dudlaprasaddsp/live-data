import html
import io
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
import requests
import yfinance as yf

try:
    os.makedirs("/tmp/yfinance_tz", exist_ok=True)
    yf.set_tz_cache_location("/tmp/yfinance_tz")
except Exception:
    pass

IST = timezone(timedelta(hours=5, minutes=30))
L52_FILE = Path("levels_52w.json")
STATE_FILE = Path("alerts_state.json")

STATIC_ASSETS = {
    "Nifty 50": ("^NSEI", "INDEX", ""),
    "Nifty Bank": ("^NSEBANK", "INDEX", ""),
    "SENSEX": ("^BSESN", "INDEX", ""),
    "S&P 500": ("^GSPC", "GLOBAL", ""),
    "NASDAQ": ("^IXIC", "GLOBAL", ""),
    "Dow Jones": ("^DJI", "GLOBAL", ""),
    "Gold": ("GC=F", "COMMODITY", ""),
    "Crude Oil": ("CL=F", "COMMODITY", ""),
    "USD/INR": ("INR=X", "FOREX", ""),
    "BTC": ("BTC-USD", "CRYPTO", ""),
    "ETH": ("ETH-USD", "CRYPTO", ""),
    "SOL": ("SOL-USD", "CRYPTO", ""),
    "BNB": ("BNB-USD", "CRYPTO", ""),
    "XRP": ("XRP-USD", "CRYPTO", ""),
    "DOGE": ("DOGE-USD", "CRYPTO", ""),
    "ADA": ("ADA-USD", "CRYPTO", ""),
    "AVAX": ("AVAX-USD", "CRYPTO", ""),
    "LINK": ("LINK-USD", "CRYPTO", ""),
    "DOT": ("DOT-USD", "CRYPTO", ""),
    "SHIB": ("SHIB-USD", "CRYPTO", ""),
    "LTC": ("LTC-USD", "CRYPTO", ""),
    "TRX": ("TRX-USD", "CRYPTO", ""),
}

BSE_STOCKS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "ITC", "LT", "BAJFINANCE", "HINDUNILVR", "KOTAKBANK", "AXISBANK", "MARUTI",
    "SUNPHARMA", "TITAN", "ULTRACEMCO", "NTPC", "POWERGRID", "M&M",
    "TATASTEEL", "HCLTECH", "WIPRO", "ADANIPORTS", "BAJAJFINSV", "ASIANPAINT",
    "NESTLEIND", "JSWSTEEL", "TECHM", "INDUSINDBK", "BEL", "TRENT", "INDIGO",
    "PGHH", "GILLETTE", "COLPAL", "TIPSMUSIC", "KSOLVES", "BHEL", "HAL",
    "MAZDOCK", "COCHINSHIP", "RVNL", "IRFC", "PAYTM", "NYKAA",
]

FALLBACK_NSE = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "ITC", "LT", "BAJFINANCE", "HINDUNILVR", "KOTAKBANK", "AXISBANK", "MARUTI",
    "SUNPHARMA", "TITAN", "ULTRACEMCO", "NTPC", "POWERGRID", "M&M",
    "TATASTEEL", "HCLTECH", "WIPRO", "ADANIPORTS", "ADANIENT", "BAJAJFINSV",
    "ASIANPAINT", "JSWSTEEL", "TECHM", "BEL", "TRENT", "HAL", "RVNL", "IRFC",
]

LARGE_CAP_SET = set(FALLBACK_NSE[:30])


def clean_num(val, default=0.0, ndigits=2):
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return default
        return round(f, ndigits)
    except Exception:
        return default


def load_json(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def save_json(path, obj):
    path.write_text(
        json.dumps(obj, separators=(",", ":"), allow_nan=False),
        encoding="utf-8",
    )


def get_nse_symbols():
    url = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        if r.status_code == 200 and "SYMBOL" in r.text:
            df = pd.read_csv(io.StringIO(r.text))
            syms = [str(s).strip() for s in df["SYMBOL"].dropna().tolist() if str(s).strip()]
            if syms:
                return syms
    except Exception:
        pass
    return FALLBACK_NSE


def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50.0
    delta = closes.diff().dropna()
    gain = float(delta.clip(lower=0).rolling(period).mean().iloc[-1])
    loss = float((-delta.clip(upper=0)).rolling(period).mean().iloc[-1])
    if math.isnan(gain) or math.isnan(loss) or loss == 0:
        return 100.0 if (not math.isnan(gain) and gain > 0) else 50.0
    return clean_num(100 - (100 / (1 + gain / loss)), 50.0, 1)


def refresh_52w_cache(meta_list, today_str):
    cached = load_json(L52_FILE, {"date": "", "levels": {}})
    if cached.get("date") == today_str and len(cached.get("levels", {})) > 50:
        return cached["levels"]

    levels = dict(cached.get("levels", {}))
    tickers = [m[0] for m in meta_list]
    chunk_size = 200
    for i in range(0, len(tickers), chunk_size):
        chunk = tickers[i : i + chunk_size]
        try:
            data = yf.download(
                chunk,
                period="1y",
                interval="1wk",
                group_by="ticker",
                progress=False,
                threads=True,
                auto_adjust=False,
            )
            if data is None or data.empty:
                continue
            is_multi = isinstance(data.columns, pd.MultiIndex)
            for tk in chunk:
                try:
                    df = data[tk] if is_multi else data
                    if df is None or df.empty or "High" not in df.columns:
                        continue
                    h52 = clean_num(df["High"].dropna().max(), 0.0, 2)
                    l52 = clean_num(df["Low"].dropna().min(), 0.0, 2)
                    if h52 > 0 and l52 > 0:
                        levels[tk] = [h52, l52]
                except Exception:
                    continue
        except Exception:
            continue

    if levels:
        save_json(L52_FILE, {"date": today_str, "levels": levels})
    return levels


def build_row(ticker, name, sector, cap, df, l52_map):
    if df is None or df.empty or "Close" not in df.columns:
        return None
    df = df.dropna(subset=["Close"])
    if df.empty or len(df) < 2:
        return None

    close = df["Close"].astype(float)
    high = df["High"].fillna(close).astype(float)
    low = df["Low"].fillna(close).astype(float)
    open_ = df["Open"].fillna(close).astype(float)
    vol = df["Volume"].fillna(0).astype(float) if "Volume" in df.columns else pd.Series([0.0] * len(df))

    ltp = clean_num(close.iloc[-1])
    prev = clean_num(close.iloc[-2]) if len(close) >= 2 else ltp
    if ltp <= 0 or prev <= 0:
        return None

    pct = clean_num(((ltp - prev) / prev) * 100, 0.0, 2)
    day_o = clean_num(open_.iloc[-1], ltp)
    day_h = clean_num(high.iloc[-1], max(ltp, day_o))
    day_l = clean_num(low.iloc[-1], min(ltp, day_o))
    day_v = int(clean_num(vol.iloc[-1], 0.0, 0))

    prev_h = clean_num(high.iloc[-2], day_h)
    prev_l = clean_num(low.iloc[-2], day_l)
    pp = clean_num((prev_h + prev_l + prev) / 3.0)
    r1 = clean_num((2 * pp) - prev_l)
    s1 = clean_num((2 * pp) - prev_h)

    avg_vol = clean_num(vol.iloc[:-1].tail(20).mean(), 0.0, 2) if len(vol) > 1 else 0.0
    vol_ratio = clean_num(day_v / avg_vol, 1.0, 2) if avg_vol > 0 else 1.0

    tr = (high - low).abs().dropna()
    atr = clean_num(tr.tail(14).mean(), 0.0, 4) if len(tr) > 0 else 0.0
    atr_pct = clean_num((atr / ltp) * 100, 0.0, 2) if ltp > 0 else 0.0

    rsi = calc_rsi(close)
    vwap_side = "ABOVE" if ltp >= pp else "BELOW"

    ema20_s = close.ewm(span=20, adjust=False).mean()
    ema50_s = close.ewm(span=50, adjust=False).mean()
    ema20 = clean_num(ema20_s.iloc[-1], ltp)
    ema_trend = "UP" if ltp >= ema20 else "DOWN"
    ema_cross = ""
    if len(close) >= 50:
        d_prev = float(ema20_s.iloc[-2] - ema50_s.iloc[-2])
        d_curr = float(ema20_s.iloc[-1] - ema50_s.iloc[-1])
        if d_prev <= 0 and d_curr > 0:
            ema_cross = "BULL"
        elif d_prev >= 0 and d_curr < 0:
            ema_cross = "BEAR"

    lv = l52_map.get(ticker)
    if lv and len(lv) == 2:
        h52 = max(clean_num(lv[0], day_h), day_h)
        l52 = min(clean_num(lv[1], day_l), day_l)
    else:
        h52 = clean_num(high.max(), day_h)
        l52 = clean_num(low.min(), day_l)
    near_52h = bool(h52 > l52 and ltp >= h52 * 0.97)
    near_52l = bool(h52 > l52 and ltp <= l52 * 1.03)

    strength = clean_num(pct * (1 + min(vol_ratio, 5) * 0.25), 0.0, 1)
    conf = 50
    if abs(pct) >= 1.5:
        conf += 15
    if vol_ratio >= 1.5:
        conf += 15
    if (pct > 0 and rsi > 55 and vwap_side == "ABOVE") or (pct < 0 and rsi < 45 and vwap_side == "BELOW"):
        conf += 15
    if ema_cross == "BULL" and pct > 0:
        conf += 5
    elif ema_cross == "BEAR" and pct < 0:
        conf += 5
    conf = max(0, min(100, int(conf)))

    spike = bool(vol_ratio >= 2.0 or abs(pct) >= 4.0)
    ob_zone = f"{clean_num(min(day_o, ltp))} - {clean_num(max(day_o, ltp))}"

    return {
        "name": name,
        "sector": sector,
        "cap": cap,
        "ltp": ltp,
        "pct": pct,
        "day_o": day_o,
        "day_h": day_h,
        "day_l": day_l,
        "day_v": day_v,
        "strength": strength,
        "conf": conf,
        "vol_ratio": vol_ratio,
        "atr_pct": atr_pct,
        "rsi": rsi,
        "vwap_side": vwap_side,
        "ema_trend": ema_trend,
        "ema_cross": ema_cross,
        "h52": h52,
        "l52": l52,
        "near_52h": near_52h,
        "near_52l": near_52l,
        "ob_zone": ob_zone,
        "s1": s1,
        "pp": pp,
        "r1": r1,
        "spike": spike,
    }


def fetch_batch(ticker_meta, l52_map, chunk_size=120):
    rows = []
    for i in range(0, len(ticker_meta), chunk_size):
        chunk = ticker_meta[i : i + chunk_size]
        tickers = [x[0] for x in chunk]
        try:
            data = yf.download(
                tickers,
                period="3mo",
                interval="1d",
                group_by="ticker",
                progress=False,
                threads=True,
                auto_adjust=False,
            )
            if data is None or data.empty:
                continue
            is_multi = isinstance(data.columns, pd.MultiIndex)
            for ticker, name, sector, cap in chunk:
                try:
                    df = data[ticker] if is_multi else data
                    row = build_row(ticker, name, sector, cap, df, l52_map)
                    if row:
                        rows.append(row)
                except Exception:
                    continue
        except Exception:
            continue
    return rows


def send_telegram_digest(rows, today_str, now_ist):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return

    state = load_json(STATE_FILE, {"date": today_str, "sent": []})
    cutoff = (now_ist - timedelta(days=2)).strftime("%Y-%m-%d")
    sent = [k for k in state.get("sent", []) if k.split(":")[-1] >= cutoff]
    sent_set = set(sent)

    lines = []
    new_keys = []
    candidates = [r for r in rows if r["sector"] in ("NSE", "BSE", "CRYPTO")]

    hc_spikes = sorted(
        [r for r in candidates if r["conf"] >= 80 and r["spike"]],
        key=lambda x: abs(x["pct"]),
        reverse=True,
    )
    for r in hc_spikes[:8]:
        k = f"HC:{r['name']}:{today_str}"
        if k not in sent_set:
            icon = "🟢" if r["pct"] >= 0 else "🔴"
            cur = "$" if r["sector"] == "CRYPTO" else "₹"
            lines.append(f"{icon} <b>{html.escape(r['name'])}</b> ({r['sector']}) {cur}{r['ltp']} ({r['pct']:+.2f}%) · C:{r['conf']} · V:{r['vol_ratio']}x")
            new_keys.append(k)

    crosses = [r for r in candidates if r.get("ema_cross")]
    for r in crosses[:6]:
        k = f"EMAX:{r['ema_cross']}:{r['name']}:{today_str}"
        if k not in sent_set:
            arrow = "⬆️ Golden" if r["ema_cross"] == "BULL" else "⬇️ Death"
            lines.append(f"{arrow} EMA20/50: <b>{html.escape(r['name'])}</b> ({r['pct']:+.2f}%)")
            new_keys.append(k)

    b52 = sorted(
        [r for r in candidates if r["sector"] in ("NSE", "BSE") and r["ltp"] >= r["h52"] * 0.995 and r["pct"] >= 2],
        key=lambda x: x["pct"],
        reverse=True,
    )
    for r in b52[:5]:
        k = f"52H:{r['name']}:{today_str}"
        if k not in sent_set:
            lines.append(f"🚀 52W High: <b>{html.escape(r['name'])}</b> ₹{r['ltp']} ({r['pct']:+.2f}%)")
            new_keys.append(k)

    if not lines:
        return

    msg = f"<b>⚡ Vara Live Alerts — {html.escape(now_ist.strftime('%d %b, %I:%M %p IST'))}</b>\n\n" + "\n".join(lines[:15])
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": msg,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        if resp.status_code == 200:
            sent.extend(new_keys)
            save_json(STATE_FILE, {"date": today_str, "sent": sent[-400:]})
    except Exception:
        pass


def main():
    now_ist = datetime.now(IST)
    today_str = now_ist.strftime("%Y-%m-%d")

    meta_list = []
    for name, (ticker, sector, cap) in STATIC_ASSETS.items():
        meta_list.append((ticker, name, sector, cap))

    for sym in get_nse_symbols():
        cap = "LARGE CAP" if sym in LARGE_CAP_SET else "MID CAP"
        meta_list.append((f"{sym}.NS", sym, "NSE", cap))

    for sym in BSE_STOCKS:
        cap = "LARGE CAP" if sym in LARGE_CAP_SET else "MID CAP"
        meta_list.append((f"{sym}.BO", f"{sym} (BSE)", "BSE", cap))

    l52_map = refresh_52w_cache(meta_list, today_str)
    rows = fetch_batch(meta_list, l52_map, chunk_size=120)

    non_index = [r for r in rows if r["sector"] != "INDEX"]
    bullish = sum(1 for r in non_index if r["strength"] > 0)
    bearish = sum(1 for r in non_index if r["strength"] < 0)

    now_label = now_ist.strftime("%d %b %Y, %I:%M %p IST")
    output = {
        "updated_at": now_label,
        "updated_ts": int(time.time()),
        "breadth": {"bullish": bullish, "bearish": bearish},
        "rows": rows,
    }
    save_json(Path("data.json"), output)
    print(f"Saved {len(rows)} assets to data.json at {now_label}")

    send_telegram_digest(rows, today_str, now_ist)


if __name__ == "__main__":
    main()

import io
import json
import math
from datetime import datetime, timezone, timedelta
import pandas as pd
import requests
import yfinance as yf

IST = timezone(timedelta(hours=5, minutes=30))

# --- 1. INDICES, GLOBAL, COMMODITIES, FOREX, CRYPTO ---
STATIC_ASSETS = {
    # Indian & Global Indices
    "Nifty 50": ("^NSEI", "INDEX", ""),
    "Nifty Bank": ("^NSEBANK", "INDEX", ""),
    "SENSEX": ("^BSESN", "INDEX", ""),
    "S&P 500": ("^GSPC", "GLOBAL", ""),
    "NASDAQ": ("^IXIC", "GLOBAL", ""),
    "Dow Jones": ("^DJI", "GLOBAL", ""),
    # Commodities & Forex
    "Gold": ("GC=F", "COMMODITY", ""),
    "Crude Oil": ("CL=F", "COMMODITY", ""),
    "USD/INR": ("INR=X", "FOREX", ""),
    # Crypto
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

# --- 2. BSE STOCKS (.BO) ---
BSE_STOCKS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "ITC", "LT", "BAJFINANCE", "HINDUNILVR", "KOTAKBANK", "AXISBANK", "MARUTI",
    "SUNPHARMA", "TITAN", "ULTRACEMCO", "NTPC", "POWERGRID", "M&M",
    "TATASTEEL", "HCLTECH", "WIPRO", "ADANIPORTS", "BAJAJFINSV", "ASIANPAINT",
    "NESTLEIND", "JSWSTEEL", "TECHM", "INDUSINDBK", "BEL", "TRENT", "INDIGO",
    "PGHH", "GILLETTE", "COLPAL", "TIPSMUSIC", "KSOLVES", "BHEL", "HAL",
    "MAZDOCK", "COCHINSHIP", "RVNL", "IRFC", "PAYTM", "NYKAA",
]

# Fallback NSE list if NSE CSV download is temporarily blocked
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


def get_nse_symbols():
    url = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, headers=headers, timeout=15)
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
    rs = gain / loss
    return clean_num(100 - (100 / (1 + rs)), 50.0, 1)


def build_row(name, sector, cap, df):
    if df is None or df.empty or "Close" not in df.columns:
        return None
    df = df.dropna(subset=["Close"])
    if df.empty or len(df) < 2:
        return None

    close = df["Close"]
    high = df["High"]
    low = df["Low"]
    open_ = df["Open"]
    vol = df["Volume"].fillna(0) if "Volume" in df.columns else pd.Series([0] * len(df))

    ltp = clean_num(close.iloc[-1])
    prev = clean_num(close.iloc[-2]) if len(close) >= 2 else ltp
    if ltp <= 0 or prev <= 0:
        return None

    pct = clean_num(((ltp - prev) / prev) * 100, 0.0, 2)
    h_val = clean_num(high.iloc[-1], ltp)
    l_val = clean_num(low.iloc[-1], ltp)
    pp = clean_num((h_val + l_val + ltp) / 3.0)
    r1 = clean_num((2 * pp) - l_val)
    s1 = clean_num((2 * pp) - h_val)

    avg_vol = clean_num(vol.iloc[:-1].mean(), 0.0, 2) if len(vol) > 1 else 0.0
    cur_vol = clean_num(vol.iloc[-1], 0.0, 2) if len(vol) > 0 else 0.0
    vol_ratio = clean_num(cur_vol / avg_vol, 1.0, 2) if avg_vol > 0 else 1.0

    tr = (high - low).abs().dropna()
    atr = clean_num(tr.tail(14).mean(), 0.0, 4) if len(tr) > 0 else 0.0
    atr_pct = clean_num((atr / ltp) * 100, 0.0, 2) if ltp > 0 else 0.0

    rsi = calc_rsi(close)
    vwap_side = "ABOVE" if ltp >= pp else "BELOW"
    ema20 = clean_num(close.tail(20).mean(), ltp)
    ema_trend = "UP" if ltp >= ema20 else "DOWN"

    strength = clean_num(pct * (1 + min(vol_ratio, 5) * 0.25), 0.0, 1)
    conf = 50
    if abs(pct) >= 1.5:
        conf += 15
    if vol_ratio >= 1.5:
        conf += 15
    if (pct > 0 and rsi > 55 and vwap_side == "ABOVE") or (pct < 0 and rsi < 45 and vwap_side == "BELOW"):
        conf += 15
    conf = max(0, min(100, int(conf)))

    spike = bool(vol_ratio >= 2.0 or abs(pct) >= 4.0)
    open_val = clean_num(open_.iloc[-1], ltp)
    ob_zone = f"{clean_num(min(open_val, ltp))} - {clean_num(max(open_val, ltp))}"

    return {
        "name": name,
        "sector": sector,
        "cap": cap,
        "ltp": ltp,
        "pct": pct,
        "strength": strength,
        "conf": conf,
        "vol_ratio": vol_ratio,
        "atr_pct": atr_pct,
        "rsi": rsi,
        "vwap_side": vwap_side,
        "ema_trend": ema_trend,
        "ob_zone": ob_zone,
        "s1": s1,
        "pp": pp,
        "r1": r1,
        "spike": spike,
    }


def fetch_batch(ticker_meta, chunk_size=150):
    """ticker_meta: list of (ticker, name, sector, cap)"""
    rows = []
    for i in range(0, len(ticker_meta), chunk_size):
        chunk = ticker_meta[i : i + chunk_size]
        tickers = [x[0] for x in chunk]
        try:
            data = yf.download(
                tickers,
                period="5d",
                interval="1d",
                group_by="ticker",
                progress=False,
                threads=True,
                auto_adjust=False,
            )
            if data is None or data.empty:
                continue
            single = len(tickers) == 1
            for ticker, name, sector, cap in chunk:
                try:
                    df = data if single else data[ticker]
                    row = build_row(name, sector, cap, df)
                    if row:
                        rows.append(row)
                except Exception:
                    continue
        except Exception:
            continue
    return rows


def main():
    meta_list = []

    # 1. Static (Indices, Global, Commodity, Forex, Crypto)
    for name, (ticker, sector, cap) in STATIC_ASSETS.items():
        meta_list.append((ticker, name, sector, cap))

    # 2. NSE Stocks (.NS)
    nse_syms = get_nse_symbols()
    for sym in nse_syms:
        cap = "LARGE CAP" if sym in LARGE_CAP_SET else "MID CAP"
        meta_list.append((f"{sym}.NS", sym, "NSE", cap))

    # 3. BSE Stocks (.BO)
    for sym in BSE_STOCKS:
        cap = "LARGE CAP" if sym in LARGE_CAP_SET else "MID CAP"
        meta_list.append((f"{sym}.BO", f"{sym} (BSE)", "BSE", cap))

    rows = fetch_batch(meta_list, chunk_size=150)

    non_index = [r for r in rows if r["sector"] != "INDEX"]
    bullish = sum(1 for r in non_index if r["strength"] > 0)
    bearish = sum(1 for r in non_index if r["strength"] < 0)

    now_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
    output = {
        "updated_at": now_ist,
        "breadth": {"bullish": bullish, "bearish": bearish},
        "rows": rows,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, separators=(",", ":"), allow_nan=False)

    print(f"Saved {len(rows)} assets to data.json at {now_ist}")


if __name__ == "__main__":
    main()

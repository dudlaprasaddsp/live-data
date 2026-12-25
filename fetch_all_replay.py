import datetime
import json
import os
import yfinance as yf

os.makedirs("history", exist_ok=True)

def safe_name(name):
    return "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name.upper()).strip("_")

def df_to_bars(df, is_intraday=False):
    bars = []
    if df is None or df.empty:
        return bars
    for dt, row in df.dropna(subset=["Close"]).iterrows():
        bars.append({
            "d": dt.strftime("%Y-%m-%d %H:%M") if is_intraday else dt.strftime("%Y-%m-%d"),
            "o": round(float(row["Open"]), 2),
            "h": round(float(row["High"]), 2),
            "l": round(float(row["Low"]), 2),
            "c": round(float(row["Close"]), 2),
            "v": int(row["Volume"]) if row["Volume"] == row["Volume"] else 0,
        })
    return bars

def main():
    if not os.path.exists("data.json"):
        print("data.json not found.")
        return

    with open("data.json", "r", encoding="utf-8") as f:
        data = json.load(f)

    # Pull ALL rows from data.json (all NSE/BSE stocks, indices, crypto, commodities)
    rows = data.get("rows", [])
    index_map = {}

    for r in rows:
        name = (r.get("name") or "").strip()
        sec = (r.get("sector") or "NSE").upper()
        if not name:
            continue

        if name.upper() == "NIFTY 50":
            ticker = "^NSEI"
        elif name.upper() == "NIFTY BANK":
            ticker = "^NSEBANK"
        elif name.upper() == "S&P 500":
            ticker = "^GSPC"
        elif name.upper() == "NASDAQ":
            ticker = "^IXIC"
        elif name.upper() == "GOLD":
            ticker = "GC=F"
        elif name.upper() == "CRUDE OIL":
            ticker = "CL=F"
        elif name.upper() == "USD/INR":
            ticker = "INR=X"
        elif sec == "CRYPTO":
            ticker = f"{name.upper()}-USD"
        elif sec == "BSE":
            ticker = f"{name.upper()}.BO"
        else:
            ticker = f"{name.upper()}.NS"

        fname = safe_name(name) + ".json"
        fpath = os.path.join("history", fname)

        try:
            t = yf.Ticker(ticker)
            # 1h bars (last 60 days for fast size; browser resamples 4h automatically)
            h1 = df_to_bars(t.history(period="60d", interval="1h", auto_adjust=False), is_intraday=True)
            # 1d bars (last 2 years)
            d1 = df_to_bars(t.history(period="2y", interval="1d", auto_adjust=False), is_intraday=False)
            # 1wk bars (last 20 years)
            w1 = df_to_bars(t.history(period="20y", interval="1wk", auto_adjust=False), is_intraday=False)

            if not (h1 or d1 or w1):
                continue

            payload = {"name": name, "ticker": ticker, "1h": h1, "1d": d1, "1w": w1}
            with open(fpath, "w", encoding="utf-8") as out:
                json.dump(payload, out, separators=(",", ":"))
            index_map[name] = f"history/{fname}"
            print(f"OK {name} ({ticker}): 1h={len(h1)}, 1d={len(d1)}, 1w={len(w1)}")
        except Exception as e:
            print(f"SKIP {name} ({ticker}): {e}")

    now_ist = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)
    with open("history/index.json", "w", encoding="utf-8") as f:
        json.dump({
            "updated_at": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
            "count": len(index_map),
            "files": index_map
        }, f, separators=(",", ":"))
    print(f"DONE: Generated {len(index_map)} stock files in history/")

if __name__ == "__main__":
    main()

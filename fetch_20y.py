import datetime
import json
import yfinance as yf

# Add or remove any symbols you want 20 years of history for
SYMBOLS = {
    "Nifty 50": "^NSEI",
    "Nifty Bank": "^NSEBANK",
    "S&P 500": "^GSPC",
    "NASDAQ": "^IXIC",
    "Gold": "GC=F",
    "RELIANCE": "RELIANCE.NS",
    "TCS": "TCS.NS",
    "HDFCBANK": "HDFCBANK.NS",
    "INFY": "INFY.NS",
    "ICICIBANK": "ICICIBANK.NS",
    "SBIN": "SBIN.NS",
    "ITC": "ITC.NS",
    "BTC": "BTC-USD",
    "ETH": "ETH-USD",
    "SOL": "SOL-USD",
}

def main():
    now_ist = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)
    out = {
        "updated_at": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
        "interval": "1wk",
        "period": "20y",
        "symbols": {}
    }

    for name, ticker in SYMBOLS.items():
        try:
            df = yf.Ticker(ticker).history(period="20y", interval="1wk", auto_adjust=False)
            if df is None or df.empty:
                print(f"No data for {name} ({ticker})")
                continue

            bars = []
            for dt, row in df.dropna(subset=["Close"]).iterrows():
                bars.append({
                    "d": dt.strftime("%Y-%m-%d"),
                    "o": round(float(row["Open"]), 2),
                    "h": round(float(row["High"]), 2),
                    "l": round(float(row["Low"]), 2),
                    "c": round(float(row["Close"]), 2),
                    "v": int(row["Volume"]) if row["Volume"] == row["Volume"] else 0,
                })

            out["symbols"][name] = {
                "ticker": ticker,
                "count": len(bars),
                "from": bars[0]["d"] if bars else "",
                "to": bars[-1]["d"] if bars else "",
                "bars": bars,
            }
            print(f"OK: {name} -> {len(bars)} weekly bars ({out['symbols'][name]['from']} to {out['symbols'][name]['to']})")
        except Exception as e:
            print(f"ERROR {name} ({ticker}): {e}")

    with open("history_20y.json", "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    print("SUCCESS: Saved history_20y.json")

if __name__ == "__main__":
    main()

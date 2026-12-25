import datetime
import json
import os

import pyotp
import requests
import yfinance as yf
from SmartApi import SmartConnect

API_KEY = os.environ.get("ANGEL_API_KEY", "").strip()
CLIENT_CODE = os.environ.get("ANGEL_CLIENT_CODE", "").strip()
MPIN = os.environ.get("ANGEL_MPIN", "").strip()
TOTP_SECRET = "".join(os.environ.get("ANGEL_TOTP_SECRET", "").split()).upper()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "@varalivemarket").strip()

# Expand this list anytime with any NSE F&O stock symbol
YF_TICKERS = {
    "Nifty 50": "^NSEI",
    "Nifty Bank": "^NSEBANK",
    "RELIANCE": "RELIANCE.NS",
    "TCS": "TCS.NS",
    "HDFCBANK": "HDFCBANK.NS",
    "ICICIBANK": "ICICIBANK.NS",
    "INFY": "INFY.NS",
    "SBIN": "SBIN.NS",
    "ITC": "ITC.NS",
    "BHARTIARTL": "BHARTIARTL.NS",
    "LT": "LT.NS",
    "AXISBANK": "AXISBANK.NS",
    "KOTAKBANK": "KOTAKBANK.NS",
    "TATAMOTORS": "TATAMOTORS.NS",
    "SUNPHARMA": "SUNPHARMA.NS",
    "MARUTI": "MARUTI.NS",
    "BAJFINANCE": "BAJFINANCE.NS",
    "TITAN": "TITAN.NS",
    "ULTRACEMCO": "ULTRACEMCO.NS",
    "NTPC": "NTPC.NS",
}


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
        timeout=20,
    )
    if not r.ok:
        print(f"TELEGRAM ERROR ({r.status_code}): {r.text}")
        r.raise_for_status()
    print("SUCCESS: Posted to Telegram!")


def calc_order_block_and_score(hist_d, hist_5m):
    """
    Strength Score = (LTP - Today's Open) / Average Daily Range (last 20 sessions)
    Positive = Bullish momentum | Negative = Bearish momentum
    """
    last = hist_d.iloc[-1]
    ltp = float(last["Close"])
    day_open = float(last["Open"])
    day_high = float(last["High"])
    day_low = float(last["Low"])
    vol = int(last["Volume"]) if last["Volume"] == last["Volume"] else 0

    prev = float(hist_d["Close"].iloc[-2]) if len(hist_d) >= 2 else ltp
    pct = ((ltp - prev) / prev * 100.0) if prev else 0.0

    # Normal daily move (20-day average High - Low range)
    ranges = (hist_d["High"] - hist_d["Low"]).tail(20)
    avg_range = float(ranges.mean()) if not ranges.empty and ranges.mean() > 0 else max(day_high - day_low, 0.01)

    # Strength score (Open -> LTP divided by normal daily move)
    strength_score = round((ltp - day_open) / avg_range, 2)

    # Average volume to flag Volume Spikes (>= 1.5x avg)
    avg_vol = float(hist_d["Volume"].tail(20).mean()) if len(hist_d) >= 2 else vol
    vol_ratio = round(vol / avg_vol, 2) if avg_vol > 0 else 1.0
    spike = bool(vol_ratio >= 1.5 and vol > 0)

    # Simple 5-minute Order Block zone detection (last opposite candle before strongest move)
    ob_zone = "—"
    if hist_5m is not None and len(hist_5m) >= 6:
        recent = hist_5m.tail(15)
        if strength_score >= 0:
            # Bullish OB: last red candle low-high
            reds = recent[recent["Close"] < recent["Open"]]
            if not reds.empty:
                c = reds.iloc[-1]
                ob_zone = f"₹{float(c['Low']):,.1f} – ₹{float(c['High']):,.1f}"
        else:
            # Bearish OB: last green candle low-high
            greens = recent[recent["Close"] > recent["Open"]]
            if not greens.empty:
                c = greens.iloc[-1]
                ob_zone = f"₹{float(c['Low']):,.1f} – ₹{float(c['High']):,.1f}"

    return {
        "ltp": round(ltp, 2),
        "open": round(day_open, 2),
        "high": round(day_high, 2),
        "low": round(day_low, 2),
        "vol": vol,
        "vol_ratio": vol_ratio,
        "spike": spike,
        "pct": round(pct, 2),
        "strength": strength_score,
        "side": "BULLISH" if strength_score > 0.1 else ("BEARISH" if strength_score < -0.1 else "CHOP"),
        "ob_zone": ob_zone,
    }


def fetch_all():
    rows = []
    for name, sym in YF_TICKERS.items():
        try:
            t = yf.Ticker(sym)
            hist_d = t.history(period="1mo", interval="1d")
            if hist_d.empty:
                continue
            hist_5m = None
            if not name.startswith("Nifty"):
                try:
                    hist_5m = t.history(period="2d", interval="5m")
                except Exception:
                    hist_5m = None
            metrics = calc_order_block_and_score(hist_d, hist_5m)
            metrics["name"] = name
            rows.append(metrics)
        except Exception as e:
            print(f"Error for {name}: {e}")
    return rows, "Yahoo Finance (OHLCV + 5m OB)"


def main():
    now_ist = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)
    stamp = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    rows, source = fetch_all()
    if not rows:
        raise RuntimeError("No data fetched.")

    stocks = [r for r in rows if not r["name"].startswith("Nifty")]
    bullish = sorted([r for r in stocks if r["strength"] > 0], key=lambda x: x["strength"], reverse=True)
    bearish = sorted([r for r in stocks if r["strength"] < 0], key=lambda x: x["strength"])
    spikes = [r for r in stocks if r["spike"]]

    # Save data.json for GitHub Pages dashboard
    payload = {
        "updated_at": stamp,
        "source": source,
        "breadth": {
            "bullish": len(bullish),
            "bearish": len(bearish),
            "spikes": len(spikes),
        },
        "rows": rows,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print("SUCCESS: Created data.json!")

    # Format Telegram alert
    lines = [f"<b>LIVE STRENGTH & OB SCAN | {stamp}</b>"]
    lines.append(f"Breadth: 🟢 {len(bullish)} Bullish | 🔴 {len(bearish)} Bearish | ⚡ {len(spikes)} Vol Spikes\n")

    if bullish[:5]:
        lines.append("<b>🟢 Top Bullish (Strength Score)</b>")
        for r in bullish[:5]:
            sp = " ⚡" if r["spike"] else ""
            lines.append(f"• <b>{r['name']}</b>: ₹{r['ltp']:,.2f} ({r['pct']:+.2f}%) | Score: <b>{r['strength']:+.2f}</b>{sp}\n  OB Zone: {r['ob_zone']}")

    if bearish[:5]:
        lines.append("\n<b>🔴 Top Bearish (Strength Score)</b>")
        for r in bearish[:5]:
            sp = " ⚡" if r["spike"] else ""
            lines.append(f"• <b>{r['name']}</b>: ₹{r['ltp']:,.2f} ({r['pct']:+.2f}%) | Score: <b>{r['strength']:+.2f}</b>{sp}\n  OB Zone: {r['ob_zone']}")

    lines.append(f"\n<i>Source: {source}. Chart zones only, not real institutional orders.</i>")
    send_telegram("\n".join(lines))


if __name__ == "__main__":
    main()

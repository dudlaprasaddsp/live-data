import datetime
import os

import pyotp
import requests
import yfinance as yf
from SmartApi import SmartConnect

# ---------- SECRETS FROM GITHUB ----------
API_KEY = os.environ.get("ANGEL_API_KEY", "").strip()
CLIENT_CODE = os.environ.get("ANGEL_CLIENT_CODE", "").strip()
MPIN = os.environ.get("ANGEL_MPIN", "").strip()
TOTP_SECRET = "".join(os.environ.get("ANGEL_TOTP_SECRET", "").split()).upper()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "@varastockmarketupdates").strip()

# ---------- TRACKED NSE STOCKS & INDICES ----------
NSE_TOKENS = {
    "Nifty 50": "99926000",
    "Nifty Bank": "99926009",
    "RELIANCE": "2885",
    "TCS": "11536",
    "HDFCBANK": "1333",
    "ICICIBANK": "4963",
    "INFY": "1594",
    "SBIN": "3045",
    "ITC": "1660",
}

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
}


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram secrets missing. Message output:")
        print(message)
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
        timeout=20,
    )
    if not r.ok:
        print(f"Telegram API error ({r.status_code}): {r.text}")
        print(
            "FIX: Open Telegram -> your channel (@varastockmarketupdates) -> "
            "Administrators -> Add @VaraLive_data_bot -> enable 'Post Messages'."
        )
        r.raise_for_status()
    print("Message posted to Telegram successfully!")


def fetch_via_angel():
    """Try Angel One SmartAPI once with a fast 10s timeout."""
    if not (API_KEY and CLIENT_CODE and MPIN and len(TOTP_SECRET) >= 16):
        raise ValueError("Missing Angel One secrets or invalid TOTP secret length.")

    obj = SmartConnect(api_key=API_KEY, timeout=10)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    session = obj.generateSession(CLIENT_CODE, MPIN, totp)

    if not session or not session.get("status"):
        raise RuntimeError(f"Angel One login failed: {session}")

    resp = obj.getMarketData(mode="FULL", exchangeTokens={"NSE": list(NSE_TOKENS.values())})
    if not resp.get("status") or not resp.get("data", {}).get("fetched"):
        raise RuntimeError(f"Angel One data error: {resp}")

    token_to_name = {v: k for k, v in NSE_TOKENS.items()}
    rows = []
    for item in resp["data"]["fetched"]:
        tok = str(item.get("symbolToken", ""))
        name = token_to_name.get(tok, item.get("tradingSymbol", tok))
        rows.append({
            "name": name,
            "ltp": float(item.get("ltp", 0)),
            "high": float(item.get("high", 0)),
            "low": float(item.get("low", 0)),
            "vol": int(item.get("tradeVolume", 0)),
            "pct": float(item.get("percentChange", 0)),
        })

    try:
        obj.terminateSession(CLIENT_CODE)
    except Exception:
        pass

    return rows, "Angel One SmartAPI (Live)"


def fetch_via_yfinance():
    """Fast fallback using Yahoo Finance when Angel One blocks GitHub's cloud IP."""
    rows = []
    for name, sym in YF_TICKERS.items():
        try:
            hist = yf.Ticker(sym).history(period="5d", interval="1d")
            if hist.empty:
                continue
            last = hist.iloc[-1]
            ltp = float(last["Close"])
            prev = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else ltp
            pct = ((ltp - prev) / prev * 100.0) if prev else 0.0
            vol = int(last["Volume"]) if last["Volume"] == last["Volume"] else 0
            rows.append({
                "name": name,
                "ltp": ltp,
                "high": float(last["High"]),
                "low": float(last["Low"]),
                "vol": vol,
                "pct": pct,
            })
        except Exception as e:
            print(f"yfinance error for {name}: {e}")
    return rows, "Yahoo Finance (Fallback — Angel One blocked GitHub IP)"


def main():
    now_ist = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)
    stamp = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    try:
        rows, source = fetch_via_angel()
    except Exception as e:
        print(f"Angel One unreachable from GitHub ({e}). Switching to Yahoo Finance fallback...")
        rows, source = fetch_via_yfinance()

    if not rows:
        raise RuntimeError("No market data fetched from either source.")

    lines = [f"<b>LIVE NSE PULSE | {stamp}</b>\n"]
    for r in rows:
        sign = "+" if r["pct"] >= 0 else ""
        lines.append(
            f"• <b>{r['name']}</b>: ₹{r['ltp']:,.2f} ({sign}{r['pct']:.2f}%)\n"
            f"  H: ₹{r['high']:,.2f} | L: ₹{r['low']:,.2f} | Vol: {r['vol']:,}"
        )

    lines.append(f"\n<i>Source: {source}. Educational only.</i>")
    send_telegram("\n".join(lines))


if __name__ == "__main__":
    main()

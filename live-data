import datetime
import os
import time

import pyotp
import requests
import yfinance as yf
from SmartApi import SmartConnect

# ---------- READ SECRETS FROM GITHUB ----------
API_KEY = os.environ.get("ANGEL_API_KEY", "").strip()
CLIENT_CODE = os.environ.get("ANGEL_CLIENT_CODE", "").strip()
MPIN = os.environ.get("ANGEL_MPIN", "").strip()
TOTP_SECRET = "".join(os.environ.get("ANGEL_TOTP_SECRET", "").split()).upper()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "@varastockmarketupdates").strip()

# ---------- NSE TOKENS (FOR ANGEL ONE) ----------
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

# ---------- YAHOO FINANCE FALLBACK TICKERS ----------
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
        print(message)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
        timeout=20,
    )
    r.raise_for_status()


def fetch_via_angel():
    """Try logging in and fetching live quotes from Angel One SmartAPI."""
    if not (API_KEY and CLIENT_CODE and MPIN and len(TOTP_SECRET) >= 16):
        raise ValueError("Missing Angel One credentials or TOTP secret is shorter than 16 chars.")

    obj = SmartConnect(api_key=API_KEY, timeout=30)
    totp = pyotp.TOTP(TOTP_SECRET).now()

    session = None
    last_err = None
    for attempt in range(2):
        try:
            session = obj.generateSession(CLIENT_CODE, MPIN, totp)
            if session and session.get("status"):
                break
        except Exception as e:
            last_err = e
            print(f"Angel One login attempt {attempt + 1} failed: {e}")
            time.sleep(3)

    if not session or not session.get("status"):
        raise RuntimeError(f"Angel One login failed: {last_err or session}")

    token_list = list(NSE_TOKENS.values())
    resp = obj.getMarketData(mode="FULL", exchangeTokens={"NSE": token_list})
    if not resp.get("status") or not resp.get("data", {}).get("fetched"):
        raise RuntimeError(f"Angel One market data failed: {resp}")

    token_to_name = {v: k for k, v in NSE_TOKENS.items()}
    rows = []
    for item in resp["data"]["fetched"]:
        tok = str(item.get("symbolToken", ""))
        name = token_to_name.get(tok, item.get("tradingSymbol", tok))
        rows.append(
            {
                "name": name,
                "ltp": float(item.get("ltp", 0)),
                "high": float(item.get("high", 0)),
                "low": float(item.get("low", 0)),
                "vol": int(item.get("tradeVolume", 0)),
                "pct": float(item.get("percentChange", 0)),
            }
        )

    try:
        obj.terminateSession(CLIENT_CODE)
    except Exception:
        pass

    return rows, "Angel One SmartAPI (Live)"


def fetch_via_yfinance():
    """Fallback: fetch latest H/L/Vol from Yahoo Finance if Angel One times out."""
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
            rows.append(
                {
                    "name": name,
                    "ltp": ltp,
                    "high": float(last["High"]),
                    "low": float(last["Low"]),
                    "vol": int(last["Volume"]) if last["Volume"] == last["Volume"] else 0,
                    "pct": pct,
                }
            )
        except Exception as e:
            print(f"yfinance error for {name}: {e}")
    return rows, "Yahoo Finance (Fallback — Angel One blocked GitHub IP)"


def main():
    now_ist = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)
    stamp = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    try:
        rows, source = fetch_via_angel()
    except Exception as e:
        print(f"Switching to Yahoo Finance fallback: {e}")
        rows, source = fetch_via_yfinance()

    if not rows:
        raise RuntimeError("Both Angel One and Yahoo Finance returned empty data.")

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

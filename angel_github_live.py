import datetime
import os
import pyotp
import requests
from SmartApi import SmartConnect

# ---------- READ SECRETS FROM GITHUB ----------
API_KEY = os.environ["ANGEL_API_KEY"].strip()
CLIENT_CODE = os.environ["ANGEL_CLIENT_CODE"].strip()
MPIN = os.environ["ANGEL_MPIN"].strip()
TOTP_SECRET = os.environ["ANGEL_TOTP_SECRET"].strip()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "@varastockmarketupdates").strip()

# ---------- NSE TOKENS (CASH & INDICES) ----------
# Format: {"name": "exchange_token"}
# 99926000 = Nifty 50, 99926009 = Nifty Bank (standard NSE index tokens in getMarketData)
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


def main():
    now_ist = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)
    stamp = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    # 1. Auto-login with TOTP
    obj = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    session = obj.generateSession(CLIENT_CODE, MPIN, totp)
    if not session.get("status"):
        raise RuntimeError(f"Angel One login failed: {session}")

    # 2. Fetch live FULL market data (LTP, High, Low, Volume)
    token_list = list(NSE_TOKENS.values())
    resp = obj.getMarketData(mode="FULL", exchangeTokens={"NSE": token_list})
    if not resp.get("status") or not resp.get("data", {}).get("fetched"):
        raise RuntimeError(f"Failed to fetch market data: {resp}")

    # Reverse lookup token -> name
    token_to_name = {v: k for k, v in NSE_TOKENS.items()}

    lines = [f"<b>ANGEL ONE LIVE NSE PULSE | {stamp}</b>\n"]
    for item in resp["data"]["fetched"]:
        tok = str(item.get("symbolToken", ""))
        name = token_to_name.get(tok, item.get("tradingSymbol", tok))
        ltp = float(item.get("ltp", 0))
        high = float(item.get("high", 0))
        low = float(item.get("low", 0))
        vol = int(item.get("tradeVolume", 0))
        pct = float(item.get("percentChange", 0))
        sign = "+" if pct >= 0 else ""

        lines.append(
            f"• <b>{name}</b>: ₹{ltp:,.2f} ({sign}{pct:.2f}%)\n"
            f"  H: ₹{high:,.2f} | L: ₹{low:,.2f} | Vol: {vol:,}"
        )

    lines.append("\n<i>Live feed via Angel One SmartAPI. Educational only.</i>")
    send_telegram("\n".join(lines))

    # 3. Clean logout
    obj.terminateSession(CLIENT_CODE)


if __name__ == "__main__":
    main()

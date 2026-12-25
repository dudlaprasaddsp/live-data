import datetime
import os
import requests
import yfinance as yf

# Markets to scan (India, World, Forex, Crypto)
TICKERS = {
    "Nifty 50": "^NSEI",
    "Sensex": "^BSESN",
    "Nifty Bank": "^NSEBANK",
    "S&P 500": "^GSPC",
    "USD/INR": "INR=X",
    "Bitcoin": "BTC-USD",
}

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def find_order_blocks(df, impulse_mult=1.5):
    """
    Detect recent Bullish and Bearish Order Blocks.
    A move is impulsive if the next candle body is >= impulse_mult * average body.
    """
    if len(df) < 15:
        return None, None

    df = df.copy()
    df["body"] = (df["Close"] - df["Open"]).abs()
    avg_body = df["body"].rolling(10).mean()

    bull_ob = None
    bear_ob = None

    for i in range(10, len(df) - 1):
        prev_open, prev_close = float(df["Open"].iloc[i - 1]), float(df["Close"].iloc[i - 1])
        prev_high, prev_low = float(df["High"].iloc[i - 1]), float(df["Low"].iloc[i - 1])
        curr_open, curr_close = float(df["Open"].iloc[i]), float(df["Close"].iloc[i])
        curr_body = float(df["body"].iloc[i])
        threshold = float(avg_body.iloc[i]) * impulse_mult

        if threshold <= 0:
            continue

        # Bullish OB: Bearish candle followed by strong bullish impulse
        if prev_close < prev_open and curr_close > curr_open and curr_body >= threshold and curr_close > prev_high:
            bull_ob = (prev_low, prev_high, str(df.index[i - 1].date()))

        # Bearish OB: Bullish candle followed by strong bearish impulse
        if prev_close > prev_open and curr_close < curr_open and curr_body >= threshold and curr_close < prev_low:
            bear_ob = (prev_low, prev_high, str(df.index[i - 1].date()))

    return bull_ob, bear_ob


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(message)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"}, timeout=20)


def main():
    today = datetime.date.today().strftime("%d %b %Y")
    lines = [f"<b>ORDER BLOCK SCANNER | {today}</b>\n"]

    for name, sym in TICKERS.items():
        try:
            df = yf.Ticker(sym).history(period="3mo", interval="1d")
            if df.empty:
                continue
            last_price = float(df["Close"].iloc[-1])
            bull_ob, bear_ob = find_order_blocks(df)

            lines.append(f"<b>{name}</b> (CMP: {last_price:,.2f})")
            if bull_ob:
                lines.append(f"  🟢 Bull OB: {bull_ob[0]:,.2f} – {bull_ob[1]:,.2f} ({bull_ob[2]})")
            else:
                lines.append("  🟢 Bull OB: None recent")

            if bear_ob:
                lines.append(f"  🔴 Bear OB: {bear_ob[0]:,.2f} – {bear_ob[1]:,.2f} ({bear_ob[2]})")
            else:
                lines.append("  🔴 Bear OB: None recent")
            lines.append("")
        except Exception as e:
            lines.append(f"<b>{name}</b>: error ({e})\n")

    lines.append("<i>Educational SMC zone scan only — not financial advice.</i>")
    send_telegram("\n".join(lines))


if __name__ == "__main__":
    main()

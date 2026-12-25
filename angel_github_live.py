import datetime
import json
import os

import requests
import yfinance as yf

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "@varalivemarket").strip()
STORE_URL = "https://dudla-2.myshopify.com"

# Format: "NAME": ("YAHOO_SYMBOL", "SECTOR")
YF_TICKERS = {
    "Nifty 50": ("^NSEI", "INDEX"),
    "Nifty Bank": ("^NSEBANK", "INDEX"),
    # Banking & Finance
    "HDFCBANK": ("HDFCBANK.NS", "BANK/FIN"),
    "ICICIBANK": ("ICICIBANK.NS", "BANK/FIN"),
    "SBIN": ("SBIN.NS", "BANK/FIN"),
    "AXISBANK": ("AXISBANK.NS", "BANK/FIN"),
    "KOTAKBANK": ("KOTAKBANK.NS", "BANK/FIN"),
    "BAJFINANCE": ("BAJFINANCE.NS", "BANK/FIN"),
    "INDUSINDBK": ("INDUSINDBK.NS", "BANK/FIN"),
    # IT
    "TCS": ("TCS.NS", "IT"),
    "INFY": ("INFY.NS", "IT"),
    "HCLTECH": ("HCLTECH.NS", "IT"),
    "WIPRO": ("WIPRO.NS", "IT"),
    "TECHM": ("TECHM.NS", "IT"),
    # Energy & Infra
    "RELIANCE": ("RELIANCE.NS", "ENERGY"),
    "NTPC": ("NTPC.NS", "ENERGY"),
    "ONGC": ("ONGC.NS", "ENERGY"),
    "POWERGRID": ("POWERGRID.NS", "ENERGY"),
    "LT": ("LT.NS", "INFRA"),
    "ADANIENT": ("ADANIENT.NS", "INFRA"),
    "ULTRACEMCO": ("ULTRACEMCO.NS", "INFRA"),
    # Auto
    "TATAMOTORS": ("TATAMOTORS.NS", "AUTO"),
    "MARUTI": ("MARUTI.NS", "AUTO"),
    "M&M": ("M&M.NS", "AUTO"),
    "BAJAJ-AUTO": ("BAJAJ-AUTO.NS", "AUTO"),
    # Pharma & FMCG
    "SUNPHARMA": ("SUNPHARMA.NS", "PHARMA"),
    "CIPLA": ("CIPLA.NS", "PHARMA"),
    "DRREDDY": ("DRREDDY.NS", "PHARMA"),
    "ITC": ("ITC.NS", "FMCG"),
    "HINDUNILVR": ("HINDUNILVR.NS", "FMCG"),
    # Metals, Telecom & Consumer
    "TATASTEEL": ("TATASTEEL.NS", "METAL"),
    "JSWSTEEL": ("JSWSTEEL.NS", "METAL"),
    "HINDALCO": ("HINDALCO.NS", "METAL"),
    "BHARTIARTL": ("BHARTIARTL.NS", "TELECOM"),
    "TITAN": ("TITAN.NS", "CONSUMER"),
}


def load_previous_snapshot():
    try:
        with open("data.json", "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    if not r.ok:
        print(f"TELEGRAM ERROR ({r.status_code}): {r.text}")
        r.raise_for_status()
    print("SUCCESS: Posted to Telegram!")


def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50.0
    deltas = closes.diff().dropna()
    gains = deltas.clip(lower=0).rolling(period).mean()
    losses = (-deltas.clip(upper=0)).rolling(period).mean()
    last_gain = float(gains.iloc[-1])
    last_loss = float(losses.iloc[-1])
    if last_loss == 0:
        return 100.0
    rs = last_gain / last_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def detect_fvg_bos(hist_5m, strength_score):
    """Detects 5m Fair Value Gap (FVG) and Break of Structure (BOS)."""
    fvg = False
    bos = False
    if hist_5m is None or len(hist_5m) < 12:
        return fvg, bos

    recent = hist_5m.tail(15)
    # 3-candle FVG check on the last 5 candles
    for i in range(len(recent) - 3, max(len(recent) - 7, -1), -1):
        if i < 0:
            continue
        c1, c3 = recent.iloc[i], recent.iloc[i + 2]
        if strength_score >= 0 and float(c3["Low"]) > float(c1["High"]):
            fvg = True
            break
        if strength_score < 0 and float(c3["High"]) < float(c1["Low"]):
            fvg = True
            break

    # BOS check: last close vs prior 10-candle high/low
    last_close = float(recent["Close"].iloc[-1])
    prior = recent.iloc[-11:-1]
    if strength_score >= 0 and last_close > float(prior["High"].max()):
        bos = True
    elif strength_score < 0 and last_close < float(prior["Low"].min()):
        bos = True

    return fvg, bos


def calc_vwap(hist_5m):
    """Intraday VWAP estimate from latest session 5m candles."""
    if hist_5m is None or hist_5m.empty:
        return None
    try:
        last_date = hist_5m.index[-1].date()
        today = hist_5m[hist_5m.index.date == last_date]
        if today.empty:
            today = hist_5m.tail(25)
        tp = (today["High"] + today["Low"] + today["Close"]) / 3.0
        vol = today["Volume"].fillna(0)
        total_vol = float(vol.sum())
        if total_vol <= 0:
            return None
        return round(float((tp * vol).sum() / total_vol), 2)
    except Exception:
        return None


def calc_metrics(hist_d, hist_5m):
    last = hist_d.iloc[-1]
    ltp = float(last["Close"])
    day_open = float(last["Open"])
    day_high = float(last["High"])
    day_low = float(last["Low"])
    vol = int(last["Volume"]) if last["Volume"] == last["Volume"] else 0

    prev = float(hist_d["Close"].iloc[-2]) if len(hist_d) >= 2 else ltp
    pct = ((ltp - prev) / prev * 100.0) if prev else 0.0

    # Intraday Strength Score
    ranges = (hist_d["High"] - hist_d["Low"]).tail(20)
    avg_range = float(ranges.mean()) if not ranges.empty and ranges.mean() > 0 else max(day_high - day_low, 0.01)
    strength_score = round((ltp - day_open) / avg_range, 2)

    # Day Range Position %
    day_span = day_high - day_low
    day_pos = round(((ltp - day_low) / day_span) * 100, 0) if day_span > 0 else 50

    # Volume Spike
    avg_vol = float(hist_d["Volume"].tail(20).mean()) if len(hist_d) >= 2 else vol
    vol_ratio = round(vol / avg_vol, 2) if avg_vol > 0 else 1.0
    spike = bool(vol_ratio >= 1.5 and vol > 0)

    # RSI(14) & EMA20 trend
    rsi = calc_rsi(hist_d["Close"], 14)
    ema20 = float(hist_d["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
    ema_trend = "UP" if ltp >= ema20 else "DOWN"

    # Swing levels & Swing Score
    h5 = float(hist_d["High"].tail(5).max())
    h20 = float(hist_d["High"].tail(20).max())
    l5 = float(hist_d["Low"].tail(5).min())
    l20 = float(hist_d["Low"].tail(20).min())

    swing_span = h20 - l20
    swing_pos = (ltp - l20) / swing_span if swing_span > 0 else 0.5
    swing_score = round((swing_pos - 0.5) * 2 * (1 + min(vol_ratio, 2.0) * 0.25), 2)

    # VWAP, FVG, BOS
    vwap = calc_vwap(hist_5m)
    vwap_side = "ABOVE" if (vwap is not None and ltp >= vwap) else ("BELOW" if vwap is not None else "—")
    fvg, bos = detect_fvg_bos(hist_5m, strength_score)

    # 5-minute Order Block zone + S1/R1/R2
    ob_zone = "—"
    s1 = round(l5, 1)
    r1 = round(h5, 1)
    r2 = round(h20, 1)

    if hist_5m is not None and len(hist_5m) >= 6:
        recent = hist_5m.tail(15)
        if strength_score >= 0:
            reds = recent[recent["Close"] < recent["Open"]]
            if not reds.empty:
                c = reds.iloc[-1]
                ob_low, ob_high = float(c["Low"]), float(c["High"])
                ob_zone = f"₹{ob_low:,.1f} – ₹{ob_high:,.1f}"
                s1 = round(ob_low * 0.998, 1)
        else:
            greens = recent[recent["Close"] > recent["Open"]]
            if not greens.empty:
                c = greens.iloc[-1]
                ob_low, ob_high = float(c["Low"]), float(c["High"])
                ob_zone = f"₹{ob_low:,.1f} – ₹{ob_high:,.1f}"
                s1 = round(ob_high * 1.002, 1)

    return {
        "ltp": round(ltp, 2),
        "open": round(day_open, 2),
        "high": round(day_high, 2),
        "low": round(day_low, 2),
        "day_pos": int(day_pos),
        "vol": vol,
        "vol_ratio": vol_ratio,
        "spike": spike,
        "pct": round(pct, 2),
        "strength": strength_score,
        "swing": swing_score,
        "rsi": rsi,
        "ema20": round(ema20, 2),
        "ema_trend": ema_trend,
        "vwap": vwap,
        "vwap_side": vwap_side,
        "fvg": fvg,
        "bos": bos,
        "side": "BULLISH" if strength_score > 0.1 else ("BEARISH" if strength_score < -0.1 else "CHOP"),
        "ob_zone": ob_zone,
        "s1": s1,
        "r1": r1,
        "r2": r2,
    }


def fetch_all():
    rows = []
    for name, (sym, sector) in YF_TICKERS.items():
        try:
            t = yf.Ticker(sym)
            hist_d = t.history(period="2mo", interval="1d")
            if hist_d.empty:
                continue
            hist_5m = None
            if sector != "INDEX":
                try:
                    hist_5m = t.history(period="2d", interval="5m")
                except Exception:
                    hist_5m = None
            metrics = calc_metrics(hist_d, hist_5m)
            metrics["name"] = name
            metrics["sector"] = sector
            rows.append(metrics)
        except Exception as e:
            print(f"Error for {name}: {e}")
    return rows, "Yahoo Finance (OHLCV + 5m OB/FVG/BOS)"


def calc_sectors(stocks):
    buckets = {}
    for s in stocks:
        sec = s.get("sector", "OTHER")
        buckets.setdefault(sec, []).append(s["strength"])
    return sorted(
        [{"sector": sec, "avg_score": round(sum(v) / len(v), 2), "count": len(v)} for sec, v in buckets.items()],
        key=lambda x: x["avg_score"],
        reverse=True,
    )


def main():
    now_ist = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5, minutes=30)
    stamp = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    prev_data = load_previous_snapshot()
    prev_top_bull = prev_data.get("top_bull_sig", "")
    prev_top_bear = prev_data.get("top_bear_sig", "")

    rows, source = fetch_all()
    if not rows:
        raise RuntimeError("No data fetched.")

    stocks = [r for r in rows if r["sector"] != "INDEX"]
    bullish = sorted([r for r in stocks if r["strength"] > 0], key=lambda x: x["strength"], reverse=True)
    bearish = sorted([r for r in stocks if r["strength"] < 0], key=lambda x: x["strength"])
    spikes = [r for r in stocks if r["spike"]]
    fvg_count = sum(1 for r in stocks if r.get("fvg"))
    bos_count = sum(1 for r in stocks if r.get("bos"))
    sectors = calc_sectors(stocks)

    top_bull_sig = ",".join([r["name"] for r in bullish[:5]])
    top_bear_sig = ",".join([r["name"] for r in bearish[:5]])

    payload = {
        "updated_at": stamp,
        "source": source,
        "top_bull_sig": top_bull_sig,
        "top_bear_sig": top_bear_sig,
        "breadth": {
            "bullish": len(bullish),
            "bearish": len(bearish),
            "spikes": len(spikes),
            "fvg": fvg_count,
            "bos": bos_count,
        },
        "sectors": sectors,
        "rows": rows,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print("SUCCESS: Created data.json!")

    # Anti-duplicate Telegram check
    changed = (top_bull_sig != prev_top_bull) or (top_bear_sig != prev_top_bear) or (len(spikes) > 0)
    force = os.environ.get("FORCE_TELEGRAM", "0") == "1"
    if not changed and not force:
        print("Skipped Telegram post: Top 5 unchanged and no new volume spikes.")
        return

    lines = [f"<b>LIVE STRENGTH, FVG &amp; OB SCAN | {stamp}</b>"]
    lines.append(
        f"Breadth: 🟢 {len(bullish)} Bull | 🔴 {len(bearish)} Bear | "
        f"⚡ {len(spikes)} Spikes | FVG: {fvg_count} | BOS: {bos_count}"
    )

    if sectors:
        lines.append(
            f"Top Sector: <b>{sectors[0]['sector']} ({sectors[0]['avg_score']:+.2f})</b> | "
            f"Weak: <b>{sectors[-1]['sector']} ({sectors[-1]['avg_score']:+.2f})</b>\n"
        )

    def fmt_line(r):
        tags = ""
        if r["spike"]:
            tags += " ⚡"
        if r["fvg"]:
            tags += " [FVG]"
        if r["bos"]:
            tags += " [BOS]"
        return (
            f"• <b>{r['name']}</b>: ₹{r['ltp']:,.2f} ({r['pct']:+.2f}%) | "
            f"Score: <b>{r['strength']:+.2f}</b> | RSI: {r['rsi']}{tags}\n"
            f"  OB: {r['ob_zone']} | S1: {r['s1']} | R1: {r['r1']} | VWAP: {r['vwap_side']}"
        )

    if bullish[:5]:
        lines.append("<b>🟢 Top Bullish</b>")
        lines.extend(fmt_line(r) for r in bullish[:5])

    if bearish[:5]:
        lines.append("\n<b>🔴 Top Bearish</b>")
        lines.extend(fmt_line(r) for r in bearish[:5])

    lines.append(f"\n📊 Dashboard &amp; Journal: https://dudlaprasaddsp.github.io/live-data/")
    lines.append(f"🛍️ Vara Store: {STORE_URL}")
    lines.append("<i>Chart zones only, not real institutional orders.</i>")
    send_telegram("\n".join(lines))


if __name__ == "__main__":
    main()

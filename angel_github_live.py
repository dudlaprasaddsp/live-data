import csv
import datetime
import io
import json
import os

import requests
import yfinance as yf

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "@varalivemarket").strip()
STORE_URL = "https://dudla-2.myshopify.com"
DASHBOARD_URL = "https://dudlaprasaddsp.github.io/live-data/"

# Built-in fallback list if NSE CSV is temporarily unreachable
FALLBACK_TICKERS = {
    "Nifty 50": ("^NSEI", "INDEX"),
    "Nifty Bank": ("^NSEBANK", "INDEX"),
    "HDFCBANK": ("HDFCBANK.NS", "BANK/FIN"),
    "ICICIBANK": ("ICICIBANK.NS", "BANK/FIN"),
    "SBIN": ("SBIN.NS", "BANK/FIN"),
    "AXISBANK": ("AXISBANK.NS", "BANK/FIN"),
    "KOTAKBANK": ("KOTAKBANK.NS", "BANK/FIN"),
    "BAJFINANCE": ("BAJFINANCE.NS", "BANK/FIN"),
    "INDUSINDBK": ("INDUSINDBK.NS", "BANK/FIN"),
    "TCS": ("TCS.NS", "IT"),
    "INFY": ("INFY.NS", "IT"),
    "HCLTECH": ("HCLTECH.NS", "IT"),
    "WIPRO": ("WIPRO.NS", "IT"),
    "TECHM": ("TECHM.NS", "IT"),
    "RELIANCE": ("RELIANCE.NS", "ENERGY"),
    "NTPC": ("NTPC.NS", "ENERGY"),
    "ONGC": ("ONGC.NS", "ENERGY"),
    "POWERGRID": ("POWERGRID.NS", "ENERGY"),
    "LT": ("LT.NS", "INFRA"),
    "ADANIENT": ("ADANIENT.NS", "INFRA"),
    "ULTRACEMCO": ("ULTRACEMCO.NS", "INFRA"),
    "TATAMOTORS": ("TATAMOTORS.NS", "AUTO"),
    "MARUTI": ("MARUTI.NS", "AUTO"),
    "M&M": ("M&M.NS", "AUTO"),
    "BAJAJ-AUTO": ("BAJAJ-AUTO.NS", "AUTO"),
    "SUNPHARMA": ("SUNPHARMA.NS", "PHARMA"),
    "CIPLA": ("CIPLA.NS", "PHARMA"),
    "DRREDDY": ("DRREDDY.NS", "PHARMA"),
    "ITC": ("ITC.NS", "FMCG"),
    "HINDUNILVR": ("HINDUNILVR.NS", "FMCG"),
    "TATASTEEL": ("TATASTEEL.NS", "METAL"),
    "JSWSTEEL": ("JSWSTEEL.NS", "METAL"),
    "HINDALCO": ("HINDALCO.NS", "METAL"),
    "BHARTIARTL": ("BHARTIARTL.NS", "TELECOM"),
    "TITAN": ("TITAN.NS", "CONSUMER"),
}

GLOBAL_AND_CRYPTO_TICKERS = {
    # Global Indices
    "S&P 500": ("^GSPC", "GLOBAL"),
    "NASDAQ": ("^IXIC", "GLOBAL"),
    "Dow Jones": ("^DJI", "GLOBAL"),
    "Nikkei 225": ("^N225", "GLOBAL"),
    "Hang Seng": ("^HSI", "GLOBAL"),
    "FTSE 100": ("^FTSE", "GLOBAL"),
    # Commodities & Forex
    "Gold": ("GC=F", "COMMODITY"),
    "Crude Oil": ("CL=F", "COMMODITY"),
    "USD/INR": ("USDINR=X", "FOREX"),
    # Top Crypto (24/7 Live)
    "BTC": ("BTC-USD", "CRYPTO"),
    "ETH": ("ETH-USD", "CRYPTO"),
    "BNB": ("BNB-USD", "CRYPTO"),
    "SOL": ("SOL-USD", "CRYPTO"),
    "XRP": ("XRP-USD", "CRYPTO"),
    "ADA": ("ADA-USD", "CRYPTO"),
    "DOGE": ("DOGE-USD", "CRYPTO"),
    "TRX": ("TRX-USD", "CRYPTO"),
    "AVAX": ("AVAX-USD", "CRYPTO"),
    "LINK": ("LINK-USD", "CRYPTO"),
    "SUI": ("SUI-USD", "CRYPTO"),
}


def load_all_nse_bse_tickers():
    """Auto-loads all NSE equities from EQUITY_L.csv, optional bse_list.csv (.BO), plus Global & Crypto."""
    tickers = {
        "Nifty 50": ("^NSEI", "INDEX"),
        "Nifty Bank": ("^NSEBANK", "INDEX"),
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "text/csv,*/*",
    }

    # 1. All NSE Listed Equities
    nse_url = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
    try:
        r = requests.get(nse_url, headers=headers, timeout=20)
        if r.ok and "SYMBOL" in r.text.upper():
            reader = csv.DictReader(io.StringIO(r.text))
            for row in reader:
                sym = (row.get("SYMBOL") or "").strip().upper()
                series = (row.get(" SERIES") or row.get("SERIES") or "EQ").strip().upper()
                if sym and series in ("EQ", "BE"):
                    tickers[sym] = (f"{sym}.NS", "NSE")
            print(f"Loaded {len(tickers) - 2} NSE equities from EQUITY_L.csv.")
    except Exception as e:
        print(f"NSE EQUITY_L.csv error: {e}")

    # 2. Optional BSE-only list (upload bse_list.csv to repo root to include .BO stocks)
    if os.path.exists("bse_list.csv"):
        try:
            with open("bse_list.csv", "r", encoding="utf-8", errors="ignore") as f:
                reader = csv.DictReader(f)
                added_bse = 0
                for row in reader:
                    sym = (
                        row.get("Security Id")
                        or row.get("SYMBOL")
                        or row.get("Symbol")
                        or ""
                    ).strip().upper()
                    if sym and sym not in tickers:
                        tickers[sym] = (f"{sym}.BO", "BSE")
                        added_bse += 1
            print(f"Added {added_bse} BSE-only stocks from bse_list.csv.")
        except Exception as e:
            print(f"bse_list.csv read error: {e}")

    # 3. Fallback if NSE CSV fails
    if len(tickers) <= 2:
        print(f"Using built-in fallback list ({len(FALLBACK_TICKERS) - 2} stocks).")
        tickers = dict(FALLBACK_TICKERS)

    # 4. Always include Global Indices, Commodities, Forex & Top Crypto
    tickers.update(GLOBAL_AND_CRYPTO_TICKERS)

    return tickers


def get_cap_category(symbol, sector):
    """Classifies Indian stocks into LARGE CAP, MID CAP, or SMALL CAP using market cap in Crores."""
    if sector in ("INDEX", "GLOBAL", "COMMODITY", "FOREX", "CRYPTO"):
        return sector
    try:
        info = yf.Ticker(symbol).fast_info
        mcap = getattr(info, "market_cap", 0) or 0
        mcap_cr = mcap / 1e7  # 1 Crore = 10,000,000 INR
        if mcap_cr >= 67000:
            return "LARGE CAP"
        elif mcap_cr >= 20000:
            return "MID CAP"
        elif mcap_cr > 0:
            return "SMALL CAP"
    except Exception:
        pass
    return "OTHER"


def load_previous_snapshot():
    try:
        with open("data.json", "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def send_telegram(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram credentials missing; skipping Telegram post.")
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
    return round(100.0 - (100.0 / (1.0 + last_gain / last_loss)), 1)


def calc_atr(hist_d, period=14):
    if len(hist_d) < 3:
        return 0.0, 0.0
    high = hist_d["High"]
    low = hist_d["Low"]
    prev_close = hist_d["Close"].shift(1)
    tr = (high - low).combine((high - prev_close).abs(), max).combine((low - prev_close).abs(), max)
    atr_val = float(tr.tail(period).mean())
    ltp = float(hist_d["Close"].iloc[-1])
    atr_pct = (atr_val / ltp * 100.0) if ltp > 0 else 0.0
    return round(atr_val, 2), round(atr_pct, 2)


def calc_pivots(hist_d):
    if len(hist_d) < 2:
        return {}
    p = hist_d.iloc[-2]
    h, l, c = float(p["High"]), float(p["Low"]), float(p["Close"])
    pp = (h + l + c) / 3.0
    return {
        "pp": round(pp, 1),
        "r1": round(2 * pp - l, 1),
        "s1": round(2 * pp - h, 1),
        "r2": round(pp + (h - l), 1),
        "s2": round(pp - (h - l), 1),
    }


def detect_fvg_bos_orb(hist_5m, strength_score, ltp):
    fvg = False
    bos = False
    orb = "—"
    if hist_5m is None or len(hist_5m) < 12:
        return fvg, bos, orb

    recent = hist_5m.tail(15)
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

    last_close = float(recent["Close"].iloc[-1])
    prior = recent.iloc[-11:-1]
    if strength_score >= 0 and last_close > float(prior["High"].max()):
        bos = True
    elif strength_score < 0 and last_close < float(prior["Low"].min()):
        bos = True

    try:
        last_date = hist_5m.index[-1].date()
        session = hist_5m[hist_5m.index.date == last_date]
        if len(session) >= 4:
            first3 = session.iloc[:3]
            orb_high = float(first3["High"].max())
            orb_low = float(first3["Low"].min())
            if ltp > orb_high:
                orb = "ORB-UP"
            elif ltp < orb_low:
                orb = "ORB-DN"
    except Exception:
        pass

    return fvg, bos, orb


def calc_vwap(hist_5m):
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


def calc_confluence(strength, vwap_side, ema_trend, fvg, bos, vol_ratio):
    score = 0
    is_bull = strength >= 0
    if abs(strength) >= 0.3:
        score += 25
    elif abs(strength) >= 0.1:
        score += 12
    if (is_bull and vwap_side == "ABOVE") or (not is_bull and vwap_side == "BELOW"):
        score += 20
    if (is_bull and ema_trend == "UP") or (not is_bull and ema_trend == "DOWN"):
        score += 20
    if fvg or bos:
        score += 15
    if vol_ratio >= 1.5:
        score += 20
    elif vol_ratio >= 1.2:
        score += 12
    return min(score, 100)


def calc_metrics(hist_d, hist_5m):
    last = hist_d.iloc[-1]
    ltp = float(last["Close"])
    day_open = float(last["Open"])
    day_high = float(last["High"])
    day_low = float(last["Low"])
    vol = int(last["Volume"]) if last["Volume"] == last["Volume"] else 0

    prev = float(hist_d["Close"].iloc[-2]) if len(hist_d) >= 2 else ltp
    pct = ((ltp - prev) / prev * 100.0) if prev else 0.0

    ranges = (hist_d["High"] - hist_d["Low"]).tail(20)
    avg_range = float(ranges.mean()) if not ranges.empty and ranges.mean() > 0 else max(day_high - day_low, 0.01)
    strength_score = round((ltp - day_open) / avg_range, 2)

    day_span = day_high - day_low
    day_pos = round(((ltp - day_low) / day_span) * 100, 0) if day_span > 0 else 50

    avg_vol = float(hist_d["Volume"].tail(20).mean()) if len(hist_d) >= 2 else vol
    vol_ratio = round(vol / avg_vol, 2) if avg_vol > 0 else 1.0
    spike = bool(vol_ratio >= 1.5 and vol > 0)

    rsi = calc_rsi(hist_d["Close"], 14)
    atr, atr_pct = calc_atr(hist_d, 14)
    pivots = calc_pivots(hist_d)

    ema20 = float(hist_d["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
    ema_trend = "UP" if ltp >= ema20 else "DOWN"

    h5 = float(hist_d["High"].tail(5).max())
    h20 = float(hist_d["High"].tail(20).max())
    l5 = float(hist_d["Low"].tail(5).min())
    l20 = float(hist_d["Low"].tail(20).min())

    swing_span = h20 - l20
    swing_pos = (ltp - l20) / swing_span if swing_span > 0 else 0.5
    swing_score = round((swing_pos - 0.5) * 2 * (1 + min(vol_ratio, 2.0) * 0.25), 2)

    vwap = calc_vwap(hist_5m)
    vwap_side = "ABOVE" if (vwap is not None and ltp >= vwap) else ("BELOW" if vwap is not None else "—")
    fvg, bos, orb = detect_fvg_bos_orb(hist_5m, strength_score, ltp)
    conf = calc_confluence(strength_score, vwap_side, ema_trend, fvg, bos, vol_ratio)

    ob_zone = "—"
    s1 = pivots.get("s1", round(l5, 1))
    r1 = pivots.get("r1", round(h5, 1))
    r2 = pivots.get("r2", round(h20, 1))
    pp = pivots.get("pp", round(ltp, 1))

    if hist_5m is not None and len(hist_5m) >= 6:
        recent = hist_5m.tail(15)
        if strength_score >= 0:
            reds = recent[recent["Close"] < recent["Open"]]
            if not reds.empty:
                c = reds.iloc[-1]
                ob_zone = f"{float(c['Low']):,.1f} – {float(c['High']):,.1f}"
        else:
            greens = recent[recent["Close"] > recent["Open"]]
            if not greens.empty:
                c = greens.iloc[-1]
                ob_zone = f"{float(c['Low']):,.1f} – {float(c['High']):,.1f}"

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
        "conf": conf,
        "rsi": rsi,
        "atr": atr,
        "atr_pct": atr_pct,
        "ema20": round(ema20, 2),
        "ema_trend": ema_trend,
        "vwap": vwap,
        "vwap_side": vwap_side,
        "fvg": fvg,
        "bos": bos,
        "orb": orb,
        "pp": pp,
        "s1": s1,
        "r1": r1,
        "r2": r2,
        "side": "BULLISH" if strength_score > 0.1 else ("BEARISH" if strength_score < -0.1 else "CHOP"),
        "ob_zone": ob_zone,
    }


def fetch_all():
    tickers = load_all_nse_bse_tickers()
    rows = []

    items = list(tickers.items())
    sym_to_meta = {sym: (name, sector) for name, (sym, sector) in items}
    all_syms = [sym for _, (sym, _) in items]
    daily_map = {}

    chunk_size = 150
    for i in range(0, len(all_syms), chunk_size):
        chunk = all_syms[i : i + chunk_size]
        try:
            df = yf.download(
                chunk,
                period="2mo",
                interval="1d",
                group_by="ticker",
                progress=False,
                threads=True,
                auto_adjust=False,
            )
            for sym in chunk:
                try:
                    sub = df[sym] if len(chunk) > 1 else df
                    sub = sub.dropna(how="all")
                    if not sub.empty and len(sub) >= 2:
                        daily_map[sym] = sub
                except Exception:
                    continue
        except Exception as e:
            print(f"Batch download error ({i}-{i + chunk_size}): {e}")

    for sym, hist_d in daily_map.items():
        name, sector = sym_to_meta[sym]
        try:
            m = calc_metrics(hist_d, None)
            m["name"] = name
            m["sector"] = sector
            m["cap"] = sector if sector in ("INDEX", "GLOBAL", "COMMODITY", "FOREX", "CRYPTO") else "OTHER"
            m["_sym"] = sym
            rows.append(m)
        except Exception:
            continue

    stocks = [r for r in rows if r["sector"] not in ("INDEX",)]
    top_bull = sorted(stocks, key=lambda x: x["strength"], reverse=True)[:18]
    top_bear = sorted(stocks, key=lambda x: x["strength"])[:18]
    top_spikes = sorted(stocks, key=lambda x: x["vol_ratio"], reverse=True)[:10]
    enrich_names = {r["name"] for r in (top_bull + top_bear + top_spikes)} | {"BTC", "ETH", "SOL"}

    print(f"Enriching {len(enrich_names)} top movers with 5m OB/FVG/BOS/ORB/VWAP + Market Cap...")
    for r in rows:
        if r["name"] in enrich_names:
            try:
                hist_5m = yf.Ticker(r["_sym"]).history(period="2d", interval="5m")
                if hist_5m is not None and not hist_5m.empty:
                    updated = calc_metrics(daily_map[r["_sym"]], hist_5m)
                    updated["name"] = r["name"]
                    updated["sector"] = r["sector"]
                    updated["cap"] = get_cap_category(r["_sym"], r["sector"])
                    r.update(updated)
                else:
                    r["cap"] = get_cap_category(r["_sym"], r["sector"])
            except Exception:
                pass
        r.pop("_sym", None)

    return rows, f"Yahoo Finance ({len(stocks)} NSE/BSE, Global & Crypto | Cap & 5m OB on Top Movers)"


def calc_sectors(stocks):
    buckets = {}
    for s in stocks:
        buckets.setdefault(s.get("sector", "OTHER"), []).append(s["strength"])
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
    high_conv = [r for r in stocks if r["conf"] >= 75]
    orb_hits = [r for r in stocks if r["orb"] != "—"]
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
            "high_conv": len(high_conv),
            "orb": len(orb_hits),
            "fvg": fvg_count,
            "bos": bos_count,
        },
        "sectors": sectors,
        "rows": rows,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"SUCCESS: Created data.json with {len(rows)} rows!")

    changed = (top_bull_sig != prev_top_bull) or (top_bear_sig != prev_top_bear) or (len(spikes) > 0)
    force = os.environ.get("FORCE_TELEGRAM", "0") == "1"
    if not changed and not force:
        print("Skipped Telegram post: Top 5 unchanged and no new volume spikes.")
        return

    lines = [f"<b>LIVE PULSE: NSE, GLOBAL &amp; CRYPTO | {stamp}</b>"]
    lines.append(
        f"Breadth ({len(stocks)}): 🟢 {len(bullish)} Bull | 🔴 {len(bearish)} Bear | "
        f"🔥 HighConv: {len(high_conv)} | ⚡ Spikes: {len(spikes)}"
    )
    if sectors:
        lines.append(
            f"Top Sector: <b>{sectors[0]['sector']} ({sectors[0]['avg_score']:+.2f})</b> | "
            f"Weak: <b>{sectors[-1]['sector']} ({sectors[-1]['avg_score']:+.2f})</b>\n"
        )

    def fmt_line(r):
        tags = ""
        if r["conf"] >= 75:
            tags += " 🔥"
        if r["spike"]:
            tags += " ⚡"
        if r["orb"] != "—":
            tags += f" [{r['orb']}]"
        if r["fvg"]:
            tags += " [FVG]"
        if r["bos"]:
            tags += " [BOS]"
        sym_cur = "$" if r.get("sector") in ("CRYPTO", "GLOBAL", "COMMODITY") else ("₹" if r.get("sector") != "FOREX" else "")
        cap_tag = f" | {r.get('cap')}" if r.get("cap") in ("LARGE CAP", "MID CAP", "SMALL CAP") else ""
        return (
            f"• <b>{r['name']}</b> [{r.get('sector','')}{cap_tag}]: {sym_cur}{r['ltp']:,.2f} ({r['pct']:+.2f}%) | "
            f"Conf: <b>{r['conf']}</b> | ATR: {r['atr_pct']}%{tags}\n"
            f"  OB: {r['ob_zone']} | PP: {r['pp']} | S1: {r['s1']} | R1: {r['r1']}"
        )

    if bullish[:5]:
        lines.append("<b>🟢 Top Bullish Flow</b>")
        lines.extend(fmt_line(r) for r in bullish[:5])

    if bearish[:5]:
        lines.append("\n<b>🔴 Top Bearish Flow</b>")
        lines.extend(fmt_line(r) for r in bearish[:5])

    lines.append(f"\n📊 Live Terminal: {DASHBOARD_URL}")
    lines.append(f"🛍️ Vara Store: {STORE_URL}")
    lines.append("<i>Chart zones &amp; pivots only, not real institutional orders.</i>")
    send_telegram("\n".join(lines))


if __name__ == "__main__":
    main()

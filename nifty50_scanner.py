import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")

# Current Nifty 50 constituents as of January 2027 (Yahoo Finance .NS tickers)
NIFTY50_STOCKS = [
    ("HDFCBANK.NS", "HDFC Bank"),
    ("ICICIBANK.NS", "ICICI Bank"),
    ("RELIANCE.NS", "Reliance Industries"),
    ("BHARTIARTL.NS", "Bharti Airtel"),
    ("LT.NS", "Larsen & Toubro"),
    ("SBIN.NS", "State Bank of India"),
    ("AXISBANK.NS", "Axis Bank"),
    ("INFY.NS", "Infosys"),
    ("KOTAKBANK.NS", "Kotak Mahindra Bank"),
    ("BAJFINANCE.NS", "Bajaj Finance"),
    ("M&M.NS", "Mahindra & Mahindra"),
    ("ETERNAL.NS", "Eternal"),
    ("ITC.NS", "ITC"),
    ("TCS.NS", "TCS"),
    ("SUNPHARMA.NS", "Sun Pharma"),
    ("TITAN.NS", "Titan Company"),
    ("HINDUNILVR.NS", "Hindustan Unilever"),
    ("MARUTI.NS", "Maruti Suzuki"),
    ("BSE.NS", "BSE Ltd"),
    ("NTPC.NS", "NTPC"),
    ("HCLTECH.NS", "HCL Technologies"),
    ("ADANIPORTS.NS", "Adani Ports"),
    ("BEL.NS", "Bharat Electronics"),
    ("ULTRACEMCO.NS", "UltraTech Cement"),
    ("TATASTEEL.NS", "Tata Steel"),
    ("HINDALCO.NS", "Hindalco"),
    ("POWERGRID.NS", "Power Grid"),
    ("JSWSTEEL.NS", "JSW Steel"),
    ("INDIGO.NS", "IndiGo"),
    ("GRASIM.NS", "Grasim Industries"),
    ("EICHERMOT.NS", "Eicher Motors"),
    ("TECHM.NS", "Tech Mahindra"),
    ("SHRIRAMFIN.NS", "Shriram Finance"),
    ("BAJAJ-AUTO.NS", "Bajaj Auto"),
    ("TRENT.NS", "Trent"),
    ("ASIANPAINT.NS", "Asian Paints"),
    ("BAJAJFINSV.NS", "Bajaj Finserv"),
    ("APOLLOHOSP.NS", "Apollo Hospitals"),
    ("NESTLEIND.NS", "Nestle India"),
    ("COALINDIA.NS", "Coal India"),
    ("ONGC.NS", "ONGC"),
    ("CIPLA.NS", "Cipla"),
    ("MAXHEALTH.NS", "Max Healthcare"),
    ("DRREDDY.NS", "Dr. Reddy's"),
    ("SBILIFE.NS", "SBI Life"),
    ("ADANIENT.NS", "Adani Enterprises"),
    ("TATACONSUM.NS", "Tata Consumer"),
    ("JIOFIN.NS", "Jio Financial"),
    ("HDFCLIFE.NS", "HDFC Life"),
    ("TMPV.NS", "Tata Motors PV"),
]

NIFTY50_TICKERS = [t for t, _ in NIFTY50_STOCKS]
NIFTY50_NAMES = dict(NIFTY50_STOCKS)


def sanitize_yt_text(text: str) -> str:
    return text.replace("<", "").replace(">", "")


def truncate_utf8(text: str, max_bytes: int = 4900) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip()


def _extract_ticker_close(batch: pd.DataFrame, ticker: str) -> pd.Series | None:
    if batch is None or batch.empty:
        return None
    try:
        if isinstance(batch.columns, pd.MultiIndex):
            lvl0 = batch.columns.get_level_values(0)
            lvl1 = batch.columns.get_level_values(1)
            if ticker in lvl0:
                sub = batch[ticker]
                close = sub["Close"] if "Close" in sub.columns else None
            elif "Close" in lvl0 and ticker in lvl1:
                close = batch["Close"][ticker]
            else:
                return None
        elif "Close" in batch.columns:
            close = batch["Close"]
        else:
            return None
        if close is None:
            return None
        if isinstance(close, pd.DataFrame):
            close = close.iloc[:, 0]
        close = pd.to_numeric(close, errors="coerce").dropna().astype(float)
        return close if len(close) >= 2 else None
    except Exception:
        return None


def scan_nifty50(lookback_days: int = 1) -> dict:
    """Batch-fetch all 50 Nifty 50 constituents and compute breadth + Top 5 up/down."""
    period = "15d" if lookback_days >= 5 else "10d"
    rows = []
    batch = None
    for _ in range(2):
        try:
            batch = yf.download(
                NIFTY50_TICKERS,
                period=period,
                interval="1d",
                group_by="ticker",
                auto_adjust=True,
                threads=True,
                progress=False,
            )
            if batch is not None and not batch.empty:
                break
        except Exception:
            continue

    for ticker in NIFTY50_TICKERS:
        close = _extract_ticker_close(batch, ticker)
        if close is None or len(close) < 2:
            continue
        curr = float(close.iloc[-1])
        if lookback_days >= 5:
            ref_idx = max(0, len(close) - (lookback_days + 1))
        else:
            ref_idx = -2
        ref = float(close.iloc[ref_idx])
        if ref <= 0:
            continue
        diff = curr - ref
        pct = (diff / ref) * 100.0
        rows.append({
            "ticker": ticker,
            "symbol": ticker.replace(".NS", ""),
            "name": NIFTY50_NAMES[ticker],
            "curr": curr,
            "ref": ref,
            "diff": diff,
            "pct": pct,
        })

    rows.sort(key=lambda r: r["pct"], reverse=True)
    observed = len(rows)
    advances = sum(1 for r in rows if r["diff"] > 0)
    declines = sum(1 for r in rows if r["diff"] < 0)
    unchanged = max(0, observed - advances - declines)

    top_gainers = [r for r in rows if r["pct"] > 0][:5]
    top_losers = [r for r in reversed(rows) if r["pct"] < 0][:5]

    adv_ratio = (advances / observed) if observed else 0.5
    if adv_ratio >= 0.64:
        bias, bias_color = "BULLISH", "#26a69a"
    elif adv_ratio >= 0.54:
        bias, bias_color = "MILD UPSIDE", "#26a69a"
    elif adv_ratio <= 0.36:
        bias, bias_color = "BEARISH", "#ef5350"
    elif adv_ratio <= 0.46:
        bias, bias_color = "MILD DOWNSIDE", "#ef5350"
    else:
        bias, bias_color = "BALANCED", "#f5c542"

    avg_pct = (sum(r["pct"] for r in rows) / observed) if observed else 0.0
    label_tf = f"{lookback_days}D" if lookback_days > 1 else "1D"

    return {
        "total": len(NIFTY50_STOCKS),
        "observed": observed,
        "advances": advances,
        "declines": declines,
        "unchanged": unchanged,
        "avg_pct": avg_pct,
        "bias": bias,
        "bias_color": bias_color,
        "top_gainers": top_gainers,
        "top_losers": top_losers,
        "rows": rows,
        "lookback_days": lookback_days,
        "label_tf": label_tf,
        "updated_ist": datetime.datetime.now(IST),
    }


def format_scan_for_description(scan: dict) -> str:
    """Plain-text 50-stock observation + Top 5 upside/downside summary for YouTube description."""
    lines = [
        f"NIFTY 50 STOCKS OBSERVATION ({scan['observed']}/{scan['total']} Stocks | {scan['label_tf']}):",
        f"  Upside (Advancing): {scan['advances']}  |  Downside (Declining): {scan['declines']}  |  Flat: {scan['unchanged']}  |  Bias: {scan['bias']}",
        "",
        "TOP 5 UPSIDE (GAINERS):",
    ]
    if scan["top_gainers"]:
        for i, r in enumerate(scan["top_gainers"], 1):
            lines.append(f"  {i}. {r['symbol']} ({r['name']}): Rs {r['curr']:,.2f} ({r['pct']:+.2f}%)")
    else:
        lines.append("  None positive in this window")

    lines.append("")
    lines.append("TOP 5 DOWNSIDE (LOSERS):")
    if scan["top_losers"]:
        for i, r in enumerate(scan["top_losers"], 1):
            lines.append(f"  {i}. {r['symbol']} ({r['name']}): Rs {r['curr']:,.2f} ({r['pct']:+.2f}%)")
    else:
        lines.append("  None negative in this window")
    return "\n".join(lines)


def _clean_hashtag(text: str) -> str:
    cleaned = "".join(ch for ch in text if ch.isalnum() or ch == "_")
    return f"#{cleaned}" if cleaned else ""


def trim_youtube_tags(raw_tags: list[str], max_chars: int = 480) -> list[str]:
    """Stay under YouTube Data API's 500-char limit (spaces add 2 chars, separators add 1)."""
    selected, used, seen = [], 0, set()
    for tag in raw_tags:
        clean = sanitize_yt_text(" ".join(tag.replace("#", "").split()))
        if not clean or len(clean) <= 1 or len(clean) > 100:
            continue
        key = clean.lower()
        if key in seen:
            continue
        cost = len(clean) + (2 if " " in clean else 0) + (1 if selected else 0)
        if used + cost > max_chars:
            continue
        selected.append(clean)
        seen.add(key)
        used += cost
    return selected


def build_seo_metadata(scan: dict, now_ist: datetime.datetime, mode: str = "daily", index_target: str = "both"):
    """Return (hashtag_line, tags_list). Uses 5 relevant hashtags in description (well under 60 max)."""
    market_year = now_ist.year + 1 if (now_ist.month == 12 and now_ist.day >= 25) else now_ist.year
    year_tag = f"#StockMarket{market_year}"

    top_up_tag = _clean_hashtag(scan["top_gainers"][0]["symbol"]) if scan["top_gainers"] else ""
    top_dn_tag = _clean_hashtag(scan["top_losers"][0]["symbol"]) if scan["top_losers"] else ""

    if mode == "short":
        raw_hashes = ["#Shorts", "#Nifty50", "#Sensex", "#StockMarketIndia", top_up_tag or top_dn_tag or year_tag]
    elif mode == "live":
        if index_target == "nifty":
            raw_hashes = ["#Live", "#Nifty50", "#StockMarketIndia", year_tag, top_up_tag or "#NSE"]
        elif index_target == "sensex":
            raw_hashes = ["#Live", "#Sensex", "#StockMarketIndia", year_tag, top_dn_tag or "#BSE"]
        else:
            raw_hashes = ["#Live", "#Nifty50", "#Sensex", "#StockMarketIndia", year_tag]
    else:
        raw_hashes = ["#Nifty50", "#Sensex", "#StockMarketIndia", year_tag, top_up_tag or top_dn_tag or "#BankNifty"]

    hashtags = []
    for h in raw_hashes:
        if h and h.lower() not in {x.lower() for x in hashtags}:
            hashtags.append(h)
    hashtag_line = " ".join(hashtags[:5])

    raw_tags = [
        "Nifty 50",
        "Nifty50",
        "Sensex",
        "BSE Sensex",
        "Stock Market India",
        "Indian Stock Market",
        f"Stock Market {market_year}",
        "Nifty 50 Top Gainers",
        "Nifty 50 Top Losers",
        "Market Breadth Analysis",
        "NSE",
        "BSE",
        f"Nifty {now_ist.strftime('%d %b %Y')}",
    ]
    if mode == "short":
        raw_tags.insert(0, "YouTube Shorts")
    elif mode == "live":
        raw_tags.insert(0, "Nifty Live Chart")
        raw_tags.insert(1, "Candlestick Patterns Live")

    for r in scan["top_gainers"][:3] + scan["top_losers"][:3]:
        raw_tags.append(r["name"])
        raw_tags.append(r["symbol"])

    return hashtag_line, trim_youtube_tags(raw_tags)

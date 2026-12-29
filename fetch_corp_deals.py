import csv
import io
import json
import math
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

IST = timezone(timedelta(hours=5, minutes=30))
OUT_FILE = Path("corp_deals.json")
COOLDOWN_MINUTES = 30

NSE_HOME = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
NSE_CA_URL = "https://www.nseindia.com/api/corporates-corporateActions"
NSE_DEALS_CSV_URL = "https://www.nseindia.com/api/historicalOR/bulk-block-short-deals"
NSE_SNAPSHOT_URL = "https://www.nseindia.com/api/snapshot-capital-market-largedeal"

BSE_CA_URL = "https://api.bseindia.com/BseIndiaAPI/api/DefaultData/w"

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": NSE_HOME,
}

BSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.bseindia.com/corporates/corporate_act",
    "Origin": "https://www.bseindia.com",
}


def clean_num(val, default=0.0, ndigits=2):
    if val is None:
        return default
    s = str(val).replace(",", "").strip()
    if not s or s == "-":
        return default
    try:
        f = float(s)
        if math.isnan(f) or math.isinf(f):
            return default
        return round(f, ndigits)
    except Exception:
        return default


def clean_str(val):
    return re.sub(r"\s+", " ", str(val or "").strip())


def parse_date_sort(d_str):
    """Return YYYY-MM-DD for reliable sorting; empty string if unparseable."""
    s = clean_str(d_str)
    for fmt in ("%d-%b-%Y", "%d %b %Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except Exception:
            continue
    return s


def classify_actions(text):
    """Return list of matching action types from free-text purpose/subject."""
    t = clean_str(text).lower()
    types = []
    if re.search(r"\bsplit\b|sub[\s-]*division|subdivision", t):
        types.append("SPLIT")
    if re.search(r"\bbonus\b", t):
        types.append("BONUS")
    if re.search(r"\bdividend\b|\binterim div\b|\bfinal div\b", t):
        types.append("DIVIDEND")
    return types


def norm_side(val):
    s = clean_str(val).upper()
    if s in ("B", "P", "BUY", "PURCHASE"):
        return "BUY"
    if s in ("S", "SELL", "SALE"):
        return "SELL"
    return s or "—"


def nse_session():
    s = requests.Session()
    s.headers.update(NSE_HEADERS)
    try:
        s.get(NSE_HOME, timeout=15)
        time.sleep(0.6)
    except Exception:
        pass
    return s


def nse_get(sess, url, params=None):
    r = sess.get(url, params=params, timeout=25)
    if r.status_code in (401, 403):
        # Retry once after refreshing cookies from filings page
        try:
            sess.get(NSE_HOME, timeout=15)
            time.sleep(0.8)
            r = sess.get(url, params=params, timeout=25)
        except Exception:
            pass
    r.raise_for_status()
    return r


def fetch_nse_actions(sess, start_dt, end_dt):
    params = {
        "index": "equities",
        "from_date": start_dt.strftime("%d-%m-%Y"),
        "to_date": end_dt.strftime("%d-%m-%Y"),
    }
    data = nse_get(sess, NSE_CA_URL, params=params).json()
    if not isinstance(data, list):
        raise ValueError("Unexpected NSE corporate actions format")

    out = []
    for row in data:
        subject = clean_str(row.get("subject"))
        types = classify_actions(subject)
        if not types:
            continue
        symbol = clean_str(row.get("symbol")).upper()
        comp = clean_str(row.get("comp"))
        ex_date = clean_str(row.get("exDate"))
        if not symbol or not ex_date:
            continue
        sort_dt = parse_date_sort(ex_date)
        for act in types:
            out.append({
                "exchange": "NSE",
                "type": act,
                "symbol": symbol,
                "company": comp,
                "ex_date": ex_date,
                "sort_date": sort_dt,
                "record_date": "",
                "details": subject,
            })
    return out


def fetch_bse_actions(start_dt, end_dt):
    params = {
        "scripcode": "",
        "Fdate": start_dt.strftime("%Y%m%d"),
        "TDate": end_dt.strftime("%Y%m%d"),
        "Purposecode": "",
        "ddlcategorys": "E",
        "ddlindustrys": "",
        "segment": "0",
        "strSearch": "S",
    }
    r = requests.get(BSE_CA_URL, params=params, headers=BSE_HEADERS, timeout=25)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise ValueError("Unexpected BSE corporate actions format")

    out = []
    for row in data:
        purpose = clean_str(row.get("Purpose"))
        types = classify_actions(purpose)
        if not types:
            continue
        short_name = clean_str(row.get("short_name")).upper()
        long_name = clean_str(row.get("long_name"))
        scrip_code = clean_str(row.get("scrip_code"))
        ex_date = clean_str(row.get("Ex_date") or row.get("exdate"))
        rec_date = clean_str(row.get("RD_Date"))
        symbol = short_name or scrip_code
        if not symbol or not ex_date:
            continue
        sort_dt = parse_date_sort(row.get("exdate") or ex_date)
        for act in types:
            out.append({
                "exchange": "BSE",
                "type": act,
                "symbol": symbol,
                "company": long_name or short_name,
                "ex_date": ex_date,
                "sort_date": sort_dt,
                "record_date": rec_date,
                "details": purpose,
            })
    return out


def pick_key(row_lower, candidates):
    for key in row_lower:
        for cand in candidates:
            if cand in key:
                return row_lower[key]
    return ""


def fetch_nse_block_deals(sess, start_dt, end_dt):
    out = []
    # Primary: CSV endpoint avoids the 70-row JSON cap
    params = {
        "optionType": "block_deals",
        "from": start_dt.strftime("%d-%m-%Y"),
        "to": end_dt.strftime("%d-%m-%Y"),
        "csv": "true",
    }
    try:
        r = nse_get(sess, NSE_DEALS_CSV_URL, params=params)
        text = r.content.decode("utf-8-sig", errors="replace").strip()
        if text and not text.startswith("<") and "," in text.splitlines()[0]:
            reader = csv.DictReader(io.StringIO(text))
            for raw in reader:
                row = {clean_str(k).lower(): clean_str(v) for k, v in raw.items() if k}
                sym = pick_key(row, ["symbol"]).upper()
                if not sym:
                    continue
                d_str = pick_key(row, ["date"])
                qty = int(clean_num(pick_key(row, ["quantity", "qty"]), 0, 0))
                price = clean_num(pick_key(row, ["trade price", "price", "avg"]), 0.0, 2)
                out.append({
                    "exchange": "NSE",
                    "symbol": sym,
                    "company": pick_key(row, ["security name", "name"]),
                    "date": d_str,
                    "sort_date": parse_date_sort(d_str),
                    "client": pick_key(row, ["client name", "client"]),
                    "side": norm_side(pick_key(row, ["buy / sell", "buy/sell", "side"])),
                    "qty": qty,
                    "price": price,
                    "value_cr": clean_num((qty * price) / 1e7, 0.0, 2),
                })
            return out
    except Exception:
        pass

    # Fallback: Latest block deal snapshot
    snap = nse_get(sess, NSE_SNAPSHOT_URL).json()
    for row in snap.get("BLOCK_DEALS_DATA") or []:
        sym = clean_str(row.get("symbol")).upper()
        if not sym:
            continue
        d_str = clean_str(row.get("date"))
        qty = int(clean_num(row.get("qty"), 0, 0))
        price = clean_num(row.get("watp"), 0.0, 2)
        out.append({
            "exchange": "NSE",
            "symbol": sym,
            "company": clean_str(row.get("name")),
            "date": d_str,
            "sort_date": parse_date_sort(d_str),
            "client": clean_str(row.get("clientName")),
            "side": norm_side(row.get("buySell")),
            "qty": qty,
            "price": price,
            "value_cr": clean_num((qty * price) / 1e7, 0.0, 2),
        })
    return out


def fetch_bse_block_deals():
    # Optional wrapper: github.com/RuchiTanmay/bseindia
    from bseindia import equity

    df = equity.block_deal_as_on_today()
    if df is None or getattr(df, "empty", True):
        return []

    out = []
    for raw in df.to_dict(orient="records"):
        row = {clean_str(k).lower(): clean_str(v) for k, v in raw.items()}
        sym = pick_key(row, ["security name", "scrip name", "symbol", "security code"]).upper()
        if not sym:
            continue
        d_str = pick_key(row, ["deal date", "date"]) or datetime.now(IST).strftime("%d-%b-%Y")
        qty = int(clean_num(pick_key(row, ["quantity", "qty"]), 0, 0))
        price = clean_num(pick_key(row, ["trade price", "price", "avg"]), 0.0, 2)
        out.append({
            "exchange": "BSE",
            "symbol": sym,
            "company": pick_key(row, ["security name", "scrip name", "name"]),
            "date": d_str,
            "sort_date": parse_date_sort(d_str),
            "client": pick_key(row, ["client name", "client"]),
            "side": norm_side(pick_key(row, ["deal type", "buy/sell", "buy / sell", "side"])),
            "qty": qty,
            "price": price,
            "value_cr": clean_num((qty * price) / 1e7, 0.0, 2),
        })
    return out


def dedupe(items, keys):
    seen = set()
    res = []
    for it in items:
        k = tuple(clean_str(it.get(x)) for x in keys)
        if k in seen:
            continue
        seen.add(k)
        res.append(it)
    return res


def load_existing():
    if OUT_FILE.exists():
        try:
            return json.loads(OUT_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"updated_at": "", "fetched_ts": 0, "status": {}, "actions": [], "block_deals": []}


def main():
    force = "--force" in sys.argv
    prev = load_existing()
    now_ts = int(time.time())

    if not force and prev.get("fetched_ts") and (now_ts - prev["fetched_ts"]) < COOLDOWN_MINUTES * 60:
        print(f"Skipping corp_deals.json refresh (updated < {COOLDOWN_MINUTES}m ago)")
        return

    now_ist = datetime.now(IST)
    ca_start = now_ist - timedelta(days=30)
    ca_end = now_ist + timedelta(days=60)
    deal_start = now_ist - timedelta(days=7)

    prev_actions = prev.get("actions") or []
    prev_deals = prev.get("block_deals") or []
    status = {}

    sess = nse_session()

    # 1. NSE Corporate Actions
    try:
        nse_ca = fetch_nse_actions(sess, ca_start, ca_end)
        status["nse_actions"] = f"ok ({len(nse_ca)})"
    except Exception as e:
        nse_ca = [x for x in prev_actions if x.get("exchange") == "NSE"]
        status["nse_actions"] = f"cached ({type(e).__name__})"

    # 2. BSE Corporate Actions
    try:
        bse_ca = fetch_bse_actions(ca_start, ca_end)
        status["bse_actions"] = f"ok ({len(bse_ca)})"
    except Exception as e:
        bse_ca = [x for x in prev_actions if x.get("exchange") == "BSE"]
        status["bse_actions"] = f"cached ({type(e).__name__})"

    # 3. NSE Block Deals
    try:
        nse_bd = fetch_nse_block_deals(sess, deal_start, now_ist)
        status["nse_deals"] = f"ok ({len(nse_bd)})"
    except Exception as e:
        nse_bd = [x for x in prev_deals if x.get("exchange") == "NSE"]
        status["nse_deals"] = f"cached ({type(e).__name__})"

    # 4. BSE Block Deals
    try:
        bse_bd = fetch_bse_block_deals()
        status["bse_deals"] = f"ok ({len(bse_bd)})"
    except ImportError:
        bse_bd = [x for x in prev_deals if x.get("exchange") == "BSE"]
        status["bse_deals"] = "needs bseindia pkg"
    except Exception as e:
        bse_bd = [x for x in prev_deals if x.get("exchange") == "BSE"]
        status["bse_deals"] = f"cached ({type(e).__name__})"

    actions = dedupe(
        nse_ca + bse_ca,
        ["exchange", "symbol", "type", "sort_date", "details"],
    )
    actions.sort(key=lambda x: (x.get("sort_date") or "", x.get("symbol") or ""), reverse=True)

    deals = dedupe(
        nse_bd + bse_bd,
        ["exchange", "symbol", "sort_date", "client", "side", "qty", "price"],
    )
    deals.sort(key=lambda x: (x.get("sort_date") or "", x.get("value_cr") or 0), reverse=True)

    payload = {
        "updated_at": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
        "fetched_ts": now_ts,
        "status": status,
        "actions": actions,
        "block_deals": deals,
    }

    OUT_FILE.write_text(
        json.dumps(payload, separators=(",", ":"), allow_nan=False),
        encoding="utf-8",
    )
    print(f"Saved corp_deals.json: {len(actions)} actions, {len(deals)} block deals | {status}")


if __name__ == "__main__":
    main()

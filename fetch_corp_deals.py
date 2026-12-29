import csv
import html
import io
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

IST = timezone(timedelta(hours=5, minutes=30))
OUT_FILE = Path("corp_deals.json")
STATE_FILE = Path("alert_state.json")
COOLDOWN_MINUTES = 30

NSE_HOME = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
NSE_CA_URL = "https://www.nseindia.com/api/corporates-corporateActions"
NSE_DEALS_CSV_URL = "https://www.nseindia.com/api/historicalOR/bulk-block-short-deals"
NSE_SNAPSHOT_URL = "https://www.nseindia.com/api/snapshot-capital-market-largedeal"
NSE_FIIDII_URL = "https://www.nseindia.com/api/fiidiiTradeReact"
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
    s = clean_str(d_str)
    for fmt in ("%d-%b-%Y", "%d %b %Y", "%d-%m-%Y", "%d/%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except Exception:
            continue
    return s


def classify_actions(text):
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


def pick_key(row_lower, candidates):
    for key in row_lower:
        for cand in candidates:
            if cand in key:
                return row_lower[key]
    return ""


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
        try:
            sess.get(NSE_HOME, timeout=15)
            time.sleep(0.8)
            r = sess.get(url, params=params, timeout=25)
        except Exception:
            pass
    r.raise_for_status()
    return r


def fetch_fii_dii(sess):
    data = nse_get(sess, NSE_FIIDII_URL).json()
    if not isinstance(data, list) or not data:
        raise ValueError("Empty FII/DII response")
    out = {"date": "", "fii": {"buy": 0.0, "sell": 0.0, "net": 0.0}, "dii": {"buy": 0.0, "sell": 0.0, "net": 0.0}}
    for row in data:
        cat = clean_str(row.get("category")).upper()
        dt = clean_str(row.get("date"))
        if dt and not out["date"]:
            out["date"] = dt
        vals = {
            "buy": clean_num(row.get("buyValue"), 0.0, 2),
            "sell": clean_num(row.get("sellValue"), 0.0, 2),
            "net": clean_num(row.get("netValue"), 0.0, 2),
        }
        if "FII" in cat or "FPI" in cat:
            out["fii"] = vals
        elif "DII" in cat:
            out["dii"] = vals
    if not out["date"]:
        raise ValueError("No date in FII/DII data")
    return out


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
        ex_date = clean_str(row.get("exDate"))
        if not symbol or not ex_date:
            continue
        sort_dt = parse_date_sort(ex_date)
        for act in types:
            out.append({
                "exchange": "NSE",
                "type": act,
                "symbol": symbol,
                "company": clean_str(row.get("comp")),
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
                "record_date": clean_str(row.get("RD_Date")),
                "details": purpose,
            })
    return out


def fetch_nse_deals(sess, start_dt, end_dt, option_type, snap_key):
    out = []
    params = {
        "optionType": option_type,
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

    snap = nse_get(sess, NSE_SNAPSHOT_URL).json()
    for row in snap.get(snap_key) or []:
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


def fetch_bse_deals(func_name):
    from bseindia import equity

    fn = getattr(equity, func_name, None)
    if not callable(fn):
        return None  # Function not exposed in installed bseindia version

    df = fn()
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
            "side": norm_side(pick_key(row, ["deal type

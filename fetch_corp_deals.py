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
STATE_FILE = Path("alerts_state.json")
COOLDOWN_MINUTES = 30

NSE_HOME = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
NSE_CA_URL = "https://www.nseindia.com/api/corporates-corporateActions"
NSE_DEALS_CSV_URL = "https://www.nseindia.com/api/historicalOR/bulk-block-short-deals"
NSE_SNAPSHOT_URL = "https://www.nseindia.com/api/snapshot-capital-market-largedeal"
NSE_FII_DII_URL = "https://www.nseindia.com/api/fiidiiTradeReact"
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


def fetch_nse_actions(sess, start_dt, end_dt):
    data = nse_get(
        sess,
        NSE_CA_URL,
        params={
            "index": "equities",
            "from_date": start_dt.strftime("%d-%m-%Y"),
            "to_date": end_dt.strftime("%d-%m-%Y"),
        },
    ).json()
    if not isinstance(data, list):
        raise ValueError("Unexpected NSE corporate actions format")
    out = []
    for row in data:
        subject = clean_str(row.get("subject"))
        types = classify_actions(subject)
        symbol = clean_str(row.get("symbol")).upper()
        ex_date = clean_str(row.get("exDate"))
        if not types or not symbol or not ex_date:
            continue
        sort_dt = parse_date_sort(ex_date)
        for act in types:
            out.append({
                "exchange": "NSE", "type": act, "symbol": symbol,
                "company": clean_str(row.get("comp")), "ex_date": ex_date,
                "sort_date": sort_dt, "record_date": "", "details": subject,
            })
    return out


def fetch_bse_actions(start_dt, end_dt):
    r = requests.get(
        BSE_CA_URL,
        params={
            "scripcode": "", "Fdate": start_dt.strftime("%Y%m%d"),
            "TDate": end_dt.strftime("%Y%m%d"), "Purposecode": "",
            "ddlcategorys": "E", "ddlindustrys": "", "segment": "0", "strSearch": "S",
        },
        headers=BSE_HEADERS, timeout=25,
    )
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise ValueError("Unexpected BSE corporate actions format")
    out = []
    for row in data:
        purpose = clean_str(row.get("Purpose"))
        types = classify_actions(purpose)
        symbol = clean_str(row.get("short_name")).upper() or clean_str(row.get("scrip_code"))
        ex_date = clean_str(row.get("Ex_date") or row.get("exdate"))
        if not types or not symbol or not ex_date:
            continue
        sort_dt = parse_date_sort(row.get("exdate") or ex_date)
        for act in types:
            out.append({
                "exchange": "BSE", "type": act, "symbol": symbol,
                "company": clean_str(row.get("long_name")) or symbol,
                "ex_date": ex_date, "sort_date": sort_dt,
                "record_date": clean_str(row.get("RD_Date")), "details": purpose,
            })
    return out


def fetch_nse_deals(sess, start_dt, end_dt, option_type="block_deals", snap_key="BLOCK_DEALS_DATA"):
    out = []
    try:
        r = nse_get(
            sess,
            NSE_DEALS_CSV_URL,
            params={
                "optionType": option_type,
                "from": start_dt.strftime("%d-%m-%Y"),
                "to": end_dt.strftime("%d-%m-%Y"),
                "csv": "true",
            },
        )
        text = r.content.decode("utf-8-sig", errors="replace").strip()
        if text and not text.startswith("<") and "," in text.splitlines()[0]:
            for raw in csv.DictReader(io.StringIO(text)):
                row = {clean_str(k).lower(): clean_str(v) for k, v in raw.items() if k}
                sym = pick_key(row, ["symbol"]).upper()
                if not sym:
                    continue
                d_str = pick_key(row, ["date"])
                qty = int(clean_num(pick_key(row, ["quantity", "qty"]), 0, 0))
                price = clean_num(pick_key(row, ["trade price", "price", "avg"]), 0.0, 2)
                out.append({
                    "exchange": "NSE", "symbol": sym,
                    "company": pick_key(row, ["security name", "name"]),
                    "date": d_str, "sort_date": parse_date_sort(d_str),
                    "client": pick_key(row, ["client name", "client"]),
                    "side": norm_side(pick_key(row, ["buy / sell", "buy/sell", "side"])),
                    "qty": qty, "price": price,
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
            "exchange": "NSE", "symbol": sym, "company": clean_str(row.get("name")),
            "date": d_str, "sort_date": parse_date_sort(d_str),
            "client": clean_str(row.get("clientName")),
            "side": norm_side(row.get("buySell")),
            "qty": qty, "price": price,
            "value_cr": clean_num((qty * price) / 1e7, 0.0, 2),
        })
    return out


def fetch_bse_block_deals():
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
            "exchange": "BSE", "symbol": sym,
            "company": pick_key(row, ["security name", "scrip name", "name"]),
            "date": d_str, "sort_date": parse_date_sort(d_str),
            "client": pick_key(row, ["client name", "client"]),
            "side": norm_side(pick_key(row, ["deal type", "buy/sell", "buy / sell", "side"])),
            "qty": qty, "price": price,
            "value_cr": clean_num((qty * price) / 1e7, 0.0, 2),
        })
    return out


def fetch_fii_dii(sess):
    data = nse_get(sess, NSE_FII_DII_URL).json()
    if not isinstance(data, list) or not data:
        raise ValueError("Unexpected FII/DII format")
    out = []
    for row in data:
        cat = clean_str(row.get("category"))
        if not cat:
            continue
        out.append({
            "category": cat,
            "date": clean_str(row.get("date")),
            "buy": clean_num(row.get("buyValue"), 0.0, 2),
            "sell": clean_num(row.get("sellValue"), 0.0, 2),
            "net": clean_num(row.get("netValue"), 0.0, 2),
        })
    return out


def dedupe(items, keys):
    seen, res = set(), []
    for it in items:
        k = tuple(clean_str(it.get(x)) for x in keys)
        if k not in seen:
            seen.add(k)
            res.append(it)
    return res


def load_json(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def send_telegram_deals(actions, block_deals, bulk_deals, now_ist):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return

    today_str = now_ist.strftime("%Y-%m-%d")
    state = load_json(STATE_FILE, {"date": today_str, "sent": []})
    cutoff = (now_ist - timedelta(days=2)).strftime("%Y-%m-%d")
    sent = [k for k in state.get("sent", []) if k.split(":")[-1] >= cutoff]
    sent_set = set(sent)

    lines, new_keys = [], []
    for a in actions:
        if a["type"] in ("SPLIT", "BONUS") and a.get("sort_date", "") >= today_str:
            k = f"{a['type']}:{a['exchange']}:{a['symbol']}:{today_str}"
            if k not in sent_set:
                lines.append(f"📢 {a['type']} ({a['exchange']}): <b>{html.escape(a['symbol'])}</b> Ex:{html.escape(a['ex_date'])} — {html.escape(a['details'][:70])}")
                new_keys.append(k)
                if len(lines) >= 6:
                    break

    for label, pool in (("BLOCK", block_deals), ("BULK", bulk_deals)):
        big = sorted([d for d in pool if d.get("value_cr", 0) >= 50], key=lambda x: x["value_cr"], reverse=True)
        for d in big[:4]:
            k = f"{label}:{d['exchange']}:{d['symbol']}:{int(d['value_cr'])}:{today_str}"
            if k not in sent_set:
                icon = "🟢" if d["side"] == "BUY" else "🔴"
                lines.append(f"{icon} {label} {d['side']} <b>{html.escape(d['symbol'])}</b> ({d['exchange']}) ₹{d['value_cr']} Cr @ ₹{d['price']}")
                new_keys.append(k)

    if not lines:
        return

    msg = f"<b>🏦 Vara Deals &amp; Corp Actions — {html.escape(now_ist.strftime('%d %b'))}</b>\n\n" + "\n".join(lines[:12])
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
        if r.status_code == 200:
            sent.extend(new_keys)
            STATE_FILE.write_text(json.dumps({"date": today_str, "sent": sent[-400:]}, separators=(",", ":")), encoding="utf-8")
    except Exception:
        pass


def main():
    force = "--force" in sys.argv
    prev = load_json(OUT_FILE, {"updated_at": "", "fetched_ts": 0, "status": {}, "fii_dii": [], "actions": [], "block_deals": [], "bulk_deals": []})
    now_ts = int(time.time())
    if not force and prev.get("fetched_ts") and (now_ts - prev["fetched_ts"]) < COOLDOWN_MINUTES * 60:
        print(f"Skipping corp_deals.json refresh (< {COOLDOWN_MINUTES}m)")
        return

    now_ist = datetime.now(IST)
    ca_start, ca_end = now_ist - timedelta(days=30), now_ist + timedelta(days=60)
    deal_start = now_ist - timedelta(days=7)
    status = {}
    sess = nse_session()

    try:
        nse_ca = fetch_nse_actions(sess, ca_start, ca_end)
        status["nse_actions"] = f"ok ({len(nse_ca)})"
    except Exception as e:
        nse_ca = [x for x in prev.get("actions", []) if x.get("exchange") == "NSE"]
        status["nse_actions"] = f"cached ({type(e).__name__})"

    try:
        bse_ca = fetch_bse_actions(ca_start, ca_end)
        status["bse_actions"] = f"ok ({len(bse_ca)})"
    except Exception as e:
        bse_ca = [x for x in prev.get("actions", []) if x.get("exchange") == "BSE"]
        status["bse_actions"] = f"cached ({type(e).__name__})"

    try:
        nse_block = fetch_nse_deals(sess, deal_start, now_ist, "block_deals", "BLOCK_DEALS_DATA")
        status["nse_block"] = f"ok ({len(nse_block)})"
    except Exception as e:
        nse_block = [x for x in prev.get("block_deals", []) if x.get("exchange") == "NSE"]
        status["nse_block"] = f"cached ({type(e).__name__})"

    try:
        nse_bulk = fetch_nse_deals(sess, deal_start, now_ist, "bulk_deals", "BULK_DEALS_DATA")
        status["nse_bulk"] = f"ok ({len(nse_bulk)})"
    except Exception as e:
        nse_bulk = [x for x in prev.get("bulk_deals", []) if x.get("exchange") == "NSE"]
        status["nse_bulk"] = f"cached ({type(e).__name__})"

    try:
        bse_block = fetch_bse_block_deals()
        status["bse_deals"] = f"ok ({len(bse_block)})"
    except ImportError:
        bse_block = [x for x in prev.get("block_deals", []) if x.get("exchange") == "BSE"]
        status["bse_deals"] = "needs bseindia pkg"
    except Exception as e:
        bse_block = [x for x in prev.get("block_deals", []) if x.get("exchange") == "BSE"]
        status["bse_deals"] = f"cached ({type(e).__name__})"

    try:
        fii_dii = fetch_fii_dii(sess)
        status["fii_dii"] = f"ok ({len(fii_dii)})"
    except Exception as e:
        fii_dii = prev.get("fii_dii", [])
        status["fii_dii"] = f"cached ({type(e).__name__})"

    actions = dedupe(nse_ca + bse_ca, ["exchange", "symbol", "type", "sort_date", "details"])
    actions.sort(key=lambda x: (x.get("sort_date") or "", x.get("symbol") or ""), reverse=True)

    block_deals = dedupe(nse_block + bse_block, ["exchange", "symbol", "sort_date", "client", "side", "qty", "price"])
    block_deals.sort(key=lambda x: (x.get("sort_date") or "", x.get("value_cr") or 0), reverse=True)

    bulk_deals = dedupe(nse_bulk, ["exchange", "symbol", "sort_date", "client", "side", "qty", "price"])
    bulk_deals.sort(key=lambda x: (x.get("sort_date") or "", x.get("value_cr") or 0), reverse=True)

    payload = {
        "updated_at": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
        "fetched_ts": now_ts,
        "status": status,
        "fii_dii": fii_dii,
        "actions": actions,
        "block_deals": block_deals,
        "bulk_deals": bulk_deals,
    }
    OUT_FILE.write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    print(f"Saved corp_deals.json | {status}")
    send_telegram_deals(actions, block_deals, bulk_deals, now_ist)


if __name__ == "__main__":
    main()

import asyncio
import datetime
import json
import os
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

import edge_tts
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
import pandas as pd
import yfinance as yf
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from gtts import gTTS
from matplotlib.patches import Rectangle

from nifty50_scanner import (
    build_seo_metadata,
    format_scan_for_description,
    sanitize_yt_text,
    scan_nifty50,
    truncate_utf8,
)

IST = ZoneInfo("Asia/Kolkata")
EPISODE_FILE = Path("episode_index.json")

YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_PRIVACY = os.environ.get("YT_PRIVACY", "public").strip() or "public"

VOICE_NAME = os.environ.get("YT_VOICE", "en-US-BrianNeural").strip() or "en-US-BrianNeural"
FALLBACK_VOICES = ["en-US-BrianNeural", "en-US-GuyNeural", "en-IN-PrabhatNeural"]


def load_episode() -> int:
    if EPISODE_FILE.exists():
        try:
            data = json.loads(EPISODE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return int(data.get("episode", 1))
            if isinstance(data, int):
                return data
        except Exception:
            pass
    return 1


def save_episode(episode: int) -> None:
    EPISODE_FILE.write_text(json.dumps({"episode": episode}, indent=2) + "\n", encoding="utf-8")


def download_yf(symbol: str, period: str, interval: str) -> pd.DataFrame:
    last_err = None
    for _ in range(3):
        try:
            try:
                df = yf.download(
                    symbol,
                    period=period,
                    interval=interval,
                    auto_adjust=True,
                    multi_level_index=False,
                    progress=False,
                )
            except TypeError:
                df = yf.download(symbol, period=period, interval=interval, auto_adjust=True, progress=False)
            if df is not None and not df.empty:
                return df
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"No data returned for {symbol}: {last_err}")


def extract_close(df: pd.DataFrame) -> pd.Series:
    close = df["Close"].iloc[:, 0] if isinstance(df.columns, pd.MultiIndex) else df["Close"]
    if isinstance(close, pd.DataFrame):
        close = close.iloc[:, 0]
    close = pd.to_numeric(close, errors="coerce").dropna().astype(float)
    if close.index.tz is None:
        close.index = close.index.tz_localize("UTC")
    close.index = close.index.tz_convert(IST)
    return close


def fetch_daily_stat(symbol: str, use_weekly: bool, latest_date):
    try:
        daily = extract_close(download_yf(symbol, "12d", "1d"))
        if len(daily) < 2:
            return None
        curr = float(daily.iloc[-1])
        if use_weekly:
            ref = float(daily.iloc[max(0, len(daily) - 6)])
        else:
            last_d = daily.index[-1].date()
            ref = float(daily.iloc[-2] if last_d == latest_date else daily.iloc[-1])
        if ref <= 0:
            return None
        diff = curr - ref
        return {"curr": curr, "ref": ref, "diff": diff, "pct": (diff / ref) * 100.0}
    except Exception:
        return None


def fetch_market_data():
    now_ist = datetime.datetime.now(IST)
    is_weekend = now_ist.weekday() >= 5

    nifty_5m = extract_close(download_yf("^NSEI", "5d", "5m"))
    latest_date = nifty_5m.index[-1].date()
    use_weekly = is_weekend or (latest_date != now_ist.date())

    if is_weekend:
        mode_kind = "weekend"
        mode_label = f"WEEKEND  |  5-DAY RECAP ({now_ist.strftime('%d %b %Y')})"
    elif latest_date != now_ist.date():
        if (now_ist.hour, now_ist.minute) < (9, 25):
            mode_kind = "preopen"
            mode_label = f"PRE-OPEN  |  5-DAY RECAP (LAST: {latest_date.strftime('%d %b %Y')})"
        else:
            mode_kind = "holiday"
            mode_label = f"MARKET CLOSED  |  5-DAY RECAP (LAST: {latest_date.strftime('%d %b %Y')})"
    elif (now_ist.hour, now_ist.minute) >= (15, 30):
        mode_kind = "close"
        mode_label = f"MARKET CLOSE  |  {now_ist.strftime('%d %b %Y')}"
    else:
        mode_kind = "snapshot"
        mode_label = f"MARKET SNAPSHOT  |  {now_ist.strftime('%d %b %Y, %H:%M IST')}"

    def build_index(symbol: str, pre_series: pd.Series | None = None):
        if use_weekly:
            series = extract_close(download_yf(symbol, "5d", "15m"))
            ref_price = float(series.iloc[0])
        else:
            raw = pre_series if pre_series is not None else extract_close(download_yf(symbol, "5d", "5m"))
            series = raw[raw.index.date == latest_date]
            if len(series) < 2:
                series = raw
                ref_price = float(series.iloc[0])
            else:
                daily = extract_close(download_yf(symbol, "10d", "1d"))
                if len(daily) >= 2:
                    last_d = daily.index[-1].date()
                    ref_price = float(daily.iloc[-2] if last_d == latest_date else daily.iloc[-1])
                else:
                    ref_price = float(series.iloc[0])
        curr = float(series.iloc[-1])
        diff = curr - ref_price
        pct = (diff / ref_price) * 100.0 if ref_price else 0.0
        return {
            "series": series,
            "ref": ref_price,
            "curr": curr,
            "diff": diff,
            "pct": pct,
            "high": float(series.max()),
            "low": float(series.min()),
            "open": float(series.iloc[0]),
        }

    nifty = build_index("^NSEI", pre_series=nifty_5m)
    sensex = build_index("^BSESN")
    sectors = {
        "bank_nifty": fetch_daily_stat("^NSEBANK", use_weekly, latest_date),
        "nifty_it": fetch_daily_stat("^CNXIT", use_weekly, latest_date),
        "india_vix": fetch_daily_stat("^INDIAVIX", use_weekly, latest_date),
    }
    scan = scan_nifty50(lookback_days=5 if use_weekly else 1)
    return nifty, sensex, sectors, scan, mode_kind, mode_label, use_weekly, now_ist


def fmt_pct(pct: float) -> str:
    return f"{pct:+.2f}%"


def spoken_move(diff: float, pct: float) -> str:
    ap = abs(pct)
    pts = int(round(abs(diff)))
    if ap < 0.12:
        return f"nearly flat, shifting by {pts:,} points"
    verb = "up" if diff > 0 else "down"
    return f"{verb} {pts:,} points, or {ap:.2f} percent"


def build_scripts(episode: int, nifty, sensex, sectors, scan: dict, mode_kind: str, use_weekly: bool, now_ist):
    date_spoken = now_ist.strftime("%A, %B %d")
    n_lvl = f"{int(round(nifty['curr'])):,}"
    s_lvl = f"{int(round(sensex['curr'])):,}"
    n_high, n_low = f"{int(round(nifty['high'])):,}", f"{int(round(nifty['low'])):,}"
    span_word = "five-day" if use_weekly else "session"

    if mode_kind == "weekend":
        openers = [
            f"Markets are closed today, {date_spoken}, so here is your five-day recap and fifty-stock Nifty observation.",
            f"Weekend Indian market wrap for {date_spoken}, covering Nifty 50, Sensex, and all fifty Nifty stocks.",
        ]
    elif mode_kind == "preopen":
        openers = [
            f"Good morning, ahead of the bell on {date_spoken}, here is your five-day Nifty 50 and Sensex briefing.",
            f"Pre-open update for {date_spoken}, reviewing benchmark levels and the fifty-stock breadth scan.",
        ]
    elif mode_kind == "holiday":
        openers = [
            f"Regular trading is closed on {date_spoken}, so here is the latest five-day Indian equity recap.",
        ]
    else:
        openers = [
            f"Here is your Indian market briefing for {date_spoken}, covering index moves and our fifty-stock scan.",
            f"Daily Nifty 50 and Sensex update for {date_spoken}, tracking upside and downside breadth.",
        ]
    opener = openers[episode % len(openers)]

    breadth_line = (
        f"Across {scan['observed']} observed Nifty 50 stocks, {scan['advances']} moved on the upside "
        f"and {scan['declines']} finished on the downside, signaling a {scan['bias'].lower()} bias."
    )

    # Short script (~35-42s)
    short_parts = [
        opener,
        f"Nifty 50 sits at {n_lvl}, {spoken_move(nifty['diff'], nifty['pct'])}.",
        f"Sensex is at {s_lvl}, {spoken_move(sensex['diff'], sensex['pct'])}.",
        breadth_line,
    ]
    if scan["top_gainers"]:
        g_txt = ", and ".join(f"{r['name']} up {r['pct']:.2f} percent" for r in scan["top_gainers"][:2])
        short_parts.append(f"Top upside leaders were {g_txt}.")
    if scan["top_losers"]:
        l_txt = ", and ".join(f"{r['name']} down {abs(r['pct']):.2f} percent" for r in scan["top_losers"][:2])
        short_parts.append(f"Main downside drags were {l_txt}.")
    short_parts.append("Full top five lists are on screen. Informational only.")
    short_script = " ".join(short_parts)

    # Full daily briefing (~75-95s)
    daily_parts = [
        opener,
        f"Nifty 50 stands at {n_lvl}, {spoken_move(nifty['diff'], nifty['pct'])}, inside a {span_word} range of {n_low} to {n_high}.",
        f"BSE Sensex sits at {s_lvl}, {spoken_move(sensex['diff'], sensex['pct'])}.",
        breadth_line,
    ]
    if sectors.get("bank_nifty"):
        bn = sectors["bank_nifty"]
        daily_parts.append(f"Bank Nifty {'gained' if bn['pct'] >= 0 else 'slipped'} {abs(bn['pct']):.2f} percent to {int(round(bn['curr'])):,}.")
    if sectors.get("india_vix"):
        vx = sectors["india_vix"]
        daily_parts.append(f"India VIX {'rose' if vx['diff'] > 0 else 'cooled'} {abs(vx['pct']):.1f} percent to {vx['curr']:.2f}.")

    if scan["top_gainers"]:
        g_all = ", ".join(f"{r['name']} up {r['pct']:.2f} percent" for r in scan["top_gainers"][:5])
        daily_parts.append(f"The top five upside performers were {g_all}.")
    if scan["top_losers"]:
        l_all = ", ".join(f"{r['name']} down {abs(r['pct']):.2f} percent" for r in scan["top_losers"][:5])
        daily_parts.append(f"On the downside, the five biggest decliners were {l_all}.")

    daily_parts.append(
        f"Watch {n_low} on the downside and {n_high} on the upside as key Nifty 50 reference levels. "
        "Data comes from Yahoo Finance and is shared for informational purposes only, not financial advice."
    )
    return short_script, " ".join(daily_parts)


def _draw_index_chart(ax, name: str, info: dict, use_weekly: bool, compact: bool):
    s = info["series"]
    y = s.values
    x = np.arange(len(y))
    color = "#26a69a" if info["diff"] >= 0 else "#ef5350"
    sign = "+" if info["diff"] >= 0 else ""

    ax.set_facecolor("#121826")
    ymin, ymax = float(np.min(y)), float(np.max(y))
    span = max(ymax - ymin, info["ref"] * 0.002)
    low_lim = ymin - span * 0.24
    high_lim = ymax + span * 0.14
    ax.set_ylim(low_lim, high_lim)
    ax.set_xlim(0, max(len(y) - 1, 1))

    ax.axhline(info["ref"], color="#64748b", linestyle=":", linewidth=1.2, alpha=0.9)
    ax.plot(x, y, color=color, linewidth=2.6 if compact else 3.0)
    ax.fill_between(x, y, low_lim, color=color, alpha=0.15)
    ax.plot([x[-1]], [y[-1]], "o", markersize=8 if compact else 9.5, color=color, markeredgecolor="#ffffff", markeredgewidth=1.4)

    ax.grid(color="#1f2937", linestyle="--", linewidth=0.75, alpha=0.85)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#334155")
    ax.spines["bottom"].set_color("#334155")
    ax.yaxis.set_major_formatter(mticker.StrMethodFormatter("{x:,.0f}"))
    ax.tick_params(axis="y", colors="#cbd5e1", labelsize=9.5 if compact else 12.0)

    n_ticks = min(5, len(s))
    tick_idx = np.linspace(0, len(s) - 1, n_ticks, dtype=int)
    fmt = "%d %b" if use_weekly else "%H:%M"
    ax.set_xticks(tick_idx)
    ax.set_xticklabels([s.index[i].strftime(fmt) for i in tick_idx], color="#94a3b8", fontsize=9.0 if compact else 11.5)

    if compact:
        ax.text(0.0, 1.11, name, transform=ax.transAxes, color="#e2e8f0", fontsize=13.5, fontweight="bold")
        ax.text(0.0, 1.03, f"{info['curr']:,.2f} ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)", transform=ax.transAxes, color=color, fontsize=11.5, fontweight="bold")
        ax.text(0.02, 0.04, f"H: {info['high']:,.2f}  L: {info['low']:,.2f}  Ref: {info['ref']:,.2f}", transform=ax.transAxes, color="#cbd5e1", fontsize=8.8, fontweight="bold")
    else:
        ax.text(0.0, 1.055, name, transform=ax.transAxes, color="#e2e8f0", fontsize=19.5, fontweight="bold")
        ax.text(1.0, 1.055, f"{info['curr']:,.2f}  ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)", transform=ax.transAxes, color=color, fontsize=17.5, fontweight="bold", ha="right")
        ax.text(0.02, 0.04, f"O: {info['open']:,.2f}   H: {info['high']:,.2f}   L: {info['low']:,.2f}   Ref: {info['ref']:,.2f}", transform=ax.transAxes, color="#cbd5e1", fontsize=12.5, fontweight="bold")


def render_chart_png(nifty, sensex, sectors, scan: dict, mode_label: str, use_weekly: bool, now_ist, out_png: str, vertical: bool):
    sector_parts = []
    if sectors.get("bank_nifty"):
        sector_parts.append(f"BANK NIFTY: {sectors['bank_nifty']['curr']:,.0f} ({fmt_pct(sectors['bank_nifty']['pct'])})")
    if sectors.get("nifty_it"):
        sector_parts.append(f"NIFTY IT: {sectors['nifty_it']['curr']:,.0f} ({fmt_pct(sectors['nifty_it']['pct'])})")
    if sectors.get("india_vix"):
        sector_parts.append(f"INDIA VIX: {sectors['india_vix']['curr']:.2f} ({fmt_pct(sectors['india_vix']['pct'])})")

    obs = max(scan["observed"], 1)

    if vertical:
        # Exact 1080x1920 (YouTube Shorts HD)
        fig = plt.figure(figsize=(10.8, 19.2), dpi=100, facecolor="#0b0f17")
        fig.text(0.5, 0.948, "NIFTY 50 & SENSEX", color="#ffffff", fontsize=34, fontweight="bold", ha="center")
        fig.text(0.5, 0.914, mode_label, color="#f5c542", fontsize=17.5, fontweight="bold", ha="center")

        _draw_index_chart(fig.add_axes([0.11, 0.625, 0.83, 0.215]), "NIFTY 50 (^NSEI)", nifty, use_weekly, compact=False)
        _draw_index_chart(fig.add_axes([0.11, 0.350, 0.83, 0.215]), "SENSEX (^BSESN)", sensex, use_weekly, compact=False)

        panel = fig.add_axes([0.07, 0.062, 0.86, 0.235], facecolor="#121826")
        panel.set_xlim(0, 1)
        panel.set_ylim(0, 1)
        panel.set_xticks([])
        panel.set_yticks([])
        for sp in panel.spines.values():
            sp.set_color("#334155")
            sp.set_linewidth(1.4)

        panel.text(
            0.5, 0.905,
            f"50-STOCK OBSERVATION ({scan['observed']}/{scan['total']} • {scan['label_tf']})   |   BIAS: {scan['bias']}",
            color=scan["bias_color"], fontsize=14.8, fontweight="bold", ha="center", va="center",
        )
        panel.text(
            0.5, 0.805,
            f"▲ UPSIDE: {scan['advances']}     •     ▼ DOWNSIDE: {scan['declines']}     •     FLAT: {scan['unchanged']}",
            color="#e2e8f0", fontsize=14.2, fontweight="bold", ha="center", va="center",
        )

        # Breadth bar
        bx, by, bw, bh = 0.04, 0.715, 0.92, 0.045
        uw, dw = bw * (scan["advances"] / obs), bw * (scan["declines"] / obs)
        fw = max(0.0, bw - uw - dw)
        panel.add_patch(Rectangle((bx, by), uw, bh, facecolor="#26a69a", edgecolor="none"))
        panel.add_patch(Rectangle((bx + uw, by), fw, bh, facecolor="#64748b", edgecolor="none"))
        panel.add_patch(Rectangle((bx + uw + fw, by), dw, bh, facecolor="#ef5350", edgecolor="none"))

        panel.text(0.04, 0.625, "▲ TOP 5 UPSIDE (GAINERS)", color="#26a69a", fontsize=13.5, fontweight="bold", ha="left", va="center")
        panel.text(0.53, 0.625, "▼ TOP 5 DOWNSIDE (LOSERS)", color="#ef5350", fontsize=13.5, fontweight="bold", ha="left", va="center")
        panel.plot([0.50, 0.50], [0.16, 0.66], color="#334155", linewidth=1.0)

        for idx in range(5):
            y = 0.535 - idx * 0.082
            if idx < len(scan["top_gainers"]):
                r = scan["top_gainers"][idx]
                panel.text(0.04, y, f"{idx + 1}. {r['symbol'][:11]}", color="#e2e8f0", fontsize=13.0, fontweight="bold", ha="left", va="center")
                panel.text(0.47, y, f"{r['pct']:+.2f}%", color="#26a69a", fontsize=13.0, fontweight="bold", ha="right", va="center")
            if idx < len(scan["top_losers"]):
                r = scan["top_losers"][idx]
                panel.text(0.53, y, f"{idx + 1}. {r['symbol'][:11]}", color="#e2e8f0", fontsize=13.0, fontweight="bold", ha="left", va="center")
                panel.text(0.96, y, f"{r['pct']:+.2f}%", color="#ef5350", fontsize=13.0, fontweight="bold", ha="right", va="center")

        if sector_parts:
            panel.text(0.5, 0.075, "   |   ".join(sector_parts), color="#cbd5e1", fontsize=12.2, fontweight="bold", ha="center", va="center")

        fig.text(
            0.5, 0.025,
            f"Updated {now_ist.strftime('%d %b %Y, %I:%M %p IST')}  |  Source: Yahoo Finance (AI Voice Briefing)",
            color="#94a3b8", fontsize=13.0, ha="center",
        )
    else:
        # Exact 1280x720 (Regular YouTube HD)
        fig = plt.figure(figsize=(12.8, 7.2), dpi=100, facecolor="#0b0f17")
        fig.text(0.5, 0.935, "NIFTY 50 & SENSEX — DAILY MARKET & 50-STOCK BRIEFING", color="#ffffff", fontsize=21.5, fontweight="bold", ha="center")
        fig.text(0.5, 0.880, mode_label, color="#f5c542", fontsize=13.2, fontweight="bold", ha="center")

        gs = fig.add_gridspec(1, 2, wspace=0.20, top=0.765, bottom=0.420, left=0.06, right=0.96)
        _draw_index_chart(fig.add_subplot(gs[0]), "NIFTY 50 (^NSEI)", nifty, use_weekly, compact=True)
        _draw_index_chart(fig.add_subplot(gs[1]), "SENSEX (^BSESN)", sensex, use_weekly, compact=True)

        panel = fig.add_axes([0.06, 0.065, 0.90, 0.285], facecolor="#121826")
        panel.set_xlim(0, 1)
        panel.set_ylim(0, 1)
        panel.set_xticks([])
        panel.set_yticks([])
        for sp in panel.spines.values():
            sp.set_color("#334155")
            sp.set_linewidth(1.1)

        panel.text(
            0.03, 0.86,
            f"50-STOCK OBSERVATION ({scan['observed']}/{scan['total']} • {scan['label_tf']}):   ▲ {scan['advances']} UPSIDE   •   ▼ {scan['declines']} DOWNSIDE   •   {scan['unchanged']} FLAT",
            color="#f8fafc", fontsize=10.8, fontweight="bold", ha="left", va="center",
        )
        panel.text(0.97, 0.86, f"BIAS: {scan['bias']} (Avg {scan['avg_pct']:+.2f}%)", color=scan["bias_color"], fontsize=10.8, fontweight="bold", ha="right", va="center")

        bx, by, bw, bh = 0.03, 0.72, 0.94, 0.06
        uw, dw = bw * (scan["advances"] / obs), bw * (scan["declines"] / obs)
        fw = max(0.0, bw - uw - dw)
        panel.add_patch(Rectangle((bx, by), uw, bh, facecolor="#26a69a", edgecolor="none"))
        panel.add_patch(Rectangle((bx + uw, by), fw, bh, facecolor="#64748b", edgecolor="none"))
        panel.add_patch(Rectangle((bx + uw + fw, by), dw, bh, facecolor="#ef5350", edgecolor="none"))

        panel.plot([0.36, 0.36], [0.06, 0.66], color="#334155", linewidth=0.9)
        panel.plot([0.65, 0.65], [0.06, 0.66], color="#334155", linewidth=0.9)

        # Left col: Top 5 Upside
        panel.text(0.03, 0.605, "▲ TOP 5 UPSIDE (GAINERS)", color="#26a69a", fontsize=10.0, fontweight="bold", ha="left", va="center")
        for idx in range(5):
            y = 0.49 - idx * 0.095
            if idx < len(scan["top_gainers"]):
                r = scan["top_gainers"][idx]
                panel.text(0.03, y, f"{idx + 1}. {r['symbol'][:11]}", color="#e2e8f0", fontsize=9.5, fontweight="bold", ha="left", va="center")
                panel.text(0.245, y, f"Rs {r['curr']:,.0f}", color="#94a3b8", fontsize=9.0, ha="right", va="center")
                panel.text(0.34, y, f"{r['pct']:+.2f}%", color="#26a69a", fontsize=9.5, fontweight="bold", ha="right", va="center")

        # Middle col: Key Sectors & Observation Note
        panel.text(0.505, 0.605, "SECTORS & SUMMARY", color="#f5c542", fontsize=9.8, fontweight="bold", ha="center", va="center")
        for s_idx, line in enumerate(sector_parts[:3]):
            panel.text(0.505, 0.47 - s_idx * 0.115, line, color="#e2e8f0", fontsize=9.2, fontweight="bold", ha="center", va="center")
        obs_msg = "Broad upside strength" if scan["advances"] > scan["declines"] else ("Broad downside pressure" if scan["declines"] > scan["advances"] else "Balanced participation")
        panel.text(0.505, 0.115, obs_msg, color=scan["bias_color"], fontsize=9.4, fontweight="bold", ha="center", va="center")

        # Right col: Top 5 Downside
        panel.text(0.675, 0.605, "▼ TOP 5 DOWNSIDE (LOSERS)", color="#ef5350", fontsize=10.0, fontweight="bold", ha="left", va="center")
        for idx in range(5):
            y = 0.49 - idx * 0.095
            if idx < len(scan["top_losers"]):
                r = scan["top_losers"][idx]
                panel.text(0.675, y, f"{idx + 1}. {r['symbol'][:11]}", color="#e2e8f0", fontsize=9.5, fontweight="bold", ha="left", va="center")
                panel.text(0.885, y, f"Rs {r['curr']:,.0f}", color="#94a3b8", fontsize=9.0, ha="right", va="center")
                panel.text(0.97, y, f"{r['pct']:+.2f}%", color="#ef5350", fontsize=9.5, fontweight="bold", ha="right", va="center")

        fig.text(
            0.5, 0.025,
            f"Updated {now_ist.strftime('%d %b %Y, %I:%M %p IST')}  |  Source: Yahoo Finance (delayed/closing data)  |  Informational Only, Not Financial Advice",
            color="#94a3b8", fontsize=10.0, ha="center",
        )

    fig.savefig(out_png, facecolor="#0b0f17")
    plt.close(fig)
    return out_png


async def _edge_save(text: str, out_mp3: str, voice: str) -> None:
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_mp3)


def synth_voice(text: str, out_mp3: str) -> str:
    candidates = [VOICE_NAME] + [v for v in FALLBACK_VOICES if v != VOICE_NAME]
    for voice in candidates:
        try:
            asyncio.run(_edge_save(text, out_mp3, voice))
            if Path(out_mp3).exists() and Path(out_mp3).stat().st_size > 1024:
                print(f"Synthesized {out_mp3} with edge-tts ({voice})")
                return voice
        except Exception as exc:
            print(f"edge-tts failed with {voice}: {exc}")
    tts = gTTS(text=text, lang="en", tld="co.in")
    tts.save(out_mp3)
    print(f"Synthesized {out_mp3} with gTTS fallback")
    return "gTTS-en-in"


def get_audio_duration(mp3_path: str) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", mp3_path],
        capture_output=True, text=True, check=True,
    )
    return float(res.stdout.strip())


def image_and_audio_to_mp4(png_path: str, mp3_path: str, mp4_path: str) -> str:
    total_dur = get_audio_duration(mp3_path) + 0.8
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-loop", "1", "-framerate", "2", "-i", png_path,
            "-i", mp3_path,
            "-t", f"{total_dur:.2f}",
            "-c:v", "libx264", "-tune", "stillimage",
            "-pix_fmt", "yuv420p", "-r", "24",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-af", "apad=pad_dur=0.8",
            "-movflags", "+faststart",
            mp4_path,
        ],
        check=True,
    )
    return mp4_path


def get_youtube_client():
    creds = Credentials(
        token=None,
        refresh_token=YT_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=YT_CLIENT_ID,
        client_secret=YT_CLIENT_SECRET,
        scopes=["https://www.googleapis.com/auth/youtube"],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def upload_video(youtube, mp4_path: str, title: str, description: str, tags: list[str]) -> str:
    clean_title = sanitize_yt_text(title)[:100]
    clean_desc = truncate_utf8(sanitize_yt_text(description), 4900)
    body = {
        "snippet": {
            "title": clean_title,
            "description": clean_desc,
            "tags": tags,
            "categoryId": "25",
        },
        "status": {
            "privacyStatus": YT_PRIVACY,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(mp4_path, chunksize=1024 * 1024, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _, response = request.next_chunk()
    print(f"Uploaded: {clean_title} -> https://youtu.be/{response['id']}")
    return response["id"]


def main():
    episode = load_episode()
    nifty, sensex, sectors, scan, mode_kind, mode_label, use_weekly, now_ist = fetch_market_data()
    short_script, daily_script = build_scripts(episode, nifty, sensex, sectors, scan, mode_kind, use_weekly, now_ist)

    Path("short_script.txt").write_text(short_script + "\n", encoding="utf-8")
    Path("daily_script.txt").write_text(daily_script + "\n", encoding="utf-8")

    render_chart_png(nifty, sensex, sectors, scan, mode_label, use_weekly, now_ist, "nifty_sensex_short.png", vertical=True)
    render_chart_png(nifty, sensex, sectors, scan, mode_label, use_weekly, now_ist, "nifty_sensex_daily.png", vertical=False)

    synth_voice(short_script, "short_voice.mp3")
    synth_voice(daily_script, "daily_voice.mp3")

    image_and_audio_to_mp4("nifty_sensex_short.png", "short_voice.mp3", "nifty_sensex_short.mp4")
    image_and_audio_to_mp4("nifty_sensex_daily.png", "daily_voice.mp3", "nifty_sensex_daily.mp4")

    n_sign = "+" if nifty["diff"] >= 0 else ""
    s_sign = "+" if sensex["diff"] >= 0 else ""
    date_str = now_ist.strftime("%d %b %Y")
    tag_type = {"weekend": "Weekend Recap", "preopen": "Pre-Open Recap", "holiday": "Holiday Recap"}.get(mode_kind, "Daily Briefing")

    base_desc = (
        f"Ep #{episode} — {mode_label}\n\n"
        f"NIFTY 50: {nifty['curr']:,.2f} ({n_sign}{nifty['diff']:,.2f} | {n_sign}{nifty['pct']:.2f}%)\n"
        f"  Open: {nifty['open']:,.2f} | High: {nifty['high']:,.2f} | Low: {nifty['low']:,.2f}\n\n"
        f"SENSEX: {sensex['curr']:,.2f} ({s_sign}{sensex['diff']:,.2f} | {s_sign}{sensex['pct']:.2f}%)\n"
        f"  Open: {sensex['open']:,.2f} | High: {sensex['high']:,.2f} | Low: {sensex['low']:,.2f}\n\n"
        f"{format_scan_for_description(scan)}\n\n"
        "AI-narrated market briefing built with Yahoo Finance delayed/closing data. "
        "For informational purposes only, not financial advice.\n\n"
    )

    short_hashes, short_tags = build_seo_metadata(scan, now_ist, mode="short")
    daily_hashes, daily_tags = build_seo_metadata(scan, now_ist, mode="daily")

    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        print("One or more YouTube secrets missing — videos saved locally as artifacts.")
        save_episode(episode + 1)
        return

    youtube = get_youtube_client()
    upload_video(
        youtube,
        "nifty_sensex_short.mp4",
        f"Nifty {nifty['curr']:,.0f} | Top 5 Up & Down — {date_str} {tag_type}",
        base_desc + short_hashes,
        short_tags,
    )
    upload_video(
        youtube,
        "nifty_sensex_daily.mp4",
        f"Nifty 50 & Sensex + 50-Stock Scan | {date_str} (Ep #{episode})",
        base_desc + daily_hashes,
        daily_tags,
    )
    save_episode(episode + 1)


if __name__ == "__main__":
    main()

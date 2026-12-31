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

IST = ZoneInfo("Asia/Kolkata")
EPISODE_FILE = Path("episode_index.json")

YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_PRIVACY = os.environ.get("YT_PRIVACY", "public").strip() or "public"

# Natural English-only voices (no multilingual models, no API key needed)
VOICE_NAME = os.environ.get("YT_VOICE", "en-US-BrianNeural").strip() or "en-US-BrianNeural"
FALLBACK_VOICES = ["en-US-BrianNeural", "en-US-GuyNeural", "en-IN-PrabhatNeural"]

HEAVYWEIGHTS = {
    "RELIANCE.NS": "Reliance Industries",
    "HDFCBANK.NS": "HDFC Bank",
    "ICICIBANK.NS": "ICICI Bank",
    "INFY.NS": "Infosys",
    "TCS.NS": "TCS",
    "ITC.NS": "ITC",
    "LT.NS": "Larsen and Toubro",
    "SBIN.NS": "State Bank of India",
    "BHARTIARTL.NS": "Bharti Airtel",
    "AXISBANK.NS": "Axis Bank",
}


def load_episode() -> int:
    if EPISODE_FILE.exists():
        try:
            data = json.loads(EPISODE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return int(data.get("episode", 1))
        except Exception:
            pass
    return 1


def save_episode(episode: int) -> None:
    EPISODE_FILE.write_text(
        json.dumps({"episode": episode}, indent=2) + "\n",
        encoding="utf-8",
    )


def download_yf(symbol: str, period: str, interval: str) -> pd.DataFrame:
    last_err = None
    for _ in range(3):
        try:
            df = yf.download(
                symbol,
                period=period,
                interval=interval,
                auto_adjust=True,
                progress=False,
            )
            if df is not None and not df.empty:
                return df
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"No data returned for {symbol}: {last_err}")


def extract_close(df: pd.DataFrame) -> pd.Series:
    if isinstance(df.columns, pd.MultiIndex):
        close = df["Close"].iloc[:, 0]
    else:
        close = df["Close"]
    if isinstance(close, pd.DataFrame):
        close = close.iloc[:, 0]
    close = close.dropna().astype(float)
    if close.index.tz is None:
        close.index = close.index.tz_localize("UTC")
    close.index = close.index.tz_convert(IST)
    return close


def fetch_daily_stat(symbol: str, use_weekly: bool, latest_date):
    try:
        daily = extract_close(download_yf(symbol, "10d", "1d"))
        if len(daily) < 2:
            return None
        curr = float(daily.iloc[-1])
        if use_weekly:
            idx = max(0, len(daily) - 5)
            ref = float(daily.iloc[idx])
        else:
            last_d = daily.index[-1].date()
            ref = float(daily.iloc[-2] if last_d == latest_date else daily.iloc[-1])
        diff = curr - ref
        pct = (diff / ref) * 100.0 if ref else 0.0
        return {"curr": curr, "ref": ref, "diff": diff, "pct": pct}
    except Exception:
        return None


def fetch_heavyweights(use_weekly: bool, latest_date) -> list[dict]:
    movers = []
    for sym, label in HEAVYWEIGHTS.items():
        try:
            hist = yf.Ticker(sym).history(period="10d", interval="1d", auto_adjust=True)
            if hist is None or hist.empty or "Close" not in hist:
                continue
            close = hist["Close"].dropna().astype(float)
            if len(close) < 2:
                continue
            if close.index.tz is None:
                close.index = close.index.tz_localize("UTC")
            close.index = close.index.tz_convert(IST)
            curr = float(close.iloc[-1])
            if use_weekly:
                ref = float(close.iloc[max(0, len(close) - 5)])
            else:
                last_d = close.index[-1].date()
                ref = float(close.iloc[-2] if last_d == latest_date else close.iloc[-1])
            if ref <= 0:
                continue
            pct = ((curr - ref) / ref) * 100.0
            movers.append({"symbol": sym.replace(".NS", ""), "name": label, "curr": curr, "pct": pct})
        except Exception:
            continue
    movers.sort(key=lambda item: item["pct"], reverse=True)
    return movers


def fetch_market_data():
    now_ist = datetime.datetime.now(IST)
    is_weekend = now_ist.weekday() >= 5  # 5 = Saturday, 6 = Sunday

    nifty_5m = extract_close(download_yf("^NSEI", "5d", "5m"))
    latest_date = nifty_5m.index[-1].date()
    use_weekly = is_weekend or (latest_date != now_ist.date())

    if is_weekend:
        mode_label = f"WEEKEND  |  5-DAY RECAP ({now_ist.strftime('%d %b %Y')})"
    elif latest_date != now_ist.date():
        mode_label = f"5-DAY RECAP  |  LAST SESSION {latest_date.strftime('%d %b %Y')}"
    elif now_ist.hour >= 15 and (now_ist.hour > 15 or now_ist.minute >= 30):
        mode_label = f"MARKET CLOSE  |  {now_ist.strftime('%d %b %Y')}"
    else:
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
    movers = fetch_heavyweights(use_weekly, latest_date)
    return nifty, sensex, sectors, movers, mode_label, use_weekly, now_ist


def fmt_pct(pct: float) -> str:
    sign = "+" if pct >= 0 else ""
    return f"{sign}{pct:.2f}%"


def spoken_move(diff: float, pct: float) -> str:
    ap = abs(pct)
    pts = int(round(abs(diff)))
    if ap < 0.12:
        return f"nearly flat, shifting by {pts:,} points"
    verb = "up" if diff > 0 else "down"
    return f"{verb} {pts:,} points, or {ap:.2f} percent"


def describe_intraday_tone(info: dict, use_weekly: bool) -> str:
    span = info["high"] - info["low"]
    if span <= 0:
        return "trading in a tight range"
    pos = (info["curr"] - info["low"]) / span
    if use_weekly:
        if pos >= 0.78:
            return "finishing the week near the top of its five-day range"
        if pos <= 0.25:
            return "ending the week closer to its five-day lows"
        return "settling near the middle of its five-day range"
    if pos >= 0.78:
        return "holding close to the day's high into the finish, showing steady buying interest"
    if pos <= 0.25:
        return "closing near the day's low, pointing to late selling pressure"
    if info["curr"] > info["open"]:
        return "recovering from earlier levels after intraday swings"
    return "drifting slightly below the opening mark through the session"


def build_scripts(episode: int, nifty, sensex, sectors, movers, use_weekly: bool, now_ist):
    date_spoken = now_ist.strftime("%A, %B %d")
    nifty_lvl = f"{int(round(nifty['curr'])):,}"
    sensex_lvl = f"{int(round(sensex['curr'])):,}"
    nifty_high = f"{int(round(nifty['high'])):,}"
    nifty_low = f"{int(round(nifty['low'])):,}"
    sensex_high = f"{int(round(sensex['high'])):,}"
    sensex_low = f"{int(round(sensex['low'])):,}"

    # Vary opening lines across episodes
    if use_weekly:
        openers = [
            f"Markets are closed today, {date_spoken}, so here is your five-day Indian equity recap.",
            f"With NSE and BSE closed on {date_spoken}, let's review how Nifty 50 and Sensex performed over the past five sessions.",
            f"Weekend market wrap for {date_spoken}. Here is the full five-day picture for Indian benchmark indices.",
        ]
    else:
        if abs(nifty["pct"]) >= 1.0:
            mood = "a decisive rally" if nifty["pct"] > 0 else "a sharp pullback"
        elif abs(nifty["pct"]) >= 0.25:
            mood = "a positive session" if nifty["pct"] > 0 else "a softer session"
        else:
            mood = "a range-bound session"
        openers = [
            f"Here is your Indian market briefing for {date_spoken}. Dalal Street wrapped up {mood}.",
            f"Good evening, this is your daily Nifty 50 and Sensex recap for {date_spoken}, following {mood}.",
            f"Market update for {date_spoken}. Indian equities finished {mood} today.",
        ]
    opener = openers[episode % len(openers)]

    # Split real gainers vs losers accurately
    gainers = [m for m in movers if m["pct"] > 0.05]
    losers = [m for m in reversed(movers) if m["pct"] < -0.05]

    sector_bits = []
    if sectors.get("bank_nifty"):
        bn = sectors["bank_nifty"]
        bn_verb = "gained" if bn["pct"] >= 0 else "slipped"
        sector_bits.append(f"Bank Nifty {bn_verb} {abs(bn['pct']):.2f} percent to {int(round(bn['curr'])):,}")
    if sectors.get("nifty_it"):
        it = sectors["nifty_it"]
        it_verb = "added" if it["pct"] >= 0 else "dropped"
        sector_bits.append(f"Nifty IT {it_verb} {abs(it['pct']):.2f} percent")
    sector_sentence = (", while ".join(sector_bits) + ".") if sector_bits else ""

    vix_sentence = ""
    if sectors.get("india_vix"):
        vx = sectors["india_vix"]
        vix_dir = "rose" if vx["diff"] > 0 else "cooled"
        vix_sentence = f"India VIX {vix_dir} {abs(vx['pct']):.1f} percent to {vx['curr']:.2f}."

    # Short script (~25-32 seconds)
    short_parts = [
        opener,
        f"Nifty 50 sits at {nifty_lvl}, {spoken_move(nifty['diff'], nifty['pct'])}.",
        f"Sensex is at {sensex_lvl}, {spoken_move(sensex['diff'], sensex['pct'])}.",
    ]
    if gainers:
        g = gainers[0]
        short_parts.append(f"Among index heavyweights, {g['name']} stood out, up {g['pct']:.2f} percent.")
    if losers:
        lo = losers[0]
        short_parts.append(f"On the downside, {lo['name']} dipped {abs(lo['pct']):.2f} percent.")
    short_parts.append("This update is for informational purposes only.")
    short_script = " ".join(short_parts)

    # Full daily script (~55-80 seconds)
    period_word = "five-day" if use_weekly else "session"
    daily_parts = [
        opener,
        f"Nifty 50 ended at {nifty_lvl}, {spoken_move(nifty['diff'], nifty['pct'])}, "
        f"moving between a {period_word} low of {nifty_low} and a high of {nifty_high}.",
        f"The index was {describe_intraday_tone(nifty, use_weekly)}.",
        f"Meanwhile, the BSE Sensex finished at {sensex_lvl}, {spoken_move(sensex['diff'], sensex['pct'])}, "
        f"trading inside a range of {sensex_low} to {sensex_high}.",
    ]
    if sector_sentence:
        daily_parts.append("Looking at key sectors, " + sector_sentence)
    if vix_sentence:
        daily_parts.append(vix_sentence)
    if gainers:
        top_g = ", and ".join(f"{m['name']} up {m['pct']:.2f} percent" for m in gainers[:2])
        daily_parts.append(f"Top contributors on the positive side included {top_g}.")
    if losers:
        top_l = ", and ".join(f"{m['name']} down {abs(m['pct']):.2f} percent" for m in losers[:2])
        daily_parts.append(f"Dragging the benchmarks lower were {top_l}.")
    if use_weekly:
        daily_parts.append(f"Watching the next trading week, {nifty_low} and {nifty_high} mark the key Nifty range from these past five sessions.")
    else:
        daily_parts.append(f"For the next session, watch {nifty_low} on the downside and {nifty_high} on the upside as immediate reference levels on Nifty 50.")
    daily_parts.append("Data comes from Yahoo Finance and is shared for informational purposes only, not financial advice. Subscribe for the next daily market recap.")
    daily_script = " ".join(daily_parts)

    return short_script, daily_script


def render_chart_png(nifty, sensex, sectors, movers, mode_label: str, use_weekly: bool, now_ist, out_png: str, vertical: bool):
    strip_items = []
    if sectors.get("bank_nifty"):
        bn = sectors["bank_nifty"]
        strip_items.append(f"BANK NIFTY: {bn['curr']:,.0f} ({fmt_pct(bn['pct'])})")
    if sectors.get("nifty_it"):
        it = sectors["nifty_it"]
        strip_items.append(f"NIFTY IT: {it['curr']:,.0f} ({fmt_pct(it['pct'])})")
    if sectors.get("india_vix"):
        vx = sectors["india_vix"]
        strip_items.append(f"INDIA VIX: {vx['curr']:.2f} ({fmt_pct(vx['pct'])})")

    gainer_txt = f"Top Gainer: {movers[0]['symbol']} ({fmt_pct(movers[0]['pct'])})" if movers and movers[0]["pct"] > 0 else ""
    loser_txt = f"Top Laggard: {movers[-1]['symbol']} ({fmt_pct(movers[-1]['pct'])})" if movers and movers[-1]["pct"] < 0 else ""
    mover_line = "   |   ".join(x for x in (gainer_txt, loser_txt) if x)

    if vertical:
        # Exact 1080x1920 (YouTube Shorts HD)
        fig = plt.figure(figsize=(10.8, 19.2), dpi=100, facecolor="#0b0f17")
        gs = fig.add_gridspec(2, 1, hspace=0.30, top=0.84, bottom=0.175, left=0.11, right=0.94)
        axes = [fig.add_subplot(gs[0]), fig.add_subplot(gs[1])]
        fig.text(0.5, 0.942, "NIFTY 50 & SENSEX", color="#ffffff", fontsize=34, fontweight="bold", ha="center")
        fig.text(0.5, 0.906, mode_label, color="#f5c542", fontsize=18.5, fontweight="bold", ha="center")

        strip_ax = fig.add_axes([0.08, 0.055, 0.86, 0.085], facecolor="#121826")
        strip_ax.set_xticks([])
        strip_ax.set_yticks([])
        for sp in strip_ax.spines.values():
            sp.set_color("#334155")
            sp.set_linewidth(1.2)
        if strip_items:
            strip_ax.text(0.5, 0.67, "  |  ".join(strip_items), color="#e2e8f0", fontsize=14.5, fontweight="bold", ha="center", va="center")
        if mover_line:
            strip_ax.text(0.5, 0.30, mover_line, color="#93c5fd", fontsize=14.5, fontweight="bold", ha="center", va="center")

        fig.text(
            0.5, 0.025,
            f"Updated {now_ist.strftime('%d %b %Y, %I:%M %p IST')}  |  Source: Yahoo Finance (AI Voice Briefing)",
            color="#94a3b8", fontsize=13.5, ha="center",
        )
    else:
        # Exact 1280x720 (Regular YouTube HD)
        fig = plt.figure(figsize=(12.8, 7.2), dpi=100, facecolor="#0b0f17")
        gs = fig.add_gridspec(1, 2, wspace=0.20, top=0.73, bottom=0.22, left=0.07, right=0.96)
        axes = [fig.add_subplot(gs[0]), fig.add_subplot(gs[1])]
        fig.text(0.5, 0.928, "NIFTY 50 & SENSEX — DAILY MARKET BRIEFING", color="#ffffff", fontsize=24, fontweight="bold", ha="center")
        fig.text(0.5, 0.870, mode_label, color="#f5c542", fontsize=14.5, fontweight="bold", ha="center")

        strip_ax = fig.add_axes([0.07, 0.078, 0.89, 0.082], facecolor="#121826")
        strip_ax.set_xticks([])
        strip_ax.set_yticks([])
        for sp in strip_ax.spines.values():
            sp.set_color("#334155")
            sp.set_linewidth(1.0)
        line_items = list(strip_items)
        if mover_line:
            line_items.append(mover_line)
        strip_ax.text(0.5, 0.5, "   |   ".join(line_items), color="#e2e8f0", fontsize=10.8, fontweight="bold", ha="center", va="center")

        fig.text(
            0.5, 0.030,
            f"Updated {now_ist.strftime('%d %b %Y, %I:%M %p IST')}  |  Source: Yahoo Finance  |  Informational Only (Not Financial Advice)",
            color="#94a3b8", fontsize=10.5, ha="center",
        )

    for name, info, ax in (("NIFTY 50  (^NSEI)", nifty, axes[0]), ("SENSEX  (^BSESN)", sensex, axes[1])):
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

        ax.axhline(info["ref"], color="#64748b", linestyle=":", linewidth=1.3, alpha=0.9)
        ax.plot(x, y, color=color, linewidth=3.2 if vertical else 2.5)
        ax.fill_between(x, y, low_lim, color=color, alpha=0.15)
        ax.plot([x[-1]], [y[-1]], "o", markersize=10 if vertical else 8, color=color, markeredgecolor="#ffffff", markeredgewidth=1.5)

        ax.grid(color="#1f2937", linestyle="--", linewidth=0.8, alpha=0.85)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#334155")
        ax.spines["bottom"].set_color("#334155")
        ax.yaxis.set_major_formatter(mticker.StrMethodFormatter("{x:,.0f}"))
        ax.tick_params(axis="y", colors="#cbd5e1", labelsize=13 if vertical else 10.5)

        n_ticks = min(5, len(s))
        tick_idx = np.linspace(0, len(s) - 1, n_ticks, dtype=int)
        fmt = "%d %b" if use_weekly else "%H:%M"
        ax.set_xticks(tick_idx)
        ax.set_xticklabels([s.index[i].strftime(fmt) for i in tick_idx], color="#94a3b8", fontsize=12 if vertical else 9.5)

        if vertical:
            ax.text(0.0, 1.045, name, transform=ax.transAxes, color="#e2e8f0", fontsize=21, fontweight="bold")
            ax.text(
                1.0, 1.045,
                f"{info['curr']:,.2f}  ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)",
                transform=ax.transAxes, color=color, fontsize=18.5, fontweight="bold", ha="right",
            )
            ax.text(
                0.02, 0.035,
                f"O: {info['open']:,.2f}   H: {info['high']:,.2f}   L: {info['low']:,.2f}   Ref: {info['ref']:,.2f}",
                transform=ax.transAxes, color="#cbd5e1", fontsize=13.5, fontweight="bold",
            )
        else:
            ax.text(0.0, 1.115, name, transform=ax.transAxes, color="#e2e8f0", fontsize=15, fontweight="bold")
            ax.text(
                0.0, 1.035,
                f"{info['curr']:,.2f}  ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)",
                transform=ax.transAxes, color=color, fontsize=13.5, fontweight="bold",
            )
            ax.text(
                0.02, 0.035,
                f"H: {info['high']:,.2f}   L: {info['low']:,.2f}   Ref: {info['ref']:,.2f}",
                transform=ax.transAxes, color="#cbd5e1", fontsize=9.8, fontweight="bold",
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
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            mp3_path,
        ],
        capture_output=True,
        text=True,
        check=True,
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


def upload_video(youtube, mp4_path: str, title: str, description: str, tags: list[str]):
    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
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
    print(f"Uploaded: {title} -> https://youtu.be/{response['id']}")
    return response["id"]


def main():
    episode = load_episode()
    nifty, sensex, sectors, movers, mode_label, use_weekly, now_ist = fetch_market_data()
    short_script, daily_script = build_scripts(episode, nifty, sensex, sectors, movers, use_weekly, now_ist)

    Path("short_script.txt").write_text(short_script + "\n", encoding="utf-8")
    Path("daily_script.txt").write_text(daily_script + "\n", encoding="utf-8")

    render_chart_png(nifty, sensex, sectors, movers, mode_label, use_weekly, now_ist, "nifty_sensex_short.png", vertical=True)
    render_chart_png(nifty, sensex, sectors, movers, mode_label, use_weekly, now_ist, "nifty_sensex_daily.png", vertical=False)

    synth_voice(short_script, "short_voice.mp3")
    synth_voice(daily_script, "daily_voice.mp3")

    image_and_audio_to_mp4("nifty_sensex_short.png", "short_voice.mp3", "nifty_sensex_short.mp4")
    image_and_audio_to_mp4("nifty_sensex_daily.png", "daily_voice.mp3", "nifty_sensex_daily.mp4")

    n_sign = "+" if nifty["diff"] >= 0 else ""
    s_sign = "+" if sensex["diff"] >= 0 else ""
    date_str = now_ist.strftime("%d %b %Y")
    tag_type = "Weekend Recap" if now_ist.weekday() >= 5 else "Daily Briefing"

    desc = (
        f"Ep #{episode} — {mode_label}\n\n"
        f"NIFTY 50: {nifty['curr']:,.2f} ({n_sign}{nifty['diff']:,.2f} | {n_sign}{nifty['pct']:.2f}%)\n"
        f"  Open: {nifty['open']:,.2f} | High: {nifty['high']:,.2f} | Low: {nifty['low']:,.2f}\n\n"
        f"SENSEX: {sensex['curr']:,.2f} ({s_sign}{sensex['diff']:,.2f} | {s_sign}{sensex['pct']:.2f}%)\n"
        f"  Open: {sensex['open']:,.2f} | High: {sensex['high']:,.2f} | Low: {sensex['low']:,.2f}\n\n"
        "AI-narrated market briefing built with Yahoo Finance delayed/closing data. "
        "For informational purposes only, not financial advice.\n"
        "#Nifty50 #Sensex #StockMarketIndia #NSE #BSE"
    )

    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        print("One or more YouTube secrets missing — videos saved locally as artifacts.")
        save_episode(episode + 1)
        return

    youtube = get_youtube_client()
    upload_video(
        youtube,
        "nifty_sensex_short.mp4",
        f"Nifty {nifty['curr']:,.0f} | Sensex {sensex['curr']:,.0f} — {date_str} {tag_type} #Shorts",
        desc + " #Shorts",
        ["Nifty 50", "Sensex", "Indian Stock Market", "NSE", "BSE", "Shorts"],
    )
    upload_video(
        youtube,
        "nifty_sensex_daily.mp4",
        f"Nifty 50 & Sensex {tag_type} | {date_str} (Ep #{episode})",
        desc,
        ["Nifty 50", "Sensex", "Indian Stock Market", "NSE", "BSE", "Stock Market Today"],
    )
    save_episode(episode + 1)


if __name__ == "__main__":
    main()

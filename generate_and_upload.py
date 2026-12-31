import datetime
import json
import os
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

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

IST = ZoneInfo("Asia/Kolkata")
EPISODE_FILE = Path("episode_index.json")

YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_PRIVACY = os.environ.get("YT_PRIVACY", "public").strip() or "public"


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


def fetch_market_data():
    now_ist = datetime.datetime.now(IST)
    is_weekend = now_ist.weekday() >= 5  # 5 = Saturday, 6 = Sunday

    nifty_5m = extract_close(download_yf("^NSEI", "5d", "5m"))
    latest_date = nifty_5m.index[-1].date()

    use_weekly = is_weekend or (latest_date != now_ist.date())
    if is_weekend:
        mode_label = f"WEEKEND • 5-DAY RECAP ({now_ist.strftime('%d %b %Y')})"
    elif latest_date != now_ist.date():
        mode_label = f"5-DAY RECAP • LAST SESSION {latest_date.strftime('%d %b %Y')}"
    elif now_ist.hour >= 15 and (now_ist.hour > 15 or now_ist.minute >= 30):
        mode_label = f"MARKET CLOSE • {now_ist.strftime('%d %b %Y')}"
    else:
        mode_label = f"MARKET SNAPSHOT • {now_ist.strftime('%d %b %Y, %H:%M IST')}"

    def build_item(symbol: str, pre_series: pd.Series | None = None):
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

    nifty = build_item("^NSEI", pre_series=nifty_5m)
    sensex = build_item("^BSESN")
    return nifty, sensex, mode_label, use_weekly, now_ist


def render_chart_png(nifty, sensex, mode_label: str, use_weekly: bool, now_ist, out_png: str, vertical: bool):
    if vertical:
        # Exact 1080x1920 (YouTube Shorts HD)
        fig = plt.figure(figsize=(10.8, 19.2), dpi=100, facecolor="#0b0f17")
        gs = fig.add_gridspec(2, 1, hspace=0.30, top=0.82, bottom=0.075, left=0.11, right=0.94)
        axes = [fig.add_subplot(gs[0]), fig.add_subplot(gs[1])]
        fig.text(0.5, 0.935, "NIFTY 50 & SENSEX", color="#ffffff", fontsize=34, fontweight="bold", ha="center")
        fig.text(0.5, 0.897, mode_label, color="#f5c542", fontsize=19, fontweight="bold", ha="center")
        fig.text(
            0.5, 0.032,
            f"Updated {now_ist.strftime('%d %b %Y • %I:%M %p IST')}  |  Source: Yahoo Finance",
            color="#94a3b8", fontsize=14, ha="center",
        )
    else:
        # Exact 1280x720 (Regular YouTube HD, side-by-side)
        fig = plt.figure(figsize=(12.8, 7.2), dpi=100, facecolor="#0b0f17")
        gs = fig.add_gridspec(1, 2, wspace=0.20, top=0.72, bottom=0.15, left=0.07, right=0.96)
        axes = [fig.add_subplot(gs[0]), fig.add_subplot(gs[1])]
        fig.text(0.5, 0.925, "NIFTY 50 & SENSEX — DAILY MARKET CHART", color="#ffffff", fontsize=25, fontweight="bold", ha="center")
        fig.text(0.5, 0.865, mode_label, color="#f5c542", fontsize=14.5, fontweight="bold", ha="center")
        fig.text(
            0.5, 0.04,
            f"Updated {now_ist.strftime('%d %b %Y • %I:%M %p IST')}  |  Source: Yahoo Finance (Delayed / Closing Data)",
            color="#94a3b8", fontsize=11, ha="center",
        )

    items = [("NIFTY 50  (^NSEI)", nifty, axes[0]), ("SENSEX  (^BSESN)", sensex, axes[1])]
    for name, info, ax in items:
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

        # Clean time labels (5 evenly spaced ticks)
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
                transform=ax.transAxes, color=color, fontsize=19, fontweight="bold", ha="right",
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


def image_to_mp4(png_path: str, mp4_path: str, duration_sec: int) -> str:
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-loop", "1", "-i", png_path,
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-t", str(duration_sec),
            "-c:v", "libx264", "-tune", "stillimage",
            "-pix_fmt", "yuv420p", "-r", "24",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest", "-movflags", "+faststart",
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
    nifty, sensex, mode_label, use_weekly, now_ist = fetch_market_data()

    render_chart_png(nifty, sensex, mode_label, use_weekly, now_ist, "nifty_sensex_short.png", vertical=True)
    render_chart_png(nifty, sensex, mode_label, use_weekly, now_ist, "nifty_sensex_daily.png", vertical=False)

    image_to_mp4("nifty_sensex_short.png", "nifty_sensex_short.mp4", duration_sec=15)
    image_to_mp4("nifty_sensex_daily.png", "nifty_sensex_daily.mp4", duration_sec=20)

    n_sign = "+" if nifty["diff"] >= 0 else ""
    s_sign = "+" if sensex["diff"] >= 0 else ""
    date_str = now_ist.strftime("%d %b %Y")
    tag_type = "Weekend Recap" if now_ist.weekday() >= 5 else "Daily Chart"

    desc = (
        f"Ep #{episode} — {mode_label}\n\n"
        f"NIFTY 50: {nifty['curr']:,.2f} ({n_sign}{nifty['diff']:,.2f} | {n_sign}{nifty['pct']:.2f}%)\n"
        f"  Open: {nifty['open']:,.2f} | High: {nifty['high']:,.2f} | Low: {nifty['low']:,.2f}\n\n"
        f"SENSEX: {sensex['curr']:,.2f} ({s_sign}{sensex['diff']:,.2f} | {s_sign}{sensex['pct']:.2f}%)\n"
        f"  Open: {sensex['open']:,.2f} | High: {sensex['high']:,.2f} | Low: {sensex['low']:,.2f}\n\n"
        "Data source: Yahoo Finance (delayed/closing data). For informational purposes only.\n"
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

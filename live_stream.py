import datetime
import io
import os
import signal
import subprocess
import threading
import time
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.ticker as mticker
import numpy as np
import pandas as pd
import yfinance as yf
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

IST = ZoneInfo("Asia/Kolkata")

YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_PRIVACY = os.environ.get("YT_PRIVACY", "public").strip() or "public"

TEST_MINUTES = int(os.environ.get("TEST_MINUTES", "0").strip() or "0")
REFRESH_SECONDS = max(30, int(os.environ.get("REFRESH_SECONDS", "60").strip() or "60"))

STOP_EVENT = threading.Event()


def _handle_stop(signum, frame):
    print(f"Received signal {signum} — shutting down stream cleanly...")
    STOP_EVENT.set()


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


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
    raise RuntimeError(f"No data for {symbol}: {last_err}")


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


class MarketDataFetcher:
    def __init__(self):
        self.prev_closes = {}
        self.prev_cache_time = 0.0

    def _get_prev_close(self, symbol: str, session_date) -> float | None:
        now = time.monotonic()
        if symbol in self.prev_closes and (now - self.prev_cache_time) < 1800:
            return self.prev_closes[symbol]
        try:
            daily = extract_close(download_yf(symbol, "10d", "1d"))
            if len(daily) >= 2:
                last_d = daily.index[-1].date()
                val = float(daily.iloc[-2] if last_d == session_date else daily.iloc[-1])
                self.prev_closes[symbol] = val
                self.prev_cache_time = now
                return val
        except Exception:
            pass
        return self.prev_closes.get(symbol)

    def fetch_snapshot(self):
        now_ist = datetime.datetime.now(IST)
        nifty_raw = extract_close(download_yf("^NSEI", "5d", "5m"))
        latest_date = nifty_raw.index[-1].date()
        is_today_live = latest_date == now_ist.date()

        def build_index(symbol: str, pre_raw: pd.Series | None = None):
            raw = pre_raw if pre_raw is not None else extract_close(download_yf(symbol, "5d", "5m"))
            series = raw[raw.index.date == latest_date]
            if len(series) < 2:
                series = raw.tail(75)
            prev = self._get_prev_close(symbol, latest_date) or float(series.iloc[0])
            curr = float(series.iloc[-1])
            diff = curr - prev
            pct = (diff / prev) * 100.0 if prev else 0.0
            return {
                "series": series,
                "ref": prev,
                "curr": curr,
                "diff": diff,
                "pct": pct,
                "high": float(series.max()),
                "low": float(series.min()),
            }

        nifty = build_index("^NSEI", pre_raw=nifty_raw)
        sensex = build_index("^BSESN")

        extras = {}
        for key, sym in (("BANK NIFTY", "^NSEBANK"), ("INDIA VIX", "^INDIAVIX")):
            try:
                raw = extract_close(download_yf(sym, "5d", "5m"))
                s = raw[raw.index.date == latest_date]
                if len(s) >= 1:
                    curr = float(s.iloc[-1])
                    prev = self._get_prev_close(sym, latest_date) or float(s.iloc[0])
                    pct = ((curr - prev) / prev) * 100.0 if prev else 0.0
                    extras[key] = {"curr": curr, "pct": pct}
            except Exception:
                continue

        if is_today_live and (now_ist.hour, now_ist.minute) < (15, 30):
            status_text = f"● LIVE  |  {now_ist.strftime('%d %b %Y  %I:%M:%S %p IST')}"
            status_color = "#ef4444"
        elif now_ist.weekday() < 5 and (now_ist.hour, now_ist.minute) < (9, 20):
            status_text = f"PRE-OPEN (OPENS 9:15 AM IST)  |  LAST: {latest_date.strftime('%d %b %Y')}"
            status_color = "#f5c542"
        elif is_today_live:
            status_text = f"MARKET CLOSED  |  {now_ist.strftime('%d %b %Y  %I:%M %p IST')}"
            status_color = "#94a3b8"
        else:
            status_text = f"TEST / LAST SESSION  |  {latest_date.strftime('%d %b %Y')}"
            status_color = "#f5c542"

        return {
            "nifty": nifty,
            "sensex": sensex,
            "extras": extras,
            "status_text": status_text,
            "status_color": status_color,
            "latest_date": latest_date,
            "is_today_live": is_today_live,
            "now_ist": now_ist,
        }


def render_live_png(snap: dict) -> bytes:
    """Thread-safe OOP Matplotlib render producing exact 1280x720 PNG bytes."""
    fig = Figure(figsize=(12.8, 7.2), dpi=100, facecolor="#0b0f17")
    FigureCanvasAgg(fig)
    gs = fig.add_gridspec(1, 2, wspace=0.19, top=0.73, bottom=0.22, left=0.07, right=0.96)
    axes = [fig.add_subplot(gs[0]), fig.add_subplot(gs[1])]

    fig.text(
        0.5, 0.928, "NIFTY 50 & SENSEX — LIVE MARKET CHART",
        color="#ffffff", fontsize=24, fontweight="bold", ha="center",
    )
    fig.text(
        0.5, 0.868, snap["status_text"],
        color=snap["status_color"], fontsize=14.5, fontweight="bold", ha="center",
    )

    for name, info, ax in (("NIFTY 50  (^NSEI)", snap["nifty"], axes[0]), ("SENSEX  (^BSESN)", snap["sensex"], axes[1])):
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
        ax.plot(x, y, color=color, linewidth=2.6)
        ax.fill_between(x, y, low_lim, color=color, alpha=0.16)
        ax.plot([x[-1]], [y[-1]], "o", markersize=8.5, color=color, markeredgecolor="#ffffff", markeredgewidth=1.5)

        ax.grid(color="#1f2937", linestyle="--", linewidth=0.8, alpha=0.85)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#334155")
        ax.spines["bottom"].set_color("#334155")
        ax.yaxis.set_major_formatter(mticker.StrMethodFormatter("{x:,.0f}"))
        ax.tick_params(axis="y", colors="#cbd5e1", labelsize=10.5)

        n_ticks = min(5, len(s))
        tick_idx = np.linspace(0, len(s) - 1, n_ticks, dtype=int)
        ax.set_xticks(tick_idx)
        ax.set_xticklabels([s.index[i].strftime("%H:%M") for i in tick_idx], color="#94a3b8", fontsize=9.5)

        ax.text(0.0, 1.115, name, transform=ax.transAxes, color="#e2e8f0", fontsize=15, fontweight="bold")
        ax.text(
            0.0, 1.032,
            f"{info['curr']:,.2f}  ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)",
            transform=ax.transAxes, color=color, fontsize=14, fontweight="bold",
        )
        ax.text(
            0.02, 0.035,
            f"H: {info['high']:,.2f}   L: {info['low']:,.2f}   Prev Close: {info['ref']:,.2f}",
            transform=ax.transAxes, color="#cbd5e1", fontsize=9.8, fontweight="bold",
        )

    strip_ax = fig.add_axes([0.07, 0.078, 0.89, 0.082], facecolor="#121826")
    strip_ax.set_xticks([])
    strip_ax.set_yticks([])
    for sp in strip_ax.spines.values():
        sp.set_color("#334155")
        sp.set_linewidth(1.0)

    strip_parts = []
    for k, v in snap["extras"].items():
        sgn = "+" if v["pct"] >= 0 else ""
        fmt_val = f"{v['curr']:.2f}" if "VIX" in k else f"{v['curr']:,.0f}"
        strip_parts.append(f"{k}: {fmt_val} ({sgn}{v['pct']:.2f}%)")
    strip_parts.append(f"Auto-refresh: every {REFRESH_SECONDS}s")
    strip_ax.text(
        0.5, 0.5, "     |     ".join(strip_parts),
        color="#e2e8f0", fontsize=11.5, fontweight="bold", ha="center", va="center",
    )

    fig.text(
        0.5, 0.030,
        "Data source: Yahoo Finance (delayed quotes, not exchange tick-by-tick)  |  Informational only, not financial advice",
        color="#94a3b8", fontsize=10.2, ha="center",
    )

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="#0b0f17")
    return buf.getvalue()


def get_youtube_client():
    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        raise RuntimeError("Missing YT_CLIENT_ID, YT_CLIENT_SECRET, or YT_REFRESH_TOKEN secret.")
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


def create_live_broadcast(youtube, title: str, description: str):
    start_iso = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    broadcast = youtube.liveBroadcasts().insert(
        part="snippet,status,contentDetails",
        body={
            "snippet": {
                "title": title[:100],
                "description": description,
                "scheduledStartTime": start_iso,
            },
            "status": {
                "privacyStatus": YT_PRIVACY,
                "selfDeclaredMadeForKids": False,
            },
            "contentDetails": {
                "enableAutoStart": True,
                "enableAutoStop": True,
                "enableDvr": True,
                "latencyPreference": "normal",
            },
        },
    ).execute()

    stream = youtube.liveStreams().insert(
        part="snippet,cdn,contentDetails",
        body={
            "snippet": {"title": title[:100]},
            "cdn": {
                "frameRate": "30fps",
                "ingestionType": "rtmp",
                "resolution": "720p",
            },
            "contentDetails": {"isReusable": False},
        },
    ).execute()

    broadcast_id = broadcast["id"]
    stream_id = stream["id"]
    youtube.liveBroadcasts().bind(
        part="id,contentDetails",
        id=broadcast_id,
        streamId=stream_id,
    ).execute()

    info = stream["cdn"]["ingestionInfo"]
    rtmp_url = f"{info['ingestionAddress']}/{info['streamName']}"
    print(f"Created YouTube Live broadcast: https://www.youtube.com/watch?v={broadcast_id}")
    return broadcast_id, rtmp_url


def complete_broadcast(youtube, broadcast_id: str):
    try:
        youtube.liveBroadcasts().transition(
            broadcastStatus="complete",
            id=broadcast_id,
            part="id,status",
        ).execute()
        print(f"Marked broadcast {broadcast_id} complete.")
    except Exception as exc:
        print(f"Broadcast completion skipped/handled by auto-stop: {exc}")


def compute_end_time_ist(now_ist: datetime.datetime):
    if TEST_MINUTES > 0:
        return now_ist + datetime.timedelta(minutes=TEST_MINUTES), "Test Stream"
    if now_ist.weekday() >= 5:
        print("Weekend detected and TEST_MINUTES=0 — exiting without going live.")
        return None, ""
    if (now_ist.hour, now_ist.minute) < (12, 20):
        end = now_ist.replace(hour=12, minute=25, second=0, microsecond=0)
        return end, "Morning Session (Part 1)"
    if (now_ist.hour, now_ist.minute) < (15, 30):
        end = now_ist.replace(hour=15, minute=35, second=0, microsecond=0)
        return end, "Afternoon Session (Part 2)"
    print("Outside Indian market hours (9:15 AM - 3:30 PM IST) — exiting.")
    return None, ""


def main():
    now_ist = datetime.datetime.now(IST)
    end_ist, session_label = compute_end_time_ist(now_ist)
    if end_ist is None or end_ist <= now_ist:
        return

    fetcher = MarketDataFetcher()
    initial_snap = fetcher.fetch_snapshot()

    # Auto-skip weekday NSE/BSE holidays once market is open past 9:45 AM IST
    if TEST_MINUTES == 0 and not initial_snap["is_today_live"] and (now_ist.hour, now_ist.minute) >= (9, 45):
        print(f"No live bars for {now_ist.date()} — market holiday detected. Exiting.")
        return

    frame_lock = threading.Lock()
    state = {"png": render_live_png(initial_snap), "last_snap": initial_snap}

    def refresher():
        while not STOP_EVENT.is_set():
            if STOP_EVENT.wait(REFRESH_SECONDS):
                break
            try:
                snap = fetcher.fetch_snapshot()
                cur = datetime.datetime.now(IST)
                if TEST_MINUTES == 0 and not snap["is_today_live"] and (cur.hour, cur.minute) >= (9, 45):
                    print("Confirmed market holiday (no intraday data) — ending stream.")
                    STOP_EVENT.set()
                    break
                png = render_live_png(snap)
                with frame_lock:
                    state["png"] = png
                    state["last_snap"] = snap
                print(
                    f"[{cur.strftime('%H:%M:%S IST')}] Nifty {snap['nifty']['curr']:,.2f} | "
                    f"Sensex {snap['sensex']['curr']:,.2f}"
                )
            except Exception as exc:
                print(f"Refresh error (keeping last frame): {exc}")

    date_str = now_ist.strftime("%d %b %Y")
    title = f"LIVE: Nifty 50 & Sensex Chart — {date_str} | {session_label}"
    desc = (
        f"Automated live market chart for Nifty 50 (^NSEI) and BSE Sensex (^BSESN) — {session_label} ({date_str}).\n\n"
        f"Chart refreshes every {REFRESH_SECONDS} seconds using Yahoo Finance delayed index data.\n"
        "For informational purposes only, not financial advice.\n\n"
        "#Live #Nifty50 #Sensex #StockMarketIndia #ShareMarketLive"
    )

    youtube = get_youtube_client()
    broadcast_id, rtmp_url = create_live_broadcast(youtube, title, desc)

    refresh_thread = threading.Thread(target=refresher, daemon=True)
    refresh_thread.start()

    ffmpeg_cmd = [
        "ffmpeg", "-y", "-loglevel", "warning",
        "-thread_queue_size", "1024",
        "-f", "image2pipe", "-vcodec", "png", "-framerate", "1", "-i", "-",
        "-thread_queue_size", "1024",
        "-re", "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-pix_fmt", "yuv420p", "-r", "30",
        "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
        "-b:v", "2000k", "-minrate", "2000k", "-maxrate", "2000k", "-bufsize", "4000k",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-shortest",
        "-f", "flv", rtmp_url,
    ]

    print(f"Streaming until {end_ist.strftime('%I:%M %p IST')}...")
    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)
    try:
        next_tick = time.monotonic()
        while not STOP_EVENT.is_set() and datetime.datetime.now(IST) < end_ist:
            if proc.poll() is not None:
                print(f"FFmpeg exited early with code {proc.returncode}")
                break
            with frame_lock:
                frame = state["png"]
            try:
                proc.stdin.write(frame)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                print(f"RTMP pipe closed: {exc}")
                break
            next_tick += 1.0
            sleep_for = next_tick - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)
            else:
                next_tick = time.monotonic()
    finally:
        STOP_EVENT.set()
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
        complete_broadcast(youtube, broadcast_id)


if __name__ == "__main__":
    main()

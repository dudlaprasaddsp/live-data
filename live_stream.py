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
from googleapiclient.errors import HttpError
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle

IST = ZoneInfo("Asia/Kolkata")

YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()
YT_PRIVACY = os.environ.get("YT_PRIVACY", "public").strip() or "public"

INDEX_TARGET = os.environ.get("INDEX_TARGET", "both").strip().lower() or "both"
if INDEX_TARGET not in ("nifty", "sensex", "both"):
    INDEX_TARGET = "both"

CANDLE_INTERVAL = os.environ.get("CANDLE_INTERVAL", "5m").strip() or "5m"
if CANDLE_INTERVAL not in ("1m", "2m", "5m", "15m", "30m"):
    CANDLE_INTERVAL = "5m"

TEST_MINUTES = int(os.environ.get("TEST_MINUTES", "0").strip() or "0")
REFRESH_SECONDS = max(30, int(os.environ.get("REFRESH_SECONDS", "60").strip() or "60"))
START_DELAY_SEC = max(0, int(os.environ.get("START_DELAY_SEC", "0").strip() or "0"))

STOP_EVENT = threading.Event()


def _handle_stop(signum, frame):
    print(f"Received signal {signum} — shutting down {INDEX_TARGET} stream cleanly...")
    STOP_EVENT.set()


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


def sanitize_yt_text(text: str) -> str:
    return text.replace("<", "").replace(">", "")


def _api_retry(fn, label: str, attempts: int = 3):
    last_err = None
    for i in range(attempts):
        try:
            return fn()
        except HttpError as exc:
            last_err = exc
            if exc.resp.status in (403, 429, 500, 503) and i < attempts - 1:
                wait_s = 10 * (i + 1)
                print(f"{label} hit HTTP {exc.resp.status}, retrying in {wait_s}s...")
                time.sleep(wait_s)
                continue
            raise
    raise last_err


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
        time.sleep(2)
    raise RuntimeError(f"No data for {symbol}: {last_err}")


def extract_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    """Safely normalize OHLC columns across yfinance versions and convert to IST."""
    if isinstance(df.columns, pd.MultiIndex):
        lvl0 = set(df.columns.get_level_values(0))
        if {"Open", "High", "Low", "Close"}.issubset(lvl0):
            cols = {}
            for col in ("Open", "High", "Low", "Close", "Volume"):
                if col in lvl0:
                    sub = df[col]
                    cols[col] = sub.iloc[:, 0] if isinstance(sub, pd.DataFrame) else sub
            out = pd.DataFrame(cols)
        else:
            out = df.copy()
            out.columns = out.columns.get_level_values(-1)
    else:
        out = df.copy()

    required = ["Open", "High", "Low", "Close"]
    for col in required:
        if col not in out.columns:
            raise RuntimeError(f"Missing column '{col}' in market data.")
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out[required].dropna()
    out = out[
        (out["Open"] > 0)
        & (out["High"] > 0)
        & (out["Low"] > 0)
        & (out["Close"] > 0)
        & (out["High"] >= out["Low"])
    ]
    if out.empty:
        raise RuntimeError("No valid OHLC rows after cleaning.")

    if out.index.tz is None:
        out.index = out.index.tz_localize("UTC")
    out.index = out.index.tz_convert(IST)
    return out


def detect_candlestick_patterns(df: pd.DataFrame) -> list[dict]:
    """Detect classic Japanese candlestick patterns on an OHLC DataFrame."""
    n = len(df)
    if n < 5:
        return []

    opens = df["Open"].values.astype(float)
    highs = df["High"].values.astype(float)
    lows = df["Low"].values.astype(float)
    closes = df["Close"].values.astype(float)

    ranges = np.maximum(highs - lows, 0.0)
    bodies = np.abs(closes - opens)
    upper_wicks = highs - np.maximum(opens, closes)
    lower_wicks = np.minimum(opens, closes) - lows

    nonzero = ranges[ranges > 0]
    if len(nonzero) == 0:
        return []
    avg_range = float(np.median(nonzero))
    min_meaningful = avg_range * 0.25

    patterns = []
    for i in range(n):
        rng = ranges[i]
        if rng <= 0:
            continue
        body = bodies[i]
        up = upper_wicks[i]
        lo = lower_wicks[i]
        is_bull = closes[i] > opens[i]
        is_bear = closes[i] < opens[i]

        trend_down = False
        trend_up = False
        if i >= 4:
            move = closes[i - 1] - closes[i - 4]
            trend_down = move < -avg_range * 0.5
            trend_up = move > avg_range * 0.5

        found = None

        # 3-candle patterns (checked first so they take priority over 1-candle hits)
        if i >= 2 and ranges[i - 2] > min_meaningful and rng > min_meaningful:
            c1_bull = closes[i - 2] > opens[i - 2]
            c1_bear = closes[i - 2] < opens[i - 2]
            c1_body = bodies[i - 2]
            c2_body = bodies[i - 1]
            c1_mid = (opens[i - 2] + closes[i - 2]) / 2.0

            if (
                c1_bear and c1_body >= avg_range * 0.45
                and c2_body <= c1_body * 0.40
                and is_bull and body >= avg_range * 0.35 and closes[i] > c1_mid
            ):
                found = ("Morning Star", "MS", "bull")
            elif (
                c1_bull and c1_body >= avg_range * 0.45
                and c2_body <= c1_body * 0.40
                and is_bear and body >= avg_range * 0.35 and closes[i] < c1_mid
            ):
                found = ("Evening Star", "ES", "bear")

        # 2-candle patterns
        if found is None and i >= 1 and ranges[i - 1] > min_meaningful and rng > min_meaningful:
            prev_bull = closes[i - 1] > opens[i - 1]
            prev_bear = closes[i - 1] < opens[i - 1]
            prev_body = bodies[i - 1]
            if prev_body >= avg_range * 0.15 and body > prev_body:
                if prev_bear and is_bull and opens[i] <= closes[i - 1] and closes[i] >= opens[i - 1]:
                    found = ("Bullish Engulfing", "BE+", "bull")
                elif prev_bull and is_bear and opens[i] >= closes[i - 1] and closes[i] <= opens[i - 1]:
                    found = ("Bearish Engulfing", "BE-", "bear")

        # 1-candle patterns
        if found is None and rng >= min_meaningful:
            if body <= rng * 0.10:
                found = ("Doji", "DJ", "neutral")
            elif body <= rng * 0.35 and lo >= body * 2.0 and up <= body * 0.5:
                if trend_down:
                    found = ("Hammer", "HM", "bull")
                elif trend_up:
                    found = ("Hanging Man", "HG", "bear")
            elif body <= rng * 0.35 and up >= body * 2.0 and lo <= body * 0.5:
                if trend_up:
                    found = ("Shooting Star", "SS", "bear")
                elif trend_down:
                    found = ("Inv. Hammer", "IH", "bull")
            elif body >= rng * 0.85 and rng >= avg_range * 0.70:
                if is_bull:
                    found = ("Bull Marubozu", "MB+", "bull")
                elif is_bear:
                    found = ("Bear Marubozu", "MB-", "bear")

        if found is not None:
            full_name, code, bias = found
            patterns.append({
                "idx": i,
                "time": df.index[i],
                "name": full_name,
                "code": code,
                "bias": bias,
                "high": float(highs[i]),
                "low": float(lows[i]),
                "is_forming": (i == n - 1),
            })

    return patterns


class MarketDataFetcher:
    def __init__(self, target: str, interval: str):
        self.target = target
        self.interval = interval
        self.period = "5d"
        self.prev_closes = {}
        self.prev_cache_time = 0.0

    def _get_prev_close(self, symbol: str, session_date) -> float | None:
        now = time.monotonic()
        if symbol in self.prev_closes and (now - self.prev_cache_time) < 1800:
            return self.prev_closes[symbol]
        try:
            daily = extract_ohlc(download_yf(symbol, "10d", "1d"))
            if len(daily) >= 2:
                last_d = daily.index[-1].date()
                val = float(daily["Close"].iloc[-2] if last_d == session_date else daily["Close"].iloc[-1])
                self.prev_closes[symbol] = val
                self.prev_cache_time = now
                return val
        except Exception:
            pass
        return self.prev_closes.get(symbol)

    def fetch_snapshot(self):
        now_ist = datetime.datetime.now(IST)
        primary_sym = "^BSESN" if self.target == "sensex" else "^NSEI"
        primary_raw = extract_ohlc(download_yf(primary_sym, self.period, self.interval))
        latest_date = primary_raw.index[-1].date()
        is_today_live = latest_date == now_ist.date()

        max_candles = 30 if self.target == "both" else 50

        def build_index(symbol: str, pre_raw: pd.DataFrame | None = None):
            raw = pre_raw if pre_raw is not None else extract_ohlc(download_yf(symbol, self.period, self.interval))
            session_df = raw[raw.index.date == latest_date]
            # Keep previous bars for warm EMA/pattern context, display latest max_candles
            if len(session_df) < 12:
                calc_df = raw.tail(max_candles + 25).copy()
                display_count = min(max_candles, len(calc_df))
                ref_df = session_df if len(session_df) >= 1 else calc_df
            else:
                calc_df = session_df.copy()
                display_count = min(max_candles, len(calc_df))
                ref_df = session_df

            calc_df["EMA9"] = calc_df["Close"].ewm(span=9, adjust=False).mean()
            calc_df["EMA21"] = calc_df["Close"].ewm(span=21, adjust=False).mean()

            view_df = calc_df.tail(display_count).copy()
            patterns = detect_candlestick_patterns(view_df)

            prev = self._get_prev_close(symbol, latest_date) or float(ref_df["Open"].iloc[0])
            curr = float(ref_df["Close"].iloc[-1])
            diff = curr - prev
            pct = (diff / prev) * 100.0 if prev else 0.0
            return {
                "df": view_df,
                "patterns": patterns,
                "ref": prev,
                "curr": curr,
                "diff": diff,
                "pct": pct,
                "open": float(ref_df["Open"].iloc[0]),
                "high": float(ref_df["High"].max()),
                "low": float(ref_df["Low"].min()),
            }

        nifty = None
        sensex = None
        if self.target == "nifty":
            nifty = build_index("^NSEI", pre_raw=primary_raw)
        elif self.target == "sensex":
            sensex = build_index("^BSESN", pre_raw=primary_raw)
        else:
            nifty = build_index("^NSEI", pre_raw=primary_raw)
            sensex = build_index("^BSESN")

        if self.target == "nifty":
            extra_symbols = [
                ("SENSEX", "^BSESN"),
                ("BANK NIFTY", "^NSEBANK"),
                ("NIFTY IT", "^CNXIT"),
                ("INDIA VIX", "^INDIAVIX"),
            ]
        elif self.target == "sensex":
            extra_symbols = [
                ("NIFTY 50", "^NSEI"),
                ("BANK NIFTY", "^NSEBANK"),
                ("NIFTY IT", "^CNXIT"),
                ("INDIA VIX", "^INDIAVIX"),
            ]
        else:
            extra_symbols = [
                ("BANK NIFTY", "^NSEBANK"),
                ("INDIA VIX", "^INDIAVIX"),
            ]

        extras = {}
        for key, sym in extra_symbols:
            try:
                raw = extract_ohlc(download_yf(sym, self.period, self.interval))
                s = raw[raw.index.date == latest_date]
                if len(s) >= 1:
                    curr = float(s["Close"].iloc[-1])
                    prev = self._get_prev_close(sym, latest_date) or float(s["Open"].iloc[0])
                    pct = ((curr - prev) / prev) * 100.0 if prev else 0.0
                    extras[key] = {"curr": curr, "pct": pct}
            except Exception:
                continue

        if is_today_live and (now_ist.hour, now_ist.minute) < (15, 30):
            status_text = f"● LIVE {self.interval.upper()} CANDLES  |  {now_ist.strftime('%d %b %Y  %I:%M:%S %p IST')}"
            status_color = "#ef4444"
        elif now_ist.weekday() < 5 and (now_ist.hour, now_ist.minute) < (9, 20):
            status_text = f"PRE-OPEN (OPENS 9:15 AM IST)  |  LAST {self.interval.upper()}: {latest_date.strftime('%d %b %Y')}"
            status_color = "#f5c542"
        elif is_today_live:
            status_text = f"MARKET CLOSE ({self.interval.upper()})  |  {now_ist.strftime('%d %b %Y  %I:%M %p IST')}"
            status_color = "#94a3b8"
        else:
            status_text = f"TEST / LAST SESSION ({self.interval.upper()})  |  {latest_date.strftime('%d %b %Y')}"
            status_color = "#f5c542"

        return {
            "target": self.target,
            "interval": self.interval,
            "nifty": nifty,
            "sensex": sensex,
            "extras": extras,
            "status_text": status_text,
            "status_color": status_color,
            "latest_date": latest_date,
            "is_today_live": is_today_live,
            "now_ist": now_ist,
        }


def _bias_color(bias: str) -> str:
    if bias == "bull":
        return "#26a69a"
    if bias == "bear":
        return "#ef5350"
    return "#f5c542"


def _format_latest_pattern(info: dict, label: str = "") -> tuple[str, str]:
    pats = info["patterns"]
    prefix = f"{label}: " if label else "LATEST PATTERN: "
    if not pats:
        return f"{prefix}None detected in current window", "#94a3b8"
    p = pats[-1]
    state = "Forming" if p["is_forming"] else "Confirmed"
    bias_txt = "BULLISH" if p["bias"] == "bull" else ("BEARISH" if p["bias"] == "bear" else "NEUTRAL")
    t_str = p["time"].strftime("%H:%M IST")
    return f"{prefix}{p['name']} [{bias_txt}] at {t_str} ({state})", _bias_color(p["bias"])


def _draw_candlestick_panel(ax, name: str, info: dict, single_mode: bool):
    df = info["df"]
    n = len(df)
    x = np.arange(n)
    opens = df["Open"].values.astype(float)
    highs = df["High"].values.astype(float)
    lows = df["Low"].values.astype(float)
    closes = df["Close"].values.astype(float)

    bull_color = "#26a69a"
    bear_color = "#ef5350"
    idx_color = bull_color if info["diff"] >= 0 else bear_color
    sign = "+" if info["diff"] >= 0 else ""

    ax.set_facecolor("#121826")
    ymin = float(np.min(lows))
    ymax = float(np.max(highs))
    span = max(ymax - ymin, info["ref"] * 0.002)
    low_lim = ymin - span * 0.24
    high_lim = ymax + span * 0.24
    min_body = span * 0.008

    # Draw wicks and candle bodies
    width = 0.62 if single_mode else 0.58
    colors = [bull_color if closes[i] >= opens[i] else bear_color for i in range(n)]
    ax.vlines(x, lows, highs, color=colors, linewidth=1.6 if single_mode else 1.25, zorder=2)

    for i in range(n):
        body_bottom = min(opens[i], closes[i])
        body_height = max(abs(closes[i] - opens[i]), min_body)
        rect = Rectangle(
            (i - width / 2.0, body_bottom),
            width,
            body_height,
            facecolor=colors[i],
            edgecolor=colors[i],
            linewidth=0.6,
            zorder=3,
        )
        ax.add_patch(rect)

    # EMA 9 & EMA 21 overlays
    ax.plot(x, df["EMA9"].values, color="#38bdf8", linewidth=1.5 if single_mode else 1.2, alpha=0.9, zorder=4)
    ax.plot(x, df["EMA21"].values, color="#f59e0b", linewidth=1.5 if single_mode else 1.2, alpha=0.9, zorder=4)

    # Previous close reference line (only if inside chart range + mild buffer)
    if (low_lim - span * 0.1) <= info["ref"] <= (high_lim + span * 0.1):
        ax.axhline(info["ref"], color="#64748b", linestyle=":", linewidth=1.2, alpha=0.9, zorder=1)

    # Space out pattern badges so text never overlaps on live stream
    plot_signals = []
    min_gap = 3 if single_mode else 4
    max_badges = 6 if single_mode else 3
    for p in reversed(info["patterns"]):
        if not plot_signals or (plot_signals[-1]["idx"] - p["idx"]) >= min_gap:
            plot_signals.append(p)
        if len(plot_signals) >= max_badges:
            break
    plot_signals.reverse()

    badge_offset = span * 0.055
    for p in plot_signals:
        bcol = _bias_color(p["bias"])
        label = p["code"] + ("*" if p["is_forming"] else "")
        if p["bias"] == "bull":
            y_pos = p["low"] - badge_offset
            va = "top"
        else:
            y_pos = p["high"] + badge_offset
            va = "bottom"
        ax.text(
            p["idx"], y_pos, label,
            color="#ffffff", fontsize=8.0 if single_mode else 7.2,
            fontweight="bold", ha="center", va=va,
            bbox=dict(boxstyle="round,pad=0.22", facecolor=bcol, edgecolor="none", alpha=0.90),
            zorder=5,
        )

    # Current price dashed marker line
    ax.axhline(info["curr"], color=idx_color, linestyle="--", linewidth=0.9, alpha=0.55, zorder=1)

    ax.set_xlim(-1.0, max(n, 1) - 0.0)
    ax.set_ylim(low_lim, high_lim)
    ax.grid(color="#1f2937", linestyle="--", linewidth=0.8, alpha=0.85, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.spines["right"].set_color("#334155")
    ax.spines["bottom"].set_color("#334155")

    ax.yaxis.tick_right()
    ax.yaxis.set_major_formatter(mticker.StrMethodFormatter("{x:,.0f}"))
    ax.tick_params(axis="y", colors="#cbd5e1", labelsize=10.5 if single_mode else 9.0)

    n_ticks = min(8 if single_mode else 5, n)
    tick_idx = np.linspace(0, n - 1, n_ticks, dtype=int)
    ax.set_xticks(tick_idx)
    ax.set_xticklabels(
        [df.index[i].strftime("%H:%M") for i in tick_idx],
        color="#94a3b8", fontsize=10.5 if single_mode else 8.8,
    )

    # Header text above each chart panel
    if single_mode:
        ax.text(0.0, 1.095, name, transform=ax.transAxes, color="#e2e8f0", fontsize=18.5, fontweight="bold")
        ax.text(
            1.0, 1.095,
            f"{info['curr']:,.2f}   ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)",
            transform=ax.transAxes, color=idx_color, fontsize=18.5, fontweight="bold", ha="right",
        )
        ax.text(
            0.0, 1.028,
            f"O: {info['open']:,.2f}   H: {info['high']:,.2f}   L: {info['low']:,.2f}   Prev Close: {info['ref']:,.2f}",
            transform=ax.transAxes, color="#cbd5e1", fontsize=10.8, fontweight="bold",
        )
        ax.text(
            1.0, 1.028,
            "EMA 9 (cyan)  •  EMA 21 (amber)  •  * = Forming candle",
            transform=ax.transAxes, color="#94a3b8", fontsize=9.8, ha="right",
        )
    else:
        ax.text(0.0, 1.115, name, transform=ax.transAxes, color="#e2e8f0", fontsize=14.0, fontweight="bold")
        ax.text(
            0.0, 1.032,
            f"{info['curr']:,.2f} ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)",
            transform=ax.transAxes, color=idx_color, fontsize=12.0, fontweight="bold",
        )


def render_live_png(snap: dict) -> bytes:
    """Thread-safe OOP Matplotlib render producing exact 1280x720 candlestick PNG bytes."""
    fig = Figure(figsize=(12.8, 7.2), dpi=100, facecolor="#0b0f17")
    FigureCanvasAgg(fig)
    target = snap["target"]

    if target == "nifty":
        fig.text(0.5, 0.935, "NIFTY 50 — LIVE CANDLESTICK CHART (NSE)", color="#ffffff", fontsize=24, fontweight="bold", ha="center")
        fig.text(0.5, 0.878, snap["status_text"], color=snap["status_color"], fontsize=13.5, fontweight="bold", ha="center")
        ax = fig.add_axes([0.04, 0.235, 0.87, 0.515])
        _draw_candlestick_panel(ax, f"NIFTY 50  (^NSEI)  •  {snap['interval'].upper()}", snap["nifty"], single_mode=True)
        strip_ax = fig.add_axes([0.04, 0.058, 0.87, 0.105], facecolor="#121826")
        pat_line, pat_color = _format_latest_pattern(snap["nifty"])
    elif target == "sensex":
        fig.text(0.5, 0.935, "BSE SENSEX — LIVE CANDLESTICK CHART", color="#ffffff", fontsize=24, fontweight="bold", ha="center")
        fig.text(0.5, 0.878, snap["status_text"], color=snap["status_color"], fontsize=13.5, fontweight="bold", ha="center")
        ax = fig.add_axes([0.04, 0.235, 0.87, 0.515])
        _draw_candlestick_panel(ax, f"SENSEX  (^BSESN)  •  {snap['interval'].upper()}", snap["sensex"], single_mode=True)
        strip_ax = fig.add_axes([0.04, 0.058, 0.87, 0.105], facecolor="#121826")
        pat_line, pat_color = _format_latest_pattern(snap["sensex"])
    else:
        fig.text(0.5, 0.935, "NIFTY 50 & SENSEX — LIVE CANDLESTICK CHART", color="#ffffff", fontsize=23, fontweight="bold", ha="center")
        fig.text(0.5, 0.878, snap["status_text"], color=snap["status_color"], fontsize=13.5, fontweight="bold", ha="center")
        gs = fig.add_gridspec(1, 2, wspace=0.22, top=0.73, bottom=0.235, left=0.04, right=0.93)
        _draw_candlestick_panel(fig.add_subplot(gs[0]), "NIFTY 50  (^NSEI)", snap["nifty"], single_mode=False)
        _draw_candlestick_panel(fig.add_subplot(gs[1]), "SENSEX  (^BSESN)", snap["sensex"], single_mode=False)
        strip_ax = fig.add_axes([0.04, 0.058, 0.89, 0.105], facecolor="#121826")
        n_txt, n_col = _format_latest_pattern(snap["nifty"], "NIFTY")
        s_txt, s_col = _format_latest_pattern(snap["sensex"], "SENSEX")
        pat_line = f"{n_txt}     |     {s_txt}"
        pat_color = n_col if n_col != "#94a3b8" else s_col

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
    strip_parts.append(f"Refresh: {REFRESH_SECONDS}s")

    strip_ax.text(
        0.5, 0.70, "    |    ".join(strip_parts),
        color="#e2e8f0", fontsize=10.5, fontweight="bold", ha="center", va="center",
    )
    strip_ax.text(
        0.5, 0.30, pat_line,
        color=pat_color, fontsize=10.2 if target == "both" else 11.2,
        fontweight="bold", ha="center", va="center",
    )

    fig.text(
        0.5, 0.025,
        "HM Hammer • HG Hanging Man • SS Shooting Star • IH Inv.Hammer • BE+/BE- Engulfing • DJ Doji • MS/ES Star • MB Marubozu   |   Yahoo Finance (delayed, educational only)",
        color="#94a3b8", fontsize=8.5, ha="center",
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
    clean_title = sanitize_yt_text(title)[:100]
    clean_desc = sanitize_yt_text(description)[:4900]

    broadcast = _api_retry(
        lambda: youtube.liveBroadcasts().insert(
            part="snippet,status,contentDetails",
            body={
                "snippet": {
                    "title": clean_title,
                    "description": clean_desc,
                    "scheduledStartTime": start_iso,
                    "categoryId": "25",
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
        ).execute(),
        label="liveBroadcasts.insert",
    )

    stream = _api_retry(
        lambda: youtube.liveStreams().insert(
            part="snippet,cdn,contentDetails",
            body={
                "snippet": {"title": clean_title},
                "cdn": {
                    "frameRate": "30fps",
                    "ingestionType": "rtmp",
                    "resolution": "720p",
                },
                "contentDetails": {"isReusable": False},
            },
        ).execute(),
        label="liveStreams.insert",
    )

    broadcast_id = broadcast["id"]
    stream_id = stream["id"]
    _api_retry(
        lambda: youtube.liveBroadcasts().bind(
            part="id,contentDetails",
            id=broadcast_id,
            streamId=stream_id,
        ).execute(),
        label="liveBroadcasts.bind",
    )

    info = stream["cdn"]["ingestionInfo"]
    rtmp_url = f"{info['ingestionAddress']}/{info['streamName']}"
    print(f"[{INDEX_TARGET.upper()}] Live URL: https://www.youtube.com/watch?v={broadcast_id}")
    return broadcast_id, rtmp_url


def complete_broadcast(youtube, broadcast_id: str):
    try:
        youtube.liveBroadcasts().transition(
            broadcastStatus="complete",
            id=broadcast_id,
            part="id,status",
        ).execute()
        print(f"[{INDEX_TARGET.upper()}] Marked broadcast {broadcast_id} complete.")
    except Exception as exc:
        print(f"[{INDEX_TARGET.upper()}] Completion handled by auto-stop / skipped: {exc}")


def compute_end_time_ist(now_ist: datetime.datetime):
    if TEST_MINUTES > 0:
        return now_ist + datetime.timedelta(minutes=TEST_MINUTES), "Test Stream"
    if now_ist.weekday() >= 5:
        print(f"[{INDEX_TARGET.upper()}] Weekend detected and TEST_MINUTES=0 — exiting.")
        return None, ""
    if (now_ist.hour, now_ist.minute) < (12, 20):
        return now_ist.replace(hour=12, minute=25, second=0, microsecond=0), "Morning Session (Part 1)"
    if (now_ist.hour, now_ist.minute) < (15, 35):
        return now_ist.replace(hour=15, minute=35, second=0, microsecond=0), "Afternoon Session (Part 2)"
    print(f"[{INDEX_TARGET.upper()}] Outside market hours (9:05 AM - 3:35 PM IST) — exiting.")
    return None, ""


def build_metadata(target: str, date_str: str, session_label: str, year: int):
    year_tag = f"#StockMarket{year}"
    tf = CANDLE_INTERVAL.upper()
    if target == "nifty":
        title = f"LIVE: Nifty 50 Candlestick Chart ({tf}) — {date_str} | {session_label}"
        desc = (
            f"Automated live {tf} candlestick chart for Nifty 50 (^NSEI) with EMA 9/21 and pattern detection — {session_label} ({date_str}).\n"
            "Patterns labeled algorithmically (Doji, Hammer, Shooting Star, Engulfing, Morning/Evening Star, Marubozu).\n"
            f"Refreshes every {REFRESH_SECONDS}s using Yahoo Finance delayed index data.\n"
            "Educational / informational purposes only, not financial advice.\n\n"
            f"#Live #Nifty50 #CandlestickPatterns #StockMarketIndia {year_tag}"
        )
    elif target == "sensex":
        title = f"LIVE: Sensex Candlestick Chart ({tf}) — {date_str} | {session_label}"
        desc = (
            f"Automated live {tf} candlestick chart for BSE Sensex (^BSESN) with EMA 9/21 and pattern detection — {session_label} ({date_str}).\n"
            "Patterns labeled algorithmically (Doji, Hammer, Shooting Star, Engulfing, Morning/Evening Star, Marubozu).\n"
            f"Refreshes every {REFRESH_SECONDS}s using Yahoo Finance delayed index data.\n"
            "Educational / informational purposes only, not financial advice.\n\n"
            f"#Live #Sensex #CandlestickPatterns #StockMarketIndia {year_tag}"
        )
    else:
        title = f"LIVE: Nifty 50 & Sensex Candlesticks ({tf}) — {date_str} | {session_label}"
        desc = (
            f"Automated live {tf} candlestick charts for Nifty 50 (^NSEI) and BSE Sensex (^BSESN) with pattern detection — {session_label} ({date_str}).\n"
            f"Refreshes every {REFRESH_SECONDS}s using Yahoo Finance delayed index data.\n"
            "Educational / informational purposes only, not financial advice.\n\n"
            f"#Live #Nifty50 #Sensex #CandlestickPatterns {year_tag}"
        )
    return title, desc


def main():
    now_ist = datetime.datetime.now(IST)
    end_ist, session_label = compute_end_time_ist(now_ist)
    if end_ist is None or end_ist <= now_ist:
        return

    fetcher = MarketDataFetcher(INDEX_TARGET, CANDLE_INTERVAL)
    initial_snap = fetcher.fetch_snapshot()

    if TEST_MINUTES == 0 and not initial_snap["is_today_live"] and (now_ist.hour, now_ist.minute) >= (9, 45):
        print(f"[{INDEX_TARGET.upper()}] No live bars for {now_ist.date()} — market holiday. Exiting.")
        return

    if START_DELAY_SEC > 0:
        print(f"[{INDEX_TARGET.upper()}] Staggering API start by {START_DELAY_SEC}s...")
        if STOP_EVENT.wait(START_DELAY_SEC):
            return

    frame_lock = threading.Lock()
    state = {"png": render_live_png(initial_snap)}

    def refresher():
        while not STOP_EVENT.is_set():
            if STOP_EVENT.wait(REFRESH_SECONDS):
                break
            try:
                snap = fetcher.fetch_snapshot()
                cur = datetime.datetime.now(IST)
                if TEST_MINUTES == 0 and not snap["is_today_live"] and (cur.hour, cur.minute) >= (9, 45):
                    print(f"[{INDEX_TARGET.upper()}] Confirmed market holiday — ending stream.")
                    STOP_EVENT.set()
                    break
                png = render_live_png(snap)
                with frame_lock:
                    state["png"] = png
                primary = snap["sensex"] if INDEX_TARGET == "sensex" else snap["nifty"]
                pat_info = primary["patterns"][-1]["name"] if primary["patterns"] else "None"
                print(
                    f"[{INDEX_TARGET.upper()} {cur.strftime('%H:%M:%S IST')}] "
                    f"{primary['curr']:,.2f} ({primary['pct']:+.2f}%) | Pattern: {pat_info}"
                )
            except Exception as exc:
                print(f"[{INDEX_TARGET.upper()}] Refresh error (keeping last frame): {exc}")

    date_str = now_ist.strftime("%d %b %Y")
    title, desc = build_metadata(INDEX_TARGET, date_str, session_label, now_ist.year)

    youtube = get_youtube_client()
    broadcast_id, rtmp_url = create_live_broadcast(youtube, title, desc)

    threading.Thread(target=refresher, daemon=True).start()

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

    print(f"[{INDEX_TARGET.upper()}] Streaming {CANDLE_INTERVAL} candlesticks until {end_ist.strftime('%I:%M %p IST')}...")
    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)
    try:
        next_tick = time.monotonic()
        while not STOP_EVENT.is_set() and datetime.datetime.now(IST) < end_ist:
            if proc.poll() is not None:
                print(f"[{INDEX_TARGET.upper()}] FFmpeg exited early with code {proc.returncode}")
                break
            with frame_lock:
                frame = state["png"]
            try:
                proc.stdin.write(frame)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                print(f"[{INDEX_TARGET.upper()}] RTMP pipe closed: {exc}")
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

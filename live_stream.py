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

from nifty50_scanner import (
    build_seo_metadata,
    format_scan_for_description,
    sanitize_yt_text,
    scan_nifty50,
    truncate_utf8,
)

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
SCAN_INTERVAL_SEC = max(120, int(os.environ.get("SCAN_INTERVAL_SEC", "180").strip() or "180"))
START_DELAY_SEC = max(0, int(os.environ.get("START_DELAY_SEC", "0").strip() or "0"))

STOP_EVENT = threading.Event()


def _handle_stop(signum, frame):
    print(f"Received signal {signum} — shutting down {INDEX_TARGET} stream cleanly...")
    STOP_EVENT.set()


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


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
    if isinstance(df.columns, pd.MultiIndex):
        lvl0 = set(df.columns.get_level_values(0))
        if {"Open", "High", "Low", "Close"}.issubset(lvl0):
            cols = {}
            for col in ("Open", "High", "Low", "Close"):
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

        if found is None and i >= 1 and ranges[i - 1] > min_meaningful and rng > min_meaningful:
            prev_bull = closes[i - 1] > opens[i - 1]
            prev_bear = closes[i - 1] < opens[i - 1]
            prev_body = bodies[i - 1]
            if prev_body >= avg_range * 0.15 and body > prev_body:
                if prev_bear and is_bull and opens[i] <= closes[i - 1] and closes[i] >= opens[i - 1]:
                    found = ("Bullish Engulfing", "BE+", "bull")
                elif prev_bull and is_bear and opens[i] >= closes[i - 1] and closes[i] <= opens[i - 1]:
                    found = ("Bearish Engulfing", "BE-", "bear")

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
        self.last_scan = None
        self.last_scan_time = 0.0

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

    def get_scan(self, force: bool = False) -> dict:
        now = time.monotonic()
        if force or self.last_scan is None or (now - self.last_scan_time) >= SCAN_INTERVAL_SEC:
            try:
                self.last_scan = scan_nifty50(lookback_days=1)
                self.last_scan_time = now
            except Exception as exc:
                print(f"[{self.target.upper()}] 50-stock scan error (keeping previous): {exc}")
                if self.last_scan is None:
                    self.last_scan = {
                        "total": 50, "observed": 0, "advances": 0, "declines": 0,
                        "unchanged": 0, "avg_pct": 0.0, "bias": "PENDING", "bias_color": "#f5c542",
                        "top_gainers": [], "top_losers": [], "rows": [],
                        "lookback_days": 1, "label_tf": "1D", "updated_ist": datetime.datetime.now(IST),
                    }
        return self.last_scan

    def fetch_snapshot(self, force_scan: bool = False):
        now_ist = datetime.datetime.now(IST)
        primary_sym = "^BSESN" if self.target == "sensex" else "^NSEI"
        primary_raw = extract_ohlc(download_yf(primary_sym, self.period, self.interval))
        latest_date = primary_raw.index[-1].date()
        is_today_live = latest_date == now_ist.date()

        max_candles = 26 if self.target == "both" else 42

        def build_index(symbol: str, pre_raw: pd.DataFrame | None = None):
            raw = pre_raw if pre_raw is not None else extract_ohlc(download_yf(symbol, self.period, self.interval))
            session_df = raw[raw.index.date == latest_date]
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
            extra_symbols = [("SENSEX", "^BSESN"), ("BANK NIFTY", "^NSEBANK"), ("NIFTY IT", "^CNXIT"), ("INDIA VIX", "^INDIAVIX")]
        elif self.target == "sensex":
            sensex = build_index("^BSESN", pre_raw=primary_raw)
            extra_symbols = [("NIFTY 50", "^NSEI"), ("BANK NIFTY", "^NSEBANK"), ("NIFTY IT", "^CNXIT"), ("INDIA VIX", "^INDIAVIX")]
        else:
            nifty = build_index("^NSEI", pre_raw=primary_raw)
            sensex = build_index("^BSESN")
            extra_symbols = [("BANK NIFTY", "^NSEBANK"), ("INDIA VIX", "^INDIAVIX")]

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
            "scan": self.get_scan(force=force_scan),
            "status_text": status_text,
            "status_color": status_color,
            "latest_date": latest_date,
            "is_today_live": is_today_live,
            "now_ist": now_ist,
        }


def _bias_color(bias: str) -> str:
    return "#26a69a" if bias == "bull" else ("#ef5350" if bias == "bear" else "#f5c542")


def _format_latest_pattern(info: dict, label: str = "") -> tuple[str, str]:
    pats = info["patterns"]
    prefix = f"{label}: " if label else "LATEST PATTERN: "
    if not pats:
        return f"{prefix}None detected in current window", "#94a3b8"
    p = pats[-1]
    state = "Forming" if p["is_forming"] else "Confirmed"
    bias_txt = "BULLISH" if p["bias"] == "bull" else ("BEARISH" if p["bias"] == "bear" else "NEUTRAL")
    return f"{prefix}{p['name']} [{bias_txt}] at {p['time'].strftime('%H:%M IST')} ({state})", _bias_color(p["bias"])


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
    ymin, ymax = float(np.min(lows)), float(np.max(highs))
    span = max(ymax - ymin, info["ref"] * 0.002)
    low_lim = ymin - span * 0.24
    high_lim = ymax + span * 0.24
    min_body = span * 0.008

    width = 0.62 if single_mode else 0.56
    colors = [bull_color if closes[i] >= opens[i] else bear_color for i in range(n)]
    ax.vlines(x, lows, highs, color=colors, linewidth=1.5 if single_mode else 1.2, zorder=2)

    for i in range(n):
        body_bottom = min(opens[i], closes[i])
        body_height = max(abs(closes[i] - opens[i]), min_body)
        ax.add_patch(
            Rectangle((i - width / 2.0, body_bottom), width, body_height, facecolor=colors[i], edgecolor=colors[i], linewidth=0.6, zorder=3)
        )

    ax.plot(x, df["EMA9"].values, color="#38bdf8", linewidth=1.4 if single_mode else 1.15, alpha=0.9, zorder=4)
    ax.plot(x, df["EMA21"].values, color="#f59e0b", linewidth=1.4 if single_mode else 1.15, alpha=0.9, zorder=4)

    if (low_lim - span * 0.1) <= info["ref"] <= (high_lim + span * 0.1):
        ax.axhline(info["ref"], color="#64748b", linestyle=":", linewidth=1.2, alpha=0.9, zorder=1)

    plot_signals = []
    min_gap = 3 if single_mode else 4
    max_badges = 5 if single_mode else 3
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
        y_pos = p["low"] - badge_offset if p["bias"] == "bull" else p["high"] + badge_offset
        va = "top" if p["bias"] == "bull" else "bottom"
        ax.text(
            p["idx"], y_pos, label, color="#ffffff",
            fontsize=7.6 if single_mode else 6.8, fontweight="bold", ha="center", va=va,
            bbox=dict(boxstyle="round,pad=0.20", facecolor=bcol, edgecolor="none", alpha=0.90),
            zorder=5,
        )

    ax.axhline(info["curr"], color=idx_color, linestyle="--", linewidth=0.9, alpha=0.55, zorder=1)
    ax.set_xlim(-1.0, max(n, 1))
    ax.set_ylim(low_lim, high_lim)
    ax.grid(color="#1f2937", linestyle="--", linewidth=0.8, alpha=0.85, zorder=0)
    ax.spines["top"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.spines["right"].set_color("#334155")
    ax.spines["bottom"].set_color("#334155")
    ax.yaxis.tick_right()
    ax.yaxis.set_major_formatter(mticker.StrMethodFormatter("{x:,.0f}"))
    ax.tick_params(axis="y", colors="#cbd5e1", labelsize=9.8 if single_mode else 8.8)

    n_ticks = min(7 if single_mode else 5, n)
    tick_idx = np.linspace(0, n - 1, n_ticks, dtype=int)
    ax.set_xticks(tick_idx)
    ax.set_xticklabels([df.index[i].strftime("%H:%M") for i in tick_idx], color="#94a3b8", fontsize=9.8 if single_mode else 8.5)

    if single_mode:
        ax.text(0.0, 1.090, name, transform=ax.transAxes, color="#e2e8f0", fontsize=16.5, fontweight="bold")
        ax.text(
            1.0, 1.090,
            f"{info['curr']:,.2f}  ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)",
            transform=ax.transAxes, color=idx_color, fontsize=16.5, fontweight="bold", ha="right",
        )
        ax.text(
            0.0, 1.028,
            f"O:{info['open']:,.0f}  H:{info['high']:,.0f}  L:{info['low']:,.0f}  Prev:{info['ref']:,.0f}",
            transform=ax.transAxes, color="#cbd5e1", fontsize=9.6, fontweight="bold",
        )
        ax.text(1.0, 1.028, "EMA 9 (cyan) • EMA 21 (amber) • *=Forming", transform=ax.transAxes, color="#94a3b8", fontsize=8.8, ha="right")
    else:
        ax.text(0.0, 1.115, name, transform=ax.transAxes, color="#e2e8f0", fontsize=13.0, fontweight="bold")
        ax.text(
            0.0, 1.032,
            f"{info['curr']:,.2f} ({sign}{info['diff']:,.2f} | {sign}{info['pct']:.2f}%)",
            transform=ax.transAxes, color=idx_color, fontsize=11.0, fontweight="bold",
        )


def _draw_observation_sidebar(ax, scan: dict):
    """Right-hand panel displaying 50-stock breadth + Top 5 Upside & Top 5 Downside."""
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_xticks([])
    ax.set_yticks([])
    for sp in ax.spines.values():
        sp.set_color("#334155")
        sp.set_linewidth(1.1)

    ax.text(0.5, 0.945, f"NIFTY 50 SCAN ({scan['observed']}/{scan['total']} • {scan['label_tf']})", color="#f8fafc", fontsize=11.2, fontweight="bold", ha="center", va="center")
    ax.text(
        0.5, 0.875,
        f"▲ {scan['advances']} UP    |    ▼ {scan['declines']} DN    |    {scan['unchanged']} FLAT",
        color="#cbd5e1", fontsize=9.6, fontweight="bold", ha="center", va="center",
    )

    # Upside / Downside visual breadth bar
    bar_x, bar_y, bar_w, bar_h = 0.06, 0.805, 0.88, 0.036
    obs = max(scan["observed"], 1)
    up_w = bar_w * (scan["advances"] / obs)
    dn_w = bar_w * (scan["declines"] / obs)
    fl_w = max(0.0, bar_w - up_w - dn_w)
    ax.add_patch(Rectangle((bar_x, bar_y), up_w, bar_h, facecolor="#26a69a", edgecolor="none"))
    ax.add_patch(Rectangle((bar_x + up_w, bar_y), fl_w, bar_h, facecolor="#64748b", edgecolor="none"))
    ax.add_patch(Rectangle((bar_x + up_w + fl_w, bar_y), dn_w, bar_h, facecolor="#ef5350", edgecolor="none"))

    ax.text(
        0.5, 0.745,
        f"BIAS: {scan['bias']}  (Avg {scan['avg_pct']:+.2f}%)",
        color=scan["bias_color"], fontsize=9.8, fontweight="bold", ha="center", va="center",
    )

    # Top 5 Upside
    ax.text(0.05, 0.672, "▲ TOP 5 UPSIDE (GAINERS)", color="#26a69a", fontsize=9.5, fontweight="bold", ha="left", va="center")
    for idx in range(5):
        y = 0.610 - idx * 0.056
        if idx < len(scan["top_gainers"]):
            r = scan["top_gainers"][idx]
            ax.text(0.05, y, f"{idx + 1}. {r['symbol'][:11]}", color="#e2e8f0", fontsize=8.9, fontweight="bold", ha="left", va="center")
            ax.text(0.69, y, f"{r['curr']:,.0f}", color="#94a3b8", fontsize=8.5, ha="right", va="center")
            ax.text(0.95, y, f"{r['pct']:+.2f}%", color="#26a69a", fontsize=8.9, fontweight="bold", ha="right", va="center")
        else:
            ax.text(0.05, y, f"{idx + 1}. —", color="#475569", fontsize=8.6, ha="left", va="center")

    ax.plot([0.05, 0.95], [0.338, 0.338], color="#334155", linewidth=0.9)

    # Top 5 Downside
    ax.text(0.05, 0.295, "▼ TOP 5 DOWNSIDE (LOSERS)", color="#ef5350", fontsize=9.5, fontweight="bold", ha="left", va="center")
    for idx in range(5):
        y = 0.238 - idx * 0.054
        if idx < len(scan["top_losers"]):
            r = scan["top_losers"][idx]
            ax.text(0.05, y, f"{idx + 1}. {r['symbol'][:11]}", color="#e2e8f0", fontsize=8.9, fontweight="bold", ha="left", va="center")
            ax.text(0.69, y, f"{r['curr']:,.0f}", color="#94a3b8", fontsize=8.5, ha="right", va="center")
            ax.text(0.95, y, f"{r['pct']:+.2f}%", color="#ef5350", fontsize=8.9, fontweight="bold", ha="right", va="center")
        else:
            ax.text(0.05, y, f"{idx + 1}. —", color="#475569", fontsize=8.6, ha="left", va="center")


def render_live_png(snap: dict) -> bytes:
    fig = Figure(figsize=(12.8, 7.2), dpi=100, facecolor="#0b0f17")
    FigureCanvasAgg(fig)
    target = snap["target"]
    scan = snap["scan"]

    if target in ("nifty", "sensex"):
        heading = "NIFTY 50 — LIVE CANDLESTICKS & 50-STOCK SCAN" if target == "nifty" else "BSE SENSEX — LIVE CANDLESTICKS & 50-STOCK SCAN"
        chart_label = f"NIFTY 50 (^NSEI) • {snap['interval'].upper()}" if target == "nifty" else f"SENSEX (^BSESN) • {snap['interval'].upper()}"
        chart_data = snap["nifty"] if target == "nifty" else snap["sensex"]

        fig.text(0.5, 0.935, heading, color="#ffffff", fontsize=22.5, fontweight="bold", ha="center")
        fig.text(0.5, 0.878, snap["status_text"], color=snap["status_color"], fontsize=13.2, fontweight="bold", ha="center")

        chart_ax = fig.add_axes([0.03, 0.215, 0.610, 0.545])
        _draw_candlestick_panel(chart_ax, chart_label, chart_data, single_mode=True)

        side_ax = fig.add_axes([0.702, 0.215, 0.278, 0.575], facecolor="#121826")
        _draw_observation_sidebar(side_ax, scan)

        strip_ax = fig.add_axes([0.03, 0.058, 0.95, 0.100], facecolor="#121826")
        pat_line, pat_color = _format_latest_pattern(chart_data)
    else:
        fig.text(0.5, 0.935, "NIFTY 50 & SENSEX — LIVE CANDLESTICKS & 50-STOCK SCAN", color="#ffffff", fontsize=21.5, fontweight="bold", ha="center")
        fig.text(0.5, 0.878, snap["status_text"], color=snap["status_color"], fontsize=13.2, fontweight="bold", ha="center")

        gs = fig.add_gridspec(1, 2, wspace=0.22, top=0.735, bottom=0.285, left=0.035, right=0.935)
        _draw_candlestick_panel(fig.add_subplot(gs[0]), "NIFTY 50 (^NSEI)", snap["nifty"], single_mode=False)
        _draw_candlestick_panel(fig.add_subplot(gs[1]), "SENSEX (^BSESN)", snap["sensex"], single_mode=False)

        strip_ax = fig.add_axes([0.035, 0.055, 0.93, 0.165], facecolor="#121826")
        n_txt, n_col = _format_latest_pattern(snap["nifty"], "NIFTY")
        s_txt, s_col = _format_latest_pattern(snap["sensex"], "SENSEX")
        pat_line = f"{n_txt}    |    {s_txt}"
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
    strip_parts.append(f"Chart: {REFRESH_SECONDS}s • Scan: {SCAN_INTERVAL_SEC}s")

    if target in ("nifty", "sensex"):
        strip_ax.text(0.5, 0.70, "    |    ".join(strip_parts), color="#e2e8f0", fontsize=10.2, fontweight="bold", ha="center", va="center")
        strip_ax.text(0.5, 0.30, pat_line, color=pat_color, fontsize=10.8, fontweight="bold", ha="center", va="center")
    else:
        up_list = "  ".join(f"{r['symbol']} {r['pct']:+.1f}%" for r in scan["top_gainers"][:5]) or "None"
        dn_list = "  ".join(f"{r['symbol']} {r['pct']:+.1f}%" for r in scan["top_losers"][:5]) or "None"
        strip_ax.text(
            0.5, 0.80,
            f"50-STOCK SCAN ({scan['observed']}/{scan['total']}): ▲ {scan['advances']} UP  ▼ {scan['declines']} DN  ({scan['bias']})   |   " + "  |  ".join(strip_parts),
            color="#e2e8f0", fontsize=9.2, fontweight="bold", ha="center", va="center",
        )
        strip_ax.text(0.5, 0.56, f"▲ TOP 5 UPSIDE:  {up_list}", color="#26a69a", fontsize=9.2, fontweight="bold", ha="center", va="center")
        strip_ax.text(0.5, 0.34, f"▼ TOP 5 DOWNSIDE:  {dn_list}", color="#ef5350", fontsize=9.2, fontweight="bold", ha="center", va="center")
        strip_ax.text(0.5, 0.12, pat_line, color=pat_color, fontsize=8.8, fontweight="bold", ha="center", va="center")

    fig.text(
        0.5, 0.024,
        "HM Hammer • HG Hanging Man • SS Shooting Star • IH Inv.Hammer • BE+/BE- Engulfing • DJ Doji • MS/ES Star • MB Marubozu   |   Yahoo Finance (delayed, educational only)",
        color="#94a3b8", fontsize=8.4, ha="center",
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


def create_live_broadcast(youtube, title: str, description: str, tags: list[str]):
    start_iso = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    clean_title = sanitize_yt_text(title)[:100]
    clean_desc = truncate_utf8(sanitize_yt_text(description), 4900)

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

    broadcast_id = broadcast["id"]

    # Attach backend YouTube tags on the underlying video resource (liveBroadcasts.insert omits tags)
    try:
        time.sleep(2)
        _api_retry(
            lambda: youtube.videos().update(
                part="snippet",
                body={
                    "id": broadcast_id,
                    "snippet": {
                        "title": clean_title,
                        "description": clean_desc,
                        "categoryId": "25",
                        "tags": tags,
                    },
                },
            ).execute(),
            label="videos.update(tags)",
        )
        print(f"[{INDEX_TARGET.upper()}] Applied {len(tags)} backend YouTube tags.")
    except Exception as exc:
        print(f"[{INDEX_TARGET.upper()}] Tag update warning (stream will continue): {exc}")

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


def build_metadata(target: str, date_str: str, session_label: str, scan: dict, now_ist: datetime.datetime):
    tf = CANDLE_INTERVAL.upper()
    if target == "nifty":
        title = f"LIVE: Nifty 50 Candlesticks ({tf}) & Top 5 Movers — {date_str} | {session_label}"
        lead = f"Live {tf} candlestick chart for Nifty 50 (^NSEI) with EMA 9/21, pattern alerts & full 50-stock observation — {session_label} ({date_str})."
    elif target == "sensex":
        title = f"LIVE: Sensex Candlesticks ({tf}) & Top 5 Movers — {date_str} | {session_label}"
        lead = f"Live {tf} candlestick chart for BSE Sensex (^BSESN) with EMA 9/21, pattern alerts & Nifty 50 breadth observation — {session_label} ({date_str})."
    else:
        title = f"LIVE: Nifty 50 & Sensex Candlesticks ({tf}) — {date_str} | {session_label}"
        lead = f"Live {tf} candlestick charts for Nifty 50 & Sensex with 50-stock observation — {session_label} ({date_str})."

    hashtag_line, tags = build_seo_metadata(scan, now_ist, mode="live", index_target=target)
    desc = (
        f"{lead}\n\n"
        f"{format_scan_for_description(scan)}\n\n"
        f"Data refreshes periodically using Yahoo Finance (delayed quotes, not exchange tick-by-tick). "
        "Educational & informational purposes only, not financial advice.\n\n"
        f"{hashtag_line}"
    )
    return title, desc, tags


def main():
    now_ist = datetime.datetime.now(IST)
    end_ist, session_label = compute_end_time_ist(now_ist)
    if end_ist is None or end_ist <= now_ist:
        return

    fetcher = MarketDataFetcher(INDEX_TARGET, CANDLE_INTERVAL)
    initial_snap = fetcher.fetch_snapshot(force_scan=True)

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
                sc = snap["scan"]
                print(
                    f"[{INDEX_TARGET.upper()} {cur.strftime('%H:%M:%S IST')}] "
                    f"{primary['curr']:,.2f} ({primary['pct']:+.2f}%) | 50-Scan: ▲{sc['advances']} ▼{sc['declines']}"
                )
            except Exception as exc:
                print(f"[{INDEX_TARGET.upper()}] Refresh error (keeping last frame): {exc}")

    date_str = now_ist.strftime("%d %b %Y")
    title, desc, tags = build_metadata(INDEX_TARGET, date_str, session_label, initial_snap["scan"], now_ist)

    youtube = get_youtube_client()
    broadcast_id, rtmp_url = create_live_broadcast(youtube, title, desc, tags)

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

    print(f"[{INDEX_TARGET.upper()}] Streaming {CANDLE_INTERVAL} candlesticks + 50-stock scan until {end_ist.strftime('%I:%M %p IST')}...")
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

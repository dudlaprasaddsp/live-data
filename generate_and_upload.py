import asyncio
import datetime
import html
import json
import math
import os
import subprocess
import textwrap
from pathlib import Path

import edge_tts
import requests
import yfinance as yf
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from PIL import Image, ImageDraw, ImageFont

# ---------------- CONFIG ----------------
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
OUT_DIR = Path("build_output")
OUT_DIR.mkdir(exist_ok=True)
INDEX_FILE = Path("episode_index.json")

# Original voice reference file (upload my_voice.wav to the root of your repo)
REF_VOICE_PATH = Path("my_voice.wav")
_tts_model = None

# Fallback Indian English neural voice if my_voice.wav is not uploaded yet
VOICE = os.environ.get("TTS_VOICE", "en-IN-PrabhatNeural").strip()
VOICE_RATE = os.environ.get("TTS_RATE", "-5%").strip()

RUN_SLOT = os.environ.get("RUN_SLOT", "evening").strip().lower()
YT_PRIVACY = os.environ.get("YT_PRIVACY", "public").strip().lower()

# YouTube credentials (read ONLY from GitHub Repository secrets)
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.environ.get("YT_REFRESH_TOKEN", "").strip()

# Optional Telegram alerts for Order Block zones
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

# Colors (Dark finance theme)
BG_COLOR = (13, 17, 23)
CARD_BG = (22, 27, 34)
ACCENT = (0, 212, 170)
ACCENT_BLUE = (88, 166, 255)
TEXT_WHITE = (240, 246, 252)
TEXT_MUTED = (139, 148, 158)
GREEN = (63, 185, 80)
RED = (248, 81, 73)

# ---------------- EPISODE TOPICS ----------------
TOPICS = [
    {
        "title": "Past to Present: How Trading Moved from Floors to AI",
        "hashtags": "#StockMarketHistory #AlgoTrading #OrderBlock #NSE",
        "chapters": [
            {
                "heading": "Early Tape & Floor Era (1900s–1960s)",
                "bullets": [
                    "Paper certificates, ticker tapes & physical trading rings",
                    "Birth of tape reading and classical speculation",
                    "Key books: Reminiscences of a Stock Operator & Security Analysis",
                ],
                "speech": (
                    "First, the early tape and floor era, from the nineteen hundreds to the nineteen sixties. "
                    "Stocks traded as physical paper certificates, and prices arrived on printed ticker tapes. "
                    "This era gave birth to tape reading and the foundations of value investing."
                ),
            },
            {
                "heading": "Institutional & Electronic Shift (1970s–2010s)",
                "bullets": [
                    "Rise of mutual funds, index funds & chart analysis",
                    "Screen-based trading replaced physical floors",
                    "Key books: One Up On Wall Street & Market Wizards",
                ],
                "speech": (
                    "Second, the institutional and electronic shift. From the nineteen seventies onward, "
                    "mutual funds and index funds grew rapidly, and screen-based online brokers "
                    "opened intraday, swing, and derivatives trading to everyday investors."
                ),
            },
            {
                "heading": "Modern Algorithmic & AI Era (2020s–Present)",
                "bullets": [
                    "High-frequency trading & instant digital settlements",
                    "Quant models track liquidity, volume & Order Blocks",
                    "Key books: The Man Who Solved the Market & The Psychology of Money",
                ],
                "speech": (
                    "Third, the modern algorithmic and AI era. Today, quantitative models and smart-money "
                    "algorithms track liquidity, order blocks, and real-time flows in microseconds."
                ),
            },
        ],
    },
    {
        "title": "Value vs Growth vs Index Investing: Which Books & Styles?",
        "hashtags": "#ValueInvesting #IndexFunds #StockMarketBooks #FinanceIndia",
        "chapters": [
            {
                "heading": "Value & Margin of Safety",
                "bullets": [
                    "Buy strong businesses below intrinsic value",
                    "Focus on balance sheets, moats & patient holding",
                    "Authors: Benjamin Graham, Robert Hagstrom & Pat Dorsey",
                ],
                "speech": (
                    "First, value investing. Pioneered by Benjamin Graham in The Intelligent Investor, "
                    "it focuses on buying strong businesses below their true worth with a margin of safety."
                ),
            },
            {
                "heading": "Growth & Indian Compounding",
                "bullets": [
                    "Target high-quality businesses with steady earnings growth",
                    "Look for clean governance & strong return on capital",
                    "Authors: Peter Lynch, Saurabh Mukherjea & Mohnish Pabrai",
                ],
                "speech": (
                    "Second, growth and compounding. Peter Lynch, Saurabh Mukherjea, and Mohnish Pabrai "
                    "show how quality governance and patience compound wealth over decades."
                ),
            },
            {
                "heading": "Passive Index Investing",
                "bullets": [
                    "Own broad market indices like Nifty 50 at low cost",
                    "Removes stock-picking bias and high fee drag",
                    "Authors: John C. Bogle & Burton G. Malkiel",
                ],
                "speech": (
                    "Third, passive index investing. John Bogle and Burton Malkiel showed that owning the "
                    "broad market at low cost beats most short-term stock pickers over long periods."
                ),
            },
        ],
    },
    {
        "title": "Why Trading Psychology Beats Indicators",
        "hashtags": "#TradingPsychology #RiskManagement #SwingTrading #NSE",
        "chapters": [
            {
                "heading": "Technical Analysis Has Limits",
                "bullets": [
                    "Charts map price, volume & trend probabilities",
                    "No indicator works in every single market regime",
                    "Key book: Technical Analysis of the Financial Markets (John Murphy)",
                ],
                "speech": (
                    "First, technical analysis has limits. Charts map probabilities, trends, and order blocks, "
                    "but no single indicator predicts every move."
                ),
            },
            {
                "heading": "Mastering Mindset & Discipline",
                "bullets": [
                    "Fear and greed cause late entries and early exits",
                    "Think in probabilities over a large series of trades",
                    "Key books: Trading in the Zone & The Psychology of Money",
                ],
                "speech": (
                    "Second, mastering mindset and discipline. In Trading in the Zone, Mark Douglas explains "
                    "why accepting risk before entering keeps emotions out of trading."
                ),
            },
            {
                "heading": "Managing Randomness & Risk",
                "bullets": [
                    "Protect capital from rare, unexpected shocks",
                    "Keep position sizes small enough to survive drawdowns",
                    "Key books: Fooled by Randomness & The Black Swan (Nassim Taleb)",
                ],
                "speech": (
                    "Third, managing randomness and risk. Smart position sizing ensures one unexpected "
                    "market shock never wipes out your capital."
                ),
            },
        ],
    },
]

# ---------------- MARKET TICKERS ----------------
INDIA_KEYS = ["Nifty 50", "Sensex", "Nifty Bank"]
WORLD_KEYS = ["S&P 500", "Nasdaq", "Dow Jones", "FTSE 100", "DAX", "Nikkei 225", "Hang Seng"]
FX_KEYS = ["USD/INR", "EUR/INR", "GBP/INR", "EUR/USD", "USD/JPY", "US Dollar Index"]
CRYPTO_KEYS = ["Bitcoin", "Ethereum", "Solana", "BNB", "XRP", "Dogecoin"]
OB_KEYS = ["Nifty 50", "Sensex", "Nifty Bank", "S&P 500", "USD/INR", "Bitcoin"]

TICKERS = {
    "Nifty 50": "^NSEI",
    "Sensex": "^BSESN",
    "Nifty Bank": "^NSEBANK",
    "S&P 500": "^GSPC",
    "Nasdaq": "^IXIC",
    "Dow Jones": "^DJI",
    "FTSE 100": "^FTSE",
    "DAX": "^GDAXI",
    "Nikkei 225": "^N225",
    "Hang Seng": "^HSI",
    "USD/INR": "INR=X",
    "EUR/INR": "EURINR=X",
    "GBP/INR": "GBPINR=X",
    "EUR/USD": "EURUSD=X",
    "USD/JPY": "JPY=X",
    "US Dollar Index": "DX-Y.NYB",
    "Bitcoin": "BTC-USD",
    "Ethereum": "ETH-USD",
    "Solana": "SOL-USD",
    "BNB": "BNB-USD",
    "XRP": "XRP-USD",
    "Dogecoin": "DOGE-USD",
}


# ---------------- HELPERS ----------------
def has_youtube_secrets():
    return bool(YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN)


def get_font(size, bold=False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def make_voice(text, out_path):
    """Clone user's original voice from my_voice.wav on CPU (falls back to edge-tts if missing)."""
    global _tts_model
    if REF_VOICE_PATH.exists():
        import torchaudio
        from chatterbox.tts_turbo import ChatterboxTurboTTS

        if _tts_model is None:
            _tts_model = ChatterboxTurboTTS.from_pretrained(device="cpu", nano=True)

        wav = _tts_model.generate(text, audio_prompt_path=str(REF_VOICE_PATH))
        wav_path = str(out_path).replace(".mp3", ".wav")
        torchaudio.save(wav_path, wav, _tts_model.sr)
        subprocess.run(["ffmpeg", "-y", "-i", wav_path, str(out_path)], check=True)
        return

    async def _run():
        comm = edge_tts.Communicate(text, VOICE, rate=VOICE_RATE)
        await comm.save(str(out_path))

    last_err = None
    for _ in range(3):
        try:
            asyncio.run(_run())
            if Path(out_path).exists() and Path(out_path).stat().st_size > 0:
                return
        except Exception as e:
            last_err = e
    raise RuntimeError(f"TTS generation failed: {last_err}")


def render_mp4(img_path, audio_path, out_mp4):
    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-framerate", "30", "-i", str(img_path),
        "-i", str(audio_path),
        "-c:v", "libx264", "-tune", "stillimage", "-r", "30",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def concat_mp4s(mp4_list, out_mp4):
    concat_file = OUT_DIR / "concat.txt"
    with open(concat_file, "w", encoding="utf-8") as f:
        for p in mp4_list:
            f.write(f"file '{Path(p).resolve()}'\n")
    cmd = [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-c", "copy",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def find_order_blocks(df, impulse_mult=1.5):
    """Detect latest Bullish & Bearish Order Blocks (SMC)."""
    if len(df) < 15:
        return None, None

    df = df.copy()
    df["body"] = (df["Close"] - df["Open"]).abs()
    avg_body = df["body"].rolling(10).mean()

    bull_ob = None
    bear_ob = None

    for i in range(10, len(df) - 1):
        prev_open, prev_close = float(df["Open"].iloc[i - 1]), float(df["Close"].iloc[i - 1])
        prev_high, prev_low = float(df["High"].iloc[i - 1]), float(df["Low"].iloc[i - 1])
        curr_open, curr_close = float(df["Open"].iloc[i]), float(df["Close"].iloc[i])
        curr_body = float(df["body"].iloc[i])
        raw_avg = float(avg_body.iloc[i])

        if math.isnan(raw_avg) or raw_avg <= 0:
            continue
        threshold = raw_avg * impulse_mult

        if prev_close < prev_open and curr_close > curr_open and curr_body >= threshold and curr_close > prev_high:
            bull_ob = (prev_low, prev_high, str(df.index[i - 1].date()))

        if prev_close > prev_open and curr_close < curr_open and curr_body >= threshold and curr_close < prev_low:
            bear_ob = (prev_low, prev_high, str(df.index[i - 1].date()))

    return bull_ob, bear_ob


def fetch_market_and_orderblocks():
    """Fetch price snapshot for all markets + Order Blocks for key assets."""
    snap = {}
    obs = {}
    for name, sym in TICKERS.items():
        try:
            period = "3mo" if name in OB_KEYS else "5d"
            hist = yf.Ticker(sym).history(period=period, interval="1d")
            if len(hist) >= 2:
                close = float(hist["Close"].iloc[-1])
                prev = float(hist["Close"].iloc[-2])
                if not math.isnan(close) and not math.isnan(prev) and prev > 0:
                    pct = ((close - prev) / prev) * 100.0
                    snap[name] = (close, pct)
                else:
                    snap[name] = (0.0, 0.0)
            elif len(hist) == 1:
                close = float(hist["Close"].iloc[-1])
                snap[name] = (0.0 if math.isnan(close) else close, 0.0)
            else:
                snap[name] = (0.0, 0.0)

            if name in OB_KEYS and not hist.empty:
                obs[name] = find_order_blocks(hist)
        except Exception:
            snap[name] = (0.0, 0.0)
            if name in OB_KEYS:
                obs[name] = (None, None)
    return snap, obs


def send_telegram_orderblocks(snap, obs, today_str):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    lines = [f"<b>ORDER BLOCK SCANNER | {html.escape(today_str)}</b>\n"]
    for name in OB_KEYS:
        price, _ = snap.get(name, (0.0, 0.0))
        bull_ob, bear_ob = obs.get(name, (None, None))
        lines.append(f"<b>{html.escape(name)}</b> (CMP: {price:,.2f})")
        lines.append(
            f"  🟢 Bull OB: {bull_ob[0]:,.2f} – {bull_ob[1]:,.2f} ({html.escape(bull_ob[2])})"
            if bull_ob else "  🟢 Bull OB: None recent"
        )
        lines.append(
            f"  🔴 Bear OB: {bear_ob[0]:,.2f} – {bear_ob[1]:,.2f} ({html.escape(bear_ob[2])})"
            if bear_ob else "  🔴 Bear OB: None recent"
        )
        lines.append("")
    lines.append("<i>Educational SMC zone scan only — not financial advice.</i>")
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": "\n".join(lines), "parse_mode": "HTML"}, timeout=20)
    except Exception as e:
        print(f"Telegram alert failed: {e}")


def load_next_topic():
    idx = 0
    if INDEX_FILE.exists():
        try:
            idx = int(json.loads(INDEX_FILE.read_text(encoding="utf-8")).get("index", 0))
        except Exception:
            idx = 0
    return idx, TOPICS[idx % len(TOPICS)]


def save_next_topic_index(current_idx):
    INDEX_FILE.write_text(json.dumps({"index": (current_idx + 1) % len(TOPICS)}), encoding="utf-8")


# ---------------- SLIDE RENDERERS ----------------
def draw_topics_overview_slide(topic_title, chapter_headings, today_str, out_png):
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 10], fill=ACCENT)
    d.text((70, 50), f"GLOBAL MARKETS & ORDER BLOCKS  |  {today_str}", font=get_font(22, bold=True), fill=ACCENT)
    d.text((70, 95), "Today's Topics", font=get_font(54, bold=True), fill=TEXT_WHITE)
    d.text((70, 165), topic_title, font=get_font(26), fill=TEXT_MUTED)

    y = 240
    for i, heading in enumerate(chapter_headings, start=1):
        d.rounded_rectangle([70, y, w - 70, y + 95], radius=14, fill=CARD_BG, outline=(48, 54, 61), width=2)
        d.rounded_rectangle([95, y + 20, 150, y + 75], radius=10, fill=ACCENT)
        d.text((113, y + 28), str(i), font=get_font(34, bold=True), fill=BG_COLOR)
        d.text((180, y + 28), heading, font=get_font(32, bold=True), fill=TEXT_WHITE)
        y += 120

    d.text((70, h - 45), "Educational content only — not financial advice.", font=get_font(18), fill=TEXT_MUTED)
    img.save(out_png)


def draw_market_pulse_slide(snap, today_str, out_png):
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 10], fill=ACCENT)
    d.text((70, 50), f"INDIAN MARKET SNAPSHOT  |  {today_str}", font=get_font(24, bold=True), fill=ACCENT)
    d.text((70, 95), "Key Indian Indices", font=get_font(48, bold=True), fill=TEXT_WHITE)

    y = 215
    for name in INDIA_KEYS:
        price, pct = snap.get(name, (0.0, 0.0))
        color = GREEN if pct >= 0 else RED
        sign = "+" if pct >= 0 else ""
        d.rounded_rectangle([70, y, w - 70, y + 115], radius=14, fill=CARD_BG, outline=(48, 54, 61), width=2)
        d.text((105, y + 36), name, font=get_font(34, bold=True), fill=TEXT_WHITE)
        d.text((620, y + 36), f"{price:,.2f}", font=get_font(34, bold=True), fill=TEXT_WHITE)
        d.text((920, y + 36), f"{sign}{pct:.2f}%", font=get_font(34, bold=True), fill=color)
        y += 140

    d.text((70, h - 45), "Source: Yahoo Finance (delayed/closing data) — educational only.", font=get_font(18), fill=TEXT_MUTED)
    img.save(out_png)


def draw_world_markets_slide(snap, today_str, out_png):
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 10], fill=ACCENT_BLUE)
    d.text((70, 45), f"GLOBAL MARKET CUES  |  {today_str}", font=get_font(22, bold=True), fill=ACCENT_BLUE)
    d.text((70, 85), "World Markets Snapshot", font=get_font(46, bold=True), fill=TEXT_WHITE)

    col_x = [70, 660]
    row_y_start = 180
    card_w, card_h = 550, 95
    gap_y = 20

    for i, name in enumerate(WORLD_KEYS):
        price, pct = snap.get(name, (0.0, 0.0))
        color = GREEN if pct >= 0 else RED
        sign = "+" if pct >= 0 else ""

        x = col_x[i % 2]
        y = row_y_start + (i // 2) * (card_h + gap_y)

        d.rounded_rectangle([x, y, x + card_w, y + card_h], radius=12, fill=CARD_BG, outline=(48, 54, 61), width=2)
        d.text((x + 25, y + 28), name, font=get_font(28, bold=True), fill=TEXT_WHITE)
        d.text((x + 245, y + 28), f"{price:,.0f}", font=get_font(28, bold=True), fill=TEXT_WHITE)
        d.text((x + 415, y + 28), f"{sign}{pct:.2f}%", font=get_font(28, bold=True), fill=color)

    d.text((70, h - 45), "Source: Yahoo Finance (delayed/closing data) — educational only.", font=get_font(18), fill=TEXT_MUTED)
    img.save(out_png)


def draw_forex_slide(snap, today_str, out_png):
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 10], fill=ACCENT)
    d.text((70, 45), f"FOREIGN EXCHANGE  |  {today_str}", font=get_font(22, bold=True), fill=ACCENT)
    d.text((70, 85), "Currency & Forex Snapshot", font=get_font(46, bold=True), fill=TEXT_WHITE)

    col_x = [70, 660]
    row_y_start = 185
    card_w, card_h = 550, 110
    gap_y = 28

    for i, name in enumerate(FX_KEYS):
        price, pct = snap.get(name, (0.0, 0.0))
        color = GREEN if pct >= 0 else RED
        sign = "+" if pct >= 0 else ""
        fmt_price = f"{price:,.4f}" if name == "EUR/USD" else f"{price:,.2f}"

        x = col_x[i % 2]
        y = row_y_start + (i // 2) * (card_h + gap_y)

        d.rounded_rectangle([x, y, x + card_w, y + card_h], radius=12, fill=CARD_BG, outline=(48, 54, 61), width=2)
        d.text((x + 25, y + 36), name, font=get_font(28, bold=True), fill=TEXT_WHITE)
        d.text((x + 250, y + 36), fmt_price, font=get_font(28, bold=True), fill=TEXT_WHITE)
        d.text((x + 415, y + 36), f"{sign}{pct:.2f}%", font=get_font(28, bold=True), fill=color)

    d.text((70, h - 45), "Source: Yahoo Finance FX rates — educational content only.", font=get_font(18), fill=TEXT_MUTED)
    img.save(out_png)


def draw_crypto_slide(snap, today_str, out_png):
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 10], fill=ACCENT_BLUE)
    d.text((70, 45), f"CRYPTOCURRENCY MARKETS (24/7)  |  {today_str}", font=get_font(22, bold=True), fill=ACCENT_BLUE)
    d.text((70, 85), "Crypto Pulse Snapshot", font=get_font(46, bold=True), fill=TEXT_WHITE)

    col_x = [70, 660]
    row_y_start = 185
    card_w, card_h = 550, 110
    gap_y = 28

    for i, name in enumerate(CRYPTO_KEYS):
        price, pct = snap.get(name, (0.0, 0.0))
        color = GREEN if pct >= 0 else RED
        sign = "+" if pct >= 0 else ""
        fmt_price = f"${price:,.4f}" if name in ["XRP", "Dogecoin"] else f"${price:,.2f}"

        x = col_x[i % 2]
        y = row_y_start + (i // 2) * (card_h + gap_y)

        d.rounded_rectangle([x, y, x + card_w, y + card_h], radius=12, fill=CARD_BG, outline=(48, 54, 61), width=2)
        d.text((x + 25, y + 36), name, font=get_font(28, bold=True), fill=TEXT_WHITE)
        d.text((x + 235, y + 36), fmt_price, font=get_font(28, bold=True), fill=TEXT_WHITE)
        d.text((x + 415, y + 36), f"{sign}{pct:.2f}%", font=get_font(28, bold=True), fill=color)

    d.text((70, h - 45), "Source: Yahoo Finance (delayed USD prices) — educational only.", font=get_font(18), fill=TEXT_MUTED)
    img.save(out_png)


def draw_orderblock_slide(snap, obs, today_str, out_png):
    """Dedicated slide showing SMC Bullish & Bearish Order Blocks."""
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 10], fill=ACCENT)
    d.text((70, 45), f"SMART MONEY CONCEPTS (DAILY)  |  {today_str}", font=get_font(22, bold=True), fill=ACCENT)
    d.text((70, 85), "Order Block Zones Snapshot", font=get_font(46, bold=True), fill=TEXT_WHITE)

    col_x = [70, 660]
    row_y_start = 180
    card_w, card_h = 550, 140
    gap_y = 22

    for i, name in enumerate(OB_KEYS):
        price, _ = snap.get(name, (0.0, 0.0))
        bull_ob, bear_ob = obs.get(name, (None, None))
        bull_txt = f"{bull_ob[0]:,.1f} – {bull_ob[1]:,.1f}" if bull_ob else "None recent"
        bear_txt = f"{bear_ob[0]:,.1f} – {bear_ob[1]:,.1f}" if bear_ob else "None recent"

        x = col_x[i % 2]
        y = row_y_start + (i // 2) * (card_h + gap_y)

        d.rounded_rectangle([x, y, x + card_w, y + card_h], radius=12, fill=CARD_BG, outline=(48, 54, 61), width=2)
        d.text((x + 22, y + 18), f"{name}  ({price:,.2f})", font=get_font(24, bold=True), fill=TEXT_WHITE)
        d.text((x + 22, y + 60), f"Bull OB: {bull_txt}", font=get_font(22, bold=True), fill=GREEN)
        d.text((x + 22, y + 96), f"Bear OB: {bear_txt}", font=get_font(22, bold=True), fill=RED)

    d.text((70, h - 45), "Educational SMC Order Block scan — not financial advice.", font=get_font(18), fill=TEXT_MUTED)
    img.save(out_png)


def draw_topic_detail_slide(num, total, heading, bullets, out_png):
    w, h = 1280, 720
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 10], fill=ACCENT_BLUE)
    d.text((70, 50), f"TOPIC {num} OF {total}", font=get_font(24, bold=True), fill=ACCENT_BLUE)

    y = 100
    for line in textwrap.wrap(heading, width=36):
        d.text((70, y), line, font=get_font(48, bold=True), fill=TEXT_WHITE)
        y += 58

    card_top = max(y + 25, 220)
    d.rounded_rectangle([70, card_top, w - 70, h - 85], radius=16, fill=CARD_BG, outline=(48, 54, 61), width=2)

    by = card_top + 45
    for b in bullets:
        d.ellipse([110, by + 12, 128, by + 30], fill=ACCENT)
        for line in textwrap.wrap(b, width=48):
            d.text((150, by), line, font=get_font(30), fill=TEXT_WHITE)
            by += 44
        by += 26

    d.text((70, h - 45), "Educational content only — not financial advice.", font=get_font(18), fill=TEXT_MUTED)
    img.save(out_png)


def draw_short_slide(snap, topic, today_str, out_png):
    w, h = 1080, 1920
    img = Image.new("RGB", (w, h), BG_COLOR)
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, w, 18], fill=ACCENT)
    d.text((70, 100), f"GLOBAL MARKET PULSE • {today_str}", font=get_font(30, bold=True), fill=ACCENT)

    y = 175
    for line in textwrap.wrap(topic["title"], width=22):
        d.text((70, y), line, font=get_font(56, bold=True), fill=TEXT_WHITE)
        y += 70

    highlight_items = [
        ("Nifty 50", ""),
        ("S&P 500", ""),
        ("USD/INR", "₹"),
        ("Bitcoin", "$"),
    ]
    y = max(y + 45, 420)
    for name, prefix in highlight_items:
        price, pct = snap.get(name, (0.0, 0.0))
        color = GREEN if pct >= 0 else RED
        sign = "+" if pct >= 0 else ""
        d.rounded_rectangle([70, y, w - 70, y + 165], radius=20, fill=CARD_BG, outline=(48, 54, 61), width=3)
        d.text((115, y + 28), name, font=get_font(36, bold=True), fill=TEXT_MUTED)
        d.text((115, y + 80), f"{prefix}{price:,.2f}", font=get_font(48, bold=True), fill=TEXT_WHITE)
        d.text((665, y + 68), f"{sign}{pct:.2f}%", font=get_font(46, bold=True), fill=color)
        y += 200

    y += 30
    d.text((70, y), "TODAY'S TOPICS & ORDER BLOCKS", font=get_font(30, bold=True), fill=ACCENT_BLUE)
    y += 55
    for i, ch in enumerate(topic["chapters"], start=1):
        for line in textwrap.wrap(f"{i}. {ch['heading']}", width=34):
            d.text((70, y), line, font=get_font(34, bold=True), fill=TEXT_WHITE)
            y += 48
        y += 14

    d.text((70, h - 110), "Educational content only. Not financial advice.", font=get_font(26), fill=TEXT_MUTED)
    img.save(out_png)


# ---------------- YOUTUBE UPLOAD ----------------
def get_youtube_client():
    creds = Credentials(
        token=None,
        refresh_token=YT_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=YT_CLIENT_ID,
        client_secret=YT_CLIENT_SECRET,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def upload_video(yt, file_path, title, description, tags):
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:15],
            "categoryId": "25",
        },
        "status": {
            "privacyStatus": YT_PRIVACY,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(file_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    print(f"Uploaded: {title} -> https://youtu.be/{resp['id']}")
    return resp["id"]


# ---------------- MAIN ----------------
def main():
    today = datetime.datetime.now(IST).strftime("%d %b %Y")
    topic_idx, topic = load_next_topic()
    snap, obs = fetch_market_and_orderblocks()
    disclaimer = "\n\nDisclaimer: Educational content only. Not SEBI-registered investment advice."
    tags = ["Indian Stock Market", "Nifty 50", "S&P 500", "Forex", "Crypto", "Order Block"]

    # Optional: Send Order Block zones to Telegram if secrets are configured
    send_telegram_orderblocks(snap, obs, today)

    # 1. Build Short (always runs)
    short_png = OUT_DIR / "short.png"
    short_mp3 = OUT_DIR / "short.mp3"
    short_mp4 = OUT_DIR / "short.mp4"
    draw_short_slide(snap, topic, today, short_png)

    short_speech = (
        f"Here is your global market and order block update for {today}. "
        f"Today's topics are: {', '.join(c['heading'] for c in topic['chapters'])}. "
    )
    for name, unit in [("Nifty 50", ""), ("S&P 500", ""), ("USD/INR", "rupees"), ("Bitcoin", "dollars")]:
        price, pct = snap.get(name, (0.0, 0.0))
        if price > 0:
            direction = "up" if pct >= 0 else "down"
            unit_txt = f" {unit}" if unit else ""
            short_speech += f"{name} is at {price:,.2f}{unit_txt}, {direction} {abs(pct):.2f} percent. "
    short_speech += "Check the full episode for complete world markets, forex, crypto, and order block zones."

    make_voice(short_speech, short_mp3)
    render_mp4(short_png, short_mp3, short_mp4)
    print(f"Built Short: {short_mp4}")

    # 2. Build Topics-First Long Episode (evening slot only)
    long_mp4 = None
    headings = [c["heading"] for c in topic["chapters"]]
    if RUN_SLOT == "evening":
        clips = []

        overview_png, overview_mp3, overview_mp4 = OUT_DIR / "topics_overview.png", OUT_DIR / "topics_overview.mp3", OUT_DIR / "topics_overview.mp4"
        draw_topics_overview_slide(topic["title"], headings, today, overview_png)
        overview_speech = (
            f"Welcome to your global market and order block briefing for {today}. "
            f"Our main theme is {topic['title']}. "
            "Here are today's topics: "
            + " ".join(f"Topic {i}: {h}." for i, h in enumerate(headings, start=1))
            + " First let's review Indian indices, world markets, forex, crypto, and order block zones."
        )
        make_voice(overview_speech, overview_mp3)
        render_mp4(overview_png, overview_mp3, overview_mp4)
        clips.append(overview_mp4)

        pulse_png, pulse_mp3, pulse_mp4 = OUT_DIR / "market_pulse.png", OUT_DIR / "market_pulse.mp3", OUT_DIR / "market_pulse.mp4"
        draw_market_pulse_slide(snap, today, pulse_png)
        pulse_speech = "First, major Indian indices. " + " ".join(
            f"{n} is at {snap[n][0]:,.0f}, {'up' if snap[n][1] >= 0 else 'down'} {abs(snap[n][1]):.2f} percent."
            for n in INDIA_KEYS if snap.get(n, (0, 0))[0] > 0
        )
        make_voice(pulse_speech, pulse_mp3)
        render_mp4(pulse_png, pulse_mp3, pulse_mp4)
        clips.append(pulse_mp4)

        world_png, world_mp3, world_mp4 = OUT_DIR / "world_markets.png", OUT_DIR / "world_markets.mp3", OUT_DIR / "world_markets.mp4"
        draw_world_markets_slide(snap, today, world_png)
        world_speech = "Next, global market cues. " + " ".join(
            f"{n} is at {snap[n][0]:,.0f}, {'up' if snap[n][1] >= 0 else 'down'} {abs(snap[n][1]):.2f} percent."
            for n in WORLD_KEYS if snap.get(n, (0, 0))[0] > 0
        )
        make_voice(world_speech, world_mp3)
        render_mp4(world_png, world_mp3, world_mp4)
        clips.append(world_mp4)

        fx_png, fx_mp3, fx_mp4 = OUT_DIR / "forex_pulse.png", OUT_DIR / "forex_pulse.mp3", OUT_DIR / "forex_pulse.mp4"
        draw_forex_slide(snap, today, fx_png)
        fx_speech = "Now for foreign exchange rates. " + " ".join(
            f"{n} is at {(f'{snap[n][0]:.4f}' if n == 'EUR/USD' else f'{snap[n][0]:.2f}')}, {'up' if snap[n][1] >= 0 else 'down'} {abs(snap[n][1]):.2f} percent."
            for n in FX_KEYS if snap.get(n, (0, 0))[0] > 0
        )
        make_voice(fx_speech, fx_mp3)
        render_mp4(fx_png, fx_mp3, fx_mp4)
        clips.append(fx_mp4)

        crypto_png, crypto_mp3, crypto_mp4 = OUT_DIR / "crypto_pulse.png", OUT_DIR / "crypto_pulse.mp3", OUT_DIR / "crypto_pulse.mp4"
        draw_crypto_slide(snap, today, crypto_png)
        crypto_speech = "Checking the twenty-four seven cryptocurrency markets. " + " ".join(
            f"{n} is at {(f'{snap[n][0]:.4f}' if n in ['XRP', 'Dogecoin'] else f'{snap[n][0]:,.2f}')} dollars, {'up' if snap[n][1] >= 0 else 'down'} {abs(snap[n][1]):.2f} percent."
            for n in CRYPTO_KEYS if snap.get(n, (0, 0))[0] > 0
        )
        make_voice(crypto_speech, crypto_mp3)
        render_mp4(crypto_png, crypto_mp3, crypto_mp4)
        clips.append(crypto_mp4)

        ob_png, ob_mp3, ob_mp4 = OUT_DIR / "orderblock_pulse.png", OUT_DIR / "orderblock_pulse.mp3", OUT_DIR / "orderblock_pulse.mp4"
        draw_orderblock_slide(snap, obs, today, ob_png)
        ob_parts = ["Here are the latest daily smart-money Order Block zones."]
        for n in ["Nifty 50", "S&P 500", "Bitcoin"]:
            bull_ob, bear_ob = obs.get(n, (None, None))
            if bull_ob:
                ob_parts.append(f"{n} bullish order block is between {bull_ob[0]:,.0f} and {bull_ob[1]:,.0f}.")
            if bear_ob:
                ob_parts.append(f"{n} bearish order block is between {bear_ob[0]:,.0f} and {bear_ob[1]:,.0f}.")
        make_voice(" ".join(ob_parts), ob_mp3)
        render_mp4(ob_png, ob_mp3, ob_mp4)
        clips.append(ob_mp4)

        total = len(topic["chapters"])
        for i, ch in enumerate(topic["chapters"], start=1):
            c_png, c_mp3, c_mp4 = OUT_DIR / f"topic_{i}.png", OUT_DIR / f"topic_{i}.mp3", OUT_DIR / f"topic_{i}.mp4"
            draw_topic_detail_slide(i, total, ch["heading"], ch["bullets"], c_png)
            make_voice(ch["speech"], c_mp3)
            render_mp4(c_png, c_mp3, c_mp4)
            clips.append(c_mp4)

        long_mp4 = OUT_DIR / "long_episode.mp4"
        concat_mp4s(clips, long_mp4)
        print(f"Built Long Episode: {long_mp4}")

    # 3. Upload to YouTube only when all 3 secrets are configured
    if not has_youtube_secrets():
        print("SKIPPING YouTube upload: YT_CLIENT_ID, YT_CLIENT_SECRET, or YT_REFRESH_TOKEN is missing.")
        print("Videos are saved in build_output/ and attached as GitHub Actions Artifacts.")
        return

    yt = get_youtube_client()
    upload_video(
        yt,
        short_mp4,
        f"Market & OB Pulse ({today}) | {topic['title'][:40]} #Shorts",
        f"India, World Markets, Forex, Crypto & Order Blocks.\n\n{topic['hashtags']} #Shorts{disclaimer}",
        tags + ["Shorts"],
    )

    if long_mp4 and long_mp4.exists():
        desc_lines = "\n".join(f"{i}. {h}" for i, h in enumerate(headings, start=1))
        upload_video(
            yt,
            long_mp4,
            f"{topic['title']} | Markets & Order Blocks ({today})",
            f"Markets covered: India, US, Europe, Asia, Forex, Crypto & Order Blocks.\n\nTopics covered:\n{desc_lines}\n\n{topic['hashtags']}{disclaimer}",
            tags,
        )
        save_next_topic_index(topic_idx)


if __name__ == "__main__":
    main()

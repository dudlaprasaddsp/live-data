import asyncio, json, os
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
import uvicorn
from kiteconnect import KiteConnect, KiteTicker

API_KEY      = os.environ["KITE_API_KEY"]
ACCESS_TOKEN = os.environ["KITE_ACCESS_TOKEN"]

# Pre-fill these at startup from kite.quote() + 14d historical ATR
OPEN_PRICE  = {}   # token -> today's open
NORMAL_MOVE = {}   # token -> 14-day ADR in ₹
SYMBOLS     = {}   # token -> "RELIANCE"
TOKENS      = []

STATE = {}
app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])

kws = KiteTicker(API_KEY, ACCESS_TOKEN)

def on_ticks(ws, ticks):
    for t in ticks:
        tok = t["instrument_token"]
        ltp = t["last_price"]
        o   = OPEN_PRICE.get(tok, ltp)
        nm  = NORMAL_MOVE.get(tok) or 1
        dist = ltp - o
        STATE[SYMBOLS.get(tok, str(tok))] = {
            "symbol": SYMBOLS.get(tok, str(tok)),
            "ltp": ltp,
            "open": o,
            "move_pct": round(dist / o * 100, 2) if o else 0,
            "strength": round(abs(dist) / nm, 2),
            "side": "Bullish" if dist > 0 else "Bearish",
            "volume": t.get("volume", 0),
        }

def on_connect(ws, response):
    ws.subscribe(TOKENS)
    ws.set_mode(ws.MODE_FULL, TOKENS)

kws.on_ticks   = on_ticks
kws.on_connect = on_connect

@app.on_event("startup")
async def start_ws():
    # prefill OPEN_PRICE / NORMAL_MOVE / SYMBOLS here via KiteConnect REST
    asyncio.create_task(asyncio.to_thread(kws.connect))

@app.websocket("/ws")
async def stream(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.send_text(json.dumps(list(STATE.values())))
            await asyncio.sleep(1)
    except Exception:
        await ws.close()

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
"""
Angel One live feed: SmartAPI WebSocket ticks -> asyncio queue -> local candle builder.

 * History is fetched ONCE per symbol/timeframe over REST (seed), then candles are
   built from live ticks, so there is no REST polling and no rate-limit problems.
 * The SDK's WebSocket runs in its own thread; ticks cross into the asyncio event
   loop through call_soon_threadsafe, and an async consumer updates the candles.
 * If the socket drops, it reconnects with back-off, logs in again and re-seeds.

NOTE: Angel One uses a plain WebSocket (not SignalR). Prices arrive in paise (x100).
"""
import asyncio
import threading
import time

import pandas as pd
from app_logs import logger

TFMIN = {"1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "30m": 30, "1h": 60, "1d": 1440}
EXCH_TYPE = {"NSE": 1, "NFO": 2, "BSE": 3, "BFO": 4, "MCX": 5}
# Trading day per exchange (IST): ticks outside it are ignored when building candles.
SESSION = {"MCX": ((9, 0), (23, 55))}            # MCX: 09:00 to 23:55 (23:30 while US daylight saving is on)
DEFAULT_SESSION = ((9, 15), (15, 30))            # NSE / BSE
IST = "Asia/Kolkata"


def ws_token(tok: str) -> str:
    """Index tokens differ between REST (99926000) and WebSocket (26000)."""
    return tok[3:] if tok.startswith("999") and len(tok) == 8 else tok     # 8-digit index tokens only (MCX tokens are shorter)


class CandleBuilder:
    """Keeps a seed DataFrame (open/high/low/close) and folds live ticks into it."""

    def __init__(self, tf: str, seed: pd.DataFrame, exch: str = "NSE"):
        self.mins, self.df = TFMIN[tf], seed.copy()
        self.open_t, self.close_t = SESSION.get(exch, DEFAULT_SESSION)

    def tick(self, px: float, ts: pd.Timestamp) -> None:
        if self.mins >= 1440:
            start = ts.normalize()
        else:
            day = ts.normalize()
            o = day + pd.Timedelta(hours=self.open_t[0], minutes=self.open_t[1])
            if ts < o or ts >= day + pd.Timedelta(hours=self.close_t[0], minutes=self.close_t[1]):
                return                                           # outside market hours
            step = pd.Timedelta(minutes=self.mins)
            start = o + ((ts - o) // step) * step
        df = self.df
        if df.index.tz is not None:
            start = start.tz_convert(df.index.tz)
        if len(df) and start == df.index[-1]:
            i = df.index[-1]
            df.at[i, "close"] = px
            df.at[i, "high"] = max(df.at[i, "high"], px)
            df.at[i, "low"] = min(df.at[i, "low"], px)
        elif not len(df) or start > df.index[-1]:
            df.loc[start] = [px, px, px, px]


class LiveFeed:
    def __init__(self, client, loop: asyncio.AbstractEventLoop):
        self.client, self.loop = client, loop
        self.q: asyncio.Queue = asyncio.Queue()
        self.dirty = asyncio.Event()
        self.lock = threading.Lock()
        self.builders: dict = {}      # (symbol, tf) -> CandleBuilder
        self.tokmap: dict = {}        # (exchange_type, ws token) -> [(symbol, tf)]
        self.subs: set = set()        # (exchange_type, ws token)
        self.errors: dict = {}
        self.ltp: dict = {}           # (exchange_type, ws token) -> last price (option premiums too)
        self.ltp_at: dict = {}        # monotonic receipt time
        self.connected = self.opened = self.reseed = False
        self.sws = None

    async def start(self) -> None:
        self._tasks = [asyncio.create_task(self._consume()), asyncio.create_task(self._supervise())]

    # ---- websocket thread (blocking SDK) ----
    def _run_ws(self) -> None:
        from SmartApi.smartWebSocketV2 import SmartWebSocketV2
        c = self.client
        sws = SmartWebSocketV2(c.auth_token, c.cred["api_key"], c.cred["client_id"], c.feed_token)

        def on_open(ws):
            with self.lock:
                self.ltp_at.clear()
                self.connected = self.opened = True
            logger.info("Angel WebSocket connected")
            self._subscribe(sws, set(self.subs))

        def on_data(ws, msg):
            self.loop.call_soon_threadsafe(self.q.put_nowait, msg)

        def on_down(*a):
            with self.lock:
                self.connected = False
            logger.warning("Angel WebSocket disconnected")

        sws.on_open, sws.on_data, sws.on_error, sws.on_close = on_open, on_data, on_down, on_down
        self.sws = sws
        sws.connect()                                            # blocks until closed

    @staticmethod
    def _subscribe(sws, subs: set) -> None:
        by: dict = {}
        for et, tok in subs:
            by.setdefault(et, []).append(tok)
        if by:
            sws.subscribe("bbmid", 1, [{"exchangeType": et, "tokens": t} for et, t in by.items()])  # 1 = LTP

    # ---- async tasks ----
    async def _supervise(self) -> None:
        delay = 5
        while True:
            t = threading.Thread(target=self._run_ws, daemon=True)
            t.start()
            while t.is_alive():
                await asyncio.sleep(2)
            self.connected, self.reseed = False, True
            delay = 5 if self.opened else min(delay * 2, 60)
            self.opened = False
            logger.warning("Angel WebSocket stopped; reconnecting in %s seconds", delay)
            await asyncio.sleep(delay)
            try:
                await asyncio.to_thread(self.client.login)       # fresh tokens before reconnecting
            except Exception as e:
                logger.warning("Angel WebSocket login retry failed: %s", type(e).__name__)

    async def _consume(self) -> None:
        while True:
            msg = await self.q.get()
            try:
                tok, px = str(msg.get("token", "")).strip('"'), msg.get("last_traded_price")
                if px is None:
                    continue
                tick_key = (int(msg.get("exchange_type") or 0), tok)
                ms = msg.get("exchange_timestamp")
                ts = (pd.Timestamp(ms, unit="ms", tz="UTC").tz_convert(IST) if ms
                      else pd.Timestamp.now(tz=IST))
                with self.lock:
                    self.ltp[tick_key] = float(px) / 100.0
                    self.ltp_at[tick_key] = time.monotonic()
                    for key in self.tokmap.get(tick_key, ()):
                        self.builders[key].tick(float(px) / 100.0, ts)
                self.dirty.set()
            except Exception as e:
                logger.warning("Angel tick processing failed: %s", type(e).__name__)

    async def ensure(self, pairs: list) -> None:
        """Seed + subscribe any (WatchItem, tf) not yet tracked. REST is used only here."""
        if self.reseed:                                          # after a reconnect: rebuild from history
            with self.lock:
                self.builders.clear(); self.tokmap.clear()
            self.reseed = False
        new = []
        for it, tf in pairs:
            key = (it.symbol, tf)
            if key in self.builders:
                continue
            try:
                ex, tok = await asyncio.to_thread(self.client.resolve, it)
                seed = await asyncio.to_thread(self.client.candles, ex, tok, tf)
                wt, et = ws_token(tok), EXCH_TYPE.get(ex, 1)
                with self.lock:
                    self.builders[key] = CandleBuilder(tf, seed, ex)
                    self.tokmap.setdefault((et, wt), []).append(key)
                self.errors.pop(key, None)
                logger.info("Live feed ready: symbol=%r timeframe=%s", it.symbol, tf)
                if (et, wt) not in self.subs:
                    self.subs.add((et, wt)); new.append((et, wt))
            except Exception as e:
                previous = self.errors.get(key)
                self.errors[key] = str(e)[:120]
                if previous != self.errors[key]:
                    logger.warning("Live feed setup failed: symbol=%r timeframe=%s error=%s",
                                   it.symbol, tf, type(e).__name__)
        if new and self.connected and self.sws:
            await asyncio.to_thread(self._subscribe, self.sws, set(new))

    def watch(self, exch: str, token: str) -> None:
        """Subscribe an option contract so its live premium streams in."""
        k = (EXCH_TYPE.get(exch, 2), ws_token(token))
        if k not in self.subs:
            self.subs.add(k)
            if self.connected and self.sws:
                try:
                    self._subscribe(self.sws, {k})
                except Exception as e:
                    self.subs.discard(k)
                    logger.warning("Angel subscription failed: exchange=%s error=%s", exch, type(e).__name__)

    def price(self, exch: str, token: str, max_age: float = 10.0) -> float | None:
        """Return a recent streamed price only while the feed is connected."""
        key = (EXCH_TYPE.get(exch, 2), ws_token(token))
        with self.lock:
            received = self.ltp_at.get(key)
            if not self.connected or received is None or time.monotonic() - received > max_age:
                return None
            return self.ltp.get(key)

    async def wait_dirty(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self.dirty.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        self.dirty.clear()

    # ---- read side (called from the cycle thread) ----
    def ready(self, symbol: str, tf: str) -> bool:
        return (symbol, tf) in self.builders

    def df(self, symbol: str, tf: str) -> pd.DataFrame:
        with self.lock:
            return self.builders[(symbol, tf)].df.copy()

#!/usr/bin/env python3
"""
BB Mid Band Signal + ATM Option  (Angel One SmartAPI edition)
Python port of BB_MidBand_ATM_Option_Telegram_Paper.afl

NEW in this version
  * Angel One (SmartAPI) login: api_key, client_id, PIN/password, TOTP secret
  * Watchlist: scan many symbols in one loop
  * Timeframe: choose the candle timeframe (1m,3m,5m,10m,15m,30m,1h,1d),
    globally or per symbol

Signal logic (same as the AFL)
  BUY  : close > BB Mid (SMA)  -> ATM CALL (CE)
  SELL : close < BB Mid        -> ATM PUT  (PE)
  Optional RSI filter, ExRem (first candle of each new signal only),
  ATM strike = floor(close/step + 0.5) * step,
  Telegram + Paper Trader sends once per signal candle.

This script only generates signals/alerts. It does NOT place real orders.

Install:
    pip install pandas numpy requests python-dotenv smartapi-python pyotp logzero websocket-client
    (optional) pip install yfinance matplotlib

First run:
    python bb_midband_atm_signals.py --init-config     # creates config.json
    # edit config.json and add credentials to .env, then:
    python bb_midband_atm_signals.py
"""

from __future__ import annotations

import argparse
import threading
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv
from app_logs import logger

LOCAL_ENV_FILE = Path(__file__).resolve().with_name(".env")


def data_directory() -> Path:
    if os.getenv("PROSPER_DATA_DIR"):
        return Path(os.environ["PROSPER_DATA_DIR"])
    if os.getenv("WEBSITE_INSTANCE_ID"):
        return Path("/home/prosper")
    return Path(".")

IST = ZoneInfo("Asia/Kolkata")
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"

# ----------------------------------------------------------------------------
# Timeframes   key -> (Angel interval name, default lookback days)
# ----------------------------------------------------------------------------
TF_MAP = {
    "1m":  ("ONE_MINUTE",     5),
    "3m":  ("THREE_MINUTE",  10),
    "5m":  ("FIVE_MINUTE",   10),
    "10m": ("TEN_MINUTE",    15),
    "15m": ("FIFTEEN_MINUTE", 20),
    "30m": ("THIRTY_MINUTE", 30),
    "1h":  ("ONE_HOUR",      60),
    "1d":  ("ONE_DAY",      300),
}
YF_INTERVAL = {"1m": "1m", "3m": "5m", "5m": "5m", "10m": "15m", "15m": "15m",
               "30m": "30m", "1h": "60m", "1d": "1d"}

# Index tokens used by Angel One (exchange, symboltoken)
INDEX_TOKENS = {
    "NIFTY":      ("NSE", "99926000"),
    "BANKNIFTY":  ("NSE", "99926009"),
    "FINNIFTY":   ("NSE", "99926037"),
    "MIDCPNIFTY": ("NSE", "99926074"),
    "SENSEX":     ("BSE", "99919000"),
}

# MCX: fallback strike step per commodity, used only when the live scrip master is unavailable (demo data,
# or login problems). With live data the real step is read from the option strikes in the scrip master.
MCX_STEP = {"CRUDEOIL": 50, "CRUDEOILM": 50, "NATURALGAS": 5, "NATGASMINI": 5, "GOLD": 100, "GOLDM": 100,
            "SILVER": 250, "SILVERM": 250, "COPPER": 5, "ZINC": 5}

CONFIG_TEMPLATE = {
    "watchlist": [
        {"symbol": "NIFTY", "exchange": "NSE"},
        {"symbol": "BANKNIFTY", "exchange": "NSE", "timeframe": "15m"},
        {"symbol": "RELIANCE", "exchange": "NSE", "strike_step": 20}
    ],
    "timeframe": "5m",
    "send_on": "closed",
    "source": "angel",
    "poll_seconds": 15,
    "market_hours_only": True,
    "indicators": {"bb_period": 20, "bb_dev": 2.0, "use_rsi": False, "rsi_period": 14},
    "alerts": {"enabled": True, "sound_file": "C:\\Windows\\Media\\ding.wav"},
    "telegram": {"enabled": True},
    "paper_trader": {"enabled": True, "url": "http://127.0.0.1:5055/signal"}
}

# ----------------------------------------------------------------------------
# Config objects
# ----------------------------------------------------------------------------


@dataclass
class WatchItem:
    symbol: str
    exchange: str = "NSE"
    token: str = ""
    timeframe: str = ""          # blank = use global timeframe
    strike_step: int = 0         # 0 = auto
    underlying: str = ""         # blank = auto
    exp_tag: str = ""            # e.g. 25NOV -> NIFTY25NOV24500CE


@dataclass
class Settings:
    angel: dict = field(default_factory=dict)
    watchlist: list[WatchItem] = field(default_factory=list)
    timeframe: str = "5m"
    send_on: str = "closed"           # live | closed
    source: str = "angel"             # angel | yfinance | csv
    csv_path: str = ""
    poll_seconds: int = 15
    market_hours_only: bool = True
    bb_period: int = 20
    bb_dev: float = 2.0
    use_rsi: bool = False
    rsi_period: int = 14
    strategy: str = "bb"                  # bb = BB Mid Band, macd = MACD histogram momentum
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    macd_entry_bars: int = 2              # dark bars needed to enter
    macd_exit_bars: int = 2               # light bars that trigger an exit
    bb_on: bool = False                   # BB Mid confirms MACD entries (it is the base strategy when MACD is off)
    cpr_on: bool = True                   # CPR / R1 / S1 price filter for MACD entries
    st_on: bool = False                   # Supertrend: exit on flips, optional entry confirmation
    st_period: int = 10
    st_mult: float = 3.0
    st_confirm: bool = True
    alerts_on: bool = True
    sound_file: str = ""
    tg_on: bool = True
    bot_token: str = ""
    chat_id: str = ""
    paper_on: bool = True
    paper_url: str = "http://127.0.0.1:5055/signal"
    paper_secret: str = ""


def load_settings(path: Path) -> Settings:
    load_dotenv(dotenv_path=LOCAL_ENV_FILE, override=False, interpolate=False)
    if not path.exists():
        sys.exit(f"{path} not found. Run with --init-config to create a template.")
    raw = json.loads(path.read_text(encoding="utf-8"))
    ind, al, tg, pp = (raw.get(k, {}) for k in ("indicators", "alerts", "telegram", "paper_trader"))

    wl = []
    for w in raw.get("watchlist", []):
        if isinstance(w, str):
            w = {"symbol": w}
        wl.append(WatchItem(
            symbol=w["symbol"].strip(), exchange=w.get("exchange", "NSE").upper(),
            token=str(w.get("token", "")), timeframe=w.get("timeframe", ""),
            strike_step=int(w.get("strike_step", 0)), underlying=w.get("underlying", ""),
            exp_tag=w.get("exp_tag", "")))

    # environment variables override the file (handy for keeping secrets out of it)
    angel = dict(raw.get("angel_one", {}))
    for k, env in (("api_key", "ANGEL_API_KEY"), ("client_id", "ANGEL_CLIENT_ID"),
                   ("password", "ANGEL_PASSWORD"), ("totp_secret", "ANGEL_TOTP_SECRET")):
        angel[k] = os.getenv(env, angel.get(k, ""))

    s = Settings(
        angel=angel, watchlist=wl,
        timeframe=raw.get("timeframe", "5m"), send_on=raw.get("send_on", "closed"),
        source=raw.get("source", "angel"), csv_path=raw.get("csv_path", ""),
        poll_seconds=int(raw.get("poll_seconds", 15)),
        market_hours_only=bool(raw.get("market_hours_only", True)),
        bb_period=int(ind.get("bb_period", 20)), bb_dev=float(ind.get("bb_dev", 2.0)),
        use_rsi=bool(ind.get("use_rsi", False)), rsi_period=int(ind.get("rsi_period", 14)),
        alerts_on=bool(al.get("enabled", True)), sound_file=al.get("sound_file", ""),
        tg_on=bool(tg.get("enabled", True)),
        bot_token=os.getenv("TG_BOT_TOKEN", tg.get("bot_token", "")),
        chat_id=os.getenv("TG_CHAT_ID", tg.get("chat_id", "")),
        paper_on=bool(pp.get("enabled", True)), paper_url=pp.get("url", ""),
        paper_secret=os.getenv("SIGNAL_SECRET", pp.get("secret", "")),
    )
    validate(s)
    return s


def validate(s: Settings) -> None:
    if not s.watchlist:
        sys.exit("watchlist is empty")
    for tf in {s.timeframe, *(w.timeframe for w in s.watchlist if w.timeframe)}:
        if tf not in TF_MAP:
            sys.exit(f"Invalid timeframe '{tf}'. Use one of: {', '.join(TF_MAP)}")
    if s.send_on not in ("live", "closed"):
        sys.exit("send_on must be 'live' or 'closed'")
    if s.source == "angel":
        missing = [k for k in ("api_key", "client_id", "password", "totp_secret")
                   if not s.angel.get(k) or str(s.angel[k]).startswith("PASTE")]
        if missing:
            sys.exit(f"Angel One credentials missing in environment or config: {', '.join(missing)}")


# ----------------------------------------------------------------------------
# Underlying name + strike step (same order as the AFL if / else-if chain)
# ----------------------------------------------------------------------------

def resolve_underlying(item: WatchItem) -> tuple[str, int]:
    sym = item.symbol.upper()
    if item.exchange == "MCX":                   # commodity: the option "name" is the symbol itself
        under = (item.underlying or sym).upper()
        return under, (item.strike_step if item.strike_step > 0 else MCX_STEP.get(under, 50))
    if "BANKNIFTY" in sym:
        under, step = "BANKNIFTY", 100
    elif "FINNIFTY" in sym:
        under, step = "FINNIFTY", 50
    elif "MIDCPNIFTY" in sym:
        under, step = "MIDCPNIFTY", 25
    elif "BANKEX" in sym:
        under, step = "BANKEX", 100
    elif "SENSEX" in sym:
        under, step = "SENSEX", 100
    elif "NIFTY" in sym:
        under, step = "NIFTY", 50
    else:
        under, step = item.symbol, 50
    if item.underlying:
        under = item.underlying
    if item.strike_step > 0:
        step = item.strike_step
    return under, step


# ----------------------------------------------------------------------------
# Indicators / signals
# ----------------------------------------------------------------------------

def rsi_wilder(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    ag = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    al = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    out = 100 - 100 / (1 + ag / al.replace(0, np.nan))
    out[(al == 0) & (ag > 0)] = 100.0
    return out


def exrem(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """AmiBroker ExRem: first True in a, then ignore repeats until b is True."""
    out = np.zeros(len(a), dtype=bool)
    active = False
    for i in range(len(a)):
        if a[i] and not active:
            out[i] = True
            active = True
        if b[i]:
            active = False
    return out


def supertrend(d: pd.DataFrame, period: int, mult: float):
    """ATR (Wilder) Supertrend. Returns (line, direction) with direction +1 = up trend, -1 = down trend."""
    h, l, c = d["high"].to_numpy(), d["low"].to_numpy(), d["close"].to_numpy()
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum.reduce([h - l, np.abs(h - pc), np.abs(l - pc)])
    atr = pd.Series(tr, index=d.index).ewm(alpha=1 / period, adjust=False).mean().to_numpy()
    ub, lb = (h + l) / 2 + mult * atr, (h + l) / 2 - mult * atr
    n = len(c); fu, fl, dr, st = ub.copy(), lb.copy(), np.ones(n, int), np.zeros(n)
    st[0] = lb[0]
    for i in range(1, n):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        if dr[i - 1] == -1 and c[i] > fu[i - 1]:
            dr[i] = 1
        elif dr[i - 1] == 1 and c[i] < fl[i - 1]:
            dr[i] = -1
        else:
            dr[i] = dr[i - 1]
        st[i] = fl[i] if dr[i] == 1 else fu[i]
    return pd.Series(st, index=d.index), pd.Series(dr, index=d.index)


def cpr_levels(d: pd.DataFrame):
    """CPR top/bottom, R1 and S1 from the PREVIOUS day's high/low/close."""
    day = pd.Series(d.index.date, index=d.index)
    g = d.groupby(day.to_numpy()).agg(H=("high", "max"), L=("low", "min"), C=("close", "last")).shift(1)
    H, L, C = (day.map(g[k]).astype(float) for k in ("H", "L", "C"))
    P = (H + L + C) / 3
    BC = (H + L) / 2
    TC = 2 * P - BC
    return np.maximum(TC, BC), np.minimum(TC, BC), 2 * P - L, 2 * P - H


def macd_signals(d: pd.DataFrame, s: Settings):
    """
    MACD histogram momentum rules.
      dark bar  = histogram bar growing away from zero; light bar = shrinking toward zero.
      The bar that crosses zero is dark bar #1. Equal-height or light bars reset the streak, and a
      new streak can only start from a new zero cross. Entry fires only when the streak equals the
      configured dark-bar count (never later). Exit flags fire on the configured light-bar count.
      CALL needs close above CPR top and R1; PUT needs S1 < close < CPR bottom (when CPR filter is on).
      Optional Supertrend confirmation: CALL needs an up trend, PUT a down trend.
    """
    h, c = d["hist"].to_numpy(), d["close"].to_numpy()
    top, bot, r1, s1, sd = (d[k].to_numpy() for k in ("cpr_top", "cpr_bot", "r1", "s1", "st_dir"))
    n, N, M = len(h), max(1, int(s.macd_entry_bars)), max(1, int(s.macd_exit_bars))
    buy, sell, xl, xs = (np.zeros(n, bool) for _ in range(4))
    cs = ps = ll = ls = 0
    gate = s.st_on and s.st_confirm
    for i in range(1, n):
        hp, hc = h[i - 1], h[i]
        if np.isnan(hp) or np.isnan(hc):
            continue
        up, dn = hp <= 0 < hc, hp >= 0 > hc                              # zero crossings
        cs = 1 if up else (cs + 1 if (hc > 0 and cs > 0 and hc > hp) else 0)
        ps = 1 if dn else (ps + 1 if (hc < 0 and ps > 0 and hc < hp) else 0)
        ll = ll + 1 if (hc > 0 and hc < hp) else 0                       # fading bullish bars
        ls = ls + 1 if (hc < 0 and hc > hp) else 0                       # fading bearish bars
        xl[i], xs[i] = ll == M, ls == M
        buy[i] = cs == N and (not s.cpr_on or (c[i] > top[i] and c[i] > r1[i])) and (not gate or sd[i] == 1)
        sell[i] = ps == N and (not s.cpr_on or (s1[i] < c[i] < bot[i])) and (not gate or sd[i] == -1)
    return buy, sell, xl, xs


def compute_signals(df: pd.DataFrame, s: Settings, strike_step: int) -> pd.DataFrame:
    d = df.copy()
    c = d["close"]
    d["bb_mid"] = c.rolling(s.bb_period).mean()
    sd = c.rolling(s.bb_period).std(ddof=0)
    d["bb_top"] = d["bb_mid"] + s.bb_dev * sd
    d["bb_bot"] = d["bb_mid"] - s.bb_dev * sd
    d["rsi"] = rsi_wilder(c, s.rsi_period)

    ema = lambda x, n: x.ewm(span=n, adjust=False).mean()
    d["macd"] = ema(c, s.macd_fast) - ema(c, s.macd_slow)
    d["macd_sig"] = ema(d["macd"], s.macd_signal)
    d["hist"] = d["macd"] - d["macd_sig"]
    d["st"], d["st_dir"] = supertrend(d, int(s.st_period), float(s.st_mult))
    d["cpr_top"], d["cpr_bot"], d["r1"], d["s1"] = cpr_levels(d)

    light_l = light_s = np.zeros(len(d), bool)
    if s.strategy == "macd":
        buy, sell, light_l, light_s = macd_signals(d, s)
        if s.use_rsi:                                     # RSI filter confirms MACD entries too
            buy = buy & (d["rsi"] >= 50).to_numpy()
            sell = sell & (d["rsi"] < 50).to_numpy()
        if s.bb_on:                                       # price on the right side of the BB Mid line
            buy = buy & (c > d["bb_mid"]).to_numpy()
            sell = sell & (c < d["bb_mid"]).to_numpy()
    else:
        buy_c = (c > d["bb_mid"]).to_numpy()
        sell_c = (c < d["bb_mid"]).to_numpy()
        if s.use_rsi:
            r = d["rsi"]
            buy_c = buy_c & (r >= 50).to_numpy()          # BUY needs RSI 50 or above
            sell_c = sell_c & (r < 50).to_numpy()         # SELL needs RSI below 50
        if s.st_on and s.st_confirm:                      # Supertrend must agree with the entry
            buy_c = buy_c & (d["st_dir"] == 1).to_numpy()
            sell_c = sell_c & (d["st_dir"] == -1).to_numpy()
        buy = exrem(buy_c, sell_c)
        sell = exrem(sell_c, buy)
    d["buy"], d["sell"] = buy, sell

    # exit flags: Supertrend flips always exit (when Supertrend is on), MACD light bars in MACD mode
    sdir = d["st_dir"].to_numpy()
    flip_dn = np.r_[False, (sdir[1:] == -1) & (sdir[:-1] == 1)] if s.st_on else np.zeros(len(d), bool)
    flip_up = np.r_[False, (sdir[1:] == 1) & (sdir[:-1] == -1)] if s.st_on else np.zeros(len(d), bool)
    d["x_long"], d["x_short"] = flip_dn | light_l, flip_up | light_s
    d["x_why_l"] = np.where(flip_dn, "Supertrend flip", np.where(light_l, "MACD light bars", ""))
    d["x_why_s"] = np.where(flip_up, "Supertrend flip", np.where(light_s, "MACD light bars", ""))
    d["atm_strike"] = np.floor(c / strike_step + 0.5) * strike_step
    return d


# ----------------------------------------------------------------------------
# Angel One client
# ----------------------------------------------------------------------------

class AngelClient:
    def __init__(self, cred: dict):
        self.cred = cred
        self.api = None
        self.logged_at: datetime | None = None
        self._last = 0.0
        self._tl = threading.Lock()
        self._scrips: list[dict] | None = None

    def login(self) -> None:
        from SmartApi import SmartConnect
        import pyotp

        cred, last = self.cred, "no response"
        for attempt in (1, 2):
            self.api = SmartConnect(api_key=str(cred["api_key"]).strip())
            totp = pyotp.TOTP(str(cred["totp_secret"]).replace(" ", "").strip()).now()
            res = self.api.generateSession(str(cred["client_id"]).strip(), str(cred["password"]).strip(), totp)
            if res and res.get("status"):
                break
            last = (res or {}).get("message") or "no response from Angel One"
            if attempt == 1 and "totp" in last.lower():
                time.sleep(3)                         # the 30-second code may have just rolled over: retry once
            else:
                break
        else:
            res = None
        if not res or not res.get("status"):
            low = last.lower()
            hint = (" (check the TOTP secret and that your PC clock is exact)" if "totp" in low else
                    " (use your MPIN as the password, not the web password)" if ("password" in low or "pin" in low) else
                    " (check the API key and client ID)" if ("key" in low or "client" in low) else "")
            raise RuntimeError(f"Angel One login failed: {last}{hint}")
        self.logged_at = datetime.now()
        data = res.get("data") or {}
        self.auth_token = data.get("jwtToken", "")        # used by the WebSocket feed
        try:
            self.feed_token = data.get("feedToken") or self.api.getfeedToken()
        except Exception:
            self.feed_token = ""
        print(f"[angel] logged in as {cred['client_id']}")

    def logout(self) -> None:
        try:
            if self.api:
                self.api.terminateSession(self.cred["client_id"])
        except Exception:
            pass

    def _throttle(self, gap: float = 1.1) -> None:
        """SmartAPI allows ~3 historical calls/sec (180/min); keep well under it."""
        with self._tl:
            wait = self._last + gap - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()

    # ---- symbol token lookup ----
    def _load_scrips(self) -> list[dict]:
        if self._scrips is None:
            cache = data_directory() / "scrip_master.json"
            fresh = cache.exists() and (time.time() - cache.stat().st_mtime) < 86400
            if not fresh:
                r = requests.get(SCRIP_MASTER_URL, timeout=60)
                r.raise_for_status()
                cache.write_bytes(r.content)
            self._scrips = json.loads(cache.read_text(encoding="utf-8"))
        return self._scrips

    def find_option(self, under: str, target: float, opt: str, nth: int = 0, exch: str = ""):
        """Real option from the scrip master: chosen expiry (0 nearest, 1 next), strike nearest to `target`.
        exch="MCX" searches commodity options; anything else searches NFO / BFO."""
        today, found = datetime.now(IST).date(), []
        segs = ("MCX",) if exch == "MCX" else ("NFO", "BFO")
        for sc in self._load_scrips():
            if sc.get("name") != under or not str(sc.get("instrumenttype", "")).startswith("OPT"):
                continue
            if sc.get("exch_seg") not in segs or not sc.get("symbol", "").endswith(opt):
                continue
            try:
                strike = float(sc["strike"]) / 100
                if exch == "MCX" and abs(strike / target - 1) > 0.5 >= abs(float(sc["strike"]) / target - 1):
                    strike = float(sc["strike"])                 # scrip master gave the strike without the x100
                exp = datetime.strptime(sc["expiry"], "%d%b%Y").date()
            except (ValueError, KeyError):
                continue
            if exp >= today:
                found.append((exp, strike, sc))
        expiries = sorted({f[0] for f in found})
        if len(expiries) <= nth:
            return None
        exp, strike, sc = min((f for f in found if f[0] == expiries[nth]), key=lambda f: abs(f[1] - target))
        if abs(strike - target) > target * 0.02:                 # nothing sensible near the price
            return None
        return {"exch": sc["exch_seg"], "token": sc["token"], "symbol": sc["symbol"], "expiry": exp,
                "strike": strike, "lot": int(float(sc.get("lotsize") or 0))}

    def ltp(self, exch: str, symbol: str, token: str) -> float:
        self._throttle(0.5)
        r = self.api.ltpData(exch, symbol, token)
        return float(r["data"]["ltp"])

    def resolve(self, item: WatchItem) -> tuple[str, str]:
        """Return (exchange, symboltoken) for a watchlist item."""
        if item.token:
            return item.exchange, item.token
        key = item.symbol.upper()
        if item.exchange == "MCX":
            return "MCX", self._mcx_future(item.underlying.upper() or key)
        if key in INDEX_TOKENS:
            return INDEX_TOKENS[key]
        for sc in self._load_scrips():
            if sc.get("exch_seg") == item.exchange and sc.get("symbol", "").upper() in (key, key + "-EQ"):
                return item.exchange, sc["token"]
        raise ValueError(f"Token not found for {item.symbol} on {item.exchange}. "
                         f"Put the 'token' in the watchlist entry.")

    def _mcx_future(self, name: str) -> str:
        """Token of the nearest unexpired futures contract: MCX options are options on this future."""
        today, best = datetime.now(IST).date(), None
        for sc in self._load_scrips():
            if sc.get("exch_seg") != "MCX" or sc.get("name") != name or sc.get("instrumenttype") != "FUTCOM":
                continue
            try:
                exp = datetime.strptime(sc["expiry"], "%d%b%Y").date()
            except (ValueError, KeyError):
                continue
            if exp >= today and (best is None or exp < best[0]):
                best = (exp, sc["token"])
        if not best:
            raise ValueError(f"No MCX futures contract found for {name}. Check the symbol, e.g. CRUDEOIL, "
                             f"NATURALGAS, GOLDM, SILVERM, COPPER.")
        return best[1]

    def find_future(self, under: str, nth: int = 0):
        """MCX futures contract from the scrip master: nth 0 = nearest unexpired month, 1 = next month."""
        today, found = datetime.now(IST).date(), []
        for sc in self._load_scrips():
            if sc.get("exch_seg") != "MCX" or sc.get("name") != under or sc.get("instrumenttype") != "FUTCOM":
                continue
            try:
                exp = datetime.strptime(sc["expiry"], "%d%b%Y").date()
            except (ValueError, KeyError):
                continue
            if exp >= today:
                found.append((exp, sc))
        found.sort(key=lambda f: f[0])
        if len(found) <= nth:
            return None
        exp, sc = found[nth]
        return {"exch": "MCX", "token": sc["token"], "symbol": sc["symbol"], "expiry": exp, "strike": 0.0,
                "lot": int(float(sc.get("lotsize") or 0))}

    def mcx_step(self, name: str) -> int | None:
        """Strike step of an MCX option, read from the live scrip master (most common gap between strikes)."""
        today, strikes, exps = datetime.now(IST).date(), {}, set()
        for sc in self._load_scrips():
            if sc.get("exch_seg") != "MCX" or sc.get("name") != name or not str(sc.get("instrumenttype", "")).startswith("OPT"):
                continue
            try:
                exp = datetime.strptime(sc["expiry"], "%d%b%Y").date()
                if exp >= today:
                    strikes.setdefault(exp, set()).add(float(sc["strike"]) / 100)
            except (ValueError, KeyError):
                continue
        if not strikes:
            return None
        ks = sorted(strikes[min(strikes)])
        gaps = [round(b - a, 4) for a, b in zip(ks, ks[1:]) if b > a]
        if not gaps:
            return None
        step = max(set(gaps), key=gaps.count)
        return int(step) if float(step).is_integer() else step

    # ---- candles ----
    def candles(self, exchange: str, token: str, tf: str, days: int | None = None) -> pd.DataFrame:
        interval, default_days = TF_MAP[tf]
        now = datetime.now(IST)
        params = {
            "exchange": exchange, "symboltoken": token, "interval": interval,
            "fromdate": (now - timedelta(days=days or default_days)).strftime("%Y-%m-%d %H:%M"),
            "todate": now.strftime("%Y-%m-%d %H:%M"),
        }
        res = None
        for attempt in (1, 2, 3):
            self._throttle()
            try:
                res = self.api.getCandleData(params)
                if res and res.get("status") and res.get("data"):
                    break
            except Exception as e:
                res = {"message": str(e)}
            msg = str(res).lower()
            if "access rate" in msg or "access denied" in msg or "too many" in msg:
                time.sleep(2 * attempt)              # rate limited: back off, do NOT re-login
            elif attempt == 1:
                self.login()                         # session probably expired
        if not res or not res.get("data"):
            raise RuntimeError(f"No candle data: {res}")
        return parse_candles(res["data"])


def parse_candles(rows: list) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["datetime", "open", "high", "low", "close", "volume"])
    df["datetime"] = pd.to_datetime(df["datetime"])
    df = df.set_index("datetime").sort_index()
    return df[["open", "high", "low", "close"]].astype(float).dropna()


# ----------------------------------------------------------------------------
# Other data sources (optional)
# ----------------------------------------------------------------------------

def load_csv(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df.columns = [x.strip().lower() for x in df.columns]
    tcol = next(c for c in ("datetime", "date", "time", "timestamp") if c in df.columns)
    df["datetime"] = pd.to_datetime(df[tcol])
    return df.sort_values("datetime").set_index("datetime")[["open", "high", "low", "close"]].astype(float)


YF_MAP = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}


def load_yf(item: WatchItem, tf: str) -> pd.DataFrame:
    import yfinance as yf
    t = YF_MAP.get(item.symbol.upper(), item.symbol + (".NS" if item.exchange == "NSE" else ".BO"))
    df = yf.download(t, period="30d" if tf != "1d" else "1y", interval=YF_INTERVAL[tf],
                     progress=False, auto_adjust=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns = [str(x).lower() for x in df.columns]
    return df[["open", "high", "low", "close"]].astype(float).dropna()


# ----------------------------------------------------------------------------
# Output channels
# ----------------------------------------------------------------------------

def play_sound(path: str) -> None:
    try:
        import winsound
        if path and os.path.exists(path):
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            winsound.MessageBeep()
    except ImportError:
        print("\a", end="")


def send_telegram(s: Settings, msg: str) -> bool | None:
    """True = accepted by Telegram, False = failed (worth retrying), None = not configured (skipped)."""
    if not s.bot_token or s.bot_token.startswith("PASTE") or not s.chat_id:
        print("[telegram] bot token / chat id not set - skipped")
        logger.warning("Telegram send skipped: bot token or chat ID not configured")
        return None
    started = time.monotonic()
    try:
        r = requests.post(f"https://api.telegram.org/bot{s.bot_token}/sendMessage",
                          data={"chat_id": s.chat_id, "text": msg}, timeout=10)
        if not r.ok:
            print(f"[telegram] error {r.status_code}: {r.text}")
            logger.warning("Telegram send failed: HTTP %s, elapsed=%.3fs", r.status_code, time.monotonic() - started)
            return False
        logger.info("Telegram accepted signal, elapsed=%.3fs", time.monotonic() - started)
        return True
    except requests.RequestException as e:
        print(f"[telegram] failed: {e}")
        logger.warning("Telegram send failed: %s, elapsed=%.3fs", type(e).__name__, time.monotonic() - started)
        return False


def send_paper(s: Settings, under: str, action: str, px: str, strike: str, tm: str) -> None:
    params = {"secret": s.paper_secret, "symbol": under, "action": action,
              "price": px, "strike": strike, "time": tm}
    try:
        r = requests.get(s.paper_url, params=params, timeout=5)
        if not r.ok:
            print(f"[paper] error {r.status_code}: {r.text}")
    except requests.RequestException as e:
        print(f"[paper] failed: {e}")


# ----------------------------------------------------------------------------
# Signal handling: once per signal candle, per symbol + timeframe
# ----------------------------------------------------------------------------

_sent: dict[str, str] = {}    # "<channel>|<symbol>|<tf>" -> "BUY_<time>"

# ----------------------------------------------------------------------------
# Telegram EXIT messages for signals already sent to Telegram.
# Open signals are kept per "<exchange>|<symbol>|<tf>" so segments / indices never share state,
# and each EXIT repeats the exact option of its own signal.
# ----------------------------------------------------------------------------

TIME_FMT = "%Y-%m-%d %H:%M:%S"
EXIT_RETRY_SECONDS = 30
_open_lock = threading.RLock()
_open: dict[str, list[dict]] | None = None      # None = not loaded from disk yet
_exit_retry_at: dict[tuple, float] = {}
_SIG_FIELDS = {"side", "symbol", "exchange", "option", "time"}


def open_signals_path() -> Path:
    return data_directory() / "telegram_open_signals.json"


def _open_signals() -> dict[str, list[dict]]:
    global _open
    if _open is None:
        _open = {}
        path = open_signals_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("not an object")
            _open = {str(k): [x for x in v if isinstance(x, dict) and _SIG_FIELDS <= x.keys()]
                     for k, v in raw.items() if isinstance(v, list)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            logger.warning("Open Telegram signals could not be loaded (%s); starting empty", type(e).__name__)
            try:
                path.replace(path.with_suffix(".corrupt"))
            except OSError:
                pass
    return _open


def _save_open() -> None:
    path = open_signals_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: v for k, v in (_open or {}).items() if v}, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        logger.warning("Open Telegram signals could not be saved: %s", type(e).__name__)


def open_signals() -> list[dict]:
    with _open_lock:
        return [dict(x) for v in _open_signals().values() for x in v]


def _track_open(key: str, sig: dict) -> None:
    with _open_lock:
        book = _open_signals().setdefault(key, [])
        if any(x["side"] == sig["side"] and x["option"] == sig["option"] for x in book):
            return                       # the same option is already open: one EXIT will cover it
        book.append(sig)
        _save_open()


def _send_exit(s: Settings, sig: dict, exit_time: str, reason: str) -> bool:
    """True when the open signal is finished (sent, or Telegram not configured); False keeps it for a retry."""
    rk = (sig["exchange"], sig["symbol"], sig["side"], sig["option"], sig["time"])
    if time.monotonic() < _exit_retry_at.get(rk, 0):
        return False
    sent = send_telegram(s, f"{sig['side']} EXIT\n{sig['symbol']}\nOption: {sig['option']}\nTime: {exit_time}")
    if sent is False:
        _exit_retry_at[rk] = time.monotonic() + EXIT_RETRY_SECONDS
        logger.warning("Exit not delivered, will retry: %s symbol=%r option=%s reason=%s",
                       sig["side"], sig["symbol"], sig["option"], reason)
        return False
    _exit_retry_at.pop(rk, None)
    print(f"[EXIT] {sig['side']} {sig['symbol']} {sig['option']} ({reason}) at {exit_time}")
    logger.info("Exit signal: %s symbol=%r option=%s signal_time=%s exit_time=%s reason=%s",
                sig["side"], sig["symbol"], sig["option"], sig["time"], exit_time, reason)
    return True


def _process_exits(d: pd.DataFrame, s: Settings, key: str, pos: int) -> None:
    """Exit an open signal on the first evaluated candle AFTER its signal candle that shows an
    opposite signal or the strategy's own exit flag (Supertrend flip / MACD light bars)."""
    with _open_lock:
        sigs = _open_signals().get(key)
        if not sigs:
            return
        times = np.asarray(pd.DatetimeIndex(d.index).strftime(TIME_FMT))
        last = len(d) + pos                                  # evaluated candle (closed or live)
        none = np.zeros(len(d), bool)
        col = lambda c: d[c].to_numpy(dtype=bool) if c in d.columns else none
        keep, changed = [], False
        for sig in sigs:
            is_buy = sig["side"] == "BUY"
            opp, flag = (col("sell"), col("x_long")) if is_buy else (col("buy"), col("x_short"))
            start = int(np.searchsorted(times, sig["time"], side="right"))
            hits = np.flatnonzero((opp | flag)[start:last + 1])
            if not len(hits):
                keep.append(sig)
                continue
            i = start + int(hits[0])
            why = d.iloc[i].get("x_why_l" if is_buy else "x_why_s", "") if flag[i] else ""
            reason = "Opposite signal" if opp[i] else (str(why) or "Strategy exit")
            if _send_exit(s, sig, times[i], reason):
                changed = True
            else:
                keep.append(sig)
        if changed:
            _open_signals()[key] = keep
            _save_open()


def square_off_signals(s: Settings, due, exit_time: str) -> None:
    """Send EXIT for every open Telegram signal for which due(exchange, signal_time) is True."""
    if not s.tg_on:
        return
    with _open_lock:
        book, changed = _open_signals(), False
        for key, sigs in list(book.items()):
            keep = []
            for sig in sigs:
                if due(sig["exchange"], sig["time"]) and _send_exit(s, sig, exit_time, "Square-off"):
                    changed = True
                else:
                    keep.append(sig)
            book[key] = keep
        if changed:
            _save_open()


def process_latest(d: pd.DataFrame, s: Settings, item: WatchItem, tf: str,
                   under: str) -> None:
    pos = -2 if s.send_on == "closed" else -1     # Ref(x,-1) vs Ref(x,0) in the AFL
    if len(d) < abs(pos):
        return
    open_key = f"{item.exchange}|{item.symbol}|{tf}"
    if s.tg_on:                                   # exits first, so an opposite signal reads EXIT then SIGNAL
        _process_exits(d, s, open_key, pos)
    row = d.iloc[pos]
    if not (row["buy"] or row["sell"]):
        return

    is_buy = bool(row["buy"])
    side, opt = ("BUY", "CE") if is_buy else ("SELL", "PE")
    sig_time = pd.Timestamp(d.index[pos]).strftime("%Y-%m-%d %H:%M:%S")
    px = f"{row['close']:.2f}"
    strike = str(int(row["atm_strike"]))
    option_sym = f"{under}{item.exp_tag}{strike}{opt}"
    key = f"{side}_{sig_time}"
    word = "above" if is_buy else "below"
    tag = f"{item.symbol}|{tf}"
    basis = f"close {word} BB Mid" if s.strategy == "bb" else f"MACD {'bullish' if is_buy else 'bearish'} momentum"

    def first_time(channel: str) -> bool:
        k = f"{channel}|{tag}"
        if _sent.get(k) == key:
            return False
        _sent[k] = key
        return True

    if first_time("log"):
        logger.info("Signal detected: %s symbol=%r timeframe=%s candle_start=%s mode=%s",
                    side, item.symbol, tf, sig_time, s.send_on)

    if s.alerts_on and first_time("console"):
        print(f"[ALERT] {side} signal ({tf}): {basis} | {item.symbol} | "
              f"Price {px} | ATM {opt} {option_sym}")
        play_sound(s.sound_file)

    if s.tg_on and first_time("tg"):
        if send_telegram(s, f"{side} SIGNAL\n{item.symbol}\nOption: {option_sym}\nTime: {sig_time}"):
            _track_open(open_key, {"side": side, "symbol": item.symbol, "exchange": item.exchange,
                                   "option": option_sym, "time": sig_time})

    if s.paper_on and first_time("paper"):
        send_paper(s, under, side, px, strike, sig_time)


def scan_table(d: pd.DataFrame, n: int) -> pd.DataFrame:
    x = d[d["buy"] | d["sell"]].tail(n).copy()
    x["Option"] = np.where(x["buy"], "CE", "PE")
    x["Signal"] = np.where(x["buy"], "BUY", "SELL")
    out = x[["close", "bb_mid", "rsi", "atm_strike", "Option", "Signal"]]
    out.columns = ["Close", "BB Mid", "RSI", "ATM Strike", "Option", "Signal"]
    return out.round({"Close": 2, "BB Mid": 2, "RSI": 1, "ATM Strike": 0})


def title_line(d: pd.DataFrame, item: WatchItem, tf: str, under: str) -> str:
    last = d.iloc[-1]
    t = f"{item.symbol:<12} [{tf}] Close {last['close']:.2f}  Mid {last['bb_mid']:.2f}"
    strike = int(last["atm_strike"])
    if last["buy"]:
        t += f"  >> BUY | {under}{item.exp_tag}{strike}CE"
    elif last["sell"]:
        t += f"  >> SELL | {under}{item.exp_tag}{strike}PE"
    return t


def plot_chart(d: pd.DataFrame, item: WatchItem, tf: str, s: Settings, last_n: int = 300) -> None:
    import matplotlib.pyplot as plt
    x = d.tail(last_n)
    xs = np.arange(len(x))
    fig, ax = plt.subplots(figsize=(14, 7))
    ax.plot(xs, x["close"], color="white", lw=1, label="Close")
    ax.plot(xs, x["bb_mid"], color="gold", lw=2, label="BB Mid")
    ax.plot(xs, x["bb_top"], color="limegreen", lw=1, label="BB Upper")
    ax.plot(xs, x["bb_bot"], color="red", lw=1, label="BB Lower")
    for i, (_, r) in enumerate(x.iterrows()):
        if r["buy"]:
            ax.annotate(f"BUY CE {int(r['atm_strike'])}", (i, r["low"]), xytext=(0, -30),
                        textcoords="offset points", color="lime", ha="center", fontsize=7,
                        arrowprops=dict(arrowstyle="->", color="lime"))
        if r["sell"]:
            ax.annotate(f"SELL PE {int(r['atm_strike'])}", (i, r["high"]), xytext=(0, 30),
                        textcoords="offset points", color="red", ha="center", fontsize=7,
                        arrowprops=dict(arrowstyle="->", color="red"))
    ticks = np.linspace(0, len(x) - 1, 8, dtype=int)
    ax.set_xticks(ticks)
    ax.set_xticklabels([pd.Timestamp(x.index[t]).strftime("%d-%b %H:%M") for t in ticks], rotation=30)
    ax.set_facecolor("black"); fig.patch.set_facecolor("black"); ax.tick_params(colors="white")
    ax.set_title(f"{item.symbol} [{tf}]  BB({s.bb_period},{s.bb_dev}) Mid Band", color="white")
    ax.legend(facecolor="black", labelcolor="white")
    plt.tight_layout(); plt.show()


# ----------------------------------------------------------------------------
# Main loop
# ----------------------------------------------------------------------------

def market_open(exchange: str = "NSE") -> bool:
    n = datetime.now(IST)
    if n.weekday() >= 5:
        return False
    t = (n.hour, n.minute)
    if exchange == "MCX":                        # commodities: 09:00 to 23:55 (23:30 while US daylight saving is on)
        return (9, 0) <= t <= (23, 55)
    return (9, 15) <= t <= (15, 30)


def run_cycle(s: Settings, client: AngelClient | None, args, plot_state: dict) -> None:
    for item in s.watchlist:
        tf = item.timeframe or s.timeframe
        under, step = resolve_underlying(item)
        try:
            if s.source == "angel":
                ex, tok = client.resolve(item)
                df = client.candles(ex, tok, tf)
                time.sleep(0.4)                       # stay under SmartAPI rate limit
            elif s.source == "yfinance":
                df = load_yf(item, tf)
            else:
                df = load_csv(s.csv_path)

            d = compute_signals(df, s, step)
            print(f"{datetime.now(IST):%H:%M:%S}  {title_line(d, item, tf, under)}")
            if args.scan:
                t = scan_table(d, args.scan)
                print(t.to_string() if not t.empty else "  no signals")
            process_latest(d, s, item, tf, under)
            if args.plot and not plot_state.get("done"):
                plot_state["done"] = True
                plot_chart(d, item, tf, s)
        except Exception as e:
            print(f"[error] {item.symbol} [{tf}]: {e}")
            if args.once and s.source != "angel":
                raise


def main() -> None:
    p = argparse.ArgumentParser(description="BB Mid Band ATM signals - Angel One edition")
    p.add_argument("--config", default="config.json")
    p.add_argument("--init-config", action="store_true", help="write a config.json template")
    p.add_argument("--timeframe", choices=list(TF_MAP), help="override global timeframe")
    p.add_argument("--when", choices=["live", "closed"], help="override send_on")
    p.add_argument("--source", choices=["angel", "yfinance", "csv"], help="override data source")
    p.add_argument("--csv", default="", help="CSV path (with --source csv)")
    p.add_argument("--once", action="store_true", help="single pass then exit")
    p.add_argument("--scan", type=int, default=0, help="print last N signals per symbol")
    p.add_argument("--plot", action="store_true", help="plot first watchlist symbol")
    p.add_argument("--no-telegram", action="store_true")
    p.add_argument("--no-paper", action="store_true")
    p.add_argument("--ignore-hours", action="store_true", help="run outside market hours")
    args = p.parse_args()

    cfg_path = Path(args.config)
    if args.init_config:
        if cfg_path.exists():
            sys.exit(f"{cfg_path} already exists - not overwritten")
        cfg_path.write_text(json.dumps(CONFIG_TEMPLATE, indent=2), encoding="utf-8")
        try:
            os.chmod(cfg_path, 0o600)
        except OSError:
            pass
        print(f"Created {cfg_path}. Set your credentials in .env and edit the watchlist. "
              f"Keep both files private (never upload/share them).")
        return

    # allow offline CSV testing without real credentials
    if args.source:
        raw_src = args.source
    else:
        raw_src = None
    if raw_src == "csv":
        os.environ.setdefault("ANGEL_API_KEY", "x"); os.environ.setdefault("ANGEL_CLIENT_ID", "x")
        os.environ.setdefault("ANGEL_PASSWORD", "x"); os.environ.setdefault("ANGEL_TOTP_SECRET", "x")

    s = load_settings(cfg_path)
    if args.timeframe: s.timeframe = args.timeframe
    if args.when: s.send_on = args.when
    if args.source: s.source = args.source
    if args.csv: s.csv_path = args.csv
    if args.no_telegram: s.tg_on = False
    if args.no_paper: s.paper_on = False
    validate(s)

    client = None
    if s.source == "angel":
        client = AngelClient(s.angel)
        client.login()

    names = ", ".join(f"{w.symbol}[{w.timeframe or s.timeframe}]" for w in s.watchlist)
    print(f"Watchlist: {names} | source: {s.source} | send on: {s.send_on} candle")

    plot_state: dict = {}
    try:
        while True:
            if args.once or args.ignore_hours or not s.market_hours_only or market_open():
                # SmartAPI sessions are valid ~1 day; refresh if the script runs long
                if client and client.logged_at and (datetime.now() - client.logged_at) > timedelta(hours=8):
                    client.login()
                run_cycle(s, client, args, plot_state)
            else:
                print(f"{datetime.now(IST):%H:%M:%S}  market closed - waiting")
            if args.once:
                break
            time.sleep(s.poll_seconds)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        if client:
            client.logout()


if __name__ == "__main__":
    main()

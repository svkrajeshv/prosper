#!/usr/bin/env python3
"""
BB Mid Band ATM Signals - Dashboard (single page UI)

Run:   pip install flask pandas numpy requests python-dotenv smartapi-python pyotp
       python dashboard.py            ->  open http://127.0.0.1:8050

Needs bb_midband_atm_signals.py in the same folder. If the environment has valid
Angel One credentials it trades off live data; otherwise it starts in DEMO mode
(simulated candles, Telegram/paper sends disabled) so you can try the UI.
UI changes are saved to dashboard_state.json. Signals/alerts only - no real orders.
"""
import asyncio, inspect, re, contextlib, copy, hmac, io, json, math, os, sqlite3, threading, time, zlib
from collections import deque
from datetime import date, datetime, timedelta
from html import escape
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import numpy as np
import pandas as pd
from flask import Flask, g, jsonify, redirect, request, Response, send_file, session
from werkzeug.exceptions import HTTPException
from werkzeug.security import safe_join
try:
    import websockets                       # pip install websockets
except ImportError:
    websockets = None

import bb_midband_atm_signals as m
import app_logs
import auth
try:
    import telegram_notifier as tn     # entry / exit / daily-summary Telegram messages
except Exception as _e:                # missing file or bad config.json: dashboard still runs
    tn = None
    print("[telegram_notifier] not loaded:", _e)
try:
    import angel_feed as af
except ImportError:        # falls back to REST polling if angel_feed.py is missing
    af = None

IS_AZURE = bool(os.getenv("WEBSITE_INSTANCE_ID"))
DATA_DIR = m.data_directory()
DATA_DIR.mkdir(parents=True, exist_ok=True)
CFG, STATE = Path("config.json"), DATA_DIR / "dashboard_state.json"
lock = threading.RLock()
alerts, rows = deque(maxlen=100), {}
status = {"msg": "starting", "updated": "-"}
client = None
FEED = None
LOGS = None
m.play_sound = lambda p: None            # sound is played by the browser instead

S = m.Settings(source="demo", send_on="closed", poll_seconds=5.0, alerts_on=True,
               sound_file="", tg_on=False, paper_on=False)
S.watchlist = [m.WatchItem("NIFTY"), m.WatchItem("BANKNIFTY", timeframe="15m"),
               m.WatchItem("RELIANCE", strike_step=20)]
for w in S.watchlist:
    w.enabled = True; w.lots = 0
S.paper_enabled, S.capital, S.lots = True, 500000.0, 1
S.sl_pts, S.tgt_pts, S.trail_pts, S.trail_after_tgt = 20.0, 60.0, 0.0, 10.0
S.expiry_mode, S.strike_src, S.max_age, S.slip_pct, S.charges = "Nearest", "live", 180, 0.05, 30.0
S.day_target, S.day_sl, S.day_trail = 10000.0, 5000.0, 500.0
S.prem_pct, S.opt_delta = 0.5, 0.5
S.sltg_mode, S.squareoff, S.win_start, S.win_end = "pts", "15:15", "09:20", "15:00"
S.max_trades, S.direction, S.brokerage_pct = 0, "both", 0.0
S.lot_sizes = "NIFTY:75,BANKNIFTY:30,FINNIFTY:65,MIDCPNIFTY:140,SENSEX:20"
S.mcx_on, S.mcx_win_start, S.mcx_win_end, S.mcx_squareoff = True, "09:05", "23:00", "23:15"   # MCX trading option + its own hours
S.mcx_fut_contract = "Nearest"                                         # MCX futures contract month to trade: "Nearest" or "Next"
S.mcx_mode = "options"                                                  # MCX instrument: "options" (buy CE / PE) or "futures" (long / short)
S.mcx_fut_sl, S.mcx_fut_tgt, S.mcx_fut_trail, S.mcx_fut_trail_tgt = 0.5, 1.0, 0.0, 0.3   # futures SL / target / trail, % of entry price
S.mcx_summary_on = True                                                 # Telegram summary after the MCX close
UI_KEYS = ["timeframe", "send_on", "bb_period", "bb_dev", "use_rsi", "rsi_period", "tg_on", "poll_seconds",
           "paper_enabled", "capital", "lots", "sl_pts", "tgt_pts", "trail_pts", "trail_after_tgt", "expiry_mode",
           "strike_src", "max_age", "slip_pct", "charges", "day_target", "day_sl", "day_trail", "prem_pct",
           "opt_delta", "lot_sizes", "sltg_mode", "squareoff", "win_start", "win_end", "max_trades",
           "direction", "brokerage_pct", "bb_on", "strategy", "macd_fast", "macd_slow", "macd_signal", "macd_entry_bars",
           "macd_exit_bars", "cpr_on", "st_on", "st_period", "st_mult", "st_confirm",
           "mcx_on", "mcx_win_start", "mcx_win_end", "mcx_squareoff", "mcx_mode", "mcx_fut_sl", "mcx_fut_tgt",
           "mcx_fut_trail", "mcx_fut_trail_tgt", "mcx_summary_on", "mcx_fut_contract"]
PAPER = DATA_DIR / "paper_state.json"
def fresh():
    return {"v": 2, "realized": 0.0, "pos": {}, "trades": [],
            "day": {"date": "", "realized": 0.0, "peak": 0.0, "blocked": False, "trail_on": False, "opened": 0, "signals": 0}}


P = fresh()
_ptrade = {}
_xdone = {}


def load_config():
    m.load_dotenv(dotenv_path=m.LOCAL_ENV_FILE, override=False, interpolate=False)
    raw = {}
    if CFG.exists():
        raw = json.loads(CFG.read_text(encoding="utf-8"))
    S.angel = dict(raw.get("angel_one", {}))
    for key, env in (("api_key", "ANGEL_API_KEY"), ("client_id", "ANGEL_CLIENT_ID"),
                     ("password", "ANGEL_PASSWORD"), ("totp_secret", "ANGEL_TOTP_SECRET")):
        S.angel[key] = os.getenv(env, S.angel.get(key, ""))
    tg, pp = raw.get("telegram", {}), raw.get("paper_trader", {})
    S.bot_token = os.getenv("TG_BOT_TOKEN", tg.get("bot_token", ""))
    S.chat_id = os.getenv("TG_CHAT_ID", tg.get("chat_id", ""))
    S.paper_url = os.getenv("PAPER_TRADER_URL", pp.get("url", S.paper_url))
    S.paper_secret = os.getenv("SIGNAL_SECRET", pp.get("secret", ""))
    if all(S.angel.get(k) and not str(S.angel[k]).startswith("PASTE")
           for k in ("api_key", "client_id", "password", "totp_secret")):
        S.source = raw.get("source", "angel")
    S.feed = raw.get("feed", "websocket")
    if STATE.exists():
        st = json.loads(STATE.read_text(encoding="utf-8"))
        for k, v in st.get("settings", {}).items():
            setattr(S, k, v)
        if st.get("watchlist"):
            S.watchlist = []
            for w in st["watchlist"]:
                en, lt = w.pop("enabled", True), w.pop("lots", 0)
                rk = {k: w.pop(k, None) for k in ("sl", "tgt", "trail", "trail_tgt")}
                it = m.WatchItem(**w); it.enabled = en; it.lots = lt; S.watchlist.append(it)
                for k, v in rk.items():
                    setattr(it, k, v)


def load_paper():
    if PAPER.exists():
        d = json.loads(PAPER.read_text(encoding="utf-8"))
        if d.get("v") == 2:
            P.update(d)


_last_saved = [""]


def paper_save():
    db_save_day()
    s = json.dumps(P, indent=1)
    if s != _last_saved[0]:
        PAPER.write_text(s, encoding="utf-8"); _last_saved[0] = s


# ---------------- history database (SQLite, last 100 days) ----------------
DB = (DATA_DIR / "trade_history.db" if IS_AZURE or os.getenv("PROSPER_DATA_DIR")
      else Path(__file__).with_name("trade_history.db"))
KEEP_DAYS = 100
_db_lock = threading.Lock()
_day_last, _pruned = [None], [""]
DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY AUTOINCREMENT, exit_date TEXT NOT NULL, opt TEXT, symbol TEXT, tf TEXT,
  dir INTEGER, qty INTEGER, entry_time TEXT, exit_time TEXT, entry REAL, exit REAL, reason TEXT,
  pnl REAL, prem_src TEXT, data_source TEXT, UNIQUE(opt, entry_time, exit_time));
CREATE INDEX IF NOT EXISTS ix_trades_date ON trades(exit_date);
CREATE TABLE IF NOT EXISTS day_pnl(
  date TEXT PRIMARY KEY, realized REAL, trades INTEGER, wins INTEGER, losses INTEGER,
  signals INTEGER, opened INTEGER, blocked INTEGER, data_source TEXT, updated TEXT);
"""


def db_do(fn):
    """Run fn(conn) in one transaction. Database trouble is printed but never stops trading."""
    try:
        with _db_lock, contextlib.closing(sqlite3.connect(DB, timeout=10)) as c, c:
            return fn(c)
    except Exception as e:
        print("[db]", e)
        app_logs.logger.error("Database operation failed: %s", type(e).__name__)


def db_prune():
    cut = (datetime.now(m.IST) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    def go(c):
        c.execute("DELETE FROM trades WHERE exit_date < ?", (cut,))
        c.execute("DELETE FROM day_pnl WHERE date < ?", (cut,))
    db_do(go)


def db_save_trade(t):
    et = str(t.get("exit_time", ""))
    db_do(lambda c: c.execute(
        "INSERT OR IGNORE INTO trades(exit_date,opt,symbol,tf,dir,qty,entry_time,exit_time,entry,exit,reason,pnl,prem_src,data_source)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (et[:10], t.get("opt"), t.get("symbol"), t.get("tf"), t.get("dir"), t.get("qty"), t.get("entry_time"), et,
         t.get("entry"), t.get("exit"), t.get("reason"), t.get("pnl"), t.get("src"), S.source)))


def db_save_day():
    """Upsert today's row in day_pnl whenever its numbers change."""
    d = P["day"]; ds = d.get("date")
    if not ds:
        return
    sig = (ds, d["realized"], d.get("opened", 0), d.get("signals", 0), bool(d["blocked"]), S.source)
    if sig == _day_last[0]:
        return
    _day_last[0] = sig
    if _pruned[0] != ds:
        _pruned[0] = ds; db_prune()
    def go(c):
        w, l, n = c.execute("SELECT COALESCE(SUM(pnl>0),0), COALESCE(SUM(pnl<0),0), COUNT(*) FROM trades WHERE exit_date=?", (ds,)).fetchone()
        c.execute("INSERT OR REPLACE INTO day_pnl VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (ds, d["realized"], n, w, l, d.get("signals", 0), d.get("opened", 0), int(bool(d["blocked"])), S.source,
                   datetime.now(m.IST).strftime("%Y-%m-%d %H:%M:%S")))
    db_do(go)


def db_init():
    """Create tables, drop rows older than KEEP_DAYS, and copy in trades already in paper_state.json."""
    db_do(lambda c: c.executescript(DB_SCHEMA))
    db_prune()
    for t in P["trades"]:
        db_save_trade(t)
    db_save_day()
    db_prune()


DEFAULT_LOTS = {"NIFTY": 75, "BANKNIFTY": 30, "FINNIFTY": 65, "MIDCPNIFTY": 140, "SENSEX": 20, "BANKEX": 30,
                # MCX: rupees gained per Rs 1 move in the option premium for one lot (GOLD: 1 kg lot, premium per 10 g = 100)
                "CRUDEOIL": 100, "CRUDEOILM": 10, "NATURALGAS": 1250, "NATGASMINI": 250, "GOLD": 100, "GOLDM": 10,
                "SILVER": 30, "SILVERM": 5, "COPPER": 2500, "ZINC": 5000}


def lot_size(under):
    for kv in str(S.lot_sizes).split(","):
        k, _, v = kv.partition(":")
        if k.strip().upper() == under.upper():
            try:
                return max(1, int(v))
            except ValueError:
                pass
    return DEFAULT_LOTS.get(under.upper(), 1)


def hhmm_now():
    return datetime.now(m.IST).strftime("%H:%M")


def norm(s):
    try:
        h, mi = str(s).strip().split(":")
        h, mi = int(h), int(mi)
        return f"{h:02d}:{mi:02d}" if 0 <= h < 24 and 0 <= mi < 60 else ""
    except ValueError:
        return ""


def time_ok(exch="NSE"):
    """Trading window + square-off cut-off (wall-clock IST; not applied to demo data). MCX has its own hours."""
    if S.source == "demo":
        return True
    mcx = exch == "MCX"
    n = hhmm_now()
    ws, we, sq = (norm(S.mcx_win_start), norm(S.mcx_win_end), norm(S.mcx_squareoff)) if mcx \
        else (norm(S.win_start), norm(S.win_end), norm(S.squareoff))
    return not ((ws and n < ws) or (we and n >= we) or (sq and n >= sq))


def order_cost(price, qty):
    return float(S.charges) + float(S.brokerage_pct) / 100 * price * qty


def apply_pnl(a):
    P["realized"] = round(P["realized"] + a, 2)
    P["day"]["realized"] = round(P["day"]["realized"] + a, 2)


def roll_day(now):
    ds = now.strftime("%Y-%m-%d")
    if P["day"].get("date") != ds:
        P["day"] = {"date": ds, "realized": 0.0, "peak": 0.0, "blocked": False, "trail_on": False, "opened": 0, "signals": 0}


def tg_notify(name, *a, **kw):
    """Send in a background thread so Telegram never slows down or blocks trading."""
    if tn is None or not S.tg_on or S.source == "demo":
        return
    def send():
        try:
            getattr(tn, name)(*a, **kw)
        except Exception as e:
            app_logs.logger.error("Paper Telegram notification failed: %s", type(e).__name__)
            raise
    threading.Thread(target=send, daemon=True).start()


def mcx_close_hhmm(d):
    """MCX evening close (IST) on date d: 23:30 while US daylight saving is on, else 23:55."""
    def nth_sun(y, mo, n):
        f = date(y, mo, 1)
        return f + timedelta(days=(6 - f.weekday()) % 7 + 7 * (n - 1))
    start, end = nth_sun(d.year, 3, 2) + timedelta(days=1), nth_sun(d.year, 11, 1)    # Mon after 2nd Sun of March .. 1st Sun of Nov
    return "23:30" if start <= d <= end else "23:55"


def mcx_summary_hhmm(d):
    """When the MCX summary goes out: a few minutes after the close, still the same day."""
    return "23:33" if mcx_close_hhmm(d) == "23:30" else "23:58"


def send_daily_summary(mcx_only=False):
    """Telegram summary of today's closed trades that have not been reported yet.
    15:45 sends everything so far (NSE + MCX morning session); after the MCX close only the MCX trades still unreported."""
    if tn is None or not S.tg_on or S.source == "demo":
        return
    ds = datetime.now(m.IST).strftime("%Y-%m-%d")
    new = [t for t in P["trades"] if str(t.get("exit_time", "")).startswith(ds) and not t.get("tg_sum")
           and (not mcx_only or t.get("mkt") == "MCX")]
    if not new:
        return
    kw = {}
    try:
        if mcx_only and "title" in inspect.signature(tn.notify_daily_summary).parameters:
            kw["title"] = "MCX evening session summary"
    except (TypeError, ValueError, AttributeError):
        pass
    tg_notify("notify_daily_summary", trades=[{"symbol": t["opt"], "qty": t["qty"], "pnl": t["pnl"]} for t in new], **kw)
    for t in new:
        t["tg_sum"] = True
    paper_save()


def summary_scheduler():
    """Runs all day in its own thread. Weekdays: summary at/after 15:45 IST, and an MCX summary after the MCX close."""
    sent = sent_mcx = None
    while True:
        now = datetime.now(m.IST); hm = now.strftime("%H:%M"); today = now.date()
        if now.weekday() < 5:
            if hm >= "15:45" and sent != today:
                sent = today
                with lock:
                    send_daily_summary()
            if S.mcx_summary_on and hm >= mcx_summary_hhmm(today) and sent_mcx != today:
                sent_mcx = today
                with lock:
                    send_daily_summary(mcx_only=True)
        time.sleep(20)


def close_pos(key, why, tm):
    pos = P["pos"].pop(key)
    sd = pos.get("side", 1)                    # +1 long (options are always long premium), -1 short future
    lim = pos.pop("limit_px", None)
    if why in ("Target", "Trail") and lim:     # Target and Trailing stop exit as LIMIT orders: fill at the limit price, no slippage
        ex = round(max(0.05, lim), 2)
    else:                                      # everything else is a market order: last price, slippage against us
        ex = round(max(0.05, pos["prem"]) * (1 - sd * float(S.slip_pct) / 100), 2)
    ch = order_cost(ex, pos["qty"]); gross = (ex - pos["entry"]) * pos["qty"] * sd
    apply_pnl(gross - ch)                       # entry cost was taken when opened
    P["trades"].append({**pos, "exit": ex, "exit_time": tm, "reason": why,
                        "pnl": round(gross - pos.get("cost_in", 0) - ch, 2)})
    P["trades"] = P["trades"][-500:]
    t = P["trades"][-1]
    db_save_trade(t)
    tg_notify("notify_position_closed", t["opt"], t["entry"], t["exit"], t["qty"], t["reason"], pnl=t["pnl"])


def close_all(why):
    tm = datetime.now(m.IST).strftime("%Y-%m-%d %H:%M:%S")
    for k in list(P["pos"]):
        close_pos(k, why, tm)


def exit_reason(pos, it=None):
    """SL / target / trailing logic on the option premium or, for MCX futures, the futures price.
    A short future is handled by working in "favourable price" space (side = -1 flips the sign), so it trails like a long."""
    sd, fut = pos.get("side", 1), pos.get("inst") == "FUT"
    prem, e = sd * pos["prem"], sd * pos["entry"]
    pos["high"] = max(pos["high"], prem)
    up = lambda v: v if pos["stop"] is None else max(pos["stop"], v)
    if fut:                                   # futures: always % of the entry price
        k = lambda v: pos["entry"] * float(v) / 100
        dflt = {"sl": S.mcx_fut_sl, "tgt": S.mcx_fut_tgt, "trail": S.mcx_fut_trail, "trail_tgt": S.mcx_fut_trail_tgt}
    else:                                     # options: points or % of entry premium, as chosen in Settings
        k = (lambda v: float(v)) if S.sltg_mode == "pts" else (lambda v: e * float(v) / 100)
        dflt = {"sl": S.sl_pts, "tgt": S.tgt_pts, "trail": S.trail_pts, "trail_tgt": S.trail_after_tgt}
    g = lambda n: dflt[n] if getattr(it, n, None) is None else getattr(it, n)     # per-symbol override
    tr, ta, tg, sl = k(g("trail")), k(g("trail_tgt")), k(g("tgt")), k(g("sl"))
    pos["limit_px"] = None
    if tr > 0 and pos["high"] - e >= tr:
        pos["stop"] = up(pos["high"] - tr)
    if tg > 0 and prem - e >= tg:
        if ta <= 0:
            pos["limit_px"] = sd * (e + tg)   # limit order at the target price
            return "Target"
        pos["tgt_hit"] = True
    if pos["tgt_hit"] and ta > 0:
        pos["stop"] = up(pos["high"] - ta)
    if pos["stop"] is not None and prem <= pos["stop"]:
        pos["limit_px"] = sd * pos["stop"]    # limit order at the trailing-stop price
        return "Trail"
    if sl > 0 and prem <= e - sl:
        return "SL"
    return None


def age_ok(ts, tf):
    if S.source == "demo" or float(S.max_age) <= 0:
        return True
    t0 = pd.Timestamp(ts)
    t0 = t0.tz_localize(m.IST) if t0.tzinfo is None else t0.tz_convert(m.IST)
    mins = {"m": 1, "h": 60, "d": 1440}[tf[-1]] * int(tf[:-1])
    return (datetime.now(m.IST) - (t0 + pd.Timedelta(minutes=mins))).total_seconds() <= float(S.max_age)


def real_contract(under, target, dirn, exch=""):
    """Real option (contract, live premium, reason-if-none) from Angel One; None -> modelled estimate."""
    if S.source != "angel" or client is None:
        return None, None, "demo data - no real option prices"
    if not getattr(S, "real_premium", True):
        return None, None, "real premium turned off"
    try:
        ct = client.find_option(under, target, "CE" if dirn > 0 else "PE", 0 if S.expiry_mode == "Nearest" else 1, exch)
        if not ct:
            return None, None, f"no {under} option found near {target:.0f} ({S.expiry_mode} expiry)"
        return ct, client.ltp(ct["exch"], ct["symbol"], ct["token"]), ""
    except Exception as e:
        return None, None, f"option price failed: {str(e)[:80]}"


def real_future(under):
    """Real MCX futures contract (contract, live price, reason-if-none); None -> modelled from the underlying."""
    if S.source != "angel" or client is None:
        return None, None, "demo data - no real futures prices"
    if not getattr(S, "real_premium", True):
        return None, None, "real prices turned off"
    try:
        ct = client.find_future(under, 0 if S.mcx_fut_contract == "Nearest" else 1)
        if not ct:
            return None, None, f"no {under} futures contract found"
        return ct, client.ltp(ct["exch"], ct["symbol"], ct["token"]), ""
    except Exception as e:
        return None, None, f"futures price failed: {str(e)[:80]}"


def unit_qty(it, under, ct):
    """Quantity per lot. MCX uses the rupee value of a Rs 1 premium move (see DEFAULT_LOTS), not the contract unit."""
    if it.exchange == "MCX":
        return lot_size(under)
    return (ct and ct["lot"]) or lot_size(under)


def mark_prem(pos, spot):
    if pos.get("src") == "live":
        if FEED:
            FEED.watch(pos["ex"], pos["tok"])
        lt = FEED.price(pos["ex"], pos["tok"]) if FEED else None
        if lt is None and client and time.time() - pos.get("mt", 0) > 10:
            pos["mt"] = time.time()
            try:
                lt = client.ltp(pos["ex"], pos["opt"], pos["tok"])
            except Exception:
                lt = None
        return round(lt, 2) if lt else pos["prem"]
    if pos.get("inst") == "FUT":               # modelled future: moves one for one with the underlying
        return round(spot, 2)
    return round(max(0.05, pos["prem0"] + pos["dir"] * (spot - pos["spot0"]) * float(S.opt_delta)), 2)


def ind_status(d, s):
    """Status chips per indicator on the evaluated candle: [ON | OFF | SHIFTED | WAIT, direction +1/-1/0].
    SHIFTED = direction changed versus the candle before."""
    ev = -2 if s.send_on == "closed" else -1
    if len(d) < abs(ev) + 1:
        return None
    a, b = d.iloc[ev], d.iloc[ev - 1]
    sg = lambda v: 0 if pd.isna(v) else (1 if v > 0 else -1 if v < 0 else 0)
    cpr = lambda r: 1 if (r.close > r.cpr_top and r.close > r.r1) else -1 if (r.s1 < r.close < r.cpr_bot) else 0
    macd = s.strategy == "macd"
    spec = {"bb": (not macd or s.bb_on, "BB Mid is only a filter while MACD momentum is on: switch on 'BB Mid Band filter'", lambda r: sg(r.close - r.bb_mid)),
            "rsi": (s.use_rsi, "RSI filter switch is off", lambda r: 0 if pd.isna(r.rsi) else (1 if r.rsi >= 50 else -1)),
            "macd": (macd, "MACD momentum switch is off - the BB Mid Band strategy is active", lambda r: sg(r["hist"])),
            "st": (s.st_on, "Supertrend switch is off", lambda r: int(r.st_dir)),
            "cpr": (macd and s.cpr_on, "CPR filter is off" if not s.cpr_on else "CPR / R1 / S1 only applies while MACD momentum is on", cpr)}
    out = {}
    for k, (on, why, f) in spec.items():
        da, db = f(a), f(b)
        neutral = "price is inside the CPR / R1 / S1 zone: no bullish or bearish direction" if (k == "cpr" and da == 0) else ""
        out[k] = ["OFF", 0, why] if not on else ["SHIFTED", da, neutral] if (da != db and db != 0) else ["ON", da, neutral]
    sig = d[d.buy | d.sell]
    out["sig"] = ["WAIT", 0, "no signal yet"] if not len(sig) else ["SHIFTED" if sig.index[-1] == d.index[ev] else "ON", 1 if sig.iloc[-1].buy else -1, ""]
    return out


def paper_tick(it, tf, under, step, d, s):
    last = d.iloc[-1]; spot = float(last.close); key = f"{it.symbol}|{tf}"
    now = datetime.now(m.IST); tm = now.strftime("%Y-%m-%d %H:%M:%S")
    with lock:
        roll_day(now)
        pos = P["pos"].get(key)
        if pos:
            pos["spot"] = spot
            pos["prem"] = mark_prem(pos, spot)
            why = exit_reason(pos, it)
            if why:
                close_pos(key, why, tm)
            elif "x_long" in d.columns:
                pj = -2 if S.send_on == "closed" else -1
                if len(d) >= abs(pj):
                    xr = d.iloc[pj]; tag = (pos["entry_time"], str(d.index[pj]))
                    if (xr.x_long if pos["dir"] > 0 else xr.x_short) and _xdone.get(key) != tag:
                        _xdone[key] = tag
                        close_pos(key, xr.x_why_l if pos["dir"] > 0 else xr.x_why_s, tm)
        pi = -2 if S.send_on == "closed" else -1
        if len(d) >= abs(pi) and (d.iloc[pi].buy or d.iloc[pi].sell):
            x = d.iloc[pi]; sk = (it.symbol, tf); sig = (bool(x.buy), str(d.index[pi]))
            if _ptrade.get(sk) != sig:
                _ptrade[sk] = sig
                if age_ok(d.index[pi], tf) and not P["day"]["blocked"] and time_ok(it.exchange) \
                        and (it.exchange != "MCX" or S.mcx_on):
                    dirn = 1 if x.buy else -1
                    pos = P["pos"].get(key)
                    if not (pos and pos["dir"] == dirn):
                        if pos:
                            close_pos(key, "Signal flip", tm)
                        mt = int(S.max_trades)
                        if (S.direction == "ce" and dirn < 0) or (S.direction == "pe" and dirn > 0) \
                                or (mt > 0 and P["day"].get("opened", 0) >= mt):
                            paper_save(); return
                        spot0 = spot if S.strike_src == "live" else float(x.close)
                        strike = int(np.floor(spot0 / step + 0.5) * step)
                        prem0 = max(1.0, spot0 * float(S.prem_pct) / 100)
                        fut = it.exchange == "MCX" and S.mcx_mode == "futures"
                        if fut:                          # long on a buy signal, short on a sell signal
                            ct, lp, why = real_future(under)
                            prem0 = lp if ct else spot0
                        else:
                            ct, lp, why = real_contract(under, spot0, dirn, it.exchange)
                            if ct:
                                prem0 = lp
                        sd = dirn if fut else 1
                        P["pos"][key] = {
                            "symbol": it.symbol, "tf": tf, "dir": dirn, "spot0": spot0, "spot": spot,
                            "prem0": prem0, "prem": round(prem0, 2), "entry": round(prem0 * (1 + sd * float(S.slip_pct) / 100), 2),
                            "high": round(sd * prem0, 2), "stop": None, "side": sd, "inst": "FUT" if fut else "OPT", "tgt_hit": False, "entry_time": tm,
                            "qty": (getattr(it, "lots", 0) or int(S.lots)) * unit_qty(it, under, ct), "mkt": it.exchange,
                            "src": "live" if ct else "model", "why": "" if ct else why, "ex": ct["exch"] if ct else "", "tok": ct["token"] if ct else "",
                            "opt": ct["symbol"] if ct else (f"{under} FUT" if fut else f"{under}{it.exp_tag}{strike}{'CE' if dirn > 0 else 'PE'}")}
                        if ct and FEED:
                            FEED.watch(ct["exch"], ct["token"])
                        cin = order_cost(P["pos"][key]["entry"], P["pos"][key]["qty"])
                        P["pos"][key]["cost_in"] = round(cin, 2)
                        apply_pnl(-cin); P["day"]["opened"] = P["day"].get("opened", 0) + 1
                        np_ = P["pos"][key]
                        app_logs.logger.info("Paper order placed: symbol=%r timeframe=%s action=%s",
                                             it.symbol, tf, "BUY" if dirn > 0 else "SELL")
                        tg_notify("notify_order_placed", np_["opt"], "BUY" if np_.get("side", 1) > 0 else "SELL", np_["entry"], np_["qty"])
        paper_save()


def paper_day_check():
    d = P["day"]
    if S.source != "demo" and P["pos"]:                       # each market squares off at its own time
        n, tm = hhmm_now(), datetime.now(m.IST).strftime("%Y-%m-%d %H:%M:%S")
        for k, p in list(P["pos"].items()):
            sq = norm(S.mcx_squareoff if p.get("mkt") == "MCX" else S.squareoff)
            if sq and n >= sq:
                close_pos(k, "Square-off", tm)
    if d["blocked"] or not d.get("date"):
        return
    pnl = d["realized"] + sum((p["prem"] - p["entry"]) * p["qty"] * p.get("side", 1) for p in P["pos"].values())
    if float(S.day_sl) > 0 and pnl <= -float(S.day_sl):
        close_all("Day SL"); d["blocked"] = True
    elif float(S.day_target) > 0 and pnl >= float(S.day_target):
        if float(S.day_trail) > 0:
            d["trail_on"] = True
        else:
            close_all("Day target"); d["blocked"] = True
    if d["trail_on"] and not d["blocked"]:
        d["peak"] = max(d["peak"], pnl)
        if pnl <= d["peak"] - float(S.day_trail):
            close_all("Day trail"); d["blocked"] = True
    paper_save()


def paper_summary():
    pos, unreal = [], 0.0
    for p in P["pos"].values():
        sd = p.get("side", 1); u = round((p["prem"] - p["entry"]) * p["qty"] * sd, 2); unreal += u
        pos.append({**p, "pnl": u, "stop": None if p.get("stop") is None else round(sd * p["stop"], 2)})
    tr = P["trades"]; w = sum(1 for x in tr if x["pnl"] > 0); d = P["day"]
    return {"capital": S.capital, "realized": round(P["realized"], 2), "unreal": round(unreal, 2),
            "equity": round(S.capital + P["realized"] + unreal, 2), "day": round(d["realized"] + unreal, 2),
            "blocked": d["blocked"], "trail_on": d["trail_on"], "n": len(tr),
            "signals": d.get("signals", 0), "opened": d.get("opened", 0),
            "mtm": round(P["realized"] + unreal, 2),
            "win": round(100 * w / len(tr), 1) if tr else 0, "pos": pos, "trades": tr[-50:][::-1]}


def save():
    d = {"settings": {k: getattr(S, k) for k in UI_KEYS},
         "watchlist": [{**vars(w)} for w in S.watchlist]}
    STATE.write_text(json.dumps(d, indent=1), encoding="utf-8")


# ---------------- data ----------------
_demo = {}
_fcache = {}
_mcx_steps = {}
_cycle_errors = {}


def demo_df(sym, tf):
    k = (sym, tf)
    if k not in _demo or _demo[k]["cur"] >= 300:
        rng = np.random.default_rng(zlib.crc32(repr(k).encode()))
        base = {"NIFTY": 24500, "BANKNIFTY": 52000, "FINNIFTY": 23500, "CRUDEOIL": 5800, "CRUDEOILM": 5800, "NATURALGAS": 300,
                "GOLD": 140000, "GOLDM": 140000, "SILVER": 180000, "SILVERM": 180000, "COPPER": 1100, "ZINC": 300}.get(sym.upper(), 1500)
        c = base + np.cumsum(rng.normal(0, base * 0.0007, 300))
        idx = pd.date_range("2026-11-24 09:15", periods=300, freq="5min")
        _demo[k] = {"cur": 60, "df": pd.DataFrame(
            {"open": c, "high": c * 1.0004, "low": c * 0.9996, "close": c}, index=idx)}
    e = _demo[k]; e["cur"] += 1
    return e["df"].iloc[:e["cur"]]


def fetch(it, tf):
    if S.source == "angel" and FEED:
        if FEED.ready(it.symbol, tf):
            return FEED.df(it.symbol, tf)
        raise RuntimeError("waiting for live feed: " + FEED.errors.get((it.symbol, tf), "loading history"))
    if S.source == "angel":
        k, now = (it.symbol, tf), time.time(); c = _fcache.get(k)
        if c and now - c[0] < max(10.0, float(S.poll_seconds)):      # do not hammer SmartAPI
            return c[1]
        try:
            ex, tok = client.resolve(it); df = client.candles(ex, tok, tf)
            _fcache[k] = (now, df); return df
        except Exception:
            if c and now - c[0] < 180:                                # keep showing recent data
                return c[1]
            raise
    if S.source == "yfinance":
        return m.load_yf(it, tf)
    return demo_df(it.symbol, tf)


def cycle():
    with lock:
        s = copy.copy(S); items = [w for w in S.watchlist if w.enabled]
    if s.source == "demo":
        s.tg_on = s.paper_on = False
    for it in items:
        tf = it.timeframe or s.timeframe
        try:
            under, step = m.resolve_underlying(it)
            if it.exchange == "MCX" and not it.strike_step and client:     # real strike step from the scrip master
                if under not in _mcx_steps:
                    got = client.mcx_step(under)
                    if got:
                        _mcx_steps[under] = got
                step = _mcx_steps.get(under, step)
            d = m.compute_signals(fetch(it, tf), s, step)
            if (it.symbol, tf) in _cycle_errors:
                _cycle_errors.pop((it.symbol, tf))
                app_logs.logger.info("Signal processing recovered: symbol=%r timeframe=%s", it.symbol, tf)
            last = d.iloc[-1]; r = last["rsi"]
            if s.paper_enabled:
                paper_tick(it, tf, under, step, d, s)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                m.process_latest(d, s, it, tf, under)
            for ln in buf.getvalue().splitlines():
                if ln.startswith("[ALERT]"):
                    alerts.appendleft({"time": datetime.now(m.IST).strftime("%H:%M:%S"),
                                       "side": "BUY" if "BUY" in ln[:14] else "SELL", "text": ln[8:]})
                    with lock:
                        roll_day(datetime.now(m.IST)); P["day"]["signals"] = P["day"].get("signals", 0) + 1
            sg = d[d.buy | d.sell]
            ls = "-"
            if len(sg):
                x = sg.iloc[-1]; o = "CE" if x.buy else "PE"
                ls = f"{'BUY' if x.buy else 'SELL'} {under}{it.exp_tag}{int(x.atm_strike)}{o} @ {x.close:.2f} ({sg.index[-1]:%H:%M})"
            hb, hv = "-", last["hist"]
            if len(d) > 1 and not pd.isna(hv) and not pd.isna(d["hist"].iloc[-2]):
                hp = d["hist"].iloc[-2]
                hb = "cross" if hv * hp <= 0 and hv != hp else "dark" if abs(hv) > abs(hp) else "light" if abs(hv) < abs(hp) else "flat"
            zone = "-" if pd.isna(r) else "BUY zone" if r >= 50 else "SELL zone"
            rows[it.symbol] = {"symbol": it.symbol, "tf": tf, "close": round(last.close, 2),
                               "mid": round(last.bb_mid, 2) if not pd.isna(last.bb_mid) else None,
                               "bb": "ABOVE" if last.close > last.bb_mid else "BELOW",
                               "rsi": None if pd.isna(r) else round(r, 1), "zone": zone,
                               "atm": int(last.atm_strike), "last": ls, "err": "",
                               "st": ("UP" if last.st_dir > 0 else "DOWN") if s.st_on else "OFF",
                               "hist": None if pd.isna(hv) else round(float(hv), 2), "hbar": hb,
                               "ind": ind_status(d, s)}
        except Exception as e:
            rows[it.symbol] = {"symbol": it.symbol, "tf": tf, "err": str(e)[:120]}
            error = type(e).__name__
            if _cycle_errors.get((it.symbol, tf)) != error:
                _cycle_errors[(it.symbol, tf)] = error
                app_logs.logger.warning("Signal processing failed: symbol=%r timeframe=%s error=%s", it.symbol, tf, error)
    if s.tg_on:
        tg_square_off(s)
    if S.paper_enabled:
        with lock:
            paper_day_check()
    status["updated"] = datetime.now(m.IST).strftime("%H:%M:%S")


def tg_square_off(s):
    """Telegram EXIT for signals still open at their market's square-off time (or left over from an
    earlier day), so nothing is carried overnight. A blank square-off time disables this for that market."""
    now = datetime.now(m.IST)
    today, n = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")

    def due(exch, sig_time):
        sq = norm(s.mcx_squareoff if exch == "MCX" else s.squareoff)
        return bool(sq) and (sig_time[:10] < today or n >= sq)

    try:
        m.square_off_signals(s, due, now.strftime(m.TIME_FMT))
    except Exception as e:
        app_logs.logger.warning("Telegram square-off exits failed: %s", type(e).__name__)


def any_market_open():
    with lock:
        ex = {w.exchange for w in S.watchlist if w.enabled} or {"NSE"}
    return any(m.market_open(e) for e in ex)


async def engine_async():
    """Event loop: login once, seed history over REST, then react to WebSocket ticks."""
    global client, FEED
    if S.source == "angel":
        try:
            client = m.AngelClient(S.angel); await asyncio.to_thread(client.login)
            if af and getattr(S, "feed", "websocket") == "websocket":
                FEED = af.LiveFeed(client, asyncio.get_running_loop()); await FEED.start()
        except Exception as e:
            status["warn"] = f"{e} - showing DEMO data"; S.source = "demo"
            print("[angel] " + status["warn"])
            app_logs.logger.error("Angel startup failed; switched to demo: %s", type(e).__name__)
    while True:
        poll = max(0.2, float(S.poll_seconds))
        if FEED:
            with lock:
                pairs = [(w, w.timeframe or S.timeframe) for w in S.watchlist if w.enabled]
            await FEED.ensure(pairs)
        if S.source != "angel" or any_market_open():
            status["msg"] = "running" + ((" - websocket live" if FEED.connected else " - websocket connecting") if FEED else "")
            await asyncio.to_thread(cycle)
        else:
            status["msg"] = "market closed"
        await asyncio.sleep(poll)          # refresh interval (live candles are already up to date from the WebSocket)


def engine():
    try:
        asyncio.run(engine_async())
    except Exception as e:
        app_logs.logger.error("Background engine stopped: %s", type(e).__name__)
        raise


# ---------------- web ----------------
app = Flask(__name__)


AUTH = auth.Auth(DATA_DIR / "auth.json", IS_AZURE)
app.secret_key = auth.secret_key(DATA_DIR)
app.config.update(SESSION_COOKIE_NAME="prosper_session", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=IS_AZURE,
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=auth.SESSION_HOURS))
PUBLIC_PATHS = {"/login", "/forgot", "/reset", "/favicon.ico"}
ACCOUNT_PATHS = {"/account", "/logout"}


def same_origin():
    origin = request.headers.get("Origin")
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        return False
    if origin:
        o = urlsplit(origin)
        return o.scheme in (("https",) if IS_AZURE else ("http", "https")) and o.netloc.lower() == request.host.lower()
    return True


def _deny(status, text):
    if request.path.startswith("/api/v1/"):
        return _problem(status, text)
    if request.path.startswith("/api/"):
        return jsonify(error=text), status
    return Response(text, status, mimetype="text/plain")


@app.before_request
def require_login():
    """Every page, API and asset needs a signed-in session, except the login / reset pages."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and not same_origin():
        return _deny(403, "Cross-origin request rejected")
    if request.path in PUBLIC_PATHS:
        return None
    user = AUTH.valid(session.get("auth"))
    if user is None:
        session.pop("auth", None)
        if request.path.startswith("/api/"):
            return _deny(401, "Login required")
        return redirect("/login?" + urlencode({"next": request.full_path.rstrip("?")}))
    g.user = user
    if user.get("must_change") and request.path not in ACCOUNT_PATHS:
        if request.path.startswith("/api/"):
            return _deny(403, "Password change required")
        return redirect("/account")
    return None


def _start_session(data):
    session.clear()
    session["auth"] = data
    session.permanent = True


def _safe_next(target):
    target = target or "/"
    return target if target.startswith("/") and not target.startswith(("//", "/\\")) else "/"


def auth_page(title, body, msg="", ok=False):
    note = f'<p class="note {"ok" if ok else "bad"}" role=alert>{escape(msg)}</p>' if msg else ""
    page = (AUTHHTML.replace("__CSS__", CSS).replace("__TITLE__", escape(title))
            .replace("__MSG__", note).replace("__BODY__", body))
    r = Response(page, mimetype="text/html")
    r.headers["Cache-Control"] = "no-store"
    return r


def _pw_fields(current=False):
    cur = ('<label>Current password<input type=password name=current autocomplete=current-password required></label>'
           if current else "")
    return (cur + f'<label>New password<input type=password name=password autocomplete=new-password '
            f'minlength={auth.MIN_PASSWORD_LENGTH} required></label>'
            '<label>Confirm new password<input type=password name=confirm autocomplete=new-password required></label>')


@app.route("/login", methods=["GET", "POST"])
def login_page():
    nxt = _safe_next(request.values.get("next"))
    form = ('<form method=post><input type=hidden name=next value="' + escape(nxt) + '">'
            '<label>Username<input name=username autocomplete=username required autofocus></label>'
            '<label>Password<input type=password name=password autocomplete=current-password required></label>'
            '<button type=submit>Sign in</button></form><p><a href="/forgot">Forgot password?</a></p>')
    if request.method == "GET":
        if AUTH.valid(session.get("auth")):
            return redirect(nxt)
        return auth_page("Sign in", form)
    who = request.remote_addr or "?"
    wait = AUTH.locked(who)
    if wait:
        return auth_page("Sign in", form, f"Too many failed attempts. Try again in {wait} seconds."), 429
    data = AUTH.login(request.form.get("username", ""), request.form.get("password", ""), who)
    if data is None:
        return auth_page("Sign in", form, "Wrong username or password."), 401
    _start_session(data)
    return redirect("/account" if AUTH.user().get("must_change") else nxt)


@app.post("/logout")
def logout():
    app_logs.logger.info("User %r signed out", g.user["username"])
    session.clear()
    return redirect("/login")


@app.route("/account", methods=["GET", "POST"])
def account_page():
    first = bool(g.user.get("must_change"))
    hint = ("You are using the default password. Choose a new one to continue." if first else "")
    form = ('<form method=post>' + _pw_fields(current=True) + '<button type=submit>Change password</button></form>'
            + ("" if first else '<p><a href="/">Back to dashboard</a></p>'))
    if request.method == "GET":
        return auth_page("Change password", form, hint, ok=True)
    who = request.remote_addr or "?"
    if AUTH.locked(who) or not AUTH.check_password(request.form.get("current", "")):
        AUTH.login(g.user["username"], request.form.get("current", ""), who)   # counts the failure
        return auth_page("Change password", form, "Current password is wrong."), 400
    pw = request.form.get("password", "")
    problem = AUTH.password_problem(pw, request.form.get("confirm", ""))
    if problem:
        return auth_page("Change password", form, problem), 400
    _start_session(AUTH.set_password(pw))
    return redirect("/")


@app.route("/forgot", methods=["GET", "POST"])
def forgot_page():
    form = ('<p>A 6-digit reset code will be sent to the Telegram chat of the dashboard bot.</p>'
            '<form method=post><label>Username<input name=username autocomplete=username required autofocus></label>'
            '<button type=submit>Send code to Telegram</button></form><p><a href="/login">Back to sign in</a></p>')
    if request.method == "GET":
        return auth_page("Reset password", form)
    problem = AUTH.request_reset(request.form.get("username", ""), lambda text: m.send_telegram(S, text))
    if problem:
        return auth_page("Reset password", form, problem), 400
    return redirect("/reset?sent=1")


@app.route("/reset", methods=["GET", "POST"])
def reset_page():
    form = ('<form method=post><label>Code from Telegram<input name=code inputmode=numeric autocomplete=one-time-code '
            'pattern="[0-9]{6}" maxlength=6 required autofocus></label>' + _pw_fields()
            + '<button type=submit>Set new password</button></form>'
            '<p><a href="/forgot">Send a new code</a> · <a href="/login">Back to sign in</a></p>')
    if request.method == "GET":
        sent = "If the username is correct, a code was sent to Telegram. It is valid for 10 minutes."
        return auth_page("Reset password", form, sent if request.args.get("sent") else "", ok=True)
    pw = request.form.get("password", "")
    problem = AUTH.password_problem(pw, request.form.get("confirm", ""))
    if problem:
        return auth_page("Reset password", form, problem), 400
    if not AUTH.reset_with_code(request.form.get("code", "")):
        return auth_page("Reset password", form, "The code is wrong or has expired. Request a new code."), 400
    _start_session(AUTH.set_password(pw))
    return redirect("/")


@app.after_request
def add_login_helpers(r):
    """Pages that lose their session (expired, signed out elsewhere, password changed) go back to the login page."""
    if r.mimetype == "text/html" and not r.direct_passthrough and request.path not in PUBLIC_PATHS | ACCOUNT_PATHS \
            and not request.path.startswith("/app") and r.status_code == 200:
        r.set_data(r.get_data(as_text=True).replace("<meta charset=utf-8>", "<meta charset=utf-8>" + AUTH_FETCH_JS, 1))
        r.headers["Cache-Control"] = "no-store"
    return r


@app.errorhandler(Exception)
def on_error(e):
    """Always answer in JSON so the page can show the real error instead of an HTML error page."""
    import traceback
    traceback.print_exc()
    app_logs.logger.error("Dashboard request failed: %s", type(e).__name__)
    if request.path.startswith("/api/v1/"):
        return _problem(500, "Internal server error", type(e).__name__)
    return jsonify(error=f"{type(e).__name__}: {e}"), 500


def settings_dict():
    return {k: getattr(S, k, None) for k in UI_KEYS}


def watch_entry(w):
    return {**vars(w), "row": rows.get(w.symbol)}


def build_state():
    with lock:
        return dict(settings=settings_dict(), source=S.source,
                    status=status, alerts=list(alerts), paper=paper_summary(),
                    watch=[watch_entry(w) for w in S.watchlist])


@app.get("/api/state")                     # kept as a fallback for when the WebSocket is not available
def api_state():
    return jsonify(build_state())


@app.get("/api/logs")
def api_logs():
    if LOGS is None:
        return jsonify(error="Application logging is not initialized"), 503
    today = datetime.now(m.IST).date()
    existing = LOGS.days()
    days = sorted(set(existing) | {
        (today - timedelta(days=offset)).isoformat() for offset in range(app_logs.RETENTION_DAYS)
    }, reverse=True)
    selected = request.args.get("date") or today.isoformat()
    if selected not in days:
        return jsonify(error="Log date not found"), 404
    if selected not in existing:
        return jsonify(days=days, date=selected, text="", truncated=False)
    try:
        text, truncated = LOGS.read(selected)
    except FileNotFoundError:
        return jsonify(days=days, date=selected, text="", truncated=False)
    return jsonify(days=days, date=selected, text=text, truncated=truncated)


@app.post("/api/logs/delete")
def api_delete_logs():
    if LOGS is None:
        return jsonify(error="Application logging is not initialized"), 503
    origin = request.headers.get("Origin")
    if not request.is_json or request.headers.get("Sec-Fetch-Site") == "cross-site" or (
        origin and (urlsplit(origin).scheme not in ("http", "https")
                    or urlsplit(origin).netloc.lower() != request.host.lower())
    ):
        return jsonify(error="Cross-origin or invalid request rejected"), 403
    return jsonify(deleted=LOGS.delete())


# ---------------- WebSocket push (async) ----------------
WS_PORT = 8051
WS_CLIENTS = set()


def _js(o):
    """JSON fallback for numpy / pandas values."""
    if hasattr(o, "item"):
        return o.item()
    return str(o)


def ws_session(ws):
    """The signed Flask session sent with the WebSocket handshake (cookies are shared across ports)."""
    req = getattr(ws, "request", None)
    headers = getattr(req, "headers", None) or getattr(ws, "request_headers", None) or {}
    try:
        cookie = SimpleCookie(headers.get("Cookie", "")).get(app.config["SESSION_COOKIE_NAME"])
        if cookie is None:
            return None
        data = app.session_interface.get_signing_serializer(app).loads(
            cookie.value, max_age=int(app.permanent_session_lifetime.total_seconds()))
    except Exception:                      # malformed cookie, bad signature or expired
        return None
    sess = data.get("auth") if isinstance(data, dict) else None
    user = AUTH.valid(sess)
    return sess if user and not user.get("must_change") else None


async def ws_handler(ws):
    """One connection per open page: send the full state at once, then keep it open for pushes."""
    ws.prosper_auth = ws_session(ws)
    if ws.prosper_auth is None:
        await ws.close(4401, "login required")
        return
    WS_CLIENTS.add(ws)
    try:
        await ws.send(json.dumps(await asyncio.to_thread(build_state), default=_js))
        async for _ in ws:                 # the page sends nothing; this just waits until it disconnects
            pass
    finally:
        WS_CLIENTS.discard(ws)


async def ws_broadcaster():
    """Check the state twice a second and push it to every open page ONLY when something changed."""
    last = None
    while True:
        try:
            for ws in [w for w in WS_CLIENTS if not AUTH.valid(w.prosper_auth)]:   # expired or password changed
                WS_CLIENTS.discard(ws)
                await ws.close(4401, "login required")
        except Exception as e:
            print("[ws] session check error:", e)
        if WS_CLIENTS:
            try:
                msg = json.dumps(await asyncio.to_thread(build_state), default=_js)
                if msg != last:
                    last = msg
                    websockets.broadcast(WS_CLIENTS, msg)
            except Exception as e:
                print("[ws] push error:", e)
        else:
            last = None                    # a page that connects later always gets a full state
        await asyncio.sleep(0.5)


async def ws_main():
    async with websockets.serve(ws_handler, "127.0.0.1", WS_PORT,
                                origins=["http://127.0.0.1:8050", "http://localhost:8050"]):
        await ws_broadcaster()


def run_ws():
    if websockets is None:
        print("[ws] 'websockets' is not installed (pip install websockets): pages will fall back to polling")
        return
    try:
        asyncio.run(ws_main())
    except OSError as e:
        print("[ws] could not start on port %d: %s (pages will fall back to polling)" % (WS_PORT, e))


def _cast(cur, v):
    if isinstance(cur, bool):
        return v if isinstance(v, bool) else str(v).lower() in ("true", "1", "on")
    if isinstance(cur, int):
        return int(float(v))
    if isinstance(cur, float):
        return float(v)
    return str(v)


@app.post("/api/settings")
def api_settings():
    errs = []
    with lock:
        for k, v in request.json.items():
            if k not in UI_KEYS:
                continue
            try:
                if k == "poll_seconds":
                    S.poll_seconds = max(0.2, float(v)); continue
                if k in ("squareoff", "win_start", "win_end", "mcx_squareoff", "mcx_win_start", "mcx_win_end") and str(v).strip() and not norm(v):
                    raise ValueError(k)
                setattr(S, k, _cast(getattr(S, k), v))
            except (ValueError, TypeError):
                errs.append(k)
        save()
    return "ok" if not errs else "Invalid value for: " + ", ".join(errs)


@app.get("/paper")
def paper_page():
    return Response(PAPERHTML.replace("__CSS__", CSS), mimetype="text/html")


@app.get("/positions")
def positions_page():
    return Response(POSHTML.replace("__CSS__", CSS), mimetype="text/html")


@app.get("/pnl")
def pnl_page():
    return Response(PNLHTML.replace("__CSS__", CSS), mimetype="text/html")


@app.get("/settings")
def settings_page():
    return Response(SETHTML.replace("__CSS__", CSS).replace("__TFS__", json.dumps(list(m.TF_MAP))), mimetype="text/html")


@app.post("/api/watch")
def api_watch():
    j = request.json; act = j["action"]; sym = j.get("symbol", "").strip().upper()
    msg = "ok"
    with lock:
        if act == "add":
            if not sym:
                msg = "Type a symbol first, e.g. NIFTY"
            elif any(w.symbol == sym for w in S.watchlist):
                msg = f"{sym} is already in the watchlist"
            else:
                it = m.WatchItem(sym, j.get("exchange", "NSE"), timeframe=j.get("timeframe", "")); it.enabled = True; it.lots = 0
                S.watchlist.append(it)
        for w in list(S.watchlist):
            if w.symbol == sym:
                if act == "remove": S.watchlist.remove(w); rows.pop(sym, None)
                if act == "toggle": w.enabled = not w.enabled
                if act == "risk" and j.get("field") in ("sl", "tgt", "trail", "trail_tgt"):
                    v = str(j.get("value", "")).strip()
                    try:
                        setattr(w, j["field"], None if v == "" else float(v))
                    except ValueError:
                        msg = "Enter a number, or leave blank to use the default"
                if act == "lots": w.lots = max(0, int(float(j.get("lots") or 0)))
                if act == "tf": w.timeframe = j.get("timeframe", "")
        save()
    return msg


@app.post("/api/paper")
def api_paper():
    j = request.json; act = j.get("action")
    if act == "reset":
        with lock:
            P.update(fresh()); _ptrade.clear(); paper_save()
    elif act == "squareoff":                 # manual square-off: one position (key) or all
        with lock:
            tm = datetime.now(m.IST).strftime("%Y-%m-%d %H:%M:%S"); key = j.get("key")
            if key:
                if key in P["pos"]:
                    close_pos(key, "Manual square-off", tm)
            else:
                close_all("Manual square-off")
            paper_save()
    return "ok"


@app.get("/")
def index():
    return Response(HTML.replace("__TFS__", json.dumps(list(m.TF_MAP))).replace("__VIEWS__", subviews())
                    .replace("__USER__", escape(g.user["username"])), mimetype="text/html")


FRONTEND_DIST = Path(__file__).with_name("frontend") / "dist"


@app.get("/app")
@app.get("/app/")
@app.get("/app/<path:path>")
def react_app(path=""):
    """The React UI from frontend/ (build it with `npm run build`). Paths that are not files get
    index.html so the app's own page routes (/app/positions, ...) work on reload."""
    index_file = FRONTEND_DIST / "index.html"
    if not index_file.is_file():
        return Response("The React app is not built yet. Run: cd frontend; npm ci; npm run build\n",
                        404, mimetype="text/plain")
    target = safe_join(str(FRONTEND_DIST), path) if path else None
    if target and os.path.isfile(target):
        # Vite puts a content hash in every asset name, so assets can be cached for a long time.
        return send_file(target, max_age=31536000 if path.startswith("assets/") else 0)
    if path.startswith("assets/"):
        return Response("Not found\n", 404, mimetype="text/plain")
    r = send_file(index_file, max_age=0)
    r.headers["Cache-Control"] = "no-cache"
    return r


@app.get("/api/history")                   # ?days=30 (max 100): closed trades and day P&L from trade_history.db
def api_history():
    days = max(1, min(KEEP_DAYS, request.args.get("days", KEEP_DAYS, type=int)))
    cut = (datetime.now(m.IST) - timedelta(days=days)).strftime("%Y-%m-%d")
    def go(c):
        c.row_factory = sqlite3.Row
        d = [dict(r) for r in c.execute("SELECT * FROM day_pnl WHERE date >= ? ORDER BY date DESC", (cut,))]
        t = [dict(r) for r in c.execute("SELECT * FROM trades WHERE exit_date >= ? ORDER BY exit_time DESC", (cut,))]
        return {"days": d, "trades": t}
    return jsonify(db_do(go) or {"days": [], "trades": []})


@app.get("/sound_alert.js")
def sound_alert_js():
    f = Path(__file__).with_name("sound_alert.js")
    js = f.read_text(encoding="utf-8") if f.exists() else "/* sound_alert.js not found next to dashboard.py */"
    return Response(js, mimetype="application/javascript", headers={"Cache-Control": "no-cache"})


# ---------------- JSON API v1 (contract: docs/api-contract.md, docs/openapi.yaml) ----------------
EXCHANGES = ("NSE", "BSE", "MCX")
SETTING_CHOICES = {"send_on": ("closed", "live"), "direction": ("both", "ce", "pe"), "strategy": ("bb", "macd"),
                   "sltg_mode": ("pts", "pct"), "expiry_mode": ("Nearest", "Next"), "strike_src": ("live", "signal"),
                   "mcx_mode": ("options", "futures"), "mcx_fut_contract": ("Nearest", "Next")}
SETTING_TIMES = ("squareoff", "win_start", "win_end", "mcx_squareoff", "mcx_win_start", "mcx_win_end")
SETTING_MIN_ONE = ("bb_period", "rsi_period", "macd_fast", "macd_slow", "macd_signal", "macd_entry_bars",
                   "macd_exit_bars", "st_period")
SETTING_ANY_SIGN = ("bb_dev", "st_mult", "prem_pct", "opt_delta", "capital")
RISK_FIELDS = ("sl", "tgt", "trail", "trail_tgt")


class ApiError(Exception):
    def __init__(self, status, title, detail=None, errors=None):
        super().__init__(title)
        self.status, self.title, self.detail, self.errors = status, title, detail, errors


def _problem(status, title, detail=None, errors=None):
    """RFC 9457 problem details."""
    body = {"type": "about:blank", "title": title, "status": status}
    if detail:
        body["detail"] = detail
    if errors:
        body["errors"] = errors
    r = jsonify(body)
    r.status_code, r.mimetype = status, "application/problem+json"
    return r


@app.errorhandler(ApiError)
def on_api_error(e):
    return _problem(e.status, e.title, e.detail, e.errors)


@app.errorhandler(HTTPException)
def on_http_error(e):
    """404 / 405 and other HTTP errors are the client's mistake (bots probing the site, the browser's
    /favicon.ico request), so answer with their real status and keep them out of the error log."""
    if request.path.startswith("/api/v1/"):
        return _problem(e.code, e.name, e.description)
    if request.path.startswith("/api/"):
        return jsonify(error=e.description), e.code
    return e


@app.get("/favicon.ico")
def favicon():
    icon = FRONTEND_DIST / "favicon.svg"
    if icon.is_file():
        return send_file(icon, mimetype="image/svg+xml", max_age=86400)
    return "", 204


@app.before_request
def protect_api_v1_writes():
    """The local dashboard has no login, so another website must not be able to change state through it."""
    if not request.path.startswith("/api/v1/") or request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    origin = request.headers.get("Origin")
    if request.headers.get("Sec-Fetch-Site") == "cross-site" or (
            origin and urlsplit(origin).netloc.lower() != request.host.lower()):
        return _problem(403, "Cross-origin request rejected")
    return None


def _json_object():
    j = request.get_json(silent=True)
    if not isinstance(j, dict):
        raise ApiError(422, "Invalid request body", "Send a JSON object with Content-Type: application/json.")
    return j


def _is_int(v):
    return (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer())


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _timeframe_value(v):
    if not isinstance(v, str) or (v and v not in m.TF_MAP):
        raise ValueError("must be empty (use the default) or one of " + ", ".join(m.TF_MAP))
    return v


def _setting_value(k, v):
    """Validated value for setting k; raises ValueError with a message for the client."""
    cur = getattr(S, k)
    if k in SETTING_TIMES:
        if not isinstance(v, str) or (v.strip() and not norm(v)):
            raise ValueError("use HH:MM (24-hour), or empty to switch off")
        return norm(v) if v.strip() else ""
    if k == "timeframe":
        if v not in m.TF_MAP:
            raise ValueError("must be one of " + ", ".join(m.TF_MAP))
        return v
    if k in SETTING_CHOICES:
        if v not in SETTING_CHOICES[k]:
            raise ValueError("must be one of " + ", ".join(SETTING_CHOICES[k]))
        return v
    if isinstance(cur, bool):
        if not isinstance(v, bool):
            raise ValueError("must be true or false")
        return v
    if isinstance(cur, int):
        lo = 1 if k in SETTING_MIN_ONE else 0
        if not _is_int(v) or v < lo:
            raise ValueError(f"must be a whole number, {lo} or more")
        return int(v)
    if isinstance(cur, float):
        if not _is_num(v):
            raise ValueError("must be a number")
        if k == "poll_seconds":
            if v <= 0:
                raise ValueError("must be greater than 0")
            return max(0.2, float(v))
        if v < 0 and k not in SETTING_ANY_SIGN:
            raise ValueError("must be 0 or more")
        return float(v)
    if not isinstance(v, str):
        raise ValueError("must be text")
    return v


def _find_watch(symbol):
    sym = symbol.strip().upper()
    for w in S.watchlist:
        if w.symbol == sym:
            return w
    raise ApiError(404, "Symbol not in watchlist", f"{sym} is not in the watchlist")


def _from_v0(result):
    """Re-use a v0 handler, turning its {"error": ...} replies into problem details."""
    body, code = result if isinstance(result, tuple) else (result, 200)
    if code >= 400:
        raise ApiError(code, (body.get_json(silent=True) or {}).get("error", "Request failed"))
    return body


@app.get("/api/v1/meta")
def v1_meta():
    return jsonify(timeframes=list(m.TF_MAP), exchanges=list(EXCHANGES), source=S.source)


@app.get("/api/v1/state")
def v1_state():
    return jsonify(build_state())


@app.get("/api/v1/settings")
def v1_settings():
    with lock:
        return jsonify(settings_dict())


@app.patch("/api/v1/settings")
def v1_update_settings():
    j = _json_object()
    if not j:
        raise ApiError(422, "No settings given")
    errors, new = {}, {}
    with lock:
        for k, v in j.items():
            if k not in UI_KEYS:
                errors[k] = "unknown setting"
                continue
            try:
                new[k] = _setting_value(k, v)
            except ValueError as e:
                errors[k] = str(e)
        if errors:
            raise ApiError(422, "Invalid settings", errors=errors)
        for k, v in new.items():
            setattr(S, k, v)
        save()
        return jsonify(settings_dict())


@app.get("/api/v1/watchlist")
def v1_watchlist():
    with lock:
        return jsonify([watch_entry(w) for w in S.watchlist])


@app.post("/api/v1/watchlist")
def v1_add_watch():
    j = _json_object()
    errors = {k: "unknown field" for k in j if k not in ("symbol", "exchange", "timeframe")}
    sym, ex = j.get("symbol"), j.get("exchange", "NSE")
    if not isinstance(sym, str) or not sym.strip():
        errors["symbol"] = "required, e.g. NIFTY"
    if ex not in EXCHANGES:
        errors["exchange"] = "must be one of " + ", ".join(EXCHANGES)
    try:
        tf = _timeframe_value(j.get("timeframe", ""))
    except ValueError as e:
        errors["timeframe"] = str(e)
    if errors:
        raise ApiError(422, "Invalid watchlist item", errors=errors)
    sym = sym.strip().upper()
    with lock:
        if any(w.symbol == sym for w in S.watchlist):
            raise ApiError(409, "Already in watchlist", f"{sym} is already in the watchlist")
        it = m.WatchItem(sym, ex, timeframe=tf); it.enabled = True; it.lots = 0
        S.watchlist.append(it)
        save()
        return jsonify(vars(it)), 201


@app.patch("/api/v1/watchlist/<symbol>")
def v1_update_watch(symbol):
    j = _json_object()
    if not j:
        raise ApiError(422, "No changes given")
    errors, new = {}, {}
    for k, v in j.items():
        try:
            if k == "enabled":
                if not isinstance(v, bool):
                    raise ValueError("must be true or false")
            elif k == "lots":
                if not _is_int(v) or v < 0:
                    raise ValueError("must be a whole number, 0 or more (0 = default lots)")
                v = int(v)
            elif k == "timeframe":
                v = _timeframe_value(v)
            elif k in RISK_FIELDS:
                if v is not None and (not _is_num(v) or v < 0):
                    raise ValueError("must be a number, 0 or more, or null to use the default")
                v = None if v is None else float(v)
            else:
                raise ValueError("unknown field")
            new[k] = v
        except ValueError as e:
            errors[k] = str(e)
    if errors:
        raise ApiError(422, "Invalid watchlist change", errors=errors)
    with lock:
        w = _find_watch(symbol)
        for k, v in new.items():
            setattr(w, k, v)
        save()
        return jsonify(vars(w))


@app.delete("/api/v1/watchlist/<symbol>")
def v1_remove_watch(symbol):
    with lock:
        w = _find_watch(symbol)
        S.watchlist.remove(w); rows.pop(w.symbol, None)
        save()
    return "", 204


@app.get("/api/v1/alerts")
def v1_alerts():
    with lock:
        return jsonify(list(alerts))


@app.get("/api/v1/paper")
def v1_paper():
    with lock:
        return jsonify(paper_summary())


@app.post("/api/v1/paper/positions/<key>/close")
def v1_close_position(key):
    with lock:
        if key not in P["pos"]:
            raise ApiError(404, "Position not found", f"No open paper position {key}")
        close_pos(key, "Manual square-off", datetime.now(m.IST).strftime("%Y-%m-%d %H:%M:%S"))
        paper_save()
        return jsonify(paper_summary())


@app.post("/api/v1/paper/close-all")
def v1_close_all():
    with lock:
        close_all("Manual square-off")
        paper_save()
        return jsonify(paper_summary())


@app.post("/api/v1/paper/reset")
def v1_reset_paper():
    with lock:
        P.update(fresh()); _ptrade.clear()
        paper_save()
        return jsonify(paper_summary())


@app.get("/api/v1/engine")
def v1_engine():
    return jsonify({**status, "source": S.source})


@app.get("/api/v1/history")
def v1_history():
    return api_history()


@app.get("/api/v1/logs")
def v1_logs():
    return _from_v0(api_logs())


@app.delete("/api/v1/logs")
def v1_delete_logs():
    if LOGS is None:
        raise ApiError(503, "Application logging is not initialized")
    return jsonify(deleted=LOGS.delete())


HTML = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Prosper Trading Dashboard</title><style>
:root{--bg:#0e1116;--card:#171b22;--bd:#2a303a;--tx:#e6e9ee;--mut:#8b94a3;--g:#2ecc71;--r:#ff5c5c;--y:#f5c542}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:14px system-ui,sans-serif;padding:16px}
h1{font-size:18px;margin:0}.top{display:flex;gap:12px;align-items:center;flex-wrap:nowrap;overflow-x:auto;white-space:nowrap;margin-bottom:14px}.top>*{flex-shrink:0}
.grid{display:grid;grid-template-columns:320px minmax(0,1fr);gap:14px}.grid>*{min-width:0}@media(max-width:900px){.grid{grid-template-columns:minmax(0,1fr)}}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px;margin-bottom:14px}
.card h2{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--mut);margin:0 0 10px}
label{display:flex;justify-content:space-between;align-items:center;margin:8px 0;gap:8px}
input,select,button{background:#0e1116;color:var(--tx);border:1px solid var(--bd);border-radius:6px;padding:6px 8px;font:inherit}
input[type=number]{width:74px}button{cursor:pointer}button:hover{border-color:var(--mut)}
.sw{display:inline-block;vertical-align:middle;position:relative;width:40px;height:22px;flex:none}.sw input{display:none}
.sw span{position:absolute;inset:0;background:#3a414d;border-radius:22px;transition:.2s;cursor:pointer}
.sw span:before{content:"";position:absolute;width:16px;height:16px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.2s}
.sw input:checked+span{background:var(--g)}.sw input:checked+span:before{transform:translateX(18px)}
table{width:100%;border-collapse:collapse}th{font-size:11px;color:var(--mut);text-align:left;text-transform:uppercase;padding:6px}
td{padding:8px 6px;border-top:1px solid var(--bd);white-space:nowrap}
.chip{padding:2px 8px;border-radius:99px;font-size:12px;font-weight:600}
.on{background:#16361f;color:var(--g)}.off{background:#2a2f38;color:var(--mut)}.buy{background:#16361f;color:var(--g)}.sell{background:#3a1c1c;color:var(--r)}.warn{background:#3a3115;color:var(--y)}
.feed div{padding:8px;border-left:3px solid;margin-bottom:6px;background:#0e1116;border-radius:4px;font-size:13px;overflow-wrap:anywhere}
.feed .BUY{border-color:var(--g)}.feed .SELL{border-color:var(--r)}.pos{color:var(--g)}.neg{color:var(--r)}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}.kpis .tile{background:var(--card);padding:12px 14px}.kpis .tile span{color:#7b8cff}.kpis .tile b{font-size:24px;margin-top:6px}.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-bottom:12px}.tile{background:#0e1116;border:1px solid var(--bd);border-radius:8px;padding:8px}.tile b{display:block;font-size:16px;margin-top:2px}#v-set .sgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}#v-set .f{display:flex;flex-direction:column;gap:6px}#v-set .f span{color:var(--mut);font-size:13px}#v-set .f input,#v-set .f select{width:100%;padding:9px 10px}#v-set .bar{position:sticky;bottom:0;background:var(--bg);padding:12px 0;display:flex;gap:10px;align-items:center;border-top:1px solid var(--bd)}#v-set .save{background:#6b7cff;border-color:#6b7cff;color:#fff;font-weight:600;padding:10px 18px}
.seg{display:inline-flex;gap:6px}.seg button[aria-pressed=true]{border-color:#7ea2ff;color:#7ea2ff;font-weight:600}
#wlcard{position:relative}.whead{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-bottom:8px}.whead h2{margin:0}#colbtn{margin-left:auto}#colall{padding:3px 10px;font-size:12px}
.watch-scroll{overflow-x:auto;scrollbar-width:thin;scrollbar-color:#667181 transparent}
.watch-scroll::-webkit-scrollbar{height:8px}.watch-scroll::-webkit-scrollbar-track{background:transparent}
.watch-scroll::-webkit-scrollbar-thumb{background:#667181;border-radius:8px}.watch-scroll::-webkit-scrollbar-thumb:hover{background:#8b94a3}
.watch-scroll::-webkit-scrollbar-button{display:none}.watch-scroll:focus-visible{outline:2px solid #7ea2ff;outline-offset:2px}
.mcx-controls{margin-left:auto;display:flex;flex-wrap:wrap;gap:6px;align-items:center;max-width:100%}#mcxfutwrap{flex-wrap:wrap;max-width:100%}
#colbtn[aria-expanded=true]{border-color:#7ea2ff;color:#7ea2ff}
#colmenu{position:absolute;right:14px;top:52px;z-index:5;width:min(340px,calc(100% - 28px));background:#12161d;border:1px solid var(--bd);border-radius:10px;padding:12px;box-shadow:0 8px 24px #0009}
#colmenu[hidden]{display:none}#colmenu h3{margin:10px 0 4px;font-size:11px;letter-spacing:.08em;color:var(--mut);text-transform:uppercase}#colmenu h3:first-child{margin-top:0}
.cgrid{display:grid;grid-template-columns:1fr 1fr;gap:2px 12px}.cgrid label{display:flex;align-items:center;gap:8px;padding:4px 0;cursor:pointer}.cgrid input{width:16px;height:16px;padding:0}
.presets{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px;padding-top:10px;border-top:1px solid var(--bd)}.presets button{padding:4px 10px;font-size:13px}
.acct{margin-left:auto;display:flex;gap:10px;align-items:center;color:var(--mut)}.acct a{color:#7ea2ff;text-decoration:none}.acct a:hover{text-decoration:underline}.acct form{margin:0}
#wltbl th .hx{visibility:hidden;margin-left:4px;padding:0 5px;border:0;background:none;color:var(--mut);font-size:11px;line-height:18px}#wltbl th:hover .hx,#wltbl th:focus-within .hx{visibility:visible}
.tabs{display:flex;flex-wrap:nowrap;gap:8px;margin-left:auto}.tabs button[aria-selected=true]{border-color:#7ea2ff;color:#7ea2ff;font-weight:600}.mut{color:var(--mut)}
</style>
<div class=top><h1>Prosper</h1><span id=src class="chip sell" role=status aria-label="Data status: starting">Data starting</span>
<button id=togside>◀ Hide panel</button><button id=sqall style="color:var(--r)">⏹ Square off all</button><button id=reset2>Reset paper account</button><div class=tabs><button id=tab-main aria-selected=true>Dashboard</button><button id=tab-pos aria-selected=false>📌 Positions</button><button id=tab-pnl aria-selected=false>💰 P&amp;L</button><button id=tab-set aria-selected=false>⚙ Settings</button><button id=tab-logs aria-selected=false>Logs</button></div><div class=acct><span title="Signed in user">👤 __USER__</span><a href="/account">Change password</a><form method=post action="/logout"><button type=submit>Logout</button></form></div></div>
<div id=warn role=alert style="color:var(--r);font-weight:600"></div><div id=msg role=status style="color:var(--r)"></div>
<div id=v-main>
<div class=kpis id=kpi></div>
<div class=grid id=grid><div id=side>
<div class=card><h2>Timeframe &amp; execution</h2>
<label>Timeframe<select id=timeframe></select></label>
<label>Send signal on<select id=send_on><option value=closed>Closed candle<option value=live>Live candle</select></label>
<label>Refresh (sec)<input type=number id=poll_seconds min=0.2 max=300 step=any></label>
<label>Signal direction<select id=direction><option value=both>CE and PE<option value=ce>CE only<option value=pe>PE only</select></label></div>
<div class=card><h2>Indicators</h2>
<label>RSI filter<span class=sw><input type=checkbox id=use_rsi><span></span></span></label>
<label>BB Mid Band filter<span class=sw><input type=checkbox id=bb_on><span></span></span></label>
<label>MACD momentum<span class=sw><input type=checkbox id=macd_sw><span></span></span></label>
<label>CPR / R1 / S1 filter<span class=sw><input type=checkbox id=cpr_on><span></span></span></label>
<label>Supertrend<span class=sw><input type=checkbox id=st_on><span></span></span></label>
<label>Supertrend confirms entry<span class=sw><input type=checkbox id=st_confirm><span></span></span></label>
<div class=mut style="font-size:12px">RSI filter on: BUY needs RSI 50 or above, SELL needs RSI below 50 (works with both strategies). MACD momentum on: signals come from the MACD histogram; RSI, BB Mid Band and CPR then act as extra filters on its entries. With MACD off, the BB Mid Band is the strategy itself. Supertrend flips always exit; "confirms entry" also requires its direction to agree.</div></div>
<div class=card><h2>Alerts &amp; outputs</h2>
<label>Browser sound<span class=sw><input type=checkbox id=snd checked><span></span></span></label>
<label>Telegram alert<span class=sw><input type=checkbox id=tg_on><span></span></span></label>
<div class=mut style="font-size:12px" id=note></div></div>
</div>
<div><div class=card id=wlcard><style id=colcss></style><div class=whead><h2>Watchlist</h2><span id=colcount class=mut></span><button id=colall style="display:none">Show all columns</button><button id=colbtn aria-expanded=false aria-controls=colmenu>&#9701; Columns</button></div><div id=colmenu hidden role=group aria-label="Choose columns"></div><div class=watch-scroll tabindex=0 role=region aria-label="Watchlist table"><table id=wltbl><thead><tr>
<th>On<th>Symbol<th>TF<th>Lots<th title="blank = default from Settings">SL<th>Target<th>Trail<th>Trail after tgt<th>Close<th>BB Mid<th>BB status<th>RSI<th>RSI status<th>Supertrend<th>MACD hist<th>ATM<th>Last signal<th></tr></thead><tbody id=wl></tbody></table></div>
<div class=mut style="font-size:12px;margin-top:8px">SL, Target, Trail and Trail after tgt per symbol: leave blank to use the Settings default (shown greyed), 0 turns it off for that symbol. Units follow the Settings choice (points or %). Changes apply to open positions too.</div>
<div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap"><input id=ns list=symlist placeholder="Symbol e.g. FINNIFTY" size=18><datalist id=symlist><option value=NIFTY><option value=BANKNIFTY><option value=FINNIFTY><option value=MIDCPNIFTY><option value=SENSEX><option value=CRUDEOIL><option value=CRUDEOILM><option value=NATURALGAS><option value=GOLD><option value=GOLDM><option value=SILVER><option value=SILVERM><option value=COPPER><option value=ZINC></datalist>
<select id=nex><option>NSE<option>BSE<option>MCX</select><select id=ntf><option value="">default TF</select><button id=add>+ Add</button><span id=wmsg style="color:var(--y);align-self:center"></span><span class=mcx-controls><span class=mut>MCX trades</span><span id=mcxmode class=seg><button data-m=options>Options</button><button data-m=futures>Futures</button></span><span id=mcxfutwrap style="display:none;gap:6px;align-items:center"><span class=mut>Contract</span><span id=mcxfut class=seg><button data-c=Nearest>Nearest</button><button data-c=Next>Next month</button></span></span></span></div></div>

<div class=card><h2>Signal status</h2>
<div class=mut style="font-size:12px;margin-bottom:8px"><span class="chip buy">ON &#9650;</span> bullish &nbsp;<span class="chip sell">ON &#9660;</span> bearish &nbsp;<span class="chip warn">SHIFTED</span> changed direction on the latest candle &nbsp;<span class="chip off">OFF</span> not used with the current settings</div>
<div style="overflow-x:auto"><table><thead><tr><th>Symbol<th>TF<th>Signal<th>BB Mid<th>RSI<th>MACD<th>Supertrend<th>CPR / R1 / S1<th>Last signal</tr></thead><tbody id=sp></tbody></table></div></div>
<div class=card><h2>Signal alerts</h2><div class=feed id=feed><span class=mut>No signals yet</span></div></div>
</div></div>
</div>
__VIEWS__
<script src=/sound_alert.js></script>
<script>
const TFS=__TFS__,$=id=>document.getElementById(id);let first=true,seen=0,TF0="";
const post=(u,b)=>fetch(u,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});
const chip=(t,c)=>`<span class="chip ${c}">${t}</span>`;
TFS.forEach(t=>{$("timeframe").add(new Option(t,t));$("ntf").add(new Option(t,t))});

["timeframe","send_on","poll_seconds","direction"].forEach(k=>$(k).onchange=e=>post("/api/settings",{[k]:e.target.value}));
["use_rsi","bb_on","tg_on","st_on","cpr_on","st_confirm"].forEach(k=>$(k).onchange=e=>post("/api/settings",{[k]:e.target.checked}));
$("macd_sw").onchange=e=>post("/api/settings",{strategy:e.target.checked?"macd":"bb"}).then(load);
document.querySelectorAll("#mcxmode button").forEach(b=>b.onclick=()=>post("/api/settings",{mcx_mode:b.dataset.m}).then(load));
document.querySelectorAll("#mcxfut button").forEach(b=>b.onclick=()=>post("/api/settings",{mcx_fut_contract:b.dataset.c}).then(load));
$("add").onclick=async()=>{const sy=$("ns").value.trim();if(!sy){$("wmsg").textContent="Type a symbol first, e.g. NIFTY";$("ns").focus();return}
 const r=await (await post("/api/watch",{action:"add",symbol:sy,exchange:$("nex").value,timeframe:$("ntf").value})).text();
 $("wmsg").textContent=r=="ok"?"":r;if(r=="ok")$("ns").value="";load()};
$("ns").onkeydown=e=>{if(e.key=="Enter")$("add").click()};
const doReset=async()=>{if(confirm("Clear all paper positions and trade history?")){await post("/api/paper",{action:"reset"});load()}};
$("sqall").onclick=async()=>{if(confirm("Square off ALL open paper positions now?")){await post("/api/paper",{action:"squareoff"});load()}};const setSide=h=>{$("side").style.display=h?"none":"";$("grid").style.gridTemplateColumns=h?"minmax(0,1fr)":"";$("togside").textContent=h?"▶ Show panel":"◀ Hide panel";try{localStorage.setItem("hideSide",h?"1":"")}catch(e){}};
$("togside").onclick=()=>setSide($("side").style.display!=="none");
try{setSide(localStorage.getItem("hideSide")==="1")}catch(e){}
$("reset2").onclick=doReset;const VIEWS={main:"",pos:"#positions",pnl:"#pnl",set:"#settings",logs:"#logs"};
function showTab(n){for(const v in VIEWS){$("v-"+v).hidden=v!==n;$("tab-"+v).setAttribute("aria-selected",v===n)}if(n=="set"&&window.__settingsReload)window.__settingsReload();if(n=="logs")window.__logsReload();try{history.replaceState(null,"",VIEWS[n]||location.pathname)}catch(e){}}
for(const v in VIEWS)$("tab-"+v).onclick=()=>showTab(v);
showTab(Object.keys(VIEWS).find(v=>VIEWS[v]&&VIEWS[v]==location.hash)||"main");
// ---- Watchlist: hide / show columns (remembered in this browser) ----
const WCOLS=[["tf",3,"S","TF"],["lots",4,"S","Lots"],["sl",5,"S","SL"],["tgt",6,"S","Target"],["trail",7,"S","Trail"],["trta",8,"S","Trail after tgt"],
 ["close",9,"D","Close"],["bbmid",10,"D","BB Mid"],["bbst",11,"D","BB status"],["rsi",12,"D","RSI"],["rsist",13,"D","RSI status"],["st",14,"D","Supertrend"],
 ["macd",15,"D","MACD hist"],["atm",16,"D","ATM"],["last",17,"D","Last signal"]];
let hid=new Set();try{hid=new Set(JSON.parse(localStorage.getItem("wl_hidden_cols")||"[]"))}catch(e){}
function applyCols(){
 const on=WCOLS.filter(c=>hid.has(c[0]));
 $("colcss").textContent=on.length?on.map(c=>`#wltbl th:nth-child(${c[1]}),#wltbl tr:not(.err) td:nth-child(${c[1]})`).join(",")+"{display:none}":"";
 try{localStorage.setItem("wl_hidden_cols",JSON.stringify([...hid]))}catch(e){}
 document.querySelectorAll("#colmenu input").forEach(i=>i.checked=!hid.has(i.value));
 $("colcount").textContent=on.length?on.length+" column"+(on.length>1?"s":"")+" hidden":"";$("colall").style.display=on.length?"":"none"}
const cgrp=(g,h)=>`<h3>${h}</h3><div class=cgrid>${WCOLS.filter(c=>c[2]==g).map(c=>`<label><input type=checkbox value=${c[0]}> ${c[3]}</label>`).join("")}</div>`;
$("colmenu").innerHTML=cgrp("S","Settings columns")+cgrp("D","Live data columns")+'<div class=presets><button data-p=all>Show all</button><button data-p=settings>Settings only</button><button data-p=signals>Signals only</button></div>';
document.querySelectorAll("#wltbl thead th").forEach((th,i)=>{const c=WCOLS.find(x=>x[1]==i+1);if(c)th.insertAdjacentHTML("beforeend",`<button class=hx data-h=${c[0]} aria-label="Hide ${c[3]} column">&#10005;</button>`)});
$("colmenu").onchange=e=>{if(e.target.matches("input")){e.target.checked?hid.delete(e.target.value):hid.add(e.target.value);applyCols()}};
$("colmenu").onclick=e=>{const p=e.target.dataset.p;if(p){hid=new Set(p=="all"?[]:WCOLS.filter(c=>p=="settings"?c[2]=="D":(c[2]=="S"&&c[0]!="tf")).map(c=>c[0]));applyCols()}};
$("wltbl").onclick=e=>{const h=e.target.dataset.h;if(h){hid.add(h);applyCols()}};
$("colall").onclick=()=>{hid=new Set();applyCols()};
const closeColMenu=()=>{$("colmenu").hidden=true;$("colbtn").setAttribute("aria-expanded",false)};
$("colbtn").onclick=()=>{const o=$("colmenu").hidden;$("colmenu").hidden=!o;$("colbtn").setAttribute("aria-expanded",o)};
document.addEventListener("keydown",e=>{if(e.key=="Escape")closeColMenu()});
document.addEventListener("click",e=>{if(!$("colmenu").hidden&&!e.target.closest("#colmenu,#colbtn"))closeColMenu()});
applyCols();
const held=(a,b)=>{const s=(new Date(b.replace(" ","T"))-new Date(a.replace(" ","T")))/1000;if(isNaN(s)||s<0)return"-";const h=Math.floor(s/3600),m=Math.floor(s%3600/60),c=Math.floor(s%60);return h?`${h}h ${m}m`:m?`${m}m ${c}s`:`${c}s`};
const pc=v=>v>0?"pos":v<0?"neg":"",n2=v=>Number(v).toLocaleString("en-IN",{maximumFractionDigits:2});
function renderPaper(p){const t=(l,v,c="")=>`<div class=tile><span class=mut>${l}</span><b class="${c}">${v}</b></div>`;
 const R=v=>(v<0?"-":"")+"₹"+n2(Math.abs(v));
 $("kpi").innerHTML=t("Today's signals",p.signals)+t("Open positions",p.pos.length)+t("Executed today",p.opened)+t("Unrealised P&L",R(p.unreal),pc(p.unreal))+t("Realised P&L",R(p.realized),pc(p.realized))+t("MTM",R(p.mtm),pc(p.mtm))+t("Day P&L",R(p.day)+(p.blocked?" (stopped)":p.trail_on?" (trailing)":""),pc(p.day));}
const sc=a=>{if(!a)return"-";const[t,d,w]=a,ar=d>0?"&#9650;":d<0?"&#9660;":"",c=t=="OFF"?chip("OFF","off"):t=="WAIT"?chip("WAIT","off"):t=="SHIFTED"?chip("SHIFTED "+ar,"warn"):d==0?chip("ON NEUTRAL","off"):chip("ON "+ar,d>0?"buy":"sell");return `<span title="${w||(d>0?"bullish":d<0?"bearish":"")}">${c}</span>`};
const seenPos=new Set(),seenTr=new Set();let soundInit=false;
function tradeSounds(p){   // entry = new open position, exit = new closed trade (profit if net P&L >= 0)
 const pk=p.pos.map(x=>x.opt+"|"+x.entry_time),tk=p.trades.map(x=>x.opt+"|"+x.entry_time+"|"+x.exit_time);
 const newPos=pk.filter(k=>!seenPos.has(k)),newTr=p.trades.filter((x,i)=>!seenTr.has(tk[i]));
 pk.forEach(k=>seenPos.add(k));tk.forEach(k=>seenTr.add(k));
 if(!soundInit){soundInit=true;return}   // first render after page load: remember what exists, stay silent
 if(!window.TradeSound||!$("snd").checked)return;
 if(newPos.length)TradeSound.entry();
 if(newTr.length){const net=newTr.reduce((a,x)=>a+x.pnl,0);setTimeout(()=>net>=0?TradeSound.exitProfit():TradeSound.exitLoss(),newPos.length?600:0)}}
function beep(){try{const c=new AudioContext(),o=c.createOscillator();o.connect(c.destination);o.frequency.value=880;o.start();o.stop(c.currentTime+.25)}catch(e){}}
function setDataStatus(s){
 const src=$("src"),live=s.source==="angel"&&["running","running - websocket live"].includes(s.status.msg);
 const name=s.source==="angel"?"Angel":s.source==="demo"?"Demo":s.source.toUpperCase();
 const detail=name+" Data: "+s.status.msg+"; last update "+s.status.updated;
 src.textContent=name+" Data";src.className="chip "+(live?"buy":"sell");
 src.title=detail;src.setAttribute("aria-label",detail)
}
function render(s){$("warn").textContent=s.status.warn||"";
 const ms=Math.max(500,Number(s.settings.poll_seconds)*1000);if(ms!=curMs){clearInterval(iv);curMs=ms;iv=setInterval(safe,ms)}
 for(const k in s.settings){const e=$(k);if(e&&!e.closest("#v-set")&&document.activeElement!==e){if(e.type=="checkbox")e.checked=s.settings[k];else e.value=s.settings[k]}}
 $("sp").innerHTML=s.watch.filter(w=>w.enabled).map(w=>{const r=w.row||{},i=r.ind||{};return `<tr><td><b>${w.symbol}</b>${w.exchange=="MCX"?" <span class=mut>MCX</span>":""}<td>${r.tf||"-"}<td>${sc(i.sig)}<td>${sc(i.bb)}<td>${sc(i.rsi)}<td>${sc(i.macd)}<td>${sc(i.st)}<td>${sc(i.cpr)}<td class=mut>${r.last||"-"}</tr>`}).join("")||'<tr><td colspan=9 class=mut>No symbols</tr>';
 document.querySelectorAll("#mcxmode button").forEach(b=>b.setAttribute("aria-pressed",b.dataset.m==s.settings.mcx_mode));
 document.querySelectorAll("#mcxfut button").forEach(b=>b.setAttribute("aria-pressed",b.dataset.c==s.settings.mcx_fut_contract));$("mcxfutwrap").style.display=s.settings.mcx_mode=="futures"?"flex":"none";
 const mw=$("macd_sw");if(mw&&document.activeElement!==mw)mw.checked=s.settings.strategy=="macd";
 if(first){first=false;seen=s.alerts.length}
 setDataStatus(s);$("msg").textContent="";
 $("note").textContent=s.source=="demo"?"Demo mode: simulated prices, Telegram sends disabled.":"";
 if(!document.activeElement.closest("#wl")){$("wl").innerHTML=s.watch.map(w=>{const r=w.row||{};
  const stc=!r.st||r.st=="OFF"?chip("OFF","off"):chip(r.st,r.st=="UP"?"buy":"sell"),mc=r.hist==null?"-":`${r.hist} ${chip(r.hbar,r.hbar=="dark"?(r.hist>0?"buy":"sell"):r.hbar=="light"?"warn":"off")}`;
  const z=r.zone||"-",rs=!s.settings.use_rsi?chip("RSI OFF","off"):z=="-"?"-":chip(z,z=="outside"?"warn":z[0]=="B"?"buy":"sell");
  return `<tr class="${r.err?"err":""}" style="opacity:${w.enabled?1:.45}"><td><span class=sw><input type=checkbox ${w.enabled?"checked":""} onchange="post('/api/watch',{action:'toggle',symbol:'${w.symbol}'}).then(load)"><span onclick="this.previousElementSibling.click()"></span></span>
  <td><b>${w.symbol}</b>${w.exchange=="MCX"?" <span class=mut>MCX</span>":""}<td><select onchange="post('/api/watch',{action:'tf',symbol:'${w.symbol}',timeframe:this.value}).then(load)"><option value="">${s.settings.timeframe} (default)</option>${TFS.map(t=>`<option ${w.timeframe==t?"selected":""}>${t}</option>`).join("")}</select>
  <td><input type=number min=0 title="0 = default lots" value=${w.lots||0} style="width:56px" onchange="post('/api/watch',{action:'lots',symbol:'${w.symbol}',lots:this.value}).then(load)">
  ${[["sl","sl_pts"],["tgt","tgt_pts"],["trail","trail_pts"],["trail_tgt","trail_after_tgt"]].map(([f,g])=>`<td><input type=number step=any placeholder="${(w.exchange=="MCX"&&s.settings.mcx_mode=="futures")?s.settings[{sl_pts:"mcx_fut_sl",tgt_pts:"mcx_fut_tgt",trail_pts:"mcx_fut_trail",trail_after_tgt:"mcx_fut_trail_tgt"}[g]]+"%":s.settings[g]}" value="${w[f]??""}" style="width:64px" onchange="post('/api/watch',{action:'risk',symbol:'${w.symbol}',field:'${f}',value:this.value}).then(load)">`).join("")}
  ${r.err?`<td colspan=9 style="color:var(--r)">${r.err}`:`<td>${r.close??"-"}<td>${r.mid??"-"}<td>${r.bb?chip(r.bb,r.bb=="ABOVE"?"buy":"sell"):"-"}<td>${r.rsi??"-"}<td>${rs}<td>${stc}<td>${mc}<td>${r.atm??"-"}<td class=mut>${r.last??"-"}`}
  <td><button onclick="post('/api/watch',{action:'remove',symbol:'${w.symbol}'}).then(load)">&times;</button></tr>`}).join("")}
 if(s.alerts.length){$("feed").innerHTML=s.alerts.map(a=>`<div class=${a.side}><b>${a.time}</b> &nbsp;${a.text}</div>`).join("");
  if(s.alerts.length>seen&&$("snd").checked&&!s.settings.paper_enabled)beep();seen=s.alerts.length}
 renderPaper(s.paper);tradeSounds(s.paper);window.__S=s;(window.__subs||[]).forEach(f=>{try{f(s)}catch(e){}})}
async function load(){const s=await (await fetch("/api/state")).json();if(s.error)throw new Error(s.error);render(s)}   // one-off fetch (after a button click, or if the WebSocket is down)
let wsOK=false,wsDelay=1000;
const safe=()=>{if(!wsOK)load().catch(e=>{$("msg").textContent="page error: "+e.message;$("src").className="chip sell";$("src").title="Dashboard state unavailable";$("src").setAttribute("aria-label","Dashboard state unavailable")})};   // polling is only the fallback
let curMs=3000,iv=setInterval(safe,3000);safe();
function connectWS(){if(!["127.0.0.1","localhost"].includes(location.hostname))return;let w;try{w=new WebSocket("ws://"+location.hostname+":8051/ws")}catch(e){return}
 w.onopen=()=>{wsOK=true;wsDelay=1000;$("msg").textContent=""};
 w.onmessage=ev=>{try{const s=JSON.parse(ev.data);if(!s.error)render(s)}catch(e){$("msg").textContent="page error: "+e.message}};
 w.onclose=()=>{wsOK=false;setTimeout(connectWS,wsDelay=Math.min(wsDelay*2,15000))};
 w.onerror=()=>w.close()}
connectWS();
</script>"""

CSS = re.search(r"<style>(.*?)</style>", HTML, re.S).group(1)
AUTHHTML = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>__TITLE__ · Prosper</title><style>__CSS__
body{display:grid;place-items:center;min-height:100vh}.box{width:min(380px,100%)}.box h1{margin-bottom:4px}
.box h2{font-size:15px;color:var(--mut);font-weight:500;margin:0 0 16px}.box form{display:flex;flex-direction:column;gap:12px}
.box label{display:flex;flex-direction:column;align-items:stretch;gap:6px;margin:0;color:var(--mut);font-size:13px}
.box input{width:100%;padding:10px}.box button{background:#6b7cff;border-color:#6b7cff;color:#fff;font-weight:600;padding:10px;margin-top:4px}
.box a{color:#7ea2ff}.box p{color:var(--mut);font-size:13px}.note{padding:8px 10px;border-radius:6px}.note.bad{background:#3a1c1c;color:var(--r)}.note.ok{background:#16361f;color:var(--g)}
</style><main class="card box"><h1>Prosper</h1><h2>__TITLE__</h2>__MSG__ __BODY__</main>"""
AUTH_FETCH_JS = ('<script>(()=>{const f=window.fetch;window.fetch=async(...a)=>{const r=await f(...a);'
                 'if(r.status===401||(r.status===403&&r.headers.get("content-type")?.includes("json")&&'
                 '(await r.clone().text()).includes("Password change required")))'
                 'location.href="/login?next="+encodeURIComponent(location.pathname);return r}})()</script>')
SETHTML = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Settings - Prosper</title><style>__CSS__
.sgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}.f{display:flex;flex-direction:column;gap:6px}
.f span{color:var(--mut);font-size:13px}.f input,.f select{width:100%;padding:9px 10px}
.bar{position:sticky;bottom:0;background:var(--bg);padding:12px 0;display:flex;gap:10px;align-items:center;border-top:1px solid var(--bd)}
.save{background:#6b7cff;border-color:#6b7cff;color:#fff;font-weight:600;padding:10px 18px}</style>
<h1 style="margin-bottom:14px">Settings</h1><div id=g></div>
<div class=bar><button class=save id=save>Save settings</button><button id=cancel>Cancel</button><span id=msg class=mut></span></div>
<script>
const TFS=__TFS__,$=id=>document.getElementById(id),B=["use_rsi","bb_on","tg_on","paper_enabled","cpr_on","st_on","st_confirm","mcx_on","mcx_summary_on"],T=["lot_sizes","squareoff","win_start","win_end","mcx_win_start","mcx_win_end","mcx_squareoff"];
const YN=[["true","On"],["false","Off"]];
const G=[["Timeframe & execution",[["timeframe","Timeframe",TFS],["send_on","Send signal on",[["closed","Closed candle"],["live","Live candle"]]],["poll_seconds","Refresh (sec)"]]],
["Strategy & indicators",[["strategy","Signal strategy",[["bb","BB Mid Band"],["macd","MACD momentum (histogram)"]]],["bb_period","BB period"],["bb_dev","BB std dev"],["use_rsi","RSI filter (confirms entries)",YN],["bb_on","BB Mid Band filter (confirms MACD entries)",YN],["rsi_period","RSI period"]]],
["MACD momentum",[["macd_fast","MACD fast EMA"],["macd_slow","MACD slow EMA"],["macd_signal","MACD signal EMA"],["macd_entry_bars","Entry: dark bars needed"],["macd_exit_bars","Exit: light bars"],["cpr_on","CPR / R1 / S1 price filter",YN]]],
["Supertrend",[["st_on","Supertrend (exit on flip)",YN],["st_period","Supertrend ATR period"],["st_mult","Supertrend multiplier"],["st_confirm","Supertrend confirms entry",YN]]],
["Alerts",[["tg_on","Telegram alert",YN]]],
["Signal trading (paper)",[["paper_enabled","Auto trade signals",YN],["lots","Default lots per signal"],["direction","Signal direction",[["both","CE and PE"],["ce","CE only"],["pe","PE only"]]],["win_start","Trading window start (HH:MM)"],["win_end","Trading window end (HH:MM)"],["max_trades","Max new trades per day (0 = off)"],["capital","Starting capital (Rs)"],["sltg_mode","SL / target / trail unit",[["pts","Premium points"],["pct","% of entry premium"]]],["sl_pts","Stoploss (0 = none)"],["tgt_pts","Target (0 = none)"],["trail_pts","Trailing SL (0 = off)"],["trail_after_tgt","Trailing SL after target (0 = off)"],["expiry_mode","Expiry of option contract",["Nearest","Next"]],["strike_src","Strike source",[["live","Live spot ATM"],["signal","Signal candle ATM"]]],["max_age","Ignore signals older than (sec)"],["slip_pct","Slippage %"],["charges","Charges per order (Rs)"],["brokerage_pct","Brokerage % of turnover per order"],["day_target","Day target (Rs, 0 = off)"],["day_sl","Max daily loss / day stoploss (Rs, 0 = off)"],["day_trail","Day MTM trail after target (Rs, 0 = off)"],["prem_pct","ATM premium (% of spot)"],["opt_delta","Option delta (premium per spot pt)"],["lot_sizes","Lot sizes"]]],
["Auto square-off times",[["squareoff","NSE / BSE market square-off (HH:MM)"],["mcx_squareoff","MCX market square-off (HH:MM)"]]],
["MCX (commodities)",[["mcx_on","Trade MCX",YN],["mcx_mode","MCX instrument",[["options","Options (buy CE / PE)"],["futures","Futures (long / short)"]]],["mcx_fut_contract","MCX futures contract",[["Nearest","Nearest month"],["Next","Next month"]]],["mcx_win_start","MCX trading window start (HH:MM)"],["mcx_win_end","MCX trading window end (HH:MM)"],["mcx_fut_sl","Futures stoploss (% of entry, 0 = none)"],["mcx_fut_tgt","Futures target (% of entry, 0 = none)"],["mcx_fut_trail","Futures trailing SL (%, 0 = off)"],["mcx_fut_trail_tgt","Futures trailing SL after target (%, 0 = off)"],["mcx_summary_on","Telegram summary after MCX close",YN]]]];
$("g").innerHTML=G.map(([n,f])=>`<div class=card><h2>${n}</h2><div class=sgrid>${f.map(([k,l,o])=>`<div class=f><span>${l}</span>${o?`<select id=${k}>${o.map(x=>Array.isArray(x)?`<option value=${x[0]}>${x[1]}`:`<option>${x}`).join("")}</select>`:`<input id=${k} ${T.includes(k)?"":"type=number step=any"}>`}</div>`).join("")}</div></div>`).join("")+`<div class=mut style="font-size:12px;margin-bottom:10px">MACD momentum: the histogram must cross zero and the crossing bar is dark bar 1. Entry fires only on the configured dark-bar count, never later; equal-height or light bars reset the streak until the next zero cross. Exit fires on the configured light-bar count. CALL needs price above both CPR top and R1; PUT needs S1 below price below CPR bottom (previous day's levels). A Supertrend flip always exits, even if entry confirmation is off. SL, target and trail use the unit selected above. The trading window and square-off use IST wall-clock time and are not applied in demo mode. Day limits use today's realised + open P&amp;L: hitting the day target or stoploss exits all and blocks new signals for the day; with a day trail, the target starts a trail that exits when day P&amp;L falls that far below its peak. Premium is modelled (ATM premium % of spot, moved by delta x spot change), so it is an estimate. MCX: add the commodity with exchange MCX (CRUDEOIL, NATURALGAS, GOLDM, SILVERM, COPPER...). Its options use the MCX window and square-off above; MCX trades 09:00 to 23:55 (23:30 while US daylight saving is on), so the defaults leave a margin. Quantity is lots x the rupee value of a Rs 1 premium move (CRUDEOIL 100, GOLD 100, GOLDM 10...); override it in Lot sizes, e.g. CRUDEOIL:100. With "Trade MCX" off, MCX symbols still show signals but no paper trades are opened. Open paper positions are squared off at their own market time: NSE and BSE symbols at the NSE / BSE time, MCX symbols at the MCX time (see Auto square-off times). Futures contract: Nearest or Next month. Signals are read from the nearest contract's chart; the order is priced on the contract you select. Futures: a buy signal goes long the future and a sell signal goes short (Signal direction CE only = long only, PE only = short only); SL, target and trail for futures are % of the entry price, and a per-symbol value in the watchlist is read the same way. The Telegram summary after the MCX close lists the MCX trades not yet reported at 15:45 (the close is 23:30 while US daylight saving is on, otherwise 23:55; it is sent about 3 minutes later).</div>`;
const fill=s=>{for(const k in s.settings){const e=$(k);if(e)e.value=B.includes(k)?String(s.settings[k]):s.settings[k]}};
const reload=()=>fetch("/api/state").then(r=>r.json()).then(fill);
reload();
$("cancel").onclick=()=>{if(typeof __emb!=="undefined"){reload();$("msg").style.color="";$("msg").textContent="Changes discarded";return}window.close();$("msg").textContent="You can close this tab."};
$("save").onclick=async()=>{const o={};G.forEach(g=>g[1].forEach(([k])=>{const v=$(k).value;o[k]=B.includes(k)?v=="true":v}));
 const r=await (await fetch("/api/settings",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(o)})).text();
 if(r!="ok"){$("msg").textContent=r;$("msg").style.color="var(--r)";return}
 $("msg").style.color="var(--g)";$("msg").textContent="Saved";if(typeof __emb!=="undefined")return;window.close();setTimeout(()=>{$("msg").textContent="Saved. You can close this tab."},400)};
</script>"""


PAPERHTML = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Paper account - Prosper</title><style>__CSS__</style>
<h1 style="margin-bottom:14px">Paper account</h1>
<div class=card><h2>Paper account <button id=sqall style="float:right;color:var(--r)">⏹ Square off all</button></h2><div id=pstats class=tiles></div>
<div style="overflow-x:auto"><table><thead><tr><th>Open position<th>Dir<th>Qty<th>Entry prem<th>Last prem<th>Open P&amp;L<th>Trail stop<th>Entry time<th></tr></thead><tbody id=ppos></tbody></table></div></div>
<div class=card><h2>Trade history</h2><div style="overflow-x:auto"><table><thead><tr><th>Option<th>TF<th>Qty<th>Entry time<th>Exit time<th>Held<th>Entry prem<th>Exit prem<th>Net P&amp;L<th>Exit reason</tr></thead><tbody id=ptr></tbody></table></div></div>
<script>
const $=id=>document.getElementById(id);
const post=(u,b)=>fetch(u,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});
const sq=async k=>{if(confirm(k?"Square off "+k.split("|")[0]+" now?":"Square off ALL open paper positions now?")){await post("/api/paper",{action:"squareoff",key:k});load()}};
const chip=(t,c)=>`<span class="chip ${c}">${t}</span>`;
const held=(a,b)=>{const s=(new Date(b.replace(" ","T"))-new Date(a.replace(" ","T")))/1000;if(isNaN(s)||s<0)return"-";const h=Math.floor(s/3600),m=Math.floor(s%3600/60),c=Math.floor(s%60);return h?`${h}h ${m}m`:m?`${m}m ${c}s`:`${c}s`};
const pc=v=>v>0?"pos":v<0?"neg":"",n2=v=>Number(v).toLocaleString("en-IN",{maximumFractionDigits:2});
function renderPaper(p){const t=(l,v,c="")=>`<div class=tile><span class=mut>${l}</span><b class="${c}">${v}</b></div>`;
 const R=v=>(v<0?"-":"")+"₹"+n2(Math.abs(v));
 $("pstats").innerHTML=t("Equity",R(p.equity))+t("Closed trades",p.n)+t("Win rate",p.win+"%");
 $("ppos").innerHTML=p.pos.map(x=>`<tr><td><b>${x.opt}</b> <span class=mut>${x.tf}${x.src=="live"?"":" est."}</span>${x.src=="live"||!x.why?"":`<div class=mut style="font-size:11px">${x.why}</div>`}<td>${chip(x.inst=="FUT"?(x.dir>0?"FUT long":"FUT short"):(x.dir>0?"CE long":"PE long"),x.dir>0?"buy":"sell")}<td>${x.qty}<td>${n2(x.entry)}<td>${n2(x.prem)}<td class="${pc(x.pnl)}">${n2(x.pnl)}<td>${x.stop==null?"-":n2(x.stop)}<td class=mut>${x.entry_time}<td><button onclick="sq('${x.symbol}|${x.tf}')">Exit</button></tr>`).join("")||'<tr><td colspan=9 class=mut>No open positions</tr>';
 $("ptr").innerHTML=p.trades.map(x=>`<tr><td><b>${x.opt}</b>${x.src=="live"?"":` <span class=mut title="${x.why||""}">est.</span>`}<td>${x.tf}<td>${x.qty}<td>${x.entry_time}<td>${x.exit_time}<td>${held(x.entry_time,x.exit_time)}<td>${n2(x.entry)}<td>${n2(x.exit)}<td class="${pc(x.pnl)}">${n2(x.pnl)}<td>${chip(x.reason,x.reason=="Target"?"buy":x.reason.includes("SL")?"sell":"off")}</tr>`).join("")||'<tr><td colspan=10 class=mut>No closed trades yet</tr>'}

$("sqall").onclick=()=>sq();
let ms=0,iv,wsOK=false,wsDelay=1000;
async function load(){const s=await (await fetch("/api/state")).json();if(s.error)throw new Error(s.error);renderPaper(s.paper);
 const m=Math.max(500,Number(s.settings.poll_seconds)*1000);if(m!=ms){clearInterval(iv);ms=m;iv=setInterval(()=>{if(!wsOK)load().catch(()=>{})},m)}}
load().catch(e=>{document.title="page error: "+e.message});
function connectWS(){if(!["127.0.0.1","localhost"].includes(location.hostname))return;let w;try{w=new WebSocket("ws://"+location.hostname+":8051/ws")}catch(e){return}
 w.onopen=()=>{wsOK=true;wsDelay=1000};
 w.onmessage=ev=>{try{const s=JSON.parse(ev.data);if(!s.error)renderPaper(s.paper)}catch(e){}};
 w.onclose=()=>{wsOK=false;setTimeout(connectWS,wsDelay=Math.min(wsDelay*2,15000))};
 w.onerror=()=>w.close()}
connectWS();
</script>"""


POSHTML = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Positions - Prosper</title><style>__CSS__</style>
<h1 style="margin-bottom:14px">Positions</h1>
<div class=card><h2>Open positions <button id=sqall style="float:right;color:var(--r)">⏹ Square off all</button></h2><div id=pstats class=tiles></div>
<div style="overflow-x:auto"><table><thead><tr><th>Open position<th>Dir<th>Qty<th>Entry prem<th>Last prem<th>Open P&amp;L<th>P&amp;L %<th>Trail stop<th>Entry time<th></tr></thead><tbody id=ppos></tbody></table></div></div>
<div class=card><h2>Trade history</h2><div style="overflow-x:auto"><table><thead><tr><th>Option<th>TF<th>Qty<th>Entry time<th>Exit time<th>Held<th>Entry prem<th>Exit prem<th>Net P&amp;L<th>Exit reason</tr></thead><tbody id=ptr></tbody></table></div></div>
<script>
const $=id=>document.getElementById(id);
const post=(u,b)=>fetch(u,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});
const sq=async k=>{if(confirm(k?"Square off "+k.split("|")[0]+" now?":"Square off ALL open paper positions now?")){await post("/api/paper",{action:"squareoff",key:k});load()}};
const chip=(t,c)=>`<span class="chip ${c}">${t}</span>`;
const held=(a,b)=>{const s=(new Date(b.replace(" ","T"))-new Date(a.replace(" ","T")))/1000;if(isNaN(s)||s<0)return"-";const h=Math.floor(s/3600),m=Math.floor(s%3600/60),c=Math.floor(s%60);return h?`${h}h ${m}m`:m?`${m}m ${c}s`:`${c}s`};
const pc=v=>v>0?"pos":v<0?"neg":"",n2=v=>Number(v).toLocaleString("en-IN",{maximumFractionDigits:2});
const R=v=>(v<0?"-":"")+"₹"+n2(Math.abs(v));
const tile=(l,v,c="")=>`<div class=tile><span class=mut>${l}</span><b class="${c}">${v}</b></div>`;
function renderPos(p){
 $("pstats").innerHTML=tile("Open positions",p.pos.length)+tile("Unrealised P&L",R(p.unreal),pc(p.unreal))+tile("Day P&L",R(p.day)+(p.blocked?" (stopped)":p.trail_on?" (trailing)":""),pc(p.day))+tile("MTM",R(p.mtm),pc(p.mtm));
 $("ppos").innerHTML=p.pos.map(x=>{const cost=x.entry*x.qty,pct=cost?x.pnl/cost*100:0;
  return `<tr><td><b>${x.opt}</b> <span class=mut>${x.tf}${x.src=="live"?"":" est."}</span>${x.tgt_hit?" "+chip("Target hit","buy"):""}${x.src=="live"||!x.why?"":`<div class=mut style="font-size:11px">${x.why}</div>`}<td>${chip(x.inst=="FUT"?(x.dir>0?"FUT long":"FUT short"):(x.dir>0?"CE long":"PE long"),x.dir>0?"buy":"sell")}<td>${x.qty}<td>${n2(x.entry)}<td>${n2(x.prem)}<td class="${pc(x.pnl)}">${n2(x.pnl)}<td class="${pc(pct)}">${pct.toFixed(1)}%<td>${x.stop==null?"-":n2(x.stop)}<td class=mut>${x.entry_time}<td><button onclick="sq('${x.symbol}|${x.tf}')">Exit</button></tr>`}).join("")||'<tr><td colspan=10 class=mut>No open positions</tr>';
 $("ptr").innerHTML=p.trades.map(x=>`<tr><td><b>${x.opt}</b>${x.src=="live"?"":` <span class=mut title="${x.why||""}">est.</span>`}<td>${x.tf}<td>${x.qty}<td>${x.entry_time}<td>${x.exit_time}<td>${held(x.entry_time,x.exit_time)}<td>${n2(x.entry)}<td>${n2(x.exit)}<td class="${pc(x.pnl)}">${n2(x.pnl)}<td>${chip(x.reason,x.reason=="Target"?"buy":x.reason.includes("SL")?"sell":"off")}</tr>`).join("")||'<tr><td colspan=10 class=mut>No closed trades yet</tr>'}
$("sqall").onclick=()=>sq();
let ms=0,iv,wsOK=false,wsDelay=1000;
async function load(){const s=await (await fetch("/api/state")).json();if(s.error)throw new Error(s.error);renderPos(s.paper);
 const m=Math.max(500,Number(s.settings.poll_seconds)*1000);if(m!=ms){clearInterval(iv);ms=m;iv=setInterval(()=>{if(!wsOK)load().catch(()=>{})},m)}}
load().catch(e=>{document.title="page error: "+e.message});
function connectWS(){if(!["127.0.0.1","localhost"].includes(location.hostname))return;let w;try{w=new WebSocket("ws://"+location.hostname+":8051/ws")}catch(e){return}
 w.onopen=()=>{wsOK=true;wsDelay=1000};
 w.onmessage=ev=>{try{const s=JSON.parse(ev.data);if(!s.error)renderPos(s.paper)}catch(e){}};
 w.onclose=()=>{wsOK=false;setTimeout(connectWS,wsDelay=Math.min(wsDelay*2,15000))};
 w.onerror=()=>w.close()}
connectWS();
</script>"""


PNLHTML = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>P&amp;L - Prosper</title><style>__CSS__</style>
<h1 style="margin-bottom:14px">P&amp;L</h1>
<div class=card><h2>Paper account</h2><div id=pstats class=tiles></div></div>
<div class=card><h2>Day P&amp;L <select id=rng style="float:right"><option value=7>Last 7 days<option value=30>Last 30 days<option value=100 selected>Last 100 days</select></h2>
<div id=hstats class=tiles></div>
<div style="overflow-x:auto"><table><thead><tr><th>Date<th>Trades<th>Wins<th>Losses<th>Day P&amp;L<th>Cumulative<th>Executed<th>Signals<th></tr></thead><tbody id=dtb></tbody></table></div></div>
<div class=card><h2>Trade history</h2><div style="overflow-x:auto"><table><thead><tr><th>Exit time<th>Option<th>TF<th>Qty<th>Entry prem<th>Exit prem<th>Net P&amp;L<th>Exit reason</tr></thead><tbody id=ttb></tbody></table></div><div id=tnote class=mut style="font-size:12px;margin-top:8px"></div></div>
<script>
const $=id=>document.getElementById(id);
const chip=(t,c)=>`<span class="chip ${c}">${t}</span>`;
const pc=v=>v>0?"pos":v<0?"neg":"",n2=v=>Number(v).toLocaleString("en-IN",{maximumFractionDigits:2});
const R=v=>(v<0?"-":"")+"₹"+n2(Math.abs(v));
const tile=(l,v,c="")=>`<div class=tile><span class=mut>${l}</span><b class="${c}">${v}</b></div>`;
function renderAcct(p){$("pstats").innerHTML=tile("Equity",R(p.equity))+tile("Closed trades",p.n)+tile("Win rate",p.win+"%")}
let H={days:[],trades:[]};
function renderHist(){
 const d=H.days,tot=d.reduce((a,x)=>a+x.realized,0),up=d.filter(x=>x.realized>0).length;
 const best=d.length?Math.max(...d.map(x=>x.realized)):0,worst=d.length?Math.min(...d.map(x=>x.realized)):0;
 $("hstats").innerHTML=tile("Total P&L",R(tot),pc(tot))+tile("Days saved",d.length)+tile("Profitable days",up+" / "+d.length)+tile("Best day",R(best),pc(best))+tile("Worst day",R(worst),pc(worst));
 let run=0;const cum={};[...d].reverse().forEach(x=>{run=Math.round((run+x.realized)*100)/100;cum[x.date]=run});
 $("dtb").innerHTML=d.map(x=>`<tr><td><b>${x.date}</b>${x.data_source=="demo"?' <span class=mut>demo</span>':""}<td>${x.trades}<td>${x.wins}<td>${x.losses}<td class="${pc(x.realized)}">${n2(x.realized)}<td class="${pc(cum[x.date])}">${n2(cum[x.date])}<td>${x.opened}<td>${x.signals}<td>${x.blocked?chip("Day stopped","warn"):""}</tr>`).join("")||'<tr><td colspan=9 class=mut>No days saved yet</tr>';
 const t=H.trades.slice(0,300);
 $("ttb").innerHTML=t.map(x=>`<tr><td class=mut>${x.exit_time}<td><b>${x.opt}</b>${x.data_source=="demo"?' <span class=mut>demo</span>':""}<td>${x.tf||""}<td>${x.qty}<td>${n2(x.entry)}<td>${n2(x.exit)}<td class="${pc(x.pnl)}">${n2(x.pnl)}<td>${chip(x.reason||"-",x.reason=="Target"?"buy":(x.reason||"").includes("SL")?"sell":"off")}</tr>`).join("")||'<tr><td colspan=8 class=mut>No closed trades saved yet</tr>';
 $("tnote").textContent=H.trades.length>300?"Showing the latest 300 of "+H.trades.length+" trades. Use /api/history for all of them.":""}
async function loadHist(){const r=await (await fetch("/api/history?days="+$("rng").value)).json();if(r.error)throw new Error(r.error);H=r;renderHist()}
$("rng").onchange=()=>loadHist().catch(e=>{document.title="page error: "+e.message});
let lastKey=null,histTimer=null;
function renderState(s){renderAcct(s.paper);const p=s.paper,k=p.n+"|"+p.opened+"|"+p.realized;
 if(k!==lastKey){lastKey=k;clearTimeout(histTimer);histTimer=setTimeout(()=>loadHist().catch(()=>{}),1000)}}   // short delay: the database write follows the state change
let wsOK=false,wsDelay=1000;
async function load(){const s=await (await fetch("/api/state")).json();if(s.error)throw new Error(s.error);renderState(s)}
load().catch(e=>{document.title="page error: "+e.message});
setInterval(()=>{if(!wsOK)load().catch(()=>{})},3000);
setInterval(()=>loadHist().catch(()=>{}),30000);
function connectWS(){if(!["127.0.0.1","localhost"].includes(location.hostname))return;let w;try{w=new WebSocket("ws://"+location.hostname+":8051/ws")}catch(e){return}
 w.onopen=()=>{wsOK=true;wsDelay=1000};
 w.onmessage=ev=>{try{const s=JSON.parse(ev.data);if(!s.error)renderState(s)}catch(e){}};
 w.onclose=()=>{wsOK=false;setTimeout(connectWS,wsDelay=Math.min(wsDelay*2,15000))};
 w.onerror=()=>w.close()}
connectWS();
</script>"""


def _subview(page, rid, hook, extra=""):
    """Turn a standalone page (POSHTML / PNLHTML) into a tab inside the main page: its script is scoped to its own
    section and fed by the main page's single WebSocket/poll instead of opening its own connection."""
    body, js = page.split("</style>", 1)[1].split("<script>", 1)
    body = re.sub(r"^\s*<h1\b[^>]*>[^<]*</h1>", "", body, count=1)
    js = js.rsplit("</script>", 1)[0].replace("const $=id=>document.getElementById(id);", "")
    shim = ("const __emb=true,root=document.getElementById('" + rid + "'),$=id=>root.querySelector('#'+id);"
            "const WebSocket=function(){throw new Error('shared')};"
            "const fetch=(u,o)=>u==='/api/state'&&window.__S?Promise.resolve({json:async()=>window.__S}):window.fetch(u,o);")
    return body.strip(), "(function(){" + shim + "\n" + js + "\n" + extra + ("(window.__subs=window.__subs||[]).push(" + hook + ");" if hook else "") + "})();"


def subviews():
    pb, pj = _subview(POSHTML, "v-pos", "s=>renderPos(s.paper)", "window.sq=sq;")
    nb, nj = _subview(PNLHTML, "v-pnl", "renderState")
    tfs = json.dumps(list(m.TF_MAP))
    sb, sj = _subview(SETHTML.replace(",$=id=>document.getElementById(id),", ",").replace("__TFS__", tfs), "v-set", None, "window.__settingsReload=reload;")
    return ("<section id=v-pos hidden>" + pb + "</section><script>" + pj + "</script>\n"
            "<section id=v-pnl hidden>" + nb + "</section><script>" + nj + "</script>\n"
            "<section id=v-set hidden>" + sb + "</section><script>" + sj + "</script>\n" + LOGSHTML)


LOGSHTML = r"""<section id=v-logs hidden>
<div class=card><h2>Application logs (IST)</h2>
<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
<label for=logdate>Date</label><select id=logdate></select>
<button id=logrefresh>Refresh</button><button id=logdelete style="color:var(--r)">Delete all logs</button>
<span class=mut>Automatically deleted after 30 days</span></div>
<div id=logstatus class=mut role=status style="margin-top:8px"></div>
<pre id=logtext style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:65vh;overflow:auto"></pre></div>
</section><script>
(function(){
const date=document.getElementById("logdate"),text=document.getElementById("logtext"),status=document.getElementById("logstatus");
async function load(){
 try{
  const query=date.value?"?date="+encodeURIComponent(date.value):"";
  const response=await fetch("/api/logs"+query);
  const data=await response.json();
  if(response.status===404&&query){date.replaceChildren();return load()}
  if(!response.ok)throw new Error(data.error||"Could not load logs");
  date.replaceChildren(...data.days.map(d=>new Option(d,d)));
  date.value=data.date;text.textContent=data.text||"No logs for this day.";
  status.textContent=data.truncated?"Showing the last 256 KB.":"";
 }catch(e){status.textContent="Log error: "+e.message}
}
window.__logsReload=load;
date.onchange=load;document.getElementById("logrefresh").onclick=load;
document.getElementById("logdelete").onclick=async()=>{
 if(!confirm("Delete all application logs? This cannot be undone."))return;
 try{
  const response=await fetch("/api/logs/delete",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});
  const data=await response.json();if(!response.ok)throw new Error(data.error||"Could not delete logs");
  date.replaceChildren();await load();status.textContent="Deleted "+data.deleted+" daily log file(s).";
 }catch(e){status.textContent="Log error: "+e.message}
};
setInterval(()=>{if(!document.getElementById("v-logs").hidden)load()},5000);
})();
</script>"""


def start_dashboard():
    global LOGS
    LOGS = app_logs.configure(DATA_DIR / "logs")
    app_logs.logger.info("Dashboard starting")
    if AUTH.user().get("must_change"):
        print(f"[login] default sign-in: {auth.DEFAULT_USERNAME} / {auth.DEFAULT_PASSWORD} (you must change it on first login)")
    if tn is None:
        app_logs.logger.warning("Optional paper-order Telegram notifier is unavailable")
    load_config()
    S.poll_seconds = float(S.poll_seconds)
    _need = [k for k in ("strategy", "st_on", "macd_fast", "cpr_on") if not hasattr(S, k)]
    if _need or not hasattr(m.AngelClient, "find_option"):
        status["warn"] = "bb_midband_atm_signals.py is OUT OF DATE - replace it with the latest file and restart"
        print("[WARNING] " + status["warn"] + " (missing: " + ", ".join(_need or ["AngelClient.find_option"]) + ")")
    load_paper()
    db_init()
    app_logs.logger.info("Background engine starting: source=%s refresh=%.2fs", S.source, S.poll_seconds)
    threading.Thread(target=engine, daemon=True).start()
    if not IS_AZURE:
        threading.Thread(target=run_ws, daemon=True).start()
    if tn is not None:
        threading.Thread(target=summary_scheduler, daemon=True).start()


if __name__ == "__main__":
    start_dashboard()
    print("Dashboard: http://127.0.0.1:8050   (source: %s)" % S.source)
    app.run(host="127.0.0.1", port=8050, debug=False)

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
import asyncio, inspect, re, contextlib, copy, hmac, io, json, os, sqlite3, threading, time, zlib
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
import pandas as pd
from flask import Flask, jsonify, request, Response
try:
    import websockets                       # pip install websockets
except ImportError:
    websockets = None

import bb_midband_atm_signals as m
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
status = {"running": True, "msg": "starting", "updated": "-"}
client = None
FEED = None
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
    threading.Thread(target=lambda: getattr(tn, name)(*a, **kw), daemon=True).start()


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
        lt = FEED.ltp.get((af.EXCH_TYPE.get(pos["ex"], 2), af.ws_token(pos["tok"]))) if FEED else None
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
    if S.paper_enabled:
        with lock:
            paper_day_check()
    status["updated"] = datetime.now(m.IST).strftime("%H:%M:%S")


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
    while True:
        poll = max(0.2, float(S.poll_seconds))
        if FEED and status["running"]:
            with lock:
                pairs = [(w, w.timeframe or S.timeframe) for w in S.watchlist if w.enabled]
            await FEED.ensure(pairs)
        if status["running"] and (S.source != "angel" or any_market_open()):
            status["msg"] = "running" + ((" - websocket live" if FEED.connected else " - websocket connecting") if FEED else "")
            await asyncio.to_thread(cycle)
        elif status["running"]:
            status["msg"] = "market closed"
        else:
            status["msg"] = "paused"
        await asyncio.sleep(poll)          # refresh interval (live candles are already up to date from the WebSocket)


def engine():
    asyncio.run(engine_async())


# ---------------- web ----------------
app = Flask(__name__)


@app.before_request
def protect_azure_dashboard():
    if not IS_AZURE:
        return None
    password = os.getenv("PROSPER_DASHBOARD_PASSWORD", "")
    auth = request.authorization
    if not password or auth is None or auth.type.lower() != "basic" or not (
        hmac.compare_digest((auth.username or "").encode(), b"dashboard")
        and hmac.compare_digest((auth.password or "").encode(), password.encode())
    ):
        return Response("Authentication required", 401,
                        {"WWW-Authenticate": 'Basic realm="Prosper", charset="UTF-8"'})
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if request.headers.get("Sec-Fetch-Site") == "cross-site" or (
            origin and (urlsplit(origin).scheme != "https"
                        or urlsplit(origin).netloc.lower() != request.host.lower())
        ):
            return Response("Cross-origin request rejected", 403)
    return None


@app.errorhandler(Exception)
def on_error(e):
    """Always answer in JSON so the page can show the real error instead of an HTML error page."""
    import traceback
    traceback.print_exc()
    return jsonify(error=f"{type(e).__name__}: {e}"), 500


def build_state():
    with lock:
        return dict(settings={k: getattr(S, k, None) for k in UI_KEYS}, source=S.source,
                    status=status, alerts=list(alerts), paper=paper_summary(),
                    watch=[{**vars(w), "row": rows.get(w.symbol)} for w in S.watchlist])


@app.get("/api/state")                     # kept as a fallback for when the WebSocket is not available
def api_state():
    return jsonify(build_state())


# ---------------- WebSocket push (async) ----------------
WS_PORT = 8051
WS_CLIENTS = set()


def _js(o):
    """JSON fallback for numpy / pandas values."""
    if hasattr(o, "item"):
        return o.item()
    return str(o)


async def ws_handler(ws):
    """One connection per open page: send the full state at once, then keep it open for pushes."""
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


@app.post("/api/run")
def api_run():
    status["running"] = bool(request.json["running"]); return "ok"


@app.get("/")
def index():
    return Response(HTML.replace("__TFS__", json.dumps(list(m.TF_MAP))).replace("__VIEWS__", subviews()), mimetype="text/html")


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


HTML = r"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Prosper Trading Dashboard</title><style>
:root{--bg:#0e1116;--card:#171b22;--bd:#2a303a;--tx:#e6e9ee;--mut:#8b94a3;--g:#2ecc71;--r:#ff5c5c;--y:#f5c542}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:14px system-ui,sans-serif;padding:16px}
h1{font-size:18px;margin:0}.top{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.grid{display:grid;grid-template-columns:320px 1fr;gap:14px}@media(max-width:900px){.grid{grid-template-columns:1fr}}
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
.feed div{padding:8px;border-left:3px solid;margin-bottom:6px;background:#0e1116;border-radius:4px;font-size:13px}
.feed .BUY{border-color:var(--g)}.feed .SELL{border-color:var(--r)}.pos{color:var(--g)}.neg{color:var(--r)}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}.kpis .tile{background:var(--card);padding:12px 14px}.kpis .tile span{color:#7b8cff}.kpis .tile b{font-size:24px;margin-top:6px}.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-bottom:12px}.tile{background:#0e1116;border:1px solid var(--bd);border-radius:8px;padding:8px}.tile b{display:block;font-size:16px;margin-top:2px}#v-set .sgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}#v-set .f{display:flex;flex-direction:column;gap:6px}#v-set .f span{color:var(--mut);font-size:13px}#v-set .f input,#v-set .f select{width:100%;padding:9px 10px}#v-set .bar{position:sticky;bottom:0;background:var(--bg);padding:12px 0;display:flex;gap:10px;align-items:center;border-top:1px solid var(--bd)}#v-set .save{background:#6b7cff;border-color:#6b7cff;color:#fff;font-weight:600;padding:10px 18px}
.seg{display:inline-flex;gap:6px}.seg button[aria-pressed=true]{border-color:#7ea2ff;color:#7ea2ff;font-weight:600}
#wlcard{position:relative}.whead{display:flex;align-items:center;gap:10px;margin-bottom:8px}.whead h2{margin:0}#colbtn{margin-left:auto}#colall{padding:3px 10px;font-size:12px}
#colbtn[aria-expanded=true]{border-color:#7ea2ff;color:#7ea2ff}
#colmenu{position:absolute;right:14px;top:52px;z-index:5;width:min(340px,calc(100% - 28px));background:#12161d;border:1px solid var(--bd);border-radius:10px;padding:12px;box-shadow:0 8px 24px #0009}
#colmenu[hidden]{display:none}#colmenu h3{margin:10px 0 4px;font-size:11px;letter-spacing:.08em;color:var(--mut);text-transform:uppercase}#colmenu h3:first-child{margin-top:0}
.cgrid{display:grid;grid-template-columns:1fr 1fr;gap:2px 12px}.cgrid label{display:flex;align-items:center;gap:8px;padding:4px 0;cursor:pointer}.cgrid input{width:16px;height:16px;padding:0}
.presets{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px;padding-top:10px;border-top:1px solid var(--bd)}.presets button{padding:4px 10px;font-size:13px}
#wltbl th .hx{visibility:hidden;margin-left:4px;padding:0 5px;border:0;background:none;color:var(--mut);font-size:11px;line-height:18px}#wltbl th:hover .hx,#wltbl th:focus-within .hx{visibility:visible}
.tabs{display:flex;flex-wrap:wrap;gap:8px;margin-left:auto}.tabs button[aria-selected=true]{border-color:#7ea2ff;color:#7ea2ff;font-weight:600}.mut{color:var(--mut)}.dot{width:9px;height:9px;border-radius:50%;display:inline-block;margin-right:6px}
</style>
<div class=top><h1>BB Mid Band &middot; ATM Option Signals</h1><span id=src class="chip warn"></span>
<span><i class=dot id=dot></i><span id=msg class=mut></span></span><span class=mut id=upd></span><span id=warn style="color:var(--r);font-weight:600"></span>
<button id=runbtn>Pause</button><button id=togside>◀ Hide panel</button><button id=sqall style="color:var(--r)">⏹ Square off all</button><button id=reset2>Reset paper account</button><div class=tabs><button id=tab-main aria-selected=true>Dashboard</button><button id=tab-pos aria-selected=false>📌 Positions</button><button id=tab-pnl aria-selected=false>💰 P&amp;L</button><button id=tab-set aria-selected=false>⚙ Settings</button></div></div>
<div id=v-main>
<h2 style="margin:0 0 10px;font-size:20px;display:flex;align-items:center;gap:12px"><img src="data:image/png;base64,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" alt="Prosper" style="height:36px;width:auto">Trading Dashboard</h2><div class=kpis id=kpi></div>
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
<div><div class=card id=wlcard><style id=colcss></style><div class=whead><h2>Watchlist</h2><span id=colcount class=mut></span><button id=colall style="display:none">Show all columns</button><button id=colbtn aria-expanded=false aria-controls=colmenu>&#9701; Columns</button></div><div id=colmenu hidden role=group aria-label="Choose columns"></div><div style="overflow-x:auto"><table id=wltbl><thead><tr>
<th>On<th>Symbol<th>TF<th>Lots<th title="blank = default from Settings">SL<th>Target<th>Trail<th>Trail after tgt<th>Close<th>BB Mid<th>BB status<th>RSI<th>RSI status<th>Supertrend<th>MACD hist<th>ATM<th>Last signal<th></tr></thead><tbody id=wl></tbody></table></div>
<div class=mut style="font-size:12px;margin-top:8px">SL, Target, Trail and Trail after tgt per symbol: leave blank to use the Settings default (shown greyed), 0 turns it off for that symbol. Units follow the Settings choice (points or %). Changes apply to open positions too.</div>
<div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap"><input id=ns list=symlist placeholder="Symbol e.g. FINNIFTY" size=18><datalist id=symlist><option value=NIFTY><option value=BANKNIFTY><option value=FINNIFTY><option value=MIDCPNIFTY><option value=SENSEX><option value=CRUDEOIL><option value=CRUDEOILM><option value=NATURALGAS><option value=GOLD><option value=GOLDM><option value=SILVER><option value=SILVERM><option value=COPPER><option value=ZINC></datalist>
<select id=nex><option>NSE<option>BSE<option>MCX</select><select id=ntf><option value="">default TF</select><button id=add>+ Add</button><span id=wmsg style="color:var(--y);align-self:center"></span><span style="margin-left:auto;display:flex;gap:6px;align-items:center"><span class=mut>MCX trades</span><span id=mcxmode class=seg><button data-m=options>Options</button><button data-m=futures>Futures</button></span><span id=mcxfutwrap style="display:none;gap:6px;align-items:center"><span class=mut>Contract</span><span id=mcxfut class=seg><button data-c=Nearest>Nearest</button><button data-c=Next>Next month</button></span></span></span></div></div>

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
$("runbtn").onclick=async()=>{await post("/api/run",{running:$("runbtn").textContent=="Resume"});load()};
const doReset=async()=>{if(confirm("Clear all paper positions and trade history?")){await post("/api/paper",{action:"reset"});load()}};
$("sqall").onclick=async()=>{if(confirm("Square off ALL open paper positions now?")){await post("/api/paper",{action:"squareoff"});load()}};const setSide=h=>{$("side").style.display=h?"none":"";$("grid").style.gridTemplateColumns=h?"1fr":"";$("togside").textContent=h?"▶ Show panel":"◀ Hide panel";try{localStorage.setItem("hideSide",h?"1":"")}catch(e){}};
$("togside").onclick=()=>setSide($("side").style.display!=="none");
try{setSide(localStorage.getItem("hideSide")==="1")}catch(e){}
$("reset2").onclick=doReset;const VIEWS={main:"",pos:"#positions",pnl:"#pnl",set:"#settings"};
function showTab(n){for(const v in VIEWS){$("v-"+v).hidden=v!==n;$("tab-"+v).setAttribute("aria-selected",v===n)}if(n=="set"&&window.__settingsReload)window.__settingsReload();try{history.replaceState(null,"",VIEWS[n]||location.pathname)}catch(e){}}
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
function render(s){$("warn").textContent=s.status.warn||"";
 const ms=Math.max(500,Number(s.settings.poll_seconds)*1000);if(ms!=curMs){clearInterval(iv);curMs=ms;iv=setInterval(safe,ms)}
 for(const k in s.settings){const e=$(k);if(e&&!e.closest("#v-set")&&document.activeElement!==e){if(e.type=="checkbox")e.checked=s.settings[k];else e.value=s.settings[k]}}
 $("sp").innerHTML=s.watch.filter(w=>w.enabled).map(w=>{const r=w.row||{},i=r.ind||{};return `<tr><td><b>${w.symbol}</b>${w.exchange=="MCX"?" <span class=mut>MCX</span>":""}<td>${r.tf||"-"}<td>${sc(i.sig)}<td>${sc(i.bb)}<td>${sc(i.rsi)}<td>${sc(i.macd)}<td>${sc(i.st)}<td>${sc(i.cpr)}<td class=mut>${r.last||"-"}</tr>`}).join("")||'<tr><td colspan=9 class=mut>No symbols</tr>';
 document.querySelectorAll("#mcxmode button").forEach(b=>b.setAttribute("aria-pressed",b.dataset.m==s.settings.mcx_mode));
 document.querySelectorAll("#mcxfut button").forEach(b=>b.setAttribute("aria-pressed",b.dataset.c==s.settings.mcx_fut_contract));$("mcxfutwrap").style.display=s.settings.mcx_mode=="futures"?"flex":"none";
 const mw=$("macd_sw");if(mw&&document.activeElement!==mw)mw.checked=s.settings.strategy=="macd";
 if(first){first=false;seen=s.alerts.length}
 $("src").textContent=s.source.toUpperCase()+(s.source=="demo"?" DATA":" DATA");$("msg").textContent=s.status.msg;$("upd").textContent="updated "+s.status.updated;
 $("dot").style.background=s.status.msg.startsWith("running")?"var(--g)":"var(--y)";$("runbtn").textContent=s.status.running?"Pause":"Resume";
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
const safe=()=>{if(!wsOK)load().catch(e=>{$("msg").textContent="page error: "+e.message})};   // polling is only the fallback
let curMs=3000,iv=setInterval(safe,3000);safe();
function connectWS(){if(!["127.0.0.1","localhost"].includes(location.hostname))return;let w;try{w=new WebSocket("ws://"+location.hostname+":8051/ws")}catch(e){return}
 w.onopen=()=>{wsOK=true;wsDelay=1000;$("msg").textContent=""};
 w.onmessage=ev=>{try{const s=JSON.parse(ev.data);if(!s.error)render(s)}catch(e){$("msg").textContent="page error: "+e.message}};
 w.onclose=()=>{wsOK=false;setTimeout(connectWS,wsDelay=Math.min(wsDelay*2,15000))};
 w.onerror=()=>w.close()}
connectWS();
</script>"""

CSS = re.search(r"<style>(.*?)</style>", HTML, re.S).group(1)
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
            "<section id=v-set hidden>" + sb + "</section><script>" + sj + "</script>")


def start_dashboard():
    load_config()
    S.poll_seconds = float(S.poll_seconds)
    _need = [k for k in ("strategy", "st_on", "macd_fast", "cpr_on") if not hasattr(S, k)]
    if _need or not hasattr(m.AngelClient, "find_option"):
        status["warn"] = "bb_midband_atm_signals.py is OUT OF DATE - replace it with the latest file and restart"
        print("[WARNING] " + status["warn"] + " (missing: " + ", ".join(_need or ["AngelClient.find_option"]) + ")")
    load_paper()
    db_init()
    threading.Thread(target=engine, daemon=True).start()
    if not IS_AZURE:
        threading.Thread(target=run_ws, daemon=True).start()
    if tn is not None:
        threading.Thread(target=summary_scheduler, daemon=True).start()


if __name__ == "__main__":
    start_dashboard()
    print("Dashboard: http://127.0.0.1:8050   (source: %s)" % S.source)
    app.run(host="127.0.0.1", port=8050, debug=False)

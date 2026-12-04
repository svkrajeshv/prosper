import importlib
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from werkzeug.exceptions import NotFound
import pandas as pd
import app_logs
import angel_feed
import dashboard
import bb_midband_atm_signals as signals
import auth

TEST_PASSWORD = "test-password-not-a-secret"


def setUpModule():
    directory = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(directory.cleanup)
    account = auth.Auth(Path(directory.name) / "auth.json")
    with patch.dict(os.environ, {"PROSPER_ADMIN_PASSWORD": TEST_PASSWORD}):
        account.user()
    for p in (patch.object(signals, "open_signals_path", return_value=Path(directory.name) / "open.json"),
              patch.object(signals, "_open", None), patch.object(dashboard, "AUTH", account)):
        p.start()
        unittest.addModuleCleanup(p.stop)


def signed_in(client=None):
    client = client or dashboard.app.test_client()
    with client.session_transaction() as s:
        s["auth"] = dashboard.AUTH.session_data()
    return client


class LiveFeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_ticks_are_scoped_by_exchange_and_prices_expire(self):
        feed = angel_feed.LiveFeed(None, asyncio.get_running_loop())
        seed = pd.DataFrame([{"open": 100., "high": 100., "low": 100., "close": 100.}],
                            index=pd.DatetimeIndex([pd.Timestamp("2026-12-04 09:15", tz="Asia/Kolkata")]))
        for exchange in ("NSE", "MCX"):
            key = (exchange, "5m")
            feed.builders[key] = angel_feed.CandleBuilder("5m", seed, exchange)
            feed.tokmap[(angel_feed.EXCH_TYPE[exchange], "123")] = [key]
        feed.connected = True
        worker = asyncio.create_task(feed._consume())
        try:
            timestamp = int(pd.Timestamp("2026-12-04 09:16", tz="Asia/Kolkata").timestamp() * 1000)
            await feed.q.put({"exchange_type": 1, "token": "123", "last_traded_price": 12345,
                              "exchange_timestamp": timestamp})
            await asyncio.wait_for(feed.dirty.wait(), timeout=1)
            self.assertEqual(feed.df("NSE", "5m").iloc[-1].close, 123.45)
            self.assertEqual(feed.df("MCX", "5m").iloc[-1].close, 100.)
            self.assertEqual(feed.price("NSE", "123"), 123.45)
            with patch.object(angel_feed.time, "monotonic", return_value=feed.ltp_at[(1, "123")] + 11):
                self.assertIsNone(feed.price("NSE", "123"))
            feed.connected = False
            self.assertIsNone(feed.price("NSE", "123"))
        finally:
            worker.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await worker

    async def test_restored_position_subscribes_and_uses_stream_before_rest(self):
        feed = angel_feed.LiveFeed(None, asyncio.get_running_loop())
        feed.connected = True
        feed.sws = Mock()
        client = Mock()
        client.ltp.return_value = 102
        pos = {"src": "live", "ex": "NFO", "tok": "123", "opt": "OPTION", "prem": 100}
        with patch.object(dashboard, "FEED", feed), patch.object(dashboard, "client", client):
            self.assertEqual(dashboard.mark_prem(pos, 0), 102)
            feed.sws.subscribe.assert_called_once()
            feed.ltp[(2, "123")] = 104
            feed.ltp_at[(2, "123")] = angel_feed.time.monotonic()
            self.assertEqual(dashboard.mark_prem(pos, 0), 104)
            client.ltp.assert_called_once()
            feed.connected = False
            pos["mt"] = 0
            self.assertEqual(dashboard.mark_prem(pos, 0), 102)
            self.assertEqual(client.ltp.call_count, 2)


class AppServiceTests(unittest.TestCase):
    def setUp(self):
        self.env_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.env_directory.cleanup)
        self.env_file = Path(self.env_directory.name) / ".env"
        env_patch = patch.object(signals, "LOCAL_ENV_FILE", self.env_file)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_environment_credentials_work_without_config_file(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.json"
            settings = signals.Settings(source="demo")
            env = {
                "ANGEL_API_KEY": "key",
                "ANGEL_CLIENT_ID": "client",
                "ANGEL_PASSWORD": "pin",
                "ANGEL_TOTP_SECRET": "totp",
                "TG_BOT_TOKEN": "bot",
                "TG_CHAT_ID": "chat",
                "SIGNAL_SECRET": "signal",
            }
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(dashboard, "CFG", missing), \
                    patch.object(dashboard, "STATE", missing), \
                    patch.object(dashboard, "S", settings):
                dashboard.load_config()
                self.assertEqual(settings.source, "angel")
                self.assertEqual(settings.angel["client_id"], "client")
                self.assertEqual((settings.bot_token, settings.chat_id, settings.paper_secret),
                                 ("bot", "chat", "signal"))

    def test_file_settings_are_used_locally_and_environment_overrides_them(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(json.dumps({"angel_one": {
                "api_key": "old", "client_id": "client", "password": "pin", "totp_secret": "totp"
            }, "source": "angel", "telegram": {"chat_id": "local"}}), encoding="utf-8")
            settings = signals.Settings(source="demo")
            with patch.dict(os.environ, {"ANGEL_API_KEY": "new"}, clear=True), \
                    patch.object(dashboard, "CFG", config), \
                    patch.object(dashboard, "STATE", Path(directory) / "missing.json"), \
                    patch.object(dashboard, "S", settings):
                dashboard.load_config()
                self.assertEqual(settings.angel["api_key"], "new")
                self.assertEqual(settings.chat_id, "local")
                self.assertEqual(settings.source, "angel")

    def test_dotenv_credentials_work_for_dashboard_and_signal_script(self):
        self.env_file.write_text(
            'ANGEL_API_KEY="file-key"\nANGEL_CLIENT_ID="client"\n'
            'ANGEL_PASSWORD="p@ss # ${literal}"\nANGEL_TOTP_SECRET="totp"\n'
            'TG_BOT_TOKEN="bot"\nTG_CHAT_ID="chat"\nSIGNAL_SECRET="signal"\n',
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(json.dumps({
                "watchlist": [{"symbol": "NIFTY"}], "source": "angel"
            }), encoding="utf-8")
            with patch.dict(os.environ, {"ANGEL_API_KEY": "process-key"}, clear=True):
                settings = signals.load_settings(config)
                self.assertEqual(settings.angel["api_key"], "process-key")
                self.assertEqual(settings.angel["password"], "p@ss # ${literal}")
                self.assertEqual((settings.bot_token, settings.chat_id, settings.paper_secret),
                                 ("bot", "chat", "signal"))

            settings = signals.Settings(source="demo")
            with patch.dict(os.environ, {}, clear=True), \
                    patch.object(dashboard, "CFG", config), \
                    patch.object(dashboard, "STATE", Path(directory) / "missing.json"), \
                    patch.object(dashboard, "S", settings):
                dashboard.load_config()
                self.assertEqual(settings.source, "angel")
                self.assertEqual(settings.angel["api_key"], "file-key")
                self.assertEqual(settings.angel["password"], "p@ss # ${literal}")
                self.assertEqual((settings.bot_token, settings.chat_id, settings.paper_secret),
                                 ("bot", "chat", "signal"))

    def test_persistent_directory_is_selected_for_azure_and_overridable(self):
        with patch.dict(os.environ, {"WEBSITE_INSTANCE_ID": "instance"}, clear=True):
            self.assertEqual(signals.data_directory(), Path("/home/prosper"))
        with patch.dict(os.environ, {"PROSPER_DATA_DIR": "custom"}, clear=True):
            self.assertEqual(signals.data_directory(), Path("custom"))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(signals.data_directory(), Path("."))

    def test_login_protects_pages_apis_and_cross_origin_writes(self):
        client = dashboard.app.test_client()
        self.assertEqual(client.get("/api/state").status_code, 401)
        self.assertEqual(client.get("/api/v1/state").status_code, 401)
        page = client.get("/settings")
        self.assertEqual((page.status_code, page.headers["Location"]), (302, "/login?next=%2Fsettings"))
        self.assertEqual(client.post("/login", data={"username": "admin", "password": "wrong"}).status_code, 401)
        ok = client.post("/login", data={"username": "ADMIN", "password": TEST_PASSWORD, "next": "//evil.example"})
        self.assertEqual((ok.status_code, ok.headers["Location"]), (302, "/"))
        self.assertIn("👤 admin", client.get("/").get_data(as_text=True))
        # An unknown paper action is a harmless state-changing request: it is accepted but does nothing.
        with patch.object(dashboard, "IS_AZURE", True):
            for origin, code in (("https://evil.example", 403), ("http://localhost", 403),
                                 ("https://localhost", 200)):
                response = client.post("/api/paper", json={"action": "none"}, headers={"Origin": origin},
                                       base_url="https://localhost")
                self.assertEqual(response.status_code, code, origin)
        self.assertEqual(client.post("/logout").status_code, 302)
        self.assertEqual(client.get("/api/state").status_code, 401)

    def test_login_is_throttled_after_repeated_failures(self):
        client = dashboard.app.test_client()
        with patch.dict(dashboard.AUTH._failures, clear=True):
            for _ in range(auth.LOGIN_FAILURES):
                client.post("/login", data={"username": "admin", "password": "wrong"})
            locked = client.post("/login", data={"username": "admin", "password": TEST_PASSWORD})
            self.assertEqual(locked.status_code, 429)

    def test_default_password_must_be_changed_and_change_signs_out_other_sessions(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            account = auth.Auth(Path(directory) / "auth.json")
            with patch.object(dashboard, "AUTH", account):
                client, other = dashboard.app.test_client(), signed_in()
                client.post("/login", data={"username": "admin", "password": auth.DEFAULT_PASSWORD})
                self.assertEqual(client.get("/").headers["Location"], "/account")
                self.assertEqual(client.get("/api/state").status_code, 403)
                weak = client.post("/account", data={"current": auth.DEFAULT_PASSWORD,
                                                     "password": auth.DEFAULT_PASSWORD, "confirm": auth.DEFAULT_PASSWORD})
                self.assertEqual(weak.status_code, 400)
                client.post("/account", data={"current": auth.DEFAULT_PASSWORD,
                                              "password": "new-secret-1", "confirm": "new-secret-1"})
                self.assertEqual(client.get("/api/state").status_code, 200)
                self.assertEqual(other.get("/api/state").status_code, 401)
                self.assertNotIn(b"new-secret-1", account.path.read_bytes())

    def test_password_reset_code_is_sent_to_telegram(self):
        sent = []
        client = dashboard.app.test_client()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            account = auth.Auth(Path(directory) / "auth.json")
            with patch.object(dashboard, "AUTH", account), \
                    patch.object(signals, "send_telegram", side_effect=lambda s, text: sent.append(text) or True):
                self.assertEqual(client.post("/forgot", data={"username": "nobody"}).status_code, 302)
                self.assertEqual(sent, [])
                client.post("/forgot", data={"username": "admin"})
                code = sent[0].split(": ")[1][:6]
                self.assertEqual(client.post("/forgot", data={"username": "admin"}).status_code, 400)   # resend cooldown
                bad = client.post("/reset", data={"code": "x" + code[1:], "password": "reset-pass-1",
                                                  "confirm": "reset-pass-1"})
                self.assertEqual(bad.status_code, 400)
                done = client.post("/reset", data={"code": code, "password": "reset-pass-1", "confirm": "reset-pass-1"})
                self.assertEqual(done.headers["Location"], "/")
                self.assertEqual(client.get("/api/state").status_code, 200)
                again = client.post("/reset", data={"code": code, "password": "other-pass-2", "confirm": "other-pass-2"})
                self.assertEqual(again.status_code, 400)                                   # codes are single use
                self.assertTrue(account.check_password("reset-pass-1"))

    def test_websocket_requires_a_valid_session_cookie(self):
        client = signed_in()
        cookie = client.get_cookie("prosper_session").value

        class FakeWS:
            def __init__(self, header):
                self.request = type("R", (), {"headers": {"Cookie": header}})()

        self.assertIsNotNone(dashboard.ws_session(FakeWS("prosper_session=" + cookie)))
        self.assertIsNone(dashboard.ws_session(FakeWS("prosper_session=" + cookie[:-2] + "xx")))
        self.assertIsNone(dashboard.ws_session(FakeWS("")))

    def test_azure_wsgi_entry_point_requires_password_and_initializes(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(dashboard, "AUTH", auth.Auth(Path(directory) / "auth.json", is_azure=True)):
            with patch.dict(os.environ, {"WEBSITE_INSTANCE_ID": "instance"}, clear=True):
                with self.assertRaisesRegex(RuntimeError, "PROSPER_ADMIN_PASSWORD"):
                    importlib.import_module("app")
                with self.assertRaisesRegex(RuntimeError, "PROSPER_ADMIN_PASSWORD"):
                    dashboard.AUTH.user()            # no published default password on Azure
            with patch.dict(os.environ, {
                "WEBSITE_INSTANCE_ID": "instance", "PROSPER_ADMIN_PASSWORD": "test-azure-pass"
            }, clear=True), patch.object(dashboard, "start_dashboard") as start:
                importlib.import_module("app")
                start.assert_called_once_with()
                self.assertFalse(dashboard.AUTH.user()["must_change"])

    def test_tab_headings_are_hidden_without_changing_standalone_pages(self):
        client = signed_in()
        html = client.get("/").get_data(as_text=True)
        self.assertIn("<h1>Prosper</h1>", html)
        for heading in ("Positions", "P&amp;L", "Settings"):
            self.assertNotIn(f'<h1 style="margin-bottom:14px">{heading}</h1>', html)
        for route, heading in (("/positions", "Positions"), ("/pnl", "P&amp;L"), ("/settings", "Settings")):
            self.assertIn(f'<h1 style="margin-bottom:14px">{heading}</h1>',
                          client.get(route).get_data(as_text=True))

    def test_unknown_paths_are_404_and_not_logged_as_errors(self):
        client = signed_in()
        with patch.object(dashboard.app_logs.logger, "error") as log_error:
            for path in ("/wp-login.php", "/.env", "/api/nope"):
                self.assertEqual(client.get(path).status_code, 404, path)
            self.assertEqual(client.get("/api/nope").get_json(), {"error": NotFound.description})
            self.assertEqual(client.delete("/api/state").status_code, 405)
            self.assertIn(client.get("/favicon.ico").status_code, (200, 204))
        log_error.assert_not_called()

    def test_react_app_is_served_at_app_with_page_fallback(self):
        client = signed_in()
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory) / "dist"
            with patch.object(dashboard, "FRONTEND_DIST", dist):
                response = client.get("/app/")
                self.assertEqual(response.status_code, 404)
                self.assertIn("npm run build", response.get_data(as_text=True))

                (dist / "assets").mkdir(parents=True)
                (dist / "index.html").write_text("<div id=root></div>", encoding="utf-8")
                (dist / "assets" / "app-123.js").write_text("console.log(1)", encoding="utf-8")
                (Path(directory) / "secret.txt").write_text("private", encoding="utf-8")
                for path in ("/app", "/app/", "/app/positions", "/app/..%2fsecret.txt"):
                    response = client.get(path)
                    self.assertEqual((response.status_code, response.get_data(as_text=True)),
                                     (200, "<div id=root></div>"), path)
                    self.assertEqual(response.headers["Cache-Control"], "no-cache")
                    response.close()
                response = client.get("/app/assets/app-123.js")
                self.assertEqual((response.status_code, response.get_data(as_text=True)), (200, "console.log(1)"))
                self.assertIn("max-age=31536000", response.headers["Cache-Control"])
                response.close()
                self.assertEqual(client.get("/app/assets/missing.js").status_code, 404)


class ApplicationLogTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.logs = app_logs.DailyLogs(Path(self.directory.name) / "logs")
        app_logs.logger.addHandler(self.logs)
        self.addCleanup(app_logs.logger.removeHandler, self.logs)
        self.addCleanup(self.logs.close)

    def test_log_write_cleanup_and_delete_preserve_unrelated_files(self):
        now = datetime.now(app_logs.IST).date()
        old = now - timedelta(days=30)
        recent = now - timedelta(days=29)
        for day in (old, recent):
            folder = self.logs.directory / day.isoformat()
            folder.mkdir(parents=True)
            (folder / "app.log").write_text("entry\n", encoding="utf-8")
        other = self.logs.directory / old.isoformat() / "other.txt"
        other.write_text("keep", encoding="utf-8")
        with self.assertLogs("prosper", level="INFO") as captured:
            app_logs.logger.info("Signal detected")
        # assertLogs replaces handlers temporarily, so write through the real handler too.
        self.logs.handle(captured.records[0])
        text, truncated = self.logs.read(now.isoformat())
        self.assertIn("Signal detected", text)
        self.assertIn("IST", text)
        self.assertFalse(truncated)
        self.assertEqual(self.logs.cleanup(), 1)
        self.assertEqual(self.logs.days(), [now.isoformat(), recent.isoformat()])
        self.assertTrue(other.exists())
        self.assertEqual(self.logs.delete(), 2)
        self.assertEqual(self.logs.days(), [])
        self.assertTrue(other.exists())
        self.logs.handle(captured.records[0])
        self.assertEqual(self.logs.days(), [now.isoformat()])

    def test_log_api_restricts_paths_and_deletion(self):
        app_logs.logger.setLevel("INFO")
        app_logs.logger.info("Test background event")
        with patch.object(dashboard, "LOGS", self.logs):
            client = signed_in()
            response = client.get("/api/logs")
            self.assertEqual(response.status_code, 200)
            self.assertIn("Test background event", response.json["text"])
            self.assertEqual(client.get("/api/logs?date=..%2Fconfig.json").status_code, 404)
            self.assertEqual(client.post("/api/logs/delete").status_code, 403)
            self.assertEqual(client.post("/api/logs/delete", json={},
                                         headers={"Origin": "https://evil.example"}).status_code, 403)
            response = client.post("/api/logs/delete", json={})
            self.assertEqual(response.json["deleted"], 1)
            empty = client.get("/api/logs").json
            self.assertEqual(empty["date"], datetime.now(app_logs.IST).date().isoformat())
            self.assertEqual(empty["text"], "")
            self.assertEqual(len(empty["days"]), app_logs.RETENTION_DAYS)
            self.assertIn(b'id=tab-logs', client.get("/").data)

    def test_log_dates_default_to_today_and_allow_empty_or_existing_days(self):
        today = datetime.now(app_logs.IST).date()
        yesterday = (today - timedelta(days=1)).isoformat()
        folder = self.logs.directory / yesterday
        folder.mkdir(parents=True)
        (folder / "app.log").write_text("Earlier event\n", encoding="utf-8")
        with patch.object(dashboard, "LOGS", self.logs):
            client = signed_in()
            default = client.get("/api/logs").json
            self.assertEqual(default["date"], today.isoformat())
            self.assertEqual(default["days"][0], today.isoformat())
            self.assertEqual(default["text"], "")
            self.assertIn(yesterday, default["days"])
            self.assertEqual(client.get("/api/logs", query_string={"date": yesterday}).json["text"].strip(),
                             "Earlier event")
            empty_day = (today - timedelta(days=2)).isoformat()
            empty = client.get("/api/logs", query_string={"date": empty_day}).json
            self.assertEqual((empty["date"], empty["text"]), (empty_day, ""))

    def test_telegram_failure_does_not_log_credentials(self):
        app_logs.logger.setLevel("INFO")
        settings = signals.Settings(bot_token="secret-token", chat_id="secret-chat")
        with patch.object(signals.requests, "post",
                          side_effect=requests.ConnectionError("https://example/secret-token")):
            signals.send_telegram(settings, "signal")
        text, _ = self.logs.read(datetime.now(app_logs.IST).date().isoformat())
        self.assertIn("ConnectionError", text)
        self.assertNotIn("secret-token", text)
        self.assertNotIn("secret-chat", text)

    def test_signal_log_records_candle_once(self):
        app_logs.logger.setLevel("INFO")
        candles = pd.DataFrame(
            [{"buy": False, "sell": True, "close": 100.0, "atm_strike": 100},
             {"buy": False, "sell": False, "close": 101.0, "atm_strike": 100}],
            index=pd.to_datetime(["2026-11-30 20:03", "2026-11-30 20:06"]),
        )
        settings = signals.Settings(send_on="closed", alerts_on=False, tg_on=False, paper_on=False)
        with patch.dict(signals._sent, {}, clear=True):
            signals.process_latest(candles, settings, signals.WatchItem("TEST"), "3m", "TEST")
            signals.process_latest(candles, settings, signals.WatchItem("TEST"), "3m", "TEST")
        text, _ = self.logs.read(datetime.now(app_logs.IST).date().isoformat())
        self.assertIn("candle_start=2026-11-30 20:03:00 mode=closed", text)
        self.assertEqual(text.count("Signal detected"), 1)

    def test_telegram_signal_message_format_and_deduplication(self):
        examples = [
            ("CRUDEOILM", True, 7850, "2026-11-30 14:21:00", "macd",
             "BUY SIGNAL\nCRUDEOILM\nOption: CRUDEOILM7850CE\nTime: 2026-11-30 14:21:00"),
            ("SENSEX", False, 84500, "2026-11-30 14:21:00", "bb",
             "SELL SIGNAL\nSENSEX\nOption: SENSEX84500PE\nTime: 2026-11-30 14:21:00"),
            ("NIFTY", True, 25950, "2026-11-30 14:15:00", "bb",
             "BUY SIGNAL\nNIFTY\nOption: NIFTY25950CE\nTime: 2026-11-30 14:15:00"),
        ]
        for symbol, buy, strike, timestamp, strategy, expected in examples:
            with self.subTest(symbol=symbol), patch.dict(signals._sent, {}, clear=True), \
                    patch.object(signals, "send_telegram") as send:
                candles = pd.DataFrame(
                    [{"buy": buy, "sell": not buy, "close": float(strike), "atm_strike": strike},
                     {"buy": False, "sell": False, "close": float(strike), "atm_strike": strike}],
                    index=[pd.Timestamp(timestamp), pd.Timestamp(timestamp) + pd.Timedelta(minutes=1)],
                )
                settings = signals.Settings(send_on="closed", strategy=strategy,
                                            alerts_on=False, tg_on=True, paper_on=False)
                item = signals.WatchItem(symbol)
                signals.process_latest(candles, settings, item, "1m", symbol)
                signals.process_latest(candles, settings, item, "1m", symbol)
                send.assert_called_once_with(settings, expected)


def _bars(rows):
    """rows: (time, side or '', exit flag) per closed candle; a forming candle is appended (closed mode)."""
    data = [{"buy": sd == "BUY", "sell": sd == "SELL", "close": 100.0, "atm_strike": strike,
             "x_long": x == "long", "x_short": x == "short",
             "x_why_l": "MACD light bars" if x == "long" else "", "x_why_s": "Supertrend flip" if x == "short" else ""}
            for _, sd, x, strike in rows]
    idx = [pd.Timestamp(t) for t, *_ in rows]
    data.append({**data[-1], "buy": False, "sell": False, "x_long": False, "x_short": False})
    idx.append(idx[-1] + pd.Timedelta(minutes=3))
    return pd.DataFrame(data, index=idx)


class TelegramExitTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "open.json"
        for p in (patch.object(signals, "open_signals_path", return_value=self.path),
                  patch.object(signals, "_open", None), patch.dict(signals._sent, {}, clear=True),
                  patch.dict(signals._exit_retry_at, {}, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.settings = signals.Settings(send_on="closed", alerts_on=False, tg_on=True, paper_on=False)
        self.sent = []
        self.result = True
        send = patch.object(signals, "send_telegram", side_effect=lambda s, msg: self.sent.append(msg) or self.result)
        send.start()
        self.addCleanup(send.stop)

    def run_bars(self, item, rows, tf="3m"):
        for n in range(1, len(rows) + 1):
            signals.process_latest(_bars(rows[:n]), self.settings, item, tf, item.symbol)

    def test_opposite_signal_exits_exact_option_without_touching_other_index(self):
        nifty, sensex = signals.WatchItem("NIFTY"), signals.WatchItem("SENSEX", exchange="BSE")
        self.run_bars(nifty, [("2026-12-04 09:57", "BUY", "", 25500)])
        self.run_bars(sensex, [("2026-12-04 09:57", "SELL", "", 83000),
                               ("2026-12-04 10:00", "", "", 83100),
                               ("2026-12-04 10:03", "BUY", "", 83200)])
        self.assertEqual(self.sent, [
            "BUY SIGNAL\nNIFTY\nOption: NIFTY25500CE\nTime: 2026-12-04 09:57:00",
            "SELL SIGNAL\nSENSEX\nOption: SENSEX83000PE\nTime: 2026-12-04 09:57:00",
            "SELL EXIT\nSENSEX\nOption: SENSEX83000PE\nTime: 2026-12-04 10:03:00",
            "BUY SIGNAL\nSENSEX\nOption: SENSEX83200CE\nTime: 2026-12-04 10:03:00",
        ])
        self.assertEqual(sorted((x["symbol"], x["option"]) for x in signals.open_signals()),
                         [("NIFTY", "NIFTY25500CE"), ("SENSEX", "SENSEX83200CE")])

    def test_strategy_exit_is_sent_once_and_survives_restart(self):
        item = signals.WatchItem("CRUDEOILM", exchange="MCX")
        rows = [("2026-12-04 09:57", "SELL", "", 7850), ("2026-12-04 10:00", "", "long", 7850)]
        self.run_bars(item, rows)
        self.assertEqual(len(self.sent), 1)                 # a long-exit flag never closes a SELL
        signals._open = None                                # simulate an app restart
        rows.append(("2026-12-04 10:03", "", "short", 7850))
        signals.process_latest(_bars(rows), self.settings, item, "3m", "CRUDEOILM")
        signals.process_latest(_bars(rows), self.settings, item, "3m", "CRUDEOILM")
        self.assertEqual(self.sent[1:], ["SELL EXIT\nCRUDEOILM\nOption: CRUDEOILM7850PE\nTime: 2026-12-04 10:03:00"])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {})

    def test_failed_exit_is_retried_with_its_trigger_time(self):
        item = signals.WatchItem("NIFTY")
        rows = [("2026-12-04 09:57", "BUY", "", 25500), ("2026-12-04 10:00", "SELL", "", 25450)]
        self.run_bars(item, rows[:1])
        self.result = False
        signals.process_latest(_bars(rows), self.settings, item, "3m", "NIFTY")
        signals.process_latest(_bars(rows), self.settings, item, "3m", "NIFTY")   # inside the retry back-off
        self.assertEqual(self.sent.count("BUY EXIT\nNIFTY\nOption: NIFTY25500CE\nTime: 2026-12-04 10:00:00"), 1)
        self.result = True
        signals._exit_retry_at.clear()
        rows.append(("2026-12-04 10:03", "", "", 25450))
        signals.process_latest(_bars(rows), self.settings, item, "3m", "NIFTY")
        self.assertEqual(self.sent[-1], "BUY EXIT\nNIFTY\nOption: NIFTY25500CE\nTime: 2026-12-04 10:00:00")
        self.assertEqual(signals.open_signals(), [])        # the 10:00 SELL never reached Telegram, so no EXIT is owed

    def test_square_off_only_exits_due_market(self):
        self.run_bars(signals.WatchItem("NIFTY"), [("2026-12-04 15:00", "BUY", "", 25500)])
        self.run_bars(signals.WatchItem("CRUDEOILM", exchange="MCX"), [("2026-12-04 15:00", "SELL", "", 7850)])
        signals.square_off_signals(self.settings, lambda exch, t: exch != "MCX", "2026-12-04 15:15:00")
        self.assertEqual(self.sent[-1], "BUY EXIT\nNIFTY\nOption: NIFTY25500CE\nTime: 2026-12-04 15:15:00")
        self.assertEqual([x["option"] for x in signals.open_signals()], ["CRUDEOILM7850PE"])


if __name__ == "__main__":
    unittest.main()

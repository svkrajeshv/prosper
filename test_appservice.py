import base64
import importlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import requests
from werkzeug.exceptions import NotFound
import pandas as pd
import app_logs
import dashboard
import bb_midband_atm_signals as signals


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

    def test_azure_authentication_and_cross_origin_protection(self):
        password = "test-password-not-a-secret"
        token = base64.b64encode(("dashboard:" + password).encode()).decode()
        headers = {"Authorization": "Basic " + token}
        with patch.object(dashboard, "IS_AZURE", True), \
                patch.dict(os.environ, {"PROSPER_DASHBOARD_PASSWORD": password}, clear=True):
            client = dashboard.app.test_client()
            self.assertEqual(client.get("/api/state").status_code, 401)
            self.assertEqual(client.get("/api/state", headers=headers).status_code, 200)
            # An unknown paper action is a harmless state-changing request: it is accepted but does nothing.
            response = client.post("/api/paper", json={"action": "none"},
                                   headers={**headers, "Origin": "https://evil.example"},
                                   base_url="https://prosper.example")
            self.assertEqual(response.status_code, 403)
            response = client.post("/api/paper", json={"action": "none"},
                                   headers={**headers, "Origin": "https://prosper.example"},
                                   base_url="https://prosper.example")
            self.assertEqual(response.status_code, 200)
        with patch.object(dashboard, "IS_AZURE", False):
            self.assertEqual(dashboard.app.test_client().get("/api/state").status_code, 200)

    def test_azure_wsgi_entry_point_requires_password_and_initializes(self):
        with patch.dict(os.environ, {"WEBSITE_INSTANCE_ID": "instance"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "PROSPER_DASHBOARD_PASSWORD"):
                importlib.import_module("app")
        with patch.dict(os.environ, {
            "WEBSITE_INSTANCE_ID": "instance", "PROSPER_DASHBOARD_PASSWORD": "test"
        }, clear=True), patch.object(dashboard, "start_dashboard") as start:
            importlib.import_module("app")
            start.assert_called_once_with()

    def test_tab_headings_are_hidden_without_changing_standalone_pages(self):
        client = dashboard.app.test_client()
        html = client.get("/").get_data(as_text=True)
        self.assertIn("<h1>Prosper</h1>", html)
        for heading in ("Positions", "P&amp;L", "Settings"):
            self.assertNotIn(f'<h1 style="margin-bottom:14px">{heading}</h1>', html)
        for route, heading in (("/positions", "Positions"), ("/pnl", "P&amp;L"), ("/settings", "Settings")):
            self.assertIn(f'<h1 style="margin-bottom:14px">{heading}</h1>',
                          client.get(route).get_data(as_text=True))

    def test_unknown_paths_are_404_and_not_logged_as_errors(self):
        client = dashboard.app.test_client()
        with patch.object(dashboard.app_logs.logger, "error") as log_error:
            for path in ("/wp-login.php", "/.env", "/api/nope"):
                self.assertEqual(client.get(path).status_code, 404, path)
            self.assertEqual(client.get("/api/nope").get_json(), {"error": NotFound.description})
            self.assertEqual(client.delete("/api/state").status_code, 405)
            self.assertIn(client.get("/favicon.ico").status_code, (200, 204))
        log_error.assert_not_called()

    def test_react_app_is_served_at_app_with_page_fallback(self):
        client = dashboard.app.test_client()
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
            client = dashboard.app.test_client()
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
            client = dashboard.app.test_client()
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


if __name__ == "__main__":
    unittest.main()

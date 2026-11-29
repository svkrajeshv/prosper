import base64
import importlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
            response = client.post("/api/run", json={"running": True},
                                   headers={**headers, "Origin": "https://evil.example"},
                                   base_url="https://prosper.example")
            self.assertEqual(response.status_code, 403)
            response = client.post("/api/run", json={"running": True},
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


if __name__ == "__main__":
    unittest.main()

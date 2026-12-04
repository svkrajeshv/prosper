"""Contract tests: /api/v1 responses must match docs/openapi.yaml.

Run:  python -m pip install -r requirements-dev.txt
      python -m unittest test_api_v1
"""
import copy
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

import auth
import bb_midband_atm_signals as signals
import dashboard

SPEC = yaml.safe_load(Path(__file__).with_name("docs").joinpath("openapi.yaml").read_text(encoding="utf-8"))
REGISTRY = Registry().with_resource(
    "urn:prosper", Resource.from_contents({**SPEC, "$id": "urn:prosper"}, default_specification=DRAFT202012))
SAME_ORIGIN = {"Origin": "http://localhost"}


def schema_errors(name, instance):
    validator = Draft202012Validator({"$ref": f"urn:prosper#/components/schemas/{name}"}, registry=REGISTRY)
    return [f"{list(e.absolute_path)}: {e.message}" for e in validator.iter_errors(instance)]


class ApiV1Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = Path(directory.name)
        settings = copy.deepcopy(dashboard.S)
        settings.source = "demo"
        settings.watchlist = [signals.WatchItem("NIFTY"), signals.WatchItem("BANKNIFTY", timeframe="15m")]
        for w in settings.watchlist:
            w.enabled, w.lots = True, 0
        for p in (patch.object(dashboard, "S", settings),
                  patch.object(dashboard, "STATE", data / "dashboard_state.json"),
                  patch.object(dashboard, "PAPER", data / "paper_state.json"),
                  patch.object(dashboard, "DB", data / "trade_history.db"),
                  patch.object(dashboard, "IS_AZURE", False),
                  patch.object(dashboard, "LOGS", None),
                  patch.object(dashboard, "alerts", deque(maxlen=100)),
                  patch.dict(dashboard.P, dashboard.fresh(), clear=True),
                  patch.dict(dashboard.rows, clear=True),
                  patch.dict(dashboard.status, {"msg": "test", "updated": "-"}, clear=True),
                  patch.dict(dashboard._ptrade, clear=True),
                  patch.dict(dashboard._xdone, clear=True),
                  patch.object(dashboard, "AUTH", auth.Auth(data / "auth.json")),
                  patch.dict("os.environ", {"PROSPER_ADMIN_PASSWORD": "test-password-not-a-secret"})):
            p.start()
            self.addCleanup(p.stop)
        dashboard.db_init()
        self.client = dashboard.app.test_client()
        with self.client.session_transaction() as s:
            s["auth"] = dashboard.AUTH.session_data()

    def assertMatches(self, schema, instance):
        self.assertEqual(schema_errors(schema, instance), [])

    def assertProblem(self, response, status):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.mimetype, "application/problem+json")
        self.assertMatches("Problem", response.get_json())
        return response.get_json()

    def open_position(self):
        for _ in range(300):
            dashboard.cycle()
            if dashboard.P["pos"]:
                return next(iter(dashboard.P["pos"]))
        self.fail("demo data opened no paper position")

    def test_implemented_routes_match_the_spec(self):
        documented = {(method.upper(), path) for path, item in SPEC["paths"].items()
                      for method in item if method in ("get", "post", "put", "patch", "delete")}
        implemented = {(method, rule.rule.replace("<", "{").replace(">", "}"))
                       for rule in dashboard.app.url_map.iter_rules() if rule.rule.startswith("/api/v1/")
                       for method in rule.methods - {"HEAD", "OPTIONS"}}
        self.assertEqual(implemented, documented)

    def test_read_responses_match_the_spec(self):
        self.assertMatches("State", self.client.get("/api/v1/state").get_json())   # before the first cycle
        self.open_position()
        for path, schema in (("/api/v1/state", "State"), ("/api/v1/settings", "Settings"),
                             ("/api/v1/paper", "PaperSummary"), ("/api/v1/engine", "EngineStatus"),
                             ("/api/v1/meta", "Meta"), ("/api/v1/history?days=5", "History")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertMatches(schema, response.get_json())
        for item in self.client.get("/api/v1/watchlist").get_json():
            self.assertMatches("WatchEntry", item)
        alerts = self.client.get("/api/v1/alerts").get_json()
        self.assertTrue(alerts)
        for alert in alerts:
            self.assertMatches("Alert", alert)
        paper = self.client.post("/api/v1/paper/close-all", headers=SAME_ORIGIN).get_json()
        self.assertTrue(paper["trades"])
        self.assertMatches("PaperSummary", paper)
        self.assertMatches("History", self.client.get("/api/v1/history").get_json())

    def test_settings_update_is_validated_and_all_or_nothing(self):
        response = self.client.patch("/api/v1/settings", headers=SAME_ORIGIN,
                                     json={"timeframe": "15m", "win_start": "9:5", "poll_seconds": 0.1,
                                           "use_rsi": True, "squareoff": ""})
        self.assertEqual(response.status_code, 200)
        self.assertMatches("Settings", response.get_json())
        self.assertEqual((dashboard.S.timeframe, dashboard.S.win_start, dashboard.S.poll_seconds,
                          dashboard.S.use_rsi, dashboard.S.squareoff), ("15m", "09:05", 0.2, True, ""))
        self.assertIn('"timeframe": "15m"', dashboard.STATE.read_text(encoding="utf-8"))

        problem = self.assertProblem(self.client.patch(
            "/api/v1/settings", headers=SAME_ORIGIN,
            json={"timeframe": "5m", "lots": -1, "use_rsi": "yes", "win_end": "25:00", "bot_token": "x"}), 422)
        self.assertEqual(set(problem["errors"]), {"lots", "use_rsi", "win_end", "bot_token"})
        self.assertEqual((dashboard.S.timeframe, dashboard.S.use_rsi), ("15m", True))
        self.assertProblem(self.client.patch("/api/v1/settings", headers=SAME_ORIGIN, json={}), 422)
        self.assertProblem(self.client.patch("/api/v1/settings", headers=SAME_ORIGIN, data="timeframe=5m"), 422)

    def test_watchlist_add_update_and_remove(self):
        response = self.client.post("/api/v1/watchlist", headers=SAME_ORIGIN,
                                    json={"symbol": " finnifty ", "timeframe": "15m"})
        self.assertEqual(response.status_code, 201)
        self.assertMatches("WatchItem", response.get_json())
        self.assertEqual((response.get_json()["symbol"], response.get_json()["exchange"]), ("FINNIFTY", "NSE"))
        self.assertProblem(self.client.post("/api/v1/watchlist", headers=SAME_ORIGIN,
                                            json={"symbol": "FINNIFTY"}), 409)
        problem = self.assertProblem(self.client.post("/api/v1/watchlist", headers=SAME_ORIGIN,
                                                      json={"symbol": "", "exchange": "NYSE"}), 422)
        self.assertEqual(set(problem["errors"]), {"symbol", "exchange"})

        response = self.client.patch("/api/v1/watchlist/finnifty", headers=SAME_ORIGIN,
                                     json={"enabled": False, "lots": 2, "sl": 15, "tgt": None})
        self.assertEqual(response.status_code, 200)
        item = response.get_json()
        self.assertMatches("WatchItem", item)
        self.assertEqual((item["enabled"], item["lots"], item["sl"], item["tgt"]), (False, 2, 15.0, None))
        self.assertProblem(self.client.patch("/api/v1/watchlist/FINNIFTY", headers=SAME_ORIGIN,
                                             json={"enabled": "no"}), 422)
        self.assertProblem(self.client.patch("/api/v1/watchlist/NOPE", headers=SAME_ORIGIN,
                                             json={"enabled": True}), 404)

        self.assertEqual(self.client.delete("/api/v1/watchlist/FINNIFTY", headers=SAME_ORIGIN).status_code, 204)
        self.assertNotIn("FINNIFTY", [w.symbol for w in dashboard.S.watchlist])
        self.assertProblem(self.client.delete("/api/v1/watchlist/FINNIFTY", headers=SAME_ORIGIN), 404)

    def test_paper_position_close_and_reset(self):
        key = self.open_position()
        url = "/api/v1/paper/positions/" + key.replace("|", "%7C") + "/close"
        response = self.client.post(url, headers=SAME_ORIGIN)
        self.assertEqual(response.status_code, 200)
        paper = response.get_json()
        self.assertNotIn(key, dashboard.P["pos"])
        self.assertEqual(paper["trades"][0]["reason"], "Manual square-off")
        self.assertProblem(self.client.post(url, headers=SAME_ORIGIN), 404)

        paper = self.client.post("/api/v1/paper/reset", headers=SAME_ORIGIN).get_json()
        self.assertEqual((paper["n"], paper["pos"], paper["realized"]), (0, [], 0.0))

    def test_cross_origin_writes_are_rejected(self):
        key = self.open_position()
        timeframe = dashboard.S.timeframe
        for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            with self.subTest(headers=headers):
                self.assertProblem(self.client.post("/api/v1/paper/reset", headers=headers), 403)
                self.assertProblem(self.client.patch("/api/v1/settings", headers=headers, json={"timeframe": "1h"}), 403)
        self.assertIn(key, dashboard.P["pos"])
        self.assertEqual(dashboard.S.timeframe, timeframe)
        self.assertEqual(self.client.get("/api/v1/state", headers={"Origin": "https://evil.example"}).status_code, 200)

    def test_errors_are_problem_details(self):
        self.assertProblem(self.client.get("/api/v1/nope"), 404)
        self.assertProblem(self.client.put("/api/v1/engine", headers=SAME_ORIGIN, json={}), 405)
        self.assertProblem(self.client.delete("/api/v1/settings", headers=SAME_ORIGIN), 405)
        self.assertProblem(self.client.get("/api/v1/logs"), 503)
        self.assertProblem(self.client.delete("/api/v1/logs", headers=SAME_ORIGIN), 503)


if __name__ == "__main__":
    unittest.main()

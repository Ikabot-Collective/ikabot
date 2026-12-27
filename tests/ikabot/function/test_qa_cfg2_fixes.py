import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.helpers.tui.components import tui_form as real_tui_form


class TestGetStatusFixes(unittest.TestCase):
    def test_save_and_load_cache_utf8_under_cp1252_subprocess(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = os.path.join(tmpdir, "status_cache.json")
            city_name = "Αθήνα Łódź"
            script = f"""
import json, sys
from unittest.mock import MagicMock, patch
import ikabot.function.getStatus as gs

session = MagicMock()
data = {{"own_ids": ["111"], "cities": {{"111": {{"name": {city_name!r}}}}}}}
with patch.object(gs, "getCacheFile", return_value={cache_path!r}):
    gs.saveCache(session, data)
    loaded = gs.loadCache(session)
assert loaded["cities"]["111"]["name"] == {city_name!r}, loaded
print("OK")
"""
            env = dict(os.environ)
            env["PYTHONUTF8"] = "0"
            proc = subprocess.run(
                [sys.executable, "-X", "utf8=0", "-c", script],
                cwd=os.getcwd(),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertIn("OK", proc.stdout)
            with open(cache_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual(raw["cities"]["111"]["name"], city_name)

    def test_format_city_detail_wine_consumption_hourly_units(self):
        from ikabot.function import getStatus as gs

        city = {
            "cityName": "WineCity",
            "name": "WineCity",
            "id": "111",
            "availableResources": [100, 1000, 0, 0, 0],
            "freeSpaceForResources": [10000] * 5,
            "storageCapacity": 10000,
            "freeCitizens": 100,
            "wineConsumptionPerHour": 500,
            "position": [{"building": "tavern", "name": "Tavern", "level": 10, "isBusy": False, "isMaxLevel": False, "canUpgrade": True}],
        }
        city_header = {
            "name": "WineCity",
            "id": "111",
            "producedTradegood": 1,
            "availableResources": [100, 1000, 0, 0, 0],
            "freeSpaceForResources": [10000] * 5,
            "currentResources": {"population": 200},
            "isCapital": True,
        }
        # 10/h < 500/h -> finite time (NOT infinity!)
        out_deficit = gs.formatCityDetail(city, city_header, 100, 10, [""] * 5)
        self.assertNotIn("∞", out_deficit)
        self.assertIn("There is wine for:", out_deficit)

        # 500/h >= 500/h -> infinity
        out_equal = gs.formatCityDetail(city, city_header, 100, 500, [""] * 5)
        self.assertIn("∞", out_equal)


class TestBarbariansFixes(unittest.IsolatedAsyncioTestCase):
    async def test_load_islands_filters_missing_barbarians(self):
        from ikabot.function import attackBarbarians as atk
        from ikabot.function import autoBarbarians as auto

        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        islands_seq = [
            {"id": "1", "x": 10, "y": 10, "barbarians": None},
            {"id": "2", "x": 20, "y": 20},
            {"id": "3", "x": 30, "y": 30, "barbarians": {"level": 5, "destroyed": 0}},
        ]

        for mod in (atk, auto):
            with (
                patch.object(mod, "getIslandsIds", new_callable=AsyncMock, return_value=["1", "2", "3"]),
                patch.object(mod, "getIsland", side_effect=list(islands_seq)),
            ):
                res = await mod._load_islands(session)
            self.assertEqual([i["id"] for i in res], ["3"])

    async def test_empty_barbarian_islands_warn_message(self):
        from ikabot.function import attackBarbarians as atk
        from ikabot.function import autoBarbarians as auto

        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")

        for mod in (atk, auto):
            with (
                patch.object(mod, "getIslandsIds", new_callable=AsyncMock, return_value=["1"]),
                patch.object(mod, "getIsland", return_value={"id": "1", "barbarians": None}),
                patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
                patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
            ):
                res = await mod.__dict__[mod.__name__.split(".")[-1]](session, None, None, [])
            self.assertIsNone(res)
            self.assertIn("No barbarian islands found.", mock_msg.await_args.args[1])

    async def test_auto_barbarians_non_tty_agree_false_returns_none_without_looping(self):
        import io
        import ikabot.config as config
        from ikabot.function import autoBarbarians as mod

        island = {
            "id": "4415", "x": 50, "y": 60, "name": "BarbIsle", "tradegood": "1",
            "barbarians": {"level": 12, "destroyed": 0, "underAttack": 0, "city": "Barb"},
        }
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        old_pred = config.predetermined_input
        config.predetermined_input = ["1", "1", "y", "n"]
        buf = io.StringIO()
        try:
            with (
                patch("ikabot.helpers.tui.components.is_interactive_tty", return_value=False),
                patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
                patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
                patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha"}})),
                patch.object(mod, "tui_form", side_effect=real_tui_form),
                contextlib.redirect_stdout(buf),
            ):
                cfg = await mod.autoBarbarians(session, None, None, config.predetermined_input)
        finally:
            config.predetermined_input = old_pred

        self.assertIsNone(cfg)
        self.assertNotIn("You must agree to the barbarian grind requirements", buf.getvalue())

    async def test_auto_barbarians_unsupported_level_warns_before_confirm(self):
        from ikabot.function import autoBarbarians as mod

        island = {
            "id": "4415", "x": 50, "y": 60, "name": "BarbIsle", "tradegood": "1",
            "barbarians": {"level": 45, "destroyed": 0, "underAttack": 0, "city": "Barb"},
        }
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        with (
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha"}})),
            patch.object(mod, "getCity", return_value={"id": "111", "name": "Alpha", "islandId": "4415"}),
            patch.object(mod, "has_units_in_city", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "island": "4415", "city": "111", "send_notifications": True, "agree_requirements": True,
            }),
            patch.object(mod, "get_schematic_information", new_callable=AsyncMock) as mock_schem_info,
            patch.object(mod, "tui_confirm", new_callable=AsyncMock) as mock_confirm,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await mod.autoBarbarians(session, None, None, [])

        self.assertIsNone(cfg)
        mock_schem_info.assert_not_awaited()
        mock_confirm.assert_not_awaited()
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "warning")
        self.assertIn("45", mock_msg.await_args.args[1])


class TestDecaptchaConfFixes(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_switch_replaces_stale_endpoint_and_apikey(self):
        from ikabot.function import decaptchaConf as mod

        state = {
            "decaptcha": {
                "name": "9kw.eu",
                "endpoint": "https://www.9kw.eu/index.cgi",
                "relevant_data": {"apiKey": "MY_SECRET"},
            }
        }
        session = MagicMock()
        session.getSessionData = AsyncMock(side_effect=lambda: state)
        session.setSessionData = AsyncMock(side_effect=lambda d: state.update(d))
        event = threading.Event()

        with (
            patch.object(mod, "checkTelegramData", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={"resolver": "telegram", "test_telegram": False}),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            await mod.decaptchaConf(session, event, None, [])

        self.assertEqual(state["decaptcha"], {"name": "telegram", "endpoint": "", "relevant_data": {}})
        self.assertTrue(event.is_set())

    async def test_custom_failed_test_does_not_mutate_session_data(self):
        from ikabot.function import decaptchaConf as mod

        original = {
            "name": "9kw.eu",
            "endpoint": "https://www.9kw.eu/index.cgi",
            "relevant_data": {"apiKey": "MY_SECRET"},
        }
        state = {"decaptcha": dict(original)}
        session = MagicMock()
        session.getSessionData = AsyncMock(side_effect=lambda: state)
        session.setSessionData = AsyncMock()
        event = threading.Event()

        with (
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "resolver": "custom", "custom_url": "https://bad.example.com", "send_plaintext": True, "test_custom": True,
            }),
            patch.object(mod, "testCustomDecaptcha", new_callable=AsyncMock, return_value=False),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=False),
        ):
            await mod.decaptchaConf(session, event, None, [])

        self.assertEqual(state["decaptcha"], original)
        session.setSessionData.assert_not_awaited()

    async def test_custom_url_validator_requires_scheme(self):
        from ikabot.function import decaptchaConf as mod

        session = MagicMock()
        session.getSessionData = AsyncMock(return_value={"decaptcha": {"name": "default"}})
        captured = {}

        async def _capture(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            return None

        with patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=_capture):
            await mod.decaptchaConf(session, threading.Event(), None, [])

        validator = captured["fields"]["custom_url"].validator
        self.assertIsNotNone(validator("not_a_url_http_foo"))
        self.assertIsNotNone(validator("ftp://example.com"))
        self.assertIsNone(validator("http://example.com/solve"))
        self.assertIsNone(validator("  HTTPS://example.com/solve  "))


class TestModifyProductionFixes(unittest.IsolatedAsyncioTestCase):
    async def test_all_and_single_city_without_building_warn_and_return_none(self):
        from ikabot.function import modifyProduction as mod

        one_city_ids = (["111"], {"111": {"name": "Solo"}})
        empty_city = {"id": "111", "name": "Solo", "position": []}
        session = MagicMock()

        for fn_name, scope_form in (
            ("modifyAcademyWorkers", {"city_scope": "all", "cities": [], "percentage": 50}),
            ("modifyAcademyWorkers", {"city_scope": "select", "cities": ["111"], "percentage": 50}),
            ("modifyTempleWorkers", {"city_scope": "all", "cities": [], "percentage": 50}),
            ("modifyTempleWorkers", {"city_scope": "select", "cities": ["111"], "percentage": 50}),
        ):
            with (
                self.subTest(fn=fn_name, scope=scope_form["city_scope"]),
                patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=one_city_ids),
                patch.object(mod, "getCityById", new_callable=AsyncMock, return_value=empty_city),
                patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=scope_form),
                patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
            ):
                res = await getattr(mod, fn_name)(session, None, None, [])
            self.assertIsNone(res)
            mock_msg.assert_awaited_once()
            self.assertEqual(mock_msg.await_args.kwargs.get("level"), "warning")


class TestActivateShrineFix(unittest.IsolatedAsyncioTestCase):
    async def test_no_shrine_warns_before_form_and_success(self):
        from ikabot.function import activateShrine as mod

        session = MagicMock()
        with (
            patch.object(mod, "findShrine", new_callable=AsyncMock, return_value=(None, None)),
            patch.object(mod, "tui_form", new_callable=AsyncMock) as mock_form,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await mod.activateShrine(session, None, None, [])

        self.assertIsNone(res)
        mock_form.assert_not_awaited()
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "warning")


class TestBotNotificationFixes(unittest.IsolatedAsyncioTestCase):
    async def test_test_telegram_bot_no_success_when_unconfigured(self):
        from ikabot.function import testTelegramBot as mod

        session = MagicMock()
        event = threading.Event()
        with (
            patch.object(mod, "checkTelegramData", new_callable=AsyncMock, return_value=False),
            patch.object(mod, "tui_input", new_callable=AsyncMock) as mock_input,
            patch.object(mod, "sendToBot", new_callable=AsyncMock) as mock_send,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await mod.testTelegramBot(session, event, None, [])

        self.assertIsNone(res)
        self.assertTrue(event.is_set())
        mock_input.assert_not_awaited()
        mock_send.assert_not_awaited()
        mock_msg.assert_not_awaited()

    async def test_logs_send_no_success_when_no_bot_configured(self):
        from ikabot.function import logs as mod

        session = MagicMock()
        event = threading.Event()
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, side_effect=["send", None]),
            patch.object(mod, "telegramDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch.object(mod, "discordDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch.object(mod, "checkTelegramData", new_callable=AsyncMock, return_value=False),
            patch.object(mod, "sendToBot", new_callable=AsyncMock) as mock_send,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await mod.logs(session, event, None, [])

        self.assertIsNone(res)
        mock_send.assert_not_awaited()
        mock_msg.assert_not_awaited()

    async def test_logs_send_succeeds_when_discord_only(self):
        from ikabot.function import logs as mod

        session = MagicMock()
        event = threading.Event()
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, side_effect=["send", None]),
            patch.object(mod, "telegramDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch.object(mod, "discordDataIsValidAsync", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "checkTelegramData", new_callable=AsyncMock) as mock_check_tg,
            patch.object(mod, "_fetch_recent_logs", new_callable=AsyncMock, return_value=("log line", "app.log", "local")),
            patch.object(mod, "sendToBot", new_callable=AsyncMock) as mock_send,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            await mod.logs(session, event, None, [])

        mock_check_tg.assert_not_awaited()
        mock_send.assert_awaited_once()
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "success")


class TestReorganizeCityBuildingsFixes(unittest.IsolatedAsyncioTestCase):
    async def test_single_city_omits_template_and_warns_lt2_slots(self):
        from ikabot.function import reorganizeCityBuildings as mod

        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        captured = {}

        async def _capture(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            return {"mode": "swap", "swap_city": "111"}

        one_slot_city = {
            "id": "111",
            "cityName": "Solo",
            "name": "Solo",
            "position": [{"position": 0, "building": "townHall", "name": "Town Hall", "level": 1}],
        }
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Solo"}})),
            patch.object(mod, "getCity", return_value=one_slot_city),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=_capture),
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await mod.reorganizeCityBuildings(session, None, None, [])

        self.assertIsNone(res)
        mode_values = [c[0] for c in captured["fields"]["mode"].choices]
        self.assertEqual(mode_values, ["swap"])
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "warning")


class TestWebServerFixes(unittest.IsolatedAsyncioTestCase):
    def test_add_sandbox_with_http_only_proxy(self):
        if importlib.util.find_spec("flask") is None:
            self.skipTest("flask not installed")
        import flask
        from ikabot.function import webServer as ws

        ws.sys.flask = flask
        session = MagicMock()
        session.getSessionData.return_value = {
            "proxy": {"set": True, "conf": {"http": "http://127.0.0.1:8080"}}
        }
        resp = MagicMock()
        resp.json.return_value = [None, [None, [None, "<html></html>"]]]
        req = SimpleNamespace(url="https://s1.example.com/index.php?view=ikabotSandbox")

        with patch.object(ws, "updateProcessList", return_value=[]):
            flask_resp = ws.addSandbox(session, resp, req)

        body = json.loads(flask_resp.get_data(as_text=True))
        html = body[1][1][1]
        self.assertIn("http://127.0.0.1:8080", html)

    async def test_validator_rejects_busy_default_port(self):
        if importlib.util.find_spec("flask") is None:
            self.skipTest("flask not installed")
        from ikabot.function import webServer as ws

        sess = SimpleNamespace(mail="u@e.com", host="s1-en.ikariam.gameforge.com", username="Hero")
        captured = {}

        async def _capture_form(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            return None

        with (
            patch("ikabot.config.IKABOT_WEB_PORT", ""),
            patch.object(ws, "derived_port", return_value="43210"),
            patch.object(ws, "get_local_network_ip", return_value=None),
            patch.object(ws, "is_port_in_use", side_effect=lambda p: p == 43210),
            patch.object(ws, "tui_form", new_callable=AsyncMock, side_effect=_capture_form),
        ):
            await ws.webServer(sess, None, None, [])
            val = captured["fields"]["port"].validator
            self.assertIsNotNone(val(None))
            self.assertIsNotNone(val(""))
            self.assertIsNotNone(val(0))
            self.assertIsNone(val(43211))


class TestLoadCustomModuleFix(unittest.IsolatedAsyncioTestCase):
    async def test_standalone_suspends_tui_screen_for_legacy_only(self):
        from ikabot.function import loadCustomModule as mod
        from ikabot.helpers.tui import components as tui_components

        events = []

        @contextlib.contextmanager
        def fake_suspend():
            events.append("enter")
            try:
                yield
            finally:
                events.append("exit")

        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_path = os.path.join(tmpdir, "legacy_mod.py")
            with open(legacy_path, "w", encoding="utf-8") as f:
                f.write(
                    "def legacy_mod(session, event, stdin_fd, pred):\n"
                    "    session.called.append('legacy')\n"
                )
            native_path = os.path.join(tmpdir, "native_mod.py")
            with open(native_path, "w", encoding="utf-8") as f:
                f.write(
                    "async def native_mod(session, event, stdin_fd, pred):\n"
                    "    session.called.append('native')\n"
                    "native_mod._tui_native = True\n"
                )

            session = MagicMock()
            session._executor_client = None
            session.called = []
            session.getSessionData = AsyncMock(return_value={"shared": {"customModules": [legacy_path, native_path]}})

            with (
                patch.object(tui_components, "suspend_tui_screen", fake_suspend, create=True),
                patch.object(mod, "tui_select", new_callable=AsyncMock, return_value=("run", legacy_path)),
            ):
                await mod.loadCustomModule(session, None, None, [])
            self.assertEqual(events, ["enter", "exit"])
            self.assertEqual(session.called, ["legacy"])

            events.clear()
            session.called.clear()
            with (
                patch.object(tui_components, "suspend_tui_screen", fake_suspend, create=True),
                patch.object(mod, "tui_select", new_callable=AsyncMock, return_value=("run", native_path)),
            ):
                await mod.loadCustomModule(session, None, None, [])
            self.assertEqual(events, [])
            self.assertEqual(session.called, ["native"])


if __name__ == "__main__":
    unittest.main()

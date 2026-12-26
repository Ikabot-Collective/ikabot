import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.tavernManager import TavernManager, do_tavernManager, prepare_tavernManager

OWN_CITIES = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})


@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestPrepareTavernManager(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_to_all_cities_and_errors_only(self, _mock_ids):
        self.assertEqual(
            await prepare_tavernManager(MagicMock(), run_hours=4),
            {"run_hours": 4, "cities_ids": None, "notification_mode": 2, "check_now": True},
        )

    async def test_drops_the_saved_city_data_and_checks_the_ids(self, _mock_ids):
        config = await prepare_tavernManager(
            MagicMock(), run_hours=0, cities_ids=[111], cities={"111": {"name": "Old name"}}, check_now=False
        )
        self.assertEqual(
            config,
            {"run_hours": 0, "cities_ids": ["111"], "notification_mode": 2, "check_now": False},
        )

    async def test_rejects_bad_values(self, _mock_ids):
        with self.assertRaisesRegex(ValueError, "run_hours must be at most 24"):
            await prepare_tavernManager(MagicMock(), run_hours=25)
        with self.assertRaisesRegex(ValueError, "notification_mode must be at most 3"):
            await prepare_tavernManager(MagicMock(), run_hours=4, notification_mode=4)
        with self.assertRaisesRegex(ValueError, "cities_ids 999 is not one of your cities"):
            await prepare_tavernManager(MagicMock(), run_hours=4, cities_ids=["999"])
        with self.assertRaisesRegex(ValueError, "non-empty list"):
            await prepare_tavernManager(MagicMock(), run_hours=4, cities_ids=[])


class TestProcessEquilibrium(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.tavernManager.wait", new_callable=AsyncMock)
    async def test_pauses_between_cities_but_not_before_the_first(self, mock_wait):
        session = MagicMock()
        session.get = AsyncMock(side_effect=Exception("offline"))  # every city ends as an error, without more requests
        results = await TavernManager(session, notification_mode=3).process_equilibrium(["111", "222"], OWN_CITIES[1])
        self.assertEqual([r["status"] for r in results], ["ERROR", "ERROR"])
        mock_wait.assert_awaited_once_with(3, 4)

    async def test_session_expired_reraises_without_sending_bot_alert(self):
        from ikabot.web.session import SessionExpiredError

        session = MagicMock()
        session.get = AsyncMock(side_effect=SessionExpiredError("expired"))
        with patch("ikabot.function.tavernManager.sendToBot", new_callable=AsyncMock) as mock_bot:
            with self.assertRaises(SessionExpiredError):
                await TavernManager(session, notification_mode=1).process_equilibrium(["111"], OWN_CITIES[1])
        mock_bot.assert_not_awaited()


@patch("ikabot.function.tavernManager.setInfoSignal")
@patch("ikabot.function.tavernManager.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
@patch("ikabot.function.tavernManager.TavernManager")
class TestTavernManagerTask(unittest.IsolatedAsyncioTestCase):
    async def test_zero_hours_checks_once_right_away(self, mock_mgr_cls, _mock_ids, _mock_info):
        session = MagicMock()
        mock_mgr_cls.return_value.process_equilibrium = AsyncMock(return_value=[])
        await do_tavernManager.__wrapped__(session, run_hours=0)
        mock_mgr_cls.return_value.process_equilibrium.assert_awaited_once_with(["111", "222"], OWN_CITIES[1])
        session.setStatus.assert_called_once()

    async def test_check_now_false_round_trip_skips_duplicate_immediate_pass(self, mock_mgr_cls, _mock_ids, _mock_info):
        session = MagicMock()
        mock_mgr_cls.return_value.process_equilibrium = AsyncMock(return_value=[])
        with patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES):
            prepared = await prepare_tavernManager(session, run_hours=0, cities_ids=["111"], check_now=False)
        self.assertIs(prepared["check_now"], False)
        await do_tavernManager.__wrapped__(session, **prepared)
        mock_mgr_cls.return_value.process_equilibrium.assert_not_awaited()


@patch("ikabot.function.tavernManager.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestTavernManagerConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_at_dynamic_form_returns_none(self, _mock_ids):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        with (
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=None),
            patch.object(mod.TavernManager, "set_tavern_simple", new_callable=AsyncMock) as mock_set,
            patch.object(mod.TavernManager, "process_equilibrium", new_callable=AsyncMock) as mock_eq,
        ):
            self.assertIsNone(await mod.tavernManager(session, None, None, []))
        mock_set.assert_not_awaited()
        mock_eq.assert_not_awaited()

    async def test_dynamic_form_field_visibility_and_validation(self, _mock_ids):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        captured = {}

        async def fake_form(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            captured["kwargs"] = kwargs
            return None

        with patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=fake_form):
            self.assertIsNone(await mod.tavernManager(session, None, None, []))

        fields = captured["fields"]
        # Set-mode visibility
        self.assertTrue(fields["set_scope"].visible_when({"mode": "set"}))
        self.assertFalse(fields["set_scope"].visible_when({"mode": "equilibrium"}))
        self.assertEqual(fields["set_scope"].indent, 2)
        self.assertTrue(fields["city"].visible_when({"mode": "set", "set_scope": "single"}))
        self.assertFalse(fields["city"].visible_when({"mode": "set", "set_scope": "all"}))
        self.assertFalse(fields["city"].visible_when({"mode": "equilibrium", "set_scope": "single"}))
        self.assertTrue(fields["percentage"].visible_when({"mode": "set"}))
        self.assertFalse(fields["percentage"].visible_when({"mode": "equilibrium"}))

        # Equilibrium-mode visibility & validator
        self.assertTrue(fields["notification_mode"].visible_when({"mode": "equilibrium"}))
        self.assertFalse(fields["notification_mode"].visible_when({"mode": "set"}))
        self.assertEqual(fields["notification_mode"].indent, 2)
        self.assertTrue(fields["ignored_cities"].visible_when({"mode": "equilibrium", "eq_scope": "ignore"}))
        self.assertFalse(fields["ignored_cities"].visible_when({"mode": "equilibrium", "eq_scope": "all"}))
        self.assertEqual(fields["ignored_cities"].kind, "multi_select")
        self.assertIsNotNone(fields["ignored_cities"].validator(["111", "222"]))
        self.assertIsNone(fields["ignored_cities"].validator(["222"]))
        self.assertEqual((fields["run_hours"].min_val, fields["run_hours"].max_val), (0, 24))

        info_fn = captured["kwargs"]["info_fn"]
        self.assertIn("Set Tavern Level", info_fn({"mode": "set", "set_scope": "all", "percentage": 75}))
        self.assertIn("Equilibrium", info_fn({"mode": "equilibrium", "eq_scope": "ignore", "ignored_cities": ["222"], "run_hours": 4}))

    async def test_equilibrium_continuous_round_trip_preserves_check_now_false(self, _mock_ids):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        sample_results = [{"name": "Alpha", "status": "OK", "pop": "100/100", "satisfaction": "10", "note": "Already optimal"}]
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "mode": "equilibrium",
                    "notification_mode": 1,
                    "eq_scope": "ignore",
                    "ignored_cities": ["222"],
                    "run_hours": 4,
                },
            ) as mock_form,
            patch.object(mod.TavernManager, "process_equilibrium", new_callable=AsyncMock, return_value=sample_results) as mock_eq,
            patch.object(mod, "tui_view", new_callable=AsyncMock) as mock_view,
        ):
            cfg = await mod.tavernManager(session, None, None, [])

        mock_form.assert_awaited_once()
        mock_eq.assert_awaited_once_with(["111"], {"111": {"name": "Alpha"}})
        mock_view.assert_awaited_once()
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        self.assertEqual(
            clean_cfg,
            {"run_hours": 4, "cities_ids": ["111"], "notification_mode": 1, "check_now": False},
        )
        with patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES):
            prepared = await prepare_tavernManager(session, **clean_cfg)
        self.assertEqual(prepared, clean_cfg)

    async def test_equilibrium_one_shot_returns_none(self, _mock_ids):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "mode": "equilibrium",
                    "notification_mode": 3,
                    "eq_scope": "all",
                    "ignored_cities": [],
                    "run_hours": 0,
                },
            ),
            patch.object(mod.TavernManager, "process_equilibrium", new_callable=AsyncMock, return_value=[]) as mock_eq,
            patch.object(mod, "tui_view", new_callable=AsyncMock) as mock_view,
        ):
            cfg = await mod.tavernManager(session, None, None, [])
        self.assertIsNone(cfg)
        mock_eq.assert_awaited_once_with(["111", "222"], OWN_CITIES[1])
        mock_view.assert_awaited_once()

    async def test_set_mode_single_and_all_cities(self, _mock_ids):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"mode": "set", "set_scope": "single", "city": "111", "percentage": 75},
            ),
            patch.object(mod.TavernManager, "set_tavern_simple", new_callable=AsyncMock, return_value=True) as mock_set,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await mod.tavernManager(session, None, None, [])
        self.assertIsNone(cfg)
        mock_set.assert_awaited_once()
        self.assertEqual(mock_set.call_args.args[0]["id"], "111")
        self.assertEqual(mock_set.call_args.args[1], 75)
        mock_msg.assert_awaited_once()

        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"mode": "set", "set_scope": "all", "city": "111", "percentage": 50},
            ),
            patch.object(mod.TavernManager, "set_tavern_simple", new_callable=AsyncMock, return_value=True) as mock_set_all,
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            self.assertIsNone(await mod.tavernManager(session, None, None, []))
        self.assertEqual(mock_set_all.await_count, 2)

    async def test_interactive_tty_switches_to_equilibrium_mode(self, _mock_ids):
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        from ikabot.function import tavernManager as mod
        from ikabot.helpers.tui import tui_form as real_tui_form

        session = MagicMock()
        with create_pipe_input() as pipe:
            # Default mode="set". Press Space -> "equilibrium".
            # Tab -> notification_mode (default 2), Tab -> eq_scope (default "all"),
            # Tab -> run_hours (default "0"), Backspace + "3", Ctrl+S -> submit!
            pipe.send_text(" \t\t\t\x7f3\x13")

            async def tty_form(*args, **kwargs):
                return await real_tui_form(*args, input=pipe, output=DummyOutput(), **kwargs)

            with (
                patch.object(mod, "tui_form", side_effect=tty_form),
                patch.object(mod.TavernManager, "process_equilibrium", new_callable=AsyncMock, return_value=[]),
                patch.object(mod, "tui_view", new_callable=AsyncMock),
            ):
                cfg = await mod.tavernManager(session, None, None, [])

        self.assertEqual(
            {k: v for k, v in cfg.items() if k != "session"},
            {"run_hours": 3, "cities_ids": None, "notification_mode": 2, "check_now": False},
        )


if __name__ == "__main__":
    unittest.main()

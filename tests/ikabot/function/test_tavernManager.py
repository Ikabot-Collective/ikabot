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


class TestTavernManagerConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_at_mode_or_equilibrium_form_returns_none(self):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        with patch.object(mod, "tui_select", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await mod.tavernManager(session, None, None, []))

        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="equilibrium"),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.tavernManager(session, None, None, []))

        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="equilibrium"),
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"notification_mode": 2, "city_scope": "specific", "run_hours": 3},
            ),
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.tavernManager(session, None, None, []))

    async def test_equilibrium_continuous_round_trip_preserves_check_now_false(self):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        sample_results = [{"name": "Alpha", "status": "OK", "pop": "100/100", "satisfaction": "10", "note": "Already optimal"}]
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="equilibrium"),
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"notification_mode": 1, "city_scope": "specific", "run_hours": 4},
            ),
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha"}})),
            patch.object(mod.TavernManager, "process_equilibrium", new_callable=AsyncMock, return_value=sample_results) as mock_eq,
            patch.object(mod, "tui_view", new_callable=AsyncMock) as mock_view,
        ):
            cfg = await mod.tavernManager(session, None, None, [])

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

    async def test_equilibrium_one_shot_returns_none(self):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="equilibrium"),
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"notification_mode": 3, "city_scope": "all", "run_hours": 0},
            ),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES),
            patch.object(mod.TavernManager, "process_equilibrium", new_callable=AsyncMock, return_value=[]),
            patch.object(mod, "tui_view", new_callable=AsyncMock) as mock_view,
        ):
            cfg = await mod.tavernManager(session, None, None, [])
        self.assertIsNone(cfg)
        mock_view.assert_awaited_once()

    async def test_set_mode_single_city_and_cancel(self):
        from ikabot.function import tavernManager as mod

        session = MagicMock()
        city = {"id": "111", "name": "Alpha"}
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, side_effect=["set", "single"]),
            patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=75),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
            patch.object(mod.TavernManager, "set_tavern_simple", new_callable=AsyncMock, return_value=True) as mock_set,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await mod.tavernManager(session, None, None, [])
        self.assertIsNone(cfg)
        mock_set.assert_awaited_once()
        mock_msg.assert_awaited_once()

        # Cancel on confirm skips setting tavern
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, side_effect=["set", "single"]),
            patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=75),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=None),
            patch.object(mod.TavernManager, "set_tavern_simple", new_callable=AsyncMock) as mock_set2,
        ):
            self.assertIsNone(await mod.tavernManager(session, None, None, []))
        mock_set2.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()

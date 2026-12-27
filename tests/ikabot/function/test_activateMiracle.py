import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.activateMiracle import (
    activateMiracle,
    chooseIsland,
    do_it,
    prepare_activateMiracle,
    wonder_type,
)


def wonder(number, name, level, city_id="111", available=True):
    return {
        "id": "44" + number,
        "wonder": number,
        "wonderName": name,
        "wonderActivationLevel": level,
        "available": available,
        "available_in": None if available else 3600,
        "ciudad": {"id": city_id, "name": "City " + city_id, "islandId": "44" + number, "pos": "4"},
    }


HERMES = wonder("5", "Temple of Hermes", 3)
FORGE = wonder("1", "Hephaistos' Forge", 2, city_id="222")


class TestWonderType(unittest.TestCase):
    def test_a_number_or_a_gods_name(self):
        for value, expected in [(5, "5"), ("5", "5"), ("05", "5"), ("Hermes", "5"), (" hermes ", "5"),
                                ("athena", "4"), ("Athène", "4"), ("hephaestus", "1"), ("COLOSSUS", "8")]:
            with self.subTest(value):
                self.assertEqual(wonder_type(value), expected)

    def test_rejects_anything_else(self):
        for value in [0, 9, "zeus", "", None, True]:
            with self.subTest(value):
                with self.assertRaisesRegex(ValueError, "wonder must be a number from 1 to 8 or a god's name"):
                    wonder_type(value)


@patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES, FORGE])
class TestPrepareActivateMiracle(unittest.IsolatedAsyncioTestCase):
    async def test_keeps_only_the_wonder_type_and_the_iterations(self, _mock):
        self.assertEqual(await prepare_activateMiracle(MagicMock(), wonder="hermes", iterations="3"), {"wonder": "5", "iterations": 3})
        self.assertEqual(await prepare_activateMiracle(MagicMock(), wonder=1), {"wonder": "1", "iterations": 1})

    async def test_accepts_a_config_saved_by_an_older_menu(self, _mock):
        self.assertEqual(await prepare_activateMiracle(MagicMock(), island=HERMES, iterations=2), {"wonder": "5", "iterations": 2})

    async def test_rejects_bad_values(self, _mock):
        with self.assertRaisesRegex(ValueError, "wonder is needed"):
            await prepare_activateMiracle(MagicMock())
        with self.assertRaisesRegex(ValueError, "iterations must be at least 1, got 0"):
            await prepare_activateMiracle(MagicMock(), wonder=5, iterations=0)

    async def test_the_wonder_must_be_on_an_island_with_one_of_your_temples(self, _mock):
        with self.assertRaisesRegex(
            ValueError,
            "none of your cities with a temple is on an island with the ares wonder. "
            "Your wonders: hermes = Temple of Hermes \\(level 3\\), hephaistos = Hephaistos' Forge \\(level 2\\)",
        ):
            await prepare_activateMiracle(MagicMock(), wonder="ares")

    async def test_without_temples(self, mock_available):
        mock_available.return_value = []
        with self.assertRaisesRegex(ValueError, "None of your cities has a temple"):
            await prepare_activateMiracle(MagicMock(), wonder=5)


@patch("ikabot.function.activateMiracle.setInfoSignal")
@patch("ikabot.function.activateMiracle.sendToBot", new_callable=AsyncMock)
@patch("ikabot.function.activateMiracle.sendToBotDebug", new_callable=AsyncMock)
@patch("ikabot.function.activateMiracle.refresh_best_city", new_callable=AsyncMock)
@patch("ikabot.function.activateMiracle.wait_for_miracle", new_callable=AsyncMock)
@patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock, return_value=[None, [None, ["ok"]]])
@patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES, FORGE])
class TestActivateMiracleTask(unittest.IsolatedAsyncioTestCase):
    async def test_finds_the_island_and_activates_it_each_time(self, _available, mock_activate, mock_wait, _refresh, _debug, _bot, _info):
        session = MagicMock()
        await do_it.__wrapped__(session, wonder="5", iterations=2)
        self.assertEqual(mock_activate.call_count, 2)
        self.assertEqual(mock_activate.call_args.args[1]["ciudad"]["id"], "111")

    async def test_a_config_saved_by_an_older_menu(self, _available, mock_activate, *_mocks):
        await do_it.__wrapped__(MagicMock(), island=FORGE, iterations=1)
        self.assertEqual(mock_activate.call_args.args[1]["wonder"], "1")

    async def test_reports_a_wonder_that_is_no_longer_reachable(self, mock_available, mock_activate, mock_wait, _refresh, _debug, mock_bot, _info):
        mock_available.return_value = [FORGE]
        session = MagicMock()
        await do_it.__wrapped__(session, wonder="5", iterations=1)
        mock_activate.assert_not_called()
        mock_wait.assert_not_called()
        mock_bot.assert_called_once()


class TestActivateMiracleConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_no_miracles_available_shows_warning_and_returns_none(self):
        session = MagicMock()
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[]),
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "warning")

    async def test_cancel_and_dynamic_info_fn_and_visibility(self):
        session = MagicMock()
        cooldown_forge = wonder("1", "Hephaistos' Forge", 2, city_id="222", available=False)
        captured = {}

        async def _capture(_title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            captured["info_fn"] = kwargs.get("info_fn")
            return None

        with (
            patch(
                "ikabot.function.activateMiracle.obtainMiraclesAvailable",
                new_callable=AsyncMock,
                return_value=[HERMES, cooldown_forge],
            ),
            patch("ikabot.function.activateMiracle.tui_form", side_effect=_capture),
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))

        fmap = captured["fields"]
        self.assertEqual(list(fmap.keys()), ["island", "activate_now", "iterations"])
        # Hephaestus's Forge ("1") is selected by default even when Hermes is higher level
        self.assertEqual(fmap["island"].default, "1")
        self.assertEqual(fmap["iterations"].min_val, 1)
        # activate_now is visible for ready wonder, hidden for cooldown wonder
        self.assertTrue(fmap["activate_now"].visible_when({"island": "5"}))
        self.assertFalse(fmap["activate_now"].visible_when({"island": "1"}))
        # info_fn updates dynamically as you cycle islands
        info_fn = captured["info_fn"]
        self.assertIsNotNone(info_fn)
        hermes_info = info_fn({"island": "5"})
        forge_info = info_fn({"island": "1"})
        self.assertIn("Temple of Hermes", hermes_info)
        self.assertIn("Level 3", hermes_info)
        self.assertIn("READY", hermes_info)
        self.assertIn("Hephaistos' Forge", forge_info)
        self.assertIn("Level 2", forge_info)
        self.assertIn("cooldown", forge_info)
        # When Hephaestus is not owned, falls back to highest-level wonder
        with (
            patch(
                "ikabot.function.activateMiracle.obtainMiraclesAvailable",
                new_callable=AsyncMock,
                return_value=[HERMES],
            ),
            patch("ikabot.function.activateMiracle.tui_form", side_effect=_capture),
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))
        self.assertEqual(captured["fields"]["island"].default, "5")

    async def test_available_miracle_activates_and_schedules_round_trip(self):
        session = MagicMock()
        activation_resp = [
            None,
            [None, ["ok"]],
            [None, {"cd": {"countdown": {"enddate": "2000", "currentdate": "1000"}}}],
        ]
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES, FORGE]),
            patch(
                "ikabot.function.activateMiracle.tui_form",
                new_callable=AsyncMock,
                return_value={"island": "5", "activate_now": True, "iterations": 3},
            ) as mock_form,
            patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock, return_value=activation_resp) as mock_act,
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await activateMiracle(session, None, None, [])

        mock_form.assert_awaited_once()
        mock_act.assert_awaited_once_with(session, HERMES)
        mock_msg.assert_awaited_once()
        self.assertEqual(cfg, {"session": session, "wonder": "5", "iterations": 2})

        with patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES, FORGE]):
            prepared = await prepare_activateMiracle(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"wonder": "5", "iterations": 2})

    async def test_available_miracle_one_shot_returns_none(self):
        session = MagicMock()
        activation_resp = [None, [None, ["ok"]], [None, {}]]
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES]),
            patch(
                "ikabot.function.activateMiracle.tui_form",
                new_callable=AsyncMock,
                return_value={"island": "5", "activate_now": True, "iterations": 1},
            ),
            patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock, return_value=activation_resp) as mock_act,
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))
        mock_act.assert_awaited_once_with(session, HERMES)
        mock_msg.assert_awaited_once()

        # Activation HTTP error -> error message & None
        error_resp = [None, [None, ["error"]], [None, {}]]
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES]),
            patch(
                "ikabot.function.activateMiracle.tui_form",
                new_callable=AsyncMock,
                return_value={"island": "5", "activate_now": True, "iterations": 2},
            ),
            patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock, return_value=error_resp),
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock) as mock_err,
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))
        self.assertEqual(mock_err.await_args.kwargs.get("level"), "error")

    async def test_cooldown_miracle_schedules_and_round_trips_through_prepare(self):
        session = MagicMock()
        cooldown_hermes = wonder("5", "Temple of Hermes", 3, available=False)

        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[cooldown_hermes]),
            patch(
                "ikabot.function.activateMiracle.tui_form",
                new_callable=AsyncMock,
                return_value={"island": "5", "activate_now": True, "iterations": 3},
            ),
            patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock) as mock_act,
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await activateMiracle(session, None, None, [])

        mock_act.assert_not_awaited()
        self.assertEqual(cfg, {"session": session, "wonder": "5", "iterations": 3})
        mock_msg.assert_awaited_once()

        with patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[cooldown_hermes]):
            prepared = await prepare_activateMiracle(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"wonder": "5", "iterations": 3})

        # Single-shot on cooldown -> iterations=1
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[cooldown_hermes]),
            patch(
                "ikabot.function.activateMiracle.tui_form",
                new_callable=AsyncMock,
                return_value={"island": "5", "activate_now": False, "iterations": 1},
            ),
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock),
        ):
            cfg_once = await activateMiracle(session, None, None, [])
        self.assertEqual(cfg_once, {"session": session, "wonder": "5", "iterations": 1})

        # Ready miracle with activate_now=False schedules all iterations in background
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES]),
            patch(
                "ikabot.function.activateMiracle.tui_form",
                new_callable=AsyncMock,
                return_value={"island": "5", "activate_now": False, "iterations": 2},
            ),
            patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock) as mock_act2,
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock),
        ):
            cfg_deferred = await activateMiracle(session, None, None, [])
        mock_act2.assert_not_awaited()
        self.assertEqual(cfg_deferred, {"session": session, "wonder": "5", "iterations": 2})


if __name__ == "__main__":
    unittest.main()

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

    async def test_cancel_at_selection_or_confirm_returns_none(self):
        session = MagicMock()
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES, FORGE]),
            patch("ikabot.function.activateMiracle.tui_select", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))

        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES]),
            patch("ikabot.function.activateMiracle.tui_select", new_callable=AsyncMock, return_value=HERMES),
            patch("ikabot.function.activateMiracle.tui_confirm", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))

    async def test_available_miracle_activates_and_schedules_round_trip(self):
        session = MagicMock()
        activation_resp = [
            None,
            [None, ["ok"]],
            [None, {"cd": {"countdown": {"enddate": "2000", "currentdate": "1000"}}}],
        ]
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[HERMES, FORGE]),
            patch("ikabot.function.activateMiracle.tui_select", new_callable=AsyncMock, return_value=HERMES),
            patch(
                "ikabot.function.activateMiracle.tui_confirm",
                new_callable=AsyncMock,
                side_effect=[True, True, True],  # activate now, reactivate again, confirm duration
            ),
            patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock, return_value=activation_resp) as mock_act,
            patch("ikabot.function.activateMiracle.tui_input", new_callable=AsyncMock, return_value=2),
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await activateMiracle(session, None, None, [])

        mock_act.assert_awaited_once_with(session, HERMES)
        self.assertEqual(mock_msg.await_count, 2)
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
            patch("ikabot.function.activateMiracle.tui_select", new_callable=AsyncMock, return_value=HERMES),
            patch("ikabot.function.activateMiracle.tui_confirm", new_callable=AsyncMock, side_effect=[True, False]),
            patch("ikabot.function.activateMiracle.activateMiracleHttpCall", new_callable=AsyncMock, return_value=activation_resp),
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock),
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))

    async def test_cooldown_miracle_schedules_and_round_trips_through_prepare(self):
        session = MagicMock()
        cooldown_hermes = wonder("5", "Temple of Hermes", 3, available=False)

        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[cooldown_hermes]),
            patch("ikabot.function.activateMiracle.tui_select", new_callable=AsyncMock, return_value=cooldown_hermes),
            patch("ikabot.function.activateMiracle.tui_confirm", new_callable=AsyncMock, side_effect=[True, True, True]),
            patch("ikabot.function.activateMiracle.tui_input", new_callable=AsyncMock, return_value=2),
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await activateMiracle(session, None, None, [])

        self.assertEqual(cfg, {"session": session, "wonder": "5", "iterations": 3})
        mock_msg.assert_awaited_once()

        with patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[cooldown_hermes]):
            prepared = await prepare_activateMiracle(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"wonder": "5", "iterations": 3})

        # Single-shot on cooldown (reactivate=False) -> iterations=1
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[cooldown_hermes]),
            patch("ikabot.function.activateMiracle.tui_select", new_callable=AsyncMock, return_value=cooldown_hermes),
            patch("ikabot.function.activateMiracle.tui_confirm", new_callable=AsyncMock, side_effect=[True, False]),
            patch("ikabot.function.activateMiracle.tui_message", new_callable=AsyncMock),
        ):
            cfg_once = await activateMiracle(session, None, None, [])
        self.assertEqual(cfg_once, {"session": session, "wonder": "5", "iterations": 1})

        # Cancel on reactivate prompt -> None
        with (
            patch("ikabot.function.activateMiracle.obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[cooldown_hermes]),
            patch("ikabot.function.activateMiracle.tui_select", new_callable=AsyncMock, return_value=cooldown_hermes),
            patch("ikabot.function.activateMiracle.tui_confirm", new_callable=AsyncMock, side_effect=[True, None]),
        ):
            self.assertIsNone(await activateMiracle(session, None, None, []))


if __name__ == "__main__":
    unittest.main()

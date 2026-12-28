import asyncio
import inspect
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.searchForIslandSpaces import (
    checked_status,
    do_it,
    islandIdFromCoords,
    prepare_searchForIslandSpaces,
    searchForIslandSpaces,
)


@patch("ikabot.function.searchForIslandSpaces.requireNotificationsAsync", new_callable=AsyncMock)
class TestPrepareSearchForIslandSpaces(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_to_all_islands_without_fights(self, _mock_bot):
        self.assertEqual(
            await prepare_searchForIslandSpaces(MagicMock(), time=30),
            {"time": 30, "islandList": [], "fights": "n"},
        )

    @patch(
        "ikabot.function.searchForIslandSpaces.islandIdFromCoords",
        new_callable=AsyncMock,
        return_value="4321",
    )
    async def test_accepts_ids_and_coordinates(self, mock_coords, _mock_bot):
        config = await prepare_searchForIslandSpaces(
            MagicMock(), time="30", islandList=[1234, "50:60"], fights=True
        )
        self.assertEqual(config, {"time": 30, "islandList": ["1234", "4321"], "fights": "y"})
        self.assertEqual(mock_coords.call_args.args[1], "50:60")

    async def test_rejects_less_than_three_minutes(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "time must be at least 3, got 2"):
            await prepare_searchForIslandSpaces(MagicMock(), time=2)

    async def test_rejects_a_bad_island(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "islandList must be an id"):
            await prepare_searchForIslandSpaces(MagicMock(), time=30, islandList=["somewhere"])

    async def test_needs_a_bot(self, mock_bot):
        mock_bot.side_effect = ValueError("Telegram or Discord")
        with self.assertRaisesRegex(ValueError, "Telegram or Discord"):
            await prepare_searchForIslandSpaces(MagicMock(), time=30)


class TestSearchForIslandSpacesAsync(unittest.IsolatedAsyncioTestCase):
    def test_async_signatures(self):
        self.assertTrue(inspect.iscoroutinefunction(prepare_searchForIslandSpaces))
        self.assertTrue(inspect.iscoroutinefunction(do_it))
        self.assertTrue(inspect.iscoroutinefunction(do_it.__wrapped__))
        self.assertTrue(inspect.iscoroutinefunction(searchForIslandSpaces))
        self.assertTrue(inspect.iscoroutinefunction(islandIdFromCoords))
        self.assertFalse(inspect.iscoroutinefunction(checked_status))

    async def test_island_id_from_coords(self):
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        with patch(
            "ikabot.function.searchForIslandSpaces.getIsland",
            return_value={"id": "4321", "x": 50, "y": 60},
        ):
            self.assertEqual(await islandIdFromCoords(session, "50:60"), "4321")
        session.get.assert_awaited_once_with("view=island&xcoord=50&ycoord=60")

    async def test_do_it_detects_new_colony_and_cancels_cleanly(self):
        session = MagicMock()
        session.get = AsyncMock(side_effect=["scan1", "scan2"])
        island_scan_1 = {
            "id": "50",
            "x": 10,
            "y": 20,
            "name": "Ios",
            "tradegood": "1",
            "wonderName": "Hermes",
            "resourceLevel": 10,
            "tradegoodLevel": 8,
            "cities": [{"id": "1", "type": "city", "name": "Alpha", "Name": "Alice"}],
        }
        island_scan_2 = {
            **island_scan_1,
            "cities": [
                {"id": "1", "type": "city", "name": "Alpha", "Name": "Alice"},
                {"id": "2", "type": "city", "name": "Beta", "Name": "Bob"},
            ],
        }
        wait_calls = 0

        async def fake_wait(_sec):
            nonlocal wait_calls
            wait_calls += 1
            if wait_calls >= 2:
                raise asyncio.CancelledError()

        with (
            patch("ikabot.function.searchForIslandSpaces.setInfoSignal"),
            patch(
                "ikabot.function.searchForIslandSpaces.getIslandsIds",
                new_callable=AsyncMock,
                return_value=["50"],
            ),
            patch(
                "ikabot.function.searchForIslandSpaces.getIsland",
                side_effect=[island_scan_1, island_scan_2],
            ),
            patch(
                "ikabot.function.searchForIslandSpaces.sendToBot", new_callable=AsyncMock
            ) as mock_bot,
            patch("ikabot.function.searchForIslandSpaces.wait", side_effect=fake_wait),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await do_it.__wrapped__(session, time=10)

        mock_bot.assert_awaited_once()
        self.assertIn("Player Bob created a new city Beta", mock_bot.await_args.args[1])
        self.assertEqual(session.setStatus.call_count, 2)


class TestSearchForIslandSpacesConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_configurator_checks_telegram(self):
        session = MagicMock()
        with (
            patch(
                "ikabot.function.searchForIslandSpaces.discordDataIsValidAsync",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "ikabot.function.searchForIslandSpaces.checkTelegramData",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            self.assertIsNone(await searchForIslandSpaces(session, None, None, []))

    async def test_configurator_cancel_and_dynamic_schema(self):
        session = MagicMock()
        seen = {}

        async def _capture(_title, fields, **_kw):
            seen.update({f.key: f for f in fields})
            return None

        with (
            patch(
                "ikabot.function.searchForIslandSpaces.discordDataIsValidAsync",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "ikabot.function.searchForIslandSpaces.checkTelegramData",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch("ikabot.function.searchForIslandSpaces.tui_form", side_effect=_capture),
        ):
            self.assertIsNone(await searchForIslandSpaces(session, None, None, []))

        self.assertEqual(
            list(seen.keys()),
            ["mode", "x", "y", "add_another", "waiting_time", "notify_fights"],
        )
        self.assertEqual(seen["x"].indent, 2)
        self.assertEqual(seen["y"].indent, 2)
        self.assertEqual(seen["add_another"].indent, 2)
        self.assertEqual(seen["waiting_time"].default, 20)
        self.assertEqual(seen["waiting_time"].min_val, 3)
        self.assertFalse(seen["x"].visible_when({"mode": "own"}))
        self.assertTrue(seen["x"].visible_when({"mode": "custom"}))
        self.assertFalse(seen["y"].visible_when({"mode": "own"}))
        self.assertTrue(seen["y"].visible_when({"mode": "custom"}))
        self.assertFalse(seen["add_another"].visible_when({"mode": "own"}))
        self.assertTrue(seen["add_another"].visible_when({"mode": "custom"}))

    async def test_configurator_own_islands_round_trips_through_prepare(self):
        session = MagicMock()
        with (
            patch("ikabot.function.searchForIslandSpaces.discordDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch("ikabot.function.searchForIslandSpaces.checkTelegramData", new_callable=AsyncMock, return_value=True),
            patch(
                "ikabot.function.searchForIslandSpaces.tui_form",
                new_callable=AsyncMock,
                return_value={
                    "mode": "own",
                    "x": None,
                    "y": None,
                    "add_another": False,
                    "waiting_time": 15,
                    "notify_fights": False,
                },
            ) as mock_form,
            patch("ikabot.function.searchForIslandSpaces.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await searchForIslandSpaces(session, None, None, [])
        mock_form.assert_awaited_once()
        self.assertEqual(
            cfg,
            {"session": session, "islandList": [], "time": 15, "fights": "n"},
        )
        mock_msg.assert_awaited_once()
        with patch("ikabot.function.searchForIslandSpaces.requireNotificationsAsync", new_callable=AsyncMock):
            prepared = await prepare_searchForIslandSpaces(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"time": 15, "islandList": [], "fights": "n"})

    async def test_configurator_custom_islands_retry_preserves_defaults_and_subtitle_error(self):
        session = MagicMock()
        calls = []

        async def _fake_form(title, fields, **kwargs):
            calls.append(({f.key: f.default for f in fields}, kwargs.get("subtitle")))
            if len(calls) == 1:
                return {
                    "mode": "custom",
                    "x": 99,
                    "y": 99,
                    "add_another": False,
                    "waiting_time": 10,
                    "notify_fights": True,
                }
            return {
                "mode": "custom",
                "x": 50,
                "y": 60,
                "add_another": False,
                "waiting_time": 10,
                "notify_fights": True,
            }

        with (
            patch("ikabot.function.searchForIslandSpaces.discordDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch("ikabot.function.searchForIslandSpaces.checkTelegramData", new_callable=AsyncMock, return_value=True),
            patch("ikabot.function.searchForIslandSpaces.tui_form", side_effect=_fake_form),
            patch(
                "ikabot.function.searchForIslandSpaces.islandIdFromCoords",
                new_callable=AsyncMock,
                side_effect=[ValueError("no island found at 99:99"), "4321"],
            ),
            patch("ikabot.function.searchForIslandSpaces.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await searchForIslandSpaces(session, None, None, [])

        self.assertEqual(len(calls), 2)
        # Second form call preserves user's previous entries as defaults and surfaces error in subtitle!
        retry_defaults, retry_subtitle = calls[1]
        self.assertEqual(retry_defaults["mode"], "custom")
        self.assertEqual(retry_defaults["x"], 99)
        self.assertEqual(retry_defaults["y"], 99)
        self.assertEqual(retry_defaults["waiting_time"], 10)
        self.assertTrue(retry_defaults["notify_fights"])
        self.assertIn("no island found at 99:99", retry_subtitle)

        self.assertEqual(
            cfg,
            {"session": session, "islandList": ["4321"], "time": 10, "fights": "y"},
        )
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "success")

        with patch("ikabot.function.searchForIslandSpaces.requireNotificationsAsync", new_callable=AsyncMock):
            prepared = await prepare_searchForIslandSpaces(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"time": 10, "islandList": ["4321"], "fights": "y"})


if __name__ == "__main__":
    unittest.main()

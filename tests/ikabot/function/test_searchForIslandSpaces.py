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


@patch("ikabot.function.searchForIslandSpaces.requireNotifications")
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


if __name__ == "__main__":
    unittest.main()

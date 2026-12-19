import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.activateShrine import WAIT_TIME, do_it, prepare_activateShrine


@patch("ikabot.function.activateShrine.findShrine", new_callable=AsyncMock, return_value=("111", 7))
class TestPrepareActivateShrine(unittest.IsolatedAsyncioTestCase):
    async def test_fills_in_the_god_names_and_the_wait_time(self, _mock_shrine):
        self.assertEqual(
            await prepare_activateShrine(MagicMock(), godids=[2, "4"], mode=3, times=2),
            {
                "godids": [2, 4],
                "mode": 3,
                "times": 2,
                "selected_gods": "Dionysus, Plutus",
                "wait_time": WAIT_TIME,
            },
        )

    async def test_mode_two_ignores_times(self, _mock_shrine):
        self.assertEqual((await prepare_activateShrine(MagicMock(), godids=[1], mode=2))["times"], 0)

    async def test_modes_one_and_three_need_times(self, _mock_shrine):
        with self.assertRaisesRegex(ValueError, "times must be at least 1, got 0"):
            await prepare_activateShrine(MagicMock(), godids=[1], mode=1)

    async def test_rejects_unknown_gods(self, _mock_shrine):
        with self.assertRaisesRegex(ValueError, "godids must be at most 6, got 7"):
            await prepare_activateShrine(MagicMock(), godids=[7], mode=2)
        with self.assertRaisesRegex(ValueError, "godids must be a list of gods"):
            await prepare_activateShrine(MagicMock(), godids=[], mode=2)

    async def test_rejects_an_unknown_mode(self, _mock_shrine):
        with self.assertRaisesRegex(ValueError, "mode must be at most 3, got 4"):
            await prepare_activateShrine(MagicMock(), godids=[1], mode=4)

    async def test_needs_the_shrine(self, mock_shrine):
        mock_shrine.return_value = (None, None)
        with self.assertRaisesRegex(ValueError, "Shrine of Olympus"):
            await prepare_activateShrine(MagicMock(), godids=[1], mode=2)


class TestActivateShrineTask(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.activateShrine.asyncio.sleep", new_callable=AsyncMock)
    @patch("ikabot.function.activateShrine.donateShrine", new_callable=AsyncMock, return_value=(100, "now", "ok"))
    @patch("ikabot.function.activateShrine.getFavor", new_callable=AsyncMock, return_value=200)
    @patch("ikabot.function.activateShrine.findShrine", new_callable=AsyncMock, return_value=("111", 7))
    async def test_mode_one_donates_and_uses_asyncio_sleep(self, _shrine, _favor, mock_donate, mock_sleep):
        session = MagicMock()
        await do_it.__wrapped__(session, godids=[1, 2], mode=1, times=1)
        self.assertEqual(mock_donate.await_count, 2)
        self.assertEqual(mock_sleep.await_count, 2)


if __name__ == "__main__":
    unittest.main()

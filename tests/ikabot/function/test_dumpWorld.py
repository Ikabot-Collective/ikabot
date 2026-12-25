import gzip
import inspect
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import ikabot.function.dumpWorld as dumpWorldMod
from ikabot.function.dumpWorld import (
    do_dumpWorld,
    do_it,
    dump_islands,
    dumpWorld,
    prepare_dumpWorld,
)


class TestPrepareDumpWorld(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_to_a_full_dump_of_the_whole_map(self):
        self.assertEqual(
            await prepare_dumpWorld(MagicMock()),
            {"waiting_time": 1.5, "coords": None, "radius": None, "shallow": False, "non_empty_islands": False},
        )

    async def test_a_part_of_the_map(self):
        config = await prepare_dumpWorld(MagicMock(), coords="50:60", non_empty_islands="y")
        self.assertEqual((config["coords"], config["radius"], config["non_empty_islands"]), ([50, 60], 15, True))
        self.assertEqual((await prepare_dumpWorld(MagicMock(), coords=[50, 60], radius=5))["radius"], 5)
        self.assertEqual((await prepare_dumpWorld(MagicMock(), coords="(50, 60)"))["coords"], [50, 60])

    async def test_the_menu_progress_screen_is_never_used_from_the_cli(self):
        # a config saved from the menu has show_progress on
        self.assertNotIn("show_progress", await prepare_dumpWorld(MagicMock(), shallow=True, show_progress=True))

    async def test_rejects_bad_values(self):
        with self.assertRaisesRegex(ValueError, "waiting_time must be between 0 and 10 seconds, got 1500$"):
            await prepare_dumpWorld(MagicMock(), waiting_time=1500)
        with self.assertRaisesRegex(ValueError, "waiting_time must be a number of seconds"):
            await prepare_dumpWorld(MagicMock(), waiting_time="fast")
        with self.assertRaisesRegex(ValueError, "waiting_time must be a number of seconds"):
            await prepare_dumpWorld(MagicMock(), waiting_time=True)
        with self.assertRaisesRegex(ValueError, "coords must be"):
            await prepare_dumpWorld(MagicMock(), coords="50")
        with self.assertRaisesRegex(ValueError, "coords x must be at most 100"):
            await prepare_dumpWorld(MagicMock(), coords=[150, 60])
        with self.assertRaisesRegex(ValueError, "radius needs coords"):
            await prepare_dumpWorld(MagicMock(), radius=10)
        with self.assertRaisesRegex(ValueError, "only work with shallow false"):
            await prepare_dumpWorld(MagicMock(), shallow=True, coords="50:60")


@patch("ikabot.function.dumpWorld.setInfoSignal")
@patch("ikabot.function.dumpWorld.sendToBot", new_callable=AsyncMock)
@patch("ikabot.function.dumpWorld.enter")
@patch(
    "ikabot.function.dumpWorld.do_it",
    new_callable=AsyncMock,
    return_value="/home/user/ikabot_world_dumps/s301-en/dump.json.gz",
)
class TestDumpWorldTask(unittest.IsolatedAsyncioTestCase):
    async def test_without_a_console_reports_the_file_and_does_not_wait_for_enter(
        self, _mock_do_it, mock_enter, mock_bot, _mock_info
    ):
        session = MagicMock()
        await do_dumpWorld.__wrapped__(session, shallow=True)
        mock_enter.assert_not_called()
        # the user gets the dump's path via status and bot notification
        self.assertIn("dump.json.gz", session.setStatus.call_args.args[0])
        self.assertIn("dump.json.gz", mock_bot.await_args.args[1])

    async def test_even_with_legacy_show_progress_flag_uses_setStatus_and_no_enter(
        self, _mock_do_it, mock_enter, mock_bot, _mock_info
    ):
        session = MagicMock()
        await do_dumpWorld.__wrapped__(session, shallow=True, show_progress=True)
        mock_enter.assert_not_called()
        session.setStatus.assert_called_once()
        mock_bot.assert_awaited_once()


class TestDumpWorldAsyncDetails(unittest.IsolatedAsyncioTestCase):
    def test_async_signatures_and_no_stdout_thread(self):
        self.assertTrue(inspect.iscoroutinefunction(prepare_dumpWorld))
        self.assertTrue(inspect.iscoroutinefunction(do_dumpWorld))
        self.assertTrue(inspect.iscoroutinefunction(do_dumpWorld.__wrapped__))
        self.assertTrue(inspect.iscoroutinefunction(dumpWorld))
        self.assertTrue(getattr(dumpWorld, "_blocking", False))
        self.assertTrue(inspect.iscoroutinefunction(do_it))
        self.assertTrue(inspect.iscoroutinefunction(dump_islands))
        self.assertFalse(hasattr(dumpWorldMod, "update_terminal"))
        self.assertFalse(hasattr(dumpWorldMod, "update_task_status"))

    async def test_shallow_do_it_reports_progress_via_setStatus_and_writes_gz(self):
        session = MagicMock()
        session.mundo = "301"
        session.servidor = "en"
        session.username = "Tester"
        area_payload = json.dumps(
            {
                "data": {
                    "10": {
                        "20": ["58", "Phytios", "1", "2", "5", "4", "9", "12", 0, "0", "0", "0"]
                    }
                }
            }
        )
        empty_payload = json.dumps({"data": {}})
        session.post = AsyncMock(
            side_effect=[area_payload, empty_payload, empty_payload, empty_payload]
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                patch.dict(os.environ, {dumpWorldMod.home: tmpdir}),
                patch("ikabot.function.dumpWorld.asyncio.sleep", new_callable=AsyncMock),
            ):
                dump_path = await do_it(session, 0, None, None, True, False)

            self.assertTrue(os.path.isfile(dump_path))
            with gzip.open(dump_path, "rb") as fh:
                dumped = json.load(fh)
            self.assertEqual(dumped["name"], "s301-en")
            self.assertTrue(dumped["shallow"])
            self.assertEqual(len(dumped["islands"]), 1)
            self.assertEqual(dumped["islands"][0]["id"], "58")

        self.assertGreaterEqual(session.setStatus.call_count, 5)

    async def test_dump_islands_retries_once_and_updates_status(self):
        session = MagicMock()
        session.get = AsyncMock(side_effect=[RuntimeError("transient"), "<html>island</html>"])
        world = {"islands": []}

        with (
            patch("ikabot.function.dumpWorld.getIsland", return_value={"id": "58", "x": 10, "y": 20}),
            patch("ikabot.function.dumpWorld.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        ):
            await dump_islands(world, [(58, 10, 20)], 0.5, session)

        self.assertEqual(session.get.await_count, 2)
        self.assertEqual(len(world["islands"]), 1)
        mock_sleep.assert_awaited_once_with(0.5)
        session.setStatus.assert_called_once()

    def test_filter_on_condition_uses_ast_constant_for_python_314(self):
        island = {"wood_lvl": 12, "luxury_lvl": 8, "players": 5, "x": 50, "y": 50}
        self.assertTrue(dumpWorldMod.filter_on_condition(island, "wood_lvl > 10 and luxury_lvl < 10 and players == 5"))
        self.assertFalse(dumpWorldMod.filter_on_condition(island, "wood_lvl > 20"))
        self.assertFalse(dumpWorldMod.filter_on_condition(island, "luxury_lvl < 5"))
        self.assertFalse(dumpWorldMod.filter_on_condition(island, "players == 3"))
        # Verify source has no Python-3.14-removed ast.Num references
        src = inspect.getsource(dumpWorldMod.filter_on_condition)
        self.assertNotIn("ast.Num", src)
        self.assertIn("ast.Constant", src)


if __name__ == "__main__":
    unittest.main()

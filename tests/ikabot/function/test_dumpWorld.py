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
@patch("ikabot.function.dumpWorld.tui_message", new_callable=AsyncMock)
@patch(
    "ikabot.function.dumpWorld.do_it",
    new_callable=AsyncMock,
    return_value="/home/user/ikabot_world_dumps/s301-en/dump.json.gz",
)
class TestDumpWorldTask(unittest.IsolatedAsyncioTestCase):
    async def test_without_a_console_reports_the_file_and_does_not_wait_for_enter(
        self, _mock_do_it, mock_tui_msg, mock_bot, _mock_info
    ):
        session = MagicMock()
        await do_dumpWorld.__wrapped__(session, shallow=True)
        mock_tui_msg.assert_not_awaited()
        # the user gets the dump's path via status and bot notification
        self.assertIn("dump.json.gz", session.setStatus.call_args.args[0])
        self.assertIn("dump.json.gz", mock_bot.await_args.args[1])

    async def test_even_with_legacy_show_progress_flag_uses_setStatus_and_no_enter(
        self, _mock_do_it, mock_tui_msg, mock_bot, _mock_info
    ):
        session = MagicMock()
        await do_dumpWorld.__wrapped__(session, shallow=True, show_progress=True)
        mock_tui_msg.assert_not_awaited()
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
        self.assertTrue(inspect.iscoroutinefunction(dumpWorldMod.view_dump))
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


class TestDumpWorldConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_configurator_cancel_and_dynamic_schema(self):
        session = MagicMock()

        # Cancel at main menu
        with patch("ikabot.function.dumpWorld.tui_select", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await dumpWorld(session, None, None, []))

        # Cancel single dynamic dump form & verify dynamic visibility schema
        seen = {}

        async def _capture(_title, fields, **kwargs):
            seen["fields"] = {f.key: f for f in fields}
            seen["info"] = kwargs.get("info", "")
            return None

        with (
            patch("ikabot.function.dumpWorld.tui_select", new_callable=AsyncMock, return_value="dump"),
            patch("ikabot.function.dumpWorld.tui_form", side_effect=_capture),
        ):
            self.assertIsNone(await dumpWorld(session, None, None, []))

        self.assertIn("ACCOUNT IDENTIFYING INFORMATION", seen["info"])
        fmap = seen["fields"]
        self.assertEqual(
            list(fmap.keys()),
            ["delay_ms", "shallow", "partial", "x", "y", "radius", "non_empty"],
        )
        self.assertFalse(fmap["partial"].visible_when({"shallow": True}))
        self.assertTrue(fmap["partial"].visible_when({"shallow": False}))
        for subkey in ("x", "y", "radius", "non_empty"):
            self.assertEqual(fmap[subkey].indent, 2)
            self.assertFalse(fmap[subkey].visible_when({"shallow": False, "partial": False}))
            self.assertFalse(fmap[subkey].visible_when({"shallow": True, "partial": True}))
            self.assertTrue(fmap[subkey].visible_when({"shallow": False, "partial": True}))

    async def test_configurator_shallow_dump_round_trips_through_prepare(self):
        session = MagicMock()
        with (
            patch("ikabot.function.dumpWorld.tui_select", new_callable=AsyncMock, return_value="dump"),
            patch(
                "ikabot.function.dumpWorld.tui_form",
                new_callable=AsyncMock,
                return_value={
                    "delay_ms": 500,
                    "shallow": True,
                    "partial": False,
                    "x": None,
                    "y": None,
                    "radius": 15,
                    "non_empty": False,
                },
            ) as mock_form,
            patch("ikabot.function.dumpWorld.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await dumpWorld(session, None, None, [])

        mock_form.assert_awaited_once()
        self.assertEqual(
            cfg,
            {
                "session": session,
                "waiting_time": 0.5,
                "coords": None,
                "radius": None,
                "shallow": True,
                "non_empty_islands": False,
            },
        )
        mock_msg.assert_awaited_once()
        prepared = await prepare_dumpWorld(
            session, **{k: v for k, v in cfg.items() if k != "session"}
        )
        self.assertEqual(
            prepared,
            {
                "waiting_time": 0.5,
                "coords": None,
                "radius": None,
                "shallow": True,
                "non_empty_islands": False,
            },
        )

    async def test_configurator_partial_dump_retry_preserves_defaults_and_prepare_round_trip(self):
        session = MagicMock()
        calls = []

        async def _fake_form(_title, fields, **kwargs):
            calls.append(({f.key: f.default for f in fields}, kwargs.get("subtitle")))
            if len(calls) == 1:
                return {
                    "delay_ms": 1500,
                    "shallow": False,
                    "partial": True,
                    "x": 50,
                    "y": None,
                    "radius": 10,
                    "non_empty": True,
                }
            return {
                "delay_ms": 1500,
                "shallow": False,
                "partial": True,
                "x": 50,
                "y": 60,
                "radius": 10,
                "non_empty": True,
            }

        with (
            patch("ikabot.function.dumpWorld.tui_select", new_callable=AsyncMock, return_value="dump"),
            patch("ikabot.function.dumpWorld.tui_form", side_effect=_fake_form),
            patch("ikabot.function.dumpWorld.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await dumpWorld(session, None, None, [])

        self.assertEqual(len(calls), 2)
        retry_defaults, retry_sub = calls[1]
        self.assertEqual(retry_defaults["x"], 50)
        self.assertEqual(retry_defaults["radius"], 10)
        self.assertTrue(retry_defaults["non_empty"])
        self.assertIn("both Center X and Center Y", retry_sub)

        self.assertEqual(
            cfg,
            {
                "session": session,
                "waiting_time": 1.5,
                "coords": (50, 60),
                "radius": 10,
                "shallow": False,
                "non_empty_islands": True,
            },
        )
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "success")

        prepared = await prepare_dumpWorld(
            session, **{k: v for k, v in cfg.items() if k != "session"}
        )
        self.assertEqual(
            prepared,
            {
                "waiting_time": 1.5,
                "coords": [50, 60],
                "radius": 10,
                "shallow": False,
                "non_empty_islands": True,
            },
        )

    async def test_view_dump_uses_tui_view_for_map_alliance_and_coords(self):
        session = MagicMock()
        sample_dump = {
            "name": "s301-en",
            "shallow": False,
            "islands": [
                {
                    "id": "58",
                    "x": 10,
                    "y": 20,
                    "name": "Phytios",
                    "tradegood": 1,
                    "wonder": "5",
                    "wonderLevel": 5,
                    "resourceLevel": 12,
                    "tradegoodLevel": 10,
                    "avatarScores": {"100": {"building_score_main": "123,400"}},
                    "cities": [
                        {
                            "type": "city",
                            "Name": "Alice",
                            "Id": "100",
                            "state": "",
                            "AllyTag": "ALLY",
                        }
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            dump_dir = os.path.join(tmpdir, "ikabot_world_dumps", "s301-en")
            os.makedirs(dump_dir, exist_ok=True)
            dump_file = os.path.join(dump_dir, "2026_01_01.json.gz").replace("\\", "/")
            with gzip.open(dump_file, "wb") as fh:
                fh.write(json.dumps(sample_dump).encode("utf-8"))

            with (
                patch.dict(os.environ, {dumpWorldMod.home: tmpdir}),
                patch(
                    "ikabot.function.dumpWorld.tui_select",
                    new_callable=AsyncMock,
                    side_effect=["view", dump_file, "map", "alliance", "coords", None],
                ),
                patch(
                    "ikabot.function.dumpWorld.tui_input",
                    new_callable=AsyncMock,
                    return_value="ALLY",
                ),
                patch(
                    "ikabot.function.dumpWorld.tui_form",
                    new_callable=AsyncMock,
                    return_value={"x": 10, "y": 20},
                ),
                patch(
                    "ikabot.function.dumpWorld.tui_confirm",
                    new_callable=AsyncMock,
                    side_effect=[False, False],
                ),
                patch("ikabot.function.dumpWorld.tui_view", new_callable=AsyncMock) as mock_view,
            ):
                res = await dumpWorld(session, None, None, [])

        self.assertIsNone(res)
        self.assertEqual(mock_view.await_count, 3)
        self.assertIn("Selected islands", mock_view.await_args_list[0].args[1])
        self.assertIn("Alice", mock_view.await_args_list[1].args[1])
        self.assertIn("Phytios", mock_view.await_args_list[2].args[1])


if __name__ == "__main__":
    unittest.main()

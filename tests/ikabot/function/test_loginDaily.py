import asyncio
import inspect
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.loginDaily import (
    TASK_FUNCTIONS,
    cinema_seconds_left,
    do_it,
    is_collectable,
    loginDaily,
    prepare_loginDaily,
)

OWN_CITIES = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})


@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestPrepareLoginDaily(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_wine_city_is_required(self, _mock_ids):
        self.assertEqual(
            await prepare_loginDaily(MagicMock(), wine_city=111),
            {
                "wine_city": "111",
                "wood_city": None,
                "luxury_city": None,
                "favour_tasks": [],
                "collect_ambrosia": False,
            },
        )

    async def test_takes_ids_and_short_task_keys(self, _mock_ids):
        config = await prepare_loginDaily(
            MagicMock(),
            wine_city="111",
            wood_city="222",
            luxury_city=222,
            favour_tasks=["look", "Resource", "look"],
            collect_ambrosia="y",
        )
        self.assertEqual(config["wood_city"], "222")
        self.assertEqual(config["luxury_city"], "222")
        self.assertEqual(config["favour_tasks"], ["look", "resource"])
        self.assertIs(config["collect_ambrosia"], True)

    async def test_all_selects_every_task(self, _mock_ids):
        config = await prepare_loginDaily(MagicMock(), wine_city=111, favour_tasks="all")
        self.assertEqual(config["favour_tasks"], list(TASK_FUNCTIONS))

    async def test_accepts_a_config_saved_by_an_older_menu(self, _mock_ids):
        config = await prepare_loginDaily(
            MagicMock(),
            wine_city={"id": 111, "name": "Alpha", "position": []},
            wood_city={"id": 222, "name": "Beta"},
            luxury_city=None,
            favour_tasks=["Collect resource favour", "Look at hightscore/shop/inventory", "Complete 2/all tasks"],
            collect_ambrosia=True,
        )
        self.assertEqual(config["wine_city"], "111")
        self.assertEqual(config["wood_city"], "222")
        self.assertEqual(config["favour_tasks"], ["resource", "look", "complete"])

    async def test_rejects_bad_values(self, _mock_ids):
        with self.assertRaisesRegex(ValueError, "wine_city 999 is not one of your cities. Your cities: 111 \\(Alpha\\)"):
            await prepare_loginDaily(MagicMock(), wine_city=999)
        with self.assertRaisesRegex(ValueError, "luxury_city must be an id"):
            await prepare_loginDaily(MagicMock(), wine_city=111, luxury_city="Beta")
        with self.assertRaisesRegex(ValueError, "unknown task 'highscore', use resource, look, online, complete"):
            await prepare_loginDaily(MagicMock(), wine_city=111, favour_tasks=["highscore"])
        with self.assertRaisesRegex(ValueError, 'favour_tasks must be a list of tasks or "all"'):
            await prepare_loginDaily(MagicMock(), wine_city=111, favour_tasks="look")


class TestLoginDailyAsync(unittest.IsolatedAsyncioTestCase):
    def test_async_signatures(self):
        self.assertTrue(inspect.iscoroutinefunction(prepare_loginDaily))
        self.assertTrue(inspect.iscoroutinefunction(do_it))
        self.assertTrue(inspect.iscoroutinefunction(do_it.__wrapped__))
        self.assertTrue(inspect.iscoroutinefunction(loginDaily))
        for fn in TASK_FUNCTIONS.values():
            self.assertTrue(inspect.iscoroutinefunction(fn))
        self.assertFalse(inspect.iscoroutinefunction(is_collectable))
        self.assertFalse(inspect.iscoroutinefunction(cinema_seconds_left))

    async def test_do_it_collects_daily_bonus_and_fountain_then_cancels(self):
        session = MagicMock()
        session.post = AsyncMock(
            side_effect=[
                "<html>wine city</html>",
                "ok",
                '<html><div class="fountain_active"></div></html>',
                "fountain_ok",
            ]
        )

        async def fake_wait(seconds, maxrandom=0):
            if seconds > 10:
                raise asyncio.CancelledError()

        with (
            patch("ikabot.function.loginDaily.setInfoSignal"),
            patch(
                "ikabot.function.loginDaily.getIdsOfCities",
                new_callable=AsyncMock,
                return_value=OWN_CITIES,
            ),
            patch("ikabot.function.loginDaily.wait", side_effect=fake_wait),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await do_it.__wrapped__(session, wine_city="111")

        self.assertEqual(session.post.await_count, 4)
        self.assertIn("giveDailyActivityBonus", session.post.await_args_list[1].args[0])
        self.assertIn("AmbrosiaFountainActions", session.post.await_args_list[3].args[0])
        session.setStatus.assert_called_once()

    async def test_favour_task_helpers_await_session_and_wait(self):
        session = MagicMock()
        session.post = AsyncMock(return_value="ok")
        collectable_row = (
            'taskId=10\\" smallright progress details>100< left small progress details>100<'
        )
        not_done_row = (
            'task_amount_23 smallright progress details>10< left small progress details>30<'
        )
        with patch("ikabot.function.loginDaily.wait", new_callable=AsyncMock) as mock_wait:
            ewt = await TASK_FUNCTIONS["resource"](
                session, [collectable_row, not_done_row], "111", 10000
            )
            self.assertEqual(ewt, 10000)
            session.post.assert_awaited_once()
            mock_wait.assert_awaited_once_with(1)

            ewt2 = await TASK_FUNCTIONS["online"](session, [not_done_row], "111", 10000)
            self.assertEqual(ewt2, 31 * 60)


class TestLoginDailyConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_configurator_no_cities_or_cancel_returns_none(self):
        session = MagicMock()

        # No cities -> warning + None
        with (
            patch("ikabot.function.loginDaily.getIdsOfCities", new_callable=AsyncMock, return_value=([], {})),
            patch("ikabot.function.loginDaily.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            self.assertIsNone(await loginDaily(session, None, None, []))
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "warning")

        # Cancel single-screen form -> None
        with (
            patch("ikabot.function.loginDaily.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES),
            patch("ikabot.function.loginDaily.tui_form", new_callable=AsyncMock, return_value=None) as mock_form,
        ):
            self.assertIsNone(await loginDaily(session, None, None, []))
        mock_form.assert_awaited_once()

    async def test_configurator_single_screen_dynamic_form_schema(self):
        session = MagicMock()
        captured = {}

        async def _capture_form(title, fields, **kwargs):
            captured["title"] = title
            captured["fields"] = {f.key: f for f in fields}
            captured["kwargs"] = kwargs
            return None

        with (
            patch("ikabot.function.loginDaily.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES),
            patch("ikabot.function.loginDaily.tui_form", side_effect=_capture_form),
        ):
            await loginDaily(session, None, None, [])

        self.assertEqual(captured["title"], "Login Daily")
        self.assertEqual(captured["kwargs"].get("submit_label"), "Start Login Daily")
        fmap = captured["fields"]
        self.assertEqual(
            list(fmap.keys()),
            [
                "wine_city",
                "cinetheatre",
                "wood_city",
                "luxury_city",
                "collect_ambrosia",
                "collect_favour",
                "favour_tasks",
            ],
        )
        # Verify dynamic visibility predicates & indentation
        self.assertEqual(fmap["wood_city"].indent, 2)
        self.assertEqual(fmap["luxury_city"].indent, 2)
        self.assertEqual(fmap["favour_tasks"].indent, 2)
        self.assertEqual(fmap["favour_tasks"].kind, "multi_select")
        self.assertFalse(fmap["wood_city"].visible_when({"cinetheatre": False}))
        self.assertTrue(fmap["wood_city"].visible_when({"cinetheatre": True}))
        self.assertFalse(fmap["luxury_city"].visible_when({"cinetheatre": False}))
        self.assertTrue(fmap["luxury_city"].visible_when({"cinetheatre": True}))
        self.assertFalse(fmap["favour_tasks"].visible_when({"collect_favour": False}))
        self.assertTrue(fmap["favour_tasks"].visible_when({"collect_favour": True}))
        # Verify requested defaults: cinetheatre, ambrosia, favour, and all 4 sub-checkboxes enabled
        self.assertIs(fmap["cinetheatre"].default, True)
        self.assertIs(fmap["collect_ambrosia"].default, True)
        self.assertIs(fmap["collect_favour"].default, True)
        self.assertEqual(
            fmap["favour_tasks"].default,
            ["resource", "look", "online", "complete"],
        )

    async def test_configurator_full_options_round_trips_through_prepare(self):
        session = MagicMock()
        with (
            patch("ikabot.function.loginDaily.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES),
            patch(
                "ikabot.function.loginDaily.tui_form",
                new_callable=AsyncMock,
                return_value={
                    "wine_city": "111",
                    "cinetheatre": True,
                    "wood_city": "222",
                    "luxury_city": "222",
                    "collect_ambrosia": True,
                    "collect_favour": True,
                    "favour_tasks": ["complete", "resource", "look"],
                },
            ) as mock_form,
            patch("ikabot.function.loginDaily.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await loginDaily(session, None, None, [])

        mock_form.assert_awaited_once()
        self.assertEqual(
            cfg,
            {
                "session": session,
                "wine_city": "111",
                "wood_city": "222",
                "luxury_city": "222",
                "favour_tasks": ["resource", "look", "complete"],
                "collect_ambrosia": True,
            },
        )
        mock_msg.assert_awaited_once()

        with patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES):
            prepared = await prepare_loginDaily(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(
            prepared,
            {
                "wine_city": "111",
                "wood_city": "222",
                "luxury_city": "222",
                "favour_tasks": ["resource", "look", "complete"],
                "collect_ambrosia": True,
            },
        )

    async def test_configurator_minimal_options_round_trips_through_prepare(self):
        session = MagicMock()
        with (
            patch("ikabot.function.loginDaily.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES),
            patch(
                "ikabot.function.loginDaily.tui_form",
                new_callable=AsyncMock,
                return_value={
                    "wine_city": "111",
                    "cinetheatre": False,
                    "wood_city": "111",
                    "luxury_city": "111",
                    "collect_ambrosia": False,
                    "collect_favour": False,
                    "favour_tasks": list(TASK_FUNCTIONS.keys()),
                },
            ),
            patch("ikabot.function.loginDaily.tui_message", new_callable=AsyncMock),
        ):
            cfg = await loginDaily(session, None, None, [])
        self.assertEqual(
            cfg,
            {
                "session": session,
                "wine_city": "111",
                "wood_city": None,
                "luxury_city": None,
                "favour_tasks": [],
                "collect_ambrosia": False,
            },
        )
        with patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES):
            prepared = await prepare_loginDaily(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(
            prepared,
            {
                "wine_city": "111",
                "wood_city": None,
                "luxury_city": None,
                "favour_tasks": [],
                "collect_ambrosia": False,
            },
        )

    async def test_configurator_interactive_vt100_reactive_toggle_and_prepare(self):
        import io
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output.vt100 import Vt100_Output
        import prompt_toolkit.application as pt_app_mod
        from ikabot.helpers.tui import tui_form as real_tui_form

        session = MagicMock()
        cities_rich = (
            ["111", "222"],
            {
                "111": {"name": "Alpha", "tradegood": "1", "coords": "[10:10]"},
                "222": {"name": "Beta", "tradegood": "2", "coords": "[10:11]"},
            },
        )
        raw_out = io.StringIO()
        vt_out = Vt100_Output(raw_out, get_size=lambda: Size(rows=24, columns=80))
        last_screen = [None]
        real_app = pt_app_mod.Application

        def _spy_app(*args, **kwargs):
            app = real_app(*args, **kwargs)
            app.after_render += lambda a: last_screen.__setitem__(0, a.renderer.last_rendered_screen)
            return app

        def _screen_text():
            scr = last_screen[0]
            if scr is None:
                return ""
            return "\n".join(
                "".join(scr.data_buffer[y][x].char for x in range(80)).rstrip()
                for y in range(24)
            )

        async def _wait_text(needle, timeout=1.5):
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while loop.time() < deadline:
                if needle in _screen_text():
                    return True
                await asyncio.sleep(0.015)
            return needle in _screen_text()

        with create_pipe_input() as pi:
            async def _bound_form(*args, **kwargs):
                kwargs["input"] = pi
                kwargs["output"] = vt_out
                return await real_tui_form(*args, **kwargs)

            async def _drive():
                try:
                    self.assertTrue(await _wait_text("Daily bonus wine city"))
                    # New defaults: cinetheatre, ambrosia, favour, and all subfields start visible/enabled
                    self.assertIn("Cinetheatre wood city", _screen_text())
                    self.assertIn("Cinetheatre luxury city", _screen_text())
                    self.assertIn("Favour tasks", _screen_text())
                    # Down -> cinetheatre, Space -> hides wood_city & luxury_city!
                    pi.send_text("\x1b[B ")
                    await asyncio.sleep(0.05)
                    self.assertNotIn("Cinetheatre wood city", _screen_text())
                    # Space again -> reveals wood_city & luxury_city!
                    pi.send_text(" ")
                    self.assertTrue(await _wait_text("Cinetheatre wood city"))
                    self.assertIn("Cinetheatre luxury city", _screen_text())
                    # Down -> wood_city, Right -> Beta (222)
                    # Down -> luxury_city, Right -> Beta (222)
                    # (collect_ambrosia and collect_favour already default to True)
                    pi.send_text("\x1b[B\x1b[C\x1b[B\x1b[C")
                    # Down -> collect_ambrosia, Down -> collect_favour, Space -> hides Favour tasks
                    pi.send_text("\x1b[B\x1b[B ")
                    await asyncio.sleep(0.05)
                    self.assertNotIn("Favour tasks", _screen_text())
                    # Space again -> reveals Favour tasks (all 4 still checked by default)
                    pi.send_text(" ")
                    self.assertTrue(await _wait_text("Favour tasks"))
                    # Submit via Ctrl+S
                    pi.send_text("\x13")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver = asyncio.create_task(_drive())
            with (
                patch.object(pt_app_mod, "Application", side_effect=_spy_app),
                patch("ikabot.function.loginDaily.getIdsOfCities", new_callable=AsyncMock, return_value=cities_rich),
                patch("ikabot.function.loginDaily.tui_form", side_effect=_bound_form),
                patch("ikabot.function.loginDaily.tui_message", new_callable=AsyncMock),
            ):
                cfg = await asyncio.wait_for(loginDaily(session, None, None, []), timeout=3.0)
            await driver

        self.assertEqual(
            cfg,
            {
                "session": session,
                "wine_city": "111",
                "wood_city": "222",
                "luxury_city": "222",
                "favour_tasks": list(TASK_FUNCTIONS.keys()),
                "collect_ambrosia": True,
            },
        )
        with patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=cities_rich):
            prepared = await prepare_loginDaily(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared["wine_city"], "111")
        self.assertEqual(prepared["wood_city"], "222")
        self.assertEqual(prepared["luxury_city"], "222")
        self.assertEqual(prepared["collect_ambrosia"], True)
        self.assertEqual(prepared["favour_tasks"], list(TASK_FUNCTIONS.keys()))


if __name__ == "__main__":
    unittest.main()

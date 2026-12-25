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
    async def test_configurator_cancel_at_each_step_returns_none(self):
        session = MagicMock()
        wine = {"id": "111", "name": "Alpha"}
        wood = {"id": "222", "name": "Beta"}

        # Cancel at wine city
        with patch("ikabot.function.loginDaily.chooseCity", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await loginDaily(session, None, None, []))

        # Cancel at cinetheatre confirm
        with (
            patch("ikabot.function.loginDaily.chooseCity", new_callable=AsyncMock, return_value=wine),
            patch("ikabot.function.loginDaily.tui_confirm", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await loginDaily(session, None, None, []))

        # Cancel at luxury city after choosing wood city
        with (
            patch("ikabot.function.loginDaily.chooseCity", new_callable=AsyncMock, side_effect=[wine, wood, None]),
            patch("ikabot.function.loginDaily.tui_confirm", new_callable=AsyncMock, return_value=True),
        ):
            self.assertIsNone(await loginDaily(session, None, None, []))

        # Cancel at favour multi-select
        with (
            patch("ikabot.function.loginDaily.chooseCity", new_callable=AsyncMock, return_value=wine),
            patch(
                "ikabot.function.loginDaily.tui_confirm",
                new_callable=AsyncMock,
                side_effect=[False, False, True],
            ),
            patch("ikabot.function.loginDaily.tui_multi_select", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await loginDaily(session, None, None, []))

    async def test_configurator_full_options_round_trips_through_prepare(self):
        session = MagicMock()
        wine = {"id": "111", "name": "Alpha"}
        wood = {"id": "222", "name": "Beta"}
        lux = {"id": "222", "name": "Beta"}

        with (
            patch(
                "ikabot.function.loginDaily.chooseCity",
                new_callable=AsyncMock,
                side_effect=[wine, wood, lux],
            ) as mock_choose,
            patch(
                "ikabot.function.loginDaily.tui_confirm",
                new_callable=AsyncMock,
                side_effect=[True, True, True],
            ),
            patch(
                "ikabot.function.loginDaily.tui_multi_select",
                new_callable=AsyncMock,
                return_value=["complete", "resource", "look"],
            ),
            patch("ikabot.function.loginDaily.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await loginDaily(session, None, None, [])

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
        for call in mock_choose.await_args_list:
            self.assertTrue(call.kwargs.get("allow_none"))
            self.assertTrue(call.kwargs.get("title"))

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
        wine = {"id": "111", "name": "Alpha"}
        with (
            patch("ikabot.function.loginDaily.chooseCity", new_callable=AsyncMock, return_value=wine),
            patch("ikabot.function.loginDaily.tui_confirm", new_callable=AsyncMock, side_effect=[False, False, False]),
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


if __name__ == "__main__":
    unittest.main()

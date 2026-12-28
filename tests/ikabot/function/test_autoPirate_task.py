import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import ikabot.function.autoPirate as autoPirate_mod
from ikabot.function.autoPirate import (
    getPirateFortressPoints,
    prepare_autoPirate,
    resolveCaptcha,
)

FORTRESS_CITY = [{"id": 7665, "name": "Alpha", "position": []}]
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@patch("ikabot.function.autoPirate.getPiracyCities", new_callable=AsyncMock, return_value=FORTRESS_CITY)
class TestPrepareAutoPirate(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch("ikabot.function.autoPirate.updateProcessListAsync", new_callable=AsyncMock, return_value=[])
        self.mock_processes = patcher.start()
        self.addCleanup(patcher.stop)

    async def test_fills_in_the_menu_defaults_and_a_small_city(self, mock_cities):
        config = await prepare_autoPirate(MagicMock(), pirateCount=50, pirateMissionChoice=1, autoConvert=True, convertPerMission="all")
        self.assertEqual(
            config,
            {
                "pirateCount": 50,
                "pirateSchedule": False,
                "pirateMissionChoice": 1,
                "pirateMissionDayChoice": None,
                "pirateMissionNightChoice": None,
                "dayStart": None,
                "dayEnd": None,
                "nightStart": None,
                "nightEnd": None,
                "autoConvert": "y",
                "convertPerMission": "all",
                "maxRandomWaitingTime": 0,
                "piracyCities": [{"id": "7665"}],
            },
        )
        mock_cities.assert_called_once_with(unittest.mock.ANY, 1)

    async def test_a_schedule_needs_both_missions_and_checks_the_hardest(self, mock_cities):
        config = await prepare_autoPirate(
            MagicMock(), pirateCount=10, pirateSchedule=True, pirateMissionDayChoice=1, pirateMissionNightChoice=5
        )
        self.assertIsNone(config["pirateMissionChoice"])
        self.assertEqual((config["pirateMissionDayChoice"], config["pirateMissionNightChoice"]), (1, 5))
        # the menu's hours when none are given
        self.assertEqual([config[k] for k in ("dayStart", "dayEnd", "nightStart", "nightEnd")], [10, 18, 19, 9])
        mock_cities.assert_called_once_with(unittest.mock.ANY, 5)
        with self.assertRaisesRegex(ValueError, "pirateMissionNightChoice must be a whole number, got None"):
            await prepare_autoPirate(MagicMock(), pirateCount=10, pirateSchedule="y", pirateMissionDayChoice=1)

    async def test_hours_are_kept_empty_without_a_schedule(self, _mock_cities):
        # a task started from the menu without a schedule runs at any hour, and so does its export
        config = await prepare_autoPirate(
            MagicMock(), pirateCount=5, pirateMissionChoice=2, dayStart=None, dayEnd=None, nightStart=None, nightEnd=None
        )
        self.assertEqual([config[k] for k in ("dayStart", "dayEnd", "nightStart", "nightEnd")], [None] * 4)

    async def test_a_saved_config_keeps_only_the_first_city_id(self, _mock_cities):
        config = await prepare_autoPirate(
            MagicMock(), pirateCount=5, pirateMissionChoice=2,
            piracyCities=[{"id": "8000", "name": "Beta", "position": ["lots", "of", "data"]}],
        )
        self.assertEqual(config["piracyCities"], [{"id": "8000"}])

    async def test_rejects_bad_values(self, _mock_cities):
        with self.assertRaisesRegex(ValueError, "pirateMissionChoice must be at most 9, got 10"):
            await prepare_autoPirate(MagicMock(), pirateCount=5, pirateMissionChoice=10)
        with self.assertRaisesRegex(ValueError, "pirateCount must be at least 1, got 0"):
            await prepare_autoPirate(MagicMock(), pirateCount=0, pirateMissionChoice=1)
        with self.assertRaisesRegex(ValueError, "dayStart must be at most 23, got 24"):
            await prepare_autoPirate(
                MagicMock(), pirateCount=5, pirateSchedule=True, pirateMissionDayChoice=1, pirateMissionNightChoice=1, dayStart=24
            )
        for bad in ("7665", 123, [{}]):
            with self.assertRaises(ValueError):
                await prepare_autoPirate(MagicMock(), pirateCount=5, pirateMissionChoice=1, piracyCities=bad)

    async def test_needs_a_fortress(self, mock_cities):
        mock_cities.return_value = []
        with self.assertRaisesRegex(ValueError, "pirate fortress able to do mission 7"):
            await prepare_autoPirate(MagicMock(), pirateCount=5, pirateMissionChoice=7)

    async def test_rejects_a_second_task_for_the_account(self, mock_cities):
        self.mock_processes.return_value = [
            {"pid": 111, "action": "alertAttacks"},
            {"pid": 20840, "action": "autoPirate"},
        ]
        with self.assertRaisesRegex(ValueError, r"autoPirate is already running for this account \(pid 20840\)"):
            await prepare_autoPirate(MagicMock(), pirateCount=1, pirateMissionChoice=1)
        mock_cities.assert_not_called()

    async def test_other_tasks_do_not_block_it(self, _mock_cities):
        self.mock_processes.return_value = [{"pid": 111, "action": "alertAttacks"}]
        self.assertEqual((await prepare_autoPirate(MagicMock(), pirateCount=1, pirateMissionChoice=1))["pirateCount"], 1)


class TestAutoPirateAsyncHelpers(unittest.IsolatedAsyncioTestCase):
    async def test_local_decaptcha_runs_in_worker_thread(self):
        main_tid = threading.get_ident()
        seen_tids = []

        def fake_solver(pic):
            seen_tids.append(threading.get_ident())
            return "ABC123"

        session = MagicMock()
        session.getSessionData.return_value = {"decaptcha": {"name": "default"}}
        with (
            patch.object(autoPirate_mod, "PIRATE_DECAPTCHA_LOCAL", True),
            patch.object(autoPirate_mod, "LOCAL_DECAPTCHA", True),
            patch.object(autoPirate_mod, "get_captcha_string", side_effect=fake_solver, create=True),
        ):
            code = await resolveCaptcha(session, PNG_BYTES)
        self.assertEqual(code, "ABC123")
        self.assertEqual(len(seen_tids), 1)
        self.assertNotEqual(seen_tids[0], main_tid)

    async def test_custom_and_9kw_decaptcha_use_httpx_async_client(self):
        calls = []

        class _FakeClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def get(self, url, **kwargs):
                calls.append(("GET", url))
                if "usercaptchaguthaben" in url:
                    return SimpleNamespace(text="100")
                return SimpleNamespace(text="solved9kw")

            async def post(self, url, **kwargs):
                calls.append(("POST", url))
                if "9kw.eu" in url:
                    return SimpleNamespace(text="cid-42")
                return SimpleNamespace(text="CUSTOM77")

        session_custom = MagicMock()
        session_custom.getSessionData.return_value = {
            "decaptcha": {"name": "custom", "endpoint": "https://solver.example/solve"}
        }
        session_9kw = MagicMock()
        session_9kw.getSessionData.return_value = {
            "decaptcha": {"name": "9kw.eu", "relevant_data": {"apiKey": "k1"}}
        }
        with patch.object(autoPirate_mod.httpx, "AsyncClient", _FakeClient):
            self.assertEqual(await resolveCaptcha(session_custom, PNG_BYTES), "CUSTOM77")
            self.assertEqual(await resolveCaptcha(session_9kw, PNG_BYTES), "SOLVED9KW")
        self.assertEqual(calls[0], ("POST", "https://solver.example/solve"))
        self.assertIn("usercaptchaguthaben", calls[1][1])
        self.assertIn("usercaptchaupload", calls[2][1])
        self.assertIn("usercaptchacorrectdata", calls[3][1])

    async def test_get_pirate_fortress_points_async(self):
        session = MagicMock()
        session.post = AsyncMock(return_value=r'{\"capturePoints\":\"1234\",\"completeCrewPoints\":56}')
        self.assertEqual(await getPirateFortressPoints(session, 101), (1234, 56))

    async def test_do_it_reraises_session_expired_without_sending_bot_alert(self):
        from ikabot.web.session import SessionExpiredError

        session = MagicMock()
        session.post = AsyncMock(side_effect=SessionExpiredError("expired"))
        with (
            patch.object(autoPirate_mod, "getPiracyCityById", new_callable=AsyncMock, return_value={"id": "101"}),
            patch.object(autoPirate_mod, "sendToBot", new_callable=AsyncMock) as mock_bot,
        ):
            with self.assertRaises(SessionExpiredError):
                await autoPirate_mod.do_pirate_missions.__wrapped__(
                    session,
                    pirateCount=1,
                    pirateSchedule=False,
                    pirateMissionChoice=1,
                    pirateMissionDayChoice=None,
                    pirateMissionNightChoice=None,
                    dayStart=None,
                    dayEnd=None,
                    nightStart=None,
                    nightEnd=None,
                    autoConvert="n",
                    convertPerMission=0,
                    maxRandomWaitingTime=0,
                    piracyCities=[{"id": "101"}],
                )
        mock_bot.assert_not_awaited()


class TestAutoPirateConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_configurator_cancel_no_fortress_and_dynamic_schema(self):
        session = MagicMock()

        # No fortress at pre-fetch -> error + None (never opens form)
        with (
            patch.object(autoPirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=[]),
            patch.object(autoPirate_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            self.assertIsNone(await autoPirate_mod.autoPirate(session, None, None, []))
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "error")

        # Cancel single dynamic form -> None, and inspect dynamic schema & info banner
        seen = {}

        async def _capture(_title, fields, **kwargs):
            seen["fields"] = {f.key: f for f in fields}
            seen["info"] = kwargs.get("info", "")
            return None

        with (
            patch.object(autoPirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=FORTRESS_CITY),
            patch.object(autoPirate_mod, "tui_form", side_effect=_capture),
        ):
            self.assertIsNone(await autoPirate_mod.autoPirate(session, None, None, []))

        self.assertIn("Alpha", seen["info"])
        fmap = seen["fields"]
        # Validate pirateCount accepts positive ints and 'all'/'ALL', rejects 0/bad
        self.assertIsNone(fmap["pirateCount"].validator("25"))
        self.assertIsNone(fmap["pirateCount"].validator("all"))
        self.assertIsNone(fmap["pirateCount"].validator("ALL"))
        self.assertIsNotNone(fmap["pirateCount"].validator("0"))
        self.assertIsNotNone(fmap["pirateCount"].validator("nope"))
        # Conditional visibility checks
        self.assertTrue(fmap["mission"].visible_when({"use_schedule": False}))
        self.assertFalse(fmap["mission"].visible_when({"use_schedule": True}))
        self.assertFalse(fmap["pirateMissionDayChoice"].visible_when({"use_schedule": False}))
        self.assertTrue(fmap["pirateMissionDayChoice"].visible_when({"use_schedule": True}))
        self.assertFalse(fmap["convertPerMission"].visible_when({"auto_convert": False}))
        self.assertTrue(fmap["convertPerMission"].visible_when({"auto_convert": True}))
        self.assertFalse(fmap["maxRandomWaitingTime"].visible_when({"random_wait": False}))
        self.assertTrue(fmap["maxRandomWaitingTime"].visible_when({"random_wait": True}))

        # Fortress insufficient for mission 9 -> error message and None
        with (
            patch.object(
                autoPirate_mod,
                "getPiracyCities",
                new_callable=AsyncMock,
                side_effect=[FORTRESS_CITY, []],
            ),
            patch.object(
                autoPirate_mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "pirateCount": "5",
                    "use_schedule": False,
                    "mission": 9,
                    "pirateMissionDayChoice": 1,
                    "dayStart": 10,
                    "dayEnd": 18,
                    "pirateMissionNightChoice": 5,
                    "nightStart": 19,
                    "nightEnd": 9,
                    "auto_convert": False,
                    "convertPerMission": "all",
                    "random_wait": False,
                    "maxRandomWaitingTime": 30,
                },
            ),
            patch.object(autoPirate_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            self.assertIsNone(await autoPirate_mod.autoPirate(session, None, None, []))
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "error")

    async def test_configurator_unscheduled_and_all_runs_round_trips_through_prepare(self):
        session = MagicMock()
        with (
            patch.object(autoPirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=FORTRESS_CITY),
            patch.object(
                autoPirate_mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "pirateCount": "25",
                    "use_schedule": False,
                    "mission": 2,
                    "pirateMissionDayChoice": 1,
                    "dayStart": 10,
                    "dayEnd": 18,
                    "pirateMissionNightChoice": 5,
                    "nightStart": 19,
                    "nightEnd": 9,
                    "auto_convert": True,
                    "convertPerMission": "ALL",
                    "random_wait": True,
                    "maxRandomWaitingTime": 30,
                },
            ) as mock_form,
            patch.object(autoPirate_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await autoPirate_mod.autoPirate(session, None, None, [])

        mock_form.assert_awaited_once()
        self.assertEqual(
            cfg,
            {
                "session": session,
                "pirateCount": 25,
                "pirateSchedule": False,
                "pirateMissionChoice": 2,
                "pirateMissionDayChoice": None,
                "pirateMissionNightChoice": None,
                "dayStart": None,
                "dayEnd": None,
                "nightStart": None,
                "nightEnd": None,
                "autoConvert": "y",
                "convertPerMission": "all",
                "maxRandomWaitingTime": 30,
                "piracyCities": [{"id": 7665}],
            },
        )
        mock_msg.assert_awaited_once()
        self.assertIn("YARR!", mock_msg.await_args.args[1])
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "success")

        with (
            patch.object(autoPirate_mod, "updateProcessListAsync", new_callable=AsyncMock, return_value=[]),
            patch.object(autoPirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=FORTRESS_CITY),
        ):
            prepared = await prepare_autoPirate(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared["pirateCount"], 25)
        self.assertEqual(prepared["pirateMissionChoice"], 2)
        self.assertEqual(prepared["autoConvert"], "y")
        self.assertEqual(prepared["convertPerMission"], "all")
        self.assertEqual(prepared["piracyCities"], [{"id": "7665"}])

        # Also verify 'all' pirateCount parses cleanly and round-trips through prepare_autoPirate
        with (
            patch.object(autoPirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=FORTRESS_CITY),
            patch.object(
                autoPirate_mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "pirateCount": "all",
                    "use_schedule": False,
                    "mission": 1,
                    "pirateMissionDayChoice": 1,
                    "dayStart": 10,
                    "dayEnd": 18,
                    "pirateMissionNightChoice": 5,
                    "nightStart": 19,
                    "nightEnd": 9,
                    "auto_convert": False,
                    "convertPerMission": "all",
                    "random_wait": False,
                    "maxRandomWaitingTime": 30,
                },
            ),
            patch.object(autoPirate_mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg_all = await autoPirate_mod.autoPirate(session, None, None, [])
        self.assertGreater(cfg_all["pirateCount"], 0)
        self.assertEqual(cfg_all["maxRandomWaitingTime"], 0)
        with (
            patch.object(autoPirate_mod, "updateProcessListAsync", new_callable=AsyncMock, return_value=[]),
            patch.object(autoPirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=FORTRESS_CITY),
        ):
            prepared_all = await prepare_autoPirate(
                session, **{k: v for k, v in cfg_all.items() if k != "session"}
            )
        self.assertEqual(prepared_all["pirateCount"], cfg_all["pirateCount"])

    async def test_configurator_scheduled_round_trips_through_prepare(self):
        session = MagicMock()
        with (
            patch.object(
                autoPirate_mod,
                "getPiracyCities",
                new_callable=AsyncMock,
                return_value=FORTRESS_CITY,
            ) as mock_cities,
            patch.object(
                autoPirate_mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "pirateCount": "12",
                    "use_schedule": True,
                    "mission": 1,
                    "pirateMissionDayChoice": 1,
                    "dayStart": 10,
                    "dayEnd": 18,
                    "pirateMissionNightChoice": 5,
                    "nightStart": 19,
                    "nightEnd": 9,
                    "auto_convert": False,
                    "convertPerMission": "all",
                    "random_wait": True,
                    "maxRandomWaitingTime": 5,
                },
            ) as mock_form,
            patch.object(autoPirate_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await autoPirate_mod.autoPirate(session, None, None, [])

        mock_form.assert_awaited_once()
        # Pre-fetches mission 1 then checks hardest mission 5
        self.assertEqual(mock_cities.await_args_list[0].args, (session, 1))
        self.assertEqual(mock_cities.await_args_list[1].args, (session, 5))
        mock_msg.assert_awaited_once()
        self.assertEqual(cfg["pirateSchedule"], True)
        self.assertEqual(cfg["pirateMissionDayChoice"], 1)
        self.assertEqual(cfg["pirateMissionNightChoice"], 5)
        self.assertEqual(cfg["autoConvert"], "n")
        self.assertEqual(cfg["convertPerMission"], 0)
        self.assertEqual(cfg["maxRandomWaitingTime"], 5)

        with (
            patch.object(autoPirate_mod, "updateProcessListAsync", new_callable=AsyncMock, return_value=[]),
            patch.object(autoPirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=FORTRESS_CITY),
        ):
            prepared = await prepare_autoPirate(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared["pirateSchedule"], True)
        self.assertEqual(prepared["pirateMissionDayChoice"], 1)
        self.assertEqual(prepared["pirateMissionNightChoice"], 5)
        self.assertEqual([prepared[k] for k in ("dayStart", "dayEnd", "nightStart", "nightEnd")], [10, 18, 19, 9])


if __name__ == "__main__":
    unittest.main()

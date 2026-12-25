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
        patcher = patch("ikabot.function.autoPirate.updateProcessList", return_value=[])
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


if __name__ == "__main__":
    unittest.main()

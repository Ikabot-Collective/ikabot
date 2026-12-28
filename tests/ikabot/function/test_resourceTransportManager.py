import asyncio
import json
import os
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.executor.context import current_task_id
from ikabot.function.resourceTransportManager import (
    acquire_shipping_lock,
    do_it_unified,
    get_lock_file_path,
    prepare_resourceTransportManager,
    release_shipping_lock,
    resourceTransportManager,
)

OWN = (["111", "222", "333"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}, "333": {"name": "Gamma"}})
ISLAND = {"id": "4415", "x": 50, "y": 60, "cities": [{"type": "city", "id": 9000, "name": "Foreign"}, {"type": "empty"}]}
CONSOLIDATE = {"mode": "consolidate", "origin_cities": [111, "222"], "destination_city": 333, "send_mode": "keep",
               "resource_config": {"wood": 5000, "wine": 0}}


def _mock_session():
    session = MagicMock()
    session.get = AsyncMock(return_value="")
    return session


def patches(test, notifications=True):
    for target, kwargs in [
        ("ikabot.helpers.taskConfig.getIdsOfCities", {"new_callable": AsyncMock, "return_value": OWN}),
        ("ikabot.function.resourceTransportManager.getIdsOfCities", {"new_callable": AsyncMock, "return_value": OWN}),
        ("ikabot.function.sendResources.getIsland", {"return_value": ISLAND}),
        ("ikabot.function.resourceTransportManager.telegramDataIsValidAsync", {"new_callable": AsyncMock, "return_value": notifications}),
        ("ikabot.function.resourceTransportManager.discordDataIsValidAsync", {"new_callable": AsyncMock, "return_value": False}),
    ]:
        patcher = patch(target, **kwargs)
        patcher.start()
        test.addCleanup(patcher.stop)


class TestPrepareResourceTransportManager(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patches(self)

    async def test_consolidate_to_your_city(self):
        config = await prepare_resourceTransportManager(_mock_session(), **dict(CONSOLIDATE, interval_hours="6", notify="start"))
        self.assertEqual(config, {
            "mode": "consolidate", "interval_hours": 6, "useFreighters": False, "notify": "start",
            "origin_cities": ["111", "222"], "destination_city": "333", "send_mode": "keep",
            "resource_config": [5000, 0, None, None, None],
        })

    async def test_the_destination_does_not_send_to_itself(self):
        config = await prepare_resourceTransportManager(_mock_session(), **dict(CONSOLIDATE, origin_cities=[111, 333, 111]))
        self.assertEqual(config["origin_cities"], ["111"])
        with self.assertRaisesRegex(ValueError, "origin_cities has no city other than destination_city"):
            await prepare_resourceTransportManager(_mock_session(), **dict(CONSOLIDATE, origin_cities=[333]))

    async def test_consolidate_to_another_players_city_needs_its_island(self):
        foreign = dict(CONSOLIDATE, destination_city=9000)
        with self.assertRaisesRegex(ValueError, "island is needed when destination_city is not your city"):
            await prepare_resourceTransportManager(_mock_session(), **foreign)
        self.assertEqual((await prepare_resourceTransportManager(_mock_session(), **dict(foreign, island="50:60")))["island"], "4415")
        with self.assertRaisesRegex(ValueError, "destination_city 9001 is not on island 50:60"):
            await prepare_resourceTransportManager(_mock_session(), **dict(foreign, destination_city=9001, island=4415))

    async def test_distribute(self):
        config = await prepare_resourceTransportManager(
            _mock_session(), mode="Distribute", origin_city=111, destination_cities=[222, 111, "333"],
            resource_config=[1000, None, 0, 0, 0], useFreighters="y",
        )
        self.assertEqual(config, {
            "mode": "distribute", "interval_hours": 0, "useFreighters": True, "notify": "none",
            "origin_city": "111", "destination_cities": ["222", "333"], "resource_config": [1000, 0, 0, 0, 0],
        })

    async def test_rejects_bad_values(self):
        bad = [
            (dict(CONSOLIDATE, mode="both"), 'mode must be "consolidate"'),
            (dict(CONSOLIDATE, send_mode="some"), 'send_mode must be "keep"'),
            (dict(CONSOLIDATE, notify="always"), 'notify must be "none", "start" or "all"'),
            (dict(CONSOLIDATE, interval_hours=-1), "interval_hours must be at least 0"),
            (dict(CONSOLIDATE, origin_cities=[999]), "origin_cities\\[0\\] 999 is not one of your cities"),
            (dict(CONSOLIDATE, origin_cities=[]), "origin_cities must be a list"),
            (dict(CONSOLIDATE, resource_config={"gold": 5}), "unknown resources \\['gold'\\]"),
            (dict(CONSOLIDATE, resource_config=[None] * 5), "resource_config sends nothing"),
            (dict(CONSOLIDATE, send_mode="send", resource_config=[0, None, 0, 0, 0]), "resource_config sends nothing"),
            ({"mode": "distribute", "origin_city": 111, "destination_cities": [111], "resource_config": [5, 0, 0, 0, 0]},
             "destination_cities has no city other than origin_city"),
            ({"mode": "distribute", "origin_city": 111, "destination_cities": [222], "resource_config": [0, 0, 0, 0, 0]},
             "resource_config sends nothing"),
            ({"mode": "distribute", "destination_cities": [222], "resource_config": [5, 0, 0, 0, 0]}, "origin_city is needed"),
        ]
        for config, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_resourceTransportManager(_mock_session(), **config)

    async def test_notifications_need_a_bot(self):
        with patch("ikabot.function.resourceTransportManager.telegramDataIsValidAsync", new_callable=AsyncMock, return_value=False):
            with self.assertRaisesRegex(ValueError, 'notify "all" needs Telegram or Discord'):
                await prepare_resourceTransportManager(_mock_session(), **dict(CONSOLIDATE, notify="all"))
            self.assertEqual((await prepare_resourceTransportManager(_mock_session(), **CONSOLIDATE))["notify"], "none")

    async def test_accepts_a_config_saved_by_an_older_menu(self):
        alpha = {"id": "111", "name": "Alpha", "position": ["lots", "of", "data"]}
        foreign = {"id": "9000", "name": "Foreign", "isOwnCity": False}
        config = await prepare_resourceTransportManager(
            _mock_session(), mode="consolidate", info="\nAuto-send...\n", origin_cities=[alpha], destination_city=foreign,
            island=ISLAND, interval_hours=2, resource_config=[0, None, None, None, None], useFreighters=False,
            send_mode=1, telegram_enabled=None, notify_on_start=True,
        )
        self.assertEqual(config, {
            "mode": "consolidate", "interval_hours": 2, "useFreighters": False, "notify": "start",
            "origin_cities": ["111"], "destination_city": "9000", "send_mode": "keep",
            "resource_config": [0, None, None, None, None], "island": "4415",
        })


@patch("ikabot.function.resourceTransportManager.setInfoSignal")
@patch("ikabot.function.resourceTransportManager.do_it_distribute", new_callable=AsyncMock)
@patch("ikabot.function.resourceTransportManager.do_it", new_callable=AsyncMock)
@patch("ikabot.function.resourceTransportManager.getIsland", return_value=ISLAND)
@patch("ikabot.function.resourceTransportManager.getCity",
       side_effect=lambda html: {"id": html.split("=")[-1], "name": "City " + html.split("=")[-1], "islandId": "77"})
@patch("ikabot.function.resourceTransportManager.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestResourceTransportTask(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()
        self.session.get = AsyncMock(side_effect=lambda url="": url)

    async def test_consolidate_reads_the_cities(self, _ids, _city, _island, mock_do_it, _distribute, _info):
        await do_it_unified.__wrapped__(self.session, mode="consolidate", origin_cities=["111", "222"], destination_city="333",
                                        interval_hours=2, resource_config=[5000, 0, None, None, None], send_mode="send", notify="start")
        session, origins, destination, island, hours, amounts, freighters, send_mode, every, on_start = mock_do_it.call_args.args
        self.assertEqual([c["id"] for c in origins], ["111", "222"])
        self.assertEqual((destination["id"], destination["isOwnCity"]), ("333", True))
        self.assertEqual((hours, amounts, freighters, send_mode, every, on_start), (2, [5000, 0, None, None, None], False, 2, None, True))

    async def test_another_players_city_is_not_read_as_yours(self, mock_ids, mock_city, _island, mock_do_it, _distribute, _info):
        await do_it_unified.__wrapped__(self.session, mode="consolidate", origin_cities=["111"], destination_city="9000",
                                        island="4415", resource_config=[0, None, None, None, None], send_mode="keep", notify="all")
        destination = mock_do_it.call_args.args[2]
        self.assertEqual(destination, {"id": "9000", "name": "Foreign", "islandId": "4415", "isOwnCity": False})
        self.assertEqual(mock_do_it.call_args.args[7:], (1, True, True))

    async def test_distribute(self, _ids, _city, _island, _do_it, mock_distribute, _info):
        await do_it_unified.__wrapped__(self.session, mode="distribute", origin_city="111", destination_cities=["222", "333"],
                                        resource_config=[1000, 0, 0, 0, 0], useFreighters=True)
        session, origin, destinations, hours, amounts, freighters, every, on_start = mock_distribute.call_args.args
        self.assertEqual((origin["id"], [c["id"] for c in destinations]), ("111", ["222", "333"]))
        self.assertEqual((hours, amounts, freighters, every, on_start), (0, [1000, 0, 0, 0, 0], True, None, False))


class TestShippingLock(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        patcher = patch("os.path.expanduser", return_value=self._tmpdir.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.account_a = SimpleNamespace(mail="a@example.com", username="Alice", mundo="1", servidor="en")
        self.account_b = SimpleNamespace(mail="b@example.com", username="Bob", mundo="1", servidor="en")

    async def test_same_account_serializes_cooperatively_and_writes_task_owner(self):
        order = []
        holder_acquired = asyncio.Event()
        release_gate = asyncio.Event()

        async def task_one():
            token = current_task_id.set(101)
            try:
                self.assertTrue(await acquire_shipping_lock(self.account_a, use_freighters=False, timeout=2.0))
                order.append("t1_acquired")
                lock_file = get_lock_file_path(self.account_a, use_freighters=False)
                with open(lock_file, "r") as f:
                    data = json.load(f)
                self.assertEqual(data["owner"], f"{os.getpid()}:101")
                holder_acquired.set()
                await release_gate.wait()
            finally:
                release_shipping_lock(self.account_a, use_freighters=False)
                order.append("t1_released")
                current_task_id.reset(token)

        async def task_two():
            token = current_task_id.set(202)
            try:
                await holder_acquired.wait()
                self.assertTrue(await acquire_shipping_lock(self.account_a, use_freighters=False, timeout=2.0))
                order.append("t2_acquired")
                lock_file = get_lock_file_path(self.account_a, use_freighters=False)
                with open(lock_file, "r") as f:
                    data = json.load(f)
                self.assertEqual(data["owner"], f"{os.getpid()}:202")
            finally:
                release_shipping_lock(self.account_a, use_freighters=False)
                order.append("t2_released")
                current_task_id.reset(token)

        t1 = asyncio.create_task(task_one())
        t2 = asyncio.create_task(task_two())
        await holder_acquired.wait()
        await asyncio.sleep(0.02)
        self.assertEqual(order, ["t1_acquired"])
        release_gate.set()
        await asyncio.gather(t1, t2)
        self.assertEqual(order, ["t1_acquired", "t1_released", "t2_acquired", "t2_released"])
        self.assertFalse(os.path.exists(get_lock_file_path(self.account_a, use_freighters=False)))

    async def test_multi_account_and_different_ship_types_do_not_block_each_other(self):
        self.assertTrue(await acquire_shipping_lock(self.account_a, use_freighters=False, timeout=1.0))
        try:
            # Different account acquires immediately
            self.assertTrue(await acquire_shipping_lock(self.account_b, use_freighters=False, timeout=0.2))
            # Same account, different ship type (freighters) acquires immediately
            self.assertTrue(await acquire_shipping_lock(self.account_a, use_freighters=True, timeout=0.2))
        finally:
            release_shipping_lock(self.account_a, use_freighters=True)
            release_shipping_lock(self.account_b, use_freighters=False)
            release_shipping_lock(self.account_a, use_freighters=False)

    async def test_external_lockfile_times_out_and_stale_lockfile_is_reclaimed(self):
        lock_file = get_lock_file_path(self.account_a, use_freighters=False)
        with open(lock_file, "w") as f:
            json.dump({"pid": 999999, "owner": "999999:1", "timestamp": time.time()}, f)

        # Fresh external lockfile causes timeout and releases the in-process asyncio.Lock
        self.assertFalse(await acquire_shipping_lock(self.account_a, use_freighters=False, timeout=0.05))

        # Stale lockfile (>10 min old) is removed and acquired
        with open(lock_file, "w") as f:
            json.dump({"pid": 999999, "owner": "999999:1", "timestamp": time.time() - 700}, f)
        self.assertTrue(await acquire_shipping_lock(self.account_a, use_freighters=False, timeout=0.5))
        release_shipping_lock(self.account_a, use_freighters=False)
        self.assertFalse(os.path.exists(lock_file))


class TestShippingLockLoopIsolation(unittest.TestCase):
    def test_consecutive_event_loops_do_not_collide(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch("os.path.expanduser", return_value=tmpdir):
            account = SimpleNamespace(mail="loop@example.com", username="Looper", mundo="2", servidor="en")

            async def acquire_only():
                # Intentionally leave the in-process asyncio.Lock held in loop 1 while cleaning the file
                ok = await acquire_shipping_lock(account, use_freighters=False, timeout=0.5)
                self.assertTrue(ok)
                os.remove(get_lock_file_path(account, use_freighters=False))

            async def acquire_and_release():
                ok = await acquire_shipping_lock(account, use_freighters=False, timeout=0.5)
                self.assertTrue(ok)
                release_shipping_lock(account, use_freighters=False)

            asyncio.run(acquire_only())
            asyncio.run(acquire_and_release())


class TestResourceTransportManagerConfigurator(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patches(self, notifications=True)

    async def test_cancel_at_form_external_select_or_confirm_returns_none(self):
        session = _mock_session()
        # Cancel on single dynamic form
        with patch("ikabot.function.resourceTransportManager.tui_form", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await resourceTransportManager(session, None, None, []))

        # Cancel on Stage 2 external city select
        ext_form = {
            "mode": "consolidate",
            "use_freighters": False,
            "destination_type": "external",
            "x": 50,
            "y": 60,
            "source_mode": "single",
            "origin_city_single": "111",
            "send_mode": "keep",
            "keep_wood": 5000,
            "keep_wine": None,
            "keep_marble": None,
            "keep_crystal": None,
            "keep_sulfur": None,
            "interval_hours": 2,
            "notify": "none",
        }
        ext_island = {
            "id": "4415",
            "name": "TargetIsl",
            "x": 50,
            "y": 60,
            "tradegood": "1",
            "cities": [{"type": "city", "id": 9000, "name": "Foreign", "Name": "Bob", "state": ""}],
        }
        with patch("ikabot.function.resourceTransportManager.tui_form", new_callable=AsyncMock, return_value=ext_form), \
                patch("ikabot.function.resourceTransportManager.getIsland", return_value=ext_island), \
                patch("ikabot.function.resourceTransportManager.tui_select", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await resourceTransportManager(session, None, None, []))

        # Cancel on final confirm
        int_form = dict(ext_form, destination_type="internal", destination_city="333")
        with patch("ikabot.function.resourceTransportManager.tui_form", new_callable=AsyncMock, return_value=int_form), \
                patch("ikabot.function.resourceTransportManager.tui_confirm", new_callable=AsyncMock, return_value=False):
            self.assertIsNone(await resourceTransportManager(session, None, None, []))

    async def test_consolidate_internal_dynamic_form_and_round_trip(self):
        session = _mock_session()
        session.username = "Alice"
        form_vals = {
            "mode": "consolidate",
            "use_freighters": False,
            "destination_type": "internal",
            "destination_city": "333",
            "x": None,
            "y": None,
            "source_mode": "single",
            "origin_city_single": "111",
            "origin_cities": ["111", "222"],
            "send_mode": "keep",
            "keep_wood": 5000,
            "keep_wine": 0,
            "keep_marble": None,
            "keep_crystal": None,
            "keep_sulfur": None,
            "interval_hours": 6,
            "notify": "start",
        }
        with patch("ikabot.function.resourceTransportManager.tui_form", new_callable=AsyncMock, return_value=form_vals) as mock_form, \
                patch("ikabot.function.resourceTransportManager.tui_confirm", new_callable=AsyncMock, return_value=True):
            cfg = await resourceTransportManager(session, None, None, [])

        self.assertIsNotNone(cfg)
        self.assertIs(cfg["session"], session)
        mock_form.assert_awaited_once()
        fields = {f.key: f for f in mock_form.await_args.args[1]}
        # Verify sections, indent, visible_when, and choices_fn
        self.assertEqual(fields["mode"].section, "Mode")
        self.assertEqual(fields["destination_type"].section, "Route")
        self.assertEqual(fields["send_mode"].section, "Resources")
        self.assertEqual(fields["interval_hours"].section, "Schedule")
        self.assertEqual(fields["x"].indent, 2)
        self.assertEqual(fields["y"].indent, 2)
        self.assertTrue(fields["destination_city"].visible_when({"mode": "consolidate", "destination_type": "internal"}))
        self.assertFalse(fields["destination_city"].visible_when({"mode": "consolidate", "destination_type": "external"}))
        self.assertTrue(fields["x"].visible_when({"mode": "consolidate", "destination_type": "external"}))
        self.assertFalse(fields["x"].visible_when({"mode": "distribute", "destination_type": "external"}))
        self.assertTrue(fields["origin_city_single"].visible_when({"mode": "consolidate", "source_mode": "single"}))
        self.assertTrue(fields["origin_cities"].visible_when({"mode": "consolidate", "source_mode": "multiple"}))
        self.assertTrue(fields["origin_city"].visible_when({"mode": "distribute"}))
        self.assertTrue(fields["destination_cities"].visible_when({"mode": "distribute"}))
        self.assertTrue(fields["keep_wood"].visible_when({"mode": "consolidate", "send_mode": "keep"}))
        self.assertFalse(fields["keep_wood"].visible_when({"mode": "consolidate", "send_mode": "send"}))
        self.assertTrue(fields["send_wood"].visible_when({"mode": "consolidate", "send_mode": "send"}))
        self.assertTrue(fields["send_wood"].visible_when({"mode": "distribute", "send_mode": "keep"}))
        # Dynamic choices_fn excludes internal destination but includes all own cities for external
        self.assertEqual(
            [cid for cid, _ in fields["origin_cities"].choices_fn({"destination_type": "internal", "destination_city": "333"})],
            ["111", "222"],
        )
        self.assertEqual(
            [cid for cid, _ in fields["origin_cities"].choices_fn({"destination_type": "external", "destination_city": "333"})],
            ["111", "222", "333"],
        )
        self.assertEqual(
            [cid for cid, _ in fields["destination_cities"].choices_fn({"origin_city": "111"})],
            ["222", "333"],
        )
        # Live info_fn works in all modes
        info_fn = mock_form.await_args.kwargs["info_fn"]
        self.assertIn("Alpha -> Gamma", info_fn(form_vals))
        self.assertIn("External [50:60]", info_fn(dict(form_vals, destination_type="external", x=50, y=60)))
        self.assertIn("Distribute", info_fn({"mode": "distribute", "origin_city": "111", "destination_cities": ["222", "333"], "use_freighters": True}))

        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_resourceTransportManager(session, **clean)
        self.assertEqual(
            prepared,
            {
                "mode": "consolidate",
                "interval_hours": 6,
                "useFreighters": False,
                "notify": "start",
                "origin_cities": ["111"],
                "destination_city": "333",
                "send_mode": "keep",
                "resource_config": [5000, 0, None, None, None],
            },
        )

    async def test_consolidate_external_stage2_breadcrumb_round_trips(self):
        session = _mock_session()
        session.username = "Alice"
        ext_form = {
            "mode": "consolidate",
            "use_freighters": True,
            "destination_type": "external",
            "x": 50,
            "y": 60,
            "source_mode": "multiple",
            "origin_cities": ["111", "222"],
            "send_mode": "send",
            "send_wood": 3000,
            "send_wine": 0,
            "send_marble": 1500,
            "send_crystal": 0,
            "send_sulfur": 0,
            "interval_hours": 4,
            "notify": "all",
        }
        ext_city = {"type": "city", "id": 9000, "name": "Foreign", "Name": "Bob", "state": ""}
        ext_island = {
            "id": "4415",
            "name": "TargetIsl",
            "x": 50,
            "y": 60,
            "tradegood": "1",
            "cities": [ext_city],
        }
        with patch("ikabot.function.resourceTransportManager.tui_form", new_callable=AsyncMock, return_value=ext_form), \
                patch("ikabot.function.resourceTransportManager.getIsland", return_value=ext_island), \
                patch("ikabot.function.resourceTransportManager.tui_select", new_callable=AsyncMock, return_value=ext_city) as mock_sel, \
                patch("ikabot.function.resourceTransportManager.tui_confirm", new_callable=AsyncMock, return_value=True):
            cfg = await resourceTransportManager(session, None, None, [])

        self.assertIsNotNone(cfg)
        # Verify Stage 2 tui_select received persistent breadcrumb in info
        breadcrumb = mock_sel.await_args.kwargs["info"]
        self.assertIn("From: Alpha, Beta", breadcrumb)
        self.assertIn("Coords: [50:60]", breadcrumb)
        self.assertIn("Wood: 3.000", breadcrumb)
        self.assertIn("Marble: 1.500", breadcrumb)

        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_resourceTransportManager(session, **clean)
        self.assertEqual(
            prepared,
            {
                "mode": "consolidate",
                "interval_hours": 4,
                "useFreighters": True,
                "notify": "all",
                "origin_cities": ["111", "222"],
                "destination_city": "9000",
                "island": "4415",
                "send_mode": "send",
                "resource_config": [3000, 0, 1500, 0, 0],
            },
        )

    async def test_distribute_valid_config_round_trips_through_prepare(self):
        session = _mock_session()
        form_vals = {
            "mode": "distribute",
            "use_freighters": True,
            "origin_city": "111",
            "destination_cities": ["222", "333"],
            "send_wood": 1000,
            "send_wine": 0,
            "send_marble": None,
            "send_crystal": 0,
            "send_sulfur": 0,
            "interval_hours": 0,
            "notify": "none",
        }
        with patch("ikabot.function.resourceTransportManager.telegramDataIsValidAsync", new_callable=AsyncMock, return_value=False), \
                patch("ikabot.function.resourceTransportManager.tui_form", new_callable=AsyncMock, return_value=form_vals) as mock_form, \
                patch("ikabot.function.resourceTransportManager.tui_confirm", new_callable=AsyncMock, return_value=True):
            cfg = await resourceTransportManager(session, None, None, [])

        self.assertIsNotNone(cfg)
        # notify field hides when neither Telegram nor Discord is configured
        fields = {f.key: f for f in mock_form.await_args.args[1]}
        self.assertFalse(fields["notify"].visible_when({}))
        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_resourceTransportManager(session, **clean)
        self.assertEqual(
            prepared,
            {
                "mode": "distribute",
                "interval_hours": 0,
                "useFreighters": True,
                "notify": "none",
                "origin_city": "111",
                "destination_cities": ["222", "333"],
                "resource_config": [1000, 0, 0, 0, 0],
            },
        )


if __name__ == "__main__":
    unittest.main()

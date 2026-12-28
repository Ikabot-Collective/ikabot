import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.donationBot import do_it, donationBot, prepare_donationBot

OWN_CITIES = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})


@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
@patch("ikabot.function.donationBot.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestPrepareDonationBot(unittest.IsolatedAsyncioTestCase):
    async def test_all_applies_to_every_city_with_the_menu_defaults(self, _mock_ids, _mock_ids_check):
        config = await prepare_donationBot(MagicMock(), cities_dict={"all": {"donation_type": "both"}})
        self.assertEqual(config["cities_ids"], ["111", "222"])
        self.assertEqual(
            config["cities_dict"],
            {
                "111": {"donation_type": "both", "percentage": 80},
                "222": {"donation_type": "both", "percentage": 80},
            },
        )
        self.assertEqual(config["waiting_time"], 1440)
        self.assertEqual(config["donate_method"], 1)

    async def test_a_city_overrides_all(self, _mock_ids, _mock_ids_check):
        config = await prepare_donationBot(
            MagicMock(),
            cities_dict={"all": {"donation_type": "forest"}, 222: {"donation_type": "luxury", "percentage": 30}},
            donate_method=2,
            waiting_time="60",
        )
        self.assertEqual(
            config["cities_dict"],
            {
                "111": {"donation_type": "resource", "percentage": 50},
                "222": {"donation_type": "tradegood", "percentage": 30},
            },
        )
        self.assertEqual(config["waiting_time"], 60)

    async def test_the_disabling_value_turns_the_donation_off(self, _mock_ids, _mock_ids_check):
        config = await prepare_donationBot(
            MagicMock(),
            cities_dict={"111": {"donation_type": "both", "percentage": 100}, "222": {"donation_type": None}},
        )
        self.assertEqual(
            config["cities_dict"],
            {"111": {"donation_type": None, "percentage": None}, "222": {"donation_type": None, "percentage": None}},
        )

    async def test_a_fixed_amount_has_no_upper_limit(self, _mock_ids, _mock_ids_check):
        config = await prepare_donationBot(
            MagicMock(), cities_dict={"111": {"donation_type": "both", "percentage": 250000}}, donate_method=3
        )
        self.assertEqual(config["cities_dict"]["111"]["percentage"], 250000)

    async def test_rejects_bad_values(self, _mock_ids, _mock_ids_check):
        with self.assertRaisesRegex(ValueError, "donation_type must be resource, tradegood, both or none"):
            await prepare_donationBot(MagicMock(), cities_dict={"111": {"donation_type": "gold"}})
        with self.assertRaisesRegex(ValueError, r"cities_dict\[111\]\.percentage must be at most 100"):
            await prepare_donationBot(MagicMock(), cities_dict={"111": {"donation_type": "both", "percentage": 150}})
        with self.assertRaisesRegex(ValueError, "donate_method must be at most 3"):
            await prepare_donationBot(MagicMock(), cities_dict={"all": {"donation_type": "both"}}, donate_method=4)
        with self.assertRaisesRegex(ValueError, "cities_dict must map city ids"):
            await prepare_donationBot(MagicMock(), cities_dict={})

    async def test_rejects_a_city_of_another_player(self, _mock_ids, _mock_ids_check):
        with self.assertRaisesRegex(ValueError, "cities_dict 999 is not one of your cities"):
            await prepare_donationBot(MagicMock(), cities_dict={"999": {"donation_type": "both"}})


class TestDonationBotTask(unittest.IsolatedAsyncioTestCase):
    async def test_runs_one_async_cycle_and_cancels_on_wait(self):
        session = MagicMock()
        session.get = AsyncMock(return_value="html")
        session.post = AsyncMock(return_value="[]")
        city = {"id": "111", "islandId": "77", "availableResources": [9000, 0, 0, 0, 0], "storageCapacity": 10000}

        async def fake_wait(seconds, maxrandom=0):
            if seconds >= 60:
                raise asyncio.CancelledError

        with patch("ikabot.function.donationBot.setInfoSignal"), \
                patch("ikabot.function.donationBot.getCity", return_value=city), \
                patch("ikabot.function.donationBot.getInventoryItem", new_callable=AsyncMock, return_value={"count": "0"}), \
                patch("ikabot.function.donationBot.wait", side_effect=fake_wait):
            with self.assertRaises(asyncio.CancelledError):
                await do_it.__wrapped__(
                    session,
                    cities_dict={"111": {"donation_type": "resource", "percentage": 80}},
                    waiting_time=60,
                    donate_method=1,
                    cities_ids=["111"],
                )

        session.post.assert_awaited_once()
        self.assertEqual(session.post.await_args.kwargs["params"]["donation"], 1000)


@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
@patch("ikabot.function.donationBot.getIdsOfCities", new_callable=AsyncMock, return_value=(
    ["111", "222"],
    {"111": {"name": "Alpha", "tradegood": 1}, "222": {"name": "Beta", "tradegood": 2}},
))
class TestDonationBotConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_at_any_step_returns_none(self, *_mocks):
        session = MagicMock()
        # Cancel on single dynamic form
        with patch("ikabot.function.donationBot.tui_form", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await donationBot(session, None, None, []))
        # Cancel during per-city form
        per_city = {"city_scope": "per_city", "method": 1, "interval": 60}
        with patch("ikabot.function.donationBot.tui_form", new_callable=AsyncMock, side_effect=[per_city, None]):
            self.assertIsNone(await donationBot(session, None, None, []))

    async def test_single_dynamic_form_visibility_and_select_cities_round_trip(self, *_mocks):
        session = MagicMock()
        form_vals = {
            "city_scope": "select",
            "cities": ["111"],
            "target": "both",
            "method": 1,
            "storage_percentage": 75,
            "production_percentage": 50,
            "amount": 10000,
            "interval": 120,
        }
        with patch("ikabot.function.donationBot.tui_form", new_callable=AsyncMock, return_value=form_vals) as mock_form:
            cfg = await donationBot(session, None, None, [])

        self.assertIsNotNone(cfg)
        self.assertIs(cfg["session"], session)
        mock_form.assert_awaited_once()
        fields = {f.key: f for f in mock_form.await_args.args[1]}
        self.assertEqual(fields["cities"].kind, "multi_select")
        self.assertEqual(fields["cities"].indent, 2)
        self.assertTrue(fields["cities"].require_one)
        self.assertFalse(fields["cities"].visible_when({"city_scope": "all"}))
        self.assertTrue(fields["cities"].visible_when({"city_scope": "select"}))
        self.assertFalse(fields["cities"].visible_when({"city_scope": "per_city"}))
        # Method-specific indented threshold fields toggle cleanly
        self.assertEqual(fields["storage_percentage"].indent, 2)
        self.assertEqual(fields["production_percentage"].indent, 2)
        self.assertEqual(fields["amount"].indent, 2)
        self.assertTrue(fields["storage_percentage"].visible_when({"city_scope": "all", "method": 1}))
        self.assertFalse(fields["storage_percentage"].visible_when({"city_scope": "all", "method": 2}))
        self.assertTrue(fields["production_percentage"].visible_when({"city_scope": "select", "method": 2}))
        self.assertTrue(fields["amount"].visible_when({"city_scope": "all", "method": 3}))
        # info_fn formats live summary across scopes and methods
        info_fn = mock_form.await_args.kwargs["info_fn"]
        self.assertIn("1/2 selected cities", info_fn(form_vals))
        self.assertIn("All 2 cities", info_fn({"city_scope": "all", "target": "resource", "method": 3, "amount": 5000, "interval": 60}))

        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_donationBot(session, **clean)
        self.assertEqual(
            prepared,
            {
                "cities_ids": ["111", "222"],
                "cities_dict": {
                    "111": {"donation_type": "both", "percentage": 75},
                    "222": {"donation_type": None, "percentage": None},
                },
                "waiting_time": 120,
                "donate_method": 1,
            },
        )

    async def test_all_cities_fixed_amount_round_trips_through_prepare(self, *_mocks):
        session = MagicMock()
        form_vals = {
            "city_scope": "all",
            "cities": ["111", "222"],
            "target": "resource",
            "method": 3,
            "storage_percentage": 80,
            "production_percentage": 50,
            "amount": 5000,
            "interval": 60,
        }
        with patch("ikabot.function.donationBot.tui_form", new_callable=AsyncMock, return_value=form_vals):
            cfg = await donationBot(session, None, None, [])

        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_donationBot(session, **clean)
        self.assertEqual(
            prepared,
            {
                "cities_ids": ["111", "222"],
                "cities_dict": {
                    "111": {"donation_type": "resource", "percentage": 5000},
                    "222": {"donation_type": "resource", "percentage": 5000},
                },
                "waiting_time": 60,
                "donate_method": 3,
            },
        )

    async def test_per_city_configuration_round_trips_through_prepare(self, *_mocks):
        session = MagicMock()
        main_form = {"city_scope": "per_city", "method": 3, "interval": 30}
        city1_form = {"target": "resource", "value": 5000}
        city2_form = {"target": "tradegood", "value": 0}
        with patch("ikabot.function.donationBot.tui_form", new_callable=AsyncMock, side_effect=[main_form, city1_form, city2_form]), \
                patch("ikabot.function.donationBot.tui_confirm", new_callable=AsyncMock, return_value=True):
            cfg = await donationBot(session, None, None, [])

        self.assertIsNotNone(cfg)
        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_donationBot(session, **clean)
        self.assertEqual(
            prepared,
            {
                "cities_ids": ["111", "222"],
                "cities_dict": {
                    "111": {"donation_type": "resource", "percentage": 5000},
                    "222": {"donation_type": None, "percentage": None},
                },
                "waiting_time": 30,
                "donate_method": 3,
            },
        )


if __name__ == "__main__":
    unittest.main()

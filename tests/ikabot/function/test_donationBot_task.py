import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.donationBot import do_it, prepare_donationBot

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


if __name__ == "__main__":
    unittest.main()

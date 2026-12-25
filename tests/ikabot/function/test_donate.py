import inspect
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.donate import do_donate, donate, donation_amount, prepare_donate

OWN = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})


def info(resource_upgrading=False, tradegood_upgrading=False):
    return {
        "islandId": "77", "woodOnInventory": 0,
        "resource": {"name": "Saw mill", "upgrading": resource_upgrading, "endUpgradeTime": 3600 if resource_upgrading else 0},
        "tradegood": {"name": "Quarry", "upgrading": tradegood_upgrading, "endUpgradeTime": 7200 if tradegood_upgrading else 0},
    }


@patch("ikabot.function.donate.donation_info", new_callable=AsyncMock, return_value=info())
@patch("ikabot.function.donate.getCityById", new_callable=AsyncMock, return_value={"id": "111", "name": "Alpha", "availableResources": [5000, 0, 0, 0, 0]})
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepareDonate(unittest.IsolatedAsyncioTestCase):
    async def test_a_number_or_all_or_half_of_the_wood(self, *_):
        self.assertEqual(await prepare_donate(MagicMock(), city_id=111, type="wood", amount="1000"),
                         {"city_id": "111", "type": "resource", "amount": 1000})
        self.assertEqual((await prepare_donate(MagicMock(), city_id=111, type="tradegood", amount="All"))["amount"], "all")
        self.assertEqual((donation_amount("all", 5001), donation_amount("half", 5001), donation_amount(300, 5001)), (5001, 2500, 300))

    async def test_rejects_what_cannot_be_donated(self, _ids, _city, mock_info):
        bad = [
            (dict(type="gold", amount=10), 'type must be "resource"'),
            (dict(type="resource"), 'amount is needed'),
            (dict(type="resource", amount=0), "amount must be at least 1"),
            (dict(type="resource", amount=6000), "Alpha has 5.000 wood, asked to donate 6.000"),
            (dict(type="resource", amount=10, city_id=999), "999 is not one of your cities"),
        ]
        for config, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_donate(MagicMock(), **dict(dict(city_id=111), **config))
        mock_info.return_value = info(tradegood_upgrading=True)
        with self.assertRaisesRegex(ValueError, "the Quarry of Alpha is being upgraded"):
            await prepare_donate(MagicMock(), city_id=111, type="tradegood", amount=10)


class TestDonateTaskAndConfigurator(unittest.IsolatedAsyncioTestCase):
    def test_configurator_keeps_blocking_flag_and_async_signatures(self):
        self.assertTrue(getattr(donate, "_blocking", False))
        self.assertTrue(inspect.iscoroutinefunction(donate))
        self.assertTrue(inspect.iscoroutinefunction(do_donate.__wrapped__))

    async def test_do_donate_posts_and_notifies_on_rejection(self):
        session = MagicMock()
        session.post = AsyncMock(
            return_value=json.dumps([["provideFeedback", [{"type": 11, "text": "Mine is busy"}]]])
        )
        with patch("ikabot.function.donate.getCityById", new_callable=AsyncMock, return_value={"id": "111", "name": "Alpha", "availableResources": [5000, 0, 0, 0, 0]}), \
                patch("ikabot.function.donate.donation_info", new_callable=AsyncMock, return_value=info()), \
                patch("ikabot.function.donate.sendToBot", new_callable=AsyncMock) as mock_bot:
            await do_donate.__wrapped__(session, city_id="111", type="resource", amount=500, show_results=False)
        session.post.assert_awaited_once()
        mock_bot.assert_awaited_once()
        self.assertIn("Mine is busy", mock_bot.await_args.args[1])

    async def test_configurator_returns_none_when_half_rounds_to_zero(self):
        from ikabot.function import donate as mod

        city_one_wood = {"id": "111", "name": "Alpha", "availableResources": [1, 0, 0, 0, 0]}
        full_info = {
            "islandId": "77",
            "woodOnInventory": 0,
            "resource": {"name": "Saw mill", "level": 10, "donated": 0, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
            "tradegood": {"name": "Quarry", "level": 10, "donated": 0, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
        }
        # Pick donation_type="resource", amount="half" -> 1 // 2 == 0 -> returns None cleanly
        session = MagicMock()
        with (
            patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=city_one_wood),
            patch.object(mod, "donation_info", new_callable=AsyncMock, return_value=full_info),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="resource"),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value="half"),
        ):
            cfg = await donate(session, None, None, [])
        self.assertIsNone(cfg)

    async def test_configurator_cancel_and_both_upgrading_return_none(self):
        from ikabot.function import donate as mod

        city = {"id": "111", "name": "Alpha", "availableResources": [5000, 0, 0, 0, 0]}
        full_info = {
            "islandId": "77",
            "woodOnInventory": 100,
            "resource": {"name": "Saw mill", "level": 10, "donated": 500, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
            "tradegood": {"name": "Quarry", "level": 10, "donated": 200, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
        }
        session = MagicMock()
        # Cancel on chooseCity
        with patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await donate(session, None, None, []))
        # Cancel on target select
        with patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=city), \
                patch.object(mod, "donation_info", new_callable=AsyncMock, return_value=full_info), \
                patch.object(mod, "tui_select", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await donate(session, None, None, []))
        # Cancel on amount input
        with patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=city), \
                patch.object(mod, "donation_info", new_callable=AsyncMock, return_value=full_info), \
                patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="resource"), \
                patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await donate(session, None, None, []))
        # Both upgrading shows tui_message and returns None
        upgrading_info = {
            "islandId": "77",
            "woodOnInventory": 0,
            "resource": {"name": "Saw mill", "level": 10, "donated": 0, "needed": 1000, "upgrading": True, "endUpgradeTime": 3600},
            "tradegood": {"name": "Quarry", "level": 10, "donated": 0, "needed": 1000, "upgrading": True, "endUpgradeTime": 7200},
        }
        with patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=city), \
                patch.object(mod, "donation_info", new_callable=AsyncMock, return_value=upgrading_info), \
                patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg:
            self.assertIsNone(await donate(session, None, None, []))
        mock_msg.assert_awaited_once()

    async def test_configurator_valid_config_round_trips_through_prepare(self):
        from ikabot.function import donate as mod

        city = {"id": "111", "name": "Alpha", "availableResources": [5000, 0, 0, 0, 0]}
        full_info = {
            "islandId": "77",
            "woodOnInventory": 250,
            "resource": {"name": "Saw mill", "level": 10, "donated": 500, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
            "tradegood": {"name": "Quarry", "level": 10, "donated": 200, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
        }
        session = MagicMock()
        with (
            patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=city),
            patch.object(mod, "donation_info", new_callable=AsyncMock, return_value=full_info),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="tradegood"),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value="all") as mock_input,
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
            patch("ikabot.function.donate.getCityById", new_callable=AsyncMock, return_value=city),
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
        ):
            cfg = await donate(session, None, None, [])
            self.assertIsNotNone(cfg)
            self.assertIs(cfg["session"], session)
            self.assertTrue(cfg["show_results"])
            # Verify available wood appears in tui_input info and additional_values supports all/half
            self.assertIn("5.000", mock_input.await_args.kwargs["info"])
            self.assertIn("all", mock_input.await_args.kwargs["additional_values"])
            self.assertIn("half", mock_input.await_args.kwargs["additional_values"])

            clean = {k: v for k, v in cfg.items() if k != "session"}
            prepared = await prepare_donate(session, **clean)
        self.assertEqual(prepared, {"city_id": "111", "type": "tradegood", "amount": 5000})


if __name__ == "__main__":
    unittest.main()

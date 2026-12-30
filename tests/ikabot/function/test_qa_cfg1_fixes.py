import re
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function import (
    activateMiracle as miracle_mod,
    alertAttacks as attacks_mod,
    alertLowWine as wine_mod,
    autoPirate as pirate_mod,
    buyResources as buy_mod,
    consolidateResources as consolidate_mod,
    distributeResources as distribute_mod,
    donate as donate_mod,
    dumpWorld as dump_mod,
    resourceTransportManager as rtm_mod,
    searchForIslandSpaces as search_mod,
    sellResources as sell_mod,
    sendResources as send_mod,
)
from ikabot.helpers import tui


def _market_html(offers, lower=1, upper=30):
    keys = sell_mod.OFFER_KEYS
    parts = []
    for key, (ttype, amt, price) in zip(keys, offers):
        parts.append(
            f'<select name="{key}TradeType"><option value="{ttype}" selected></option></select>'
            f'<input name="{key}" id="{key}" value="{amt}">'
            f'<input name="{key}Price" id="{key}Price" value="{price}">'
            f"{{'upper': {upper}, 'lower': {lower}}}"
        )
    return "\n".join(parts)


class TestBug01BuyResources(unittest.IsolatedAsyncioTestCase):
    async def test_separates_zero_offer_total_from_warehouse_full(self):
        city = {"id": "1", "name": "Alpha", "freeSpaceForResources": [1000, 0, 0, 0, 0]}
        session = MagicMock()
        zero_offers = [
            {"amountAvailable": 0, "precio": 10, "jugadorAComprar": "Bob", "ciudadDestino": "Beta"}
        ]
        with (
            patch.object(buy_mod, "getCommercialCities", new_callable=AsyncMock, return_value=[city]),
            patch.object(buy_mod, "search_offers", new_callable=AsyncMock),
            patch.object(buy_mod, "getOffers", new_callable=AsyncMock, return_value=zero_offers),
            patch.object(buy_mod, "tui_form", new_callable=AsyncMock, return_value={"city_id": "1", "resource": 0}),
            patch.object(buy_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await buy_mod.buyResources(session, None, None, [])
        self.assertIsNone(res)
        self.assertIn("no offers", mock_msg.await_args.args[1].lower())

    async def test_guards_zero_gold_before_stage2(self):
        city = {"id": "1", "name": "Alpha", "freeSpaceForResources": [1000, 0, 0, 0, 0]}
        offers = [
            {"amountAvailable": 500, "precio": 10, "jugadorAComprar": "Bob", "ciudadDestino": "Beta"}
        ]
        session = MagicMock()
        with (
            patch.object(buy_mod, "getCommercialCities", new_callable=AsyncMock, return_value=[city]),
            patch.object(buy_mod, "search_offers", new_callable=AsyncMock),
            patch.object(buy_mod, "getOffers", new_callable=AsyncMock, return_value=offers),
            patch.object(buy_mod, "getGold", new_callable=AsyncMock, return_value=(0, 0)),
            patch.object(buy_mod, "tui_form", new_callable=AsyncMock, return_value={"city_id": "1", "resource": 0}) as mock_form,
            patch.object(buy_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await buy_mod.buyResources(session, None, None, [])
        self.assertIsNone(res)
        mock_form.assert_awaited_once()
        self.assertIn("no gold", mock_msg.await_args.args[1].lower())

    async def test_loops_when_total_cost_exceeds_gold_and_round_trips(self):
        city = {"id": "1", "name": "Alpha", "freeSpaceForResources": [1000, 0, 0, 0, 0]}
        offers = [
            {"amountAvailable": 800, "precio": 10, "jugadorAComprar": "Bob", "ciudadDestino": "Beta"}
        ]
        session = MagicMock()
        form_calls = []

        async def _fake_form(_title, fields, **_kw):
            form_calls.append({f.key: f for f in fields})
            if len(form_calls) == 1:
                return {"city_id": "1", "resource": 0}
            if len(form_calls) == 2:
                return {"filter_mode": buy_mod.BUY_FROM_ANYONE, "amount": 800}
            return {"filter_mode": buy_mod.BUY_FROM_ANYONE, "amount": 100}

        with (
            patch.object(buy_mod, "getCommercialCities", new_callable=AsyncMock, return_value=[city]),
            patch.object(buy_mod, "search_offers", new_callable=AsyncMock),
            patch.object(buy_mod, "getOffers", new_callable=AsyncMock, return_value=offers),
            patch.object(buy_mod, "getGold", new_callable=AsyncMock, return_value=(1500, 0)),
            patch.object(buy_mod, "tui_form", side_effect=_fake_form),
            patch.object(buy_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
            patch.object(buy_mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
        ):
            cfg = await buy_mod.buyResources(session, None, None, [])

        self.assertEqual(len(form_calls), 3)
        self.assertEqual(form_calls[1]["amount"].min_val, 1)
        self.assertIn("costs 8.000 gold", mock_msg.await_args.args[1])
        self.assertEqual(cfg["amount"], 100)
        with (
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=(["1"], {"1": city})),
            patch.object(buy_mod, "market_city", new_callable=AsyncMock, return_value=city),
            patch.object(buy_mod, "live_offers", new_callable=AsyncMock, return_value=offers),
            patch.object(buy_mod, "getGold", new_callable=AsyncMock, return_value=(1500, 0)),
        ):
            prepared = await buy_mod.prepare_buyResources(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared["amount"], 100)

    async def test_amount_zero_warns_instead_of_silent_none(self):
        city = {"id": "1", "name": "Alpha", "freeSpaceForResources": [1000, 0, 0, 0, 0]}
        offers = [
            {"amountAvailable": 500, "precio": 10, "jugadorAComprar": "Bob", "ciudadDestino": "Beta"}
        ]
        session = MagicMock()
        with (
            patch.object(buy_mod, "getCommercialCities", new_callable=AsyncMock, return_value=[city]),
            patch.object(buy_mod, "search_offers", new_callable=AsyncMock),
            patch.object(buy_mod, "getOffers", new_callable=AsyncMock, return_value=offers),
            patch.object(buy_mod, "getGold", new_callable=AsyncMock, return_value=(10000, 0)),
            patch.object(
                buy_mod,
                "tui_form",
                new_callable=AsyncMock,
                side_effect=[
                    {"city_id": "1", "resource": 0},
                    {"filter_mode": buy_mod.BUY_FROM_ANYONE, "amount": 0},
                ],
            ),
            patch.object(buy_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await buy_mod.buyResources(session, None, None, [])
        self.assertIsNone(res)
        mock_msg.assert_awaited_once()


class TestBug02SellResources(unittest.IsolatedAsyncioTestCase):
    async def test_create_offer_rejects_active_buy_offer(self):
        city = {"id": "1", "name": "Alpha", "availableResources": [5000, 0, 0, 0, 0]}
        html = _market_html(
            [
                (sell_mod.BUY, 1000, 10),
                (sell_mod.SELL, 0, 10),
                (sell_mod.SELL, 0, 10),
                (sell_mod.SELL, 0, 10),
                (sell_mod.SELL, 0, 10),
            ]
        )
        session = MagicMock()
        with (
            patch.object(sell_mod, "getMarketInfo", new_callable=AsyncMock, return_value=html),
            patch.object(sell_mod, "tui_form", new_callable=AsyncMock) as mock_form,
            patch.object(sell_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await sell_mod.createOffer(session, city, 0, gold=5000)
        self.assertIsNone(res)
        mock_form.assert_not_awaited()
        self.assertIn("buy 1.000 wood", mock_msg.await_args.args[1].lower())

    async def test_sell_to_offers_previews_highest_price_first_and_min_val_1(self):
        city = {"id": "1", "name": "Alpha", "availableResources": [1000, 0, 0, 0, 0]}
        offers = [
            ("CheapCity", "Bob", "200", "5", "1", "10"),
            ("RichCity", "Eve", "200", "20", "1", "20"),
        ]
        seen_fields = {}

        async def _fake_form(_title, fields, **_kw):
            seen_fields.update({f.key: f for f in fields})
            return {"selected_offers": [0, 1], "amount": 200}

        session = MagicMock()
        with (
            patch.object(sell_mod, "getOffers", new_callable=AsyncMock, return_value=offers),
            patch.object(sell_mod, "tui_form", side_effect=_fake_form),
            patch.object(sell_mod, "tui_confirm", new_callable=AsyncMock, return_value=True) as mock_confirm,
        ):
            cfg = await sell_mod.sellToOffers(session, city, 0, gold=100)

        self.assertEqual(seen_fields["amount"].min_val, 1)
        self.assertIn("4.000 gold", mock_confirm.await_args.args[1])
        self.assertEqual(cfg["amount"], 200)

    async def test_create_offer_amount_zero_warns_and_min_val_1(self):
        city = {"id": "1", "name": "Alpha", "availableResources": [5000, 0, 0, 0, 0]}
        html = _market_html([(sell_mod.SELL, 0, 10)] * 5, lower=5, upper=25)
        seen_fields = {}

        async def _fake_form(_title, fields, **_kw):
            seen_fields.update({f.key: f for f in fields})
            return {"amount": 0, "price": 10}

        session = MagicMock()
        with (
            patch.object(sell_mod, "getMarketInfo", new_callable=AsyncMock, return_value=html),
            patch.object(sell_mod, "tui_form", side_effect=_fake_form),
            patch.object(sell_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await sell_mod.createOffer(session, city, 0, gold=100)
        self.assertIsNone(res)
        self.assertEqual(seen_fields["amount"].min_val, 1)
        mock_msg.assert_awaited_once()


class TestBug03ActivateMiracle(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_with_none_available_in_does_not_crash(self):
        island = {
            "wonder": 5,
            "wonderName": "Hephaistos' Forge",
            "wonderActivationLevel": 0,
            "available": False,
            "available_in": None,
            "ciudad": {"name": "Alpha"},
        }
        seen = {}

        async def _fake_form(_title, fields, **kwargs):
            seen["choices"] = fields[0].choices
            seen["info"] = kwargs["info_fn"]({"island": "5"})
            return {"island": "5", "activate_now": False, "iterations": 2}

        session = MagicMock()
        with (
            patch.object(miracle_mod, "obtainMiraclesAvailable", new_callable=AsyncMock, return_value=[island]),
            patch.object(miracle_mod, "tui_form", side_effect=_fake_form),
            patch.object(miracle_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await miracle_mod.activateMiracle(session, None, None, [])

        self.assertIn("Unavailable", seen["choices"][0][1])
        self.assertIn("unknown", seen["info"].lower())
        self.assertIn("unknown", mock_msg.await_args.args[1].lower())
        self.assertEqual(cfg, {"session": session, "wonder": "5", "iterations": 2})


class TestBug04Donate(unittest.IsolatedAsyncioTestCase):
    def test_wood_counts_handles_fewer_than_two_rows(self):
        self.assertEqual(donate_mod._wood_counts("<html></html>"), (0, 0, 0))
        self.assertEqual(
            donate_mod._wood_counts('<li class="wood">1,200</li>'),
            (1200, 0, 0),
        )
        self.assertEqual(
            donate_mod._wood_counts('<li class="wood">1,200</li><li class="wood">300</li>'),
            (1200, 300, 0),
        )

    async def test_non_tty_city_select_unicode_validator_and_zero_wood_and_maxed(self):
        own = (["111"], {"111": {"name": "Alpha", "coords": "[10:20]"}})
        city_zero = {"id": "111", "name": "Alpha", "availableResources": [0, 0, 0, 0, 0]}
        session = MagicMock()
        with (
            patch.object(donate_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(donate_mod, "getCityById", new_callable=AsyncMock, return_value=city_zero),
            patch.object(donate_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
            patch.object(donate_mod, "tui_form", new_callable=AsyncMock) as mock_form,
            patch("ikabot.helpers.tui.components.is_interactive_tty", return_value=False),
            patch("ikabot.helpers.tui.components.read_async", new_callable=AsyncMock, return_value="1"),
        ):
            res = await donate_mod.donate(session, None, None, ["1"])
        self.assertIsNone(res)
        mock_form.assert_not_awaited()
        self.assertIn("no wood", mock_msg.await_args.args[1].lower())

        # Both mines maxed (needed == 0)
        city = {"id": "111", "name": "Alpha", "availableResources": [100, 0, 0, 0, 0]}
        maxed_info = {
            "islandId": "77",
            "woodOnInventory": 0,
            "resource": {"name": "Saw mill", "level": 50, "donated": 0, "needed": 0, "upgrading": False, "endUpgradeTime": 0},
            "tradegood": {"name": "Quarry", "level": 50, "donated": 0, "needed": 0, "upgrading": False, "endUpgradeTime": 0},
        }
        with (
            patch.object(donate_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(donate_mod, "tui_select", new_callable=AsyncMock, return_value="111"),
            patch.object(donate_mod, "getCityById", new_callable=AsyncMock, return_value=city),
            patch.object(donate_mod, "donation_info", new_callable=AsyncMock, return_value=maxed_info),
            patch.object(donate_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
            patch.object(donate_mod, "tui_form", new_callable=AsyncMock) as mock_form,
        ):
            res = await donate_mod.donate(session, None, None, [])
        self.assertIsNone(res)
        mock_form.assert_not_awaited()
        self.assertIn("maxed", mock_msg.await_args.args[1].lower())

        # Unicode digit & default != "0" & "half" resolving to 0
        city_one = {"id": "111", "name": "Alpha", "availableResources": [1, 0, 0, 0, 0]}
        normal_info = {
            "islandId": "77",
            "woodOnInventory": 0,
            "resource": {"name": "Saw mill", "level": 10, "donated": 0, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
            "tradegood": {"name": "Quarry", "level": 10, "donated": 0, "needed": 1000, "upgrading": False, "endUpgradeTime": 0},
        }
        seen = {}

        async def _capture(_title, fields, **_kw):
            seen.update({f.key: f for f in fields})
            return None

        with (
            patch.object(donate_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(donate_mod, "tui_select", new_callable=AsyncMock, return_value="111"),
            patch.object(donate_mod, "getCityById", new_callable=AsyncMock, return_value=city_one),
            patch.object(donate_mod, "donation_info", new_callable=AsyncMock, return_value=normal_info),
            patch.object(donate_mod, "tui_form", side_effect=_capture),
        ):
            await donate_mod.donate(session, None, None, [])

        amt_field = seen["amount"]
        self.assertNotEqual(amt_field.default, "0")
        self.assertIsNotNone(amt_field.validator("²"))
        self.assertIsNotNone(amt_field.validator("0"))
        self.assertIsNotNone(amt_field.validator("half"))
        self.assertIsNone(amt_field.validator("all"))


class TestBug05SendAndRTMCoords(unittest.IsolatedAsyncioTestCase):
    async def test_get_island_and_islandIdFromCoords_catch_index_error(self):
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        with patch.object(send_mod, "getIsland", side_effect=IndexError("bad")):
            with self.assertRaisesRegex(ValueError, "no island found at 10:20"):
                await send_mod.get_island(session, "10:20", "island")
            with self.assertRaisesRegex(ValueError, "island 55 was not found"):
                await send_mod.get_island(session, "55", "island")
        with patch.object(search_mod, "getIsland", side_effect=IndexError("bad")):
            with self.assertRaisesRegex(ValueError, "no island found at 10:20"):
                await search_mod.islandIdFromCoords(session, "10:20")

    async def test_send_resources_rejects_mismatched_fallback_island(self):
        own_ids = ["111"]
        own_cities = {"111": {"name": "Alpha", "coords": "[10:10]"}}
        fallback_island = {"id": "50", "x": 10, "y": 10, "cities": []}
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        with (
            patch.object(send_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=(own_ids, own_cities)),
            patch.object(send_mod, "getIsland", return_value=fallback_island),
            patch.object(
                send_mod,
                "tui_form",
                new_callable=AsyncMock,
                side_effect=[
                    {"origin": "111", "destination_type": "foreign", "x": 99, "y": 99, "use_freighters": False},
                    None,
                ],
            ),
            patch.object(send_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await send_mod.sendResources(session, None, None, [])
        self.assertIsNone(res)
        self.assertIn("99:99", mock_msg.await_args.args[1])

    async def test_rtm_rejects_mismatched_island_vacation_cities_and_empty_username_own_bug(self):
        own_ids = ["111", "222"]
        own_cities = {"111": {"name": "Alpha"}, "222": {"name": "Beta"}}
        fallback_island = {"id": "50", "x": 10, "y": 10, "name": "Home", "tradegood": "1", "cities": []}
        real_island = {
            "id": "999",
            "x": 50,
            "y": 60,
            "name": "Far",
            "tradegood": "1",
            "cities": [
                {"id": "888", "type": "city", "state": "vacation", "name": "Vacay", "Name": "Other"},
                {"id": "777", "type": "city", "state": "", "name": "", "Name": ""},
            ],
        }
        session = MagicMock()
        session.username = ""
        session.get = AsyncMock(return_value="<html></html>")
        form_base = {
            "mode": "consolidate",
            "use_freighters": False,
            "source_mode": "single",
            "origin_city_single": "111",
            "destination_type": "external",
            "x": 50,
            "y": 60,
            "send_mode": "send",
            "send_wood": 100,
            "send_wine": 0,
            "send_marble": 0,
            "send_crystal": 0,
            "send_sulfur": 0,
            "interval_hours": 0,
            "notify": "none",
        }
        seen_choices = []

        async def _fake_select(_title, choices, **_kw):
            seen_choices.append(choices)
            return choices[0][0]

        with (
            patch.object(rtm_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=(own_ids, own_cities)),
            patch.object(rtm_mod, "telegramDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch.object(rtm_mod, "discordDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch.object(rtm_mod, "getIsland", side_effect=[fallback_island, real_island]),
            patch.object(rtm_mod, "tui_form", new_callable=AsyncMock, return_value=form_base),
            patch.object(rtm_mod, "tui_select", side_effect=_fake_select),
            patch.object(rtm_mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
            patch.object(rtm_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await rtm_mod.resourceTransportManager(session, None, None, [])

        self.assertIn("50:60", mock_msg.await_args.args[1])
        # Only non-vacation city 777 is offered
        self.assertEqual([c[0]["id"] for c in seen_choices[0]], ["777"])
        # Because dest_is_own uses own_ids membership (not username == ""), island is preserved
        self.assertEqual(cfg["island"], "999")


class TestBug06And07AsyncHelpersAndDiscordOnly(unittest.IsolatedAsyncioTestCase):
    async def test_discord_only_configurators_proceed(self):
        session = MagicMock()
        with (
            patch.object(attacks_mod, "discordDataIsValidAsync", new_callable=AsyncMock, return_value=True),
            patch.object(attacks_mod, "checkTelegramData", new_callable=AsyncMock, return_value=False) as mock_tg,
            patch.object(attacks_mod, "tui_input", new_callable=AsyncMock, return_value=10),
            patch.object(attacks_mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await attacks_mod.alertAttacks(session, None, None, [])
        self.assertEqual(cfg["minutes"], 10)
        mock_tg.assert_not_awaited()

        with (
            patch.object(wine_mod, "discordDataIsValidAsync", new_callable=AsyncMock, return_value=True),
            patch.object(wine_mod, "checkTelegramData", new_callable=AsyncMock, return_value=False) as mock_tg,
            patch.object(
                wine_mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"hours": 4, "auto_transfer": False, "amount": None},
            ),
            patch.object(wine_mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await wine_mod.alertLowWine(session, None, None, [])
        self.assertEqual(cfg["hours"], 4)
        mock_tg.assert_not_awaited()

        with (
            patch.object(search_mod, "discordDataIsValidAsync", new_callable=AsyncMock, return_value=True),
            patch.object(search_mod, "checkTelegramData", new_callable=AsyncMock, return_value=False) as mock_tg,
            patch.object(
                search_mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={
                    "mode": "own",
                    "x": None,
                    "y": None,
                    "add_another": False,
                    "waiting_time": 10,
                    "notify_fights": False,
                },
            ),
            patch.object(search_mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await search_mod.searchForIslandSpaces(session, None, None, [])
        self.assertEqual(cfg["time"], 10)
        mock_tg.assert_not_awaited()

    async def test_prepare_functions_use_async_helpers(self):
        session = MagicMock()
        with (
            patch.object(attacks_mod, "requireNotificationsAsync", new_callable=AsyncMock) as m_a,
            patch.object(wine_mod, "requireNotificationsAsync", new_callable=AsyncMock) as m_w,
            patch.object(search_mod, "requireNotificationsAsync", new_callable=AsyncMock) as m_s,
            patch.object(pirate_mod, "updateProcessListAsync", new_callable=AsyncMock, return_value=[]) as m_p,
            patch.object(pirate_mod, "getPiracyCities", new_callable=AsyncMock, return_value=[{"id": "1"}]),
        ):
            await attacks_mod.prepare_alertAttacks(session, minutes=10)
            await wine_mod.prepare_alertLowWine(session, hours=5)
            await search_mod.prepare_searchForIslandSpaces(session, time=10)
            await pirate_mod.prepare_autoPirate(session, pirateCount=2, pirateMissionChoice=1)
        m_a.assert_awaited_once()
        m_w.assert_awaited_once()
        m_s.assert_awaited_once()
        m_p.assert_awaited_once()


class TestBug08DistributeResources(unittest.IsolatedAsyncioTestCase):
    async def test_no_zero_division_and_clamps_negative_free_storage(self):
        cities = {
            "1": {"id": "1", "name": "A", "availableResources": [500, 0, 0, 0, 0], "freeSpaceForResources": [-50, 0, 0, 0, 0], "storageCapacity": 100},
            "2": {"id": "2", "name": "B", "availableResources": [500, 0, 0, 0, 0], "freeSpaceForResources": [-10, 0, 0, 0, 0], "storageCapacity": 100},
        }
        session = MagicMock()
        session.get = AsyncMock(side_effect=["1", "2"])
        with patch.object(distribute_mod, "getCity", side_effect=[cities["1"], cities["2"]]):
            routes = await distribute_mod.distribute_evenly(session, 0, ["1", "2"], cities)
        self.assertEqual(routes, [])


class TestBug09AutoPirateValidators(unittest.TestCase):
    def test_rejects_unicode_digits(self):
        self.assertIsNotNone(pirate_mod._validate_pirate_count("²"))
        self.assertIsNotNone(pirate_mod._validate_convert_points("²"))
        self.assertIsNotNone(pirate_mod._validate_pirate_count("٣"))
        self.assertIsNone(pirate_mod._validate_pirate_count("12"))
        self.assertIsNone(pirate_mod._validate_convert_points("0"))


class TestBug10DumpWorld(unittest.IsolatedAsyncioTestCase):
    def test_filter_on_condition_boolean_logic_and_all_ops(self):
        isl = {"x": 10, "y": 20, "id": 5, "resource_type": 2, "miracle_type": 5, "wood_lvl": 12, "luxury_lvl": 8, "players": 1}
        self.assertTrue(dump_mod.filter_on_condition(isl, "players == 99 or wood_lvl == 12"))
        self.assertFalse(dump_mod.filter_on_condition(isl, "players == 99 and wood_lvl == 12"))
        self.assertTrue(dump_mod.filter_on_condition(isl, "not (players == 99)"))
        self.assertTrue(dump_mod.filter_on_condition(isl, "wood_lvl >= 12 and luxury_lvl <= 8 and players != 2"))
        self.assertTrue(dump_mod.filter_on_condition(isl, "5 < wood_lvl <= 12"))
        with self.assertRaises(ValueError):
            dump_mod.filter_on_condition(isl, "evil == 1")

    async def test_view_dump_coords_handles_string_tradegood(self):
        dump_data = {
            "name": "s1-en",
            "shallow": False,
            "islands": [
                {
                    "id": "50",
                    "x": 10,
                    "y": 20,
                    "name": "TestIsle",
                    "tradegood": "2",
                    "wonder": "5",
                    "wonderLevel": 3,
                    "resourceLevel": 12,
                    "tradegoodLevel": 8,
                    "cities": [],
                }
            ],
        }
        session = MagicMock()
        with (
            patch.object(dump_mod.os.path, "exists", return_value=True),
            patch.object(dump_mod, "get_files", return_value=["s1-en/fake.json.gz"]),
            patch.object(dump_mod.gzip, "open"),
            patch.object(dump_mod.json, "load", return_value=dump_data),
            patch.object(dump_mod, "tui_select", new_callable=AsyncMock, side_effect=["s1-en/fake.json.gz", "coords", None]),
            patch.object(dump_mod, "tui_form", new_callable=AsyncMock, return_value={"x": 10, "y": 20}),
            patch.object(dump_mod, "tui_view", new_callable=AsyncMock) as mock_view,
            patch.object(dump_mod, "tui_confirm", new_callable=AsyncMock, return_value=False),
        ):
            await dump_mod.view_dump(session)
        self.assertIn("Marble", mock_view.await_args.args[1])


class TestBug11ConsolidateResources(unittest.IsolatedAsyncioTestCase):
    async def test_warns_and_loops_when_all_limits_negative(self):
        own_ids = ["1", "2"]
        own_cities = {"1": {"name": "Alpha"}, "2": {"name": "Beta"}}
        all_blank = {
            "destination": "1",
            "origins": ["2"],
            "wood": None,
            "wine": None,
            "marble": None,
            "crystal": None,
            "sulfur": None,
            "interval": 1,
            "ship_type": consolidate_mod.SHIP_TYPE_TRADE_SHIPS,
        }
        valid = dict(all_blank, wood=0)
        session = MagicMock()
        with (
            patch.object(consolidate_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=(own_ids, own_cities)),
            patch.object(consolidate_mod, "tui_form", new_callable=AsyncMock, side_effect=[all_blank, valid]) as mock_form,
            patch.object(consolidate_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
            patch.object(consolidate_mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
        ):
            cfg = await consolidate_mod.consolidateResources(session, None, None, [])
        self.assertEqual(mock_form.await_count, 2)
        mock_msg.assert_awaited_once()
        self.assertEqual(cfg["limits"], [0, -1, -1, -1, -1])


class TestBug12SearchForIslandSpacesMultiIsland(unittest.IsolatedAsyncioTestCase):
    async def test_custom_mode_supports_multiple_islands_and_round_trips(self):
        session = MagicMock()
        calls = []

        async def _fake_form(_title, fields, **kwargs):
            calls.append(kwargs.get("info"))
            if len(calls) == 1:
                return {"mode": "custom", "x": 10, "y": 20, "add_another": True, "waiting_time": 10, "notify_fights": True}
            return {"mode": "custom", "x": 30, "y": 40, "add_another": False, "waiting_time": 10, "notify_fights": True}

        with (
            patch.object(search_mod, "discordDataIsValidAsync", new_callable=AsyncMock, return_value=True),
            patch.object(search_mod, "tui_form", side_effect=_fake_form),
            patch.object(search_mod, "islandIdFromCoords", new_callable=AsyncMock, side_effect=["100", "200"]),
            patch.object(search_mod, "tui_message", new_callable=AsyncMock),
            patch.object(search_mod, "requireNotificationsAsync", new_callable=AsyncMock),
        ):
            cfg = await search_mod.searchForIslandSpaces(session, None, None, [])
            self.assertEqual(cfg["islandList"], ["100", "200"])
            self.assertIn("[10:20]", calls[1])
            prepared = await search_mod.prepare_searchForIslandSpaces(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"time": 10, "islandList": ["100", "200"], "fights": "y"})


if __name__ == "__main__":
    unittest.main()

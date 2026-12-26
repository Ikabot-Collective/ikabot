import json
import unittest
from unittest.mock import AsyncMock, Mock, call, patch
import sys
import os

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../"))
)

from ikabot.function.trainSpies import (
    CRYSTAL_FLOOR,
    GOLD_FLOOR,
    ORDER_DELAY,
    PASS_LIMIT,
    UNKNOWN_COST,
    describeShortfall,
    READ_DELAY,
    SpyTrainer,
    cityNeed,
    orderAccepted,
    parseSafehouse,
    planSpyTraining,
)


def safehouse(capacity=None, free=None, order_max=None, gold=150, crystal=40):
    return {
        "capacity": capacity,
        "freeSlots": free,
        "orderMax": order_max,
        "goldPerSpy": gold,
        "crystalPerSpy": crystal,
    }


def city(name, house, crystal=100000, city_id=None):
    return {
        "id": city_id or name,
        "name": name,
        "position": 7,
        "crystal": crystal,
        "safehouse": house,
    }


def settings(target=0, gold_floor=0, crystal_floor=0, max_per_pass=1000):
    return {
        "target": target,
        "goldFloor": gold_floor,
        "crystalFloor": crystal_floor,
        "maxPerPass": max_per_pass,
    }


# markup captured from a real safehouse (Brazilian server), only the parts the parser reads
STATS = """<div class="spy_stats_content"> <b>{capacity}</b> <ul class="disc-list">
 <li>{free}</li> <li>{defence}</li> <li>{used}</li> </ul> </div>"""
COSTS = """<div class="costs"> <ul class="resources"> <li class="gold" id="js_spygold">{gold}</li>
 <li class="glass" id="js_spyglass">{crystal}</li> <li class="time" id="js_spycompletion">1m 56s</li>
 </ul> </div>"""
SLIDER = """<script>create_slider({{ dir: 'ltr', id: "slider_spy", maxValue: {max},
 overcharge: 0, iniValue: 0, bg: "sliderbg_spy" }});</script>"""
# a city with spies on missions lists them below the stats, in the same kind of list
SPYINFO = """<div class="spyinfo"><ul><li>4 estão em uso</li></ul></div>"""


def safehouseHtml(capacity, free, defence, used, gold="150", crystal="40", slider=None):
    html = STATS.format(capacity=capacity, free=free, defence=defence, used=used)
    html += COSTS.format(gold=gold, crystal=crystal)
    if slider is not None:
        html += SLIDER.format(max=slider)
    return html + SPYINFO


class TestParseSafehouse(unittest.TestCase):
    def test_reads_a_safehouse_with_room(self):
        html = safehouseHtml(
            "Podes treinar 40",
            "36 esperam por treino",
            "4 estão a trabalhar na defesa",
            "0 estão em uso",
            slider=36,
        )

        self.assertEqual(
            parseSafehouse(html),
            {
                "orderMax": 36,
                "capacity": 40,
                "freeSlots": 36,
                "goldPerSpy": 150,
                "crystalPerSpy": 40,
            },
        )

    def test_a_full_safehouse_has_no_train_form(self):
        """With no free slot the game leaves the slider out, nothing can be ordered"""
        html = safehouseHtml(
            "Podes treinar 40",
            "0 esperam por treino",
            "6 estão a trabalhar na defesa",
            "4 estão em uso",
        )

        result = parseSafehouse(html)
        self.assertEqual(result["orderMax"], 0)
        self.assertEqual(result["freeSlots"], 0)

    def test_does_not_depend_on_the_language(self):
        """The labels are translated, the numbers are taken by position"""
        html = safehouseHtml(
            "You can train 40",
            "Waiting for training: 12",
            "3 working in defence",
            "5 in use",
            slider=12,
        )

        result = parseSafehouse(html)
        self.assertEqual(result["capacity"], 40)
        self.assertEqual(result["freeSlots"], 12)

    def test_thousands_separator_in_the_cost(self):
        html = safehouseHtml(
            "40", "10", "30", "0", gold="1.500", crystal="1,200", slider=10
        )

        result = parseSafehouse(html)
        self.assertEqual(result["goldPerSpy"], 1500)
        self.assertEqual(result["crystalPerSpy"], 1200)

    def test_missions_list_does_not_count_as_free_slots(self):
        """The spies abroad are listed after the stats and must not be read as free slots"""
        html = safehouseHtml("40", "30", "6", "4", slider=30)

        self.assertEqual(parseSafehouse(html)["freeSlots"], 30)

    def test_empty_html_gives_nothing(self):
        result = parseSafehouse("")
        self.assertIsNone(result["orderMax"])
        self.assertIsNone(result["capacity"])


class TestCityNeed(unittest.TestCase):
    def test_fill_mode_orders_the_empty_slots(self):
        self.assertEqual(cityNeed(safehouse(capacity=40, free=12, order_max=40), 0), 12)

    def test_fill_mode_falls_back_to_the_slider(self):
        """Without the slot count the slider still says how many can be trained"""
        self.assertEqual(cityNeed(safehouse(order_max=9), 0), 9)

    def test_the_slider_caps_the_order(self):
        self.assertEqual(cityNeed(safehouse(capacity=40, free=30, order_max=10), 0), 10)

    def test_target_mode_orders_the_gap(self):
        """40 slots, 30 free means 10 spies are there, 25 wanted means 15 more"""
        self.assertEqual(
            cityNeed(safehouse(capacity=40, free=30, order_max=40), 25), 15
        )

    def test_target_above_capacity_fills_up(self):
        self.assertEqual(cityNeed(safehouse(capacity=20, free=5, order_max=20), 50), 5)

    def test_target_already_reached(self):
        self.assertEqual(cityNeed(safehouse(capacity=40, free=10, order_max=40), 20), 0)

    def test_target_needs_the_counts(self):
        """Guessing could train spies the user did not want"""
        self.assertEqual(cityNeed(safehouse(order_max=30), 10), 0)

    def test_full_safehouse(self):
        self.assertEqual(cityNeed(safehouse(capacity=40, free=0, order_max=0), 0), 0)


class TestPlanSpyTraining(unittest.TestCase):
    def test_orders_what_every_city_needs(self):
        cities = [
            city("A", safehouse(capacity=40, free=5, order_max=40)),
            city("B", safehouse(capacity=40, free=20, order_max=40)),
        ]

        orders, notes = planSpyTraining(cities, 1000000, settings())

        self.assertEqual(
            [(o["name"], o["amount"]) for o in orders], [("B", 20), ("A", 5)]
        )
        self.assertEqual(orders[0]["gold"], 20 * 150)
        self.assertEqual(orders[0]["crystal"], 20 * 40)
        self.assertEqual(notes, {})

    def test_gold_floor_limits_the_orders(self):
        """1500 gold above the floor pays for 10 spies, shared by the biggest need first"""
        cities = [
            city("A", safehouse(capacity=40, free=8, order_max=40)),
            city("B", safehouse(capacity=40, free=6, order_max=40)),
        ]

        orders, notes = planSpyTraining(cities, 11500, settings(gold_floor=10000))

        self.assertEqual(
            [(o["name"], o["amount"]) for o in orders], [("A", 8), ("B", 2)]
        )
        self.assertEqual(notes["B"], {"amount": 2, "need": 6, "reason": GOLD_FLOOR})

    def test_crystal_floor_is_per_city(self):
        cities = [
            city("A", safehouse(capacity=40, free=10, order_max=40), crystal=5200),
            city("B", safehouse(capacity=40, free=10, order_max=40), crystal=100000),
        ]

        orders, notes = planSpyTraining(cities, 1000000, settings(crystal_floor=5000))

        self.assertEqual({o["name"]: o["amount"] for o in orders}, {"A": 5, "B": 10})
        self.assertEqual(notes["A"], {"amount": 5, "need": 10, "reason": CRYSTAL_FLOOR})

    def test_max_per_pass_is_shared_by_all_cities(self):
        cities = [
            city("A", safehouse(capacity=40, free=10, order_max=40)),
            city("B", safehouse(capacity=40, free=8, order_max=40)),
            city("C", safehouse(capacity=40, free=3, order_max=40)),
        ]

        orders, notes = planSpyTraining(cities, 1000000, settings(max_per_pass=12))

        self.assertEqual(
            [(o["name"], o["amount"]) for o in orders], [("A", 10), ("B", 2)]
        )
        self.assertEqual(notes["B"], {"amount": 2, "need": 8, "reason": PASS_LIMIT})
        self.assertEqual(notes["C"], {"amount": 0, "need": 3, "reason": PASS_LIMIT})

    def test_zero_means_no_limit(self):
        """Every city is filled in one run, one order each"""
        cities = [
            city("A", safehouse(capacity=40, free=35, order_max=35)),
            city("B", safehouse(capacity=40, free=30, order_max=30)),
            city("C", safehouse(capacity=40, free=0, order_max=0)),
        ]

        orders, notes = planSpyTraining(cities, 10**7, settings(max_per_pass=0))

        self.assertEqual(
            [(o["name"], o["amount"]) for o in orders], [("A", 35), ("B", 30)]
        )
        self.assertEqual(notes, {})

    def test_no_limit_still_respects_the_gold_floor(self):
        cities = [
            city("A", safehouse(capacity=40, free=35, order_max=35)),
            city("B", safehouse(capacity=40, free=30, order_max=30)),
        ]

        orders, notes = planSpyTraining(cities, 6000, settings(max_per_pass=0))

        self.assertEqual(
            [(o["name"], o["amount"]) for o in orders], [("A", 35), ("B", 5)]
        )
        self.assertEqual(notes["B"]["reason"], GOLD_FLOOR)

    def test_a_missing_resource_wins_over_the_pass_limit(self):
        """When both stop at the same number, the next run would not fix the missing gold"""
        cities = [city("A", safehouse(capacity=40, free=10, order_max=40))]

        orders, notes = planSpyTraining(cities, 750, settings(max_per_pass=5))

        self.assertEqual(orders[0]["amount"], 5)
        self.assertEqual(notes["A"]["reason"], GOLD_FLOOR)

    def test_no_gold_left_orders_nothing(self):
        cities = [city("A", safehouse(capacity=40, free=10, order_max=40))]

        orders, notes = planSpyTraining(cities, 5000, settings(gold_floor=10000))

        self.assertEqual(orders, [])
        self.assertEqual(notes["A"], {"amount": 0, "need": 10, "reason": GOLD_FLOOR})

    def test_unknown_cost_skips_the_city(self):
        """The cost is read from the page, without it nothing is ordered"""
        cities = [city("A", safehouse(capacity=40, free=10, order_max=40, gold=None))]

        orders, notes = planSpyTraining(cities, 1000000, settings())

        self.assertEqual(orders, [])
        self.assertEqual(notes["A"]["reason"], UNKNOWN_COST)

    def test_notes_of_cities_with_the_same_name_do_not_mix(self):
        cities = [
            city("Same", safehouse(capacity=40, free=10, gold=None), city_id="1"),
            city("Same", safehouse(capacity=40, free=10), crystal=0, city_id="2"),
        ]

        _, notes = planSpyTraining(cities, 10**6, settings())

        self.assertEqual(notes["1"]["reason"], UNKNOWN_COST)
        self.assertEqual(notes["2"]["reason"], CRYSTAL_FLOOR)

    def test_cities_with_nothing_to_train_are_left_out(self):
        cities = [city("A", safehouse(capacity=40, free=0, order_max=0))]

        orders, notes = planSpyTraining(cities, 1000000, settings())

        self.assertEqual((orders, notes), ([], {}))


class TestDescribeShortfall(unittest.TestCase):
    def test_pass_limit_is_left_for_the_next_run(self):
        note = {"amount": 0, "need": 35, "reason": PASS_LIMIT}

        self.assertEqual(describeShortfall(note), "35 left for the next run")

    def test_missing_gold(self):
        note = {"amount": 2, "need": 6, "reason": GOLD_FLOOR}

        self.assertEqual(
            describeShortfall(note), "4 not trained, not enough gold above the floor"
        )

    def test_missing_crystal(self):
        note = {"amount": 5, "need": 10, "reason": CRYSTAL_FLOOR}

        self.assertEqual(
            describeShortfall(note), "5 not trained, not enough crystal above the floor"
        )

    def test_unknown_cost(self):
        note = {"amount": 0, "need": 10, "reason": UNKNOWN_COST}

        self.assertEqual(describeShortfall(note), "could not read the cost of a spy")


class TestOrderAccepted(unittest.TestCase):
    def test_real_buildSpy_response(self):
        """Feedback the game sent back when one spy was ordered in a live test"""
        response = [
            ["updateGlobalData", {}],
            ["changeView", ["safehouse", ""]],
            ["updateTemplateData", {}],
            [
                "provideFeedback",
                [{"location": 4, "text": "A tua ordem foi executada.", "type": 10}],
            ],
        ]

        self.assertTrue(orderAccepted(response))

    def test_success_feedback(self):
        response = [
            ["updateGlobalData", {}],
            ["provideFeedback", [{"type": 10, "text": "ok"}]],
        ]

        self.assertTrue(orderAccepted(response))

    def test_error_feedback(self):
        response = [["provideFeedback", [{"type": 11, "text": "no"}]]]

        self.assertFalse(orderAccepted(response))

    def test_no_feedback(self):
        self.assertFalse(orderAccepted([["updateGlobalData", {}]]))


async def runPass(houses, names=None):
    """Runs one pass over cities with these safehouses, returns (results, pause mock)"""
    session = Mock()
    session.get = AsyncMock(return_value="city html")
    session.post = AsyncMock(return_value=json.dumps([["provideFeedback", [{"type": 10}]]]))
    city = {
        "position": [{"position": 8, "building": "safehouse"}],
        "availableResources": [0, 0, 0, 100000, 0],
    }
    trainer = SpyTrainer(
        session, {"target": 0, "goldFloor": 0, "crystalFloor": 0, "maxPerPass": 100}
    )
    names = names or ["City{}".format(i) for i in range(len(houses))]
    cities = {str(i): {"name": name} for i, name in enumerate(names)}
    with patch("ikabot.function.trainSpies.getCity", return_value=city), patch(
        "ikabot.function.trainSpies.getGold", new_callable=AsyncMock, return_value=(10**7, 0)
    ), patch.object(
        SpyTrainer, "_read_safehouse", new_callable=AsyncMock, side_effect=houses
    ), patch(
        "ikabot.function.trainSpies.pause", new_callable=AsyncMock
    ) as pause:
        results = await trainer.run_pass(list(cities), cities)
    return results, pause


class TestRunPass(unittest.IsolatedAsyncioTestCase):
    async def test_city_names_with_accents_are_decoded(self):
        results, _ = await runPass(
            [safehouse(capacity=40, free=10, order_max=10)], names=["Atenu00e9a"]
        )

        self.assertEqual(results[0]["name"], "Aten\u00e9a")

    async def test_cities_with_the_same_name_keep_their_own_status(self):
        houses = [
            safehouse(capacity=40, free=10, gold=None),
            safehouse(capacity=40, free=0),
        ]

        results, _ = await runPass(houses, names=["Same", "Same"])

        self.assertEqual([r["status"] for r in results], ["WARN", "OK"])


class TestPauses(unittest.IsolatedAsyncioTestCase):
    """A pass over many cities must not fire a burst of requests"""

    async def run_pass(self, houses):
        return (await runPass(houses))[1]

    async def test_pauses_between_cities_and_between_orders(self):
        houses = [safehouse(capacity=40, free=10, order_max=10) for _ in range(3)]

        pause = await self.run_pass(houses)

        self.assertEqual(pause.call_args_list.count(call(READ_DELAY)), 2)
        self.assertEqual(pause.call_args_list.count(call(ORDER_DELAY)), 2)

    async def test_no_order_pause_for_a_single_order(self):
        pause = await self.run_pass([safehouse(capacity=40, free=10, order_max=10)])

        self.assertNotIn(call(ORDER_DELAY), pause.call_args_list)
        self.assertNotIn(call(READ_DELAY), pause.call_args_list)


@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=(["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}}))
class TestPrepareTrainSpies(unittest.IsolatedAsyncioTestCase):
    async def test_normalizes_config(self, _mock_ids):
        from ikabot.function.trainSpies import prepare_trainSpies

        cfg = await prepare_trainSpies(
            Mock(), run_hours=4, cities_ids=[111, "111"], cities={"111": {"name": "Old"}},
            settings={"target": 10}, notification_mode=2, check_now=False,
        )
        self.assertEqual(cfg, {
            "run_hours": 4,
            "cities_ids": ["111"],
            "settings": {"target": 10, "goldFloor": 0, "crystalFloor": 0, "maxPerPass": 100},
            "notification_mode": 2,
            "check_now": False,
        })

    async def test_defaults_check_now_true_and_validates(self, _mock_ids):
        from ikabot.function.trainSpies import prepare_trainSpies

        cfg = await prepare_trainSpies(Mock(), run_hours=4)
        self.assertIs(cfg["check_now"], True)
        with self.assertRaisesRegex(ValueError, "check_now must be true or false"):
            await prepare_trainSpies(Mock(), run_hours=4, check_now="maybe")

    async def test_rejects_bad_values(self, _mock_ids):
        from ikabot.function.trainSpies import prepare_trainSpies

        with self.assertRaisesRegex(ValueError, "non-empty list"):
            await prepare_trainSpies(Mock(), run_hours=4, cities_ids=[])
        with self.assertRaisesRegex(ValueError, "unknown settings key"):
            await prepare_trainSpies(Mock(), run_hours=4, settings={"bogus": 1})
        with self.assertRaisesRegex(ValueError, "run_hours must be at most 24"):
            await prepare_trainSpies(Mock(), run_hours=25)


class TestDoTrainSpies(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.trainSpies.setInfoSignal")
    @patch("ikabot.function.trainSpies.getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha"}}))
    @patch.object(SpyTrainer, "run_pass", new_callable=AsyncMock, return_value=[])
    async def test_run_once_executes_async_pass(self, mock_run_pass, _ids, _sig):
        from ikabot.function.trainSpies import do_trainSpies

        session = Mock()
        await do_trainSpies.__wrapped__(session, run_hours=0, cities_ids=["111"], check_now=True)
        mock_run_pass.assert_awaited_once_with(["111"], {"111": {"name": "Alpha"}})
        session.setStatus.assert_called_once()

    @patch("ikabot.function.trainSpies.setInfoSignal")
    @patch("ikabot.function.trainSpies.getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha"}}))
    @patch.object(SpyTrainer, "run_pass", new_callable=AsyncMock, return_value=[])
    async def test_check_now_false_round_trip_skips_duplicate_immediate_pass(self, mock_run_pass, _ids, _sig):
        from ikabot.function.trainSpies import do_trainSpies, prepare_trainSpies

        session = Mock()
        with patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha"}})):
            prepared = await prepare_trainSpies(session, run_hours=0, cities_ids=["111"], check_now=False)
        self.assertIs(prepared["check_now"], False)
        await do_trainSpies.__wrapped__(session, **prepared)
        mock_run_pass.assert_not_awaited()

    @patch("ikabot.function.trainSpies.setInfoSignal")
    @patch("ikabot.function.trainSpies.getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha"}}))
    @patch.object(SpyTrainer, "run_pass", new_callable=AsyncMock, return_value=[])
    async def test_session_expired_reraises_without_sending_bot_alert(self, mock_run_pass, _ids, _sig):
        from ikabot.function.trainSpies import do_trainSpies
        from ikabot.web.session import SessionExpiredError

        session = Mock()
        mock_run_pass.side_effect = SessionExpiredError("expired")
        with patch("ikabot.function.trainSpies.sendToBot", new_callable=AsyncMock) as mock_bot:
            with self.assertRaises(SessionExpiredError):
                await do_trainSpies.__wrapped__(
                    session, run_hours=0, cities_ids=["111"], notification_mode=1, check_now=True
                )
        mock_bot.assert_not_awaited()


class TestTrainSpiesConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_dynamic_single_screen_form_structure_and_visibility(self):
        from ikabot.function import trainSpies as mod

        session = Mock()
        own = (
            ["111", "222"],
            {
                "111": {"name": "Alpha", "tradegood": "1", "coords": "[10:10]"},
                "222": {"name": "Beta", "tradegood": "3", "coords": "[10:11]"},
            },
        )
        captured = {}

        async def capture_form(title, fields, **kwargs):
            captured["title"] = title
            captured["fields"] = list(fields)
            captured["kwargs"] = kwargs
            return None

        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=capture_form),
        ):
            self.assertIsNone(await mod.trainSpies(session, None, None, []))

        by_key = {f.key: f for f in captured["fields"]}
        self.assertEqual(
            list(by_key.keys()),
            [
                "scope",
                "ignored_cities",
                "target",
                "goldFloor",
                "crystalFloor",
                "maxPerPass",
                "notification_mode",
                "run_hours",
            ],
        )
        ignored = by_key["ignored_cities"]
        self.assertEqual(ignored.kind, "multi_select")
        self.assertEqual(ignored.indent, 2)
        self.assertFalse(ignored.visible_when({"scope": "all"}))
        self.assertTrue(ignored.visible_when({"scope": "select"}))
        self.assertEqual([cid for cid, _ in ignored.choices], ["111", "222"])
        self.assertIn("(W)", ignored.choices[0][1])
        self.assertIsNotNone(ignored.validator(["111", "222"]))
        self.assertIsNone(ignored.validator(["222"]))
        self.assertEqual(by_key["target"].section, "Training Settings")

        info_fn = captured["kwargs"]["info_fn"]
        self.assertIn("All (2)", info_fn({"scope": "all"}))
        self.assertIn("1/2", info_fn({"scope": "select", "ignored_cities": ["222"]}))

    async def test_cancel_returns_none(self):
        from ikabot.function import trainSpies as mod

        session = Mock()
        own = (["111"], {"111": {"name": "Alpha", "tradegood": "1"}})

        # Cancel at dynamic form
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.trainSpies(session, None, None, []))

        # All cities ignored returns None cleanly
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "scope": "select", "ignored_cities": ["111"],
                "target": 0, "goldFloor": 0, "crystalFloor": 0, "maxPerPass": 100,
                "notification_mode": 3, "run_hours": 4,
            }),
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            self.assertIsNone(await mod.trainSpies(session, None, None, []))
            mock_msg.assert_awaited_once()

        # Cancel at confirmation
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "scope": "all", "ignored_cities": [],
                "target": 0, "goldFloor": 0, "crystalFloor": 0, "maxPerPass": 100,
                "notification_mode": 3, "run_hours": 4,
            }),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.trainSpies(session, None, None, []))

    async def test_run_once_returns_none_after_pass(self):
        from ikabot.function import trainSpies as mod

        session = Mock()
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=(["111"], {"111": {"name": "Alpha", "tradegood": "1"}})),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "scope": "all", "ignored_cities": [],
                "target": 10, "goldFloor": 0, "crystalFloor": 0, "maxPerPass": 50,
                "notification_mode": 3, "run_hours": 0,
            }),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
            patch.object(mod, "tui_view", new_callable=AsyncMock) as mock_view,
            patch.object(SpyTrainer, "run_pass", new_callable=AsyncMock, return_value=[{"name": "Alpha", "status": "OK", "note": "nothing to train"}]) as mock_pass,
        ):
            cfg = await mod.trainSpies(session, None, None, [])
            self.assertIsNone(cfg)
            mock_pass.assert_awaited_once()
            mock_view.assert_awaited_once()

    async def test_valid_config_round_trip_preserves_check_now_false(self):
        from ikabot.function import trainSpies as mod
        from ikabot.function.trainSpies import prepare_trainSpies

        session = Mock()
        own = (
            ["111", "222"],
            {"111": {"name": "Alpha", "tradegood": "1"}, "222": {"name": "Beta", "tradegood": "2"}},
        )
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "scope": "select", "ignored_cities": ["222"],
                "target": 12, "goldFloor": 5000, "crystalFloor": 1000, "maxPerPass": 40,
                "notification_mode": 2, "run_hours": 6,
            }),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
            patch.object(mod, "tui_view", new_callable=AsyncMock) as mock_view,
            patch.object(SpyTrainer, "run_pass", new_callable=AsyncMock, return_value=[{"name": "Alpha", "status": "TRAINED", "note": "5 spies"}]) as mock_pass,
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=own),
        ):
            cfg = await mod.trainSpies(session, None, None, [])
            self.assertIsNotNone(cfg)
            self.assertIs(cfg["check_now"], False)
            mock_pass.assert_awaited_once_with(["111"], {"111": {"name": "Alpha", "tradegood": "1"}})
            mock_view.assert_awaited_once()
            clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
            prepared = await prepare_trainSpies(session, **clean_cfg)
            self.assertEqual(prepared, {
                "run_hours": 6,
                "cities_ids": ["111"],
                "settings": {"target": 12, "goldFloor": 5000, "crystalFloor": 1000, "maxPerPass": 40},
                "notification_mode": 2,
                "check_now": False,
            })


if __name__ == "__main__":
    unittest.main()

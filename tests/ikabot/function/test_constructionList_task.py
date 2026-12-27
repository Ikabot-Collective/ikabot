import asyncio
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.constructionList import (
    do_it,
    estimate_first_levels,
    plan_steps,
    prepare_constructionList,
    resolve_targets,
)

OWN = (["111", "222", "333"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}, "333": {"name": "Gamma"}})


def building(position, kind, name, level, busy=False):
    return {"position": position, "building": kind, "name": name, "level": level, "isBusy": busy,
            "canUpgrade": True, "isMaxLevel": False}


def empty(position, kind):
    return {"position": position, "building": "empty", "name": "empty", "type": kind, "isBusy": False}


def city():
    return {
        "id": "111", "name": "Alpha", "availableResources": [1000, 0, 500, 0, 0], "endUpgradeTime": 0,
        "position": [
            building(0, "townHall", "Town Hall", 10),
            building(1, "architect", "Architect's Office", 4, busy=True),
            empty(2, "land"),
            building(3, "warehouse", "Warehouse", 7),
            empty(4, "land"),
            empty(5, "shore"),
        ],
    }


def table(costs=(0, 0, 0, 0, 0), time=60, last=25):
    return {lv: {"costs": list(costs), "time": time(lv) if callable(time) else time} for lv in range(1, last + 1)}


OFFERS = [
    {"building": "warehouse", "name": "Warehouse", "buildingId": "7", "type": "land", "costs": [160, 0, 0, 0, 0], "canAfford": True},
    {"building": "museum", "name": "Museum", "buildingId": "10", "type": "land", "costs": [5000, 0, 0, 0, 0], "canAfford": False},
    {"building": "port", "name": "Trading Port", "buildingId": "3", "type": "shore", "costs": [60, 0, 0, 0, 0], "canAfford": True},
]


class CostsTestCase(unittest.IsolatedAsyncioTestCase):
    """the help tables of the buildings, without the studies (the game applies them)"""
    tables = {}

    def setUp(self):
        tables = dict(self.tables)
        for target, value in (
            ("level_table", lambda session, c, kind: tables.get(kind) or table()),
            ("research_cost_factor", lambda session, c: 1.0),
            ("buildable_buildings", lambda session, c: (OFFERS, "REQ")),
        ):
            patcher = patch("ikabot.function.constructionList." + target, new_callable=AsyncMock, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def plan(self, items, order="priority", c=None):
        c = c or city()
        targets, _ = await resolve_targets(MagicMock(), c, items)
        return targets, await plan_steps(MagicMock(), c, targets, order)


class TestPlan(CostsTestCase):
    tables = {"warehouse": table([300, 0, 0, 0, 0]), "townHall": table([300, 0, 0, 0, 0]), "museum": table(last=8)}

    async def test_each_level_spends_what_the_previous_left(self):
        _, plan = await self.plan([{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12}])
        warehouse, town_hall = plan["targets"]
        # the warehouse: 2 levels cost 600 wood, the city has them
        self.assertEqual((warehouse["costs"], warehouse["missing"]), ([600, 0, 0, 0, 0], [0, 0, 0, 0, 0]))
        # the town hall gets the 400 wood left for 600
        self.assertEqual(town_hall["missing"], [200, 0, 0, 0, 0])
        self.assertEqual(town_hall["times"], [60, 60])

    async def test_the_level_is_capped_at_the_last_one(self):
        _, plan = await self.plan([{"building": "museum", "upgradeTo": 20}])
        self.assertEqual((plan["targets"][0]["requested"], plan["targets"][0]["upgradeTo"]), (20, 8))

    async def test_a_new_building_is_planned_from_level_one(self):
        _, plan = await self.plan([{"building": "museum", "upgradeTo": 3}])
        self.assertEqual([(s["target"], s["level"]) for s in plan["steps"]], [(0, 1), (0, 2), (0, 3)])


class TestSecondBuilding(CostsTestCase):
    """with a warehouse at level 43, the help table of the game goes from level 40 to 89"""
    def test_the_levels_the_game_does_not_show_are_estimated(self):
        def real(lv):
            return {"costs": [round(1000 * 1.2 ** lv) - 1000, 0, round(600 * 1.2 ** lv) - 600, 0, 0], "time": round(500 * 1.15 ** lv)}
        levels = {lv: real(lv) for lv in range(40, 90)}
        estimate_first_levels(levels)
        self.assertEqual(sorted(levels), list(range(1, 90)))
        self.assertEqual((levels[40], levels[39]["estimated"]), (real(40), True))
        for i in (0, 2):
            total, expected = (sum(table[lv]["costs"][i] for lv in range(1, 40)) for table in (levels, {lv: real(lv) for lv in range(1, 40)}))
            # never short: the shipments are worked out with this
            self.assertTrue(expected <= total <= expected * 1.1, (total, expected))
        whole = table(last=50)
        estimate_first_levels(whole)
        self.assertEqual(whole, table(last=50))


class TestCostReducers(CostsTestCase):
    tables = {"warehouse": table([0, 0, 1000, 0, 0]), "architect": table([0, 0, 5000, 0, 0])}

    async def test_a_reducer_lowers_only_what_is_built_after_it(self):
        items = [{"position": 1, "upgradeTo": 7}, {"position": 3, "upgradeTo": 8}]
        # the architect is at 4 and being expanded to 5; built first up to 7, the warehouse costs 7% less
        _, plan = await self.plan(items)
        self.assertEqual(plan["targets"][1]["costs"][2], 930)
        # the cheapest levels first: the warehouse goes before the architect, with the 5% it has then
        _, plan = await self.plan(items, order="cost")
        self.assertEqual(plan["steps"][0]["target"], 1)
        self.assertEqual(plan["targets"][1]["costs"][2], 950)


class TestOrder(CostsTestCase):
    tables = {"warehouse": table(time=lambda lv: 300 if lv == 8 else 100), "townHall": table(time=200)}

    async def test_shortest_first_keeps_the_levels_of_a_building_in_order(self):
        _, plan = await self.plan([{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12}], order="time")
        # level 9 of the warehouse is the shortest, but level 8 has to be built first
        self.assertEqual([(s["target"], s["level"]) for s in plan["steps"]], [(0, 8), (1, 11), (1, 12), (0, 9)])


class TestResolveTargets(CostsTestCase):
    async def test_a_template_expands_what_the_city_has_and_builds_the_rest(self):
        targets, done = await resolve_targets(MagicMock(), city(), [
            {"building": "warehouse", "upgradeTo": 10},
            {"building": "Warehouse", "upgradeTo": 3},
            {"building": "museum", "upgradeTo": 2},
            {"building": "townHall", "upgradeTo": 5},
            {"position": 5, "building": "port", "upgradeTo": 1},
        ])
        self.assertEqual([(t["position"], t["building"], t["new"], t["level"], t["upgradeTo"]) for t in targets], [
            (3, "warehouse", False, 7, 10),
            (2, "warehouse", True, 0, 3),
            (4, "museum", True, 0, 2),
            (5, "port", True, 0, 1),
        ])
        self.assertEqual(done, ["Town Hall is already at level 10"])

    async def test_what_cannot_be_built(self):
        bad = [
            ([{"position": 2, "upgradeTo": 3}], 'position 2 is empty, add "building"'),
            ([{"position": 2, "building": "port", "upgradeTo": 1}], "Trading Port cannot go at position 2. Free places for it: 5"),
            ([{"position": 3, "building": "museum", "upgradeTo": 1}], "position 3 holds Warehouse, not museum"),
            ([{"building": "palace", "upgradeTo": 1}], "'palace' cannot be built in Alpha. Buildings: warehouse = Warehouse"),
            ([{"building": "museum", "upgradeTo": 1}, {"building": "museum", "upgradeTo": 1, "new": True},
              {"building": "museum", "upgradeTo": 1, "new": True}], "Alpha has no free place for Museum"),
        ]
        for items, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await resolve_targets(MagicMock(), city(), items)


@patch("ikabot.function.constructionList.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: city())
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepareConstructionList(CostsTestCase):
    async def test_the_config_keeps_the_places_and_what_to_build(self, *_):
        config = await prepare_constructionList(
            MagicMock(), city_id=111, order="time",
            buildings=[{"position": "townHall", "upgradeTo": 12}, {"position": 3, "upgradeTo": "9",
                                                                  "transport": {"origins": {"2": [222]}}},
                       {"building": "museum", "upgradeTo": 3}, {"building": "architect", "upgradeTo": 3}],
            transport={"origins": {"wood": [222, "333", 222]}, "useFreighters": "y"},
        )
        self.assertEqual(config, {
            "city_id": "111", "expand": True, "order": "time",
            "buildings": [{"position": 0, "building": "townHall", "upgradeTo": 12},
                          {"position": 3, "building": "warehouse", "upgradeTo": 9, "transport": {"origins": {"marble": ["222"]}, "useFreighters": False, "useRounding": True}},
                          {"position": 2, "upgradeTo": 3, "building": "museum"}],
            "transport": {"origins": {"wood": ["222", "333"]}, "useFreighters": True, "useRounding": True},
        })
        # relaunched once the museum exists, it is expanded
        with patch("ikabot.function.constructionList.getCityById", new_callable=AsyncMock,
                   return_value=dict(city(), position=city()["position"][:2] + [building(2, "museum", "Museum", 1, busy=True)] + city()["position"][3:])):
            again = await prepare_constructionList(MagicMock(), **json.loads(json.dumps(config)))
        self.assertEqual(again["buildings"], config["buildings"])

    async def test_rejects_what_cannot_be_built(self, *_):
        bad = [
            (dict(buildings=[]), "buildings must be a list like .* Places of Alpha: 0 = Town Hall \\(townHall, level 10\\)"),
            (dict(buildings=[{"position": "palace", "upgradeTo": 3}]), "'palace' is not a building of Alpha"),
            (dict(buildings=[{"position": 1, "upgradeTo": 5}]), "nothing to build in Alpha: Architect's Office is already at level 5"),
            (dict(buildings=[{"position": 3, "upgradeTo": 9}, {"position": 3, "upgradeTo": 10}]), "already in the list"),
            (dict(buildings=[{"position": 3, "upgradeTo": 40}]), "Warehouse can only be expanded up to level 25"),
            (dict(order="fastest"), "order must be one of priority, time, cost"),
            (dict(transport={"origins": {"gold": [222]}}), "unknown resource 'gold'"),
            (dict(transport={"origins": {"wood": [111]}}), "the city cannot send to itself"),
            (dict(transport={"origins": {"wood": [999]}}), "999 is not one of your cities"),
            (dict(transport={"origins": {}}), "transport must be an object like"),
        ]
        for change, error in bad:
            config = dict(dict(city_id=111, buildings=[{"position": 3, "upgradeTo": 9}]), **change)
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_constructionList(MagicMock(), **config)

    async def test_a_config_saved_by_an_older_menu(self, *_):
        saved = {
            "city_id": "111", "city_name": "Alpha",
            "buildings": [dict(building(3, "warehouse", "Warehouse", 7), upgradeTo=9, constructionTimes=[60, 60])],
            "shipments": [{"origins": {0: [{"id": "222", "availableResources": [9] * 5}]}, "missing": [100, 0, 0, 0, 0],
                           "useFreighters": True, "useRounding": False}],
            "expand_overall": True, "wait_resources": True, "construction_queue": [60, 60], "total_time": 120,
        }
        config = await prepare_constructionList(MagicMock(), **json.loads(json.dumps(saved)))
        self.assertEqual(config, {"city_id": "111", "expand": True, "order": "priority", "buildings": [{"position": 3, "building": "warehouse", "upgradeTo": 9}],
                                  "transport": {"origins": {"wood": ["222"]}, "useFreighters": True, "useRounding": False}})


class TaskTestCase(CostsTestCase):
    async def run_task(self, task, state=None, **config):
        state = state or city()
        sent, done = [], []
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")

        async def build(session, city_id, target, waiting, queue, delay):
            state["position"][target["position"]] = building(target["position"], target["building"], target["name"], 0, busy=True)
            done.append(("build", target["position"], waiting))
            return True

        async def finish(session, city_id, *a):
            for b in state["position"]:
                if b["isBusy"]:
                    b.update(level=b["level"] + 1, isBusy=False)

        async def expand(session, city_id, b, waiting, queue, delay):
            done.append(("expand", b["position"], b["upgradeTo"], waiting))
            return True

        async def record_send(session, city_id, origins, missing, *a):
            sent.append(({i: [c["id"] for c in cs] for i, cs in origins.items()}, missing))

        with patch("ikabot.function.constructionList.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: json.loads(json.dumps(dict(state, id=str(city_id))))), \
                patch("ikabot.function.constructionList.getCity", side_effect=lambda html: json.loads(json.dumps(state))), \
                patch("ikabot.function.constructionList.getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)), \
                patch("ikabot.function.constructionList.setInfoSignal"), \
                patch("ikabot.function.constructionList.sendToBot", new_callable=AsyncMock), \
                patch("ikabot.function.constructionList.sendResourcesNeeded", new_callable=AsyncMock, side_effect=record_send), \
                patch("ikabot.function.constructionList.waitForConstruction", new_callable=AsyncMock, side_effect=finish), \
                patch("ikabot.function.constructionList.build_new", new_callable=AsyncMock, side_effect=build), \
                patch("ikabot.function.constructionList.expandBuilding", new_callable=AsyncMock, side_effect=expand):
            await task.__wrapped__(session, city_id="111", **config)
        return sent, done


class TestConstructionTask(TaskTestCase):
    tables = {"warehouse": table([300, 0, 0, 0, 0]), "townHall": table([300, 0, 0, 0, 0]), "museum": table([200, 0, 0, 0, 0], time=30)}

    async def test_sends_only_what_each_building_lacks_and_builds_in_order(self):
        sent, done = await self.run_task(do_it, transport={"origins": {"wood": ["222"], "sulfur": ["333"]}},
                                         buildings=[{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12},
                                                    {"position": 2, "building": "museum", "upgradeTo": 2}])
        # the warehouse: 600 wood, the city has them; the town hall then lacks 200 and the museum 400:
        # only wood is sent, from the city chosen for wood
        self.assertEqual(sent, [({0: ["222"]}, [200, 0, 0, 0, 0]), ({0: ["222"]}, [400, 0, 0, 0, 0])])
        self.assertEqual(done, [("expand", 3, 9, True), ("expand", 0, 12, True), ("build", 2, True), ("expand", 2, 2, True)])

    async def test_shortest_first_builds_level_by_level(self):
        _, done = await self.run_task(do_it, order="time", buildings=[{"position": 3, "upgradeTo": 8},
                                                                      {"position": 2, "building": "museum", "upgradeTo": 2}])
        self.assertEqual(done, [("build", 2, False), ("expand", 2, 2, False), ("expand", 3, 8, False)])

    async def test_a_second_building_is_built_before_its_costs_are_read(self):
        state = city()
        state["position"][3]["level"] = 43
        hidden = {lv: dict(row, costs=[900, 0, 0, 0, 0], estimated=True) if lv < 40 else row
                  for lv, row in table([300, 0, 0, 0, 0], last=89).items()}

        def shown(session, c, kind):
            # the table goes from level 1 once the city has a warehouse at level 1
            lowest = min(b["level"] for b in state["position"] if b["building"] == "warehouse")
            return hidden if lowest > 4 else table([300, 0, 0, 0, 0], last=50)

        with patch("ikabot.function.constructionList.level_table", new_callable=AsyncMock, side_effect=shown):
            sent, done = await self.run_task(do_it, state=state, transport={"origins": {"wood": ["222"]}},
                                             buildings=[{"position": 2, "building": "warehouse", "upgradeTo": 6}])
        self.assertEqual(done, [("build", 2, False), ("expand", 2, 6, True)])
        # levels 2 to 6 at their real cost, with the 1000 of the city
        self.assertEqual(sent, [({0: ["222"]}, [500, 0, 0, 0, 0])])

    async def test_cancels_shipment_tasks_cleanly_on_cancellation(self):
        state = city()
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        shipment_started = asyncio.Event()
        shipment_cancelled = False
        expand_started = asyncio.Event()

        async def slow_send(*_args, **_kwargs):
            nonlocal shipment_cancelled
            shipment_started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                shipment_cancelled = True
                raise

        async def slow_expand(*_args, **_kwargs):
            expand_started.set()
            await asyncio.sleep(60)
            return True

        with patch("ikabot.function.constructionList.getCityById", new_callable=AsyncMock, side_effect=lambda s, cid: json.loads(json.dumps(dict(state, id=str(cid))))), \
                patch("ikabot.function.constructionList.getCity", side_effect=lambda html: json.loads(json.dumps(state))), \
                patch("ikabot.function.constructionList.getChronosForgeReduction", new_callable=AsyncMock, return_value=(0, 0.0)), \
                patch("ikabot.function.constructionList.setInfoSignal"), \
                patch("ikabot.function.constructionList.sendToBot", new_callable=AsyncMock), \
                patch("ikabot.function.constructionList.sendResourcesNeeded", side_effect=slow_send), \
                patch("ikabot.function.constructionList.expandBuilding", side_effect=slow_expand):
            outer = asyncio.create_task(
                do_it.__wrapped__(
                    session,
                    city_id="111",
                    transport={"origins": {"wood": ["222"]}},
                    buildings=[{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12}],
                )
            )
            await asyncio.wait_for(shipment_started.wait(), timeout=2.0)
            await asyncio.wait_for(expand_started.wait(), timeout=2.0)
            outer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await outer
            self.assertTrue(shipment_cancelled)


if __name__ == "__main__":
    unittest.main()

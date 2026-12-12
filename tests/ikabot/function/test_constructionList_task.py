import json
import unittest
from unittest.mock import MagicMock, patch

from ikabot.function.constructionList import (
    do_it,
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


class CostsTestCase(unittest.TestCase):
    """the help tables of the buildings, without the studies (the game applies them)"""
    tables = {}

    def setUp(self):
        tables = dict(self.tables)
        for target, value in (
            ("level_table", lambda session, c, kind: tables.get(kind) or table()),
            ("research_cost_factor", lambda session, c: 1.0),
            ("buildable_buildings", lambda session, c: (OFFERS, "REQ")),
        ):
            patcher = patch("ikabot.function.constructionList." + target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def plan(self, items, order="priority", c=None):
        c = c or city()
        targets, _ = resolve_targets(MagicMock(), c, items)
        return targets, plan_steps(MagicMock(), c, targets, order)


class TestPlan(CostsTestCase):
    tables = {"warehouse": table([300, 0, 0, 0, 0]), "townHall": table([300, 0, 0, 0, 0]), "museum": table(last=8)}

    def test_each_level_spends_what_the_previous_left(self):
        _, plan = self.plan([{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12}])
        warehouse, town_hall = plan["targets"]
        # the warehouse: 2 levels cost 600 wood, the city has them
        self.assertEqual((warehouse["costs"], warehouse["missing"]), ([600, 0, 0, 0, 0], [0, 0, 0, 0, 0]))
        # the town hall gets the 400 wood left for 600
        self.assertEqual(town_hall["missing"], [200, 0, 0, 0, 0])
        self.assertEqual(town_hall["times"], [60, 60])

    def test_the_level_is_capped_at_the_last_one(self):
        _, plan = self.plan([{"building": "museum", "upgradeTo": 20}])
        self.assertEqual((plan["targets"][0]["requested"], plan["targets"][0]["upgradeTo"]), (20, 8))

    def test_a_new_building_is_planned_from_level_one(self):
        _, plan = self.plan([{"building": "museum", "upgradeTo": 3}])
        self.assertEqual([(s["target"], s["level"]) for s in plan["steps"]], [(0, 1), (0, 2), (0, 3)])


class TestCostReducers(CostsTestCase):
    tables = {"warehouse": table([0, 0, 1000, 0, 0]), "architect": table([0, 0, 5000, 0, 0])}

    def test_a_reducer_lowers_only_what_is_built_after_it(self):
        items = [{"position": 1, "upgradeTo": 7}, {"position": 3, "upgradeTo": 8}]
        # the architect is at 4 and being expanded to 5; built first up to 7, the warehouse costs 7% less
        _, plan = self.plan(items)
        self.assertEqual(plan["targets"][1]["costs"][2], 930)
        # the cheapest levels first: the warehouse goes before the architect, with the 5% it has then
        _, plan = self.plan(items, order="cost")
        self.assertEqual(plan["steps"][0]["target"], 1)
        self.assertEqual(plan["targets"][1]["costs"][2], 950)


class TestOrder(CostsTestCase):
    tables = {"warehouse": table(time=lambda lv: 300 if lv == 8 else 100), "townHall": table(time=200)}

    def test_shortest_first_keeps_the_levels_of_a_building_in_order(self):
        _, plan = self.plan([{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12}], order="time")
        # level 9 of the warehouse is the shortest, but level 8 has to be built first
        self.assertEqual([(s["target"], s["level"]) for s in plan["steps"]], [(0, 8), (1, 11), (1, 12), (0, 9)])


class TestResolveTargets(CostsTestCase):
    def test_a_template_expands_what_the_city_has_and_builds_the_rest(self):
        targets, done = resolve_targets(MagicMock(), city(), [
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

    def test_what_cannot_be_built(self):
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
                    resolve_targets(MagicMock(), city(), items)


@patch("ikabot.function.constructionList.getCityById", side_effect=lambda session, city_id: city())
@patch("ikabot.helpers.taskConfig.getIdsOfCities", return_value=OWN)
class TestPrepareConstructionList(CostsTestCase):
    def test_the_config_keeps_the_places_and_what_to_build(self, *_):
        config = prepare_constructionList(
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
        with patch("ikabot.function.constructionList.getCityById",
                   return_value=dict(city(), position=city()["position"][:2] + [building(2, "museum", "Museum", 1, busy=True)] + city()["position"][3:])):
            again = prepare_constructionList(MagicMock(), **json.loads(json.dumps(config)))
        self.assertEqual(again["buildings"], config["buildings"])

    def test_rejects_what_cannot_be_built(self, *_):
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
                    prepare_constructionList(MagicMock(), **config)

    def test_a_config_saved_by_an_older_menu(self, *_):
        saved = {
            "city_id": "111", "city_name": "Alpha",
            "buildings": [dict(building(3, "warehouse", "Warehouse", 7), upgradeTo=9, constructionTimes=[60, 60])],
            "shipments": [{"origins": {0: [{"id": "222", "availableResources": [9] * 5}]}, "missing": [100, 0, 0, 0, 0],
                           "useFreighters": True, "useRounding": False}],
            "expand_overall": True, "wait_resources": True, "construction_queue": [60, 60], "total_time": 120,
        }
        config = prepare_constructionList(MagicMock(), **json.loads(json.dumps(saved)))
        self.assertEqual(config, {"city_id": "111", "expand": True, "order": "priority", "buildings": [{"position": 3, "building": "warehouse", "upgradeTo": 9}],
                                  "transport": {"origins": {"wood": ["222"]}, "useFreighters": True, "useRounding": False}})


class SyncThread:
    """runs the shipment right away, so the test sees it"""
    def __init__(self, target, args):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)

    def join(self):
        pass


class TaskTestCase(CostsTestCase):
    def run_task(self, task, **config):
        state = city()
        sent, done = [], []

        def build(session, city_id, target, waiting, queue, delay):
            state["position"][target["position"]] = building(target["position"], target["building"], target["name"], 0, busy=True)
            done.append(("build", target["position"], waiting))
            return True

        def expand(session, city_id, b, waiting, queue, delay):
            done.append(("expand", b["position"], b["upgradeTo"], waiting))
            return True

        with patch("ikabot.function.constructionList.getCityById", side_effect=lambda session, city_id: json.loads(json.dumps(dict(state, id=str(city_id))))), \
                patch("ikabot.function.constructionList.getCity", side_effect=lambda html: json.loads(json.dumps(state))), \
                patch("ikabot.function.constructionList.getChronosForgeReduction", return_value=(0, 0.0)), \
                patch("ikabot.function.constructionList.setInfoSignal"), \
                patch("ikabot.function.constructionList.sendToBot"), \
                patch("ikabot.function.constructionList.threading.Thread", SyncThread), \
                patch("ikabot.function.constructionList.sendResourcesNeeded",
                      side_effect=lambda session, city_id, origins, missing, *a: sent.append(({i: [c["id"] for c in cs] for i, cs in origins.items()}, missing))), \
                patch("ikabot.function.constructionList.build_new", side_effect=build), \
                patch("ikabot.function.constructionList.expandBuilding", side_effect=expand):
            task.__wrapped__(MagicMock(), city_id="111", **config)
        return sent, done


class TestConstructionTask(TaskTestCase):
    tables = {"warehouse": table([300, 0, 0, 0, 0]), "townHall": table([300, 0, 0, 0, 0]), "museum": table([200, 0, 0, 0, 0], time=30)}

    def test_sends_only_what_each_building_lacks_and_builds_in_order(self):
        sent, done = self.run_task(do_it, transport={"origins": {"wood": ["222"], "sulfur": ["333"]}},
                                   buildings=[{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12},
                                              {"position": 2, "building": "museum", "upgradeTo": 2}])
        # the warehouse: 600 wood, the city has them; the town hall then lacks 200 and the museum 400:
        # only wood is sent, from the city chosen for wood
        self.assertEqual(sent, [({0: ["222"]}, [200, 0, 0, 0, 0]), ({0: ["222"]}, [400, 0, 0, 0, 0])])
        self.assertEqual(done, [("expand", 3, 9, True), ("expand", 0, 12, True), ("build", 2, True), ("expand", 2, 2, True)])

    def test_shortest_first_builds_level_by_level(self):
        _, done = self.run_task(do_it, order="time", buildings=[{"position": 3, "upgradeTo": 8},
                                                                {"position": 2, "building": "museum", "upgradeTo": 2}])
        self.assertEqual(done, [("build", 2, False), ("expand", 2, 2, False), ("expand", 3, 8, False)])


if __name__ == "__main__":
    unittest.main()

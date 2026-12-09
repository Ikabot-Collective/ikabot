import json
import unittest
from unittest.mock import MagicMock, patch

from ikabot.function.constructionList import (
    _buildConstructionSteps,
    do_it,
    getBuildingsToExpand,
    getResourcesNeeded,
    plan_construction,
    prepare_constructionList,
)

OWN = (["111", "222", "333"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}, "333": {"name": "Gamma"}})


def building(position, kind, name, level, busy=False):
    return {"position": position, "building": kind, "name": name, "level": level, "isBusy": busy,
            "canUpgrade": True, "isMaxLevel": False}


def city():
    return {
        "id": "111", "name": "Alpha", "availableResources": [1000, 0, 500, 0, 0], "endUpgradeTime": 0,
        "position": [
            building(0, "townHall", "Town Hall", 10),
            building(1, "architect", "Architect's Office", 4, busy=True),
            {"position": 2, "building": "buildingGround land", "name": "empty"},
            building(3, "warehouse", "Warehouse", 7),
        ],
    }


def fake_costs(costs_per_level, last_level=30):
    """getResourcesNeeded with fixed costs per level; records the reducers it was given"""
    seen = []

    def costs(session, city, building, current, final, reducers, time_reduction=0.0):
        seen.append(list(reducers))
        levels = max(0, min(final, last_level) - current)
        building["levelsAvailable"] = levels
        building["constructionTime"] = 60 * levels
        building["constructionTimes"] = [60] * levels
        building["constructionDetails"] = [
            {"level": level, "time": 60, "costs": list(costs_per_level)}
            for level in range(current + 1, current + levels + 1)
        ]
        if building["building"] == "architect":
            reducers[2] += levels
        return [amount * levels for amount in costs_per_level]

    return costs, seen


class TestPlanConstruction(unittest.TestCase):
    def test_each_upgrade_spends_what_the_previous_left(self):
        costs, seen = fake_costs([300, 0, 100, 0, 0])
        with patch("ikabot.function.constructionList.getResourcesNeeded", side_effect=costs):
            plans = plan_construction(MagicMock(), city(), [{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 12}])
        # the warehouse: 2 levels cost 600 wood and 200 marble, the city has them
        self.assertEqual((plans[0]["costs"], plans[0]["missing"]), ([600, 0, 200, 0, 0], [0, 0, 0, 0, 0]))
        # the town hall gets what is left: 400 wood and 300 marble for 600 and 200
        self.assertEqual(plans[1]["missing"], [200, 0, 0, 0, 0])
        self.assertEqual(plans[1]["times"], [60, 60])

    def test_cost_reducers_count_the_level_being_built_and_the_planned_ones(self):
        costs, seen = fake_costs([0, 0, 0, 0, 0])
        c = city()
        c["position"][1]["isBusy"] = True
        with patch("ikabot.function.constructionList.getResourcesNeeded", side_effect=costs):
            plan_construction(MagicMock(), c, [{"position": 1, "upgradeTo": 7}, {"position": 3, "upgradeTo": 8}])
        # the architect is at 4 and being expanded to 5; expanding it to 7 lowers the warehouse's costs
        self.assertEqual(seen[0][2], 5)
        self.assertEqual(seen[1][2], 7)

    def test_the_level_is_capped_at_the_last_one(self):
        costs, _ = fake_costs([0, 0, 0, 0, 0], last_level=8)
        with patch("ikabot.function.constructionList.getResourcesNeeded", side_effect=costs):
            plan = plan_construction(MagicMock(), city(), [{"position": 3, "upgradeTo": 20}])[0]
        self.assertEqual((plan["requested"], plan["building"]["upgradeTo"]), (20, 8))

    def test_get_resources_needed_keeps_per_level_costs_within_the_requested_range(
        self,
    ):
        html = """
            <th class="costs"><img src="wood.png"/></th>
            <th class="costs"><img src="marble.png"/></th>
            <th class="costs"><img src="time.png"/></th>
            <td class="level">1</td>
            <td class="costs"><div>10</div></div></td>
            <td class="costs"><div>2</div></div></td>
            <td class="costs">1m</td>
            <td class="level">2</td>
            <td class="costs"><div>20</div></div></td>
            <td class="costs"><div>5</div></div></td>
            <td class="costs">2m</td>
            <td class="level">3</td>
            <td class="costs"><div>999</div></div></td>
            <td class="costs"><div>999</div></div></td>
            <td class="costs">3m</td>
        """
        building_data = {"building": "warehouse"}
        city_data = {"id": "111"}
        session = MagicMock()
        session.getSessionData.return_value = {"reduccion_inv_max": True}

        with patch(
            "ikabot.function.constructionList._getBuildingHelpTable", return_value=html
        ), patch(
            "ikabot.function.constructionList.checkhash",
            side_effect=["wood", "marble", "wood", "marble"],
        ), patch(
            "ikabot.function.constructionList._parseConstructionTime",
            side_effect=[60, 120],
        ):
            total = getResourcesNeeded(
                session, city_data, building_data, 0, 2, [0, 0, 0, 0, 0]
            )

        self.assertEqual(total, [30, 0, 7, 0, 0])
        self.assertEqual(
            building_data["constructionDetails"],
            [
                {"level": 1, "time": 60, "costs": [10, 0, 2, 0, 0]},
                {"level": 2, "time": 120, "costs": [20, 0, 5, 0, 0]},
            ],
        )


class TestConstructionStepOrdering(unittest.TestCase):
    def setUp(self):
        self.buildings = [
            {
                "position": 4,
                "name": "A",
                "level": 0,
                "isBusy": False,
                "upgradeTo": 2,
                "constructionDetails": [
                    {"level": 1, "time": 60, "costs": [10, 0, 0, 0, 0]},
                    {"level": 2, "time": 120, "costs": [50, 0, 0, 0, 0]},
                    {"level": 3, "time": 1, "costs": [1, 0, 0, 0, 0]},
                ],
            },
            {
                "position": 7,
                "name": "B",
                "level": 0,
                "isBusy": False,
                "upgradeTo": 2,
                "constructionDetails": [
                    {"level": 1, "time": 60, "costs": [5, 0, 0, 0, 0]},
                    {"level": 2, "time": 90, "costs": [15, 0, 0, 0, 0]},
                ],
            },
        ]

    def test_orders_all_levels_by_time_with_stable_ties(self):
        self.assertEqual(
            _buildConstructionSteps(self.buildings, 2),
            [
                {"position": 4, "level": 1},
                {"position": 7, "level": 1},
                {"position": 7, "level": 2},
                {"position": 4, "level": 2},
            ],
        )

    def test_orders_each_level_by_sum_of_its_resources(self):
        self.assertEqual(
            _buildConstructionSteps(self.buildings, 3),
            [
                {"position": 7, "level": 1},
                {"position": 4, "level": 1},
                {"position": 7, "level": 2},
                {"position": 4, "level": 2},
            ],
        )

    def test_building_selection_returns_the_selected_order(self):
        inputs = iter(["1", "2", 11])
        with patch(
            "ikabot.function.constructionList.getCity", return_value=city()
        ), patch("ikabot.function.constructionList.banner"), patch(
            "ikabot.function.constructionList.read",
            side_effect=lambda *a, **k: next(inputs),
        ):
            buildings, ordering = getBuildingsToExpand(MagicMock(), "111")

        self.assertEqual(ordering, 2)
        self.assertEqual(
            [(building["position"], building["upgradeTo"]) for building in buildings],
            [(0, 11)],
        )


@patch("ikabot.function.constructionList.getCityById", side_effect=lambda session, city_id: city())
@patch("ikabot.helpers.taskConfig.getIdsOfCities", return_value=OWN)
class TestPrepareConstructionList(unittest.TestCase):
    def setUp(self):
        costs, _ = fake_costs([100, 0, 0, 0, 0], last_level=25)
        patcher = patch("ikabot.function.constructionList.getResourcesNeeded", side_effect=costs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_buildings_by_position_or_name(self, *_):
        config = prepare_constructionList(
            MagicMock(), city_id=111,
            buildings=[{"position": "townHall", "upgradeTo": 12}, {"position": 3, "upgradeTo": "9",
                                                                  "transport": {"origins": {"2": [222]}}}],
            transport={"origins": {"wood": [222, "333", 222]}, "useFreighters": "y"},
        )
        self.assertEqual(config, {
            "city_id": "111", "expand": True,
            "buildings": [{"position": 0, "upgradeTo": 12},
                          {"position": 3, "upgradeTo": 9, "transport": {"origins": {"marble": ["222"]}, "useFreighters": False, "useRounding": True}}],
            "transport": {"origins": {"wood": ["222", "333"]}, "useFreighters": True, "useRounding": True},
        })

    def test_preserves_an_explicit_sorted_construction_queue(self, *_):
        steps = [
            {"position": 0, "level": 11},
            {"position": 3, "level": 8},
            {"position": 0, "level": 12},
            {"position": 3, "level": 9},
        ]
        config = prepare_constructionList(
            MagicMock(),
            city_id=111,
            buildings=[
                {"position": 3, "upgradeTo": 9},
                {"position": 0, "upgradeTo": 12},
            ],
            construction_steps=steps,
        )
        self.assertEqual(config["construction_steps"], steps)

    def test_rejects_an_incomplete_explicit_construction_queue(self, *_):
        with self.assertRaisesRegex(ValueError, "missing planned building levels"):
            prepare_constructionList(
                MagicMock(),
                city_id=111,
                buildings=[{"position": 3, "upgradeTo": 9}],
                construction_steps=[{"position": 3, "level": 8}],
            )

    def test_rejects_what_cannot_be_built(self, *_):
        bad = [
            (dict(buildings=[]), "buildings must be a list like .* Buildings of Alpha: 0 = Town Hall \\(townHall, level 10\\)"),
            (dict(buildings=[{"position": "palace", "upgradeTo": 3}]), "'palace' is not a building of Alpha"),
            (dict(buildings=[{"position": 2, "upgradeTo": 3}]), "2 is not a building of Alpha"),
            (dict(buildings=[{"position": 1, "upgradeTo": 5}]), "Architect's Office is already at level 5"),
            (dict(buildings=[{"position": 3, "upgradeTo": 9}, {"position": "Warehouse", "upgradeTo": 10}]), "already in the list"),
            (dict(buildings=[{"position": 3, "upgradeTo": 40}]), "Warehouse can only be expanded up to level 25"),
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
        self.assertEqual(config, {"city_id": "111", "expand": True, "buildings": [{"position": 3, "upgradeTo": 9}],
                                  "transport": {"origins": {"wood": ["222"]}, "useFreighters": True, "useRounding": False}})


class SyncThread:
    """runs the shipment right away, so the test sees it"""
    def __init__(self, target, args):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)

    def join(self):
        pass


@patch("ikabot.function.constructionList.setInfoSignal")
@patch("ikabot.function.constructionList.sendToBot")
@patch("ikabot.function.constructionList.getChronosForgeReduction", return_value=(0, 0.0))
@patch("ikabot.function.constructionList.getCityById", side_effect=lambda session, city_id: dict(city(), id=str(city_id)))
class TestConstructionTask(unittest.TestCase):
    def test_sends_only_what_each_upgrade_lacks_and_expands_in_order(self, *_):
        costs, _ = fake_costs([300, 0, 100, 0, 0])
        sent, expanded = [], []
        with patch("ikabot.function.constructionList.getResourcesNeeded", side_effect=costs), \
                patch("ikabot.function.constructionList.threading.Thread", SyncThread), \
                patch("ikabot.function.constructionList.sendResourcesNeeded",
                      side_effect=lambda session, city_id, origins, missing, *a: sent.append(({i: [c["id"] for c in cs] for i, cs in origins.items()}, missing))), \
                patch("ikabot.function.constructionList.expandBuilding",
                      side_effect=lambda session, city_id, b, wait_resources, queue: expanded.append((b["position"], b["upgradeTo"], wait_resources))):
            do_it.__wrapped__(MagicMock(), city_id="111", transport={"origins": {"wood": ["222"], "sulfur": ["333"]}},
                              buildings=[{"position": 3, "upgradeTo": 9}, {"position": 0, "upgradeTo": 13}])
        # the warehouse: 600 wood and 200 marble, the city has them; the town hall then lacks
        # 500 wood and no marble: only wood is sent, from the city chosen for wood
        self.assertEqual(sent, [({0: ["222"]}, [500, 0, 0, 0, 0])])
        self.assertEqual(expanded, [(3, 9, True), (0, 13, True)])

    def test_sorted_steps_change_only_the_execution_order(self, *_):
        costs, _ = fake_costs([300, 0, 100, 0, 0])

        def costs_with_durations(
            session, city_data, building_data, current, final, reducers, reduction=0.0
        ):
            result = costs(
                session, city_data, building_data, current, final, reducers, reduction
            )
            level_durations = {
                0: {11: 120, 12: 60, 13: 180},
                3: {8: 60, 9: 120},
            }[building_data["position"]]
            for detail in building_data["constructionDetails"]:
                detail["time"] = level_durations[detail["level"]]
            building_data["constructionTimes"] = [
                level_durations[detail["level"]]
                for detail in building_data["constructionDetails"]
            ]
            building_data["constructionTime"] = sum(building_data["constructionTimes"])
            return result

        steps = [
            {"position": 0, "level": 11},
            {"position": 3, "level": 8},
            {"position": 0, "level": 12},
            {"position": 3, "level": 9},
            {"position": 0, "level": 13},
        ]
        sent, expanded = [], []

        def expand_step(
            session, city_id, building_data, wait_resources, queue, delay_before=True
        ):
            expanded.append(
                (building_data["position"], building_data["upgradeTo"], list(queue))
            )
            queue.pop(0)

        with patch(
            "ikabot.function.constructionList.getResourcesNeeded",
            side_effect=costs_with_durations,
        ), patch(
            "ikabot.function.constructionList.threading.Thread", SyncThread
        ), patch(
            "ikabot.function.constructionList.sendResourcesNeeded",
            side_effect=lambda session, city_id, origins, missing, *a: sent.append(
                ({i: [c["id"] for c in cs] for i, cs in origins.items()}, missing)
            ),
        ), patch(
            "ikabot.function.constructionList.expandBuilding", side_effect=expand_step
        ):
            do_it.__wrapped__(
                MagicMock(),
                city_id="111",
                transport={"origins": {"wood": ["222"], "sulfur": ["333"]}},
                buildings=[
                    {"position": 3, "upgradeTo": 9},
                    {"position": 0, "upgradeTo": 13},
                ],
                construction_steps=steps,
            )

        self.assertEqual(sent, [({0: ["222"]}, [500, 0, 0, 0, 0])])
        self.assertEqual(
            [(position, level) for position, level, _ in expanded],
            [(0, 11), (3, 8), (0, 12), (3, 9), (0, 13)],
        )
        self.assertEqual(
            [queue for _, _, queue in expanded],
            [
                [120, 60, 60, 120, 180],
                [60, 60, 120, 180],
                [60, 120, 180],
                [120, 180],
                [180],
            ],
        )


if __name__ == "__main__":
    unittest.main()

import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.autoBarbarians import (
    DEFAULT_SCHEMATICS, check_schematic, do_it, loot, ordered_waves, prepare_autoBarbarians,
)

OWN = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})
UNITS = {uid: {"name": "Unit " + uid, "amount": 500} for uid in ("302", "304", "305", "307", "308", "309", "310", "311")}
ISLAND = {"id": "4415", "x": 50, "y": 60, "barbarians": {"level": 12, "destroyed": 0, "underAttack": 0}}
CUSTOM = [{
    "level": [1, 5],
    "looting": {"units": {"302": 1}},
    "waves": {"1": {"send": [{"units": {"302": 10}}]}, "2": {"send": [{"units": {"302": 5}}, {"from_float": True, "units": {"304": 3}}]}},
}]


class TestSchematic(unittest.TestCase):
    def test_default_and_custom(self):
        self.assertIs(check_schematic("Default"), DEFAULT_SCHEMATICS["WITHOUT_HEPHAESTUS"])
        checked = check_schematic(CUSTOM)[0]
        self.assertEqual(checked["level"], [1, 5])
        self.assertEqual(checked["looting"], {"from_float": False, "units": {"302": 1}})
        # the units each city needs, when the scheme does not say: everything its waves send
        self.assertEqual(checked["needed_units"], {"main": {"302": 15}, "float": {"304": 3}})

    def test_rejects_malformed_schemes(self):
        bad = [
            ("hephaestus", 'schematic must be "default" or a list of levels'),
            ([], 'schematic must be "default" or a list of levels'),
            ([dict(CUSTOM[0], level=[5, 1])], "goes from 5 down to 1"),
            ([dict(CUSTOM[0], waves={})], "waves must be an object"),
            ([dict(CUSTOM[0], waves={"x": {"send": [{"units": {"302": 1}}]}})], "must be a whole number"),
            ([dict(CUSTOM[0], waves={"1": {"send": [{"units": {"hoplite": 1}}]}})], "'hoplite' is not a unit id"),
            ([dict(CUSTOM[0], looting=None)], "looting must be an object"),
        ]
        for value, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    check_schematic(value)

    def test_waves_go_in_battle_order(self):
        # they were sorted as text: wave 10 went before wave 2
        self.assertEqual([wave for wave, _ in ordered_waves({"10": {}, "2": {}, "1": {}})], ["1", "2", "10"])


@patch("ikabot.function.autoBarbarians.get_units", new_callable=AsyncMock, return_value=UNITS)
@patch("ikabot.function.autoBarbarians.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: {"id": city_id, "islandId": "4415" if city_id == "222" else "77"})
@patch("ikabot.function.autoBarbarians.get_island", new_callable=AsyncMock, return_value=ISLAND)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepareAutoBarbarians(unittest.IsolatedAsyncioTestCase):
    async def test_default_scheme(self, *_):
        config = await prepare_autoBarbarians(MagicMock(), island_id="50:60", city_id=111, send_notifications="n")
        self.assertEqual(config, {"island_id": "4415", "city_id": "111", "float_city_id": None,
                                  "schematic": "default", "send_notifications": False})

    async def test_the_barbarians_level_must_be_in_the_scheme(self, _ids, mock_island, *_):
        mock_island.return_value = dict(ISLAND, barbarians={"level": 45})
        with self.assertRaisesRegex(ValueError, "the barbarians of 50:60 are level 45, the schematic covers levels 1-9, 10-19, 20-29, 30-39"):
            await prepare_autoBarbarians(MagicMock(), island_id=4415, city_id=111)

    async def test_a_scheme_with_float_sends_needs_a_city_on_the_island(self, _ids, mock_island, *_):
        mock_island.return_value = dict(ISLAND, barbarians={"level": 3})
        with self.assertRaisesRegex(ValueError, "float_city_id is needed"):
            await prepare_autoBarbarians(MagicMock(), island_id=4415, city_id=111, schematic=CUSTOM)
        with self.assertRaisesRegex(ValueError, "float_city_id 111 is not on the island 50:60"):
            await prepare_autoBarbarians(MagicMock(), island_id=4415, city_id=222, float_city_id=111, schematic=CUSTOM)
        config = await prepare_autoBarbarians(MagicMock(), island_id=4415, city_id=111, float_city_id=222, schematic=CUSTOM)
        self.assertEqual((config["float_city_id"], config["schematic"][0]["level"]), ("222", [1, 5]))

    async def test_units_the_city_does_not_have(self, _ids, _island, _city, mock_units):
        mock_units.return_value = {"302": {"name": "Swordsman", "amount": 5}}
        with self.assertRaisesRegex(ValueError, "the schematic uses units .*'304'.* that are not units of the city. Units: 302 = Swordsman"):
            await prepare_autoBarbarians(MagicMock(), island_id=4415, city_id=111)

    async def test_a_config_saved_by_an_older_menu(self, *_):
        saved = {"island": dict(ISLAND, cities=[]), "city": {"id": "111", "position": []}, "float_city": None,
                 "schematic": DEFAULT_SCHEMATICS["WITHOUT_HEPHAESTUS"], "units_data": {"302": {"speed": 1}},
                 "ship_capacity": 500, "send_notifications": True}
        config = await prepare_autoBarbarians(MagicMock(), **json.loads(json.dumps(saved)))
        self.assertEqual((config["island_id"], config["city_id"], config["schematic"]), ("4415", "111", "default"))


class TestLoot(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.autoBarbarians.wait_for_arrival", new_callable=AsyncMock)
    @patch("ikabot.function.autoBarbarians.get_barbarians_info", new_callable=AsyncMock, return_value=[None, None, [None, {}]])
    @patch("ikabot.function.autoBarbarians.get_send_attack_data", new_callable=AsyncMock, return_value=({}, 1, 600))
    @patch("ikabot.function.autoBarbarians.waitForArrival", new_callable=AsyncMock, return_value=10)
    @patch("ikabot.function.autoBarbarians.get_current_attacks", new_callable=AsyncMock, return_value=[])
    @patch("ikabot.function.autoBarbarians.getIsland", return_value={"id": "4415", "barbarians": {"destroyed": 1}})
    @patch("ikabot.function.autoBarbarians.get_barbarians_lv", new_callable=AsyncMock, side_effect=[{"resources": [100, 0, 0, 0, 0]}, {"resources": [0] * 5}])
    async def test_loots_without_a_cooldown_timer(self, *_):
        # with no countdown shown, None - time.time() raised TypeError
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        session.post = AsyncMock(return_value="{}")
        scheme = {"looting": {"from_float": False, "units": {"302": 1}}}
        await loot(session, {"id": "4415"}, {"id": "111"}, scheme, 500, units_data={})
        self.assertEqual(session.post.call_count, 1)

    @patch("ikabot.function.autoBarbarians.sendToBot", new_callable=AsyncMock)
    @patch("ikabot.function.autoBarbarians.setInfoSignal")
    @patch("ikabot.function.autoBarbarians.wait_until_attack_is_over", new_callable=AsyncMock)
    @patch("ikabot.function.autoBarbarians.do_attack", new_callable=AsyncMock)
    @patch("ikabot.function.autoBarbarians.has_units_in_city", new_callable=AsyncMock, return_value=True)
    @patch("ikabot.function.autoBarbarians.waitForArrival", new_callable=AsyncMock, return_value=50)
    @patch("ikabot.function.autoBarbarians.get_barbarians_lv", new_callable=AsyncMock, side_effect=[
        {"level": 1, "ships": 2, "resources": [100, 0, 0, 0, 0]},
        {"level": 99, "ships": 2, "resources": [0] * 5},
        {"level": 99, "ships": 2, "resources": [0] * 5},
    ])
    @patch("ikabot.function.autoBarbarians.get_unit_data", new_callable=AsyncMock, return_value={"weight": 1, "speed": 60, "name": "Unit"})
    @patch("ikabot.function.autoBarbarians.getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000))
    @patch("ikabot.function.autoBarbarians.getCityById", new_callable=AsyncMock, return_value={"id": "111", "name": "Alpha"})
    @patch("ikabot.function.autoBarbarians.getIsland", return_value=dict(ISLAND, barbarians={"level": 1, "destroyed": 0}))
    @patch("ikabot.function.autoBarbarians.asyncio.sleep", new_callable=AsyncMock)
    async def test_do_it_sleeps_async_between_loops_and_stops_when_level_exceeds_scheme(self, mock_sleep, *_):
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        await do_it.__wrapped__(session, island_id="4415", city_id="111", schematic="default", send_notifications=True)
        mock_sleep.assert_awaited_once()


class TestAutoBarbariansConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_returns_none(self):
        from ikabot.function import autoBarbarians as mod

        island = dict(ISLAND, name="BarbIsle", tradegood="1", barbarians={"level": 12, "destroyed": 0, "underAttack": 0, "city": "Barbarian Village"})
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")

        # Cancel at Stage 1 dynamic form
        with (
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.autoBarbarians(session, None, None, []))

        # Disagree with requirements returns None
        with (
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "island": "4415", "city": "111", "send_notifications": True, "agree_requirements": False,
            }),
        ):
            self.assertIsNone(await mod.autoBarbarians(session, None, None, []))

        # Cancel at Stage 2 review & confirm
        schem_info = {
            "schematic_units": {"main": {"302": 90}, "float": {}, "total": {"302": 90}},
            "main_city_units": UNITS,
            "float_city_units": {},
            "schematic_ships": 5,
            "units_data": {},
        }
        with (
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value={
                "island": "4415", "city": "111", "send_notifications": True, "agree_requirements": True,
            }),
            patch.object(mod, "getCity", return_value={"id": "111", "name": "Alpha", "islandId": "4415"}),
            patch.object(mod, "has_units_in_city", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "get_schematic_information", new_callable=AsyncMock, return_value=(True, schem_info)),
            patch.object(mod, "getAvailableShips", new_callable=AsyncMock, return_value=20),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.autoBarbarians(session, None, None, []))

    async def test_valid_config_round_trip_and_breadcrumbs_through_prepare(self):
        from ikabot.function import autoBarbarians as mod

        island = dict(ISLAND, name="BarbIsle", tradegood="1", barbarians={"level": 12, "destroyed": 0, "underAttack": 0, "city": "Barbarian Village"})
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        schem_info = {
            "schematic_units": {"main": {"302": 90}, "float": {}, "total": {"302": 90}},
            "main_city_units": UNITS,
            "float_city_units": {},
            "schematic_ships": 5,
            "units_data": {},
        }
        captured_stage1 = {}

        async def _capture_stage1(title, fields, **kwargs):
            captured_stage1["fields"] = list(fields)
            captured_stage1["kwargs"] = kwargs
            return {
                "island": "4415",
                "city": "111",
                "send_notifications": False,
                "agree_requirements": True,
            }

        with (
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=_capture_stage1),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True) as mock_confirm,
            patch.object(mod, "tui_message", new_callable=AsyncMock),
            patch.object(mod, "getCity", return_value={"id": "111", "name": "Alpha", "islandId": "4415"}),
            patch.object(mod, "has_units_in_city", new_callable=AsyncMock, return_value=False),
            patch.object(mod, "get_schematic_information", new_callable=AsyncMock, return_value=(True, schem_info)),
            patch.object(mod, "getAvailableShips", new_callable=AsyncMock, return_value=20),
            patch.object(mod, "get_units", new_callable=AsyncMock, return_value=UNITS),
            patch.object(mod, "getCityById", new_callable=AsyncMock, return_value={"id": "111", "islandId": "4415"}),
            patch.object(mod, "get_island", new_callable=AsyncMock, return_value=island),
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
        ):
            cfg = await mod.autoBarbarians(session, None, None, [])
            self.assertIsNotNone(cfg)
            self.assertIs(cfg["send_notifications"], False)
            clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
            prepared = await prepare_autoBarbarians(session, **clean_cfg)
            self.assertEqual(prepared, {
                "island_id": "4415",
                "city_id": "111",
                "float_city_id": None,
                "schematic": "default",
                "send_notifications": False,
            })

            # Verify Stage 1 dynamic form fields, live info_fn & Stage 2 persistent breadcrumb + missing rams warning
            by_key = {f.key: f for f in captured_stage1["fields"]}
            self.assertEqual(
                list(by_key.keys()),
                ["island", "city", "send_notifications", "agree_requirements"],
            )
            # agree_requirements has no blocking validator so False / "n" cleanly returns None
            self.assertIsNone(by_key["agree_requirements"].validator)
            self.assertIn("BarbIsle", captured_stage1["kwargs"]["info_fn"]({"island": "4415", "city": "111"}))
            confirm_info = mock_confirm.await_args.kwargs["info"]
            self.assertIn("Island: [50:60] BarbIsle", confirm_info)
            self.assertIn("Origin: Alpha", confirm_info)
            self.assertIn("Barbarians: Lv.12", confirm_info)
            self.assertIn("Notifications: Off", confirm_info)
            self.assertIn("Missing Battering Rams", mock_confirm.await_args.args[1])


if __name__ == "__main__":
    unittest.main()

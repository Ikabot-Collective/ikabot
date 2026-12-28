import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.attackBarbarians import check_plan, do_it, prepare_attackBarbarians, wait_for_round

OWN = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})
UNITS = {"303": {"name": "Hoplite", "amount": 100}, "307": {"name": "Ram", "amount": 5}, "305": {"name": "Mortar", "amount": 0}}
ISLAND = {"id": "4415", "x": 50, "y": 60, "barbarians": {"level": 3, "destroyed": 0, "underAttack": 0}}


class TestCheckPlan(unittest.TestCase):
    def test_sorts_the_rounds_and_puts_the_loot_round_last(self):
        plan = [
            {"round": 3, "units": {"303": 10}, "ships": 2},
            {"round": 1, "units": {"Hoplite": "50", "307": 2}},
            {"loot": True, "units": {"303": 5}},
        ]
        self.assertEqual(check_plan(plan, UNITS, 10), [
            {"round": 1, "units": {"303": 50, "307": 2}, "ships": 0, "loot": False},
            {"round": 3, "units": {"303": 10}, "ships": 2, "loot": False},
            {"round": 3, "units": {"303": 5}, "loot": True},
        ])

    def test_rejects_plans_the_city_cannot_send(self):
        bad = [
            ([], "plan must be a list of rounds"),
            ([{"round": 2, "units": {"303": 1}}], "exactly one round 1"),
            ([{"round": 1, "units": {"303": 1}}, {"round": 1, "units": {"303": 1}}], "exactly one round 1"),
            ([{"loot": True, "units": {"303": 1}}], "needs a first round of attack"),
            ([{"round": 1, "units": {"303": 1}}, {"loot": True, "units": {"303": 1}}, {"round": 2, "units": {"303": 1}}],
             "the loot round must be the last one"),
            ([{"round": 1, "units": {"catapult": 1}}], "'catapult' is not a unit of the city. Units: 303 = Hoplite, 307 = Ram"),
            ([{"round": 1, "units": {"303": 0}}], "plan\\[0\\] sends no units"),
            ([{"round": 1, "units": {"303": 60}}, {"round": 2, "units": {"303": 50}}], "the city has 100 Hoplite \\(303\\), the plan sends 110"),
            ([{"round": 1, "units": {"305": 1}}], "the city has 0 Mortar"),
            ([{"round": 1, "units": {"303": 1}, "ships": 11}], "the plan sends 11 ships and the account has 10"),
        ]
        for plan, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    check_plan(plan, UNITS, 10)


@patch("ikabot.function.attackBarbarians.getTotalShips", new_callable=AsyncMock, return_value=10)
@patch("ikabot.function.attackBarbarians.get_units", new_callable=AsyncMock, return_value=UNITS)
@patch("ikabot.function.attackBarbarians.getCityById", new_callable=AsyncMock, return_value={"id": "111"})
@patch("ikabot.function.attackBarbarians.get_island", new_callable=AsyncMock, return_value=ISLAND)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepareAttackBarbarians(unittest.IsolatedAsyncioTestCase):
    async def test_ids_and_plan(self, *_):
        config = await prepare_attackBarbarians(MagicMock(), island_id="50:60", city_id=111, plan=[{"round": 1, "units": {"303": 5}}])
        self.assertEqual(config, {"island_id": "4415", "city_id": "111",
                                  "plan": [{"round": 1, "units": {"303": 5}, "ships": 0, "loot": False}]})

    async def test_rejects_other_cities_and_islands_without_barbarians(self, _ids, mock_island, *_):
        with self.assertRaisesRegex(ValueError, "city_id 999 is not one of your cities"):
            await prepare_attackBarbarians(MagicMock(), island_id=4415, city_id=999, plan=[{"round": 1, "units": {"303": 5}}])
        mock_island.return_value = {"id": "1", "x": 1, "y": 2}
        with self.assertRaisesRegex(ValueError, "island 1:2 has no barbarian village"):
            await prepare_attackBarbarians(MagicMock(), island_id=1, city_id=111, plan=[{"round": 1, "units": {"303": 5}}])

    async def test_a_config_saved_by_an_older_menu(self, *_):
        saved = {"island": dict(ISLAND, cities=[]), "city": {"id": "111", "name": "Alpha", "position": []},
                 "babarians_info": {"ships": 3}, "ship_capacity": 500,
                 "plan": [{"units": {"303": 5}, "loot": False, "round": 1, "ships": 1}, {"units": {"307": 1}, "loot": True, "round": 2}]}
        config = await prepare_attackBarbarians(MagicMock(), **json.loads(json.dumps(saved)))
        self.assertEqual((config["island_id"], config["city_id"], len(config["plan"])), ("4415", "111", 2))


class TestFixedBugs(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.attackBarbarians.wait", new_callable=AsyncMock)
    @patch("ikabot.function.attackBarbarians.getIsland", return_value={"barbarians": {"underAttack": 1}})
    async def test_a_later_round_reads_the_island_by_its_id(self, _island, _wait):
        # it used to ask for the island with the city's id
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        await wait_for_round(session, {"id": "111"}, ISLAND, 0, 1.0, 2)
        self.assertTrue(session.get.call_args.args[0].endswith("4415"))

    @patch("ikabot.function.attackBarbarians.setInfoSignal")
    @patch("ikabot.function.attackBarbarians.wait_until_attack_is_over", new_callable=AsyncMock)
    @patch("ikabot.function.attackBarbarians.get_barbarians_lv", new_callable=AsyncMock, return_value={"ships": 2})
    @patch("ikabot.function.attackBarbarians.waitForArrival", new_callable=AsyncMock, return_value=10)
    @patch("ikabot.function.attackBarbarians.wait_for_round", new_callable=AsyncMock)
    @patch("ikabot.function.attackBarbarians.load_troops", new_callable=AsyncMock, side_effect=lambda s, c, i, r, u, data, cap, *a: (data, 0, 60))
    @patch("ikabot.function.attackBarbarians.getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000))
    @patch("ikabot.function.attackBarbarians.getCityById", new_callable=AsyncMock, return_value={"id": "111", "x": 50, "y": 60})
    @patch("ikabot.function.attackBarbarians.getIsland", return_value=ISLAND)
    async def test_the_loot_round_gets_the_island_and_the_city_in_order(self, *_):
        # loot(session, island, city, ...) was called with the city and the island swapped
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        session.post = AsyncMock(return_value="{}")
        plan = [{"round": 1, "units": {"303": 5}, "ships": 0, "loot": False}, {"round": 2, "units": {"307": 1}, "loot": True}]
        with patch("ikabot.function.attackBarbarians.loot", new_callable=AsyncMock) as mock_loot:
            await do_it.__wrapped__(session, island_id="4415", city_id="111", plan=plan)
        _, island, city = mock_loot.call_args.args[:3]
        self.assertEqual((island["id"], city["id"]), ("4415", "111"))

    async def test_plan_attack_places_loot_round_after_later_battle_rounds(self):
        from ikabot.function import attackBarbarians as mod

        units = {
            "303": {"name": "Hoplite", "amount": 100},
        }
        # Round 1: 20 hoplites, 0 ships, next_action="attack"
        # Round 2 (battle round 5): 20 hoplites, round=5, 0 ships, next_action="loot"
        # Loot round: 10 hoplites
        forms = iter([
            {"unit_303": 20, "ships": 0, "next_action": "attack"},
            {"unit_303": 20, "round": 5, "ships": 0, "next_action": "loot"},
            {"unit_303": 10},
        ])
        seen_infos = []

        async def _capture_round(title, fields, **kwargs):
            seen_infos.append(kwargs.get("info", ""))
            return next(forms)

        session = MagicMock()
        barb_info = {"level": 3, "ships": 2, "troops": [("Barbarian", 15)]}
        with (
            patch.object(mod, "get_units", new_callable=AsyncMock, return_value=units),
            patch.object(mod, "getTotalShips", new_callable=AsyncMock, return_value=10),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=_capture_round),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            plan = await mod.plan_attack(
                session,
                {"id": "111", "name": "Alpha"},
                barb_info,
                island=dict(ISLAND, name="BarbIsle"),
            )

        self.assertEqual(len(plan), 3)
        self.assertEqual([r["round"] for r in plan], [1, 5, 6])
        self.assertEqual([r["loot"] for r in plan], [False, False, True])

        # Persistent breadcrumb carries island, origin, barbarian level, and planned rounds across every stage
        self.assertIn("BarbIsle", seen_infos[0])
        self.assertIn("Origin: Alpha", seen_infos[0])
        self.assertIn("Barbarians: Lv.3", seen_infos[0])
        self.assertIn("Planned rounds (1):", seen_infos[1])
        self.assertIn("Planned rounds (2):", seen_infos[2])

        # Must pass check_plan without raising "the loot round must be the last one of the plan"
        checked = check_plan(plan, units, 10)
        self.assertEqual([r["loot"] for r in checked], [False, False, True])
        self.assertEqual(checked[1]["round"], 5)


class TestAttackBarbariansConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_returns_none(self):
        from ikabot.function import attackBarbarians as mod

        island = dict(ISLAND, name="Isle", tradegood="1", barbarians={"level": 3, "destroyed": 0, "underAttack": 0, "city": "Barb"})
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")

        # Cancel at Stage 1 (island + city form)
        with (
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.attackBarbarians(session, None, None, []))

        # Cancel inside plan_attack form
        stage_forms = iter([{"island": "4415", "city": "111"}, None])
        with (
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "get_barbarians_lv", new_callable=AsyncMock, return_value={"level": 3, "troops": [("Barbarian", 10)], "ships": 1}),
            patch.object(mod, "getCity", return_value={"id": "111", "name": "Alpha"}),
            patch.object(mod, "get_units", new_callable=AsyncMock, return_value=UNITS),
            patch.object(mod, "getTotalShips", new_callable=AsyncMock, return_value=10),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=lambda *a, **k: next(stage_forms)),
        ):
            self.assertIsNone(await mod.attackBarbarians(session, None, None, []))

        # Cancel at final confirmation
        stage_forms2 = iter([
            {"island": "4415", "city": "111"},
            {"unit_303": 20, "unit_307": 0, "unit_305": 0, "ships": 2, "next_action": "finish"},
        ])
        with (
            patch.object(mod, "_load_islands", new_callable=AsyncMock, return_value=[island]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "get_barbarians_lv", new_callable=AsyncMock, return_value={"level": 3, "troops": [("Barbarian", 10)], "ships": 1}),
            patch.object(mod, "getCity", return_value={"id": "111", "name": "Alpha"}),
            patch.object(mod, "get_units", new_callable=AsyncMock, return_value=UNITS),
            patch.object(mod, "getTotalShips", new_callable=AsyncMock, return_value=10),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=lambda *a, **k: next(stage_forms2)),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.attackBarbarians(session, None, None, []))

    async def test_valid_config_round_trip_through_prepare(self):
        from ikabot.function import attackBarbarians as mod

        island = dict(ISLAND, name="BarbIsle", tradegood="1", barbarians={"level": 3, "destroyed": 0, "underAttack": 0, "city": "Barbarian Village"})
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        forms = iter([
            {"island": "4415", "city": "111"},
            {"unit_303": 25, "unit_307": 2, "unit_305": 0, "ships": 3, "next_action": "loot"},
            {"unit_303": 10, "unit_307": 0, "unit_305": 0},
        ])
        captured_forms = []

        async def _capture_forms(title, fields, **kwargs):
            captured_forms.append((title, list(fields), kwargs))
            return next(forms)

        with (
            patch.object(mod, "getIslandsIds", new_callable=AsyncMock, return_value=["4415", "4416"]),
            patch.object(mod, "getIsland", side_effect=[island, dict(island, id="4416", name="Other")]),
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "getShipCapacity", new_callable=AsyncMock, return_value=(500, 1000)),
            patch.object(mod, "get_barbarians_lv", new_callable=AsyncMock, return_value={"level": 3, "troops": [("Barbarian", 10)], "ships": 3}),
            patch.object(mod, "getCity", return_value={"id": "111", "name": "Alpha"}),
            patch.object(mod, "get_units", new_callable=AsyncMock, return_value=UNITS),
            patch.object(mod, "getTotalShips", new_callable=AsyncMock, return_value=10),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=_capture_forms),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True) as mock_confirm,
            patch.object(mod, "tui_message", new_callable=AsyncMock),
            patch.object(mod, "getCityById", new_callable=AsyncMock, return_value={"id": "111"}),
            patch.object(mod, "get_island", new_callable=AsyncMock, return_value=island),
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
        ):
            cfg = await mod.attackBarbarians(session, None, None, [])
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg["island_id"], "4415")
            self.assertEqual(cfg["city_id"], "111")
            clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
            prepared = await prepare_attackBarbarians(session, **clean_cfg)
            self.assertEqual(prepared["island_id"], "4415")
            self.assertEqual(prepared["city_id"], "111")
            self.assertEqual(len(prepared["plan"]), 2)
            self.assertEqual(prepared["plan"][0]["units"], {"303": 25, "307": 2})
            self.assertEqual(prepared["plan"][0]["ships"], 3)
            self.assertTrue(prepared["plan"][1]["loot"])

            # Verify Stage 1 live info_fn & persistent breadcrumbs in round forms & confirmation
            s1_info_fn = captured_forms[0][2]["info_fn"]
            self.assertIn("BarbIsle", s1_info_fn({"island": "4415", "city": "111"}))
            self.assertIn("Origin: Alpha", captured_forms[1][2]["info"])
            self.assertIn("Planned rounds (1):", captured_forms[2][2]["info"])
            self.assertIn("Barbarians: Lv.3", mock_confirm.await_args.kwargs["info"])


if __name__ == "__main__":
    unittest.main()

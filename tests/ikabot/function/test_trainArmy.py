import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.trainArmy import do_trainArmy, planTrainings, prepare_trainArmy

OWN = (["111", "222", "333"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}, "333": {"name": "Gamma"}})
UNITS = [
    {"identifier": "phalanx", "unit_type_id": 303, "local_name": "Hoplite", "costs": {"citizens": 1, "wood": 30, "sulfur": 22}},
    {"identifier": "archer", "unit_type_id": 313, "local_name": "Archer", "costs": {"citizens": 1, "wood": 30, "sulfur": 25}},
]


def city(city_id, has_building=True):
    if not has_building:
        raise ValueError("{} has no barracks".format(OWN[1][city_id]["name"]))
    return {"id": city_id, "name": OWN[1][city_id]["name"], "pos": "4"}


@patch("ikabot.function.trainArmy.building_units", new_callable=AsyncMock, return_value=UNITS)
@patch("ikabot.function.trainArmy.city_with_building", new_callable=AsyncMock, side_effect=lambda session, city_id, troops: city(city_id, city_id != "333"))
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepareTrainArmy(unittest.IsolatedAsyncioTestCase):
    async def test_units_by_identifier_id_or_name(self, *_):
        config = await prepare_trainArmy(MagicMock(), city_id=111, type="Troops",
                                         rounds=[{"phalanx": 10, "313": "5"}, {"hoplite": 3, "archer": 0}], repeat="2", replicate_to=[222, 111, "222"])
        self.assertEqual(config, {"city_id": "111", "type": "troops", "rounds": [{"phalanx": 10, "archer": 5}, {"phalanx": 3}],
                                  "repeat": 2, "replicate_to": ["222"]})
        self.assertIsNone((await prepare_trainArmy(MagicMock(), city_id=111, type="troops", rounds=[{"phalanx": 1}]))["replicate_to"])

    async def test_rejects_what_cannot_be_trained(self, *_):
        base = dict(city_id=111, type="troops", rounds=[{"phalanx": 10}])
        bad = [
            (dict(base, type="army"), 'type must be "troops" \\(barracks\\) or "ships" \\(shipyard\\)'),
            (dict(base, city_id=999), "city_id 999 is not one of your cities"),
            (dict(base, city_id=333), "Gamma has no barracks"),
            (dict(base, rounds=[]), "rounds must be a list like"),
            (dict(base, rounds=[{"catapult": 2}]), "rounds\\[0\\] 'catapult' is not trained there. Units: phalanx = Hoplite \\(303\\), archer = Archer \\(313\\)"),
            (dict(base, rounds=[{"phalanx": 2}, {"phalanx": 0}]), "rounds\\[1\\] trains nothing"),
            (dict(base, rounds=[{"phalanx": -1}]), "must be at least 0"),
            (dict(base, repeat=-1), "repeat must be at least 0"),
            (dict(base, replicate_to=[333]), "Gamma has no barracks"),
            (dict(base, replicate_to=222), "replicate_to must be a list"),
        ]
        for config, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_trainArmy(MagicMock(), **config)

    async def test_a_config_saved_by_an_older_menu(self, *_):
        saved = {"city": {"id": "111", "name": "Alpha", "pos": "4", "position": []}, "trainTroops": True,
                 "tranings": [[dict(UNITS[0], cantidad=10), dict(UNITS[1], cantidad=0)], [dict(UNITS[0], cantidad=0), dict(UNITS[1], cantidad=0)]],
                 "replicate": "y", "countRepeat": 1, "cityTrainings": ["111", "222"], "units": [dict(UNITS[0], cantidad=10)]}
        config = await prepare_trainArmy(MagicMock(), **json.loads(json.dumps(saved)))
        self.assertEqual(config, {"city_id": "111", "type": "troops", "rounds": [{"phalanx": 10}], "repeat": 1, "replicate_to": ["222"]})


@patch("ikabot.function.trainArmy.sendToBot", new_callable=AsyncMock)
@patch("ikabot.function.trainArmy.setInfoSignal")
@patch("ikabot.function.trainArmy.building_units", new_callable=AsyncMock, return_value=UNITS)
@patch("ikabot.function.trainArmy.city_with_building", new_callable=AsyncMock, side_effect=lambda session, city_id, troops: city(city_id))
class TestTrainTask(unittest.IsolatedAsyncioTestCase):
    async def run_task(self, **config):
        trained = []

        async def plan(session, city_now, trainings, troops):
            trained.append((city_now["id"], [{u["identifier"]: u["cantidad"] for u in training} for training in trainings]))
            return True

        with patch("ikabot.function.trainArmy.planTrainings", new_callable=AsyncMock, side_effect=plan):
            await do_trainArmy.__wrapped__(MagicMock(), **config)
        return trained

    async def test_repeats_every_round_in_every_city(self, *_):
        # it used to ignore repeat without replicate_to, and to train only the last round, and
        # not in city_id, with it
        rounds = [{"phalanx": 10}, {"archer": 5}]
        trained = await self.run_task(city_id="111", type="troops", rounds=rounds, repeat=1, replicate_to=["222"])
        self.assertEqual(trained, [("111", rounds), ("222", rounds), ("111", rounds), ("222", rounds)])

    async def test_once_in_one_city(self, *_):
        self.assertEqual(await self.run_task(city_id="111", type="troops", rounds=[{"phalanx": 10}]), [("111", [{"phalanx": 10}])])


class TestPlanTrainings(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.trainArmy.sendToBot", new_callable=AsyncMock)
    @patch("ikabot.function.trainArmy.train", new_callable=AsyncMock)
    @patch("ikabot.function.trainArmy.waitForTraining", new_callable=AsyncMock)
    @patch("ikabot.function.trainArmy.getCity", side_effect=[
        {"id": "111", "name": "Alpha", "availableResources": [300, 0, 0, 0, 220], "freeCitizens": 100},
        # after the first training: what the 10 hoplites did not use
        {"id": "111", "name": "Alpha", "availableResources": [0, 0, 0, 0, 0], "freeCitizens": 90},
    ])
    async def test_trains_what_the_resources_pay_for_and_stops_when_nothing(self, _city, _wait, mock_train, mock_bot):
        trained = []
        mock_train.side_effect = lambda session, city, training, troops: trained.append([u["train"] for u in training])
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        trainings = [[dict(UNITS[0], cantidad=25)]]
        self.assertFalse(await planTrainings(session, {"id": "111", "pos": "4"}, trainings, True))
        # 300 wood and 220 sulfur pay for 10 hoplites; then nothing is left for the other 15
        self.assertEqual(trained, [[10]])
        self.assertIn("Alpha due to lack of resources", mock_bot.call_args.args[1])

    @patch("ikabot.function.trainArmy.sendToBot", new_callable=AsyncMock)
    @patch("ikabot.function.trainArmy.train", new_callable=AsyncMock)
    @patch("ikabot.function.trainArmy.waitForTraining", new_callable=AsyncMock)
    @patch("ikabot.function.trainArmy.getCity", side_effect=[
        {"id": "111", "name": "Alpha", "availableResources": [300, 0, 0, 0, 220], "freeCitizens": 100},
        {"id": "111", "name": "Alpha", "availableResources": [300, 0, 0, 0, 220], "freeCitizens": 100},
        {"id": "111", "name": "Alpha", "availableResources": [300, 0, 0, 0, 220], "freeCitizens": 100},
    ])
    async def test_skips_completed_first_round_and_finishes_second_round(self, _city, _wait, mock_train, mock_bot):
        trained = []
        mock_train.side_effect = lambda session, city, training, troops: trained.append([u["train"] for u in training])
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        # Round 1 fits in 1 pass (10); Round 2 needs 2 passes (10 + 5)
        trainings = [[dict(UNITS[0], cantidad=10)], [dict(UNITS[0], cantidad=15)]]
        self.assertTrue(await planTrainings(session, {"id": "111", "pos": "4"}, trainings, True))
        self.assertEqual(trained, [[10], [10], [5]])
        mock_bot.assert_not_called()


class TestTrainArmyConfiguratorRoundTrip(unittest.IsolatedAsyncioTestCase):
    def _sample_city_and_building(self):
        main_city = {
            "id": "111",
            "name": "Alpha",
            "position": [{"building": "barracks", "position": 0}],
            "availableResources": [10000, 0, 0, 0, 10000],
            "freeCitizens": 500,
        }
        building_info = [
            None,
            None,
            [
                None,
                {
                    "js_barracksSlider1": {
                        "slider": {"control_data": json.dumps(UNITS[0])}
                    }
                },
            ],
        ]
        return main_city, building_info

    async def test_replicate_all_cities_filters_cities_without_barracks_for_prepare(self):
        from ikabot.function import trainArmy as mod

        main_city, building_info = self._sample_city_and_building()
        captured_forms = []

        async def _stage_forms(title, fields, **kwargs):
            captured_forms.append((title, list(fields), kwargs))
            if len(captured_forms) == 1:
                return {"city": "111", "unit_type": "troops"}
            return {
                "unit_0": 10,
                "repeat_count": 0,
                "replicate_mode": "all",
                "replicate_cities": [],
            }

        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "getCity", return_value=dict(main_city)),
            patch.object(mod, "getBuildingInfo", new_callable=AsyncMock, return_value=building_info),
            patch.object(mod, "city_with_building", new_callable=AsyncMock, side_effect=lambda s, cid, t: city(cid, cid != "333")),
            patch.object(mod, "building_units", new_callable=AsyncMock, return_value=UNITS),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=_stage_forms),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
        ):
            cfg = await mod.trainArmy(session, None, None, [])
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg["replicate_to"], ["222"])
            clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
            prepared = await prepare_trainArmy(session, **clean_cfg)
            self.assertEqual(prepared["replicate_to"], ["222"])

        # Verify Stage 1 & Stage 2 dynamic form fields + breadcrumb
        s1_keys = [f.key for f in captured_forms[0][1]]
        self.assertEqual(s1_keys, ["city", "unit_type"])
        s2_fields = {f.key: f for f in captured_forms[1][1]}
        self.assertEqual(captured_forms[1][2]["info"], "City: Alpha | Building: Barracks")
        self.assertEqual(s2_fields["repeat_count"].section, "Schedule & Replication")
        self.assertEqual(s2_fields["replicate_cities"].kind, "multi_select")
        self.assertEqual(s2_fields["replicate_cities"].indent, 2)
        self.assertFalse(s2_fields["replicate_cities"].visible_when({"replicate_mode": "none"}))
        self.assertTrue(s2_fields["replicate_cities"].visible_when({"replicate_mode": "specific"}))
        # Live cost info_fn works
        self.assertIn("Selected: 10", captured_forms[1][2]["info_fn"]({"unit_0": 10}))

    async def test_cancel_returns_none(self):
        from ikabot.function import trainArmy as mod

        main_city, building_info = self._sample_city_and_building()
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")

        # Cancel at Stage 1
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.trainArmy(session, None, None, []))

        # Cancel at Stage 2
        stage_res = iter([{"city": "111", "unit_type": "troops"}, None])
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "getCity", return_value=dict(main_city)),
            patch.object(mod, "getBuildingInfo", new_callable=AsyncMock, return_value=building_info),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=lambda *a, **k: next(stage_res)),
        ):
            self.assertIsNone(await mod.trainArmy(session, None, None, []))

        # Cancel at confirmation (None cancels)
        stage_res2 = iter([
            {"city": "111", "unit_type": "troops"},
            {"unit_0": 5, "repeat_count": 0, "replicate_mode": "none", "replicate_cities": []},
        ])
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "getCity", return_value=dict(main_city)),
            patch.object(mod, "getBuildingInfo", new_callable=AsyncMock, return_value=building_info),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=lambda *a, **k: next(stage_res2)),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.trainArmy(session, None, None, []))

    async def test_repeat_and_multi_select_cities_round_trip(self):
        from ikabot.function import trainArmy as mod

        main_city, building_info = self._sample_city_and_building()
        stage_res = iter([
            {"city": "111", "unit_type": "troops"},
            {
                "unit_0": 15,
                "repeat_count": 2,
                "replicate_mode": "specific",
                "replicate_cities": ["222", "333"],
            },
        ])
        session = MagicMock()
        session.get = AsyncMock(return_value="<html></html>")
        with (
            patch.object(mod, "getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
            patch.object(mod, "getCity", return_value=dict(main_city)),
            patch.object(mod, "getBuildingInfo", new_callable=AsyncMock, return_value=building_info),
            patch.object(mod, "city_with_building", new_callable=AsyncMock, side_effect=lambda s, cid, t: city(cid, cid != "333")),
            patch.object(mod, "building_units", new_callable=AsyncMock, return_value=UNITS),
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=lambda *a, **k: next(stage_res)),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
            patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN),
        ):
            cfg = await mod.trainArmy(session, None, None, [])
            self.assertIsNotNone(cfg)
            clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
            prepared = await prepare_trainArmy(session, **clean_cfg)
            self.assertEqual(prepared, {
                "city_id": "111",
                "type": "troops",
                "rounds": [{"phalanx": 15}],
                "repeat": 2,
                "replicate_to": ["222"],
            })


if __name__ == "__main__":
    unittest.main()

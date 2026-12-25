import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.modifyProduction import (
    prepare_modifyAcademyWorkers, prepare_modifyProduction, prepare_modifyTempleWorkers, workers_for,
)

OWN = (["111", "222", "333"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}, "333": {"name": "Gamma"}})


def city(city_id):
    buildings = {"111": ["academy", "temple"], "222": ["academy"], "333": []}[city_id]
    return {"id": city_id, "name": OWN[1][city_id]["name"],
            "position": [{"building": b, "position": i + 3} for i, b in enumerate(buildings)]}


class TestWorkers(unittest.TestCase):
    def test_a_percentage_of_the_normal_maximum(self):
        self.assertEqual(workers_for(500, 100, 100), 500)
        self.assertEqual(workers_for(500, 100, 100, use_overcharge=True), 600)
        self.assertEqual(workers_for(500, 100, 50), 250)
        self.assertEqual(workers_for(333, 100, 10), 33)
        self.assertEqual(workers_for(500, 100, 0), 0)


@patch("ikabot.function.modifyProduction.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: city(city_id))
@patch("ikabot.function.modifyProduction.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepare(unittest.IsolatedAsyncioTestCase):
    async def test_production(self, *_):
        self.assertEqual(await prepare_modifyProduction(MagicMock()),
                         {"cities_ids": None, "resources": "both", "percentage": 100, "overcharge": False})
        self.assertEqual(await prepare_modifyProduction(MagicMock(), cities_ids=[222, "111", 222], resources="Wood", percentage="60"),
                         {"cities_ids": ["222", "111"], "resources": "wood", "percentage": 60, "overcharge": False})
        bad = [
            (dict(resources="gold"), 'resources must be "wood", "tradegood" or "both"'),
            (dict(percentage=101), "percentage must be at most 100"),
            (dict(percentage=50, overcharge=True), "overcharge needs percentage 100"),
            (dict(cities_ids=[]), "cities_ids must be a non-empty list"),
            (dict(cities_ids=[999]), "999 is not one of your cities"),
        ]
        for config, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_modifyProduction(MagicMock(), **config)

    async def test_academy_and_temple_need_the_building(self, *_):
        self.assertEqual(await prepare_modifyAcademyWorkers(MagicMock(), percentage=80), {"cities_ids": None, "percentage": 80})
        self.assertEqual(await prepare_modifyTempleWorkers(MagicMock(), cities_ids=[111]), {"cities_ids": ["111"], "percentage": 100})
        with self.assertRaisesRegex(ValueError, "Beta \\(222\\) has no temple"):
            await prepare_modifyTempleWorkers(MagicMock(), cities_ids=[111, 222])
        with self.assertRaisesRegex(ValueError, "Gamma \\(333\\) has no academy"):
            await prepare_modifyAcademyWorkers(MagicMock(), cities_ids=[333])
        with patch("ikabot.function.modifyProduction.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: city("333")):
            with self.assertRaisesRegex(ValueError, "none of your cities has an academy"):
                await prepare_modifyAcademyWorkers(MagicMock())


@patch("ikabot.function.modifyProduction.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: city(city_id))
@patch("ikabot.function.modifyProduction.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestConfiguratorBuildingFilterRoundTrip(unittest.IsolatedAsyncioTestCase):
    async def test_academy_configurator_filters_subset_lacking_academy(self, *_):
        from ikabot.function import modifyProduction as mod

        session = MagicMock()
        # User selects subset ["111", "333"] (333 has no academy)
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111", "333"], {})),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=75),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await mod.modifyAcademyWorkers(session, None, None, [])
        self.assertEqual(cfg["cities_ids"], ["111"])
        self.assertIs(cfg["show_results"], True)
        self.assertTrue(mod.modifyAcademyWorkers._blocking)
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_modifyAcademyWorkers(session, **clean_cfg)
        self.assertEqual(prepared, {"cities_ids": ["111"], "percentage": 75})

    async def test_temple_configurator_filters_subset_lacking_temple(self, *_):
        from ikabot.function import modifyProduction as mod

        session = MagicMock()
        # User selects subset ["111", "222"] (222 has no temple)
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111", "222"], {})),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=50),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await mod.modifyTempleWorkers(session, None, None, [])
        self.assertEqual(cfg["cities_ids"], ["111"])
        self.assertIs(cfg["show_results"], True)
        self.assertTrue(mod.modifyTempleWorkers._blocking)
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_modifyTempleWorkers(session, **clean_cfg)
        self.assertEqual(prepared, {"cities_ids": ["111"], "percentage": 50})

    async def test_temple_configurator_returns_none_when_no_selected_city_has_temple(self, *_):
        from ikabot.function import modifyProduction as mod

        session = MagicMock()
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["222", "333"], {})),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=50),
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await mod.modifyTempleWorkers(session, None, None, [])
        self.assertIsNone(cfg)
        mock_msg.assert_awaited_once()

    async def test_modify_production_configurator_round_trip_and_overcharge(self, *_):
        from ikabot.function import modifyProduction as mod

        session = MagicMock()
        self.assertTrue(mod.modifyProduction._blocking)

        # 100% with overcharge=True on subset
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111", "222"], {})),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="wood"),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=100),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
        ):
            cfg = await mod.modifyProduction(session, None, None, [])
        self.assertEqual(
            {k: v for k, v in cfg.items() if k != "session"},
            {"cities_ids": ["111", "222"], "resources": "wood", "percentage": 100, "overcharge": True, "show_results": True},
        )
        prepared = await prepare_modifyProduction(session, **{k: v for k, v in cfg.items() if k != "session"})
        self.assertEqual(prepared, {"cities_ids": ["111", "222"], "resources": "wood", "percentage": 100, "overcharge": True})

        # <100% skips overcharge prompt and sets overcharge=False (all cities -> cities_ids=None)
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111", "222", "333"], {})),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="both"),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=60),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock) as mock_confirm,
        ):
            cfg2 = await mod.modifyProduction(session, None, None, [])
        mock_confirm.assert_not_awaited()
        prepared2 = await prepare_modifyProduction(session, **{k: v for k, v in cfg2.items() if k != "session"})
        self.assertEqual(prepared2, {"cities_ids": None, "resources": "both", "percentage": 60, "overcharge": False})

    async def test_all_three_configurators_cancel_cleanly(self, *_):
        from ikabot.function import modifyProduction as mod

        session = MagicMock()

        # modifyProduction cancel points
        with patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await mod.modifyProduction(session, None, None, []))
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111"], {})),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.modifyProduction(session, None, None, []))
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111"], {})),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="both"),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.modifyProduction(session, None, None, []))
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111"], {})),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="both"),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=100),
            patch.object(mod, "tui_confirm", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.modifyProduction(session, None, None, []))

        # modifyAcademyWorkers cancel points
        with patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await mod.modifyAcademyWorkers(session, None, None, []))
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111"], {})),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.modifyAcademyWorkers(session, None, None, []))

        # modifyTempleWorkers cancel points
        with patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await mod.modifyTempleWorkers(session, None, None, []))
        with (
            patch.object(mod, "ignoreCities", new_callable=AsyncMock, return_value=(["111"], {})),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.modifyTempleWorkers(session, None, None, []))


if __name__ == "__main__":
    unittest.main()

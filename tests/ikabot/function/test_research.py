import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.research import do_it, prepare_research

OWN_CITIES = (["111", "222", "333"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}, "333": {"name": "Gamma"}})


def game_city(city_id, academy=True, crystal=900000):
    names = {"111": "Alpha", "222": "Beta", "333": "Gamma"}
    position = [{"building": "townHall", "position": 0}]
    if academy:
        position.append({"building": "academy", "position": 7})
    return {"id": city_id, "name": names[city_id], "position": position, "availableResources": [0, 0, 0, crystal, 0]}


ACADEMIES = [{"cityID": "111", "cityName": "Alpha", "pos": 7}, {"cityID": "222", "cityName": "Beta", "pos": 7}]


@patch("ikabot.function.research.find_academy_cities", new_callable=AsyncMock, return_value=ACADEMIES)
@patch("ikabot.function.research.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: game_city(city_id, academy=city_id != "333"))
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestPrepareResearch(unittest.IsolatedAsyncioTestCase):
    async def test_without_a_config_uses_every_academy(self, *_mocks):
        self.assertEqual(await prepare_research(MagicMock()), {"cities_ids": ["111", "222"], "qty": None})

    async def test_a_number_of_experiments_in_one_city(self, *_mocks):
        self.assertEqual(await prepare_research(MagicMock(), cities_ids=[111], qty="3"), {"cities_ids": ["111"], "qty": 3})

    async def test_turns_a_config_saved_by_an_older_menu_into_ids(self, *_mocks):
        old_single = {
            "mode": "experiment",
            "experiments": {"cityID": 111, "cityName": "Alpha", "pos": 7, "qty": 2},
            "automatic": False,
            "info": "Process: Experiments",
        }
        self.assertEqual(await prepare_research(MagicMock(), **old_single), {"cities_ids": ["111"], "qty": 2})
        old_multi = {"mode": "experiment_multi", "cities": ACADEMIES, "info": "Process: Experiments (automatic)"}
        self.assertEqual(await prepare_research(MagicMock(), **old_multi), {"cities_ids": ["111", "222"], "qty": None})

    async def test_rejects_bad_values(self, *_mocks):
        with self.assertRaisesRegex(ValueError, "cities_ids 333 \\(Gamma\\) has no academy"):
            await prepare_research(MagicMock(), cities_ids=["111", "333"])
        with self.assertRaisesRegex(ValueError, "qty works on one city, got 2"):
            await prepare_research(MagicMock(), cities_ids=["111", "222"], qty=1)
        with self.assertRaisesRegex(ValueError, "qty needs the city"):
            await prepare_research(MagicMock(), qty=1)
        with self.assertRaisesRegex(ValueError, "qty must be at least 1"):
            await prepare_research(MagicMock(), cities_ids=["111"], qty=0)
        with self.assertRaisesRegex(ValueError, "cities_ids 999 is not one of your cities"):
            await prepare_research(MagicMock(), cities_ids=["999"])

    async def test_a_number_of_experiments_needs_the_crystal_for_one(self, _mock_ids, mock_city, _mock_academies):
        mock_city.side_effect = lambda session, city_id: game_city(city_id, crystal=250000)
        with self.assertRaisesRegex(ValueError, "not enough crystal in Alpha for an experiment: 250.000 of 300.000"):
            await prepare_research(MagicMock(), cities_ids=["111"], qty=1)
        # the automatic mode waits for the crystal instead
        self.assertEqual((await prepare_research(MagicMock(), cities_ids=["111"]))["qty"], None)

    async def test_none_of_the_cities_has_an_academy(self, _mock_ids, _mock_city, mock_academies):
        mock_academies.return_value = []
        with self.assertRaisesRegex(ValueError, "none of your cities has an academy"):
            await prepare_research(MagicMock())


@patch("ikabot.function.research.setInfoSignal")
@patch("ikabot.function.research.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: game_city(city_id))
class TestResearchTask(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.research.experiment", new_callable=AsyncMock)
    async def test_finds_the_academy_for_a_number_of_experiments(self, mock_experiment, *_mocks):
        await do_it.__wrapped__(MagicMock(), cities_ids=["222"], qty=2)
        self.assertEqual(mock_experiment.call_args.args[1], {"cityID": "222", "cityName": "Beta", "pos": 7, "qty": 2})
        self.assertIs(mock_experiment.call_args.args[2], False)

    @patch("ikabot.function.research.experiment_multi", new_callable=AsyncMock)
    async def test_finds_the_academies_for_the_automatic_mode(self, mock_multi, *_mocks):
        await do_it.__wrapped__(MagicMock(), cities_ids=["111", "222"])
        self.assertEqual(mock_multi.call_args.args[1], ACADEMIES)


class TestResearchConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_at_main_menu_returns_none(self):
        from ikabot.function import research as mod

        session = MagicMock()
        with patch.object(mod, "tui_select", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await mod.research(session, None, None, []))

    async def test_study_mode_and_cancel_back(self):
        from ikabot.function import research as mod

        session = MagicMock()
        studies = {
            "js_researchAdvisorChangeResearchTypeTxt0": "Seafaring",
            "js_researchAdvisorProgressTxt0": "100%",
            "js_researchAdvisorNextResearchName0": "Cartography",
        }
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, side_effect=["study", 0, None]),
            patch.object(mod, "get_studies", new_callable=AsyncMock, return_value=studies),
            patch.object(mod, "study", new_callable=AsyncMock) as mock_study,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await mod.research(session, None, None, [])
        self.assertIsNone(res)
        mock_study.assert_awaited_once_with(session, studies, 0)
        mock_msg.assert_awaited_once()

    @patch("ikabot.function.research.find_academy_cities", new_callable=AsyncMock, return_value=ACADEMIES)
    @patch("ikabot.function.research.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: game_city(city_id))
    @patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
    async def test_single_experiment_round_trip_and_cancel(self, *_mocks):
        from ikabot.function import research as mod

        session = MagicMock()
        # Cancel city picker -> steps back to main menu -> None exits
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, side_effect=["experiment", None]),
            patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.research(session, None, None, []))

        # Valid single-city experiment
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="experiment"),
            patch.object(mod, "chooseCity", new_callable=AsyncMock, return_value=game_city("111", crystal=900000)),
            patch.object(mod, "tui_input", new_callable=AsyncMock, return_value=2),
            patch.object(mod, "sendToBot", new_callable=AsyncMock),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await mod.research(session, None, None, [])

        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        self.assertEqual(clean_cfg, {"cities_ids": ["111"], "qty": 2})
        self.assertEqual(await prepare_research(session, **clean_cfg), clean_cfg)

    @patch("ikabot.function.research.find_academy_cities", new_callable=AsyncMock, return_value=ACADEMIES)
    @patch("ikabot.function.research.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: game_city(city_id))
    @patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
    async def test_auto_multi_city_round_trip_and_cancel(self, *_mocks):
        from ikabot.function import research as mod

        session = MagicMock()
        # Cancel multi-select -> steps back -> None exits
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, side_effect=["auto", None]),
            patch.object(mod, "tui_multi_select", new_callable=AsyncMock, return_value=None),
        ):
            self.assertIsNone(await mod.research(session, None, None, []))

        # Valid multi-city auto selection
        with (
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value="auto"),
            patch.object(mod, "tui_multi_select", new_callable=AsyncMock, return_value=ACADEMIES),
            patch.object(mod, "sendToBot", new_callable=AsyncMock),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await mod.research(session, None, None, [])

        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        self.assertEqual(clean_cfg, {"cities_ids": ["111", "222"], "qty": None})
        self.assertEqual(await prepare_research(session, **clean_cfg), clean_cfg)


if __name__ == "__main__":
    unittest.main()

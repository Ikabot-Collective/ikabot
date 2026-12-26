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


@patch("ikabot.function.research.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestResearchConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_at_dynamic_form_returns_none(self, _mock_ids):
        from ikabot.function import research as mod

        session = MagicMock()
        captured = {}

        async def fake_form(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            captured["kwargs"] = kwargs
            return None

        with patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=fake_form):
            self.assertIsNone(await mod.research(session, None, None, []))

        fields = captured["fields"]
        self.assertTrue(fields["city"].visible_when({"mode": "experiment"}))
        self.assertFalse(fields["city"].visible_when({"mode": "study"}))
        self.assertFalse(fields["city"].visible_when({"mode": "auto"}))
        self.assertEqual(fields["city"].indent, 2)
        self.assertTrue(fields["experiments"].visible_when({"mode": "experiment"}))
        self.assertEqual(fields["experiments"].min_val, 1)
        self.assertEqual(fields["experiments"].indent, 2)
        self.assertEqual(fields["cities"].kind, "multi_select")
        self.assertTrue(fields["cities"].require_one)
        self.assertEqual(fields["cities"].indent, 2)
        self.assertTrue(fields["cities"].visible_when({"mode": "auto"}))
        self.assertFalse(fields["cities"].visible_when({"mode": "experiment"}))
        info_fn = captured["kwargs"]["info_fn"]
        self.assertIn("Study Research", info_fn({"mode": "study"}))
        self.assertIn("Single-City", info_fn({"mode": "experiment", "city": "111", "experiments": 2}))
        self.assertIn("Multi-City", info_fn({"mode": "auto", "cities": ["111", "222"]}))

    async def test_study_mode_fetches_studies_and_shows_breadcrumb(self, _mock_ids):
        from ikabot.function import research as mod

        session = MagicMock()
        studies = {
            "js_researchAdvisorChangeResearchTypeTxt0": "Seafaring",
            "js_researchAdvisorProgressTxt0": "100%",
            "js_researchAdvisorNextResearchName0": "Cartography",
        }
        with (
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=[{"mode": "study"}, None]),
            patch.object(mod, "tui_select", new_callable=AsyncMock, return_value=0) as mock_sel,
            patch.object(mod, "get_studies", new_callable=AsyncMock, return_value=studies) as mock_get,
            patch.object(mod, "study", new_callable=AsyncMock) as mock_study,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = await mod.research(session, None, None, [])
        self.assertIsNone(res)
        mock_get.assert_awaited_once()
        mock_sel.assert_awaited_once()
        self.assertEqual(mock_sel.call_args.kwargs.get("info"), "Mode: Study Research")
        mock_study.assert_awaited_once_with(session, studies, 0)
        mock_msg.assert_awaited_once()

    @patch("ikabot.function.research.find_academy_cities", new_callable=AsyncMock, return_value=ACADEMIES)
    @patch("ikabot.function.research.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: game_city(city_id, academy=city_id != "333", crystal=900000))
    @patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
    async def test_single_experiment_round_trip_and_validation(self, *_mocks):
        from ikabot.function import research as mod

        session = MagicMock()
        # Valid single-city experiment in ONE form without fetching studies
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"mode": "experiment", "city": "111", "experiments": 2},
            ) as mock_form,
            patch.object(mod, "get_studies", new_callable=AsyncMock) as mock_studies,
            patch.object(mod, "sendToBot", new_callable=AsyncMock),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await mod.research(session, None, None, [])

        mock_form.assert_awaited_once()
        mock_studies.assert_not_awaited()
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        self.assertEqual(clean_cfg, {"cities_ids": ["111"], "qty": 2})
        self.assertEqual(await prepare_research(session, **clean_cfg), clean_cfg)

        # City without academy warns and returns to form (where user cancels)
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                side_effect=[{"mode": "experiment", "city": "333", "experiments": 1}, None],
            ),
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_warn,
        ):
            self.assertIsNone(await mod.research(session, None, None, []))
        mock_warn.assert_awaited_once()

        # Requesting more experiments than crystal supports warns and returns to form
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                side_effect=[{"mode": "experiment", "city": "111", "experiments": 5}, None],
            ),
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_warn2,
        ):
            self.assertIsNone(await mod.research(session, None, None, []))
        mock_warn2.assert_awaited_once()

    @patch("ikabot.function.research.find_academy_cities", new_callable=AsyncMock, return_value=ACADEMIES)
    @patch("ikabot.function.research.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: game_city(city_id, academy=city_id != "333"))
    @patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
    async def test_auto_multi_city_round_trip_and_academy_filter(self, *_mocks):
        from ikabot.function import research as mod

        session = MagicMock()
        # Selecting ["111", "222", "333"] filters out 333 (no academy) and round-trips cleanly
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"mode": "auto", "cities": ["111", "222", "333"]},
            ) as mock_form,
            patch.object(mod, "sendToBot", new_callable=AsyncMock),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg = await mod.research(session, None, None, [])

        mock_form.assert_awaited_once()
        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        self.assertEqual(clean_cfg, {"cities_ids": ["111", "222"], "qty": None})
        self.assertEqual(await prepare_research(session, **clean_cfg), clean_cfg)

        # Interactive TTY dynamic form switching study -> experiment -> auto and submitting
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        from ikabot.helpers.tui import tui_form as real_tui_form

        with create_pipe_input() as pipe:
            # Default mode="study". Space -> "experiment", Space -> "auto", Ctrl+S -> submit (all cities pre-selected)
            pipe.send_text("  \x13")

            async def tty_form(*args, **kwargs):
                return await real_tui_form(*args, input=pipe, output=DummyOutput(), **kwargs)

            with (
                patch.object(mod, "tui_form", side_effect=tty_form),
                patch.object(mod, "sendToBot", new_callable=AsyncMock),
                patch.object(mod, "tui_message", new_callable=AsyncMock),
            ):
                cfg_tty = await mod.research(session, None, None, [])

        self.assertEqual(
            {k: v for k, v in cfg_tty.items() if k != "session"},
            {"cities_ids": ["111", "222"], "qty": None},
        )


if __name__ == "__main__":
    unittest.main()

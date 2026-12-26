import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.distributeResources import (
    distributeResources,
    do_it,
    plan_routes,
    prepare_distributeResources,
)

# Alpha and Gamma produce wine, Beta crystal
OWN = (["111", "222", "333"], {"111": {"name": "Alpha", "tradegood": 1}, "222": {"name": "Beta", "tradegood": 3},
                               "333": {"name": "Gamma", "tradegood": 1}})
ROUTES = [({"id": "111", "name": "Alpha"}, {"id": "222", "name": "Beta"}, "77", 0, 500, 0, 0, 0)]


@patch("ikabot.function.distributeResources.plan_routes", new_callable=AsyncMock, return_value=ROUTES)
@patch("ikabot.function.distributeResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepareDistributeResources(unittest.IsolatedAsyncioTestCase):
    async def test_evenly_among_all_the_cities_by_default(self, _ids, _own, mock_plan):
        config = await prepare_distributeResources(MagicMock(), resource="Wine")
        self.assertEqual(config, {"resource": "wine", "mode": "even", "cities_ids": None, "useFreighters": False})
        self.assertEqual(mock_plan.call_args.args[1:], (1, "even", ["111", "222", "333"]))

    async def test_some_cities_from_the_producers(self, _ids, _own, mock_plan):
        config = await prepare_distributeResources(MagicMock(), resource="wine", mode="producers", cities_ids=[111, "222", 111],
                                                   useFreighters="y")
        self.assertEqual(config, {"resource": "wine", "mode": "producers", "cities_ids": ["111", "222"], "useFreighters": True})

    async def test_rejects_bad_values(self, *_mocks):
        bad = [
            ({"resource": "gold"}, "resource must be one of wood, wine, marble, crystal, sulfur, got 'gold'"),
            ({"resource": "wine", "mode": "random"}, 'mode must be "even"'),
            ({"resource": "wood", "mode": "producers"}, 'every city produces wood: use mode "even"'),
            ({"resource": "wine", "cities_ids": [111]}, "cities_ids needs at least 2 cities, got 1"),
            ({"resource": "wine", "cities_ids": "111"}, "cities_ids must be a list"),
            ({"resource": "wine", "cities_ids": [111, 999]}, "cities_ids\\[1\\] 999 is not one of your cities"),
            ({"resource": "marble", "mode": "producers"}, "none of the cities produces marble"),
            ({"resource": "wine", "mode": "producers", "cities_ids": [111, 333]}, "every city produces wine: there is nowhere to send it"),
        ]
        for config, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_distributeResources(MagicMock(), **config)

    async def test_a_config_saved_by_an_older_menu_holds_old_shipments(self, *_mocks):
        with self.assertRaisesRegex(ValueError, 'saved by an older menu .* "resource", "mode" and "cities_ids"'):
            await prepare_distributeResources(MagicMock(), resource=1, routes=ROUTES, useFreighters=False)


@patch("ikabot.function.distributeResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPlanRoutes(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.distributeResources.distribute_unevenly", new_callable=AsyncMock, return_value=ROUTES)
    @patch("ikabot.function.distributeResources.distribute_evenly", new_callable=AsyncMock, return_value=[])
    async def test_uses_the_mode_and_reports_when_there_is_nothing_to_send(self, mock_even, mock_uneven, _ids):
        self.assertEqual(await plan_routes(MagicMock(), 1, "producers", ["111", "222"]), ROUTES)
        with self.assertRaisesRegex(ValueError, "there is nothing to distribute: the cities already have about the same wine"):
            await plan_routes(MagicMock(), 1, "even", ["111", "222"])

    @patch("ikabot.function.distributeResources.getCity")
    async def test_producers_without_anything_to_send(self, mock_city, _ids):
        mock_city.return_value = {"availableResources": [0, 10, 0, 0, 0], "wineConsumptionPerHour": 20,
                                  "freeSpaceForResources": [0, 1000, 0, 0, 0], "islandId": "77"}
        session = MagicMock()
        session.get = AsyncMock(return_value="")
        with self.assertRaisesRegex(ValueError, "the cities that produce wine have none to send"):
            await plan_routes(session, 1, "producers", ["111", "222"])


@patch("ikabot.function.distributeResources.setInfoSignal")
@patch("ikabot.function.distributeResources.sendToBot", new_callable=AsyncMock)
@patch("ikabot.function.distributeResources.executeRoutes", new_callable=AsyncMock)
@patch("ikabot.function.distributeResources.plan_routes", new_callable=AsyncMock, return_value=ROUTES)
@patch("ikabot.function.distributeResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestDistributeResourcesTask(unittest.IsolatedAsyncioTestCase):
    async def test_works_out_the_shipments_when_it_starts(self, _ids, mock_plan, mock_execute, _bot, _info):
        session = MagicMock()
        await do_it.__wrapped__(session, resource="wine", mode="producers", cities_ids=["111", "222"], useFreighters=True)
        self.assertEqual(mock_plan.call_args.args[1:], (1, "producers", ["111", "222"]))
        self.assertEqual(mock_execute.call_args.args[1:], (ROUTES, True))

    async def test_all_the_cities(self, _ids, mock_plan, *_mocks):
        await do_it.__wrapped__(MagicMock(), resource="crystal")
        self.assertEqual(mock_plan.call_args.args[1:], (3, "even", ["111", "222", "333"]))

    async def test_reports_when_there_is_nothing_to_send(self, _ids, mock_plan, mock_execute, mock_bot, _info):
        mock_plan.side_effect = ValueError("there is nothing to distribute")
        session = MagicMock()
        await do_it.__wrapped__(session, resource="wine")
        mock_execute.assert_not_called()
        mock_bot.assert_called_once()

    async def test_a_task_started_by_an_older_menu_sends_its_shipments(self, _ids, mock_plan, mock_execute, *_mocks):
        await do_it.__wrapped__(MagicMock(), resource=1, routes=ROUTES, useFreighters=False)
        mock_plan.assert_not_called()
        self.assertEqual(mock_execute.call_args.args[1:], (ROUTES, False))


@patch("ikabot.function.distributeResources.plan_routes", new_callable=AsyncMock, return_value=ROUTES)
@patch("ikabot.function.distributeResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestDistributeResourcesConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_fewer_than_two_cities_warns_and_returns_none(self, _task_ids, mock_ids, _plan):
        mock_ids.return_value = (["111"], {"111": {"name": "Alpha", "tradegood": 1}})
        with patch("ikabot.function.distributeResources.tui_message", new_callable=AsyncMock) as mock_msg:
            self.assertIsNone(await distributeResources(MagicMock(), None, None, []))
        mock_msg.assert_awaited_once()

    async def test_cancel_at_any_step_returns_none(self, *_mocks):
        session = MagicMock()
        # Cancel on single dynamic form
        with patch("ikabot.function.distributeResources.tui_form", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await distributeResources(session, None, None, []))
        # Cancel on final confirm
        form_vals = {"ship_type": False, "resource": 0, "mode": "even", "ignored_cities": []}
        with patch("ikabot.function.distributeResources.tui_form", new_callable=AsyncMock, return_value=form_vals), \
                patch("ikabot.function.distributeResources.tui_confirm", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await distributeResources(session, None, None, []))

    async def test_nothing_to_distribute_shows_message_and_returns_none(self, _ids, _own, mock_plan):
        mock_plan.side_effect = ValueError("there is nothing to distribute")
        session = MagicMock()
        form_vals = {"ship_type": False, "resource": 1, "mode": "producers", "ignored_cities": ["333"]}
        with patch("ikabot.function.distributeResources.tui_form", new_callable=AsyncMock, return_value=form_vals), \
                patch("ikabot.function.distributeResources.tui_message", new_callable=AsyncMock) as mock_msg:
            cfg = await distributeResources(session, None, None, [])
        self.assertIsNone(cfg)
        mock_msg.assert_awaited_once()

    async def test_single_dynamic_form_schema_and_round_trip(self, *_mocks):
        session = MagicMock()
        form_vals = {"ship_type": True, "resource": 1, "mode": "producers", "ignored_cities": ["333"]}
        with patch("ikabot.function.distributeResources.tui_form", new_callable=AsyncMock, return_value=form_vals) as mock_form, \
                patch("ikabot.function.distributeResources.tui_confirm", new_callable=AsyncMock, return_value=True) as mock_confirm:
            cfg = await distributeResources(session, None, None, [])

        self.assertIsNotNone(cfg)
        self.assertIs(cfg["session"], session)
        mock_form.assert_awaited_once()
        fields = {f.key: f for f in mock_form.await_args.args[1]}
        self.assertEqual(list(fields.keys()), ["ship_type", "resource", "mode", "ignored_cities"])
        self.assertEqual(fields["ignored_cities"].kind, "multi_select")
        self.assertEqual(fields["ignored_cities"].default, [])
        # mode hides when Wood (0) is selected and appears indented for luxury goods
        self.assertFalse(fields["mode"].visible_when({"resource": 0}))
        self.assertTrue(fields["mode"].visible_when({"resource": 1}))
        self.assertEqual(fields["mode"].indent, 2)
        # validator rejects leaving fewer than 2 participating cities
        self.assertIsNotNone(fields["ignored_cities"].validator(["111", "222"]))
        self.assertIsNone(fields["ignored_cities"].validator(["333"]))
        # info_fn formats live summary cleanly
        info_fn = mock_form.await_args.kwargs["info_fn"]
        self.assertIn("2/3 cities", info_fn(form_vals))
        self.assertIn("evenly", info_fn({"ship_type": False, "resource": 0, "mode": "producers", "ignored_cities": []}))
        # confirm preview includes ship type, resource, mode, and planned route
        confirm_body = mock_confirm.await_args.args[1]
        self.assertIn("Freighters", confirm_body)
        self.assertIn("Alpha -> Beta", confirm_body)

        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_distributeResources(session, **clean)
        self.assertEqual(
            prepared,
            {"resource": "wine", "mode": "producers", "cities_ids": ["111", "222"], "useFreighters": True},
        )

    async def test_wood_forces_even_mode_and_round_trips(self, *_mocks):
        session = MagicMock()
        form_vals = {"ship_type": False, "resource": 0, "mode": "producers", "ignored_cities": []}
        with patch("ikabot.function.distributeResources.tui_form", new_callable=AsyncMock, return_value=form_vals), \
                patch("ikabot.function.distributeResources.tui_confirm", new_callable=AsyncMock, return_value=True):
            cfg = await distributeResources(session, None, None, [])
        self.assertEqual(cfg["mode"], "even")
        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_distributeResources(session, **clean)
        self.assertEqual(
            prepared,
            {"resource": "wood", "mode": "even", "cities_ids": ["111", "222", "333"], "useFreighters": False},
        )


if __name__ == "__main__":
    unittest.main()

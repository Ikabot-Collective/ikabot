import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.sendResources import do_it, prepare_sendResources, sendResources

OWN_CITIES = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Nu00e9stor"}})
ISLAND = {
    "id": "4415",
    "x": 50,
    "y": 60,
    "cities": [{"type": "city", "id": 9000, "name": "Foreign"}, {"type": "empty"}],
}


async def game_city(session, city_id):
    return {"id": city_id, "name": {"111": "Alpha", "222": "Néstor"}[city_id], "islandId": "77",
            "availableResources": [10000, 5000, 0, 0, 0]}


def _mock_session():
    session = MagicMock()
    session.get = AsyncMock(return_value="<html></html>")
    return session


@patch("ikabot.function.sendResources.getIsland", return_value=ISLAND)
@patch("ikabot.function.sendResources.getCityById", side_effect=game_city)
@patch("ikabot.function.sendResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestPrepareSendResources(unittest.IsolatedAsyncioTestCase):
    async def test_between_own_cities(self, *_mocks):
        config = await prepare_sendResources(
            _mock_session(),
            routes=[
                {"from": 111, "to": "222", "resources": [5000, 0, 0, 0, 0]},
                {"from": "111", "to": 222, "resources": {"wine": 2000}},
            ],
        )
        self.assertEqual(
            config,
            {
                "routes": [
                    {"from": "111", "to": "222", "resources": [5000, 0, 0, 0, 0]},
                    {"from": "111", "to": "222", "resources": [0, 2000, 0, 0, 0]},
                ],
                "useFreighters": False,
            },
        )

    async def test_to_another_players_city_needs_its_island(self, *_mocks):
        route = {"from": "111", "to": 9000, "resources": [1000, 0, 0, 0, 0]}
        with self.assertRaisesRegex(ValueError, 'routes\\[0\\].island is needed when "to" is not your city'):
            await prepare_sendResources(_mock_session(), routes=[route])
        config = await prepare_sendResources(_mock_session(), routes=[dict(route, island="50:60")], useFreighters="y")
        self.assertEqual(config["routes"][0]["island"], "4415")
        self.assertIs(config["useFreighters"], True)
        with self.assertRaisesRegex(ValueError, "routes\\[0\\].to 9001 is not on island 50:60"):
            await prepare_sendResources(_mock_session(), routes=[dict(route, to=9001, island="4415")])

    async def test_accepts_a_config_saved_by_an_older_menu(self, *_mocks):
        alpha = {"id": "111", "name": "Alpha", "position": ["lots", "of", "data"]}
        foreign = {"id": "9000", "name": "Foreign", "isOwnCity": False}
        config = await prepare_sendResources(_mock_session(), routes=[[alpha, foreign, "4415", 1000, 0, 0, 0, 0]], useFreighters=False)
        self.assertEqual(config["routes"], [{"from": "111", "to": "9000", "resources": [1000, 0, 0, 0, 0], "island": "4415"}])

    async def test_rejects_bad_routes(self, *_mocks):
        bad = [
            ([], "routes must be a list"),
            ([{"from": "111", "to": "111", "resources": [1, 0, 0, 0, 0]}], "routes\\[0\\] sends from city 111 to itself"),
            ([{"from": "111", "to": "222", "resources": [0, 0, 0, 0, 0]}], "routes\\[0\\].resources sends nothing"),
            ([{"from": "111", "to": "222", "resources": [1, 2]}], "routes\\[0\\].resources must be 5 amounts"),
            ([{"from": "111", "to": "222", "resources": {"gold": 5}}], "unknown resources \\['gold'\\]"),
            ([{"from": "999", "to": "222", "resources": [1, 0, 0, 0, 0]}], "routes\\[0\\].from 999 is not one of your cities"),
        ]
        for routes, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_sendResources(_mock_session(), routes=routes)

    async def test_the_origin_must_have_what_all_its_routes_send(self, *_mocks):
        with self.assertRaisesRegex(ValueError, "Alpha has 10.000 wood, the routes send 12.000"):
            await prepare_sendResources(
                _mock_session(),
                routes=[
                    {"from": "111", "to": "222", "resources": [6000, 0, 0, 0, 0]},
                    {"from": "111", "to": 9000, "island": "4415", "resources": [6000, 0, 0, 0, 0]},
                ],
            )


@patch("ikabot.function.sendResources.setInfoSignal")
@patch("ikabot.function.sendResources.executeRoutes", new_callable=AsyncMock)
@patch("ikabot.function.sendResources.getIsland", return_value=ISLAND)
@patch("ikabot.function.sendResources.getCityById", side_effect=game_city)
@patch("ikabot.function.sendResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestSendResourcesTask(unittest.IsolatedAsyncioTestCase):
    async def test_finds_the_names_and_islands_for_the_shipments(self, _ids, _city, _island, mock_execute, _info):
        session = _mock_session()
        await do_it.__wrapped__(
            session,
            routes=[
                {"from": "111", "to": "222", "resources": [5000, 0, 0, 0, 0]},
                {"from": "222", "to": "9000", "island": "4415", "resources": [0, 100, 0, 0, 0]},
            ],
            useFreighters=True,
        )
        shipments, use_freighters = mock_execute.call_args.args[1], mock_execute.call_args.args[2]
        self.assertEqual(
            shipments,
            [
                ({"id": "111", "name": "Alpha"}, {"id": "222", "name": "Néstor"}, "77", 5000, 0, 0, 0, 0),
                ({"id": "222", "name": "Néstor"}, {"id": "9000", "name": "Foreign"}, "4415", 0, 100, 0, 0, 0),
            ],
        )
        self.assertIs(use_freighters, True)


@patch("ikabot.function.sendResources.getIsland", return_value=ISLAND)
@patch("ikabot.function.sendResources.getCityById", side_effect=game_city)
@patch("ikabot.function.sendResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestSendResourcesConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_at_stage1_or_stage2_returns_none(self, *_mocks):
        session = _mock_session()
        # Cancel on Stage 1 dynamic route form
        with patch("ikabot.function.sendResources.tui_form", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await sendResources(session, None, None, []))
        # Cancel on Stage 2 amounts form
        stage1 = {
            "origin": "111",
            "destination_type": "own",
            "destination": "222",
            "x": None,
            "y": None,
            "use_freighters": False,
        }
        with patch("ikabot.function.sendResources.tui_form", new_callable=AsyncMock, side_effect=[stage1, None]):
            self.assertIsNone(await sendResources(session, None, None, []))

    async def test_valid_own_and_foreign_routes_dynamic_forms_breadcrumbs_and_round_trip(self, *_mocks):
        session = _mock_session()
        session.username = "Alice"
        foreign_city = {"type": "city", "id": 9000, "name": "Foreign", "Name": "Bob", "state": ""}

        # Route 1: own Alpha -> Néstor (3000 wood, add_another=True)
        # Route 2: foreign Alpha -> Foreign on [50:60] (1000 wine, add_another=False)
        form_seq = [
            {
                "origin": "111",
                "destination_type": "own",
                "destination": "222",
                "x": None,
                "y": None,
                "use_freighters": True,
            },
            {
                "wood": 3000,
                "wine": 0,
                "marble": None,
                "crystal": 0,
                "sulfur": 0,
                "add_another": True,
            },
            {
                "origin": "111",
                "destination_type": "foreign",
                "destination": None,
                "x": 50,
                "y": 60,
                "use_freighters": True,
            },
            {
                "wood": 0,
                "wine": 1000,
                "marble": 0,
                "crystal": 0,
                "sulfur": 0,
                "add_another": False,
            },
        ]

        with patch("ikabot.function.sendResources.tui_form", new_callable=AsyncMock, side_effect=form_seq) as mock_form, \
                patch("ikabot.function.sendResources.tui_select", new_callable=AsyncMock, return_value=foreign_city) as mock_sel, \
                patch("ikabot.function.sendResources.tui_confirm", new_callable=AsyncMock, return_value=True):
            cfg = await sendResources(session, None, None, [])

        self.assertIsNotNone(cfg)
        self.assertIs(cfg["session"], session)
        self.assertIs(cfg["useFreighters"], True)

        # Verify Stage 1 dynamic schema
        s1_fields = {f.key: f for f in mock_form.await_args_list[0].args[1]}
        self.assertEqual(
            list(s1_fields.keys()),
            ["origin", "destination_type", "destination", "x", "y", "use_freighters"],
        )
        self.assertTrue(s1_fields["destination"].visible_when({"destination_type": "own"}))
        self.assertFalse(s1_fields["destination"].visible_when({"destination_type": "foreign"}))
        self.assertEqual(
            [cid for cid, _ in s1_fields["destination"].choices_fn({"origin": "111"})],
            ["222"],
        )
        self.assertEqual(s1_fields["x"].indent, 2)
        self.assertEqual(s1_fields["y"].indent, 2)
        self.assertTrue(s1_fields["x"].visible_when({"destination_type": "foreign"}))
        self.assertFalse(s1_fields["x"].visible_when({"destination_type": "own"}))
        self.assertEqual(s1_fields["use_freighters"].kind, "bool")

        # Verify Stage 2 (own) schema & persistent breadcrumb in info
        s2_own_fields = mock_form.await_args_list[1].args[1]
        self.assertEqual(len(s2_own_fields), 6)
        self.assertEqual(s2_own_fields[-1].key, "add_another")
        self.assertEqual(s2_own_fields[-1].kind, "bool")
        s2_own_info = mock_form.await_args_list[1].kwargs["info"]
        self.assertIn("Route: Alpha -> Néstor | Ships: Freighters | Available:", s2_own_info)
        self.assertIn("10.000", s2_own_info)

        # Verify Foreign city select shows origin breadcrumb in info
        foreign_sel_info = mock_sel.await_args.kwargs["info"]
        self.assertIn("From: Alpha", foreign_sel_info)
        self.assertIn("[50:60]", foreign_sel_info)

        # Verify Stage 2 (foreign) deducts already-queued 3000 wood -> 7.000 available
        s2_for_info = mock_form.await_args_list[3].kwargs["info"]
        self.assertIn("Route: Alpha -> Foreign | Ships: Freighters | Available:", s2_for_info)
        self.assertIn("7.000", s2_for_info)

        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_sendResources(session, **clean)
        self.assertEqual(
            prepared,
            {
                "routes": [
                    {"from": "111", "to": "222", "resources": [3000, 0, 0, 0, 0]},
                    {"from": "111", "to": "9000", "island": "4415", "resources": [0, 1000, 0, 0, 0]},
                ],
                "useFreighters": True,
            },
        )


if __name__ == "__main__":
    unittest.main()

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
    async def test_cancel_on_ship_type_returns_none(self, *_mocks):
        session = _mock_session()
        with patch("ikabot.function.sendResources.tui_confirm", new_callable=AsyncMock, return_value=None):
            cfg = await sendResources(session, None, None, [])
        self.assertIsNone(cfg)

    async def test_cancel_on_origin_city_returns_none(self, *_mocks):
        session = _mock_session()
        with patch("ikabot.function.sendResources.tui_confirm", new_callable=AsyncMock, return_value=False), \
                patch("ikabot.function.sendResources.chooseCity", new_callable=AsyncMock, return_value=None):
            cfg = await sendResources(session, None, None, [])
        self.assertIsNone(cfg)

    async def test_valid_own_and_foreign_routes_round_trip_through_prepare(self, *_mocks):
        session = _mock_session()
        city_alpha = {
            "id": "111",
            "cityName": "Alpha",
            "islandId": "77",
            "isOwnCity": True,
            "availableResources": [10000, 5000, 0, 0, 0],
            "freeSpaceForResources": [50000, 50000, 50000, 50000, 50000],
        }
        city_beta = {
            "id": "222",
            "cityName": "Néstor",
            "islandId": "77",
            "isOwnCity": True,
            "availableResources": [0, 0, 0, 0, 0],
            "freeSpaceForResources": [8000, 8000, 8000, 8000, 8000],
        }
        city_foreign = {
            "id": "9000",
            "cityName": "Foreign",
            "islandId": "4415",
            "isOwnCity": False,
        }
        # Route 1: Alpha -> Beta (3000 wood); Route 2: Alpha -> Foreign (1000 wine)
        choose_seq = [city_alpha, city_beta, city_alpha, city_foreign]
        form_seq = [
            {"wood": 3000, "wine": 0, "marble": None, "crystal": 0, "sulfur": 0},
            {"wood": 0, "wine": 1000, "marble": 0, "crystal": 0, "sulfur": 0},
        ]
        # tui_confirm calls: useFreighters=True, proceed1=True, another1=True, proceed2=True, another2=False
        confirm_seq = [True, True, True, True, False]

        with patch("ikabot.function.sendResources.chooseCity", new_callable=AsyncMock, side_effect=choose_seq), \
                patch("ikabot.function.sendResources.tui_form", new_callable=AsyncMock, side_effect=form_seq) as mock_form, \
                patch("ikabot.function.sendResources.tui_confirm", new_callable=AsyncMock, side_effect=confirm_seq):
            cfg = await sendResources(session, None, None, [])

        self.assertIsNotNone(cfg)
        self.assertIs(cfg["session"], session)
        self.assertIs(cfg["useFreighters"], True)
        # Verify info displayed available resources and 5 int fields were passed
        first_fields = mock_form.await_args_list[0].args[1]
        self.assertEqual(len(first_fields), 5)
        self.assertTrue(all(f.kind == "int" for f in first_fields))
        self.assertIn("10.000", mock_form.await_args_list[0].kwargs["info"])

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

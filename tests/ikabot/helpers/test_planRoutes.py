import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../')))

from ikabot.helpers.planRoutes import executeRoutes, splitCargoBetweenFleets


class TestSplitCargoBetweenFleets(unittest.IsolatedAsyncioTestCase):
    """Test the cargo split between trade ships and freighters."""

    def setUp(self):
        self.session = Mock()

    @patch('ikabot.helpers.planRoutes.getShipCapacity', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableShips', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableFreighters', new_callable=AsyncMock)
    async def test_cargo_fits_in_trade_ships(self, mock_freighters, mock_ships, mock_capacity):
        """The whole cargo fits in the available trade ships, freighters get nothing."""
        mock_freighters.return_value = 5
        mock_ships.return_value = 10
        mock_capacity.return_value = (500, 5000)

        toSend = [1000, 1000, 0, 0, 0]
        tradeShipCargo, freighterCargo = await splitCargoBetweenFleets(self.session, toSend)

        self.assertEqual(tradeShipCargo, [1000, 1000, 0, 0, 0])
        self.assertEqual(freighterCargo, [0, 0, 0, 0, 0])

    @patch('ikabot.helpers.planRoutes.getShipCapacity', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableShips', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableFreighters', new_callable=AsyncMock)
    async def test_leftover_goes_to_freighters(self, mock_freighters, mock_ships, mock_capacity):
        """Whatever doesn't fit in the trade ships is assigned to the freighters."""
        mock_freighters.return_value = 5
        mock_ships.return_value = 2
        mock_capacity.return_value = (500, 5000)

        toSend = [1000, 1000, 0, 0, 0]
        tradeShipCargo, freighterCargo = await splitCargoBetweenFleets(self.session, toSend)

        # 2 trade ships * 500 capacity = 1000, taken by the first resource
        self.assertEqual(tradeShipCargo, [1000, 0, 0, 0, 0])
        self.assertEqual(freighterCargo, [0, 1000, 0, 0, 0])
        self.assertEqual(
            [t + f for t, f in zip(tradeShipCargo, freighterCargo)], toSend
        )

    @patch('ikabot.helpers.planRoutes.getShipCapacity', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableShips', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableFreighters', new_callable=AsyncMock)
    async def test_partial_split_of_a_single_resource(self, mock_freighters, mock_ships, mock_capacity):
        """A single resource is split between both fleets when it doesn't fit in one."""
        mock_freighters.return_value = 5
        mock_ships.return_value = 1
        mock_capacity.return_value = (500, 5000)

        toSend = [800, 0, 0, 0, 0]
        tradeShipCargo, freighterCargo = await splitCargoBetweenFleets(self.session, toSend)

        self.assertEqual(tradeShipCargo, [500, 0, 0, 0, 0])
        self.assertEqual(freighterCargo, [300, 0, 0, 0, 0])

    @patch('ikabot.helpers.planRoutes.getShipCapacity', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableShips', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableFreighters', new_callable=AsyncMock)
    async def test_no_freighters_available(self, mock_freighters, mock_ships, mock_capacity):
        """Without freighters the whole cargo is sent with trade ships."""
        mock_freighters.return_value = 0
        mock_ships.return_value = 1
        mock_capacity.return_value = (500, 5000)

        toSend = [10000, 0, 0, 0, 0]
        tradeShipCargo, freighterCargo = await splitCargoBetweenFleets(self.session, toSend)

        self.assertEqual(tradeShipCargo, [10000, 0, 0, 0, 0])
        self.assertEqual(freighterCargo, [0, 0, 0, 0, 0])

    @patch('ikabot.helpers.planRoutes.getShipCapacity', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableShips', new_callable=AsyncMock)
    @patch('ikabot.helpers.planRoutes.getAvailableFreighters', new_callable=AsyncMock)
    async def test_no_trade_ships_available(self, mock_freighters, mock_ships, mock_capacity):
        """Without trade ships the whole cargo is sent with freighters."""
        mock_freighters.return_value = 5
        mock_ships.return_value = 0
        mock_capacity.return_value = (500, 5000)

        toSend = [10000, 0, 0, 0, 0]
        tradeShipCargo, freighterCargo = await splitCargoBetweenFleets(self.session, toSend)

        self.assertEqual(tradeShipCargo, [0, 0, 0, 0, 0])
        self.assertEqual(freighterCargo, [10000, 0, 0, 0, 0])


class TestExecuteRoutes(unittest.IsolatedAsyncioTestCase):
    """Test route execution, rotation on blocked routes, foreign cities, and clamping."""

    async def run_routes(
        self, stock, routes, free_space=None, foreign=(), ships=100, restock=None, minimal_cities=False
    ):
        free_space = free_space or {}
        foreign = set(foreign)
        own_fallback = next(cid for cid in stock if cid not in foreign)
        cities = {
            city_id: {
                "id": city_id,
                "name": city_id,
                "availableResources": list(resources),
                "freeSpaceForResources": list(free_space.get(city_id, [10**6] * 5)),
            }
            for city_id, resources in stock.items()
            if city_id not in foreign
        }
        sent, waits = [], []

        def snapshot(city_id):
            city = cities[own_fallback if city_id in foreign else city_id]
            return {
                "id": city["id"],
                "name": city["name"],
                "availableResources": list(city["availableResources"]),
                "freeSpaceForResources": list(city["freeSpaceForResources"]),
            }

        def route_city(city_id):
            if minimal_cities or city_id in foreign:
                return {"id": city_id, "name": city_id}
            return snapshot(city_id)

        async def send(session, origin, destination, island, ship_count, cargo, freighters):
            sent.append((origin, destination, ship_count, list(cargo)))
            for i, amount in enumerate(cargo):
                cities[origin]["availableResources"][i] -= amount
                cities[origin]["freeSpaceForResources"][i] += amount
                if destination in cities:
                    cities[destination]["freeSpaceForResources"][i] -= amount

        async def fake_wait(seconds):
            waits.append(seconds)
            if len(waits) > 10:
                raise AssertionError("executeRoutes waited too many times")
            restock(cities)

        with patch("ikabot.helpers.planRoutes.getShipCapacity", new_callable=AsyncMock, return_value=(500, 5000)), \
                patch("ikabot.helpers.planRoutes.waitForArrival", new_callable=AsyncMock, return_value=ships), \
                patch("ikabot.helpers.planRoutes.getCity", side_effect=snapshot), \
                patch("ikabot.helpers.planRoutes.city_url", ""), \
                patch("ikabot.helpers.planRoutes.sendGoods", side_effect=send), \
                patch("ikabot.helpers.planRoutes.wait", side_effect=fake_wait), \
                patch("ikabot.helpers.planRoutes.asyncio.sleep", new_callable=AsyncMock):
            session = Mock()
            session.get = AsyncMock(side_effect=lambda url: url)
            await executeRoutes(
                session,
                [(route_city(o), route_city(d), "1", *cargo) for o, d, cargo in routes],
            )
        return sent, waits

    async def test_the_other_routes_go_while_one_has_nothing_to_send(self):
        def restock(cities):
            cities["empty"]["availableResources"][0] = 100

        sent, waits = await self.run_routes(
            {"empty": [0] * 5, "full": [0, 0, 200, 0, 0], "dest": [0] * 5},
            [("empty", "dest", [100, 0, 0, 0, 0]), ("full", "dest", [0, 0, 200, 0, 0])],
            restock=restock,
        )
        self.assertEqual(
            sent,
            [("full", "dest", 1, [0, 0, 200, 0, 0]), ("empty", "dest", 1, [100, 0, 0, 0, 0])],
        )
        self.assertEqual(waits, [3600])

    async def test_a_route_with_enough_sends_everything_without_waiting(self):
        sent, waits = await self.run_routes(
            {"full": [900, 0, 0, 0, 0], "dest": [0] * 5},
            [("full", "dest", [900, 0, 0, 0, 0])],
        )
        self.assertEqual(sent, [("full", "dest", 2, [900, 0, 0, 0, 0])])
        self.assertEqual(waits, [])

    async def test_minimal_city_dicts_and_partial_shipment_rotation(self):
        def restock(cities):
            cities["a"]["availableResources"][4] = 200

        sent, waits = await self.run_routes(
            {"a": [0, 0, 0, 0, 108], "b": [500, 0, 0, 0, 0], "dest": [0] * 5},
            [("a", "dest", [0, 0, 0, 0, 300]), ("b", "dest", [500, 0, 0, 0, 0])],
            restock=restock,
            minimal_cities=True,
        )
        self.assertEqual(
            sent,
            [
                ("a", "dest", 1, [0, 0, 0, 0, 108]),
                ("b", "dest", 1, [500, 0, 0, 0, 0]),
                ("a", "dest", 1, [0, 0, 0, 0, 192]),
            ],
        )
        self.assertEqual(waits, [3600])

    async def test_foreign_destination_stays_intact_across_trips(self):
        sent, waits = await self.run_routes(
            {"origin": [900, 0, 0, 0, 0]},
            [("origin", "alien", [900, 0, 0, 0, 0])],
            foreign=("alien",),
            ships=1,
        )
        self.assertEqual(
            sent,
            [
                ("origin", "alien", 1, [500, 0, 0, 0, 0]),
                ("origin", "alien", 1, [400, 0, 0, 0, 0]),
            ],
        )
        self.assertEqual(waits, [])

    async def test_negative_free_space_and_multiple_blocked_routes_wait_once_per_round(self):
        def restock(cities):
            cities["dest"]["freeSpaceForResources"][0] = 500
            cities["dest"]["freeSpaceForResources"][1] = 500

        sent, waits = await self.run_routes(
            {"a": [100, 0, 0, 0, 0], "b": [0, 100, 0, 0, 0], "c": [0, 0, 200, 0, 0], "dest": [0] * 5},
            [
                ("a", "dest", [100, 0, 0, 0, 0]),
                ("b", "dest", [0, 100, 0, 0, 0]),
                ("c", "dest", [0, 0, 200, 0, 0]),
            ],
            free_space={"dest": [-500, 0, 1000, 1000, 1000]},
            restock=restock,
        )
        self.assertEqual(
            sent,
            [
                ("c", "dest", 1, [0, 0, 200, 0, 0]),
                ("a", "dest", 1, [100, 0, 0, 0, 0]),
                ("b", "dest", 1, [0, 100, 0, 0, 0]),
            ],
        )
        self.assertEqual(waits, [3600])

    async def test_negative_and_zero_amounts_in_toSend(self):
        sent, waits = await self.run_routes(
            {"a": [5000, 5000, 0, 0, 0], "dest": [0] * 5},
            [("a", "dest", [0, 0, 0, 0, 0]), ("a", "dest", [-1000, 900, 0, 0, 0])],
            ships=1,
        )
        self.assertEqual(
            sent,
            [
                ("a", "dest", 1, [0, 500, 0, 0, 0]),
                ("a", "dest", 1, [0, 400, 0, 0, 0]),
            ],
        )
        self.assertEqual(waits, [])

    async def test_execute_routes_awaits_async_set_status(self):
        """executeRoutes awaits session.setStatus when passed an AsyncProxySession."""
        statuses = []

        async def fake_set_status(msg):
            statuses.append(msg)

        city_origin = {
            "id": "10",
            "name": "Origin",
            "availableResources": [500, 0, 0, 0, 0],
            "freeSpaceForResources": [10**6] * 5,
        }
        city_dest = {
            "id": "20",
            "name": "Dest",
            "availableResources": [0] * 5,
            "freeSpaceForResources": [10**6] * 5,
        }
        cities = {"10": city_origin, "20": city_dest}
        session = Mock()
        session.get = AsyncMock(side_effect=lambda url: url)
        session.setStatus = AsyncMock(side_effect=fake_set_status)

        with patch("ikabot.helpers.planRoutes.getShipCapacity", new_callable=AsyncMock, return_value=(500, 5000)), \
                patch("ikabot.helpers.planRoutes.waitForArrival", new_callable=AsyncMock, return_value=10), \
                patch("ikabot.helpers.planRoutes.getCity", side_effect=lambda cid: dict(cities[cid])), \
                patch("ikabot.helpers.planRoutes.city_url", ""), \
                patch("ikabot.helpers.planRoutes.sendGoods", new_callable=AsyncMock), \
                patch("ikabot.helpers.planRoutes.asyncio.sleep", new_callable=AsyncMock):
            await executeRoutes(session, [(city_origin, city_dest, "1", 500, 0, 0, 0, 0)])

        self.assertEqual(len(statuses), 1)
        self.assertIn("Origin", statuses[0])


if __name__ == '__main__':
    unittest.main()

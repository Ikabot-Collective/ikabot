import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.consolidateResources import (
    SHIP_TYPE_BOTH,
    consolidateResources,
    do_it,
    prepare_consolidateResources,
)

OWN_CITIES = (
    ["111", "222", "333"],
    {"111": {"name": "Alpha"}, "222": {"name": "Beta"}, "333": {"name": "Gamma"}},
)
LIMITS = [100000, -1, 50000, -1, -1]


@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestPrepareConsolidateResources(unittest.IsolatedAsyncioTestCase):
    async def test_normalizes_ids_and_fills_in_the_defaults(self, _mock_ids):
        self.assertEqual(
            await prepare_consolidateResources(
                MagicMock(), limits=LIMITS, sourceCityIds=[111, "222"], destinationCityId=333
            ),
            {
                "limits": LIMITS,
                "sourceCityIds": ["111", "222"],
                "destinationCityId": "333",
                "intervalInHours": 1,
                "shipType": 1,
            },
        )

    async def test_drops_the_destination_and_repeated_sources(self, _mock_ids):
        config = await prepare_consolidateResources(
            MagicMock(), limits=LIMITS, sourceCityIds=["111", "111", "333"], destinationCityId="333"
        )
        self.assertEqual(config["sourceCityIds"], ["111"])

    async def test_needs_a_source_besides_the_destination(self, _mock_ids):
        with self.assertRaisesRegex(ValueError, "at least one city other than the destination"):
            await prepare_consolidateResources(
                MagicMock(), limits=LIMITS, sourceCityIds=["333"], destinationCityId="333"
            )

    async def test_needs_five_limits(self, _mock_ids):
        with self.assertRaisesRegex(ValueError, "limits must be a list of 5 amounts"):
            await prepare_consolidateResources(
                MagicMock(), limits=[1, 2, 3], sourceCityIds=["111"], destinationCityId="333"
            )

    async def test_rejects_a_city_of_another_player(self, _mock_ids):
        with self.assertRaisesRegex(ValueError, "sourceCityIds 999 is not one of your cities"):
            await prepare_consolidateResources(
                MagicMock(), limits=LIMITS, sourceCityIds=["999"], destinationCityId="333"
            )

    async def test_rejects_an_unknown_ship_type(self, _mock_ids):
        with self.assertRaisesRegex(ValueError, "shipType must be at most 3, got 4"):
            await prepare_consolidateResources(
                MagicMock(), limits=LIMITS, sourceCityIds=["111"], destinationCityId="333", shipType=4
            )


class TestConsolidateResourcesTask(unittest.IsolatedAsyncioTestCase):
    async def test_runs_one_async_cycle_and_cancels_on_sleep(self):
        cities = {
            "111": {
                "id": "111",
                "name": "Alpha",
                "islandId": "77",
                "availableResources": [150000, 0, 60000, 0, 0],
                "freeSpaceForResources": [10000, 10000, 10000, 10000, 10000],
            },
            "333": {
                "id": "333",
                "name": "Gamma",
                "islandId": "88",
                "availableResources": [0, 0, 0, 0, 0],
                "freeSpaceForResources": [80000, 80000, 80000, 80000, 80000],
            },
        }
        session = MagicMock()
        session.get = AsyncMock(side_effect=lambda url="": url.split("=")[-1])

        with patch("ikabot.function.consolidateResources.setInfoSignal"), \
                patch("ikabot.function.consolidateResources.getCity", side_effect=lambda cid: cities[cid]), \
                patch("ikabot.function.consolidateResources.splitCargoBetweenFleets", new_callable=AsyncMock, return_value=([40000, 0, 10000, 0, 0], [10000, 0, 0, 0, 0])) as mock_split, \
                patch("ikabot.function.consolidateResources.executeRoutes", new_callable=AsyncMock) as mock_exec, \
                patch("ikabot.function.consolidateResources.asyncio.sleep", new_callable=AsyncMock, side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await do_it.__wrapped__(
                    session,
                    limits=LIMITS,
                    sourceCityIds=["111"],
                    destinationCityId="333",
                    intervalInHours=2,
                    shipType=SHIP_TYPE_BOTH,
                )

        mock_split.assert_awaited_once_with(session, [50000, 0, 10000, 0, 0])
        self.assertEqual(mock_exec.await_count, 2)
        self.assertEqual(mock_exec.await_args_list[0].kwargs["useFreighters"], False)
        self.assertEqual(mock_exec.await_args_list[1].kwargs["useFreighters"], True)


@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
@patch("ikabot.function.consolidateResources.getIdsOfCities", new_callable=AsyncMock, return_value=OWN_CITIES)
class TestConsolidateResourcesConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_single_city_shows_warning_and_returns_none(self, mock_ids, _task_ids):
        mock_ids.return_value = (["111"], {"111": {"name": "Alpha"}})
        with patch("ikabot.function.consolidateResources.tui_message", new_callable=AsyncMock) as mock_msg:
            cfg = await consolidateResources(MagicMock(), None, None, [])
        self.assertIsNone(cfg)
        mock_msg.assert_awaited_once()

    async def test_cancel_returns_none(self, *_mocks):
        session = MagicMock()
        # Cancel on destination
        with patch("ikabot.function.consolidateResources.chooseCity", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await consolidateResources(session, None, None, []))
        # Cancel on source multi-select
        with patch("ikabot.function.consolidateResources.chooseCity", new_callable=AsyncMock, return_value={"id": "333", "name": "Gamma"}), \
                patch("ikabot.function.consolidateResources.tui_multi_select", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await consolidateResources(session, None, None, []))
        # Cancel on limits form
        with patch("ikabot.function.consolidateResources.chooseCity", new_callable=AsyncMock, return_value={"id": "333", "name": "Gamma"}), \
                patch("ikabot.function.consolidateResources.tui_multi_select", new_callable=AsyncMock, return_value=["111", "222"]), \
                patch("ikabot.function.consolidateResources.tui_form", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await consolidateResources(session, None, None, []))

    async def test_valid_config_round_trips_through_prepare(self, *_mocks):
        session = MagicMock()
        form_data = {
            "wood": 100000,
            "wine": None,
            "marble": 50000,
            "crystal": -1,
            "sulfur": None,
            "intervalInHours": 3,
            "shipType": SHIP_TYPE_BOTH,
        }
        with patch("ikabot.function.consolidateResources.chooseCity", new_callable=AsyncMock, return_value={"id": "333", "name": "Gamma"}), \
                patch("ikabot.function.consolidateResources.tui_multi_select", new_callable=AsyncMock, return_value=["111", "222"]), \
                patch("ikabot.function.consolidateResources.tui_form", new_callable=AsyncMock, return_value=form_data), \
                patch("ikabot.function.consolidateResources.tui_confirm", new_callable=AsyncMock, return_value=True):
            cfg = await consolidateResources(session, None, None, [])

        self.assertIsNotNone(cfg)
        self.assertIs(cfg["session"], session)
        clean = {k: v for k, v in cfg.items() if k != "session"}
        prepared = await prepare_consolidateResources(session, **clean)
        self.assertEqual(
            prepared,
            {
                "limits": [100000, -1, 50000, -1, -1],
                "sourceCityIds": ["111", "222"],
                "destinationCityId": "333",
                "intervalInHours": 3,
                "shipType": SHIP_TYPE_BOTH,
            },
        )


if __name__ == "__main__":
    unittest.main()

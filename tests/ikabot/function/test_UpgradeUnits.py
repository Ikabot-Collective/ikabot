import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.UpgradeUnits import execute_sequential_upgrades, prepare_UpgradeUnits, run_city_upgrades

OWN = (["111", "222"], {"111": {"name": "Alpha"}, "222": {"name": "Beta"}})


def city(city_id, workshop_level=10):
    position = [{"building": "townHall", "position": 0, "level": 12}]
    if workshop_level:
        position.append({"building": "workshop", "position": 5, "level": workshop_level})
    return {"id": city_id, "name": {"111": "Alpha", "222": "Beta"}[city_id], "position": position}


class Workshop:
    """The workshop of every city, with levels that go up when an upgrade is sent"""

    def __init__(self):
        self.levels = {("303", "offensive"): 5, ("303", "defensive"): 4, ("210", "offensive"): 2}

    def tab(self, session, city_id, position, tab):
        units = {"tabUnits": {"303": "Hoplite"}, "tabShips": {"210": "Ram ship"}}[tab]
        return {
            "completeData": {
                unit_id: {
                    upgrade_type: {"upgradeTypeDesc": upgrade_type.title(), "currentLevel": {"upgradeLevel": level}}
                    for (uid, upgrade_type), level in self.levels.items()
                    if uid == unit_id
                }
                for unit_id in units
            },
            "unitDetails": {unit_id: {"unitName": name} for unit_id, name in units.items()},
        }

    def upgrade(self, session, city_id, position, unit_id, upgrade_type, action_request, tab):
        self.levels[(unit_id, upgrade_type)] += 1
        return True, None


@patch("ikabot.function.UpgradeUnits.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: city(city_id))
@patch("ikabot.helpers.taskConfig.getIdsOfCities", new_callable=AsyncMock, return_value=OWN)
class TestPrepareUpgradeUnits(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.workshop = Workshop()
        patcher = patch("ikabot.function.UpgradeUnits.workshop_tab_data", new_callable=AsyncMock, side_effect=self.workshop.tab)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_keeps_the_target_levels(self, *_mocks):
        config = await prepare_UpgradeUnits(
            MagicMock(),
            jobs=[{"city_id": 111, "upgrades": [{"unitId": 303, "upgradeType": "Offensive", "target": "8"},
                                                {"unitId": "210", "upgradeType": "offensive", "target": 3}]}],
        )
        self.assertEqual(config, {"jobs": [{"city_id": "111", "upgrades": [
            {"unitId": "303", "upgradeType": "offensive", "target": 8},
            {"unitId": "210", "upgradeType": "offensive", "target": 3},
        ]}]})

    async def test_accepts_a_config_saved_by_an_older_menu(self, *_mocks):
        steps = [
            {"unit": "Hoplite", "type": "Damage", "from": "5", "to": "6", "unitId": "303", "upgradeType": "offensive"},
            {"unit": "Hoplite", "type": "Damage", "from": "6", "to": "7", "unitId": "303", "upgradeType": "offensive"},
            {"unit": "Hoplite", "type": "Armour", "from": "4", "to": "5", "unitId": "303", "upgradeType": "defensive"},
        ]
        config = await prepare_UpgradeUnits(
            MagicMock(), jobs=[{"city_id": "111", "city_name": "Alpha", "position": 5, "tab": "tabUnits", "tasks": steps}]
        )
        self.assertEqual(config["jobs"][0]["upgrades"], [
            {"unitId": "303", "upgradeType": "offensive", "target": 7},
            {"unitId": "303", "upgradeType": "defensive", "target": 5},
        ])

    async def test_rejects_bad_jobs(self, mock_ids, mock_city):
        upgrade = {"unitId": "303", "upgradeType": "offensive", "target": 8}
        bad = [
            ([], "jobs must be a list"),
            ([{"city_id": "999", "upgrades": [upgrade]}], "jobs\\[0\\].city_id 999 is not one of your cities"),
            ([{"city_id": "111", "upgrades": []}], "jobs\\[0\\].upgrades must be a list"),
            ([{"city_id": "111", "upgrades": [upgrade]}, {"city_id": "111", "upgrades": [upgrade]}],
             "jobs\\[1\\].city_id 111 is already in jobs\\[0\\]"),
            ([{"city_id": "111", "upgrades": [dict(upgrade, unitId=305)]}],
             "unitId 305 cannot be upgraded in the workshop of Alpha. Units: 303 = Hoplite, 210 = Ram ship"),
            ([{"city_id": "111", "upgrades": [dict(upgrade, upgradeType="speed")]}],
             "upgradeType must be offensive or defensive, got 'speed'"),
            ([{"city_id": "111", "upgrades": [dict(upgrade, target=11)]}],
             "target 11 is above what the workshop of Alpha allows: 10"),
            ([{"city_id": "111", "upgrades": [dict(upgrade, target=5)]}], "every upgrade is already at its target level"),
            ([{"city_id": "111", "tasks": "bad"}], "tasks must be a list"),
            ([{"city_id": "111", "tasks": [{}]}], "invalid saved task entry"),
        ]
        for jobs, error in bad:
            with self.subTest(error):
                with self.assertRaisesRegex(ValueError, error):
                    await prepare_UpgradeUnits(MagicMock(), jobs=jobs)

    async def test_the_city_needs_a_workshop(self, mock_ids, mock_city):
        mock_city.side_effect = lambda session, city_id: city(city_id, workshop_level=0)
        with self.assertRaisesRegex(ValueError, "Alpha has no workshop"):
            await prepare_UpgradeUnits(MagicMock(), jobs=[{"city_id": "111", "upgrades": [{"unitId": "303", "upgradeType": "offensive", "target": 8}]}])


@patch("ikabot.function.UpgradeUnits.sendToBot", new_callable=AsyncMock)
@patch("ikabot.function.UpgradeUnits.asyncio.sleep", new_callable=AsyncMock)
@patch("ikabot.function.UpgradeUnits.wait_for_upgrade_start", new_callable=AsyncMock)
@patch("ikabot.function.UpgradeUnits.wait_for_upgrade_completion", new_callable=AsyncMock)
@patch("ikabot.function.UpgradeUnits.getCityById", new_callable=AsyncMock, side_effect=lambda session, city_id: city(city_id))
class TestUpgradeTask(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()
        self.session.get = AsyncMock(return_value='<input name="actionRequest" value="abc123">')
        self.workshop = Workshop()
        for name, side_effect in [("workshop_tab_data", self.workshop.tab), ("send_upgrade_request", self.workshop.upgrade)]:
            patcher = patch("ikabot.function.UpgradeUnits." + name, new_callable=AsyncMock, side_effect=side_effect)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    async def test_goes_up_one_level_at_a_time_until_each_target(self, *_mocks):
        session = self.session
        await run_city_upgrades(session, "111", [{"unitId": "303", "upgradeType": "offensive", "target": 7},
                                                 {"unitId": "303", "upgradeType": "defensive", "target": 5}])
        self.assertEqual(self.send_upgrade_request.call_count, 3)
        self.assertEqual(self.workshop.levels[("303", "offensive")], 7)
        self.assertEqual(self.workshop.levels[("303", "defensive")], 5)

    async def test_a_relaunched_task_goes_on_from_the_current_level(self, *_mocks):
        self.workshop.levels[("303", "offensive")] = 7
        await run_city_upgrades(self.session, "111", [{"unitId": "303", "upgradeType": "offensive", "target": 7}])
        self.send_upgrade_request.assert_not_called()

    async def test_stops_when_resources_run_out(self, _city, _wait, _start, _sleep, mock_bot):
        self.send_upgrade_request.side_effect = lambda *args: (False, "insufficient_resources")
        session = self.session
        await run_city_upgrades(session, "111", [{"unitId": "303", "upgradeType": "offensive", "target": 7}])
        self.assertEqual(self.send_upgrade_request.call_count, 1)
        mock_bot.assert_awaited_once()

    @patch("ikabot.function.UpgradeUnits.setInfoSignal")
    async def test_runs_every_city(self, *_mocks):
        await execute_sequential_upgrades.__wrapped__(
            self.session,
            jobs=[{"city_id": "111", "upgrades": [{"unitId": "303", "upgradeType": "offensive", "target": 6}]},
                  {"city_id": "222", "upgrades": [{"unitId": "210", "upgradeType": "offensive", "target": 3}]}],
        )
        self.assertEqual(self.send_upgrade_request.call_count, 2)
        self.assertEqual({call.args[1] for call in self.send_upgrade_request.call_args_list}, {"111", "222"})

    @patch("ikabot.function.UpgradeUnits.setInfoSignal")
    async def test_gather_lets_other_cities_finish_before_propagating_error(self, *_mocks):
        finished = []

        async def fake_run(session, city_id, upgrades):
            if city_id == "111":
                raise RuntimeError("boom in 111")
            await asyncio.sleep(0)
            finished.append(city_id)

        with patch("ikabot.function.UpgradeUnits.run_city_upgrades", side_effect=fake_run):
            with self.assertRaisesRegex(RuntimeError, "boom in 111"):
                await execute_sequential_upgrades.__wrapped__(
                    self.session,
                    jobs=[
                        {"city_id": "111", "upgrades": []},
                        {"city_id": "222", "upgrades": []},
                    ],
                )
        self.assertEqual(finished, ["222"])

    async def test_empty_php_list_in_tab_does_not_crash_and_waits_on_both_tabs(self, _city, mock_wait, *_mocks):
        from ikabot.function.UpgradeUnits import workshop_upgrades

        with patch("ikabot.function.UpgradeUnits.workshop_tab_data", new_callable=AsyncMock, return_value={"completeData": [], "unitDetails": []}):
            self.assertEqual(await workshop_upgrades(self.session, "111", 5), {})
        await run_city_upgrades(self.session, "111", [{"unitId": "303", "upgradeType": "offensive", "target": 6}])
        waited_tabs = {c.args[3] for c in mock_wait.call_args_list}
        self.assertEqual(waited_tabs, {"tabUnits", "tabShips"})


if __name__ == "__main__":
    unittest.main()

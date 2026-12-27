"""The menu runs a task's ``prepare`` itself, on the city pages it has just read."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from ikabot.client import AsyncProxySession
from ikabot.helpers.decorators import _TASK_REGISTRY, configurator, task
from ikabot.helpers.pedirInfo import getIdsOfCities
from ikabot.helpers.tui.app import IkabotTUI

ACCOUNT = ("a@example.com", "Alice", "1", "en")
CITY_1 = "view=city&cityId=1"
CITY_2 = "view=city&cityId=2"
COSTS = "view=buildingDetail&buildingId=0&helpId=1&backgroundView=city&currentCityId=1"
MARKET = "view=branchOffice&actionRequest=REQUESTID"
MAIN_PAGE = (
    r"relatedCityData: JSON.parse('{\"city_1\":{\"id\":1,\"name\":\"A\",\"relationship\":\"ownCity\"},"
    r"\"additionalInfo\":1}')"
)


class FakeGame:
    """Records the requests that reach the game."""

    def __init__(self):
        self.asked = []

    async def session_http(self, account_key, method, url="", **kwargs):
        self.asked.append(url)
        if url == "" and not kwargs.get("params"):
            return {"text": MAIN_PAGE}
        return {"text": "{} #{}".format(url, len(self.asked))}


@pytest.fixture
def game():
    return FakeGame()


@pytest.fixture
def session(game):
    session = AsyncProxySession(game, ACCOUNT)
    session.rememberPages()
    return session


def test_a_city_read_twice_is_asked_for_once(game, session):
    async def run():
        first = await session.get(CITY_1)
        await session.get(CITY_2)
        assert await session.get(CITY_1) == first

    asyncio.run(run())
    assert game.asked == [CITY_1, CITY_2]


def test_pages_are_not_remembered_unless_asked_to(game):
    session = AsyncProxySession(game, ACCOUNT)

    async def run():
        await session.get(CITY_1)
        await session.get(CITY_1)

    asyncio.run(run())
    assert game.asked == [CITY_1, CITY_1]


@pytest.mark.parametrize(
    "action",
    [
        lambda s: s.post("action=CityScreen&function=upgradeBuilding"),
        lambda s: s.post(params={"action": "CityScreen"}),
        lambda s: s.post(payloadPost={"action": "CityScreen"}),
        lambda s: s.get("view=city&action=CityScreen"),
    ],
)
def test_an_action_makes_it_read_the_cities_again(game, session, action):
    async def run():
        await session.get(CITY_1)
        await action(session)
        await session.get(CITY_1)

    asyncio.run(run())
    assert game.asked.count(CITY_1) == 2


def test_the_pages_of_a_building_are_asked_for_once(game, session):
    async def ground(position):
        return await session.post(params={"view": "buildingGround", "cityId": 1, "position": position}, noIndex=True)

    async def run():
        costs = await session.post(COSTS)
        assert await session.post(COSTS) == costs
        first = await ground(3)
        assert await ground(3) == first
        assert await ground(4) != first
        await session.post("action=CityScreen&function=upgradeBuilding")
        await session.post(COSTS)

    asyncio.run(run())
    assert game.asked == [COSTS, "", "", "action=CityScreen&function=upgradeBuilding", COSTS]


def test_the_city_is_selected_again_before_reading_another_page_of_it(game, session):
    """The game shows the market of the selected city, and the last one it saw was city 2."""

    async def run():
        await session.get(CITY_1)
        await session.get(CITY_2)
        await session.get(CITY_1)
        await session.post(MARKET)
        await session.post(MARKET)

    asyncio.run(run())
    assert game.asked == [CITY_1, CITY_2, CITY_1, MARKET, MARKET]


def _launch(count):
    """Starts a task from the menu. Returns the requests to the game and the start_task mock"""
    game = FakeGame()
    client = MagicMock()
    client.connected = False
    client.list_sessions = AsyncMock(return_value={"sessions": []})
    client.list_tasks = AsyncMock(return_value={"tasks": []})
    client.start_task = AsyncMock(return_value={"task_id": 1, "task": "_menu_prepare"})
    client.proxy_session = lambda info, **kwargs: AsyncProxySession(game, info)
    tui = IkabotTUI(client=client, auto_start=False)

    async def prepare(session, count):
        await getIdsOfCities(session)
        await session.get(CITY_1)
        if count < 1:
            raise ValueError("count must be at least 1")
        return {"count": count * 2}

    @task("_menu_prepare", prepare=prepare, prepare_in_menu=True)
    async def run_task(session, count):
        pass

    @configurator
    async def _menu_prepare(session, event, stdin_fd, predetermined_input):
        await getIdsOfCities(session)
        await session.get(CITY_1)
        return {"session": session, "count": count}

    try:
        asyncio.run(tui.run_configurator(_menu_prepare, ACCOUNT))
    finally:
        _TASK_REGISTRY.pop("_menu_prepare", None)
    return game.asked, client.start_task


def test_the_menu_prepares_the_config_without_repeating_requests():
    for _ in range(2):  # the second time, the city list is not the one of the first
        asked, start_task = _launch(3)
        assert asked == ["", CITY_1]
        assert start_task.await_args.kwargs["config"] == {"count": 6}
        assert start_task.await_args.kwargs["prepared"] is True


def test_the_menu_does_not_start_a_task_with_a_wrong_config(monkeypatch):
    monkeypatch.setattr("ikabot.helpers.tui.app.is_interactive_tty", lambda: False)
    monkeypatch.setattr("ikabot.helpers.tui.app.enter_async", AsyncMock())
    _, start_task = _launch(0)
    start_task.assert_not_awaited()

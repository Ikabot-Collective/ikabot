#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import re

from ikabot.config import *
from ikabot.helpers.botComm import checkTelegramData, sendToBot
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import getIsland
from ikabot.helpers.pedirInfo import getIslandsIds
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asBool, asId, asInt, requireNotifications
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_input,
    tui_message,
    tui_select,
)
from ikabot.helpers.varios import getDateTime, wait


def checked_status(coords):
    """Returns the status shown in the process list after a search
    Parameters
    ----------
    coords : list[str]
        "X:Y" of the islands searched

    Returns
    -------
    status : str
    """
    return "Checked islands [{}] @ {}".format(",".join(coords), getDateTime()[-8:])


async def islandIdFromCoords(session, coords):
    """Returns the id of the island at "X:Y"
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    coords : str

    Returns
    -------
    island_id : str
    """
    x_raw, y_raw = coords.replace(" ", "").split(":")
    x, y = int(x_raw), int(y_raw)
    html = await session.get("view=island&xcoord={}&ycoord={}".format(x, y))
    try:
        island = getIsland(html)
        island_id = island["id"]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("no island found at {}:{}".format(x, y))
    if "x" in island and "y" in island:
        if str(island["x"]) != str(x) or str(island["y"]) != str(y):
            raise ValueError("no island found at {}:{}".format(x, y))
    return island_id


async def prepare_searchForIslandSpaces(session, time, islandList=None, fights="n"):
    """Checks the config of a searchForIslandSpaces task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    time : int
        minutes between two searches
    islandList : list
        island ids or "X:Y" coordinates, empty for all the islands with own cities
    fights : bool or str

    Returns
    -------
    config : dict
    """
    requireNotifications(session)
    time = asInt(time, "time", minimum=3)
    fights = "y" if asBool(fights, "fights") else "n"
    if islandList is None:
        islandList = []
    if not isinstance(islandList, (list, tuple)):
        raise ValueError("islandList must be a list of island ids or \"X:Y\" coordinates, got {!r}".format(islandList))
    island_ids = []
    for island in islandList:
        if isinstance(island, str) and re.fullmatch(r"\s*\d+\s*:\s*\d+\s*", island):
            resolved = str(await islandIdFromCoords(session, island))
        else:
            resolved = asId(island, "islandList")
        if resolved not in island_ids:
            island_ids.append(resolved)
    return {
        "time": time,
        "islandList": island_ids,
        "fights": fights,
    }


@task("searchForIslandSpaces", prepare=prepare_searchForIslandSpaces)
async def do_it(session, time, islandList=None, fights="n"):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    islandList : list[str]
        A list containing island ids which should be searched, if an empty list is passed, all the user's colonised islands are searched
    time : int
        The time in minutes between two consecutive searches
    fights : str
        String that can either be y or n. Indicates whether or not to scan for fight activity on islands
    """
    info = "\nI search for new spaces every {} minutes\n".format(time)
    setInfoSignal(session, info)

    # this dict will contain all the cities from each island
    # as they were in last scan
    cities_before_per_island = {}

    while True:
        # this is done inside the loop because the user may colonize in a new island
        if islandList:
            islandsIds = islandList
        else:
            islandsIds = await getIslandsIds(session)
        checked_coords = []
        for islandId in islandsIds:
            html = await session.get(island_url + islandId)
            island = getIsland(html)
            checked_coords.append("{}:{}".format(island["x"], island["y"]))
            # cities in the current island
            cities_now = [
                city_space
                for city_space in island["cities"]
                if city_space["type"] != "empty"
            ]  # loads the islands non empty cities into ciudades

            # if we haven't scanned this island before,
            # save it and do nothing
            if islandId not in cities_before_per_island:
                cities_before_per_island[islandId] = cities_now.copy()
            else:
                cities_before = cities_before_per_island[islandId]

                # someone disappeared
                for city_before in cities_before:
                    if city_before["id"] not in [
                        city_now["id"] for city_now in cities_now
                    ]:
                        # we didn't find the city_before in the cities_now
                        msg = "The city {} of the player {} disappeared in {}:{}.\n{}-{} / S.M. lvl: {} / L.G. lvl: {}.".format(
                            city_before["name"],
                            city_before["Name"],
                            island["x"],
                            island["y"],
                            materials_names[int(island["tradegood"])],
                            island["wonderName"],
                            island["resourceLevel"],
                            island["tradegoodLevel"],
                        )
                        await sendToBot(session, msg)

                    if fights.lower() == "y":
                        for city_now in cities_now:
                            if city_now["id"] == city_before["id"]:
                                if (
                                    "infos" in city_now
                                    and "infos" not in city_before
                                    and "armyAction" in city_now["infos"]
                                    and city_now["infos"]["armyAction"] == "fight"
                                ):
                                    msg = "A fight started in the city {} of the player {} on island {} {}:{} {}".format(
                                        city_before["name"],
                                        city_before["Name"],
                                        materials_names[int(island["tradegood"])],
                                        island["x"],
                                        island["y"],
                                        island["name"],
                                    )
                                    await sendToBot(session, msg)
                                if (
                                    "infos" not in city_now
                                    and "infos" in city_before
                                    and "armyAction" in city_before["infos"]
                                    and city_before["infos"]["armyAction"] == "fight"
                                ):
                                    msg = "A fight stopped in the city {} of the player {} on island {} {}:{} {}".format(
                                        city_before["name"],
                                        city_before["Name"],
                                        materials_names[int(island["tradegood"])],
                                        island["x"],
                                        island["y"],
                                        island["name"],
                                    )
                                    await sendToBot(session, msg)

                # someone colonised
                for city_now in cities_now:
                    if city_now["id"] not in [
                        city_before["id"] for city_before in cities_before
                    ]:
                        # we didn't find the city_now in the cities_before
                        msg = "Player {} created a new city {} in {} {}:{} {}".format(
                            city_now["Name"],
                            city_now["name"],
                            materials_names[int(island["tradegood"])],
                            island["x"],
                            island["y"],
                            island["name"],
                        )
                        await sendToBot(session, msg)

                cities_before_per_island[islandId] = (
                    cities_now.copy()
                )  # update cities_before_per_island for the current island
        session.setStatus(checked_status(checked_coords))
        await wait(time * 60)


@configurator
async def searchForIslandSpaces(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : list
    """
    try:
        if await checkTelegramData(session) is False:
            return None

        mode = await tui_select(
            "Search for Island Spaces",
            [
                ("own", "Search all islands I have colonised"),
                ("custom", "Search a specific set of islands [X:Y]"),
            ],
            subtitle="Do you want to search for spaces on your islands or a specific set of islands?",
            allow_cancel=True,
            cancel_label="Back",
        )
        if mode is None:
            return None

        islandList = []
        added_coords = []
        if mode == "custom":
            while True:
                info = (
                    "Added islands: " + ", ".join(f"[{c}]" for c in added_coords)
                    if added_coords
                    else None
                )
                coords_form = await tui_form(
                    "Search for Island Spaces — Island Coordinates",
                    [
                        Field(
                            "x",
                            "Coordinate X",
                            kind="int",
                            required=True,
                            min_val=0,
                            max_val=100,
                        ),
                        Field(
                            "y",
                            "Coordinate Y",
                            kind="int",
                            required=True,
                            min_val=0,
                            max_val=100,
                        ),
                    ],
                    subtitle="Enter the coordinates [X:Y] of an island to monitor.",
                    info=info,
                    submit_label="Add Island",
                )
                if coords_form is None:
                    if not islandList:
                        return None
                    break

                coord_str = f"{coords_form['x']}:{coords_form['y']}"
                try:
                    island_id = str(await islandIdFromCoords(session, coord_str))
                except ValueError as err:
                    await tui_message(
                        "Search for Island Spaces",
                        str(err),
                        level="error",
                    )
                    continue

                if island_id not in islandList:
                    islandList.append(island_id)
                    added_coords.append(coord_str)

                add_more = await tui_confirm(
                    "Search for Island Spaces",
                    f"Added island [{coord_str}] ({len(islandList)} selected). Add another island?",
                    default=False,
                )
                if add_more is None:
                    return None
                if not add_more:
                    break

        check_time = await tui_input(
            "Search for Island Spaces",
            "Search interval (minutes)",
            subtitle="How frequently should the islands be searched in minutes? (minimum is 3)",
            digit=True,
            min_val=3,
        )
        if check_time is None:
            return None

        notify_fights = await tui_confirm(
            "Search for Island Spaces",
            "Do you wish to be notified when a fight breaks out and stops on a city on these islands?",
            default=False,
        )
        if notify_fights is None:
            return None
        fights = "y" if notify_fights else "n"

        target_desc = (
            "all colonised islands"
            if not islandList
            else ", ".join(f"[{c}]" for c in added_coords)
        )
        await tui_message(
            "Search for Island Spaces",
            f"I will search for changes on {target_desc} every {check_time} minutes "
            f"(fight notifications: {'on' if fights == 'y' else 'off'}).",
            level="success",
        )
    except KeyboardInterrupt:
        return None

    return {
        "session": session,
        "islandList": islandList,
        "time": check_time,
        "fights": fights,
    }

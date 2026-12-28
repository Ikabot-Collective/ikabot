#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import re

from ikabot.config import *
from ikabot.helpers.botComm import checkTelegramData, discordDataIsValidAsync, sendToBot
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import getIsland
from ikabot.helpers.pedirInfo import getIslandsIds
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asBool, asId, asInt, requireNotificationsAsync
from ikabot.helpers.tui import (
    Field,
    tui_form,
    tui_message,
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
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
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
    await requireNotificationsAsync(session)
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
        if not await discordDataIsValidAsync(session) and await checkTelegramData(session) is False:
            return None

        defaults = {
            "mode": "own",
            "x": "",
            "y": "",
            "add_another": False,
            "waiting_time": 20,
            "notify_fights": False,
        }
        subtitle = "Configure which islands to monitor, scan interval, and fight alerts."
        islandList = []
        added_coords = []

        while True:
            info_text = (
                "Added islands: " + ", ".join(f"[{c}]" for c in added_coords)
                if added_coords
                else None
            )
            form = await tui_form(
                "Search for Island Spaces",
                [
                    Field(
                        "mode",
                        "Island scope",
                        kind="select",
                        default=defaults["mode"],
                        choices=[
                            ("own", "All colonised islands"),
                            ("custom", "Custom island [X:Y]"),
                        ],
                    ),
                    Field(
                        "x",
                        "Coordinate X",
                        kind="int",
                        default=defaults["x"],
                        required=True,
                        min_val=0,
                        max_val=100,
                        indent=2,
                        visible_when=lambda v: v["mode"] == "custom",
                    ),
                    Field(
                        "y",
                        "Coordinate Y",
                        kind="int",
                        default=defaults["y"],
                        required=True,
                        min_val=0,
                        max_val=100,
                        indent=2,
                        visible_when=lambda v: v["mode"] == "custom",
                    ),
                    Field(
                        "add_another",
                        "Add another island",
                        kind="bool",
                        default=defaults["add_another"],
                        indent=2,
                        visible_when=lambda v: v["mode"] == "custom",
                        help_text="Add this island and enter another [X:Y] coordinate pair",
                    ),
                    Field(
                        "waiting_time",
                        "Search interval (minutes)",
                        kind="int",
                        default=defaults["waiting_time"],
                        required=True,
                        min_val=3,
                        help_text="Minutes between scans (minimum 3)",
                    ),
                    Field(
                        "notify_fights",
                        "Notify on fights",
                        kind="bool",
                        default=defaults["notify_fights"],
                        help_text="Alert when a fight starts or stops on monitored islands",
                    ),
                ],
                subtitle=subtitle,
                info=info_text,
                submit_label="Start Search",
            )
            if form is None:
                return None

            defaults = {
                "mode": form["mode"],
                "x": form["x"] if form["x"] is not None else "",
                "y": form["y"] if form["y"] is not None else "",
                "add_another": bool(form.get("add_another")),
                "waiting_time": form["waiting_time"],
                "notify_fights": bool(form["notify_fights"]),
            }

            if form["mode"] == "custom":
                coord_str = f"{form['x']}:{form['y']}"
                try:
                    island_id = str(await islandIdFromCoords(session, coord_str))
                except ValueError as err:
                    subtitle = f"Error: {err} — please correct coordinates and try again."
                    continue
                if island_id not in islandList:
                    islandList.append(island_id)
                    added_coords.append(coord_str)
                if form.get("add_another"):
                    defaults["x"] = ""
                    defaults["y"] = ""
                    defaults["add_another"] = False
                    subtitle = f"Added [{coord_str}]. Enter another island or uncheck 'Add another island' to start."
                    continue
            else:
                islandList = []
                added_coords = []
            break

        check_time = form["waiting_time"]
        fights = "y" if form["notify_fights"] else "n"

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

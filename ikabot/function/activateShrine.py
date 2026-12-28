#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import json
import re

from ikabot.config import *
from ikabot.helpers.getJson import *
from ikabot.helpers.pedirInfo import getIdsOfCities
from ikabot.helpers.resources import *
from ikabot.helpers.tui import (
    Field,
    tui_form,
    tui_message,
)
from ikabot.helpers.varios import *
from ikabot.helpers.botComm import *
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.taskConfig import asInt


async def findShrine(session):
    """Finding the city with Shrine and it's position
    Parameters
    ----------
    session : ikabot.web.session.Session

    Returns
    -------
    shrineCity[int], shrinePos[int]
    """
    cities_ids = (await getIdsOfCities(session))[0]
    for city_id in cities_ids:
        html = await session.get(city_url + city_id)
        city = getCity(html)
        for pos, building in enumerate(city["position"]):
            if building["building"] == "shrineOfOlympus":
                shrineCity = city_id
                shrinePos = pos
                return (
                    shrineCity,
                    shrinePos,
                )  # Return as soon as Shrine and it's position is found
    return None, None  # Return None if not found


def gods(godid):
    """Converts godid into it's respectable name
    Parameters
    ----------
    session : ikabot.web.session.Session
    godid : int
    """
    names = {
        1: "Pan",
        2: "Dionysus",
        3: "Tyche",
        4: "Plutus",
        5: "Theia",
        6: "Hephaestus",
    }
    return names.get(godid, None)


async def getFavor(session, cityid, pos):
    """Extracts the currentFavor amount from Ikariam
    Parameters
    ----------
    session : ikabot.web.session.Session
    cityid : int
    pos : int
    Returns
    -------
    favor[int]
    """
    try:
        fav_url = f"view=shrineOfOlympus&cityId={cityid}&position={pos}&activeTab=tabOverview&backgroundView=city&currentCityId={cityid}&templateView=shrineOfOlympus&actionRequest={actionRequest}&ajax=1"
        get_fav = await session.get(fav_url, noIndex=True)
        load_fav = json.loads(get_fav, strict=False)
        favor = load_fav[2][1]["currentFavor"]
        return favor
    except Exception as e:
        print(e)
        return 0


async def donateShrine(session, godid, cityid, pos, selected_gods):
    """Donates to the selected Gods and updates the task status accordingly
    Parameters
    ----------
    session : ikabot.web.session.Session
    godid : int
    cityid : int
    pos : int
    selected_gods : str
    """
    url = f"action=DonateFavorToGod&godId={godid}&position={pos}&backgroundView=city&currentCityId={cityid}&templateView=shrineOfOlympus&currentTab=tabOverview&actionRequest={actionRequest}&ajax=1"
    await session.post(url)
    current_favor = await getFavor(session, cityid, pos)
    last_donation_time = getDateTime()
    last_donation_status = f"Activated {selected_gods} @{last_donation_time}, current favor: {current_favor}"
    session.setStatus(last_donation_status)
    return current_favor, last_donation_time, last_donation_status


WAIT_TIME = 60 * 60 * 12  # 12 hours, WAIT_TIME*6 equals total shrine grace time of 72h


async def prepare_activateShrine(session, godids, mode, times=0, selected_gods=None, wait_time=WAIT_TIME):
    """Checks the config of an activateShrine task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    godids : list[int]
        gods from 1 (Pan) to 6 (Hephaestus)
    mode : int
        1 = a number of times in a row, 2 = every 70 hours, 3 = both
    times : int
        1 to 10, ignored in mode 2
    selected_gods : str
        built from godids
    wait_time : int

    Returns
    -------
    config : dict
    """
    if not isinstance(godids, (list, tuple)) or len(godids) == 0:
        raise ValueError("godids must be a list of gods from 1 (Pan) to 6 (Hephaestus), got {!r}".format(godids))
    godids = [asInt(godid, "godids", minimum=1, maximum=6) for godid in godids]
    mode = asInt(mode, "mode", minimum=1, maximum=3)
    times = 0 if mode == 2 else asInt(times, "times", minimum=1, maximum=10)
    if await findShrine(session) == (None, None):
        raise ValueError("none of your cities has the Shrine of Olympus")
    return {
        "godids": godids,
        "mode": mode,
        "times": times,
        "selected_gods": ", ".join(gods(godid) for godid in godids),
        "wait_time": asInt(wait_time, "wait_time", minimum=1),
    }


@task("activateShrine", prepare=prepare_activateShrine, prepare_in_menu=True)
async def do_it(session, godids, mode, times=0, selected_gods=None, wait_time=WAIT_TIME):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    godids : tuple[int]
    mode : int
    times : int
    selected_gods : str
    wait_time : int
    """
    if selected_gods is None:
        selected_gods = ", ".join(gods(godid) for godid in godids)
    last_donation_status = ""
    last_donation_time = ""
    current_favor = ""
    try:
        favor_needed = (
            len(godids) * 100
        )  # Calculate the required amount of favor to donate all selected gods at once
        shrineCity, shrinePos = await findShrine(session)
        if shrineCity is not None and shrinePos is not None:
            cityid, pos = shrineCity, shrinePos
        else:
            msg = "Shrine city or building position was not found."
            await sendToBot(session, msg)
            return

        if mode == 1 or mode == 3:
            for _ in range(times):
                favor = await getFavor(session, cityid, pos)
                while favor < favor_needed:
                    session.setStatus(
                        f"Not enough favor @{getDateTime()}, re-trying in 3h."
                    )
                    await asyncio.sleep(wait_time / 4)  # 12h / 4 = 3 hours
                    favor = await getFavor(session, cityid, pos)
                for godid in godids:
                    current_favor, last_donation_time, last_donation_status = await donateShrine(session, godid, cityid, pos, selected_gods)
                    await asyncio.sleep(2)

            if mode == 1:
                return
            mode = 2  # If mode is both, set mode for loop

        if mode == 2:
            while True:
                favor = await getFavor(session, cityid, pos)
                while favor < favor_needed:
                    session.setStatus(
                        f"Not enough favor @{getDateTime()}, re-trying in 3h."
                    )
                    await asyncio.sleep(wait_time / 4)  # 12h / 4 = 3 hours
                    favor = await getFavor(session, cityid, pos)
                for godid in godids:
                    current_favor, last_donation_time, last_donation_status = await donateShrine(session, godid, cityid, pos, selected_gods)
                    await asyncio.sleep(2)
                for i in range(6):  # 12h * 6 = 72 hours
                    await asyncio.sleep(wait_time)  # 12h
                    current_favor = await getFavor(session, cityid, pos)
                    last_donation_status = f"Activated {selected_gods} @{last_donation_time}, current favor: {current_favor}"
                    session.setStatus(
                        last_donation_status
                    )  # Update only current favor value in the task status message, activation/donation time remains

    except asyncio.CancelledError:
        raise
    except Exception as e:
        msg = f"Error in activateShrine:\n\n{e}"
        await sendToBot(session, msg)
        return


@configurator
async def activateShrine(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd : int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    wait_time = WAIT_TIME

    shrine_city, _shrine_pos = await findShrine(session)
    if shrine_city is None:
        await tui_message(
            "Activate Shrine of Olympus",
            "None of your cities has a Shrine of Olympus.",
            level="warning",
        )
        return None

    god_choices = [
        (1, "Pan (Wood)"),
        (2, "Dionysus (Wine)"),
        (3, "Tyche (Marble)"),
        (4, "Plutus (Gold)"),
        (5, "Theia (Crystal)"),
        (6, "Hephaestus (Sulphur)"),
    ]

    def _shrine_info(values):
        picked = values.get("gods") or []
        names = ", ".join(gods(g) for g in picked if gods(g)) or "None selected"
        favor = len(picked) * 100
        mode_val = values.get("mode")
        if mode_val == 2:
            sched = "Autonomously every 70h"
        elif mode_val == 3:
            t = values.get("times")
            sched = f"{t if t is not None else '?'}x now, then every 70h"
        else:
            t = values.get("times")
            sched = f"{t if t is not None else '?'}x in a row"
        return f"God(s): {names} ({favor} favor/run) | Schedule: {sched}"

    form = await tui_form(
        "Activate Shrine of Olympus",
        [
            Field(
                "gods",
                "God(s)",
                kind="multi_select",
                default=[],
                choices=god_choices,
                require_one=True,
                help_text="Toggle one or more gods with [Space] (100 favor each)",
            ),
            Field(
                "mode",
                "Activation mode",
                kind="select",
                default=2,
                choices=[
                    (1, "Specific number of times in a row"),
                    (2, "Autonomously every 70 hours"),
                    (3, "Both (run N times now, then every 70 hours)"),
                ],
            ),
            Field(
                "times",
                "Activation count",
                kind="int",
                default=1,
                required=True,
                min_val=1,
                max_val=10,
                indent=2,
                visible_when=lambda v: v.get("mode") in (1, 3),
                help_text="Number of times to activate (1-10)",
            ),
        ],
        subtitle="Select god(s) and activation schedule",
        info_fn=_shrine_info,
        submit_label="Schedule",
    )
    if form is None:
        return None

    godids = [int(g) for g in (form.get("gods") or [])]
    if not godids:
        return None
    mode = int(form["mode"])
    times = int(form["times"]) if mode in (1, 3) else 0
    selected_gods = ", ".join(gods(godid) for godid in godids)

    mode_desc = {
        1: f"{times} time(s) in a row",
        2: "autonomously every 70 hours",
        3: f"{times} time(s) now, then every 70 hours",
    }[mode]
    await tui_message(
        "Shrine Activation Scheduled",
        f"God(s): {selected_gods}\nSchedule: {mode_desc}",
        level="success",
    )

    return {
        "session": session,
        "godids": tuple(godids),
        "mode": mode,
        "times": times,
        "selected_gods": selected_gods,
        "wait_time": wait_time,
    }


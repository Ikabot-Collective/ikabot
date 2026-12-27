#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import json
import re
import time
import traceback

from ikabot.config import actionRequest
from ikabot.executor.context import get_current_task_id
from ikabot.function.vacationMode import activateVacationMode
from ikabot.helpers.botComm import (
    checkTelegramData,
    discordDataIsValidAsync,
    getUserResponse,
    sendToBot,
)
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asInt, requireNotificationsAsync
from ikabot.helpers.tui import tui_input, tui_message
from ikabot.helpers.varios import daysHoursMinutes


async def respondToAttack(session):
    """
    Parameters
    ---------
    session : ikabot.web.session.AsyncSession
    """

    # this allows the user to respond to an attack via telegram
    while True:
        start_time = time.time()
        responses = await getUserResponse(session)
        current_id = get_current_task_id()
        for response in responses:
            # the response should be in the form of:
            # <task_id>:<action number>
            rta = re.search(r"(\d+):?\s*(\d+)", response)
            if rta is None:
                continue

            task_id = int(rta.group(1))
            action = int(rta.group(2))

            # if the task id doesn't match, we ignore it
            if task_id != current_id:
                continue

            # currently just one action is supported
            if action == 1:
                # mv
                await activateVacationMode(session)
            else:
                await sendToBot(session, "Invalid command: {:d}".format(action))

        elapsed = time.time() - start_time
        await asyncio.sleep(max(0, 60 * 3 - elapsed))


def check_status(minutes, failed=False):
    """Returns the status shown in the process list after a check
    Parameters
    ----------
    minutes : int
    failed : bool

    Returns
    -------
    status : str
    """
    now = time.strftime("%H:%M")
    if failed:
        return "Every {} min, check failed at {}".format(minutes, now)
    return "Every {} min, last check {}".format(minutes, now)


async def prepare_alertAttacks(session, minutes=20):
    """Checks the config of an alertAttacks task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    minutes : int

    Returns
    -------
    config : dict
    """
    await requireNotificationsAsync(session)
    return {"minutes": asInt(minutes, "minutes", minimum=3)}


@task("alertAttacks", prepare=prepare_alertAttacks)
async def do_it(session, minutes=20):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    minutes : int
    """
    info = "\nI check for attacks every {:d} minutes\n".format(minutes)
    setInfoSignal(session, info)

    # this task lets the user react to an attack once the alert is sent
    responder_task = asyncio.create_task(respondToAttack(session))

    knownAttacks = []
    try:
        while True:
            start_time = time.time()
            # Catch errors inside the function to not exit for any reason.
            currentAttacks = []
            try:
                # get the militaryMovements
                html = await session.get()
                city_id = re.search(r"currentCityId:\s(\d+),", html).group(1)
                url = "view=militaryAdvisor&oldView=city&oldBackgroundView=city&backgroundView=city&currentCityId={}&actionRequest={}&ajax=1".format(
                    city_id, actionRequest
                )
                movements_response = await session.post(url)
                postdata = json.loads(movements_response, strict=False)
                militaryMovements = postdata[1][1][2]["viewScriptParams"][
                    "militaryAndFleetMovements"
                ]
                timeNow = int(postdata[0][1]["time"])

                for militaryMovement in [
                    mov for mov in militaryMovements if mov["isHostile"]
                ]:
                    event_id = militaryMovement["event"]["id"]
                    currentAttacks.append(event_id)
                    # if we already alerted this, do nothing
                    if event_id not in knownAttacks:
                        knownAttacks.append(event_id)

                        # get information about the attack
                        missionText = militaryMovement["event"]["missionText"]
                        origin = militaryMovement["origin"]
                        target = militaryMovement["target"]
                        amountTroops = militaryMovement["army"]["amount"]
                        amountFleets = militaryMovement["fleet"]["amount"]
                        timeLeft = int(militaryMovement["eventTime"]) - timeNow

                        # send alert
                        msg = "-- ALERT --\n"
                        msg += missionText + "\n"
                        msg += "from the city {} of {}\n".format(
                            origin["name"], origin["avatarName"]
                        )
                        msg += "a {}\n".format(target["name"])
                        msg += "{} units\n".format(amountTroops)
                        msg += "{} fleet\n".format(amountFleets)
                        msg += "arrival in: {}\n".format(daysHoursMinutes(timeLeft))
                        msg += "If you want to put the account in vacation mode send:\n"
                        msg += "{:d}:1".format(get_current_task_id())
                        await sendToBot(session, msg)

                session.setStatus(check_status(minutes))
            except Exception as e:
                if type(e).__name__ == "SessionExpiredError":
                    raise
                info = "\nI check for attacks every {:d} minutes\n".format(minutes)
                msg = "Error in:\n{}\nCause:\n{}".format(info, traceback.format_exc())
                await sendToBot(session, msg)
                session.setStatus(check_status(minutes, failed=True))

            # remove old attacks from knownAttacks
            for event_id in list(knownAttacks):
                if event_id not in currentAttacks:
                    knownAttacks.remove(event_id)

            elapsed = time.time() - start_time
            await asyncio.sleep(max(0, minutes * 60 - elapsed))
    finally:
        responder_task.cancel()
        try:
            await responder_task
        except asyncio.CancelledError:
            pass


@configurator
async def alertAttacks(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : list
    """
    if not await discordDataIsValidAsync(session) and await checkTelegramData(session) is False:
        return None

    default = 20
    minutes = await tui_input(
        "Alert Attacks",
        "Check interval (minutes)",
        subtitle="How often should Ikabot check for incoming hostile movements?",
        default=default,
        digit=True,
        min_val=3,
    )
    if minutes is None:
        return None

    await tui_message(
        "Alert Attacks",
        "I will check for attacks every {:d} minutes.".format(minutes),
        level="success",
    )
    return {"session": session, "minutes": minutes}


#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import re

from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import read


async def activateVacationMode(session):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession

    Returns
    -------
    activated : bool
        False if the game is still serving the account normally afterwards
    """
    html = await session.get()
    city = getCity(html)
    token = re.search(r'actionRequest"?:\s*"(.*?)"', html).group(1)

    payload = {
        "action": "ActivateVacationMode",
        "actionRequest": token,
        "backgroundView": "city",
        "currentCityId": city["id"],
        "templateView": "options_umod_confirm",
        "ajax": "1",
    }
    # Going on vacation logs the account out, and session.post() takes being
    # sent back to the lobby as the session being taken over. Send it via
    # session.raw_request() without following redirects so both real Sessions
    # and ProxySessions work cleanly without triggering session expiry shutdown.
    response = await session.raw_request(
        "POST",
        "",
        payload=payload,
        allow_redirects=False,
    )

    # the action used up the token, don't let other tasks reuse it
    sessionData = session.getSessionData()
    if inspect.isawaitable(sessionData):
        sessionData = await sessionData
    if sessionData.pop("actionRequestToken", None) is not None:
        sessionData.pop("shared", None)
        set_res = session.setSessionData(sessionData)
        if inspect.isawaitable(set_res):
            await set_res

    if "nologin_umod" in response.text:
        return True
    check = await session.raw_request(
        "GET",
        "",
        allow_redirects=False,
    )
    if "nologin_umod" in check.text:
        return True
    # a normal game page means the account is still logged in
    return re.search(r'actionRequest"?:\s*"(.*?)"', check.text) is None


@configurator
async def vacationMode(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : list
    """
    banner()
    print("Activate vacation mode? [Y/n]")
    rta = read(values=["y", "Y", "n", "N", ""])
    if rta.lower() == "n":
        return

    if await activateVacationMode(session):
        print("Vacation mode has been activated.")
    else:
        print("The game did not activate vacation mode.")
    enter()

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import re

import ikabot.config as config
from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import read


def activateVacationMode(session):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session

    Returns
    -------
    activated : bool
        False if the game is still serving the account normally afterwards
    """
    html = session.get()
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
    # sent back to the lobby as the session being taken over and closes all of
    # ikabot (menu and running tasks). Send it through the underlying requests
    # session instead, without following redirects.
    response = session.s.post(
        session.urlBase,
        data=payload,
        verify=config.do_ssl_verify,
        timeout=300,
        allow_redirects=False,
    )

    # the action used up the token, don't let other processes reuse it
    sessionData = session.getSessionData()
    if sessionData.pop("actionRequestToken", None) is not None:
        sessionData.pop("shared", None)
        session.setSessionData(sessionData)

    if "nologin_umod" in response.text:
        return True
    check = session.s.get(
        session.urlBase,
        verify=config.do_ssl_verify,
        timeout=300,
        allow_redirects=False,
    )
    if "nologin_umod" in check.text:
        return True
    # a normal game page means the account is still logged in
    return re.search(r'actionRequest"?:\s*"(.*?)"', check.text) is None


@configurator
def vacationMode(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    banner()
    print("Activate vacation mode? [Y/n]")
    rta = read(values=["y", "Y", "n", "N", ""])
    if rta.lower() == "n":
        return

    if activateVacationMode(session):
        print("Vacation mode has been activated.")
    else:
        print("The game did not activate vacation mode.")
    enter()

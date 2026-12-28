#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import re


async def getAvailableShips(session):
    """Function that returns the total number of free (available) ships
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    ships : int
        number of currently available ships
    """
    html = await session.get()
    return int(re.search(r'GlobalMenu_freeTransporters">(\d+)<', html).group(1))


async def getTotalShips(session):
    """Function that returns the total number of ships, regardless of if they're available or not
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    ships : int
        total number of ships the player has
    """
    html = await session.get()
    return int(re.search(r'maxTransporters">(\d+)<', html).group(1))


async def getAvailableFreighters(session):
    """Function that returns the total number of free (available) ships
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    ships : int
        number of currently available ships
    """
    html = await session.get()
    return int(re.search(r'GlobalMenu_freeFreighters">(\d+)<', html).group(1))


async def getTotalFreighters(session):
    """Function that returns the total number of ships, regardless of if they're available or not
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    ships : int
        total number of ships the player has
    """
    html = await session.get()
    return int(re.search(r'maxFreighters">(\d+)<', html).group(1))

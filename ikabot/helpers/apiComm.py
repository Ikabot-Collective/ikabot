#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio

import httpx

from ikabot.config import *
from ikabot.helpers.dns import getAddress


async def getNewBlackBoxToken(session):
    """This function returns a newly generated blackbox token from the API
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    token : str
        blackbox token
    """
    address = (await asyncio.to_thread(getAddress, publicAPIServerDomain)) + "/v1/token"
    user_agent = (
        getattr(session, "api_user_agent", None)
        or getattr(session, "user_agent", None)
        or user_agents[0]
    )
    params = {
        "user_agent": user_agent,
        "locale": getattr(session, "locale", None) or IKABOT_LOCALE,
        "timezone_id": getattr(session, "timezone_id", None) or IKABOT_TIMEZONE_ID,
    }
    timeout = httpx.Timeout(
        float(blackboxTokenTimeout[1]),
        connect=float(blackboxTokenTimeout[0]),
    )
    try:
        async with httpx.AsyncClient(
            verify=do_ssl_verify, timeout=timeout, follow_redirects=True
        ) as client:
            response = await client.get(address, params=params)
            if response.status_code in [400, 422]:
                fallback_params = {"user_agent": user_agent}
                response = await client.get(address, params=fallback_params)
    except httpx.ConnectTimeout as exc:
        raise Exception(
            "The connection to the token API timed out after {}s".format(
                blackboxTokenTimeout[0]
            )
        ) from exc
    except httpx.ReadTimeout as exc:
        raise Exception(
            "The token API did not respond within {}s".format(blackboxTokenTimeout[1])
        ) from exc
    assert response.status_code == 200, (
        "API response code is not OK: "
        + str(response.status_code)
        + "\n"
        + response.text
    )
    data = response.json()
    if isinstance(data, dict):
        if data.get("status") == "error":
            raise Exception(data["message"])
        raise Exception("Unexpected API response: " + str(data))
    return "tra:" + data.replace("tra:", "")


async def solveLobbyPowCaptcha(session, challenge_id, script):
    """Ask the API to solve Gameforge's browser-based gf-pow-captcha challenge.

    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    challenge_id : str
        The challenge identifier returned by the lobby login response
    script : str
        The challenge script URL returned by challenge.gameforge.com

    Returns
    -------
    bool
        True when Gameforge accepted the browser check
    """
    address = (
        await asyncio.to_thread(getAddress, publicAPIServerDomain)
    ) + "/v1/challenge/pow"
    payload = {
        "challenge_id": challenge_id,
        "script": script,
        "locale": session.locale,
        "timezone_id": session.timezone_id,
    }
    timeout = httpx.Timeout(
        float(lobbyChallengeTimeout[1]),
        connect=float(lobbyChallengeTimeout[0]),
    )
    try:
        async with httpx.AsyncClient(
            verify=do_ssl_verify, timeout=timeout, follow_redirects=True
        ) as client:
            response = await client.post(address, json=payload)
    except httpx.ConnectTimeout as exc:
        raise Exception(
            "The connection to the challenge API timed out after {}s".format(
                lobbyChallengeTimeout[0]
            )
        ) from exc
    except httpx.ReadTimeout as exc:
        raise Exception(
            "The challenge API did not respond within {}s".format(
                lobbyChallengeTimeout[1]
            )
        ) from exc

    if response.status_code == 404:
        raise Exception(
            "The configured Ikabot API does not support gf-pow-captcha (HTTP 404). "
            "Update or self-host IkabotAPI."
        )
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code != 200:
        message = (
            "The challenge API could not solve the Gameforge verification "
            "(HTTP {})".format(response.status_code)
        )
        detail = data.get("detail") if isinstance(data, dict) else None
        if isinstance(detail, str) and detail and challenge_id not in detail:
            message += ": " + detail
        raise Exception(message)
    if not isinstance(data, dict) or data.get("status") != "solved":
        raise Exception("Unexpected response from the challenge API")
    return True


async def getPiratesCaptchaSolution(session, image):
    """This function returns the solution of the pirates captcha
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    image : bytes
        the image to be solved

    Returns
    -------
    solution : str
        solution of the captcha
    """
    address = (
        await asyncio.to_thread(getAddress, publicAPIServerDomain)
    ) + "/v1/decaptcha/pirate"
    files = {"image": image}
    timeout = httpx.Timeout(900.0, connect=30.0)
    async with httpx.AsyncClient(
        verify=do_ssl_verify, timeout=timeout, follow_redirects=True
    ) as client:
        response = await client.post(address, files=files)
    assert response.status_code == 200, (
        "API response code is not OK: "
        + str(response.status_code)
        + "\n"
        + response.text
    )
    data = response.json()
    if isinstance(data, dict) and data.get("status") == "error":
        raise Exception(data["message"])
    return data

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import traceback

from requests import get, post
from requests.exceptions import ConnectTimeout, ReadTimeout

from ikabot.config import *
from ikabot.helpers.dns import getAddress


def getNewBlackBoxToken(session):
    """This function returns a newly generated blackbox token from the API
    Parameters
    ----------
    session : ikabot.web.session.Session
        Session object

    Returns
    -------
    token : str
        blackbox token
    """
    address = getAddress(publicAPIServerDomain) + "/v1/token"
    user_agent = getattr(session, "api_user_agent", None) or session.user_agent
    params = {
        "user_agent": user_agent,
        "locale": session.locale,
        "timezone_id": session.timezone_id,
    }
    try:
        response = get(
            address, params=params, verify=do_ssl_verify, timeout=blackboxTokenTimeout
        )
        if response.status_code in [400, 422]:
            fallback_params = {"user_agent": user_agent}
            response = get(
                address,
                params=fallback_params,
                verify=do_ssl_verify,
                timeout=blackboxTokenTimeout,
            )
    except ConnectTimeout as exc:
        raise Exception(
            "The connection to the token API timed out after {}s".format(
                blackboxTokenTimeout[0]
            )
        ) from exc
    except ReadTimeout as exc:
        raise Exception(
            "The token API did not respond within {}s".format(blackboxTokenTimeout[1])
        ) from exc
    assert response.status_code == 200, (
        "API response code is not OK: "
        + str(response.status_code)
        + "\n"
        + response.text
    )
    response = response.json()
    if isinstance(response, dict):
        if response.get("status") == "error":
            raise Exception(response["message"])
        raise Exception("Unexpected API response: " + str(response))
    return "tra:" + response.replace("tra:", "")


def solveLobbyPowCaptcha(session, challenge_id, script):
    """Ask the API to solve Gameforge's browser-based gf-pow-captcha challenge.

    Parameters
    ----------
    session : ikabot.web.session.Session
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
    address = getAddress(publicAPIServerDomain) + "/v1/challenge/pow"
    payload = {
        "challenge_id": challenge_id,
        "script": script,
        "locale": session.locale,
        "timezone_id": session.timezone_id,
    }
    try:
        response = post(
            address,
            json=payload,
            verify=do_ssl_verify,
            timeout=lobbyChallengeTimeout,
        )
    except ConnectTimeout as exc:
        raise Exception(
            "The connection to the challenge API timed out after {}s".format(
                lobbyChallengeTimeout[0]
            )
        ) from exc
    except ReadTimeout as exc:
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
    if response.status_code != 200:
        detail = None
        try:
            data = response.json()
            if isinstance(data, dict):
                detail = data.get("detail")
        except ValueError:
            detail = None
        message = (
            "The challenge API could not solve the Gameforge verification "
            "(HTTP {})".format(response.status_code)
        )
        if (
            isinstance(detail, str)
            and detail
            and challenge_id not in detail
        ):
            message += ": " + detail
        raise Exception(message)

    try:
        data = response.json()
    except ValueError:
        raise Exception("Unexpected response from the challenge API") from None
    if not isinstance(data, dict) or data.get("status") != "solved":
        raise Exception("Unexpected response from the challenge API")
    return True


def getPiratesCaptchaSolution(session, image):
    """This function returns the solution of the pirates captcha
    Parameters
    ----------
    session : ikabot.web.session.Session
        Session object
    image : bytes
        the image to be solved

    Returns
    -------
    solution : str
        solution of the captcha
    """
    address = getAddress(publicAPIServerDomain) + "/v1/decaptcha/pirate"
    files = {"image": image}
    response = post(address, files=files, verify=do_ssl_verify, timeout=900)
    assert response.status_code == 200, (
        "API response code is not OK: "
        + str(response.status_code)
        + "\n"
        + response.text
    )
    response = response.json()
    if "status" in response and response["status"] == "error":
        raise Exception(response["message"])
    return response

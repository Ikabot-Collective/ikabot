#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import base64
import inspect
import json
import re
import sys
import time
import traceback

import httpx

from ikabot.config import *
from ikabot.helpers.botComm import getUserResponse, sendToBot
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import bcolors
from ikabot.helpers.pedirInfo import getIdsOfCities
from ikabot.helpers.process import updateProcessListAsync
from ikabot.helpers.tui import Field, tui_form, tui_message
from ikabot.helpers.varios import timeStringToSec, wait
from ikabot.helpers.apiComm import getPiratesCaptchaSolution

try:
    from ikabot.helpers.piratesDecaptcha import get_captcha_string
    LOCAL_DECAPTCHA = True
except Exception:
    LOCAL_DECAPTCHA = False

try:
    from ikabot.helpers.logging import getLogger
    _logger = getLogger(__name__)
except Exception:
    import logging
    _logger = logging.getLogger(__name__)


from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.taskConfig import asBool, asId, asInt

def isHourInRange(hour, start, end):
    """Inclusive hour range, supports ranges that cross midnight (e.g. 19 till 9)."""
    if start <= end:
        return start <= hour <= end
    return hour >= start or hour <= end


def getScheduledMission(dayStart, dayEnd, nightStart, nightEnd, dayChoice, nightChoice):
    """Returns the mission for the current hour, or None if it is outside both ranges."""
    hour = time.localtime().tm_hour
    if isHourInRange(hour, dayStart, dayEnd):
        return dayChoice
    if isHourInRange(hour, nightStart, nightEnd):
        return nightChoice
    return None


def getSecondsUntilNextRange(dayStart, nightStart):
    now = time.localtime()
    hours = min((start - now.tm_hour) % 24 or 24 for start in (dayStart, nightStart))
    return hours * 3600 - now.tm_min * 60 - now.tm_sec


def extract_captcha_image(html):
    """Extract the pirates captcha PNG bytes from the capture response.

    The captcha image is now embedded by the game as a base64 data URI
    (js_captchaImage.src) inside the JSON response of the capture request,
    instead of being served on a separate createCaptcha endpoint.
    """
    if not isinstance(html, str):
        return None

    # Prefer parsing the JSON response, which unescapes everything for us.
    try:
        data = json.loads(html)
    except Exception:
        data = None
    if isinstance(data, list):
        for command, payload in data:
            if command == "updateTemplateData" and isinstance(payload, dict):
                image = payload.get("js_captchaImage")
                if isinstance(image, dict) and isinstance(image.get("src"), str):
                    match = re.search(
                        r"data:image/png;base64,([A-Za-z0-9+/=]+)", image["src"]
                    )
                    if match:
                        return base64.b64decode(match.group(1))

    # Fallback: parse the base64 straight out of the raw (JSON-escaped) html.
    match = re.search(r"base64,([A-Za-z0-9+/=\\\\]+)", html)
    if match:
        b64 = match.group(1).replace("\\/", "/").replace("\n", "").replace("\r", "")
        try:
            return base64.b64decode(b64)
        except Exception:
            return None
    return None

async def running_autoPirate(session):
    """Returns the autoPirate task this account has running, or None"""
    for process in await updateProcessListAsync(session):
        if process["action"] == "autoPirate":
            return process
    return None


async def prepare_autoPirate(
    session,
    pirateCount,
    pirateSchedule=False,
    pirateMissionChoice=None,
    pirateMissionDayChoice=None,
    pirateMissionNightChoice=None,
    dayStart=10,
    dayEnd=18,
    nightStart=19,
    nightEnd=9,
    autoConvert="n",
    convertPerMission=0,
    maxRandomWaitingTime=0,
    piracyCities=None,
):
    """Checks the config of an autoPirate task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    pirateCount : int
        number of missions
    pirateSchedule : bool
        True does pirateMissionDayChoice between dayStart and dayEnd and
        pirateMissionNightChoice between nightStart and nightEnd
    pirateMissionChoice : int
        mission 1 (2m 30s) to 9 (16h), used without a schedule
    autoConvert : bool or str
    convertPerMission : int or "all"
    maxRandomWaitingTime : int
        extra random seconds between missions
    piracyCities : list
        only the first city's id is used, as the city to try first

    Returns
    -------
    config : dict
    """
    pirateSchedule = asBool(pirateSchedule, "pirateSchedule")
    config = {
        "pirateCount": asInt(pirateCount, "pirateCount", minimum=1),
        "pirateSchedule": pirateSchedule,
        "pirateMissionChoice": None,
        "pirateMissionDayChoice": None,
        "pirateMissionNightChoice": None,
        # without a schedule the hours are not used: None, as the menu saves them
        "dayStart": None,
        "dayEnd": None,
        "nightStart": None,
        "nightEnd": None,
        "autoConvert": "y" if asBool(autoConvert, "autoConvert") else "n",
        "maxRandomWaitingTime": asInt(maxRandomWaitingTime, "maxRandomWaitingTime", minimum=0),
    }
    if pirateSchedule:
        hours = {"dayStart": dayStart, "dayEnd": dayEnd, "nightStart": nightStart, "nightEnd": nightEnd}
        default_hours = {"dayStart": 10, "dayEnd": 18, "nightStart": 19, "nightEnd": 9}
        for key, value in hours.items():
            config[key] = asInt(default_hours[key] if value is None else value, key, minimum=0, maximum=23)
        config["pirateMissionDayChoice"] = asInt(pirateMissionDayChoice, "pirateMissionDayChoice", minimum=1, maximum=9)
        config["pirateMissionNightChoice"] = asInt(pirateMissionNightChoice, "pirateMissionNightChoice", minimum=1, maximum=9)
        missions = [config["pirateMissionDayChoice"], config["pirateMissionNightChoice"]]
    else:
        config["pirateMissionChoice"] = asInt(pirateMissionChoice, "pirateMissionChoice", minimum=1, maximum=9)
        missions = [config["pirateMissionChoice"]]
    if str(convertPerMission).strip().lower() == "all":
        config["convertPerMission"] = "all"
    else:
        config["convertPerMission"] = asInt(convertPerMission, "convertPerMission", minimum=0)

    # missions are shared by the whole account: a second task would wait for the first one's
    # missions and then race it for the fortress (scoped strictly to session's account_key)
    running = await running_autoPirate(session)
    if running:
        raise ValueError("autoPirate is already running for this account (pid {})".format(running["pid"]))

    # the hardest mission needs the highest fortress level
    piracy_cities = await getPiracyCities(session, max(missions))
    if not piracy_cities:
        raise ValueError("none of your cities has a pirate fortress able to do mission {}".format(max(missions)))
    if piracyCities is not None:
        if not isinstance(piracyCities, (list, tuple)):
            raise ValueError("piracyCities must be a list of city ids or objects, got {!r}".format(piracyCities))
        first_city = piracyCities[0] if piracyCities else piracy_cities[0]
    else:
        first_city = piracy_cities[0]
    first_city_id = asId(first_city.get("id") if isinstance(first_city, dict) else first_city, "piracyCities")
    # the task only reads the first city's id: keep the saved config small
    config["piracyCities"] = [{"id": first_city_id}]
    return config


@task("autoPirate", prepare=prepare_autoPirate, prepare_in_menu=True)
async def do_pirate_missions(
    session,
    pirateCount,
    pirateSchedule=False,
    pirateMissionChoice=None,
    pirateMissionDayChoice=None,
    pirateMissionNightChoice=None,
    dayStart=10,
    dayEnd=18,
    nightStart=19,
    nightEnd=9,
    autoConvert="n",
    convertPerMission=0,
    maxRandomWaitingTime=0,
    piracyCities=None,
):
    cachedCityId = piracyCities[0]["id"] if piracyCities else None
    while pirateCount > 0:
        session.setStatus("Pirating for " + str(pirateCount) + " more runs")
        if pirateSchedule == True:
            pirateMissionChoice = getScheduledMission(
                dayStart, dayEnd, nightStart, nightEnd,
                pirateMissionDayChoice, pirateMissionNightChoice,
            )
            if pirateMissionChoice is None:
                session.setStatus("Outside of scheduled hours, waiting for the next range")
                await wait(getSecondsUntilNextRange(dayStart, nightStart))
                continue
        pirateCount -= 1
        # try the last used fortress city first, fall back to a full scan if it's gone
        cachedCity = (
            await getPiracyCityById(session, cachedCityId, pirateMissionChoice)
            if cachedCityId is not None
            else None
        )
        if cachedCity is not None:
            piracyCities = [cachedCity]
        else:
            piracyCities = await getPiracyCities(session, pirateMissionChoice)
            if piracyCities == []:
                raise Exception(
                    "No city with pirate fortress capable of executing selected mission"
                )
        cachedCityId = piracyCities[0]["id"]
        html = await session.post(
            city_url + str(piracyCities[0]["id"])
        )  # this is needed because for some reason you need to look at the town where you are sending a request from in the line below, before you send that request
        if (
            '"showPirateFortressShip":0' in html
        ):  # this is in case the user has manually run a capture run, in that case, there is no need to wait 150secs instead we can check every 5
            url = "view=pirateFortress&cityId={}&position=17&backgroundView=city&currentCityId={}&actionRequest={}&ajax=1".format(
                piracyCities[0]["id"], piracyCities[0]["id"], actionRequest
            )
            html = await session.post(url)
            await wait(getCurrentMissionWaitingTime(html), maxRandomWaitingTime)
            pirateCount += 1  # don't count this as an iteration of the loop
            continue

        url = "action=PiracyScreen&function=capture&buildingLevel={0}&view=pirateFortress&cityId={1}&position=17&activeTab=tabBootyQuest&backgroundView=city&currentCityId={1}&templateView=pirateFortress&actionRequest={2}&ajax=1".format(
            piracyMissionToBuildingLevel[pirateMissionChoice],
            piracyCities[0]["id"],
            actionRequest,
        )
        html = await session.post(url)

        if (
            "function=createCaptcha" in html or "js_captchaImage" in html
        ):
            try:
                for i in range(20):
                    session.setStatus("Resolving captcha " + str(i) + "/20")
                    if i == 19:
                        msg = "Failed to resolve captcha too many times, autoPirate has been terminated."
                        await sendToBot(session, msg)
                        raise Exception("Failed to resolve captcha too many times")
                    picture = extract_captcha_image(html)
                    if picture is None:
                        picture = (
                            await session.get(
                                "action=Options&function=createCaptcha",
                                fullResponse=True,
                            )
                        ).content
                    captcha = await resolveCaptcha(session, picture)
                    if captcha == "Error":
                        session.setStatus("Retrying captcha " + str(i + 1) + "/20")
                        # The captcha could not be solved (local solver failed
                        # or the remote API rejected the image). Wait a moment
                        # and trigger a fresh capture request so we get a brand
                        # new captcha (or restore the fortress context) instead
                        # of re-trying against the same stale HTML.
                        await asyncio.sleep(5)
                        url = "action=PiracyScreen&function=capture&buildingLevel={0}&view=pirateFortress&cityId={1}&position=17&activeTab=tabBootyQuest&backgroundView=city&currentCityId={1}&templateView=pirateFortress&actionRequest={2}&ajax=1".format(
                            piracyMissionToBuildingLevel[pirateMissionChoice],
                            piracyCities[0]["id"],
                            actionRequest,
                        )
                        html = await session.post(url)
                        if not (
                            "function=createCaptcha" in html
                            or "js_captchaImage" in html
                        ):
                            # the fortress is gone/not asking us for a captcha
                            # anymore; let the outer logic decide what to do
                            break
                        continue
                    session.setStatus("Got captcha: " + captcha)
                    await session.post(city_url + str(piracyCities[0]["id"]))
                    params = {
                        "action": "PiracyScreen",
                        "function": "capture",
                        "cityId": piracyCities[0]["id"],
                        "position": "17",
                        "captchaNeeded": "1",
                        "buildingLevel": str(
                            piracyMissionToBuildingLevel[pirateMissionChoice]
                        ),
                        "captcha": captcha,
                        "activeTab": "tabBootyQuest",
                        "backgroundView": "city",
                        "currentCityId": piracyCities[0]["id"],
                        "templateView": "pirateFortress",
                        "actionRequest": actionRequest,
                        "ajax": "1",
                    }
                    html = await session.post(params=params, noIndex=True)
                    if (
                        '"showPirateFortressShip":1' in html
                    ):  # if this is true, then the crew is still in the town, that means that the request didn't succeed
                        await asyncio.sleep(5)
                        continue
                    break
            except Exception as e:
                if type(e).__name__ == "SessionExpiredError":
                    raise
                info = ""
                msg = "Error in:\n{}\nCause:\n{}".format(
                    info, traceback.format_exc()
                )
                await sendToBot(session, msg)
                break
        if autoConvert.lower() == "y":
            await convertCapturePoints(session, piracyCities, convertPerMission)
        await wait(piracyMissionWaitingTime[pirateMissionChoice], maxRandomWaitingTime)

PIRATE_MISSION_CHOICES = [
    (1, "2m 30s  (Fortress lvl 1)"),
    (2, "7m 30s  (Fortress lvl 3)"),
    (3, "15m     (Fortress lvl 5)"),
    (4, "30m     (Fortress lvl 7)"),
    (5, "1h      (Fortress lvl 9)"),
    (6, "2h      (Fortress lvl 11)"),
    (7, "4h      (Fortress lvl 13)"),
    (8, "8h      (Fortress lvl 15)"),
    (9, "16h     (Fortress lvl 17)"),
]


_PIRATE_ALL_RUNS = 999999


def _validate_pirate_count(val):
    raw = str(val or "").strip()
    if raw.lower() == "all":
        return None
    if raw.isascii() and raw.isdigit() and int(raw) >= 1:
        return None
    return "Enter a positive integer (>= 1) or 'all'."


def _validate_convert_points(val):
    raw = str(val or "").strip()
    if raw.lower() == "all":
        return None
    if raw.isascii() and raw.isdigit() and int(raw) >= 0:
        return None
    return "Enter a non-negative integer or 'all'."


@configurator
async def autoPirate(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    if not (PIRATE_DECAPTCHA_LOCAL and LOCAL_DECAPTCHA):
        decaptcha_info = (
            f"{bcolors.WARNING}WARNING: USING THIS FEATURE WILL EXPOSE YOUR IP ADDRESS TO A THIRD PARTY FOR CAPTCHA SOLVING{bcolors.ENDC}\n"
            "TIP: Run `pip install onnxruntime` to solve captchas locally (unavailable on Windows precompiled binary)."
        )
    else:
        decaptcha_info = f"{bcolors.GREEN}[SUCCESS]{bcolors.ENDC} You are using local decaptcha!"

    running = await running_autoPirate(session)
    if running:
        await tui_message(
            "Auto Pirate",
            "autoPirate is already running for this account (Task ID: {}).".format(running["pid"]),
            level="warning",
        )
        return None

    initial_fortresses = await getPiracyCities(session, 1)
    if not initial_fortresses:
        await tui_message(
            "Auto Pirate",
            "You do not have any city with a pirate fortress capable of executing this mission!",
            level="error",
        )
        return None

    fortress_names = ", ".join(
        str(c.get("name", c["id"])) for c in initial_fortresses
    )
    info_banner = f"{decaptcha_info}\nPirate fortress city: {fortress_names}"

    form = await tui_form(
        "Auto Pirate",
        [
            Field(
                "pirateCount",
                "Capture runs (number or 'all')",
                kind="text",
                default="",
                required=True,
                validator=_validate_pirate_count,
                help_text="Number of capture runs (>= 1) or 'all' for continuous pirating",
            ),
            Field(
                "use_schedule",
                "Use scheduled missions",
                kind="bool",
                default=False,
                help_text="Run separate daytime and nighttime missions on a schedule",
            ),
            Field(
                "mission",
                "Piracy mission",
                kind="select",
                default=1,
                choices=PIRATE_MISSION_CHOICES,
                indent=2,
                visible_when=lambda v: not v["use_schedule"],
            ),
            Field(
                "pirateMissionDayChoice",
                "Daytime mission",
                kind="select",
                default=1,
                choices=PIRATE_MISSION_CHOICES,
                indent=2,
                visible_when=lambda v: v["use_schedule"],
            ),
            Field(
                "dayStart",
                "Daytime from (hour)",
                kind="int",
                default=10,
                required=True,
                min_val=0,
                max_val=23,
                indent=2,
                visible_when=lambda v: v["use_schedule"],
            ),
            Field(
                "dayEnd",
                "Daytime till (hour)",
                kind="int",
                default=18,
                required=True,
                min_val=0,
                max_val=23,
                indent=2,
                visible_when=lambda v: v["use_schedule"],
            ),
            Field(
                "pirateMissionNightChoice",
                "Nighttime mission",
                kind="select",
                default=5,
                choices=PIRATE_MISSION_CHOICES,
                indent=2,
                visible_when=lambda v: v["use_schedule"],
            ),
            Field(
                "nightStart",
                "Nighttime from (hour)",
                kind="int",
                default=19,
                required=True,
                min_val=0,
                max_val=23,
                indent=2,
                visible_when=lambda v: v["use_schedule"],
            ),
            Field(
                "nightEnd",
                "Nighttime till (hour)",
                kind="int",
                default=9,
                required=True,
                min_val=0,
                max_val=23,
                indent=2,
                visible_when=lambda v: v["use_schedule"],
            ),
            Field(
                "auto_convert",
                "Auto-convert capture points",
                kind="bool",
                default=False,
                help_text="Automatically convert capture points into crew strength",
            ),
            Field(
                "convertPerMission",
                "Points per mission (or 'all')",
                kind="text",
                default="all",
                required=True,
                validator=_validate_convert_points,
                indent=2,
                visible_when=lambda v: v["auto_convert"],
                help_text="Points to convert after each mission, or 'all'",
            ),
            Field(
                "random_wait",
                "Randomize wait times",
                kind="bool",
                default=False,
                help_text="Add random extra delay between capture runs",
            ),
            Field(
                "maxRandomWaitingTime",
                "Max random delay (sec)",
                kind="int",
                default=30,
                required=True,
                min_val=0,
                indent=2,
                visible_when=lambda v: v["random_wait"],
                help_text="Maximum additional random wait in seconds",
            ),
        ],
        subtitle="Configure pirate capture runs, mission schedule, conversion, and delays.",
        info=info_banner,
        submit_label="Start Auto Pirate",
    )
    if form is None:
        return None

    raw_count = str(form["pirateCount"]).strip()
    pirateCount = _PIRATE_ALL_RUNS if raw_count.lower() == "all" else int(raw_count)
    pirateSchedule = bool(form["use_schedule"])
    autoConvert = "y" if form["auto_convert"] else "n"
    maxRandomWaitingTime = int(form["maxRandomWaitingTime"]) if form["random_wait"] else 0

    pirateMissionDayChoice = None
    pirateMissionNightChoice = None
    dayStart = None
    dayEnd = None
    nightStart = None
    nightEnd = None
    pirateMissionChoice = None

    if pirateSchedule:
        pirateMissionDayChoice = form["pirateMissionDayChoice"]
        dayStart = form["dayStart"]
        dayEnd = form["dayEnd"]
        pirateMissionNightChoice = form["pirateMissionNightChoice"]
        nightStart = form["nightStart"]
        nightEnd = form["nightEnd"]
        pirateMissionChoice = getScheduledMission(
            dayStart,
            dayEnd,
            nightStart,
            nightEnd,
            pirateMissionDayChoice,
            pirateMissionNightChoice,
        )
        if pirateMissionChoice is None:
            pirateMissionChoice = pirateMissionDayChoice
    else:
        pirateMissionChoice = form["mission"]

    convertPerMission = 0
    if autoConvert == "y":
        raw_conv = str(form["convertPerMission"]).strip()
        convertPerMission = "all" if raw_conv.lower() == "all" else int(raw_conv)

    required_mission = (
        max(pirateMissionDayChoice, pirateMissionNightChoice)
        if pirateSchedule
        else pirateMissionChoice
    )
    if required_mission == 1:
        piracyCities = initial_fortresses
    else:
        piracyCities = await getPiracyCities(session, required_mission)
    if not piracyCities:
        await tui_message(
            "Auto Pirate",
            "You do not have any city with a pirate fortress capable of executing this mission!",
            level="error",
        )
        return None

    await tui_message(
        "Auto Pirate",
        f"YARR! Running {pirateCount} pirate mission(s)"
        + (
            f" on day/night schedule (day #{pirateMissionDayChoice}, night #{pirateMissionNightChoice})."
            if pirateSchedule
            else f" (mission #{pirateMissionChoice})."
        ),
        level="success",
    )

    return {
        "session": session,
        "pirateCount": pirateCount,
        "pirateSchedule": pirateSchedule,
        "pirateMissionChoice": pirateMissionChoice,
        "pirateMissionDayChoice": pirateMissionDayChoice,
        "pirateMissionNightChoice": pirateMissionNightChoice,
        "dayStart": dayStart,
        "dayEnd": dayEnd,
        "nightStart": nightStart,
        "nightEnd": nightEnd,
        "autoConvert": autoConvert,
        "convertPerMission": convertPerMission,
        "maxRandomWaitingTime": maxRandomWaitingTime,
        # the task only reads the first city's id; the whole city would bloat the saved config
        "piracyCities": [{"id": piracyCities[0]["id"]}],
    }


def _is_png_bytes(image):
    """True only if image is a non-empty PNG byte string.

    The captcha solvers expect the actual PNG image, not the surrounding HTML
    or a redirect/login page. Returning "Error" (so the loop can retry) is
    safer than sending garbage to the API and getting a silent 500."""
    try:
        return (
            isinstance(image, (bytes, bytearray))
            and len(image) > 8
            and bytes(image[:8]) == b"\x89PNG\r\n\x1a\n"
        )
    except Exception:
        return False


async def resolveCaptcha(session, picture):
    session_data = session.getSessionData()
    if inspect.isawaitable(session_data):
        session_data = await session_data
    if (
        "decaptcha" not in session_data
        or session_data["decaptcha"]["name"] == "default"
    ):
        if not _is_png_bytes(picture):
            return "Error"
        if PIRATE_DECAPTCHA_LOCAL and LOCAL_DECAPTCHA:
            try:
                return await asyncio.to_thread(get_captcha_string, picture)
            except Exception:
                pass  # Fall back to remote solving if local decaptcha fails
        if _is_png_bytes(picture):
            try:
                return await getPiratesCaptchaSolution(session, picture)
            except Exception as e:
                _logger.warning(
                    "Remote pirates captcha API failed: %s" % e
                )
                return "Error"
        return "Error"
    elif session_data["decaptcha"]["name"] == "custom":
        files = {"upload_file": picture}
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            resp = await client.post(
                "{0}".format(session_data["decaptcha"]["endpoint"]), files=files
            )
            return resp.text
    elif session_data["decaptcha"]["name"] == "9kw.eu":
        api_key = session_data["decaptcha"]["relevant_data"]["apiKey"]
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            credits = (
                await client.get(
                    "https://www.9kw.eu/index.cgi?action=usercaptchaguthaben&apikey={}".format(
                        api_key
                    )
                )
            ).text
            if int(credits) < 10:
                raise Exception("You do not have enough 9kw.eu credits!")
            captcha_id = (
                await client.post(
                    "https://www.9kw.eu/index.cgi?action=usercaptchaupload&apikey={}".format(
                        api_key
                    ),
                    files={"file-upload-01": picture},
                )
            ).text
            while True:
                captcha_result = (
                    await client.get(
                        "https://www.9kw.eu/index.cgi?action=usercaptchacorrectdata&id={}&apikey={}".format(
                            captcha_id, api_key
                        )
                    )
                ).text
                if captcha_result != "":
                    return captcha_result.upper()
                await wait(5)
    elif session_data["decaptcha"]["name"] == "telegram":
        await sendToBot(session, "Please solve the captcha", Photo=picture)
        captcha_time = time.time()
        while True:
            response = await getUserResponse(session, fullResponse=True)
            if len(response) == 0:
                await asyncio.sleep(5)
                continue
            response = response[-1]
            if response["date"] > captcha_time:
                return response["text"]
            await asyncio.sleep(5)


async def getPiracyCityById(session, city_id, pirateMissionChoice):
    """Checks a single city for a pirate fortress capable of the given mission.
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str | int
    pirateMissionChoice : str

    Returns
    -------
    city : dict | None
        the city (as returned by getCity) if it has a usable pirate fortress, None otherwise
    """
    html = await session.get(city_url + str(city_id))
    city = getCity(html)
    for building in city["position"]:
        if (
            building["building"] == "pirateFortress"
            and building["level"] >= piracyMissionToBuildingLevel[pirateMissionChoice]
        ):
            return city
    return None


async def getPiracyCities(session, pirateMissionChoice):
    """Gets all user's cities which have a pirate fortress in them
    Parameters
    ----------
    session : ikabot.web.session.Session

    Returns
    -------
    piracyCities : list[dict]
    """
    cities_ids = (await getIdsOfCities(session))[0]
    piracyCities = []
    for city_id in cities_ids:
        city = await getPiracyCityById(session, city_id, pirateMissionChoice)
        if city is not None:
            piracyCities.append(city)
    return piracyCities


async def getPirateFortressHtml(session, cityId):
    """Gets the crew tab of the pirate fortress. The fortress always sits on position 17
    Parameters
    ----------
    session : ikabot.web.session.Session
    cityId : int
        id of a city which has a pirate fortress in it

    Returns
    -------
    html : str
    """
    params = {
        "view": "pirateFortress",
        "activeTab": "tabCrew",
        "cityId": cityId,
        "position": 17,
        "backgroundView": "city",
        "currentCityId": cityId,
        "templateView": "pirateFortress",
        "actionRequest": actionRequest,
        "ajax": 1,
    }
    return await session.post(params=params)


async def getPirateFortressPoints(session, cityId):
    """Gets the capture points and the crew strength of the account. Both are shared by
    every city, so any city with a pirate fortress can be used to read them
    Parameters
    ----------
    session : ikabot.web.session.Session
    cityId : int
        id of a city which has a pirate fortress in it

    Returns
    -------
    (capturePoints, crewStrength) : tuple
        None if the fortress did not report them
    """
    html = await getPirateFortressHtml(session, cityId)
    capturePoints = re.search(r'\\"capturePoints\\":\\"(\d+)\\"', html)
    # crewPoints only counts the crew converted from capture points, the strength the
    # game shows also includes the basic and the bonus crew
    crewStrength = re.search(r'\\"completeCrewPoints\\":(\d+)', html)
    if capturePoints is None or crewStrength is None:
        return None
    return int(capturePoints.group(1)), int(crewStrength.group(1))


async def convertCapturePoints(session, piracyCities, convertPerMission):
    """Converts all the users capture points into crew strength
    Parameters
    ----------
    session : ikabot.web.session.Session
    piracyCities: a list containing all cities which have a pirate fortress
    """
    html = await getPirateFortressHtml(session, piracyCities[0]["id"])
    if "conversionProgressBar" in html:  # if a conversion is still in progress
        return
    rta = re.search(r'\\"capturePoints\\":\\"(\d+)\\"', html)
    if rta is None:
        return
    capturePoints = int(rta.group(1))
    if convertPerMission == "all":
        convertPerMission = capturePoints
    convertPerMission = int(convertPerMission)
    # the server denies the conversion when there are fewer points than requested
    if convertPerMission < 10 or capturePoints < convertPerMission:
        return
    data = {
        "action": "PiracyScreen",
        "function": "convert",
        "view": "pirateFortress",
        "cityId": piracyCities[0]["id"],
        "islandId": piracyCities[0]["islandId"],
        "activeTab": "tabCrew",
        "crewPoints": str(int(convertPerMission / 10)),
        "position": "17",
        "backgroundView": "city",
        "currentCityId": piracyCities[0]["id"],
        "templateView": "pirateFortress",
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    html = await session.post(params=data, noIndex=True)


def getCurrentMissionWaitingTime(html):
    try:
        match = re.search(r'ongoingMissionTimeRemaining\\":(\d+),', html)
        assert (
            match
        ), "Couldn't find remaining ongoing mission time, did you run a pirate mission manually?"
        return int(match.group(1))
    except: # In case we can not find current mission waiting time, just sleep for 10 mins (Not a perfect solution)
        return 10 * 60

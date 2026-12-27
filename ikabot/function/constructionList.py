#! /usr/bin/env python3
# -*- coding: utf-8 -*-


import asyncio
import hashlib
import html
import inspect
import json
import math
import random
import re
import time
import traceback
from decimal import *
from urllib.parse import parse_qs, urlparse

import httpx

import ikabot.config as config
from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import bcolors
from ikabot.helpers.pedirInfo import chooseCity, format_city_choices, getIdsOfCities
from ikabot.helpers.planRoutes import *
from ikabot.helpers.resources import getAvailableResources
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.tui import (
    Field,
    tui_active,
    tui_confirm,
    tui_construction_planner,
    tui_form,
    tui_message,
    tui_multi_select,
    tui_select,
)
from ikabot.helpers.varios import *
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.taskConfig import asBool, asInt, getCityById, requireOwnCity
from ikabot.function.sendResources import RESOURCE_KEYS


# seconds of each unit of a duration of the game
_UNIT_SECONDS = {
    "year": 365 * 86400,
    "month": 30 * 86400,
    "day": 86400,
    "hour": 3600,
    "minute": 60,
    "second": 1,
}
# used when the game page can't be read. Case matters: "m" is a minute, "M" a month.
# "j" is the French day and "A" the Spanish year.
_DEFAULT_TIME_UNITS = {
    "A": 365 * 86400, "Y": 365 * 86400, "y": 365 * 86400,
    "M": 30 * 86400,
    "D": 86400, "d": 86400, "j": 86400,
    "H": 3600, "h": 3600,
    "m": 60,
    "S": 1, "s": 1,
}

# by server: the sessions of one process may play in different languages
_time_units = {}


async def getTimeUnits(session):
    """Returns the units of the durations, as the game writes them in the language of the server
    Parameters
    ----------
    session : ikabot.web.session.Session

    Returns
    -------
    units : dict[str, int]
        abbreviation -> seconds, e.g. {"j": 86400, "h": 3600, ...} on a French server
    """
    units = _time_units.get(session.servidor)
    if units is None:
        try:
            match = re.search(r'"timeunits"\s*:\s*\{\s*"short"\s*:\s*(\{[^{}]*\})', await session.get())
            names = json.loads(match.group(1))
            units = {names[unit]: seconds for unit, seconds in _UNIT_SECONDS.items() if names.get(unit)}
            _time_units[session.servidor] = units
        except Exception:
            session.logger.warning("Could not read the time units of the game", exc_info=True)
    return units or _DEFAULT_TIME_UNITS


def _parseConstructionTime(row, units=_DEFAULT_TIME_UNITS):
    cells = re.findall(r'<td class="costs">(.*?)</td>', row, re.DOTALL)
    if not cells:
        return None

    cell = cells[-1]
    match = re.search(r'data-(?:seconds|duration|time)=["\'](\d+)', cell)
    if match:
        return int(match.group(1))

    values = re.findall(r'title=["\']([^"\']+)', cell)
    values.append(re.sub(r"<[^>]+>", " ", html.unescape(cell)))
    # the longest first: an abbreviation may start like another one
    pattern = r"(\d+)\s*({})".format("|".join(map(re.escape, sorted(units, key=len, reverse=True))))
    # The game rounds long times to two units, so months and years are approximate anyway.
    for value in values:
        parts = re.findall(pattern, value)
        if parts:
            return sum(int(amount) * units[unit] for amount, unit in parts)
    return None


def _formatEndTime(timestamp):
    # an absolute date stays correct while the task sleeps until the construction ends
    return time.strftime("%b %d %H:%M", time.localtime(timestamp))


def _findHtml(value, element_id):
    if isinstance(value, str):
        return value if element_id in value and "ambrosiaIcon" in value else None
    if isinstance(value, list):
        for item in value:
            result = _findHtml(item, element_id)
            if result is not None:
                return result
    if isinstance(value, dict):
        for item in value.values():
            result = _findHtml(item, element_id)
            if result is not None:
                return result
    return None


def _getFreeSpeedupParams(response, city_id, position):
    try:
        popup = _findHtml(json.loads(response, strict=False), "js_buildingSpeedupActivateBtn")
    except (TypeError, ValueError):
        popup = response if isinstance(response, str) else None
    if popup is None:
        return None

    buttons = re.findall(
        r'<a\b(?=[^>]*\bid=["\']js_buildingSpeedupActivateBtn["\'])[^>]*>.*?</a>',
        popup,
        re.DOTALL,
    )
    if len(buttons) != 1:
        return None
    button = buttons[0]

    span_pattern = r'<span\b(?=[^>]*\bclass=["\'][^"\']*\bambrosiaIcon\b[^"\']*["\'])[^>]*>'
    ambrosia_spans = re.findall(span_pattern, button)
    costs = re.findall(span_pattern + r'\s*(\d+)\s*</span>', button)
    if len(ambrosia_spans) != 1 or len(costs) != 1 or costs[0] != "0":
        return None

    href = re.search(r'href=["\']([^"\']+)', button)
    if href is None:
        return None

    query = parse_qs(urlparse(html.unescape(href.group(1))).query)
    required = {
        "action": "Premium",
        "function": "buildingSpeedup",
        "cityId": str(city_id),
        "position": str(position),
    }
    if any(query.get(key) != [value] for key, value in required.items()):
        return None
    if query.get("currentCityId", [str(city_id)]) != [str(city_id)]:
        return None
    if len(query.get("level", [])) != 1 or not query["level"][0].isdigit():
        return None

    return {
        **required,
        "level": query["level"][0],
        "backgroundView": "city",
        "currentCityId": str(city_id),
        "actionRequest": actionRequest,
        "ajax": "1",
    }


async def tryFreeBuildingSpeedup(session, city_id, building):
    popup_params = {
        "view": "buildingSpeedup",
        "cityId": city_id,
        "position": building["position"],
        "backgroundView": "city",
        "currentCityId": city_id,
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    response = await session.post(params=popup_params)
    speedup_params = _getFreeSpeedupParams(response, city_id, building["position"])
    if speedup_params is None:
        return False

    await wait(random.randint(1, SPEEDUP_RANDOMWAIT)) # random wait
    # Recheck the current price and target after the delay before activating.
    response = await session.post(params=popup_params)
    speedup_params = _getFreeSpeedupParams(response, city_id, building["position"])
    if speedup_params is None:
        return False

    await session.post(params=speedup_params)
    return True


async def waitForConstruction(session, city_id, final_lvl, construction_queue=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : int
    final_lvl : int

    Returns
    -------
    city : dict
    """
    while True:

        html = await session.get(city_url + city_id)
        city = getCity(html)

        construction_buildings = [
            building for building in city["position"] if "completed" in building
        ]
        if len(construction_buildings) == 0:
            break

        construction_building = construction_buildings[0]
        construction_time = construction_building["completed"]

        current_time = int(time.time())
        final_time = int(construction_time)
        seconds_to_wait = final_time - current_time
        current_end = max(final_time, current_time)
        total_end = current_end + sum(construction_queue or [])
        status = "{}: {} -> level {}, ends {}, all done {}".format(
            city["cityName"],
            construction_building["name"],
            construction_building["level"] + 1,
            _formatEndTime(current_end),
            _formatEndTime(total_end),
        )
        session.setStatus(status)

        if CONSTRUCTION_FREE_SPEEDUP and 0 < seconds_to_wait <= 300:
            if await tryFreeBuildingSpeedup(session, city_id, construction_building):
                session.setStatus(status + ", free speedup sent")
                msg = "{}: Finished {} for 0 Ambrosia".format(
                    city["cityName"], construction_building["name"]
                )
                await sendToBotDebug(session, msg, debugON_constructionList)
            else:
                session.setStatus(status + ", waiting for zero-cost speedup")
            await wait(5)
            continue

        msg = "{}: I wait {:d} seconds so that {} gets to the level {:d}".format(
            city["cityName"],
            seconds_to_wait,
            construction_building["name"],
            construction_building["level"] + 1,
        )
        await sendToBotDebug(session, msg, debugON_constructionList)
        if CONSTRUCTION_FREE_SPEEDUP:
            await wait(max(5, seconds_to_wait - 300))
        else:
            await wait(max(5, seconds_to_wait + 10))

    html = await session.get(city_url + city_id)
    city = getCity(html)
    return city


async def expandBuilding(session, cityId, building, waitForResources, construction_queue=None, delay_before=True):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    cityId : int
    building : dict
    waitForResources : bool
    construction_queue : list[int] or None
    delay_before : bool
        waits a little first, so that the shipments of the task leave before

    Returns
    -------
    expanded : bool
        False if a level could not be started
    """
    current_level = building["level"]
    if building["isBusy"]:
        current_level += 1
    levels_to_upgrade = building["upgradeTo"] - current_level
    position = building["position"]
    upgradeTo = building["upgradeTo"]
    if delay_before:
        await asyncio.sleep(
            random.randint(5, 15)
        )  # to avoid race conditions with sendResourcesNeeded

    for lv in range(levels_to_upgrade):
        city = await waitForConstruction(session, cityId, upgradeTo, construction_queue)
        building = city["position"][position]

        if building["canUpgrade"] is False and waitForResources is True:
            while building["canUpgrade"] is False:
                await asyncio.sleep(60)
                seconds = await getMinimumWaitingTime(session)
                html = await session.get(city_url + cityId)
                city = getCity(html)
                building = city["position"][position]
                # if no ships are comming, exit no matter if the building can or can't upgrade
                if seconds == 0:
                    break
                await wait(seconds + 5)

        if building["canUpgrade"] is False:
            msg = "City:{}\n".format(city["cityName"])
            msg += "Building:{}\n".format(building["name"])
            msg += "The building could not be completed due to lack of resources.\n"
            msg += "Missed {:d} levels".format(levels_to_upgrade - lv)
            await sendToBot(session, msg)
            return False

        url = "action=UpgradeExistingBuilding&actionRequest={}&cityId={}&position={:d}&level={}&activeTab=tabSendTransporter&backgroundView=city&currentCityId={}&templateView={}&ajax=1".format(
            actionRequest,
            cityId,
            position,
            building["level"],
            cityId,
            building["building"],
        )
        resp = await session.post(url)
        html = await session.get(city_url + cityId)
        city = getCity(html)
        building = city["position"][position]
        if building["isBusy"] is False:
            msg = "{}: The building {} was not extended".format(
                city["cityName"], building["name"]
            )
            await sendToBot(session, msg)
            await sendToBot(session, resp)
            return False
        if construction_queue:
            construction_queue.pop(0)

        msg = "{}: The building {} is being extended to level {:d}.".format(
            city["cityName"], building["name"], building["level"] + 1
        )
        await sendToBotDebug(session, msg, debugON_constructionList)

    city = await waitForConstruction(session, cityId, upgradeTo, construction_queue)
    building = city["position"][position]
    msg = "{}: The building {} finished extending to level: {:d}.".format(
        city["cityName"], building["name"], building["level"]
    )
    await sendToBotDebug(session, msg, debugON_constructionList)
    return True


def getCostsReducers(city):
    """
    Parameters
    ----------
    city : dict

    Returns
    -------
    reducers_per_material_level : dict[int, int]
    """
    reducers_per_material = [0] * len(materials_names)
    assert len(reducers_per_material) == 5

    for building in city["position"]:
        if building["name"] == "empty":
            continue
        lv = building["level"]
        if building["building"] == "carpentering":
            reducers_per_material[0] = lv
        elif building["building"] == "vineyard":
            reducers_per_material[1] = lv
        elif building["building"] == "architect":
            reducers_per_material[2] = lv
        elif building["building"] == "optician":
            reducers_per_material[3] = lv
        elif building["building"] == "fireworker":
            reducers_per_material[4] = lv
    return reducers_per_material


async def _getBuildingHelpTable(session, city, building_type):
    """Returns the html of the help (Ikipedia) page of a building, the one with the table of costs per level
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    building_type : str
        technical name of the building, eg. townHall or chronosForge
    """
    # get html with information about buildings
    building_detail_url = "view=buildingDetail&buildingId=0&helpId=1&backgroundView=city&currentCityId={}&templateView=ikipedia&actionRequest={}&ajax=1".format(
        city["id"], actionRequest
    )
    building_detail_response = await session.post(building_detail_url)
    building_detail = json.loads(building_detail_response, strict=False)
    building_html = building_detail[1][1][1]

    # get html with information about buildings costs
    regex_building_detail = (
        r'<div class="(?:selected)? button_building '
        + re.escape(building_type)
        + r'"\s*onmouseover="\$\(this\)\.addClass\(\'hover\'\);" onmouseout="\$\(this\)\.removeClass\(\'hover\'\);"\s*onclick="ajaxHandlerCall\(\'\?(.*?)\'\);'
    )
    match = re.search(regex_building_detail, building_html)
    building_costs_url = match.group(1)
    building_costs_url += "backgroundView=city&currentCityId={}&templateView=buildingDetail&actionRequest={}&ajax=1".format(
        city["id"], actionRequest
    )
    building_costs_response = await session.post(building_costs_url)
    building_costs = json.loads(building_costs_response, strict=False)
    return building_costs[1][1][1]


def _parseChronosForgeReductions(html_table):
    """Reads the construction time reduction of every Chronoforge level from its help table
    Parameters
    ----------
    html_table : str

    Returns
    -------
    reductions : dict[int, float]
        level -> fraction of the construction time that is removed (eg. 6 -> 0.73786)
    """
    reductions = {}
    rows = re.findall(
        r'<td class="level">(\d+)</td>(.*?)(?=<td class="level">|</table>|$)',
        html_table,
        re.DOTALL,
    )
    for level, row in rows:
        # the reduction is the only percentage of the row, eg. "-73,786%" or "-73.786%"
        percentages = re.findall(r"(\d+(?:[.,]\d+)?)\s*%", re.sub(r"<[^>]+>", " ", row))
        if percentages:
            reductions[int(level)] = round(float(percentages[-1].replace(",", ".")) / 100, 6)
    return reductions


_chronos_forge_reductions = {}


async def getChronosForgeReduction(session, city):
    """Returns the construction time reduction given by the Chronoforge of the city
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict

    Returns
    -------
    (level, reduction) : (int, float or None)
        Chronoforge level (0 if the city has none) and the fraction of the construction
        time that is removed. reduction is None if the help table could not be read.
    """
    levels = [
        int(b["level"]) for b in city["position"] if b.get("building") == "chronosForge"
    ]
    level = max(levels) if levels else 0
    if level == 0:
        return 0, 0.0
    if not _chronos_forge_reductions:
        try:
            html_table = await _getBuildingHelpTable(session, city, "chronosForge")
            _chronos_forge_reductions.update(_parseChronosForgeReductions(html_table))
        except Exception:
            session.logger.warning("Could not read the Chronoforge help table", exc_info=True)
    return level, _chronos_forge_reductions.get(level)


async def research_cost_factor(session, city):
    """What is left of the costs after the resource saving studies, e.g. 0.86 with the three of them
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict

    Returns
    -------
    factor : float
    """
    # if the user has all the resource saving studies, we save that in the session data (one less request)
    sessionData = session.getSessionData()
    if inspect.isawaitable(sessionData):
        sessionData = await sessionData
    if "reduccion_inv_max" in sessionData:
        costs_reduction = 14
    else:
        # get the studies
        url = "view=noViewChange&researchType=economy&backgroundView=city&currentCityId={}&templateView=researchAdvisor&actionRequest={}&ajax=1".format(
            city["id"], actionRequest
        )
        rta = await session.post(url)
        rta = json.loads(rta, strict=False)
        studies = rta[2][1]["new_js_params"]
        studies = json.loads(studies, strict=False)
        studies = studies["currResearchType"]

        # look for resource saving studies
        costs_reduction = 0
        for study in studies:
            if studies[study]["liClass"] != "explored":
                continue
            link = studies[study]["aHref"]
            if "2020" in link:
                costs_reduction += 2
            elif "2060" in link:
                costs_reduction += 4
            elif "2100" in link:
                costs_reduction += 8

        # if the user has all the resource saving studies, save that in the session data
        if costs_reduction == 14:
            sessionData["reduccion_inv_max"] = True
            set_res = session.setSessionData(sessionData)
            if inspect.isawaitable(set_res):
                await set_res

    costs_reduction /= 100
    return 1 - costs_reduction


async def level_table(session, city, building_type):
    """The costs and the base time of every level of a building, from its help page. The game
    shows the costs with the studies already applied, but without the cost reducers
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    building_type : str
        technical name of the building, eg. townHall

    Returns
    -------
    levels : dict[int, dict]
        level -> {"costs": list[int], "time": seconds or None}
    """
    html_costs = await _getBuildingHelpTable(session, city, building_type)

    # get the type of resources that this upgrade will cost (wood, marble, etc)
    resources_types = re.findall(
        r'<th class="costs"><img src="(.*?)\.png"/></th>', html_costs
    )[:-1]

    # get the actual cost of each upgrade
    matches = re.findall(
        r'<td class="level">\d+</td>(?:\s+<td class="costs">.*?</td>)+', html_costs
    )

    time_units = await getTimeUnits(session)
    levels = {}
    for match in matches:
        lv = int(re.search(r'"level">(\d+)</td>', match).group(1))
        costs = re.findall(r'<td class="costs"><div.*>([\d,\.\s\xa0]*)</div></div></td>', match)
        # delete blank spaces (\xa0) in costs
        costs = [value.replace('\xa0', '').replace(' ', '') for value in costs]
        level_costs = [0] * len(materials_names)
        for i in range(len(costs)):
            # get hash from CDN images to identify the resource type
            resource_type = await checkhash("https:" + resources_types[i] + ".png")
            resource_index = materials_names_tec.index(resource_type)
            cost = costs[i].replace(",", "").replace(".", "")
            level_costs[resource_index] += 0 if cost == "" else int(cost)
        levels[lv] = {"costs": level_costs, "time": _parseConstructionTime(match, time_units)}
    return levels


def level_cost(costs, research_factor, reducers):
    """What a level costs in the city
    Parameters
    ----------
    costs : list[int]
        the costs of the help table, with the studies already applied
    research_factor : float
        from research_cost_factor
    reducers : list[int]
        levels of the cost reducers (carpenter, winery, architect, optician, fireworker)

    Returns
    -------
    costs : list[int]
    """
    investigation_multiplier = Decimal(str(research_factor))
    final = []
    for i, cost in enumerate(costs):
        building_reduction = Decimal(reducers[i]) / Decimal(100)
        final_multiplier = investigation_multiplier - building_reduction
        # Apply the direct proportion without trying to guess the hidden base cost.
        # Always round up to ensure we never fall short by 1 unit (prevents wasted transports or failed upgrades)
        final.append(math.ceil(Decimal(cost) * (final_multiplier / investigation_multiplier)))
    return final


def raise_reducer(reducers, building_type):
    """A cost reducer that gets a level lowers the costs of what is built after it"""
    if building_type in REDUCERS:
        i = REDUCERS.index(building_type)
        reducers[i] = min(50, reducers[i] + 1)


async def getResourcesNeeded(session, city, building, current_level, final_level, simulated_reducers=None, time_reduction=0.0):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    building : dict
    current_level : int
    final_level : int
    simulated_reducers : list[int]
        updated with the levels of the building, if it is a cost reducer
    time_reduction : float
        fraction of the construction time removed by the Chronoforge

    Returns
    -------
    costs_per_material : list[int]
    """
    levels = await level_table(session, city, building["building"])
    factor = await research_cost_factor(session, city)
    reducers = getCostsReducers(city) if simulated_reducers is None else simulated_reducers

    final_costs = [0] * len(materials_names)
    construction_times = []
    levels_to_upgrade = 0
    for lv in sorted(levels):
        if lv <= current_level:
            continue
        if lv > final_level:
            break
        levels_to_upgrade += 1
        level_time = levels[lv]["time"]
        if level_time is not None:
            # The help table shows base times, apply the Chronoforge of the city.
            # Keep full durations otherwise: optional speedups may be unavailable or rejected.
            construction_times.append(int(round(level_time * (1 - time_reduction))))
        costs = level_cost(levels[lv]["costs"], factor, reducers)
        final_costs = [total + cost for total, cost in zip(final_costs, costs)]
        raise_reducer(reducers, building["building"])

    # the help table ends at the building's last level: the caller decides what to do when
    # fewer levels than asked are left
    building["levelsAvailable"] = levels_to_upgrade
    building["constructionTime"] = sum(construction_times)
    building["constructionTimes"] = construction_times
    return final_costs


def _round_up_resources(amount):
    if amount < 1000:
        return math.ceil(amount / 100) * 100
    elif amount < 10000:
        return math.ceil(amount / 500) * 500
    else:
        return math.ceil(amount / 1000) * 1000


async def sendResourcesNeeded(session, destination_city_id, city_origins, missing_resources, useFreighters=False, useRounding=False):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    destination_city_id : int
    city_origins : dict
    missing_resources : dict[int, int]
    useFreighters : bool
    useRounding : bool
    """

    info = "\nTransport resources to upload building\n"

    try:
        html = await session.get(city_url + destination_city_id)
        cityD = getCity(html)

        # build combined routes per origin city so multiple resources
        # from the same city are sent in a single shipment
        combined = {}  # origin_city_id -> (cityOrigin, toSend_list)

        for i in range(len(materials_names)):
            missing = missing_resources[i]
            if missing <= 0:
                continue

            target = _round_up_resources(missing) if useRounding else missing
            remaining = target

            for cityOrigin in (city_origins.get(i) or city_origins.get(str(i), [])):
                if remaining == 0:
                    break

                available = cityOrigin["availableResources"][i]
                send = min(available, remaining)
                remaining -= send

                city_id = cityOrigin["id"]
                if city_id not in combined:
                    combined[city_id] = (cityOrigin, [0] * len(materials_names))
                combined[city_id][1][i] += send

        routes = []
        for city_id, (cityOrigin, toSend) in combined.items():
            route = (cityOrigin, cityD, cityD["islandId"], *toSend)
            routes.append(route)

        await executeRoutes(session, routes, useFreighters)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if type(e).__name__ == "SessionExpiredError":
            raise
        msg = "Error in:\n{}\nCause:\n{}".format(info, traceback.format_exc())
        await sendToBot(session, msg)
        # no s.logout() because this is a child task


async def chooseResourceProviders(session, cities_ids, cities, city_id, resource, missing):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list[str]
    cities : dict[str, dict]
    city_id : str
    resource : int
    missing : int

    Returns
    -------
    (origin_cities, send_resources_flag, expand_flag) : tuple
        origin_cities is None if the user cancelled.
    """
    send_resources_flag = True
    expand_flag = True
    res_name = materials_names[resource]
    tradegood_initials = [material_name[0] for material_name in materials_names]

    candidates = []
    for cid in cities_ids:
        if str(cid) == str(city_id):
            continue
        html = await session.get(city_url + str(cid))
        city_data = getCity(html)
        available = city_data["availableResources"][resource]
        if available <= 0:
            continue
        candidates.append((cid, city_data, available))

    origin_cities = []
    total_available = 0
    if candidates:
        max_name = max(len(cities[cid]["name"]) for cid, _, _ in candidates)
        choices = []
        for cid, city_data, available in candidates:
            tradegood_initial = tradegood_initials[int(cities[cid]["tradegood"])]
            pad = " " * (max_name - len(cities[cid]["name"]) + 2)
            is_producer = int(cities[cid]["tradegood"]) == int(resource)
            label = (
                f"{cities[cid]['name']}{pad}({tradegood_initial})  "
                f"{addThousandSeparator(available)} available"
            )
            choices.append((city_data, label, is_producer))

        selected = await tui_multi_select(
            f"Select {res_name} Provider Cities",
            choices,
            subtitle=(
                f"Need {addThousandSeparator(missing)} {res_name.lower()} — "
                "toggle provider cities with [Space]"
            ),
            allow_cancel=True,
            require_one=False,
            confirm_label="Use Selected",
        )
        if selected is None:
            return None, False, False

        origin_cities = list(selected)
        total_available = sum(c["availableResources"][resource] for c in origin_cities)
        if total_available >= missing:
            return origin_cities, send_resources_flag, expand_flag

    # Not enough resources selected (or no candidate cities had any)
    shortfall_info = (
        f"Missing: {addThousandSeparator(missing)} {res_name.lower()} | "
        f"Selected available: {addThousandSeparator(total_available)}"
    )
    if len(origin_cities) > 0:
        send_anyway = await tui_confirm(
            f"Insufficient {res_name}",
            "There are not enough resources across the selected cities.\n"
            "Send the selected resources anyway?",
            default=True,
            info=shortfall_info,
        )
        if send_anyway is None:
            return None, False, False
        if not send_anyway:
            send_resources_flag = False

    expand_anyway = await tui_confirm(
        f"Insufficient {res_name}",
        "There are not enough resources.\nTry to expand the building anyway?",
        default=False,
        info=shortfall_info,
    )
    if expand_anyway is None:
        return None, False, False
    if not expand_anyway:
        expand_flag = False

    return origin_cities, send_resources_flag, expand_flag


async def sendResourcesMenu(session, city_id, missing):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str
    missing : list[int]

    Returns
    -------
    (origins, expand_flag) : tuple
        expand_flag is None if the user cancelled.
    """
    cities_ids, cities = await getIdsOfCities(session)
    origins = {}

    send_resources_flag = True
    expand_flag = True

    # for each missing resource, choose providers
    for resource in range(len(missing)):
        if missing[resource] <= 0:
            continue

        origin_cities, current_send_resources, current_expand = await chooseResourceProviders(
            session, cities_ids, cities, city_id, resource, missing[resource]
        )
        if origin_cities is None:
            return None, None
        send_resources_flag = current_send_resources
        expand_flag = current_expand
        if send_resources_flag is False and expand_flag:
            await tui_message(
                "Construction List",
                "The building will be expanded if possible (without sending resources).",
                level="info",
            )
            return None, expand_flag
        elif send_resources_flag is False:
            return None, expand_flag
        origins[resource] = origin_cities

    if expand_flag:
        summary = "The resources will be sent and the building will be expanded if possible."
    else:
        summary = "The resources will be sent (building will not be expanded)."
    await tui_message("Resource Transport Configured", summary, level="success")

    return origins, expand_flag


_hash_cache = {}


async def checkhash(url):
    if url in _hash_cache:
        return _hash_cache[url]
    m = hashlib.md5()
    material = None
    async with httpx.AsyncClient(
        verify=config.do_ssl_verify,
        timeout=httpx.Timeout(60.0, connect=30.0),
        follow_redirects=True,
    ) as client:
        async with client.stream("GET", url) as r:
            async for data in r.aiter_bytes(8192):
                m.update(data)
                digest = m.hexdigest()
                if digest == config.material_img_hash[0]:
                    material = "wood"
                elif digest == config.material_img_hash[1]:
                    material = "wine"
                elif digest == config.material_img_hash[2]:
                    material = "marble"
                elif digest == config.material_img_hash[3]:
                    material = "glass"
                elif digest == config.material_img_hash[4]:
                    material = "sulfur"
                else:
                    continue
    if material is None:
        raise ValueError(
            "Unknown material image hash {} for URL {!r}".format(m.hexdigest(), url)
        )
    _hash_cache[url] = material
    return material


REDUCERS = ("carpentering", "vineyard", "architect", "optician", "fireworker")


def busy_reducers(city):
    """The cost reducers of the city, counting a level more for those being expanded"""
    reducers = getCostsReducers(city)
    for building in city["position"]:
        if building["name"] != "empty" and building.get("isBusy", False) and building["building"] in REDUCERS:
            i = REDUCERS.index(building["building"])
            reducers[i] = min(50, reducers[i] + 1)
    return reducers


ORDERS = ("priority", "time", "cost")


def order_value(value, name="order"):
    """priority (the order of the list), time (shortest levels first) or cost (cheapest levels first)"""
    text = "priority" if value is None else str(value).strip().lower()
    if text in ("1", "2", "3"):
        return ORDERS[int(text) - 1]
    if text == "list":
        return "priority"
    if text not in ORDERS:
        raise ValueError("{} must be one of {}, got {!r}".format(name, ", ".join(ORDERS), value))
    return text


def parseBuildingCosts(html_block):
    costs = [0] * len(materials_names)
    resource_map = {
        "wood": 0,
        "wine": 1,
        "marble": 2,
        "crystal": 3,
        "glass": 3,
        "sulfur": 4,
    }
    matches = re.findall(
        r'<li\s+class="(\w+)[^"]*"[^>]*\s+title="[^"]*?:\s*([\d\s\xa0\.]+)"', html_block
    )
    for res_type, amount_str in matches:
        if res_type not in resource_map:
            continue
        idx = resource_map[res_type]
        amount_str = amount_str.replace("\xa0", "").replace(" ", "").replace(".", "")
        try:
            costs[idx] = int(amount_str)
        except ValueError:
            pass
    return costs


def splitBuildingBlocks(html):
    blocks = []
    pattern = r'<li class="building (\w+)[^"]*">((?:(?!<li class="building ).)+)</li>'
    for match in re.finditer(pattern, html, re.DOTALL):
        blocks.append({"type": match.group(1), "html": match.group(2)})
    return blocks


async def ground_options(session, city, position):
    """The buildings the game offers for a free place of the city
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    position : int

    Returns
    -------
    (buildings, action_request) : tuple
        buildings: {"building" (technical name), "name", "buildingId", "costs" (of level 1),
        "canAfford"}, empty if the place is locked; action_request: the one the game sent last
    """
    params = {
        "view": "buildingGround",
        "cityId": city["id"],
        "position": position,
        "backgroundView": "city",
        "currentCityId": city["id"],
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    parsed_response = json.loads(await session.post(params=params, noIndex=True), strict=False)
    action_request = actionRequest
    try:
        update_global = [item for item in parsed_response if item[0] == "updateGlobalData"]
        if update_global:
            action_request = update_global[0][1].get("actionRequest", actionRequest)
    except Exception:
        pass

    # a locked place (e.g. one that needs a research) sends no content
    content = parsed_response[1][1]
    if content == "":
        return [], action_request
    buildings = []
    for block in splitBuildingBlocks(content[1]):
        info_match = re.search(
            r'<div title="(.+?)"\s*class="buildingimg .+?"\s*onclick="ajaxHandlerCall\(\'.*?buildingId=(\d+)&',
            block["html"],
        )
        if not info_match:
            continue
        costs = parseBuildingCosts(block["html"])
        buildings.append(
            {
                "building": block["type"],
                "name": info_match.group(1),
                "buildingId": info_match.group(2),
                "costs": costs,
                "canAfford": all(costs[i] <= city["availableResources"][i] for i in range(len(materials_names))),
            }
        )
    return buildings, action_request


async def buildable_buildings(session, city):
    """The buildings that can be built in the free places of the city
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict

    Returns
    -------
    (buildings, action_request) : tuple
        buildings: {"building" (technical name), "name", "buildingId", "type" (the kind of
        place), "costs", "canAfford"}; action_request: the one the game sent last
    """
    free_spaces = [place for place in city["position"] if place["building"] == "empty"]
    buildings = []
    seen_ids = set()
    current_action_request = actionRequest
    # different buildings can be built in different areas
    for type_space in ["sea", "land", "shore", "wall", "dockyard"]:
        # the first unlocked place of each kind is enough: they all offer the same buildings
        for free_space in [place for place in free_spaces if place["type"] == type_space]:
            options, current_action_request = await ground_options(session, city, free_space["position"])
            if not options:
                continue
            for option in options:
                if option["buildingId"] in seen_ids:
                    continue
                seen_ids.add(option["buildingId"])
                buildings.append(dict(option, type=type_space))
            break
    return buildings, current_action_request


def free_places(city, building):
    """The free places of the city where ``building`` can go"""
    return [
        position_id
        for position_id in city["position"]
        if position_id["building"] == "empty"
        and position_id["type"] == building["type"]
    ]


def missing_text(city, building):
    """What the city lacks to build it, e.g. "1.200 Marble (has 300)\""""
    return ", ".join(
        "{} {} (has {})".format(addThousandSeparator(cost - city["availableResources"][i]), materials_names[i],
                                addThousandSeparator(city["availableResources"][i]))
        for i, cost in enumerate(building["costs"])
        if cost > city["availableResources"][i]
    )


def game_feedback(response):
    """The message the game answered with, and whether it is a rejection"""
    try:
        data = json.loads(response, strict=False)
    except (TypeError, ValueError):
        return None, False
    for item in data:
        if isinstance(item, list) and item and item[0] == "provideFeedback":
            for feedback in item[1]:
                if feedback.get("text"):
                    return feedback["text"], feedback.get("type") == 11
    return None, False


async def build_new(session, city_id, target, wait_for_resources, construction_queue=None, delay_before=True):
    """Starts a new building in a free place, when the city builds nothing else
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str
    target : dict
        {"position", "building", "name"}
    wait_for_resources : bool
        resources are on their way: wait for them when the city lacks some
    construction_queue : list[int] or None
    delay_before : bool

    Returns
    -------
    built : bool
    """
    position = target["position"]
    if delay_before:
        await asyncio.sleep(random.randint(5, 15))  # to avoid race conditions with sendResourcesNeeded
    waited = False
    while True:
        city = await waitForConstruction(session, city_id, 1, construction_queue)
        place = city["position"][position]
        if place["building"] == target["building"]:
            # already started, e.g. by hand
            return True
        if place["building"] != "empty":
            await sendToBot(session, "{}: {} cannot be built at position {:d}, it holds {}".format(
                city["name"], target["name"], position, place["name"]))
            return False
        options, action_request = await ground_options(session, city, position)
        option = next((o for o in options if o["building"] == target["building"]), None)
        if option is None:
            await sendToBot(session, "{}: {} cannot be built at position {:d} anymore".format(city["name"], target["name"], position))
            return False
        if option["canAfford"]:
            break
        seconds = 0
        if wait_for_resources:
            if not waited:
                # the shipments may not have left yet
                await asyncio.sleep(60)
                waited = True
            seconds = await getMinimumWaitingTime(session)
        if seconds == 0:
            msg = "City:{}\n".format(city["name"])
            msg += "Building:{}\n".format(option["name"])
            msg += "The building could not be built due to lack of resources: {}".format(missing_text(city, option))
            await sendToBot(session, msg)
            return False
        session.setStatus("{}: {} at position {:d} waits for resources".format(city["name"], option["name"], position))
        await wait(seconds + 5)

    params = {
        "action": "BuildNewBuilding",
        "cityId": city["id"],
        "position": position,
        "building": option["buildingId"],
        "backgroundView": "city",
        "currentCityId": city["id"],
        "templateView": "buildingGround",
        "actionRequest": action_request,
        "ajax": "1",
    }
    response = await session.post(params=params, noIndex=True)
    feedback, _ = game_feedback(response)
    city = getCity(await session.get(city_url + city_id))
    if city["position"][position]["building"] == "empty":
        await sendToBot(session, "{}: {} was not built at position {:d}: {}".format(
            city["name"], option["name"], position, feedback or "the game did not start it"))
        return False
    if construction_queue:
        construction_queue.pop(0)
    msg = "{}: {} is being built at position {:d}.".format(city["name"], option["name"], position)
    await sendToBotDebug(session, msg, debugON_constructionList)
    return True


def place_text(place):
    if place["building"] == "empty":
        return "empty ({})".format(place.get("type", "?"))
    return "{} ({}, level {})".format(place["name"], place["building"], place["level"])


def buildings_list(city):
    return ", ".join("{} = {}".format(place["position"], place_text(place)) for place in city["position"])


def _is_kind(building, text):
    return text in (str(building["building"]).lower(), str(building.get("name", "")).lower())


async def resolve_targets(session, city, items, name="buildings"):
    """The place each item of the list is about, and what is left to build there
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    items : list[dict]
        {"position": a place (0, 1, ...) or a building of the city (technical name or name in the
        game), "building": what to build in an empty place, or without position the kind of
        building to expand (or build, if the city has none left), "upgradeTo": level,
        "new": build another one even if the city has one, "transport": optional}
    name : str
        config key, for the error messages

    Returns
    -------
    (targets, done) : tuple
        targets: {"position", "building", "name", "new", "level" (counting the one being built),
        "upgradeTo", "item" (its index), "transport"}, the new ones also with "buildingId",
        "costs" and "canAfford" of their first level; done: the items already at their level
    """
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError('{} must be a list like [{{"position": 4, "upgradeTo": 20}}, {{"building": "warehouse", "upgradeTo": 10}}]. '
                         'Places of {}: {}'.format(name, city["name"], buildings_list(city)))
    offers = None
    used = set()
    targets = []
    done = []
    for i, item in enumerate(items):
        item_name = "{}[{}]".format(name, i)
        if not isinstance(item, dict):
            raise ValueError("{} must be an object, got {!r}".format(item_name, item))
        upgrade_to = asInt(item.get("upgradeTo"), item_name + ".upgradeTo", minimum=1)
        new = asBool(item.get("new", False), item_name + ".new")
        position = item.get("position")
        kind = item.get("building")
        kind_text = None if kind is None or not str(kind).strip() else str(kind).strip().lower()
        if position is None and kind_text is None:
            raise ValueError('{} needs "position" or "building"'.format(item_name))

        place = None
        if position is not None:
            text = str(position).strip().lower()
            if text.isdigit():
                place_index = int(text)
                if place_index >= len(city["position"]):
                    raise ValueError("{}.position: {} has places 0 to {}".format(item_name, city["name"], len(city["position"]) - 1))
                place = city["position"][place_index]
                if place["building"] != "empty" and kind_text is not None and not _is_kind(place, kind_text):
                    raise ValueError("{}: position {} holds {}, not {}".format(item_name, place_index, place["name"], kind))
            else:
                place = next((b for b in city["position"]
                              if b["building"] != "empty" and b["position"] not in used and _is_kind(b, text)), None)
                if place is None:
                    raise ValueError("{}.position {!r} is not a building of {}. Places: {}".format(
                        item_name, position, city["name"], buildings_list(city)))
        elif not new:
            place = next((b for b in city["position"]
                          if b["building"] != "empty" and b["position"] not in used and _is_kind(b, kind_text)), None)
        if place is not None and place["position"] in used:
            raise ValueError("{}: the place {} is already in the list".format(item_name, place["position"]))

        if place is None or place["building"] == "empty":
            if kind_text is None:
                raise ValueError('{}: position {} is empty, add "building" with what to build there'.format(item_name, place["position"]))
            if offers is None:
                offers, _ = await buildable_buildings(session, city)
            offer = next((o for o in offers if kind_text in (o["building"].lower(), o["name"].lower(), str(o["buildingId"]))), None)
            if offer is None:
                raise ValueError("{}: {!r} cannot be built in {}. Buildings: {}".format(
                    item_name, kind, city["name"], ", ".join("{} = {}".format(o["building"], o["name"]) for o in offers) or "none"))
            places = [p for p in free_places(city, offer) if p["position"] not in used]
            if place is None:
                if not places:
                    raise ValueError("{}: {} has no free place for {}".format(item_name, city["name"], offer["name"]))
                place = places[0]
            elif place.get("type") != offer["type"]:
                raise ValueError("{}: {} cannot go at position {}. Free places for it: {}".format(
                    item_name, offer["name"], place["position"], ", ".join(str(p["position"]) for p in places) or "none"))
            target = {"position": int(place["position"]), "building": offer["building"], "name": offer["name"], "new": True,
                      "level": 0, "buildingId": offer["buildingId"], "costs": offer["costs"], "canAfford": offer["canAfford"]}
        else:
            target = {"position": int(place["position"]), "building": place["building"], "name": place["name"], "new": False,
                      "level": place["level"] + (1 if place["isBusy"] else 0)}
        used.add(target["position"])
        target.update(upgradeTo=upgrade_to, item=i, transport=item.get("transport"))
        if upgrade_to <= target["level"]:
            done.append("{} is already at level {}".format(target["name"], target["level"]))
            continue
        targets.append(target)
    return targets, done


def order_steps(steps, order):
    """The levels in the order they will be built. The levels of one building always go up one
    by one: a building keeps the turns it gets in the order, with its levels in ascending order"""
    if order == "time":
        ordered = sorted(steps, key=lambda s: (s["time"] is None, s["time"] or 0, s["target"], s["level"]))
    elif order == "cost":
        ordered = sorted(steps, key=lambda s: (sum(s["table_costs"]), s["target"], s["level"]))
    else:
        ordered = sorted(steps, key=lambda s: (s["target"], s["level"]))
    turns = {}
    for i, step in enumerate(ordered):
        turns.setdefault(step["target"], []).append(i)
    result = list(ordered)
    for indexes in turns.values():
        for i, step in zip(indexes, sorted((ordered[i] for i in indexes), key=lambda s: s["level"])):
            result[i] = step
    return result


async def plan_steps(session, city, targets, order="priority", time_reduction=0.0, cache=None):
    """Works out the levels to build, in the order they will be built, and for each one what it
    costs and what the city lacks for it: each level spends from what the previous ones left,
    and a cost reducer lowers the costs of the levels built after it
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    targets : list[dict]
        from resolve_targets
    order : str
        priority, time or cost
    time_reduction : float
        fraction of the construction time removed by the Chronoforge
    cache : dict
        the help tables and the studies, to reuse them in another call

    Returns
    -------
    plan : dict
        {"steps": [{"target" (index), "level", "time", "costs", "missing"}] in the order they
        will be built, "targets": [{"requested", "upgradeTo" (capped at the last level),
        "costs", "missing", "times"}] in the order of targets}
    """
    cache = {} if cache is None else cache
    tables = cache.setdefault("tables", {})
    if "factor" not in cache:
        cache["factor"] = await research_cost_factor(session, city)
    steps = []
    summaries = []
    for index, target in enumerate(targets):
        if target["building"] not in tables:
            tables[target["building"]] = await level_table(session, city, target["building"])
        levels = tables[target["building"]]
        wanted = [lv for lv in sorted(levels) if target["level"] < lv <= target["upgradeTo"]]
        summaries.append({
            "requested": target["upgradeTo"],
            "upgradeTo": wanted[-1] if wanted else target["level"],
            "costs": [0] * len(materials_names),
            "missing": [0] * len(materials_names),
            "times": [],
        })
        for lv in wanted:
            level_time = levels[lv]["time"]
            if level_time is not None:
                # Keep full durations: optional speedups may be unavailable or rejected.
                level_time = int(round(level_time * (1 - time_reduction)))
            steps.append({"target": index, "level": lv, "time": level_time, "table_costs": levels[lv]["costs"]})

    steps = order_steps(steps, order)
    resources = list(city["availableResources"])
    reducers = busy_reducers(city)
    for step in steps:
        costs = level_cost(step.pop("table_costs"), cache["factor"], reducers)
        step["costs"] = costs
        step["missing"] = [max(0, costs[i] - resources[i]) for i in range(len(resources))]
        resources = [max(0, resources[i] - costs[i]) for i in range(len(resources))]
        raise_reducer(reducers, targets[step["target"]]["building"])
        summary = summaries[step["target"]]
        summary["costs"] = [a + b for a, b in zip(summary["costs"], costs)]
        summary["missing"] = [a + b for a, b in zip(summary["missing"], step["missing"])]
        if step["time"] is not None:
            summary["times"].append(step["time"])
    return {"steps": steps, "targets": summaries}


def step_runs(steps):
    """Consecutive levels of the same building go together: [{"target", "from", "upgradeTo"}]"""
    runs = []
    for step in steps:
        if runs and runs[-1]["target"] == step["target"]:
            runs[-1]["upgradeTo"] = step["level"]
        else:
            runs.append({"target": step["target"], "from": step["level"], "upgradeTo": step["level"]})
    return runs


async def transport_config(session, value, city_id, name):
    """{"origins": {resource: [city ids]}, "useFreighters", "useRounding"}"""
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("origins"), dict) or not value["origins"]:
        raise ValueError('{} must be an object like {{"origins": {{"marble": [1111, 2222]}}}} or null, got {!r}'.format(name, value))
    origins = {}
    for resource, cities in value["origins"].items():
        text = str(resource).strip().lower()
        if text.isdigit() and int(text) < len(RESOURCE_KEYS):
            text = RESOURCE_KEYS[int(text)]
        if text == "glass":
            text = "crystal"
        if text not in RESOURCE_KEYS:
            raise ValueError("{}.origins: unknown resource {!r}, use {}".format(name, resource, ", ".join(RESOURCE_KEYS)))
        if not isinstance(cities, (list, tuple)) or not cities:
            raise ValueError("{}.origins.{} must be a list of your city ids".format(name, text))
        ids = []
        for i, city in enumerate(cities):
            origin = await requireOwnCity(session, city, "{}.origins.{}[{}]".format(name, text, i))
            if origin == city_id:
                raise ValueError("{}.origins.{}: the city cannot send to itself".format(name, text))
            if origin not in ids:
                ids.append(origin)
        origins[text] = origins.get(text, []) + [i for i in ids if i not in origins.get(text, [])]
    return {
        "origins": origins,
        "useFreighters": asBool(value.get("useFreighters", False), name + ".useFreighters"),
        "useRounding": asBool(value.get("useRounding", True), name + ".useRounding"),
    }


def config_from_saved(buildings, shipments, expand_overall):
    """An older menu saved the city's buildings and the shipments it worked out"""
    transport = None
    for shipment in shipments or []:
        if not isinstance(shipment, dict):
            continue
        if transport is None:
            transport = {"origins": {}, "useFreighters": bool(shipment.get("useFreighters", False)),
                         "useRounding": bool(shipment.get("useRounding", True))}
        for resource, cities in (shipment.get("origins") or {}).items():
            key = RESOURCE_KEYS[int(resource)]
            for origin in cities or []:
                origin_id = str(origin.get("id")) if isinstance(origin, dict) else str(origin)
                if origin_id not in transport["origins"].setdefault(key, []):
                    transport["origins"][key].append(origin_id)
    return {
        "buildings": [
            {"position": b.get("position"), "upgradeTo": b.get("upgradeTo")} if isinstance(b, dict) else b
            for b in buildings or []
        ],
        "transport": transport,
        "expand": True if expand_overall is None else bool(expand_overall),
    }


async def _prepare(session, city_id, buildings, transport, expand, order):
    """(config, city, targets) of a constructionList config, checked"""
    if city_id is None:
        raise ValueError("city_id is needed")
    city_id = await requireOwnCity(session, city_id, "city_id")
    expand = asBool(expand, "expand")
    order = order_value(order)
    transport = await transport_config(session, transport, city_id, "transport")
    city = await getCityById(session, city_id)
    targets, done = await resolve_targets(session, city, buildings)
    if not targets:
        raise ValueError("nothing to build in {}: {}".format(city["name"], ", ".join(done)))
    checked = []
    for target in targets:
        item = {"position": target["position"], "building": target["building"], "upgradeTo": target["upgradeTo"]}
        own_transport = await transport_config(session, target["transport"], city_id, "buildings[{}].transport".format(target["item"]))
        if own_transport is not None:
            item["transport"] = own_transport
        checked.append(item)
    plan = await plan_steps(session, city, targets, order)
    for target, summary in zip(targets, plan["targets"]):
        if summary["upgradeTo"] < summary["requested"]:
            raise ValueError("{} can only be expanded up to level {}".format(target["name"], summary["upgradeTo"]))
    config = {"city_id": city_id, "buildings": checked, "transport": transport, "expand": expand, "order": order}
    return config, city, targets


async def prepare_constructionList(session, city_id=None, buildings=None, transport=None, expand=True, order="priority",
                                   city_name=None, shipments=None, expand_overall=None, wait_resources=None,
                                   construction_queue=None, total_time=None):
    """Checks the config of a constructionList task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : int or str
    buildings : list[dict]
        built or expanded one after another: {"position": a place or a building of the city,
        "building": what to build in an empty place (without position: the kind of building
        to expand, or to build if the city has none left), "upgradeTo": level, "new": optional,
        "transport": optional, like the top one}. The ones already at their level are left out
    transport : dict
        for every building without its own: {"origins": {"marble": [city ids], ...},
        "useFreighters": false, "useRounding": true}; null sends nothing
    expand : bool
        false only sends the resources
    order : str
        priority (the order of the list), time (shortest levels first) or cost (cheapest first)
    city_name, shipments, expand_overall, wait_resources, construction_queue, total_time :
        saved by older menus

    Returns
    -------
    config : dict
    """
    if shipments is not None or construction_queue is not None or city_name is not None:
        saved = config_from_saved(buildings, shipments, expand_overall)
        buildings, transport, expand = saved["buildings"], saved["transport"], saved["expand"]
    config, _, _ = await _prepare(session, city_id, buildings, transport, expand, order)
    return config


@task("constructionList", prepare=prepare_constructionList)
async def do_it(session, city_id=None, buildings=None, transport=None, expand=True, order="priority", city_name=None,
                shipments=None, expand_overall=None, wait_resources=None, construction_queue=None, total_time=None):
    """Sends the resources the upgrades lack, and builds and expands the buildings in the chosen order
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str
    buildings : list[dict]
        {"position", "building" (new ones), "upgradeTo", "transport" (optional)}
    transport : dict or None
    expand : bool
    order : str
    city_name, shipments, expand_overall, wait_resources, construction_queue, total_time :
        saved by older menus; the task works them out again
    """
    if shipments is not None or construction_queue is not None or city_name is not None:
        saved = config_from_saved(buildings, shipments, expand_overall)
        buildings, transport, expand = saved["buildings"], saved["transport"], saved["expand"]
    city = await getCityById(session, city_id)
    try:
        targets, done = await resolve_targets(session, city, buildings)
        order = order_value(order)
    except ValueError as e:
        msg = "{}: nothing was built: {}".format(city["name"], e)
        session.setStatus(msg)
        await sendToBot(session, msg)
        return
    if not targets:
        session.setStatus("{}: nothing to build: {}".format(city["name"], ", ".join(done)))
        return
    chronos_level, time_reduction = await getChronosForgeReduction(session, city)
    plan = await plan_steps(session, city, targets, order, time_reduction or 0.0)

    construction_queue = [step["time"] or 0 for step in plan["steps"]]
    total_time = sum(construction_queue) + max(0, int(city.get("endUpgradeTime", 0)) - int(time.time()))
    session.setStatus(
        "{}: queued {} upgrades | all done {}".format(
            city["name"], len(construction_queue), _formatEndTime(time.time() + total_time)
        )
    )
    info = "\nUpgrade building\n"
    building_log_name = targets[0]["name"] if len(targets) == 1 else "Multiple buildings"
    info = info + "City: {}\nBuilding: {}".format(city["name"], building_log_name)
    setInfoSignal(session, info)
    for target, summary in zip(targets, plan["targets"]):
        if summary["upgradeTo"] < summary["requested"]:
            await sendToBot(session, "{}: {} can only be expanded up to level {}".format(
                city["name"], target["name"], summary["upgradeTo"]))

    # the resources each building lacks, from the cities chosen for it
    shipment_tasks = []
    try:
        for target, summary in zip(targets, plan["targets"]):
            shipping = target["transport"] or transport
            if not shipping or sum(summary["missing"]) == 0:
                continue
            origins = {}
            for i, key in enumerate(RESOURCE_KEYS):
                if summary["missing"][i] > 0 and shipping["origins"].get(key):
                    origins[i] = [await getCityById(session, origin) for origin in shipping["origins"][key]]
            if not origins:
                continue
            t = asyncio.create_task(
                sendResourcesNeeded(
                    session,
                    str(city_id),
                    origins,
                    summary["missing"],
                    shipping.get("useFreighters", False),
                    shipping.get("useRounding", True),
                )
            )
            shipment_tasks.append(t)

        if shipment_tasks:
            await asyncio.sleep(0)
        if expand:
            failed = set()
            for n, run in enumerate(step_runs(plan["steps"])):
                if run["target"] in failed:
                    continue
                target = targets[run["target"]]
                waiting = len(shipment_tasks) > 0
                delay = n == 0
                if target["new"] and run["from"] == 1:
                    if not await build_new(session, str(city_id), target, waiting, construction_queue, delay):
                        failed.add(run["target"])
                        continue
                    delay = False
                    if run["upgradeTo"] == 1:
                        continue
                current = getCity(await session.get(city_url + str(city_id)))
                building = dict(current["position"][target["position"]], upgradeTo=run["upgradeTo"])
                if building["building"] == "empty" or (building["building"] != target["building"] and not building["isBusy"]):
                    await sendToBot(session, "{}: position {:d} holds {} instead of {}".format(
                        current["name"], target["position"], building["name"], target["name"]))
                    failed.add(run["target"])
                    continue
                if not await expandBuilding(session, str(city_id), building, waiting, construction_queue, delay):
                    failed.add(run["target"])
        else:
            if shipment_tasks:
                await asyncio.gather(*shipment_tasks)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if type(e).__name__ == "SessionExpiredError":
            raise
        msg = "Error in:\n{}\nCause:\n{}".format(info, traceback.format_exc())
        await sendToBot(session, msg)
    finally:
        for t in shipment_tasks:
            if not t.done():
                t.cancel()
        if shipment_tasks:
            await asyncio.gather(*shipment_tasks, return_exceptions=True)


def _formatUpgradeSummary(target, final_level, resourcesNeeded, times, missing=None, chronos_note=""):
    lines = [
        "Materials needed for {} ({}lv {:d} -> {:d}):".format(
            target["name"], "new, " if target["new"] else "", target["level"], final_level
        )
    ]
    for i, name in enumerate(materials_names):
        amount = resourcesNeeded[i]
        if amount == 0:
            continue
        lines.append("- {}: {}".format(name, addThousandSeparator(max(0, amount))))
    if times:
        lines.append("Construction time: {}".format(daysHoursMinutes(sum(times))))
    if chronos_note:
        lines.append(chronos_note)
    if missing and sum(missing) > 0:
        lines.append("")
        lines.append("Missing:")
        for r, name in enumerate(materials_names):
            if missing[r] > 0:
                lines.append("- {} of {}".format(addThousandSeparator(missing[r]), name.lower()))
    return "\n".join(lines)


def _city_label(city):
    name = city.get("name") or city.get("cityName") or str(city.get("id", ""))
    x = city.get("x") if city.get("x") not in (None, "") else city.get("islandXCoord")
    y = city.get("y") if city.get("y") not in (None, "") else city.get("islandYCoord")
    if x not in (None, "") and y not in (None, ""):
        return f"{name} [{x}:{y}]"
    return name


def _format_queue_info(targets, max_lines=3):
    if not targets:
        return None
    lines = ["Queued:"]
    shown = targets[:max_lines]
    for t in shown:
        prefix = "new, " if t["new"] else ""
        lines.append(
            f"  - {t['name']} (pos {t['position']}): {prefix}lv {t['level']} -> {t['upgradeTo']}"
        )
    if len(targets) > max_lines:
        lines.append(f"  ... +{len(targets) - max_lines} more")
    return "\n".join(lines)


def _construction_breadcrumb(city, *, building=None, targets=None, order=None, include_queue=False, extra=None):
    parts = [f"City: {_city_label(city)}"]
    if building is not None:
        if isinstance(building, dict):
            b_name = building.get("name", "?")
            if building.get("new"):
                if building.get("upgradeTo"):
                    parts.append(f"Building: {b_name} (New -> Lv {building['upgradeTo']})")
                else:
                    parts.append(f"Building: {b_name} (New)")
            else:
                cur_lv = building.get("level", 0)
                if building.get("upgradeTo"):
                    parts.append(f"Building: {b_name} (Lv {cur_lv} -> {building['upgradeTo']})")
                else:
                    parts.append(f"Building: {b_name} (Lv {cur_lv})")
        else:
            parts.append(f"Building: {building}")
    if targets is not None:
        parts.append(f"Queued: {len(targets)} building(s)")
    if order is not None:
        parts.append(f"Order: {order}")

    sections = [" | ".join(parts)]
    if include_queue and targets:
        q_info = _format_queue_info(targets)
        if q_info:
            sections.append(q_info)
    if extra:
        sections.append(str(extra))
    return "\n".join(sections)


def _format_compact_upgrade_lines(resourcesNeeded, times, missing=None, chronos_note=""):
    lines = []
    cost_parts = [
        f"{name} {addThousandSeparator(max(0, amount))}"
        for name, amount in zip(materials_names, resourcesNeeded)
        if amount > 0
    ]
    summary_parts = []
    if cost_parts:
        summary_parts.append("Costs: " + ", ".join(cost_parts))
    if times:
        summary_parts.append("Time: " + daysHoursMinutes(sum(times)))
    if summary_parts:
        lines.append(" | ".join(summary_parts))
    if chronos_note:
        lines.append(chronos_note)
    if missing and sum(missing) > 0:
        miss_parts = [
            f"{addThousandSeparator(missing[r])} {materials_names[r]}"
            for r in range(len(materials_names))
            if missing[r] > 0
        ]
        lines.append("Missing: " + ", ".join(miss_parts))
    return "\n".join(lines)


async def _choose_new_building_form(session, city, place, chosen, targets, allow_add_more):
    """Fetches ground options for an empty plot and collects building + target level on one form."""
    options, _ = await ground_options(session, city, place["position"])
    if not options:
        await tui_message(
            f"Position {place['position']}",
            f"Nothing can be built at position {place['position']}.",
            level="warning",
        )
        return None

    option_by_id = {}
    choices = []
    for idx, option in enumerate(options):
        key = str(option.get("buildingId") or idx)
        option_by_id[key] = option
        color = bcolors.GREEN if option["canAfford"] else bcolors.RED
        repeated = " (already chosen)" if option["building"] in chosen else ""
        label = f"{color}{option['name']}{bcolors.ENDC}{repeated}"
        choices.append((key, label))

    def _new_building_info(values):
        opt = option_by_id.get(values.get("building"))
        tl = values.get("target_level")
        b_txt = (
            f"{opt['name']} (New, Pos {place['position']}"
            + (f" -> Lv {tl}" if tl is not None else "")
            + ")"
            if opt is not None
            else f"Empty plot Pos {place['position']}"
        )
        return _construction_breadcrumb(
            city,
            building=b_txt,
            targets=targets,
            include_queue=bool(targets),
        )

    fields = [
        Field(
            "building",
            "Building",
            kind="select",
            default=choices[0][0],
            choices=choices,
            help_text="Green = can afford level 1 | Red = insufficient resources",
        ),
        Field(
            "target_level",
            "Build up to level",
            kind="int",
            default=1,
            required=True,
            min_val=1,
            help_text="Target level for this new building (1 = construct only)",
        ),
    ]
    if allow_add_more:
        fields.append(
            Field(
                "add_more",
                "Add another building",
                kind="bool",
                default=False,
                help_text="Queue another building in this city after this one",
            )
        )

    form = await tui_form(
        f"Build New Building — Position {place['position']} ({place.get('type', '?')})",
        fields,
        subtitle="Select building and target level",
        info_fn=_new_building_info,
        submit_label="Queue Building",
    )
    if form is None:
        return None

    option = option_by_id.get(form["building"])
    if option is None:
        return None
    return option, int(form["target_level"]), bool(form.get("add_more", False))


async def choose_places(session, cityId):
    """Asks which places to build or expand and up to which level.
    Parameters
    ----------
    session : ikabot.web.session.Session
    cityId : str

    Returns
    -------
    (city, targets) : tuple
        targets as resolve_targets returns them; None if the user exits/cancels
    """
    html = await session.get(city_url + str(cityId))
    city = getCity(html)

    targets = []
    while True:
        used_positions = {t["position"] for t in targets}
        upgradeable = [
            place
            for place in city["position"]
            if place["building"] != "empty"
            and not place.get("isMaxLevel", False)
            and place["position"] not in used_positions
        ]
        empty_plots = [
            place
            for place in city["position"]
            if place["building"] == "empty" and place["position"] not in used_positions
        ]

        if not upgradeable and not empty_plots:
            if not targets:
                await tui_message(
                    "Construction List",
                    f"No upgradeable buildings or empty plots available in {city['name']}.",
                    level="warning",
                )
                return city, None
            break

        action_choices = []
        if upgradeable:
            action_choices.append(
                ("upgrade", f"Upgrade existing building ({len(upgradeable)} available)")
            )
        if empty_plots:
            action_choices.append(
                ("new", f"Build on empty plot ({len(empty_plots)} available)")
            )
        if targets:
            action_choices.append(
                ("done", f"Continue with {len(targets)} queued building(s)")
            )

        building_choices = []
        for place in upgradeable:
            color = bcolors.GREEN if place.get("canUpgrade") else bcolors.RED
            lv = int(place["level"])
            lv_str = f"{lv}+" if place.get("isBusy") else str(lv)
            label = f"Pos {place['position']:>2} | lv {lv_str:<3} | {color}{place['name']}{bcolors.ENDC}"
            building_choices.append((place["position"], label))

        plot_choices = [
            (place["position"], f"Pos {place['position']:>2} | empty ({place.get('type', '?')})")
            for place in empty_plots
        ]
        place_by_pos = {place["position"]: place for place in city["position"]}
        remaining_slots = len(upgradeable) + len(empty_plots)

        def _place_info(values):
            act = values.get("action")
            if act == "upgrade":
                pos = values.get("position")
                pl = place_by_pos.get(pos)
                if pl is not None:
                    cur = int(pl["level"]) + (1 if pl.get("isBusy") else 0)
                    tl = values.get("target_level")
                    if tl is None:
                        tl_txt = f" -> Lv {cur + 1}"
                    elif tl <= cur:
                        tl_txt = f" -> Lv {tl} (must be > {cur})"
                    else:
                        tl_txt = f" -> Lv {tl}"
                    return _construction_breadcrumb(
                        city,
                        building=f"{pl['name']} (Lv {cur}{tl_txt})",
                        targets=targets,
                        include_queue=bool(targets),
                    )
            elif act == "new":
                pos = values.get("empty_plot")
                pl = place_by_pos.get(pos)
                if pl is not None:
                    return _construction_breadcrumb(
                        city,
                        building=f"Empty plot Pos {pos} ({pl.get('type', '?')})",
                        targets=targets,
                        include_queue=bool(targets),
                    )
            return _construction_breadcrumb(
                city,
                targets=targets,
                include_queue=bool(targets),
            )

        fields = [
            Field(
                "action",
                "Action",
                kind="select",
                default=action_choices[0][0],
                choices=action_choices,
            )
        ]
        if upgradeable:
            fields.extend(
                [
                    Field(
                        "position",
                        "Building",
                        kind="select",
                        default=building_choices[0][0],
                        choices=building_choices,
                        indent=2,
                        visible_when=lambda v: v.get("action") == "upgrade",
                        help_text="Green = can upgrade now | Red = insufficient resources",
                    ),
                    Field(
                        "target_level",
                        "Target level",
                        kind="int",
                        default="",
                        allow_empty=True,
                        min_val=1,
                        indent=2,
                        visible_when=lambda v: v.get("action") == "upgrade",
                        help_text="Leave blank for current level + 1",
                    ),
                ]
            )
            if remaining_slots > 1:
                fields.append(
                    Field(
                        "add_more",
                        "Add another building",
                        kind="bool",
                        default=False,
                        indent=2,
                        visible_when=lambda v: v.get("action") == "upgrade",
                        help_text="Queue another building after this one",
                    )
                )
        if empty_plots:
            fields.append(
                Field(
                    "empty_plot",
                    "Empty plot",
                    kind="select",
                    default=plot_choices[0][0],
                    choices=plot_choices,
                    indent=2,
                    visible_when=lambda v: v.get("action") == "new",
                    help_text="Next step loads buildable options for this plot",
                )
            )

        form = await tui_form(
            f"Construction List — {city['name']}",
            fields,
            subtitle="Choose a building to upgrade or an empty plot to build on",
            info_fn=_place_info,
            submit_label="Continue",
        )
        if form is None:
            return city, None

        action = form["action"]
        if action == "done":
            break

        if action == "upgrade":
            position = form["position"]
            place = place_by_pos[position]
            current_level = int(place["level"]) + (1 if place.get("isBusy") else 0)
            raw_target = form.get("target_level")
            final_level = (current_level + 1) if raw_target is None else int(raw_target)
            if final_level <= current_level:
                await tui_message(
                    "Invalid Target Level",
                    f"{place['name']} is already at level {current_level}. "
                    f"Target level must be greater than {current_level}.",
                    level="warning",
                )
                continue

            target = {
                "position": position,
                "building": place["building"],
                "name": place["name"],
                "new": False,
                "level": current_level,
                "upgradeTo": final_level,
                "item": len(targets),
                "transport": None,
            }
            targets.append(target)
            if remaining_slots <= 1 or not bool(form.get("add_more", False)):
                break
        else:
            position = form["empty_plot"]
            place = place_by_pos[position]
            new_res = await _choose_new_building_form(
                session,
                city,
                place,
                [t["building"] for t in targets if t["new"]],
                targets,
                allow_add_more=(remaining_slots > 1),
            )
            if new_res is None:
                continue
            option, final_level, add_more = new_res

            target = {
                "position": position,
                "building": option["building"],
                "name": option["name"],
                "new": True,
                "level": 0,
                "buildingId": option["buildingId"],
                "costs": option["costs"],
                "canAfford": option["canAfford"],
                "upgradeTo": final_level,
                "item": len(targets),
                "transport": None,
            }
            targets.append(target)
            if remaining_slots <= 1 or not add_more:
                break

    return city, targets if targets else None


async def _fetch_origin_cities(session, city_id):
    """Fetch own cities other than ``city_id`` with their current available resources."""
    cities_ids, cities = await getIdsOfCities(session)
    origins = {}
    for cid in cities_ids:
        if str(cid) == str(city_id):
            continue
        html = await session.get(city_url + str(cid))
        city_data = getCity(html)
        origins[str(cid)] = (cities.get(cid, {}), city_data)
    return origins


async def _construction_planner_non_tty(session, city_ids, cities_meta):
    """Non-TTY sequential multi-city planner fallback (never imports prompt_toolkit)."""
    city_cache = {}
    queued_by_city = {}
    order_by_city = {}
    city_queue_order = []

    while True:
        city = await chooseCity(
            session,
            title="Construction List — Select City",
            allow_none=True,
        )
        if city is None:
            break
        cid = str(city["id"])
        loaded_city, targets = await choose_places(session, cid)
        city_cache[cid] = loaded_city
        if targets:
            q = queued_by_city.setdefault(cid, {})
            for t in targets:
                q[int(t["position"])] = t
            if cid not in city_queue_order:
                city_queue_order.append(cid)
            if len(q) >= 2:
                selected_order = await tui_select(
                    f"Construction Order — {loaded_city['name']}",
                    [
                        ("priority", "In the order of the list (default)"),
                        ("time", "Shortest construction time first"),
                        ("cost", "Lowest resource cost first (all resources count the same)"),
                    ],
                    subtitle=f"Choose build order for {len(q)} queued buildings",
                    allow_cancel=True,
                    cancel_label="Cancel",
                )
                if selected_order is None:
                    return None
                order_by_city[cid] = selected_order

        if len(city_ids) <= 1:
            break
        another = await tui_confirm(
            "Construction List",
            "Queue buildings in another city before confirming?",
            default=False,
        )
        if not another:
            break

    ordered_cids = [cid for cid in city_queue_order if queued_by_city.get(cid)]
    if not ordered_cids:
        return None
    return ordered_cids, queued_by_city, order_by_city, city_cache


@configurator
async def constructionList(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    city_ids, cities_meta = await getIdsOfCities(session)
    if not city_ids:
        await tui_message(
            "Construction List",
            "No own cities found.",
            level="warning",
        )
        return None

    async def _load_city(cid):
        html = await session.get(city_url + str(cid))
        return getCity(html)

    async def _load_ground(city_obj, pos):
        opts, _ = await ground_options(session, city_obj, pos)
        return opts

    if tui_active():
        city_choices = format_city_choices(city_ids, cities_meta)
        plan_result = await tui_construction_planner(
            city_choices,
            load_city=_load_city,
            load_ground_options=_load_ground,
            title="Construction List",
        )
    else:
        plan_result = await _construction_planner_non_tty(
            session, city_ids, cities_meta
        )

    if plan_result is None:
        return None

    ordered_cids, queued_by_city, order_by_city, city_cache = plan_result
    num_cities = len(ordered_cids)
    tradegood_initials = [material_name[0] for material_name in materials_names]
    origin_cities_by_dest = {}
    city_configs = []
    summary_sections = []

    for city_pos, cid in enumerate(ordered_cids, start=1):
        city = city_cache.get(cid)
        if city is None:
            city = await _load_city(cid)
            city_cache[cid] = city

        targets = []
        for idx, raw_t in enumerate(queued_by_city[cid].values()):
            t = dict(raw_t)
            t["item"] = idx
            targets.append(t)
        if not targets:
            continue

        order = order_by_city.get(cid, "priority")
        city_tag = (
            f"City {city_pos}/{num_cities} — {city['name']}"
            if num_cities > 1
            else city["name"]
        )

        chronos_level, time_reduction = await getChronosForgeReduction(session, city)
        chronos_note = ""
        if time_reduction is None:
            chronos_note = (
                f"Could not read Chronoforge (lv {chronos_level}) reduction; "
                "construction times shown without it."
            )
            time_reduction = 0.0
        elif chronos_level > 0:
            chronos_note = (
                f"Chronoforge lv {chronos_level}: construction times -{time_reduction * 100:.3f}%"
            )

        # the help table ends at the building's last level
        cache = {}
        checked = []
        for target in targets:
            summary = (
                await plan_steps(session, city, [target], "priority", time_reduction, cache)
            )["targets"][0]
            levels_available = summary["upgradeTo"] - target["level"]
            if summary["upgradeTo"] < target["upgradeTo"]:
                if levels_available == 0:
                    await tui_message(
                        f"{city_tag} | {target['name']} — Max Level",
                        f"{_construction_breadcrumb(city, building=target, targets=targets)}\n\n"
                        f"{target['name']} cannot be expanded further. Skipping.",
                        level="warning",
                    )
                    continue
                cap_ok = await tui_confirm(
                    f"{city_tag} | {target['name']} — Level Cap",
                    f"{target['name']} only allows expanding {levels_available} more level(s) "
                    f"(up to lv {summary['upgradeTo']}).\nExpand {levels_available} level(s) instead?",
                    default=True,
                    info=_construction_breadcrumb(
                        city,
                        building=target,
                        targets=targets,
                        extra=chronos_note or None,
                    ),
                )
                if cap_ok is None:
                    return None
                if not cap_ok:
                    continue
                target["upgradeTo"] = summary["upgradeTo"]
            checked.append(target)
        targets = checked
        if not targets:
            continue

        confirmed_buildings = []
        expand_overall = True

        for i, target in enumerate(targets):
            plan = await plan_steps(
                session, city, confirmed_buildings + targets[i:], order, time_reduction, cache
            )
            summary = plan["targets"][len(confirmed_buildings)]
            resourcesNeeded = summary["costs"]
            missing = summary["missing"]
            final_level = summary["upgradeTo"]

            # Skip redundant confirmations when the city already has enough resources.
            if sum(missing) == 0:
                confirmed_buildings.append(target)
                continue

            compact_lines = _format_compact_upgrade_lines(
                resourcesNeeded,
                summary["times"],
                missing=missing,
                chronos_note=chronos_note,
            )

            if cid not in origin_cities_by_dest:
                origin_cities_by_dest[cid] = await _fetch_origin_cities(session, cid)
            origin_cities_cache = origin_cities_by_dest[cid]

            missing_resources = [r for r in range(len(missing)) if missing[r] > 0]
            provider_choices = {}
            provider_defaults = {}
            for r in missing_resources:
                candidates = [
                    (ocid, meta, cdata, int(cdata["availableResources"][r]))
                    for ocid, (meta, cdata) in origin_cities_cache.items()
                    if int(cdata["availableResources"][r]) > 0
                ]
                if candidates:
                    max_name = max(
                        len(str(meta.get("name") or cdata.get("name") or ocid))
                        for ocid, meta, cdata, _ in candidates
                    )
                    opts = []
                    defaults = []
                    for ocid, meta, cdata, avail in candidates:
                        cname = str(meta.get("name") or cdata.get("name") or ocid)
                        pad = " " * (max_name - len(cname) + 2)
                        tg_raw = meta.get("tradegood")
                        tg_int = int(tg_raw) if tg_raw is not None and str(tg_raw).isdigit() else None
                        tg_tag = (
                            f"({tradegood_initials[tg_int]})  "
                            if tg_int is not None and 0 <= tg_int < len(tradegood_initials)
                            else ""
                        )
                        label = f"{cname}{pad}{tg_tag}{addThousandSeparator(avail)} available"
                        opts.append((ocid, label))
                        if tg_int == int(r):
                            defaults.append(ocid)
                    provider_choices[r] = opts
                    provider_defaults[r] = defaults
                else:
                    provider_choices[r] = []
                    provider_defaults[r] = []

            def _has_shortfall(
                values,
                _miss_res=missing_resources,
                _miss=missing,
                _cache=origin_cities_cache,
            ):
                for r in _miss_res:
                    picked = values.get(f"providers_{r}") or []
                    avail = sum(
                        int(_cache[str(ocid)][1]["availableResources"][r])
                        for ocid in picked
                        if str(ocid) in _cache
                    )
                    if avail < _miss[r]:
                        return True
                return False

            def _building_transport_info(
                values,
                _city=city,
                _target=target,
                _targets=targets,
                _order=order,
                _final=final_level,
                _compact=compact_lines,
                _miss_res=missing_resources,
                _miss=missing,
                _pchoices=provider_choices,
                _cache=origin_cities_cache,
            ):
                base = _construction_breadcrumb(
                    _city,
                    building=dict(_target, upgradeTo=_final),
                    targets=_targets,
                    order=_order if len(_targets) > 1 else None,
                    extra=_compact,
                )
                if values.get("action") != "transport":
                    return base
                cov_parts = []
                for r in _miss_res:
                    picked = values.get(f"providers_{r}") or []
                    avail = sum(
                        int(_cache[str(ocid)][1]["availableResources"][r])
                        for ocid in picked
                        if str(ocid) in _cache
                    )
                    if not _pchoices[r]:
                        cov_parts.append(f"{materials_names[r]}: no providers")
                    elif avail >= _miss[r]:
                        cov_parts.append(f"{materials_names[r]}: {addThousandSeparator(avail)} OK")
                    else:
                        cov_parts.append(
                            f"{materials_names[r]}: {addThousandSeparator(avail)}/{addThousandSeparator(_miss[r])} short"
                        )
                return base + "\nSelected: " + " | ".join(cov_parts)

            transport_fields = [
                Field(
                    "action",
                    "Missing resources",
                    kind="select",
                    default="transport",
                    choices=[
                        ("transport", "Auto-transport missing resources & upgrade"),
                        ("upgrade_only", "Queue upgrade without sending resources"),
                        ("skip", "Skip this building"),
                    ],
                ),
                Field(
                    "use_freighters",
                    "Ship type",
                    kind="select",
                    default=False,
                    choices=[
                        (False, "Trade ships (default)"),
                        (True, "Freighters"),
                    ],
                    indent=2,
                    section="Resource Transport",
                    visible_when=lambda v: v.get("action") == "transport",
                ),
                Field(
                    "use_rounding",
                    "Round up amounts",
                    kind="bool",
                    default=True,
                    indent=2,
                    visible_when=lambda v: v.get("action") == "transport",
                    help_text="Round up transport amounts (capped at each city's available stock)",
                ),
            ]
            for r in missing_resources:
                if provider_choices[r]:
                    transport_fields.append(
                        Field(
                            f"providers_{r}",
                            f"{materials_names[r]} providers (need {addThousandSeparator(missing[r])})",
                            kind="multi_select",
                            default=provider_defaults[r],
                            choices=provider_choices[r],
                            indent=2,
                            visible_when=lambda v: v.get("action") == "transport",
                            help_text="Toggle provider cities with [Space]",
                        )
                    )
            transport_fields.append(
                Field(
                    "expand_if_short",
                    "Expand anyway if short",
                    kind="bool",
                    default=False,
                    indent=2,
                    visible_when=lambda v, _fn=_has_shortfall: v.get("action") == "transport" and _fn(v),
                    help_text="Selected providers do not cover all missing resources; try expanding anyway?",
                )
            )

            form = await tui_form(
                f"{city_tag} | {target['name']} (lv {target['level']} -> {final_level})",
                transport_fields,
                subtitle="Configure resource transport for this building",
                info_fn=_building_transport_info,
                submit_label="Confirm",
            )
            if form is None:
                return None

            choice_action = form["action"]
            if choice_action == "skip":
                continue
            if choice_action == "transport":
                non_empty = {}
                for r in missing_resources:
                    picked_cids = [str(ocid) for ocid in (form.get(f"providers_{r}") or [])]
                    if picked_cids:
                        non_empty[RESOURCE_KEYS[int(r)]] = picked_cids
                if non_empty:
                    target["transport"] = {
                        "origins": non_empty,
                        "useFreighters": bool(form.get("use_freighters", False)),
                        "useRounding": bool(form.get("use_rounding", True)),
                    }
                if _has_shortfall(form) and not bool(form.get("expand_if_short", False)):
                    if not non_empty:
                        continue
                    expand_overall = False

            confirmed_buildings.append(target)

        if not confirmed_buildings:
            continue

        plan = await plan_steps(session, city, confirmed_buildings, order, time_reduction, cache)
        total_time = sum(step["time"] or 0 for step in plan["steps"])
        active_time = int(city.get("endUpgradeTime", 0)) - int(time.time())
        total_time += max(0, active_time)

        queued_lines = [
            f"  - {t['name']} (pos {t['position']}): {'new, ' if t.get('new') else ''}lv {t['level']} -> {t['upgradeTo']}"
            for t in confirmed_buildings
        ]
        summary_sections.append(
            f"City: {_city_label(city)}\n"
            f"Order: {order}\n"
            f"Expand buildings: {'Yes' if expand_overall else 'No (transport only)'}\n"
            f"Total construction time: {daysHoursMinutes(total_time)}\n"
            + "\n".join(queued_lines)
        )

        city_configs.append(
            {
                "session": session,
                "city_id": str(cid),
                "buildings": [
                    dict(
                        {"position": t["position"], "building": t["building"], "upgradeTo": t["upgradeTo"]},
                        **({"transport": t["transport"]} if t.get("transport") else {}),
                    )
                    for t in confirmed_buildings
                ],
                "transport": None,
                "expand": expand_overall,
                "order": order,
            }
        )

    if not city_configs:
        return None

    await tui_message(
        "Construction List Queued",
        "\n\n".join(summary_sections),
        level="success",
    )

    if len(city_configs) == 1:
        return city_configs[0]
    return city_configs

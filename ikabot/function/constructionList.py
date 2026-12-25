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
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import *
from ikabot.helpers.planRoutes import *
from ikabot.helpers.resources import getAvailableResources
from ikabot.helpers.signals import setInfoSignal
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
    cities_ids : list[int]
    cities : dict[int, dict]
    city_id : int
    resource : int
    missing : int
    """
    send_resources_flag = True
    expand_flag = True

    banner()
    print("From what cities obtain {}?".format(materials_names[resource].lower()))

    tradegood_initials = [material_name[0] for material_name in materials_names]
    maxName = max(
        [len(cities[city]["name"]) for city in cities if cities[city]["id"] != city_id]
    )

    origin_cities = []
    total_available = 0
    for cityId in cities_ids:
        if cityId == city_id:
            continue

        html = await session.get(city_url + cityId)
        city = getCity(html)

        available = city["availableResources"][resource]
        if available == 0:
            continue

        # ask the user it this city should provide resources
        tradegood_initial = tradegood_initials[int(cities[cityId]["tradegood"])]
        pad = " " * (maxName - len(cities[cityId]["name"]))
        is_producer = (int(cities[cityId]["tradegood"]) == int(resource))
        msg = "{}{} ({}): {} [{}]:".format(
            pad,
            cities[cityId]["name"],
            tradegood_initial,
            addThousandSeparator(available),
            ("y/N", "Y/n")[is_producer == True]
        )
        choice = read(msg=msg, values=["Y", "y", "N", "n", ""], default=("N", "Y")[is_producer == True])
        if choice.lower() == "n":
            continue

        # if so, save the city and calculate the total amount resources to send
        total_available += available
        origin_cities.append(city)
        # if we have enough resources, return
        if total_available >= missing:
            return origin_cities, send_resources_flag, expand_flag

    # if we reach this part, there are not enough resources to expand the building
    print("\nThere are not enough resources.")

    if len(origin_cities) > 0:
        print("\nSend the resources anyway? [Y/n]")
        choice = read(values=["y", "Y", "n", "N", ""])
        if choice.lower() == "n":
            send_resources_flag = False

    print("\nTry to expand the building anyway? [y/N]")
    choice = read(values=["y", "Y", "n", "N", ""])
    if choice.lower() == "n" or choice == "":
        expand_flag = False

    return origin_cities, send_resources_flag, expand_flag


async def sendResourcesMenu(session, city_id, missing):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : int
    missing : list[int, int]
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
        send_resources_flag = current_send_resources
        expand_flag = current_expand
        if send_resources_flag is False and expand_flag:
            print("\nThe building will be expanded if possible.")
            enter()
            return None, expand_flag
        elif send_resources_flag is False:
            return None, expand_flag
        origins[resource] = origin_cities

    if expand_flag:
        print("\nThe resources will be sent and the building will be expanded if possible.")
    else:
        print("\nThe resources will be sent.")

    enter()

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


def _printUpgradeSummary(target, final_level, resourcesNeeded, times):
    print("\nMaterials needed for {} ({}lv {:d} -> {:d}):".format(
        target["name"], "new, " if target["new"] else "", target["level"], final_level))
    for i, name in enumerate(materials_names):
        amount = resourcesNeeded[i]
        if amount == 0:
            continue
        print("- {}: {}".format(name, addThousandSeparator(max(0, amount))))
    if times:
        print("Construction time: {}".format(daysHoursMinutes(sum(times))))
    print("")


async def _choose_new_building(session, city, place, chosen):
    """Asks which building to build in an empty place; None skips it"""
    options, _ = await ground_options(session, city, place["position"])
    if not options:
        print("Nothing can be built at position {:d}.".format(place["position"]))
        enter()
        return None
    banner()
    print("Position {:d} ({}): what building do you want to build?\n".format(place["position"], place["type"]))
    for i, option in enumerate(options, start=1):
        color = bcolors.GREEN if option["canAfford"] else bcolors.RED
        repeated = " (already chosen)" if option["building"] in chosen else ""
        print("({:d}) {}{}{}{}".format(i, color, option["name"], bcolors.ENDC, repeated))
    print(
        "\n{}Green{} = can afford level 1 | {}Red{} = insufficient resources | (0) Skip".format(
            bcolors.GREEN, bcolors.ENDC, bcolors.RED, bcolors.ENDC
        )
    )
    selected = read(min=0, max=len(options))
    if selected == 0:
        return None
    return options[selected - 1]


async def choose_places(session, cityId):
    """Asks which places to build or expand and up to which level
    Parameters
    ----------
    session : ikabot.web.session.Session
    cityId : int

    Returns
    -------
    (city, targets) : tuple
        targets as resolve_targets returns them; None if the user exits
    """
    html = await session.get(city_url + cityId)
    city = getCity(html)

    banner()
    print("Which places do you want to build or expand? Separate numbers with commas (7, 1, 3, 5, ...)\n")
    print("(Enter)\texit")
    for place in city["position"]:
        if place["building"] == "empty":
            print("({:d})\t\t{}empty ({}){}".format(place["position"], bcolors.STONE, place.get("type", "?"), bcolors.ENDC))
            continue
        level = place["level"]
        if place["isMaxLevel"] is True:
            color = bcolors.BLACK
        elif place["canUpgrade"] is True:
            color = bcolors.GREEN
        else:
            color = bcolors.RED
        level = " " + str(level) if level < 10 else str(level)
        if place["isBusy"]:
            level = level + "+"
        print("({:d})\tlv:{}\t{}{}{}".format(place["position"], level, color, place["name"], bcolors.ENDC))

    selected = [text.strip() for text in str(read(empty=True)).split(",")]
    selected = [int(text) for text in selected if text.isdigit() and int(text) < len(city["position"])]
    if not selected:
        return city, None

    targets = []
    for position in selected:
        if any(target["position"] == position for target in targets):
            continue
        place = city["position"][position]
        if place["building"] == "empty":
            option = await _choose_new_building(session, city, place, [t["building"] for t in targets if t["new"]])
            if option is None:
                continue
            target = {"position": position, "building": option["building"], "name": option["name"], "new": True,
                      "level": 0, "buildingId": option["buildingId"], "costs": option["costs"],
                      "canAfford": option["canAfford"]}
            banner()
            print("building:{} (new, position {:d})".format(option["name"], position))
            final_level = read(min=1, msg="build up to level:")
        else:
            current_level = int(place["level"])
            # if the building is being expanded, add 1 level
            if place["isBusy"]:
                current_level += 1
            target = {"position": position, "building": place["building"], "name": place["name"], "new": False,
                      "level": current_level}
            banner()
            print("building:{}".format(place["name"]))
            print("current level:{}".format(current_level))
            final_level = read(min=current_level, msg="increase to level:")
        if final_level <= target["level"]:
            continue
        target.update(upgradeTo=final_level, item=len(targets), transport=None)
        targets.append(target)
    return city, targets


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
    banner()
    print("In which city do you want to build or expand buildings?")
    city = await chooseCity(session)
    cityId = city["id"]
    city, targets = await choose_places(session, cityId)
    if not targets:
        return None

    chronos_level, time_reduction = await getChronosForgeReduction(session, city)
    if time_reduction is None:
        print("\nCould not read the Chronoforge (lv {:d}) reduction, construction times are shown without it.".format(chronos_level))
        time_reduction = 0.0
    elif chronos_level > 0:
        print("\nChronoforge lv {:d}: construction times -{:.3f}%".format(chronos_level, time_reduction * 100))

    # the help table ends at the building's last level
    cache = {}
    checked = []
    for target in targets:
        summary = (await plan_steps(session, city, [target], "priority", time_reduction, cache))["targets"][0]
        levels_available = summary["upgradeTo"] - target["level"]
        if levels_available < target["upgradeTo"] - target["level"]:
            print(
                "This building only allows you to expand {:d} more levels".format(
                    levels_available
                )
            )
            msg = "Expand {:d} levels? [Y/n]:".format(levels_available)
            rta = read(msg=msg, values=["Y", "y", "N", "n", ""])
            if rta.lower() == "n" or levels_available == 0:
                print(f"\nSkipping {target['name']}.\n")
                continue
            # the task would otherwise try the levels the building does not have
            target["upgradeTo"] = summary["upgradeTo"]
        checked.append(target)
    targets = checked
    if not targets:
        return None

    order = "priority"
    if len(targets) > 1:
        print("\nIn which order do you want to build the levels?")
        print("(1) In the order of the list (default)")
        print("(2) Shortest construction time first")
        print("(3) Lowest resource cost first (all resources count the same)")
        selected_order = read(min=1, max=3, digit=True, empty=True)
        order = ORDERS[int(selected_order or 1) - 1]

    confirmed_buildings = []
    expand_overall = True

    for i, target in enumerate(targets):
        # what this building costs and lacks, as if the ones not asked yet are kept too
        plan = await plan_steps(session, city, confirmed_buildings + targets[i:], order, time_reduction, cache)
        summary = plan["targets"][len(confirmed_buildings)]
        resourcesNeeded = summary["costs"]
        missing = summary["missing"]
        final_level = summary["upgradeTo"]

        # show missing resources to the user
        if sum(missing) > 0:
            _printUpgradeSummary(target, final_level, resourcesNeeded, summary["times"])

            print("Missing:")
            for r in range(len(materials_names)):
                if missing[r] <= 0:
                    continue
                name = materials_names[r].lower()
                print("{} of {}".format(addThousandSeparator(missing[r]), name))
            print("")

            # if the user wants, send the resources from the selected cities
            print("Automatically transport resources? [Y/n]")
            rta = read(values=["y", "Y", "n", "N", ""])
            if rta.lower() == "n":
                print("Proceed anyway? [Y/n]")
                rta = read(values=["y", "Y", "n", "N", ""])
                if rta.lower() == "n":
                    print(f"\nSkipping {target['name']} due to user cancellation.\n")
                    continue  # If it cancels, we skip it and it is NOT added to confirm_buildings
            else:
                print("What type of ships do you want to use? (Default: Trade ships)")
                print("(1) Trade ships")
                print("(2) Freighters")
                shiptype = read(min=1, max=2, digit=True, empty=True)
                if shiptype == '':
                    shiptype = 1
                if shiptype == 1:
                    useFreighters = False
                elif shiptype == 2:
                    useFreighters = True
                print("Round up transport amounts? [Y/n]")
                print("(amounts will be rounded up but capped at what each city can provide)")
                rta_round = read(values=["y", "Y", "n", "N", ""])
                useRounding = rta_round.lower() != "n"
                origins, current_expand = await sendResourcesMenu(session, cityId, missing)

                if not current_expand:
                    expand_overall = False

                if origins:
                    non_empty = {
                        RESOURCE_KEYS[int(resource)]: [str(origin["id"]) for origin in cities]
                        for resource, cities in origins.items()
                        if cities
                    }
                    if non_empty:
                        target["transport"] = {
                            "origins": non_empty,
                            "useFreighters": useFreighters,
                            "useRounding": useRounding,
                        }
        else:
            _printUpgradeSummary(target, final_level, resourcesNeeded, summary["times"])

            print("You have enough materials")
            print("Proceed? [Y/n]")
            rta = read(values=["y", "Y", "n", "N", ""])
            if rta.lower() == "n":
                print(f"\nSkipping {target['name']} due to user cancellation.\n")
                continue  # If it cancels, we skip it and it is NOT added to confirm_buildings

        confirmed_buildings.append(target)

    # every shipment belongs to a confirmed building: without buildings there is nothing to do
    if not confirmed_buildings:
        return None

    plan = await plan_steps(session, city, confirmed_buildings, order, time_reduction, cache)
    total_time = sum(step["time"] or 0 for step in plan["steps"])
    active_time = int(city.get("endUpgradeTime", 0)) - int(time.time())
    total_time += max(0, active_time)
    print("\nTotal construction time: {}".format(daysHoursMinutes(total_time)))

    # the task works out the costs, what is missing and the times again when it starts: the
    # config keeps the buildings, their levels and where their resources come from
    return {
        "session": session,
        "city_id": str(cityId),
        "buildings": [
            dict({"position": target["position"], "building": target["building"], "upgradeTo": target["upgradeTo"]},
                 **({"transport": target["transport"]} if target.get("transport") else {}))
            for target in confirmed_buildings
        ],
        "transport": None,
        "expand": expand_overall,
        "order": order,
    }

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import re
import time
import traceback
import unicodedata

from ikabot.config import *
from ikabot.helpers.botComm import sendToBot, sendToBotDebug
from ikabot.helpers.getJson import getCity, getIsland
from ikabot.helpers.pedirInfo import getIdsOfCities
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asInt
from ikabot.helpers.tui import Field, tui_form, tui_message, tui_select
from ikabot.helpers.varios import daysHoursMinutes, getDateTime, wait

MAX_WONDER_ACTIVATION_LEVEL = 5

# fixed per-wonder-type shortcut letter, independent of the account's menu
# order (same 8 types as ikabot/function/dumpWorld.py's wonder_dict)
WONDER_SHORTCUTS = {
    "1": "f",  # Hephaistos
    "2": "h",  # Hades
    "3": "d",  # Demeter
    "4": "a",  # Athene
    "5": "m",  # Hermes
    "6": "r",  # Ares
    "7": "p",  # Poseidon
    "8": "c",  # Colossus
}

# the wonder types by their god's name, for configs
WONDER_NAMES = {
    "1": "hephaistos",
    "2": "hades",
    "3": "demeter",
    "4": "athene",
    "5": "hermes",
    "6": "ares",
    "7": "poseidon",
    "8": "colossus",
}
WONDER_TYPES = {name: number for number, name in WONDER_NAMES.items()}
WONDER_TYPES["athena"] = "4"
WONDER_TYPES["hephaestus"] = "1"


def wonder_letters(name):
    """
    Parameters
    ----------
    name : str

    Returns
    -------
    list[str] : the letters of `name`, accent-stripped and lowercased, in order
    """
    decomposed = unicodedata.normalize("NFKD", name)
    return [c.lower() for c in decomposed if c.isalpha()]


def assign_shortcut_letters(islands):
    """
    Parameters
    ----------
    islands : list[dict]

    Returns
    -------
    list[str or None] : one shortcut letter per island (same order/length as
        `islands`), unique among the returned letters, falling back to the
        first free letter of the wonder's name when its type has no fixed
        shortcut or that shortcut is already taken
    """
    used = set()
    letters = []
    for island in islands:
        letter = WONDER_SHORTCUTS.get(island["wonder"])
        if letter is None or letter in used:
            letter = next((c for c in wonder_letters(island["wonderName"]) if c not in used), None)
        if letter is not None:
            used.add(letter)
        letters.append(letter)
    return letters


def find_temple_position(city):
    """
    Parameters
    ----------
    city : dict
        a city dict as returned by getCity

    Returns
    -------
    str or None : the "position" index of the city's temple, or None if it has none
    """
    for i in range(len(city["position"])):
        if city["position"][i]["building"] == "temple":
            return str(i)
    return None


async def get_temple_info(session, city):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
        a city dict as returned by getCity, with "pos" set to the temple's position

    Returns
    -------
    dict : {"level": int, "available": bool, "available_in": int or None}
    """
    params = {
        "view": "temple",
        "cityId": city["id"],
        "position": city["pos"],
        "backgroundView": "city",
        "currentCityId": city["id"],
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    data = await session.post(params=params)
    data = json.loads(data, strict=False)
    html = data[1][1][1]
    match = re.search(r'<div id="wonderLevelDisplay"[^>]*>\s*(\d+)\s*</div>', html)
    level = int(match.group(1)) if match else 0

    data = data[2][1]
    available = data["js_WonderViewButton"]["buttonState"] == "enabled"
    available_in = None
    if available is False:
        for elem in data:
            if isinstance(data[elem], dict) and "countdown" in data[elem]:
                enddate = data[elem]["countdown"]["enddate"]
                currentdate = data[elem]["countdown"]["currentdate"]
                available_in = int(float(enddate)) - int(float(currentdate))
                break

    return {"level": level, "available": available, "available_in": available_in}


# which island each of the player's temple-holding cities sits on, and each
# island's own (static) data -- neither changes during a run, so caching them
# lets repeated obtainMiraclesAvailable calls (e.g. from refresh_best_city
# inside a long do_it loop) skip straight to just re-checking temple level and
# availability, instead of re-fetching every city and island each time.
# A city missing from _CITY_TEMPLE_CACHE is always re-checked (never cached
# as "no temple"), so a newly-built temple is picked up on the next call.
_CITY_TEMPLE_CACHE = {}
_ISLAND_CACHE = {}


async def obtainMiraclesAvailable(session):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session

    Returns
    -------
    islands: list[dict]
    """
    ids, cities = await getIdsOfCities(session)
    islands = {}
    world_key = (
        getattr(session, "mail", None),
        getattr(session, "mundo", None),
        getattr(session, "servidor", None),
        getattr(session, "username", None),
    )

    for city_id in cities:
        city_info = cities[city_id]
        city_cache_key = (world_key, city_id)
        temple_city = _CITY_TEMPLE_CACHE.get(city_cache_key)

        if temple_city is None:
            html = await session.get(city_url + str(city_info["id"]))
            city = getCity(html)
            pos = find_temple_position(city)
            if pos is None:
                continue
            temple_city = {"id": city["id"], "name": city["name"], "islandId": city["islandId"], "pos": pos}
            _CITY_TEMPLE_CACHE[city_cache_key] = temple_city

        island_id = temple_city["islandId"]
        island_cache_key = (world_key, island_id)
        cached_island = _ISLAND_CACHE.get(island_cache_key)
        if cached_island is None:
            html = await session.get(island_url + island_id)
            cached_island = getIsland(html)
            _ISLAND_CACHE[island_cache_key] = cached_island

        target_island = islands.get(island_id)
        if target_island is None:
            target_island = dict(cached_island)
            target_island["activable"] = False
            islands[island_id] = target_island

        temple_info = await get_temple_info(session, temple_city)

        # wonder level belongs to the island, not the temple; keep the highest
        # instance of this wonder type across all islands (preferring a ready one on ties)
        existing_best = next(
            (isl for isl in islands.values() if isl["activable"] and isl["wonder"] == target_island["wonder"]),
            None,
        )
        if existing_best is not None:
            better = temple_info["level"] > existing_best["wonderActivationLevel"]
            if not better and temple_info["level"] == existing_best["wonderActivationLevel"]:
                if temple_info["available"] and not existing_best["available"]:
                    better = True
                elif (
                    not temple_info["available"]
                    and not existing_best["available"]
                    and temple_info["available_in"] is not None
                    and (
                        existing_best.get("available_in") is None
                        or temple_info["available_in"] < existing_best["available_in"]
                    )
                ):
                    better = True
            if better:
                existing_best["activable"] = False
            else:
                continue

        target_island["activable"] = True
        target_island["ciudad"] = temple_city
        target_island["wonderActivationLevel"] = temple_info["level"]
        target_island["available"] = temple_info["available"]
        if temple_info["available"] is False:
            target_island["available_in"] = temple_info["available_in"]

    # only return island which wonder we can activate
    return [island for island in islands.values() if island["activable"]]


async def activateMiracleHttpCall(session, island):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    island : dict

    Returns
    -------
    json : dict
    """
    params = {
        "action": "CityScreen",
        "cityId": island["ciudad"]["id"],
        "function": "activateWonder",
        "position": island["ciudad"]["pos"],
        "backgroundView": "city",
        "currentCityId": island["ciudad"]["id"],
        "templateView": "temple",
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    response = await session.post(params=params)
    return json.loads(response, strict=False)


async def chooseIsland(islands):
    """
    Parameters
    ----------
    islands : list[dict]

    Returns
    -------
    island : dict | None
    """
    # Sort islands by level descending, then by name
    sorted_islands = sorted(islands, key=lambda x: (-x["wonderActivationLevel"], x["wonderName"]))
    letters = assign_shortcut_letters(sorted_islands)

    choices = []
    for island, letter in zip(sorted_islands, letters):
        tag = "[{}] ".format(letter.upper()) if letter else ""
        if island["available"]:
            label = "{}{} (level {}) — Ready".format(
                tag, island["wonderName"], island["wonderActivationLevel"]
            )
        else:
            label = "{}{} (level {}) — available in: {}".format(
                tag,
                island["wonderName"],
                island["wonderActivationLevel"],
                daysHoursMinutes(island["available_in"]),
            )
        choices.append((island, label))

    return await tui_select(
        "Activate Miracle",
        choices,
        subtitle="Which miracle do you want to activate?",
        allow_cancel=True,
        cancel_label="Back",
        shortcuts=letters,
    )


async def wait_for_miracle(session, island):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    island : dict
    """
    while True:
        params = {
            "view": "temple",
            "cityId": island["ciudad"]["id"],
            "position": island["ciudad"]["pos"],
            "backgroundView": "city",
            "currentCityId": island["ciudad"]["id"],
            "actionRequest": actionRequest,
            "ajax": "1",
        }
        temple_response = await session.post(params=params)
        temple_response = json.loads(temple_response, strict=False)
        temple_response = temple_response[2][1]

        for elem in temple_response:
            if isinstance(temple_response[elem], dict) and "countdown" in temple_response[elem]:
                enddate = temple_response[elem]["countdown"]["enddate"]
                currentdate = temple_response[elem]["countdown"]["currentdate"]
                wait_time = int(float(enddate)) - int(float(currentdate))
                next_activation_time = time.time() + wait_time
                session.setStatus(
                    f"Miracle {island['wonderName']} is activated. Available at: {getDateTime(next_activation_time)}"
                )
                break
        else:
            available = (
                temple_response["js_WonderViewButton"]["buttonState"] == "enabled"
            )
            if available:
                return
            else:
                wait_time = 60

        msg = "I wait {:d} seconds to activate the miracle {}".format(
            wait_time, island["wonderName"]
        )
        await sendToBotDebug(session, msg, debugON_activateMiracle)
        await wait(wait_time + 5)


async def refresh_best_city(session, island):
    """
    Re-reads the live level of the selected wonder (it can drop after the
    task started) and switches `island` to the highest-level instance of its
    wonder type if it is no longer the best.

    Parameters
    ----------
    session : ikabot.web.session.Session
    island : dict
    """
    current = await get_temple_info(session, island["ciudad"])
    island["wonderActivationLevel"] = current["level"]
    if current["level"] >= MAX_WONDER_ACTIVATION_LEVEL:
        return

    candidates = await obtainMiraclesAvailable(session)
    best = next((isl for isl in candidates if isl["wonder"] == island["wonder"]), None)

    if best is None or best["ciudad"]["id"] == island["ciudad"]["id"]:
        return

    msg = "Switching miracle {} activation from {} (level {}) to {} (level {})".format(
        island["wonderName"],
        island["ciudad"]["name"],
        island["wonderActivationLevel"],
        best["ciudad"]["name"],
        best["wonderActivationLevel"],
    )
    await sendToBotDebug(session, msg, debugON_activateMiracle)

    island["ciudad"] = best["ciudad"]
    island["wonderActivationLevel"] = best["wonderActivationLevel"]
    island["available"] = best["available"]
    if best["available"] is False:
        island["available_in"] = best["available_in"]


def wonder_type(value):
    """The wonder type ("1" to "8") from its number or its god's name
    Parameters
    ----------
    value : int or str

    Returns
    -------
    wonder : str
    """
    text = "" if value is None or isinstance(value, bool) else str(value).strip()
    if text.isdigit() and str(int(text)) in WONDER_NAMES:
        return str(int(text))
    name = "".join(wonder_letters(text))
    if name in WONDER_TYPES:
        return WONDER_TYPES[name]
    raise ValueError(
        "wonder must be a number from 1 to 8 or a god's name ({}), got {!r}".format(
            ", ".join(WONDER_NAMES.values()), value
        )
    )


async def find_wonder(session, wonder):
    """The best island (highest wonder level) of this wonder type among the islands
    where the user has a temple, as returned by obtainMiraclesAvailable
    Parameters
    ----------
    session : ikabot.web.session.Session
    wonder : str
        the wonder type, "1" to "8"

    Returns
    -------
    island : dict
    """
    islands = await obtainMiraclesAvailable(session)
    island = next((isl for isl in islands if str(isl["wonder"]) == wonder), None)
    if island is None:
        yours = ", ".join(
            "{} = {} (level {})".format(
                WONDER_NAMES.get(str(isl["wonder"]), isl["wonder"]), isl["wonderName"], isl["wonderActivationLevel"]
            )
            for isl in islands
        )
        raise ValueError(
            "none of your cities with a temple is on an island with the {} wonder. {}".format(
                WONDER_NAMES[wonder], "Your wonders: " + yours if yours else "None of your cities has a temple"
            )
        )
    return island


async def prepare_activateMiracle(session, wonder=None, iterations=1, island=None):
    """Checks the config of an activateMiracle task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    wonder : int or str
        the wonder type, 1 to 8, or its god's name (e.g. "hermes")
    iterations : int
        how many times to activate it, each time as soon as it is available
    island : dict
        an older menu saved the whole island instead of ``wonder``

    Returns
    -------
    config : dict
    """
    if wonder is None and isinstance(island, dict):
        wonder = island.get("wonder")
    if wonder is None:
        raise ValueError(
            "wonder is needed: a number from 1 to 8 or a god's name ({})".format(", ".join(WONDER_NAMES.values()))
        )
    wonder = wonder_type(wonder)
    iterations = asInt(iterations, "iterations", minimum=1)
    await find_wonder(session, wonder)
    return {"wonder": wonder, "iterations": iterations}


@task("activateMiracle", prepare=prepare_activateMiracle)
async def do_it(session, wonder=None, iterations=1, island=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    wonder : str
        the wonder type, "1" to "8"; the task looks for the island with its highest level
    iterations : int
    island : dict
        an older menu saved the whole island instead of ``wonder``
    """
    if wonder is None:
        wonder = island["wonder"]
    try:
        island = await find_wonder(session, wonder_type(wonder))
    except ValueError as e:
        msg = "The miracle was not activated: {}".format(e)
        session.setStatus(msg)
        await sendToBot(session, msg)
        return

    info ="\nI activate the miracle {} {:d} times\n".format(
        island["wonderName"], iterations
    )
    setInfoSignal(session, info)
    iterations_left = iterations
    session.setStatus(f"Waiting to activate {island['wonderName']}...")
    for i in range(iterations):

        await wait_for_miracle(session, island)
        await refresh_best_city(session, island)
        await wait_for_miracle(session, island)

        response = await activateMiracleHttpCall(session, island)

        if response[1][1][0] == "error":
            msg = "The miracle {} could not be activated.".format(
                island["wonderName"]
            )
            await sendToBot(session, msg)
            return
        iterations_left -= 1
        session.setStatus(
            f"Activated {island['wonderName']} (level {island['wonderActivationLevel']}, {island['ciudad']['name']}) @{getDateTime()}, iterations left: {iterations_left}"
        )
        msg = "Miracle {} (level {}, {}) successfully activated".format(
            island["wonderName"], island["wonderActivationLevel"], island["ciudad"]["name"]
        )
        await sendToBotDebug(session, msg, debugON_activateMiracle)


@configurator
async def activateMiracle(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    islands = await obtainMiraclesAvailable(session)
    if not islands:
        await tui_message(
            "Activate Miracle",
            "There are no miracles available.",
            level="warning",
        )
        return None

    sorted_islands = sorted(
        islands, key=lambda x: (-x["wonderActivationLevel"], x["wonderName"])
    )
    letters = assign_shortcut_letters(sorted_islands)
    islands_by_wonder = {}
    island_choices = []
    for isl, letter in zip(sorted_islands, letters):
        w_key = str(isl["wonder"])
        islands_by_wonder[w_key] = isl
        tag = f"[{letter.upper()}] " if letter else ""
        if isl["available"]:
            status = "Ready"
        elif isl.get("available_in") is not None:
            status = f"cooldown: {daysHoursMinutes(isl['available_in'])}"
        else:
            status = "Unavailable"
        label = f"{tag}{isl['wonderName']} (level {isl['wonderActivationLevel']}) — {status}"
        island_choices.append((w_key, label))

    def _miracle_info(vals):
        isl = islands_by_wonder.get(vals.get("island"))
        if isl is None:
            return None
        city_name = isl.get("ciudad", {}).get("name", "Unknown")
        if isl["available"]:
            status_line = "Status: READY to activate immediately"
        elif isl.get("available_in") is not None:
            status_line = (
                f"Status: On cooldown — available in {daysHoursMinutes(isl['available_in'])}"
            )
        else:
            status_line = "Status: Unavailable (cooldown unknown)"
        return (
            f"Wonder: {isl['wonderName']} (Level {isl['wonderActivationLevel']})\n"
            f"Temple City: {city_name}\n"
            f"{status_line}"
        )

    default_wonder = "1" if "1" in islands_by_wonder else island_choices[0][0]

    form = await tui_form(
        "Activate Miracle",
        [
            Field(
                "island",
                "Miracle",
                kind="select",
                default=default_wonder,
                choices=island_choices,
            ),
            Field(
                "activate_now",
                "Activate immediately",
                kind="bool",
                default=True,
                visible_when=lambda v: bool(
                    islands_by_wonder.get(v["island"], {}).get("available")
                ),
                help_text="Trigger the first activation immediately (ready miracles only)",
            ),
            Field(
                "iterations",
                "Total activations",
                kind="int",
                default=1,
                required=True,
                min_val=1,
                help_text="Total activations to perform (remaining activations run in background)",
            ),
        ],
        subtitle="Select a miracle and configure activation count.",
        info_fn=_miracle_info,
        submit_label="Activate",
    )
    if form is None:
        return None

    island = islands_by_wonder[form["island"]]
    total_iterations = int(form["iterations"])
    activate_now = bool(form["activate_now"]) and bool(island["available"])

    if activate_now:
        miracle_activation_result = await activateMiracleHttpCall(session, island)
        if miracle_activation_result[1][1][0] == "error":
            await tui_message(
                "Activate Miracle",
                "The miracle {} could not be activated.".format(island["wonderName"]),
                level="error",
            )
            return None

        remaining = total_iterations - 1
        if remaining <= 0:
            await tui_message(
                "Activate Miracle",
                "The miracle {} was activated.".format(island["wonderName"]),
                level="success",
            )
            return None

        data = miracle_activation_result[2][1]
        wait_time = 0
        for elem in data:
            if isinstance(data[elem], dict) and "countdown" in data[elem]:
                enddate = data[elem]["countdown"]["enddate"]
                currentdate = data[elem]["countdown"]["currentdate"]
                wait_time = int(float(enddate)) - int(float(currentdate))
                break

        est_line = (
            f"\nEstimated completion: {daysHoursMinutes(wait_time * remaining)}"
            if wait_time > 0
            else ""
        )
        await tui_message(
            "Activate Miracle",
            f"The miracle {island['wonderName']} was activated now.\n"
            f"Scheduled {remaining} additional reactivation(s).{est_line}",
            level="success",
        )
        return {
            "session": session,
            "wonder": str(island["wonder"]),
            "iterations": remaining,
        }

    # Not activating immediately (either on cooldown or activate_now=False)
    if island["available"]:
        msg = f"Scheduled {total_iterations} activation(s) for {island['wonderName']}."
    elif island.get("available_in") is not None:
        msg = (
            f"Scheduled {total_iterations} activation(s) for {island['wonderName']} "
            f"(first available in {daysHoursMinutes(island['available_in'])})."
        )
    else:
        msg = (
            f"Scheduled {total_iterations} activation(s) for {island['wonderName']} "
            "(availability unknown)."
        )
    await tui_message("Activate Miracle", msg, level="success")
    # the task looks for the island again: the saved config only holds the wonder type
    return {
        "session": session,
        "wonder": str(island["wonder"]),
        "iterations": total_iterations,
    }


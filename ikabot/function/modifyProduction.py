#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import json

from ikabot.config import *
from ikabot.helpers.botComm import sendToBot
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import getCity, getIsland
from ikabot.helpers.pedirInfo import getIdsOfCities, ignoreCities
from ikabot.helpers.taskConfig import asBool, asInt, findBuildingPosition, getCityById, requireOwnCity
from ikabot.helpers.tui import (
    tui_confirm,
    tui_enter,
    tui_input,
    tui_message,
    tui_select,
)
from ikabot.helpers.varios import getDateTime, wait

RESOURCES = {"wood": ["resource"], "tradegood": ["tradegood"], "both": ["resource", "tradegood"]}
RESOURCE_CHOICES = {1: "wood", 2: "tradegood", 3: "both"}


def workers_for(max_normal, overcharge, percentage, use_overcharge=False):
    """The workers to set: a percentage of the normal maximum, or with 100% and overcharge,
    the normal maximum plus the overcharge
    Parameters
    ----------
    max_normal : int
    overcharge : int
        the workers the overcharge adds
    percentage : int
        0 to 100
    use_overcharge : bool

    Returns
    -------
    workers : int
    """
    if percentage == 100:
        return max_normal + overcharge if use_overcharge else max_normal
    return int(max_normal / 100 * percentage)


async def _set_status(session, message):
    res = session.setStatus(message)
    if inspect.isawaitable(res):
        await res


async def cities_config(session, cities_ids, name="cities_ids"):
    """null, or the list of the player's own city ids without repetitions"""
    if cities_ids is None:
        return None
    if not isinstance(cities_ids, (list, tuple)) or not cities_ids:
        raise ValueError("{} must be a non-empty list of your city ids or null for all of them, got {!r}".format(name, cities_ids))
    return list(dict.fromkeys([await requireOwnCity(session, city_id, "{}[{}]".format(name, i)) for i, city_id in enumerate(cities_ids)]))


async def selected_or_all(session, cities_ids):
    """null in the config: every city of the player"""
    if cities_ids is not None:
        return [str(city_id) for city_id in cities_ids]
    return (await getIdsOfCities(session))[0]


async def cities_from_menu(session, city_ids):
    """The menu lists every city and lets the user leave some out: null when none was left out"""
    return None if len(city_ids) == len((await getIdsOfCities(session))[0]) else [str(city_id) for city_id in city_ids]


def report(session, show_results, message):
    if show_results:
        print(message)


async def finish(session, show_results, done, skipped, what, menu_text):
    msg = "{} set in {} @{}".format(what, ", ".join(done) if done else "no city", getDateTime())
    if skipped:
        msg += ", skipped: {}".format("; ".join(skipped))
    await _set_status(session, msg)
    if show_results:
        print(menu_text)
        await tui_enter()
    elif skipped:
        await sendToBot(session, msg)


async def prepare_modifyProduction(session, cities_ids=None, resources="both", percentage=100, overcharge=False, show_results=False):
    """Checks the config of a modifyProduction task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list
        your city ids; null for all of them
    resources : str
        "wood" (saw mill), "tradegood" (luxury good mine) or "both"
    percentage : int
        0 to 100 of the workers the mine takes
    overcharge : bool
        only with 100: also fill the overcharge
    show_results : bool
        the menu shows each city and waits for Enter; never from the CLI

    Returns
    -------
    config : dict
    """
    text = str(resources).strip().lower()
    text = {"resource": "wood", "1": "wood", "2": "tradegood", "3": "both", "luxury": "tradegood"}.get(text, text)
    if text not in RESOURCES:
        raise ValueError('resources must be "wood", "tradegood" or "both", got {!r}'.format(resources))
    percentage = asInt(percentage, "percentage", minimum=0, maximum=100)
    overcharge = asBool(overcharge, "overcharge")
    if overcharge and percentage != 100:
        raise ValueError("overcharge needs percentage 100, got {}".format(percentage))
    return {"cities_ids": await cities_config(session, cities_ids), "resources": text, "percentage": percentage, "overcharge": overcharge}


@task("modifyProduction", prepare=prepare_modifyProduction)
async def do_modifyProduction(session, cities_ids=None, resources="both", percentage=100, overcharge=False, show_results=False):
    """Sets the workers of the saw mill and/or the luxury good mine of each city
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list or None
    resources : str
    percentage : int
    overcharge : bool
    show_results : bool
    """
    resource_types_to_modify = RESOURCES[resources]
    cities_to_process = {}
    for city_id in await selected_or_all(session, cities_ids):
        city = await getCityById(session, city_id)
        if city['islandId'] not in cities_to_process:
            cities_to_process[city['islandId']] = {'island': getIsland(await session.get(island_url + city['islandId'])), 'cities': []}
        cities_to_process[city['islandId']]['cities'].append(city)

    done = []
    # loop through each selected city
    current_city_id_for_request = getCity(await session.get())['id']
    # Loop through islands first
    for islandId, island_data in cities_to_process.items():
        island = island_data['island']
        resource_name = tradegoods_names[0]
        tradegood_name = tradegoods_names[int(island["tipo"])]

        # Then loop through cities on that island
        for city in island_data['cities']:
            await _set_status(session, "Setting the production of {}".format(city['name']))
            # Change the session context to the current city
            await session.post(params={
                'action': 'header', 'function': 'changeCurrentCity',
                'actionRequest': actionRequest, 'cityId': city['id'],
                'oldView': 'city', 'backgroundView': 'city',
                'currentCityId': current_city_id_for_request, 'ajax': '1'
            })
            # Update the current city ID for the next request
            current_city_id_for_request = city['id']

            # Loop through only the resource types the user chose to modify
            for resource_type in resource_types_to_modify:
                # Fetch data for the current resource type
                url = f"view={resource_type}&type={resource_type}&islandId={islandId}&cityId={city['id']}&backgroundView=island&currentIslandId={islandId}&actionRequest={actionRequest}&ajax=1"
                resp = await session.post(url)
                resp_json = json.loads(resp, strict=False)

                slider_data = resp_json[2][1]['js_ResourceSlider']['slider']
                finalWorkers = workers_for(slider_data['max_value'], slider_data['overcharge'], percentage, overcharge)

                # Set the workers
                worker_key = "rw" if resource_type == "resource" else "tw"
                await session.post(params={
                    "islandId": islandId, "cityId": city["id"],
                    "type": resource_type, "screen": resource_type,
                    "action": "IslandScreen", "function": "workerPlan",
                     worker_key: finalWorkers, "templateView": resource_type,
                    "actionRequest": actionRequest, "ajax": "1"
                })

                selected_good_name = resource_name if resource_type == "resource" else tradegood_name
                report(session, show_results, f"{finalWorkers} workers set for {selected_good_name} in {city['name']}.")

                # Ikariam silently ignores a workerPlan request that arrives too soon
                # after another one on the same island, so space out resource/tradegood.
                if resource_type != resource_types_to_modify[-1]:
                    await wait(2, 2)

            done.append(city['name'])
            await wait(3, 4)

    await finish(session, show_results, done, [], "Production", "\nAll productions have been set!")


@configurator(blocking=True)
async def modifyProduction(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    selected_res = await ignoreCities(
        session,
        msg="Toggle cities to IGNORE; remaining cities will have their production updated.",
        title="Modify Production — Select Cities",
        allow_none=True,
    )
    if selected_res is None:
        return None
    city_ids, _ = selected_res
    if not city_ids:
        await tui_message("Modify Production", "No cities selected.", level="warning")
        return None

    res_choice = await tui_select(
        "Modify Production — Resource Type",
        [
            ("wood", "Wood (Sawmill)"),
            ("tradegood", "Tradegood (Luxury Mine)"),
            ("both", "Both (Sawmill & Luxury Mine)"),
        ],
        subtitle=f"{len(city_ids)} city/cities selected",
        allow_cancel=True,
        cancel_label="Cancel",
    )
    if res_choice is None:
        return None

    percentageWorkers = await tui_input(
        "Modify Production — Worker Percentage",
        "Percentage of workers (0-100)",
        subtitle=f"Resource: {res_choice} | Cities: {len(city_ids)}",
        default=100,
        digit=True,
        min_val=0,
        max_val=100,
    )
    if percentageWorkers is None:
        return None

    if percentageWorkers == 100:
        overcharge_ans = await tui_confirm(
            "Modify Production — Overcharge",
            "Would you like to fill overcharge workers as well?",
            default=False,
        )
        if overcharge_ans is None:
            return None
        use_overcharge = bool(overcharge_ans)
    else:
        use_overcharge = False

    # the task sets the workers while the menu waits and shows each city
    return {
        "session": session,
        "cities_ids": await cities_from_menu(session, city_ids),
        "resources": res_choice,
        "percentage": percentageWorkers,
        "overcharge": use_overcharge,
        "show_results": True,
    }


async def building_workers(session, cities_ids, building, show_results):
    """(cities, skipped): the cities to set with the position of ``building``, and the
    ones that do not have it"""
    found, skipped = [], []
    for city_id in await selected_or_all(session, cities_ids):
        city = await getCityById(session, city_id)
        position = findBuildingPosition(city, building)
        if position is None:
            report(session, show_results, f"No {building} in {city['name']}, skipping.")
            skipped.append("{} has no {}".format(city["name"], building))
            continue
        found.append((city, position))
    return found, skipped


async def _filter_cities_with_building(session, city_ids, building):
    """Filter a subset of city ids down to those that actually have ``building``."""
    kept = []
    skipped = []
    for city_id in city_ids:
        city = await getCityById(session, city_id)
        if findBuildingPosition(city, building) is not None:
            kept.append(str(city_id))
        else:
            skipped.append(city["name"])
    return kept, skipped


async def require_building(session, cities_ids, building):
    """The cities listed must have the building; with null, at least one of the player's"""
    with_building = 0
    for city_id in await selected_or_all(session, cities_ids):
        city = await getCityById(session, city_id)
        if findBuildingPosition(city, building) is not None:
            with_building += 1
        elif cities_ids is not None:
            raise ValueError("{} ({}) has no {}".format(city["name"], city_id, building))
    if with_building == 0:
        raise ValueError("none of your cities has {} {}".format("an" if building[0] in "aeiou" else "a", building))


async def prepare_modifyAcademyWorkers(session, cities_ids=None, percentage=100, show_results=False):
    """Checks the config of a modifyAcademyWorkers task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list
        your city ids, each with an academy; null for all the cities that have one
    percentage : int
        0 to 100 of the scientists the academy takes
    show_results : bool
        the menu shows each city and waits for Enter; never from the CLI

    Returns
    -------
    config : dict
    """
    cities_ids = await cities_config(session, cities_ids)
    percentage = asInt(percentage, "percentage", minimum=0, maximum=100)
    await require_building(session, cities_ids, "academy")
    return {"cities_ids": cities_ids, "percentage": percentage}


@task("modifyAcademyWorkers", prepare=prepare_modifyAcademyWorkers)
async def do_modifyAcademyWorkers(session, cities_ids=None, percentage=100, show_results=False):
    """Sets the scientists of the academy of each city
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list or None
    percentage : int
    show_results : bool
    """
    found, skipped = await building_workers(session, cities_ids, "academy", show_results)
    done = []
    for city, position in found:
        await _set_status(session, "Setting the scientists of {}".format(city['name']))
        url = f"view=academy&cityId={city['id']}&position={position}&backgroundView=city&currentCityId={city['id']}&actionRequest={actionRequest}&ajax=1"
        resp = await session.post(url)
        resp_json = json.loads(resp, strict=False)
        max_scientists = resp_json[2][1]['js_AcademySlider']['slider']['max_value']
        finalScientists = workers_for(max_scientists, 0, percentage)

        await session.post(params={
            "action": "IslandScreen", "function": "workerPlan",
            "screen": "academy", "position": position,
            "cityId": city["id"], "s": finalScientists,
            "backgroundView": "city", "currentCityId": city["id"],
            "templateView": "academy", "actionRequest": actionRequest, "ajax": "1"
        })
        report(session, show_results, f"{finalScientists} scientists set for Academy in {city['name']}.")
        done.append(city['name'])

        await wait(3, 4)

    await finish(session, show_results, done, skipped, "Scientists", "\nAll academies have been set!")


@configurator(blocking=True)
async def modifyAcademyWorkers(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    selected_res = await ignoreCities(
        session,
        msg="Toggle cities to IGNORE; remaining cities with an academy will be updated.",
        title="Modify Academy Workers — Select Cities",
        allow_none=True,
    )
    if selected_res is None:
        return None
    city_ids, _ = selected_res
    if not city_ids:
        await tui_message("Modify Academy Workers", "No cities selected.", level="warning")
        return None

    percentageWorkers = await tui_input(
        "Modify Academy Workers — Scientist Percentage",
        "Percentage of scientists (0-100)",
        subtitle=f"{len(city_ids)} city/cities selected",
        default=100,
        digit=True,
        min_val=0,
        max_val=100,
    )
    if percentageWorkers is None:
        return None

    selected = await cities_from_menu(session, city_ids)
    if selected is not None:
        selected, skipped_names = await _filter_cities_with_building(session, selected, "academy")
        if not selected:
            await tui_message(
                "Modify Academy Workers",
                "None of the selected cities has an academy.",
                level="warning",
            )
            return None
        if skipped_names:
            await tui_message(
                "Modify Academy Workers",
                "Skipping cities without an academy: " + ", ".join(skipped_names),
                level="info",
                wait_enter=False,
            )
    # the task sets the scientists while the menu waits and shows each city
    return {
        "session": session,
        "cities_ids": selected,
        "percentage": percentageWorkers,
        "show_results": True,
    }


async def prepare_modifyTempleWorkers(session, cities_ids=None, percentage=100, show_results=False):
    """Checks the config of a modifyTempleWorkers task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list
        your city ids, each with a temple; null for all the cities that have one
    percentage : int
        0 to 100 of the priests the temple takes
    show_results : bool
        the menu shows each city and waits for Enter; never from the CLI

    Returns
    -------
    config : dict
    """
    cities_ids = await cities_config(session, cities_ids)
    percentage = asInt(percentage, "percentage", minimum=0, maximum=100)
    await require_building(session, cities_ids, "temple")
    return {"cities_ids": cities_ids, "percentage": percentage}


@task("modifyTempleWorkers", prepare=prepare_modifyTempleWorkers)
async def do_modifyTempleWorkers(session, cities_ids=None, percentage=100, show_results=False):
    """Sets the priests of the temple of each city
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list or None
    percentage : int
    show_results : bool
    """
    found, skipped = await building_workers(session, cities_ids, "temple", show_results)
    done = []
    for city, position in found:
        await _set_status(session, "Setting the priests of {}".format(city['name']))
        url = f"view=temple&cityId={city['id']}&position={position}&backgroundView=city&currentCityId={city['id']}&actionRequest={actionRequest}&ajax=1"
        resp = await session.post(url)
        resp_json = json.loads(resp, strict=False)
        max_priests = resp_json[2][1]['js_TempleSlider']['slider']['max_value']
        finalPriests = workers_for(max_priests, 0, percentage)

        await session.post(params={
            "action": "CityScreen", "function": "assignPriests",
            "cityId": city["id"], "position": position,
            "priests": finalPriests,
            "backgroundView": "city", "currentCityId": city["id"],
            "templateView": "temple", "actionRequest": actionRequest, "ajax": "1"
        })
        report(session, show_results, f"{finalPriests} priests set for Temple in {city['name']}.")
        done.append(city['name'])

        await wait(3, 4)

    await finish(session, show_results, done, skipped, "Priests", "\nAll temples have been set!")


@configurator(blocking=True)
async def modifyTempleWorkers(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    selected_res = await ignoreCities(
        session,
        msg="Toggle cities to IGNORE; remaining cities with a temple will be updated.",
        title="Modify Temple Workers — Select Cities",
        allow_none=True,
    )
    if selected_res is None:
        return None
    city_ids, _ = selected_res
    if not city_ids:
        await tui_message("Modify Temple Workers", "No cities selected.", level="warning")
        return None

    percentageWorkers = await tui_input(
        "Modify Temple Workers — Priest Percentage",
        "Percentage of priests (0-100)",
        subtitle=f"{len(city_ids)} city/cities selected",
        default=100,
        digit=True,
        min_val=0,
        max_val=100,
    )
    if percentageWorkers is None:
        return None

    selected = await cities_from_menu(session, city_ids)
    if selected is not None:
        selected, skipped_names = await _filter_cities_with_building(session, selected, "temple")
        if not selected:
            await tui_message(
                "Modify Temple Workers",
                "None of the selected cities has a temple.",
                level="warning",
            )
            return None
        if skipped_names:
            await tui_message(
                "Modify Temple Workers",
                "Skipping cities without a temple: " + ", ".join(skipped_names),
                level="info",
                wait_enter=False,
            )
    # the task sets the priests while the menu waits and shows each city
    return {
        "session": session,
        "cities_ids": selected,
        "percentage": percentageWorkers,
        "show_results": True,
    }

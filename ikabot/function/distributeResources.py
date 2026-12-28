#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import traceback

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.planRoutes import executeRoutes
from ikabot.helpers.process import set_child_mode
from ikabot.helpers.resources import *
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asBool, requireOwnCity
from ikabot.helpers.tui import Field, tui_confirm, tui_form, tui_message
from ikabot.helpers.varios import addThousandSeparator, getDateTime
from ikabot.function.sendResources import RESOURCE_KEYS


MODES = ("even", "producers")


async def plan_routes(session, resource_type, mode, cities_ids):
    """The shipments that distribute a resource among some of the user's cities
    Parameters
    ----------
    session : ikabot.web.session.Session
    resource_type : int
        0 to 4 (wood, wine, marble, crystal, sulfur)
    mode : str
        "even": the same amount in every city; "producers": from the cities that
        produce the resource to the ones that do not
    cities_ids : list[str]

    Returns
    -------
    routes : list
        as executeRoutes takes them; ValueError when there is nothing to send
    """
    _, cities = await getIdsOfCities(session)
    if mode == "even":
        routes = await distribute_evenly(session, resource_type, cities_ids, cities)
    else:
        routes = await distribute_unevenly(session, resource_type, cities_ids, cities)
    if not routes:
        raise ValueError("there is nothing to distribute: the cities already have about the same {}, or their ports are blockaded".format(
            RESOURCE_KEYS[resource_type]))
    return routes


async def prepare_distributeResources(session, resource, mode="even", cities_ids=None, useFreighters=False, routes=None):
    """Checks the config of a distributeResources task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    resource : str
        wood, wine, marble, crystal or sulfur
    mode : str
        "even" or "producers"
    cities_ids : list or None
        the cities taking part; None is all of them
    useFreighters : bool
    routes : list
        an older menu saved the shipments instead of what to distribute

    Returns
    -------
    config : dict
    """
    if routes is not None:
        raise ValueError(
            "this config was saved by an older menu and holds the shipments calculated back then: "
            'start the task again with "resource", "mode" and "cities_ids"'
        )
    name = str(resource).strip().lower()
    if name not in RESOURCE_KEYS:
        raise ValueError("resource must be one of {}, got {!r}".format(", ".join(RESOURCE_KEYS), resource))
    resource_type = RESOURCE_KEYS.index(name)
    mode = str(mode).strip().lower()
    if mode not in MODES:
        raise ValueError('mode must be "even" (the same amount in every city) or "producers" '
                         "(from the cities that produce it to the ones that do not), got {!r}".format(mode))
    if mode == "producers" and resource_type == 0:
        raise ValueError('every city produces wood: use mode "even"')

    own_ids, cities = await getIdsOfCities(session)
    if cities_ids is None:
        ids = list(own_ids)
    else:
        if not isinstance(cities_ids, (list, tuple)):
            raise ValueError("cities_ids must be a list of city ids, got {!r}".format(cities_ids))
        ids = []
        for i, city_id in enumerate(cities_ids):
            city_id = await requireOwnCity(session, city_id, "cities_ids[{}]".format(i))
            if city_id not in ids:
                ids.append(city_id)
    if len(ids) < 2:
        raise ValueError("cities_ids needs at least 2 cities, got {}".format(len(ids)))
    if mode == "producers":
        producers = [i for i in ids if int(cities[i]["tradegood"]) == resource_type]
        if not producers:
            raise ValueError("none of the cities produces {}".format(name))
        if len(producers) == len(ids):
            raise ValueError("every city produces {}: there is nowhere to send it".format(name))

    await plan_routes(session, resource_type, mode, ids)
    return {
        "resource": name,
        "mode": mode,
        "cities_ids": None if cities_ids is None else ids,
        "useFreighters": asBool(useFreighters, "useFreighters"),
    }


@task("distributeResources", prepare=prepare_distributeResources, prepare_in_menu=True)
async def do_it(session, resource, mode="even", cities_ids=None, useFreighters=False, routes=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    resource : str
        wood, wine, marble, crystal or sulfur
    mode : str
        "even" or "producers"
    cities_ids : list or None
        None is all the cities
    useFreighters : bool
    routes : list
        the shipments, from a task started by an older menu
    """
    if routes is not None:
        # started by an older menu: resource is 0 to 4 and the shipments are ready
        setInfoSignal(session, "\nDistribute {}\n".format(materials_names[resource]))
        await executeRoutes(session, routes, useFreighters)
        return

    resource_type = RESOURCE_KEYS.index(resource)
    setInfoSignal(session, "\nDistribute {}\n".format(materials_names[resource_type]))
    ids = cities_ids if cities_ids is not None else (await getIdsOfCities(session))[0]
    # the amounts are those of now, not those of when the task was saved
    try:
        routes = await plan_routes(session, resource_type, mode, [str(i) for i in ids])
    except ValueError as e:
        msg = "Distribute {}: {}".format(resource, e)
        session.setStatus(msg)
        await sendToBot(session, msg)
        return
    await executeRoutes(session, routes, useFreighters)
    session.setStatus("Distributed {} in {} shipments @{}".format(resource, len(routes), getDateTime()))


@configurator
async def distributeResources(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    try:
        own_ids, own_cities = await getIdsOfCities(session)
        if len(own_ids) < 2:
            await tui_message(
                "Distribute Resources",
                "You need at least two cities to distribute resources.",
                level="warning",
            )
            return None

        city_opts = format_city_choices(own_ids, own_cities)

        def _validate_ignored(ignored_vals):
            ignored_set = {str(cid) for cid in (ignored_vals or [])}
            remaining = [cid for cid in own_ids if str(cid) not in ignored_set]
            if len(remaining) < 2:
                return "At least 2 cities must participate."
            return None

        def _form_info(vals):
            res_idx = vals.get("resource")
            res_name = (
                materials_names[res_idx]
                if isinstance(res_idx, int) and 0 <= res_idx < len(materials_names)
                else ""
            )
            eff_mode = "even" if res_idx == 0 else vals.get("mode", "even")
            ignored_set = {str(cid) for cid in (vals.get("ignored_cities") or [])}
            participating = sum(1 for cid in own_ids if str(cid) not in ignored_set)
            ship_lbl = "Freighters" if vals.get("ship_type") else "Trade ships"
            return "Ships: {} | Resource: {} ({}) | Participating: {}/{} cities".format(
                ship_lbl,
                res_name,
                "evenly" if eff_mode == "even" else "from producers",
                participating,
                len(own_ids),
            )

        form_vals = await tui_form(
            "Distribute Resources",
            [
                Field(
                    key="ship_type",
                    label="Ship type",
                    kind="select",
                    default=False,
                    required=True,
                    choices=[
                        (False, "Trade ships (default)"),
                        (True, "Freighters"),
                    ],
                ),
                Field(
                    key="resource",
                    label="Resource",
                    kind="select",
                    default=0,
                    required=True,
                    choices=[(i, name) for i, name in enumerate(materials_names)],
                ),
                Field(
                    key="mode",
                    label="Distribution mode",
                    kind="select",
                    default="even",
                    required=True,
                    indent=2,
                    choices=[
                        ("even", "Evenly among all participating cities"),
                        ("producers", "From producing cities to non-producing cities"),
                    ],
                    visible_when=lambda v: v.get("resource") != 0,
                ),
                Field(
                    key="ignored_cities",
                    label="Excluded cities",
                    kind="multi_select",
                    default=[],
                    choices=city_opts,
                    help_text="Toggle cities to EXCLUDE from distribution (unchecked cities participate)",
                    validator=_validate_ignored,
                ),
            ],
            subtitle="Configure ship type, resource, mode, and participating cities",
            info_fn=_form_info,
            submit_label="Preview Shipments",
        )
        if form_vals is None:
            return None

        useFreighters = bool(form_vals["ship_type"])
        resource = int(form_vals["resource"])
        mode = "even" if resource == 0 else str(form_vals["mode"])
        ignored_set = {str(cid) for cid in (form_vals.get("ignored_cities") or [])}
        cities_ids = [cid for cid in own_ids if str(cid) not in ignored_set]

        if len(cities_ids) < 2:
            await tui_message(
                "Distribute Resources",
                "At least two participating cities are required to distribute resources.",
                level="warning",
            )
            return None

        try:
            routes = await plan_routes(session, resource, mode, cities_ids)
        except ValueError as e:
            await tui_message(
                "Distribute Resources",
                "{}.".format(str(e).capitalize()),
                level="warning",
            )
            return None

        mode_label = (
            "Evenly among all participating cities"
            if mode == "even"
            else "From producing cities to non-producing cities"
        )
        excluded_note = (
            " ({} excluded)".format(len(own_ids) - len(cities_ids))
            if len(cities_ids) < len(own_ids)
            else ""
        )
        summary_lines = [
            "Ship type: {}".format("Freighters" if useFreighters else "Trade ships"),
            "Resource:  {} ({})".format(materials_names[resource], mode_label),
            "Cities:    {} participating{}".format(len(cities_ids), excluded_note),
            "",
            "Planned shipments:",
        ]
        for route in routes:
            summary_lines.append(
                "  {} -> {}: {} {}".format(
                    route[0]["name"],
                    route[1]["name"],
                    addThousandSeparator(route[resource + 3]),
                    materials_names[resource],
                )
            )

        proceed = await tui_confirm(
            "Confirm Resource Distribution",
            "\n".join(summary_lines),
            default=True,
            yes_label="Start Distribution",
            no_label="Cancel",
        )
        if not proceed:
            return None

    except KeyboardInterrupt:
        return None

    # the task works out the shipments again when it starts: the config only holds what to distribute
    return {
        "session": session,
        "resource": RESOURCE_KEYS[resource],
        "mode": mode,
        "cities_ids": cities_ids,
        "useFreighters": useFreighters,
    }


async def distribute_evenly(session, resource_type, cities_ids, cities):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    resource_type : int
    """
    resourceTotal = 0

    originCities = {}
    destinationCities = {}
    allCities = {}
    for cityID in cities_ids:

        html = await session.get(
            city_url + cityID
        )  # load html from the get request for that particular city
        city = getCity(html)  # convert the html to a city object
        if city.get("harbourOccupied"):
            continue

        resourceTotal += city["availableResources"][
            resource_type
        ]  # the cities resources are added to the total
        allCities[cityID] = city  # adds the city to all cities

    if len(allCities) < 2:
        return []

    # if a city doesn't have enough storage to fit resourceAverage
    # ikabot will send enough resources to fill the store to the max
    # then, resourceAverage will be recalculated
    resourceAverage = resourceTotal // len(allCities)
    while True:

        len_prev = len(destinationCities)
        for cityID in allCities:
            if cityID in destinationCities:
                continue
            freeStorage = max(0, allCities[cityID]["freeSpaceForResources"][resource_type])
            storage = allCities[cityID]["storageCapacity"]
            if storage < resourceAverage:
                destinationCities[cityID] = freeStorage
                resourceTotal -= storage

        remaining = len(allCities) - len(destinationCities)
        if remaining <= 0:
            break
        resourceAverage = resourceTotal // remaining

        if len_prev == len(destinationCities):
            for cityID in allCities:
                if cityID in destinationCities:
                    continue
                if (
                    allCities[cityID]["availableResources"][resource_type]
                    > resourceAverage
                ):
                    originCities[cityID] = (
                        allCities[cityID]["availableResources"][resource_type]
                        - resourceAverage
                    )
                else:
                    destinationCities[cityID] = (
                        resourceAverage
                        - allCities[cityID]["availableResources"][resource_type]
                    )
            break

    originCities = {
        k: v
        for k, v in sorted(originCities.items(), key=lambda item: item[1], reverse=True)
    }  # sort origin cities in descending order
    destinationCities = {
        k: v for k, v in sorted(destinationCities.items(), key=lambda item: item[1])
    }  # sort destination cities in ascending order

    routes = []

    for originCityID in originCities:  # iterate through all origin city ids

        for (
            destinationCityID
        ) in destinationCities:  # iterate through all destination city ids
            if (
                originCities[originCityID] == 0
                or destinationCities[destinationCityID] == 0
            ):
                continue

            if (
                originCities[originCityID] > destinationCities[destinationCityID]
            ):  # if there's more resources above average in the origin city than resources below average in the destination city (origin city needs to have a surplus and destination city needs to have a deficit of resources for a route to be considered)
                toSend = destinationCities[
                    destinationCityID
                ]  # number of resources to send is the number of resources below average in destination city
            else:
                toSend = originCities[
                    originCityID
                ]  # send the amount of resources above average of the current origin city

            if toSend == 0:
                continue

            toSendArr = [0] * len(materials_names)
            toSendArr[resource_type] = toSend
            route = (
                allCities[originCityID],
                allCities[destinationCityID],
                allCities[destinationCityID]["islandId"],
                *toSendArr,
            )
            routes.append(route)

            # ROUTE BLOCK
            if originCities[originCityID] > destinationCities[destinationCityID]:
                originCities[originCityID] -= destinationCities[
                    destinationCityID
                ]  # remove the sent amount from the origin city's surplus
                destinationCities[destinationCityID] = (
                    0  # set the amount of resources below average in destination city to 0
                )
            else:
                destinationCities[destinationCityID] -= originCities[
                    originCityID
                ]  # remove the sent amount from the amount of resources below average in current destination city
                originCities[originCityID] = (
                    0  # set the amount of resources above average in origin city to 0
                )

    return routes


async def distribute_unevenly(session, resource_type, cities_ids, cities):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    resource_type : int
    """
    total_available_resources_from_all_cities = 0
    origin_cities = {}
    destination_cities = {}
    for destination_city_id in cities_ids:
        is_city_mining_this_resource = (
            int(cities[destination_city_id]["tradegood"]) == resource_type
        )
        if is_city_mining_this_resource:
            html = await session.get(city_url + destination_city_id)
            city = getCity(html)
            if resource_type == 1:  # wine
                city["available_amount_of_resource"] = (
                    city["availableResources"][resource_type]
                    - city["wineConsumptionPerHour"]
                    - 1
                )
            else:
                city["available_amount_of_resource"] = city["availableResources"][
                    resource_type
                ]
            if city["available_amount_of_resource"] < 0:
                city["available_amount_of_resource"] = 0
            total_available_resources_from_all_cities += city[
                "available_amount_of_resource"
            ]
            origin_cities[destination_city_id] = city
        else:
            html = await session.get(city_url + destination_city_id)
            city = getCity(html)
            city["free_storage_for_resource"] = city["freeSpaceForResources"][
                resource_type
            ]
            if city["free_storage_for_resource"] > 0:
                destination_cities[destination_city_id] = city

    if total_available_resources_from_all_cities <= 0:
        raise ValueError("the cities that produce {} have none to send".format(RESOURCE_KEYS[resource_type]))
    if len(destination_cities) == 0:
        raise ValueError("the cities that do not produce {} have no space for it".format(RESOURCE_KEYS[resource_type]))

    remaining_resources_to_be_sent_to_each_city = (
        total_available_resources_from_all_cities // len(destination_cities)
    )
    free_storage_available_per_city = [
        destination_cities[city]["free_storage_for_resource"]
        for city in destination_cities
    ]
    total_free_storage_available_in_all_cities = sum(free_storage_available_per_city)
    remaining_resources_to_send = min(
        total_available_resources_from_all_cities,
        total_free_storage_available_in_all_cities,
    )
    toSend = {}

    while remaining_resources_to_send > 0:
        len_prev = len(toSend)
        for city_id in destination_cities:
            city = destination_cities[city_id]
            if (
                city_id not in toSend
                and city["free_storage_for_resource"]
                < remaining_resources_to_be_sent_to_each_city
            ):
                toSend[city_id] = city["free_storage_for_resource"]
                remaining_resources_to_send -= city["free_storage_for_resource"]

        if len(toSend) == len_prev:
            for city_id in destination_cities:
                if city_id not in toSend:
                    toSend[city_id] = remaining_resources_to_be_sent_to_each_city
            break

        free_storage_available_per_city = [
            destination_cities[city]["free_storage_for_resource"]
            for city in destination_cities
            if city not in toSend
        ]
        if len(free_storage_available_per_city) == 0:
            break
        total_free_storage_available_in_all_cities = sum(
            free_storage_available_per_city
        )
        remaining_resources_to_send = min(
            remaining_resources_to_send, total_free_storage_available_in_all_cities
        )
        remaining_resources_to_be_sent_to_each_city = (
            remaining_resources_to_send // len(free_storage_available_per_city)
        )

    routes = []
    for destination_city_id in destination_cities:
        destination_city = destination_cities[destination_city_id]
        island_id = destination_city["islandId"]
        missing_resources = toSend[destination_city_id]
        for origin_city_id in origin_cities:
            if missing_resources == 0:
                break

            origin_city = origin_cities[origin_city_id]
            resources_available_in_this_city = origin_city[
                "available_amount_of_resource"
            ]
            for route in routes:
                origin = route[0]
                resource = route[resource_type + 3]
                if origin["id"] == origin_city_id:
                    resources_available_in_this_city -= resource

            send_this_round = min(missing_resources, resources_available_in_this_city)
            available = destination_city["free_storage_for_resource"]
            if available == 0 or send_this_round == 0:
                continue

            if available < send_this_round:
                missing_resources = 0
                send_this_round = available
            else:
                missing_resources -= send_this_round

            toSendArr = [0] * len(materials_names)
            toSendArr[resource_type] = send_this_round
            route = (origin_city, destination_city, island_id, *toSendArr)

            routes.append(route)

    return routes

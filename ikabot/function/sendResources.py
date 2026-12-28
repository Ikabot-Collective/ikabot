#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import re
import traceback

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import getCity, getIsland
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.planRoutes import executeRoutes
from ikabot.helpers.resources import *
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asBool, asId, asInt, getCityById, requireOwnCity
from ikabot.helpers.tui import Field, tui_confirm, tui_form, tui_message, tui_select
from ikabot.helpers.varios import addThousandSeparator, decodeUnicodeEscape


RESOURCE_KEYS = ("wood", "wine", "marble", "crystal", "sulfur")


def route_from_saved(route):
    """A route as {"from", "to", "resources"[, "island"]}; an older menu saved
    (origin city, destination city, island id, wood, wine, marble, crystal, sulfur)"""
    if isinstance(route, (list, tuple)) and len(route) == 3 + len(RESOURCE_KEYS):
        origin, destination, island_id = route[0], route[1], route[2]
        return {
            "from": origin.get("id") if isinstance(origin, dict) else origin,
            "to": destination.get("id") if isinstance(destination, dict) else destination,
            "island": island_id,
            "resources": list(route[3:]),
        }
    return route


async def get_island(session, value, name):
    """The island with this id or "X:Y" coordinates, as returned by getIsland"""
    text = str(value).strip()
    if re.fullmatch(r"\d+\s*:\s*\d+", text):
        x, y = (int(p) for p in text.replace(" ", "").split(":"))
        html = await session.get("view=island&xcoord={}&ycoord={}".format(x, y))
        try:
            island = getIsland(html)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise ValueError("{}: no island found at {}:{}".format(name, x, y))
        if "x" in island and "y" in island and (str(island["x"]) != str(x) or str(island["y"]) != str(y)):
            raise ValueError("{}: no island found at {}:{}".format(name, x, y))
        return island
    island_id = asId(value, name)
    try:
        return getIsland(await session.get(island_url + island_id))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise ValueError("{}: island {} was not found".format(name, island_id))


def resource_amounts(value, name):
    if isinstance(value, dict):
        unknown = [key for key in value if key not in RESOURCE_KEYS]
        if unknown:
            raise ValueError("{} has unknown resources {}, use {}".format(name, unknown, ", ".join(RESOURCE_KEYS)))
        value = [value.get(key, 0) for key in RESOURCE_KEYS]
    if not isinstance(value, (list, tuple)) or len(value) != len(RESOURCE_KEYS):
        raise ValueError(
            "{} must be 5 amounts (wood, wine, marble, crystal, sulfur) or an object like {{\"wood\": 5000}}, got {!r}".format(name, value)
        )
    amounts = [asInt(amount, name, minimum=0) for amount in value]
    if sum(amounts) == 0:
        raise ValueError("{} sends nothing".format(name))
    return amounts


async def prepare_sendResources(session, routes, useFreighters=False):
    """Checks the config of a sendResources task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    routes : list
        [{"from": city id, "to": city id, "resources": [wood, wine, marble, crystal, sulfur]}, ...];
        "island" (id or "X:Y") is needed when "to" is another player's city
    useFreighters : bool

    Returns
    -------
    config : dict
    """
    if not isinstance(routes, (list, tuple)) or not routes:
        raise ValueError('routes must be a list of {{"from": ..., "to": ..., "resources": [...]}}, got {!r}'.format(routes))
    own_ids, _ = await getIdsOfCities(session)
    checked = []
    asked = {}  # origin id -> amounts asked by all its routes
    for i, route in enumerate(routes):
        name = "routes[{}]".format(i)
        route = route_from_saved(route)
        if not isinstance(route, dict):
            raise ValueError('{} must be {{"from": ..., "to": ..., "resources": [...]}}, got {!r}'.format(name, route))
        origin = await requireOwnCity(session, route.get("from"), name + ".from")
        destination = asId(route.get("to"), name + ".to")
        if destination == origin:
            raise ValueError("{} sends from city {} to itself".format(name, origin))
        amounts = resource_amounts(route.get("resources"), name + ".resources")
        checked_route = {"from": origin, "to": destination, "resources": amounts}

        if destination not in own_ids:
            if route.get("island") is None:
                raise ValueError(
                    '{}.island is needed when "to" is not your city: the id of its island or its "X:Y" coordinates'.format(name)
                )
            island = await get_island(session, route["island"], name + ".island")
            if not any(str(city.get("id")) == destination for city in island["cities"] if city.get("type") == "city"):
                raise ValueError(
                    "{}.to {} is not on island {}:{}".format(name, destination, island["x"], island["y"])
                )
            checked_route["island"] = str(island["id"])
        checked.append(checked_route)
        asked[origin] = [a + b for a, b in zip(asked.get(origin, [0] * len(RESOURCE_KEYS)), amounts)]

    # like the menu, which only lets you send what the origin has
    for origin, amounts in asked.items():
        city = await getCityById(session, origin)
        for key, amount, available in zip(RESOURCE_KEYS, amounts, city["availableResources"]):
            if amount > int(available):
                raise ValueError(
                    "{} has {} {}, the routes send {}".format(
                        city["name"], addThousandSeparator(int(available)), key, addThousandSeparator(amount)
                    )
                )

    return {"routes": checked, "useFreighters": asBool(useFreighters, "useFreighters")}


@task("sendResources", prepare=prepare_sendResources, prepare_in_menu=True)
async def do_it(session, routes, useFreighters=False):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    routes : list
        [{"from": city id, "to": city id, "resources": [...]}, ...], with "island" when "to"
        is another player's city
    useFreighters : bool
    """
    info = "\nSend resources\n"
    setInfoSignal(session, info)
    own_ids, own_cities = await getIdsOfCities(session)
    shipments = []
    for route in map(route_from_saved, routes):
        origin = str(route["from"])
        destination = str(route["to"])
        if destination in own_ids:
            island_id = (await getCityById(session, destination))["islandId"]
            destination_name = decodeUnicodeEscape(own_cities[destination]["name"])
        else:
            island = getIsland(await session.get(island_url + str(route["island"])))
            island_id = island["id"]
            destination_name = next(
                (city["name"] for city in island["cities"] if str(city.get("id")) == destination), destination
            )
        shipments.append(
            (
                {"id": origin, "name": decodeUnicodeEscape(own_cities[origin]["name"])},
                {"id": destination, "name": destination_name},
                island_id,
                *route["resources"],
            )
        )
    await executeRoutes(session, shipments, useFreighters)


@configurator
async def sendResources(session, event, stdin_fd, predetermined_input):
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
        if not own_ids:
            await tui_message(
                "Send Resources",
                "No cities found for this account.",
                level="warning",
            )
            return None

        city_opts = format_city_choices(own_ids, own_cities)
        useFreighters = False
        routes = []

        while True:
            dest_type_choices = (
                [
                    ("own", "Own city"),
                    ("foreign", "Foreign city (island coordinates)"),
                ]
                if len(city_opts) > 1
                else [("foreign", "Foreign city (island coordinates)")]
            )
            stage1_info = (
                "Queued shipments: {} | Ships: {}".format(
                    len(routes),
                    "Freighters" if useFreighters else "Trade ships",
                )
                if routes
                else None
            )
            stage1 = await tui_form(
                "Send Resources — Route",
                [
                    Field(
                        key="origin",
                        label="Origin city",
                        kind="select",
                        default=city_opts[0][0],
                        required=True,
                        choices=city_opts,
                    ),
                    Field(
                        key="destination_type",
                        label="Destination type",
                        kind="select",
                        default="own" if len(city_opts) > 1 else "foreign",
                        required=True,
                        choices=dest_type_choices,
                    ),
                    Field(
                        key="destination",
                        label="Destination city",
                        kind="select",
                        default=city_opts[1][0] if len(city_opts) > 1 else None,
                        required=True,
                        indent=2,
                        choices_fn=lambda v: [
                            (cid, lbl)
                            for cid, lbl in city_opts
                            if cid != v.get("origin")
                        ],
                        visible_when=lambda v: v.get("destination_type") == "own",
                    ),
                    Field(
                        key="x",
                        label="Coordinate X",
                        kind="int",
                        default="",
                        min_val=0,
                        max_val=100,
                        required=True,
                        indent=2,
                        visible_when=lambda v: v.get("destination_type") == "foreign",
                    ),
                    Field(
                        key="y",
                        label="Coordinate Y",
                        kind="int",
                        default="",
                        min_val=0,
                        max_val=100,
                        required=True,
                        indent=2,
                        visible_when=lambda v: v.get("destination_type") == "foreign",
                    ),
                    Field(
                        key="use_freighters",
                        label="Use freighters",
                        kind="bool",
                        default=useFreighters,
                        help_text="No = Trade ships | Yes = Freighters",
                    ),
                ],
                subtitle="Choose origin, destination, and ship type",
                info=stage1_info,
                submit_label="Next",
            )
            if stage1 is None:
                if routes:
                    send_now = await tui_confirm(
                        "Send Resources",
                        "Send the {} queued shipment(s) now?".format(len(routes)),
                        default=True,
                        yes_label="Send",
                        no_label="Discard",
                    )
                    if send_now:
                        break
                return None

            origin_id = str(stage1["origin"])
            useFreighters = bool(stage1["use_freighters"])
            ship_label = "Freighters" if useFreighters else "Trade ships"
            origin_name = decodeUnicodeEscape(
                str(own_cities.get(origin_id, {}).get("name", origin_id))
            )

            if stage1["destination_type"] == "foreign":
                x_coord = int(stage1["x"])
                y_coord = int(stage1["y"])
                html = await session.get(
                    "view=island&xcoord={}&ycoord={}".format(x_coord, y_coord)
                )
                try:
                    island = getIsland(html)
                except Exception:
                    await tui_message(
                        "Send Resources",
                        "Incorrect coordinates [{}:{}]. Please try again.".format(
                            x_coord, y_coord
                        ),
                        level="error",
                    )
                    continue
                if (
                    "x" in island
                    and "y" in island
                    and (
                        str(island["x"]) != str(x_coord)
                        or str(island["y"]) != str(y_coord)
                    )
                ):
                    await tui_message(
                        "Send Resources",
                        "No island found at [{}:{}]. Please try again.".format(
                            x_coord, y_coord
                        ),
                        level="error",
                    )
                    continue

                username = getattr(session, "username", None)
                city_options = [
                    c
                    for c in island.get("cities", [])
                    if c.get("type") == "city"
                    and c.get("state", "") == ""
                    and (not username or c.get("Name") != username)
                    and str(c.get("id")) != origin_id
                ]
                if not city_options:
                    await tui_message(
                        "Send Resources",
                        "There are no cities where to send resources on island [{}:{}].".format(
                            x_coord, y_coord
                        ),
                        level="warning",
                    )
                    continue

                foreign_choices = []
                for c in city_options:
                    cname = decodeUnicodeEscape(str(c.get("name", c.get("id", ""))))
                    owner = decodeUnicodeEscape(str(c.get("Name", "")))
                    lbl = "{} ({})".format(cname, owner) if owner else cname
                    foreign_choices.append((c, lbl))

                picked = await tui_select(
                    "Send Resources — Foreign City on [{}:{}]".format(x_coord, y_coord),
                    foreign_choices,
                    subtitle="Select destination city",
                    info="From: {} | Island: [{}:{}] | Ships: {}".format(
                        origin_name, x_coord, y_coord, ship_label
                    ),
                    allow_cancel=True,
                    cancel_label="Back",
                )
                if picked is None:
                    continue

                cityD = {
                    "id": str(picked["id"]),
                    "cityName": decodeUnicodeEscape(str(picked.get("name", picked["id"]))),
                    "islandId": str(island["id"]),
                    "isOwnCity": False,
                }
            else:
                dest_id = str(stage1["destination"])
                if dest_id == origin_id:
                    await tui_message(
                        "Send Resources",
                        "Origin and destination cities must be different.",
                        level="warning",
                    )
                    continue
                cityD = dict(await getCityById(session, dest_id))
                cityD["id"] = str(cityD.get("id", dest_id))
                cityD["isOwnCity"] = True
                if "cityName" not in cityD:
                    cityD["cityName"] = decodeUnicodeEscape(
                        str(cityD.get("name", own_cities.get(dest_id, {}).get("name", dest_id)))
                    )

            cityO = dict(await getCityById(session, origin_id))
            cityO["id"] = str(cityO.get("id", origin_id))
            if "cityName" not in cityO:
                cityO["cityName"] = decodeUnicodeEscape(
                    str(cityO.get("name", origin_name))
                )

            idIsland = str(cityD["islandId"])
            if cityO["id"] == cityD["id"]:
                await tui_message(
                    "Send Resources",
                    "Origin and destination cities must be different.",
                    level="warning",
                )
                continue

            resources_left = list(cityO["availableResources"])
            free_space = (
                list(cityD["freeSpaceForResources"])
                if cityD.get("isOwnCity") and "freeSpaceForResources" in cityD
                else None
            )
            for route in routes:
                (origin_city, destination_city, __, *toSend) = route
                if str(origin_city["id"]) == cityO["id"]:
                    for i in range(len(materials_names)):
                        resources_left[i] -= toSend[i]

                if (
                    cityD.get("isOwnCity")
                    and free_space is not None
                    and str(destination_city["id"]) == cityD["id"]
                ):
                    for i in range(len(materials_names)):
                        free_space[i] -= toSend[i]

            avail_str = " | ".join(
                "{}: {}".format(
                    materials_names[i],
                    addThousandSeparator(max(0, int(resources_left[i]))),
                )
                for i in range(len(materials_names))
            )
            info_lines = [
                "Route: {} -> {} | Ships: {} | Available: {}".format(
                    cityO["cityName"],
                    cityD["cityName"],
                    ship_label,
                    avail_str,
                )
            ]
            if cityD.get("isOwnCity") and free_space is not None:
                cap_limits = []
                for i in range(len(materials_names)):
                    if resources_left[i] > free_space[i]:
                        cap_limits.append(
                            "{} {}".format(
                                addThousandSeparator(max(0, int(free_space[i]))),
                                materials_names[i].lower(),
                            )
                        )
                if cap_limits:
                    info_lines.append(
                        "Destination free space limit: " + ", ".join(cap_limits)
                    )

            stage2_fields = [
                Field(
                    key=RESOURCE_KEYS[i],
                    label=materials_names[i],
                    kind="int",
                    default=0,
                    min_val=0,
                    max_val=max(0, int(resources_left[i])),
                    allow_empty=True,
                    help_text="Available: {}".format(
                        addThousandSeparator(max(0, int(resources_left[i])))
                    ),
                )
                for i in range(len(materials_names))
            ]
            stage2_fields.append(
                Field(
                    key="add_another",
                    label="Add another shipment",
                    kind="bool",
                    default=False,
                    section="Next Action",
                    help_text="Yes = configure another route after this | No = review & send",
                )
            )
            form_vals = await tui_form(
                "Send Resources — Amounts",
                stage2_fields,
                subtitle="{} -> {}".format(cityO["cityName"], cityD["cityName"]),
                info="\n".join(info_lines),
                submit_label="Continue",
            )
            if form_vals is None:
                if routes:
                    send_now = await tui_confirm(
                        "Send Resources",
                        "Send the {} queued shipment(s) now?".format(len(routes)),
                        default=True,
                        yes_label="Send",
                        no_label="Discard",
                    )
                    if send_now:
                        break
                return None

            send = [int(form_vals.get(k) or 0) for k in RESOURCE_KEYS]
            if sum(send) == 0:
                await tui_message(
                    "Send Resources",
                    "No resources entered (all amounts are 0).",
                    level="warning",
                )
                continue

            routes.append((cityO, cityD, idIsland, *send))
            if not bool(form_vals.get("add_another")):
                summary_lines = [
                    "Ships: {}".format("Freighters" if useFreighters else "Trade ships"),
                    "Shipments ({}):".format(len(routes)),
                ]
                for (orig, dest, _isl, *amounts) in routes:
                    res_parts = [
                        "{} {}".format(addThousandSeparator(amounts[i]), materials_names[i])
                        for i in range(len(materials_names))
                        if amounts[i] > 0
                    ]
                    summary_lines.append(
                        "  {} -> {}: {}".format(
                            orig["cityName"], dest["cityName"], ", ".join(res_parts)
                        )
                    )
                proceed = await tui_confirm(
                    "Confirm Shipments",
                    "\n".join(summary_lines),
                    default=True,
                    yes_label="Start Sending",
                    no_label="Cancel",
                )
                if not proceed:
                    return None
                break
    except KeyboardInterrupt:
        return None

    if not routes:
        return None

    # the task fetches the cities again: the saved config only holds their ids
    saved_routes = []
    for (origin_city, destination_city, island_id, *send) in routes:
        route = {"from": str(origin_city["id"]), "to": str(destination_city["id"]), "resources": send}
        if not destination_city.get("isOwnCity", True):
            route["island"] = str(island_id)
        saved_routes.append(route)
    return {
        "session": session,
        "routes": saved_routes,
        "useFreighters": useFreighters,
    }

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import ast
import asyncio
import gzip
import json
import os
import re
import time
from pathlib import Path
import ikabot.config as config
from ikabot.config import *
from ikabot.helpers.botComm import sendToBot
from ikabot.helpers.getJson import getIsland
from ikabot.helpers.gui import bcolors
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_input,
    tui_message,
    tui_select,
    tui_view,
)
from ikabot.helpers.varios import getDateTime

from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.taskConfig import asBool, asInt

home = "USERPROFILE" if isWindows else "HOME"


async def prepare_dumpWorld(session, waiting_time=1.5, coords=None, radius=None, shallow=False, non_empty_islands=False, show_progress=False):
    """Checks the config of a dumpWorld task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    waiting_time : float
        seconds between two island requests (the menu asks in milliseconds)
    coords : list or str
        [x, y] or "x,y" / "x:y", the center of the part of the map to dump; None dumps the whole map
    radius : int
        max distance from coords, 15 when coords is given without it
    shallow : bool
        only the map data: quick, but the dump cannot be searched by player
    non_empty_islands : bool
        only islands with at least one town
    show_progress : bool
        deprecated legacy flag (progress is always reported via session.setStatus)

    Returns
    -------
    config : dict
    """
    if isinstance(waiting_time, bool):
        raise ValueError("waiting_time must be a number of seconds, got {!r}".format(waiting_time))
    try:
        seconds = float(waiting_time)
    except (TypeError, ValueError):
        raise ValueError("waiting_time must be a number of seconds, got {!r}".format(waiting_time))
    if not 0 <= seconds <= 10:
        raise ValueError("waiting_time must be between 0 and 10 seconds, got {!r}".format(waiting_time))
    waiting_time = seconds
    shallow = asBool(shallow, "shallow")
    non_empty_islands = asBool(non_empty_islands, "non_empty_islands")

    if coords is not None:
        if isinstance(coords, str):
            coords = re.split(r"[,:]", coords.strip().strip("()[]"))
        if not isinstance(coords, (list, tuple)) or len(coords) != 2:
            raise ValueError('coords must be [x, y] or "x,y", got {!r}'.format(coords))
        coords = [asInt(coords[0], "coords x", minimum=0, maximum=100), asInt(coords[1], "coords y", minimum=0, maximum=100)]
        radius = asInt(15 if radius is None else radius, "radius", minimum=0, maximum=200)
    elif radius is not None:
        raise ValueError("radius needs coords, the center of the part of the map to dump")
    if shallow and (coords is not None or non_empty_islands):
        raise ValueError("coords and non_empty_islands only work with shallow false: a shallow dump always has the whole map")

    return {
        "waiting_time": waiting_time,
        "coords": coords,
        "radius": radius,
        "shallow": shallow,
        "non_empty_islands": non_empty_islands,
    }


@task("dumpWorld", prepare=prepare_dumpWorld)
async def do_dumpWorld(session, waiting_time=1.5, coords=None, radius=None, shallow=False, non_empty_islands=False, show_progress=False):
    info = "\nDumped world data\n"
    setInfoSignal(session, info)

    start_time = time.time()
    dump_path = await do_it(
        session, waiting_time, coords, radius, shallow, non_empty_islands
    )

    seconds = round(time.time() - start_time)
    session.setStatus("Dumped to {} in {}s".format(dump_path, seconds))
    await sendToBot(session, "World data has been dumped to {} in {}s".format(dump_path, seconds))


@configurator(blocking=True)
async def dumpWorld(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : list
    """
    action = await tui_select(
        "Dump World",
        [
            ("dump", "Create new world dump"),
            ("view", "View existing dump"),
        ],
        subtitle="Dump world map data or inspect a saved world dump.",
        allow_cancel=True,
        cancel_label="Back",
    )
    if action is None:
        return None
    if action == "view":
        await view_dump(session)
        return None

    warning_info = (
        f"{bcolors.WARNING}BEWARE: THE RESULTING DUMP CONTAINS ACCOUNT IDENTIFYING INFORMATION{bcolors.ENDC}\n"
        "A full world dump can take a couple of hours to complete."
    )
    defaults = {
        "delay_ms": 1500,
        "shallow": False,
        "partial": False,
        "x": "",
        "y": "",
        "radius": 15,
        "non_empty": False,
    }
    subtitle = "Configure dump speed, depth, and optional partial map filter."

    while True:
        form = await tui_form(
            "Dump World — Configure Dump",
            [
                Field(
                    "delay_ms",
                    "Request delay (ms)",
                    kind="int",
                    default=defaults["delay_ms"],
                    required=True,
                    min_val=0,
                    max_val=10000,
                    help_text="Waiting time between requests in milliseconds (0-10000, default 1500)",
                ),
                Field(
                    "shallow",
                    "Shallow dump only",
                    kind="bool",
                    default=defaults["shallow"],
                    help_text="Fast map-only dump; cannot search by player or alliance",
                ),
                Field(
                    "partial",
                    "Partial map filter",
                    kind="bool",
                    default=defaults["partial"],
                    visible_when=lambda v: not v["shallow"],
                    help_text="Dump only a region or non-empty islands",
                ),
                Field(
                    "x",
                    "Center X (optional)",
                    kind="int",
                    default=defaults["x"],
                    allow_empty=True,
                    min_val=0,
                    max_val=100,
                    indent=2,
                    visible_when=lambda v: not v["shallow"] and v["partial"],
                    help_text="Leave blank to skip coordinate/radius filtering",
                ),
                Field(
                    "y",
                    "Center Y (optional)",
                    kind="int",
                    default=defaults["y"],
                    allow_empty=True,
                    min_val=0,
                    max_val=100,
                    indent=2,
                    visible_when=lambda v: not v["shallow"] and v["partial"],
                    help_text="Required when Center X is set",
                ),
                Field(
                    "radius",
                    "Max radius",
                    kind="int",
                    default=defaults["radius"],
                    min_val=0,
                    max_val=200,
                    indent=2,
                    visible_when=lambda v: not v["shallow"] and v["partial"],
                    help_text="Max distance from center point (default 15)",
                ),
                Field(
                    "non_empty",
                    "Non-empty islands only",
                    kind="bool",
                    default=defaults["non_empty"],
                    indent=2,
                    visible_when=lambda v: not v["shallow"] and v["partial"],
                    help_text="Only dump islands with at least 1 town",
                ),
            ],
            subtitle=subtitle,
            info=warning_info,
            submit_label="Start Dump",
        )
        if form is None:
            return None

        defaults = {
            "delay_ms": form["delay_ms"],
            "shallow": bool(form["shallow"]),
            "partial": bool(form["partial"]),
            "x": form["x"] if form["x"] is not None else "",
            "y": form["y"] if form["y"] is not None else "",
            "radius": form["radius"] if form["radius"] is not None else 15,
            "non_empty": bool(form["non_empty"]),
        }

        waiting_time = int(form["delay_ms"]) / 1000
        shallow = bool(form["shallow"])
        coords = None
        radius = None
        non_empty_islands = False

        if not shallow and form["partial"]:
            if (form["x"] is None) != (form["y"] is None):
                subtitle = "Error: Please enter both Center X and Center Y, or leave both blank."
                continue
            if form["x"] is not None and form["y"] is not None:
                coords = (int(form["x"]), int(form["y"]))
                radius = int(form["radius"]) if form["radius"] is not None else 15
            non_empty_islands = bool(form["non_empty"])
        break

    mode_str = (
        "shallow"
        if shallow
        else ("partial" if (coords is not None or non_empty_islands) else "full")
    )
    summary_lines = [
        f"Mode: {mode_str}",
        f"Waiting time: {waiting_time:.2f}s per request",
    ]
    if coords is not None:
        summary_lines.append(f"Area: center [{coords[0]}:{coords[1]}], radius {radius}")
    if non_empty_islands:
        summary_lines.append("Filter: islands with at least 1 town")
    await tui_message(
        "Dump World",
        "Starting world dump:\n\n" + "\n".join(summary_lines),
        level="success",
    )

    return {
        "session": session,
        "waiting_time": waiting_time,
        "coords": coords,
        "radius": radius,
        "shallow": shallow,
        "non_empty_islands": non_empty_islands,
    }


async def do_it(session, waiting_time, coords, radius, shallow, non_empty_islands):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    waiting_time : float
        Time to wait between each network request (to prevent getting rate limited)
    coords : tuple or list or None
        Center point (x, y) for partial dump
    radius : int or None
        Max distance from coords for partial dump
    shallow : bool
        Determines if the data should be shallow (only map accessible data)
    non_empty_islands : bool
        If True, only dump islands with at least 1 town

    Returns
    -------
    dump_path: str
    """
    partial = (
        True if (coords is not None and radius is not None and radius >= 0) or non_empty_islands else False
    )
    world = {
        "name": "s" + str(session.mundo) + "-" + str(session.servidor),
        "self_name": session.username,
        "dump_start_date": time.time(),
        "dump_end_date": 0,
        "islands": [],
        "shallow": shallow,
        "partial": partial,
    }
    # scan 0 to 50 x and y
    shallow_islands = []
    update_status(session, "Initiating first map sweep", 0, 0)
    update_status(session, "Getting (0-50,0-50) islands", 25, 1.25)
    data = await session.post(
        "action=WorldMap&function=getJSONArea&x_min=0&x_max=50&y_min=0&y_max=50"
    )
    for x, val in json.loads(data)["data"].items():
        for y, val2 in val.items():
            shallow_islands.append(
                {
                    "x": x,
                    "y": y,
                    "id": val2[0],
                    "name": val2[1],
                    "resource_type": val2[2],
                    "miracle_type": val2[3],
                    "wood_lvl": val2[6],
                    "players": val2[7],
                }
            )
    update_status(session, "Getting (50-100,0-50) islands", 50, 2.5)
    await asyncio.sleep(0.5)
    data = await session.post(
        "action=WorldMap&function=getJSONArea&x_min=50&x_max=100&y_min=0&y_max=50"
    )
    for x, val in json.loads(data)["data"].items():
        for y, val2 in val.items():
            shallow_islands.append(
                {
                    "x": x,
                    "y": y,
                    "id": val2[0],
                    "name": val2[1],
                    "resource_type": val2[2],
                    "miracle_type": val2[3],
                    "wood_lvl": val2[6],
                    "players": val2[7],
                }
            )
    update_status(session, "Getting (0-50,50-100) islands", 75, 3.75)
    await asyncio.sleep(0.5)
    data = await session.post(
        "action=WorldMap&function=getJSONArea&x_min=0&x_max=50&y_min=50&y_max=100"
    )
    for x, val in json.loads(data)["data"].items():
        for y, val2 in val.items():
            shallow_islands.append(
                {
                    "x": x,
                    "y": y,
                    "id": val2[0],
                    "name": val2[1],
                    "resource_type": val2[2],
                    "miracle_type": val2[3],
                    "wood_lvl": val2[6],
                    "players": val2[7],
                }
            )
    update_status(session, "Getting (50-100,50-100) islands", 100, 5)
    await asyncio.sleep(0.5)
    data = await session.post(
        "action=WorldMap&function=getJSONArea&x_min=50&x_max=100&y_min=50&y_max=100"
    )
    for x, val in json.loads(data)["data"].items():
        for y, val2 in val.items():
            shallow_islands.append(
                {
                    "x": x,
                    "y": y,
                    "id": val2[0],
                    "name": val2[1],
                    "resource_type": val2[2],
                    "miracle_type": val2[3],
                    "wood_lvl": val2[6],
                    "players": val2[7],
                }
            )

    # [
    # "58",         //id 0
    # "Phytios",    //name 1
    # "1",          //resource type 2
    # "2",          //type of miracle 3
    # "5",          // ?? 4
    # "4",          // ?? 5
    # "9",          // lumber level  6
    # "12",         // number of people 7
    # 0,            // piracy in range 8
    # "0",          // helios tower 9
    # "0",          // red 10
    # "0"           // blue 11
    # ]

    dump_path = (
        os.getenv(home)
        + "/ikabot_world_dumps/s"
        + str(session.mundo)
        + "-"
        + str(session.servidor)
        + "/"
    )
    dump_path = dump_path.replace("\\", "/")
    dump_name = getDateTime() + ".json.gz"

    if shallow:
        dump_name = dump_name.replace(".json.gz", "_shallow") + ".json.gz"
        update_status(session, "Shallow dump is on. Dumping data...", 100, 100)
        world["islands"] = shallow_islands
        await asyncio.to_thread(dump, world, dump_path, dump_name)
        return dump_path + dump_name

    all_island = set()
    total_settlements = 0
    for island in shallow_islands:
        island_id = int(island["id"])
        x = int(island["x"])
        y = int(island["y"])
        if non_empty_islands and not int(island["players"]):
            continue
        if (
            coords is not None
            and radius is not None
            and ((x - coords[0]) ** 2 + (y - coords[1]) ** 2) ** 0.5 > radius
        ):
            continue
        all_island.add((island_id, x, y))
        total_settlements += int(island["players"])

    update_status(
        session,
        "Got {} islands with {} towns in total".format(
            len(all_island), str(total_settlements)
        ),
        100,
        5,
    )
    update_status(session, "Getting data for each island. This will take a while...", 0, 5)

    # scan each island
    all_island = sorted(all_island)
    await dump_islands(world, all_island, waiting_time, session)
    update_status(session, "Got {} individual islands".format(len(all_island)), 100, 100)

    name_suffix = "_partial" if partial else ""
    dump_name = dump_name.replace(".json.gz", name_suffix) + ".json.gz"
    update_status(session, "Dumping data to {}".format(dump_path + dump_name), 100, 100)
    await asyncio.to_thread(dump, world, dump_path, dump_name)
    return dump_path + dump_name


def dump(world, dump_path, dump_name):
    world["dump_end_date"] = time.time()
    p = Path(dump_path)
    p.mkdir(exist_ok=True, parents=True)
    with gzip.open(dump_path + dump_name, "wb") as file:
        json_string = json.dumps(world).encode("utf-8")
        file.write(json_string)


async def dump_islands(world, all_island, waiting_time, session):
    world_islands_number = len(all_island)
    for island in all_island:
        island_id = island[0]
        island_coords = (island[1], island[2])
        update_status(
            session,
            "Getting island id: {}, x: {}, y: {}".format(
                island_id, island_coords[0], island_coords[1]
            ),
            len(world["islands"]) / world_islands_number * 100,
            5 + (len(world["islands"]) / world_islands_number * 95),
        )
        try:
            html = await session.get("view=island&islandId=" + str(island_id))
        except Exception as e:
            if type(e).__name__ == "SessionExpiredError":
                raise
            # try again
            html = await session.get("view=island&islandId=" + str(island_id))
        island_data = getIsland(html)
        world["islands"].append(island_data)
        await asyncio.sleep(waiting_time)


def update_status(session, message, percent, percent_total):
    status = "{} {}%, total: {}%".format(
        message,
        round(percent, 1),
        round(percent_total, 1),
    )
    session.setStatus(status)


async def view_dump(session):
    selected_islands = set()
    dumps_root = (os.getenv(home) or "") + "/ikabot_world_dumps"

    files = (
        [
            file.replace("\\", "/")
            for file in get_files(dumps_root)
            if ".json.gz" in file
        ]
        if os.path.exists(dumps_root)
        else []
    )
    if not files:
        await tui_message(
            "View World Dump",
            f"No world dumps found in {dumps_root}.",
            level="warning",
        )
        return

    file_choices = [
        (
            f,
            f.split("/")[-2]
            + " "
            + f.split("/")[-1].replace(".json.gz", "").replace("_", " "),
        )
        for f in files
    ]
    selected_path = await tui_select(
        "View World Dump",
        file_choices,
        subtitle=f"All dumps are stored in {dumps_root}",
        allow_cancel=True,
        cancel_label="Back",
    )
    if selected_path is None:
        return

    with gzip.open(selected_path, "rb") as file:
        selected_dump = json.load(file)

    is_shallow = bool(selected_dump.get("shallow"))
    dump_title = f"World Dump — {selected_dump.get('name', 'Dump')}"

    while True:
        menu_choices = [
            (
                "map",
                f"View world map ({len(selected_dump['islands'])} islands, {len(selected_islands)} highlighted)",
            ),
            ("criteria", "Search islands by island criteria"),
        ]
        if not is_shallow:
            menu_choices.extend(
                [
                    ("player", "Search islands by player name"),
                    ("inactives", "Search for nearest inactive players"),
                    ("alliance", "Search for alliances"),
                    ("coords", "Search for a specific island by coordinates"),
                ]
            )
        if selected_islands:
            menu_choices.append(("clear", "Clear highlighted islands"))

        choice = await tui_select(
            dump_title,
            menu_choices,
            subtitle=(
                "Shallow dump (map data only)"
                if is_shallow
                else "Full dump (islands, cities, players & alliances)"
            ),
            allow_cancel=True,
            cancel_label="Back",
        )
        if choice is None:
            return
        elif choice == "map":
            await tui_view(
                f"World Map — {selected_dump.get('name', 'Dump')}",
                format_map(selected_dump["islands"], selected_islands),
                subtitle=f"{len(selected_dump['islands'])} islands | {len(selected_islands)} highlighted",
            )
        elif choice == "clear":
            selected_islands.clear()
        elif choice == "criteria":
            criteria_info = (
                "Available properties of an island:\n"
                "  resource_type : [1,2,3,4] // Wine, Marble, Crystal, Sulfur\n"
                "  miracle_type  : [1..8] // Hephaistos' Forge is 5\n"
                "  wood_lvl      : [1..] // forest level\n"
                "  luxury_lvl    : [1..] // luxury resource level (full dumps only)\n"
                "  players       : [0..] // number of players\n"
                "Example: players < 10 and wood_lvl == 30 and miracle_type == 5"
            )
            condition = await tui_input(
                "Search Islands by Criteria",
                "Condition",
                subtitle="Enter a Python boolean expression using the island properties below.",
                info=criteria_info,
            )
            if condition is None:
                continue

            try:
                filtered_islands = [
                    island
                    for island in filter(
                        lambda x: filter_on_condition(x, condition),
                        (
                            selected_dump["islands"]
                            if is_shallow
                            else convert_to_shallow(selected_dump["islands"])
                        ),
                    )
                ]
            except (SyntaxError, KeyError, AttributeError, ValueError):
                await tui_message(
                    "Search Islands by Criteria",
                    "Condition is invalid. Use only the available island properties and standard Python "
                    "conditional syntax (and, or, <, >, ==, parentheses).\n"
                    "Remember luxury_lvl is only available in full dumps!",
                    level="error",
                )
                continue

            if not filtered_islands:
                await tui_message(
                    "Search Islands by Criteria",
                    f"No islands matched condition:\n{condition}",
                    level="info",
                )
            else:
                await tui_view(
                    "Search Islands by Criteria",
                    "\n".join(str(island) for island in filtered_islands),
                    subtitle=f"{len(filtered_islands)} satisfying island(s)",
                )
        elif choice == "player":
            player_name = await tui_input(
                "Search by Player Name",
                "Player name",
                subtitle="Find islands belonging to a player and highlight them on the map.",
            )
            if player_name is None:
                continue
            players = []
            for island in selected_dump["islands"]:
                for city in island["cities"]:
                    if city["type"] != "empty" and player_name.lower() in city["Name"].lower():
                        players.append((city["Name"], island["id"]))
            if not players:
                await tui_message(
                    "Search by Player Name",
                    f"No players found matching '{player_name}'.",
                    level="warning",
                )
                continue
            unique_players = list(unique_tuples(players))
            picked_player = await tui_select(
                "Select Player to Highlight",
                [(p[0], p[0]) for p in unique_players],
                subtitle="Choose a player to add their islands to the map highlight.",
                allow_cancel=True,
                cancel_label="Cancel",
            )
            if picked_player is None:
                continue
            for pname, isl_id in players:
                if pname == picked_player:
                    selected_islands.add(int(isl_id))
            await tui_view(
                f"World Map — {picked_player}",
                format_map(selected_dump["islands"], selected_islands),
                subtitle=f"Highlighted islands for {picked_player}",
            )
        elif choice == "inactives":
            inactives_form = await tui_form(
                "Nearest Inactive Players",
                [
                    Field("x", "Center X", kind="int", required=True, min_val=0, max_val=100),
                    Field("y", "Center Y", kind="int", required=True, min_val=0, max_val=100),
                    Field(
                        "count",
                        "Number of inactives",
                        kind="int",
                        default=25,
                        required=True,
                        min_val=1,
                    ),
                ],
                subtitle="Find the nearest inactive players around [X:Y].",
                submit_label="Search",
            )
            if inactives_form is None:
                continue
            coords = (inactives_form["x"], inactives_form["y"])
            number_of_inactives = inactives_form["count"]
            islands_sorted = sorted(
                selected_dump["islands"],
                key=lambda island: (
                    (island["x"] - coords[0]) ** 2 + (island["y"] - coords[1]) ** 2
                )
                ** 0.5,
            )
            seen = set()
            inactives = []
            for island in islands_sorted:
                for city in island["cities"]:
                    if (
                        city["type"] != "empty"
                        and city["state"] == "inactive"
                        and city["Name"] not in seen
                    ):
                        seen.add(city["Name"])
                        inactives.append((city["Name"], island["x"], island["y"]))
                        if len(inactives) >= number_of_inactives:
                            break
                if len(inactives) >= number_of_inactives:
                    break
            if not inactives:
                await tui_message(
                    "Nearest Inactive Players",
                    "No inactive players found in this dump.",
                    level="info",
                )
            else:
                lines = [
                    f"{i}) {name}  [{ix}:{iy}]"
                    for i, (name, ix, iy) in enumerate(inactives, start=1)
                ]
                await tui_view(
                    "Nearest Inactive Players",
                    "\n".join(lines),
                    subtitle=f"Top {len(inactives)} nearest inactive player(s) from [{coords[0]}:{coords[1]}]",
                )
        elif choice == "alliance":
            while True:
                alliance_raw = await tui_input(
                    "Search for Alliances",
                    "Alliance TAG",
                    subtitle="Enter the alliance TAG you want to search for (ONLY tags).",
                )
                if alliance_raw is None:
                    break
                alliance = alliance_raw.strip().lower()
                user_islands = {}
                for island in selected_dump["islands"]:
                    for city in island["cities"]:
                        if "AllyTag" in city and city["AllyTag"].lower() == alliance:
                            user_name = city["Name"]
                            user_id = city["Id"]
                            if user_name not in user_islands:
                                user_islands[user_name] = {"id": user_id, "islands": set()}
                            user_islands[user_name]["islands"].add((island["x"], island["y"]))
                if user_islands:
                    lines = []
                    for user_name, infe in user_islands.items():
                        lines.append(
                            f"Player:{bcolors.CYAN} {user_name}{bcolors.ENDC}, "
                            f"Alliance:{bcolors.CYAN} {alliance}{bcolors.ENDC}"
                        )
                        island_coordss = ", ".join(
                            f"{x}:{y}" for x, y in sorted(infe["islands"])
                        )
                        lines.append(
                            f"- {bcolors.STONE}Islands{bcolors.ENDC}: {bcolors.YELLOW}{island_coordss}{bcolors.ENDC}"
                        )
                    await tui_view(
                        f"Alliance Search — {alliance}",
                        "\n".join(lines),
                        subtitle=f"{len(user_islands)} player(s) found",
                    )
                else:
                    await tui_message(
                        "Search for Alliances",
                        f"No alliance with tag '{alliance}' was found.",
                        level="warning",
                    )
                search_again = await tui_confirm(
                    "Search for Alliances",
                    "Do you want to search for another alliance?",
                    default=False,
                )
                if not search_again:
                    break
        elif choice == "coords":
            player_state_dict = {
                "": "Active",
                "inactive": "Inactive",
                "vacation": "Vacation Mode",
            }
            tradegood_dict = {
                1: "Wine",
                2: "Marble",
                3: "Crystal",
                4: "Sulphur",
            }
            wonder_dict = {
                "1": "Hephaistos",
                "2": "Hades",
                "3": "Demeter",
                "4": "Athene",
                "5": "Hermes",
                "6": "Ares",
                "7": "Poseidon",
                "8": "Colossus",
            }
            while True:
                coords_form = await tui_form(
                    "Search Island by Coordinates",
                    [
                        Field("x", "Coordinate X", kind="int", required=True, min_val=0, max_val=100),
                        Field("y", "Coordinate Y", kind="int", required=True, min_val=0, max_val=100),
                    ],
                    subtitle="Enter the coordinates [X:Y] of the island to search for.",
                    submit_label="Search",
                )
                if coords_form is None:
                    break
                x, y = coords_form["x"], coords_form["y"]
                island_found = False
                lines = []
                isl_name = ""
                for island in selected_dump["islands"]:
                    if int(island["x"]) == x and int(island["y"]) == y:
                        player_data = {}
                        player_city_count = {}
                        for city in island["cities"]:
                            if city["type"] == "city":
                                player_id = city["Id"]
                                player_city_count[player_id] = player_city_count.get(player_id, 0) + 1
                        for city in island["cities"]:
                            if city["type"] == "city":
                                player_name = city["Name"]
                                player_id = city["Id"]
                                player_state = player_state_dict.get(city["state"], city["state"])
                                player_alliance = city.get("AllyTag", "No Alliance")
                                if player_id not in player_data:
                                    player_score_raw = island.get("avatarScores", {}).get(player_id, {}).get("building_score_main", "0")
                                    player_score_int = int(str(player_score_raw).replace(",", ""))
                                    player_score = "{:,}".format(player_score_int // 100)
                                    city_count = player_city_count[player_id]
                                    player_data[player_id] = (
                                        f"{bcolors.CYAN}{player_name}{bcolors.ENDC} - "
                                        f"Score: {bcolors.YELLOW}{player_score}{bcolors.ENDC}, "
                                        f"Cities: {bcolors.YELLOW}{city_count}{bcolors.ENDC}, "
                                        f"State: {bcolors.CYAN}{player_state}{bcolors.ENDC}, "
                                        f"Alliance: {bcolors.CYAN}{player_alliance}{bcolors.ENDC}"
                                    )
                        isl_name = island["name"]
                        sum_cities = sum(1 for city in island["cities"] if city["type"] == "city")
                        wood_lvl = island["resourceLevel"]
                        luxury_lvl = island["tradegoodLevel"]
                        try:
                            tg_key = int(island["tradegood"])
                        except (TypeError, ValueError):
                            tg_key = island["tradegood"]
                        isl_type = tradegood_dict.get(tg_key, str(island["tradegood"]))
                        isl_id = island["id"]
                        wonder = wonder_dict.get(str(island["wonder"]), str(island["wonder"]))
                        wonder_lvl = island["wonderLevel"]
                        lines.append(
                            f"Island Name: {bcolors.CYAN}{isl_name}{bcolors.ENDC}, "
                            f"Number of cities: {bcolors.YELLOW}{sum_cities}{bcolors.ENDC}, "
                            f"Wonder: {bcolors.CYAN}{wonder}{bcolors.ENDC}, "
                            f"Wonder Level: {bcolors.YELLOW}{wonder_lvl}{bcolors.ENDC}"
                        )
                        lines.append(
                            f"Forest Level: {bcolors.YELLOW}{wood_lvl}{bcolors.ENDC}, "
                            f"Luxury Mine Level: {bcolors.YELLOW}{luxury_lvl}{bcolors.ENDC}, "
                            f"Island ID: {bcolors.YELLOW}{isl_id}{bcolors.ENDC}, "
                            f"Island Type: {bcolors.CYAN}{isl_type}{bcolors.ENDC}"
                        )
                        lines.append("")
                        if not player_data:
                            lines.append("No players on this island.")
                        else:
                            lines.append("Players:")
                            lines.extend(player_data.values())
                        island_found = True
                        break
                if island_found:
                    await tui_view(
                        f"Island [{x}:{y}] — {isl_name}",
                        "\n".join(lines),
                    )
                else:
                    await tui_message(
                        "Search Island by Coordinates",
                        f"No island was found at [{x}:{y}].",
                        level="warning",
                    )
                search_again = await tui_confirm(
                    "Search Island by Coordinates",
                    "Do you want to search for another island?",
                    default=False,
                )
                if not search_again:
                    break


def format_map(islands, selected_islands):
    """Formats a 100x100 ANSI-colored matrix with all world islands on it.
    Parameters
    ----------
    islands : [object]
        List of island objects to be displayed
    selected_islands: set
        Set of selected island IDs

    Returns
    -------
    rendered : str
    """
    world_map = [
        [bcolors.DARK_BLUE + "██" + bcolors.ENDC for _ in range(100)]
        for _ in range(100)
    ]
    selected_island_coords = []

    for island in islands:
        if int(island["id"]) in selected_islands:
            world_map[int(island["x"]) - 1][int(island["y"]) - 1] = (
                bcolors.DARK_RED + "◉ " + bcolors.ENDC
            )
            selected_island_coords.append((int(island["x"]), int(island["y"])))
        else:
            world_map[int(island["x"]) - 1][int(island["y"]) - 1] = (
                bcolors.DARK_GREEN + "◉ " + bcolors.ENDC
            )

    lines = ["".join(row) for row in reversed(world_map)]
    lines.append(
        bcolors.DARK_BLUE
        + "██"
        + bcolors.ENDC
        + " - Water, "
        + bcolors.DARK_GREEN
        + "◉"
        + bcolors.ENDC
        + " - Island, "
        + bcolors.DARK_RED
        + "◉"
        + bcolors.ENDC
        + " - Selected"
    )
    lines.append("")
    lines.append("Selected islands: " + str(selected_island_coords))
    return "\n".join(lines)


def print_map(islands, selected_islands):
    """Prints out a 100x100 matrix with all world islands on it. Selected islands are colored red.
    Parameters
    ----------
    islands : [object]
        List of island objects to be displayed
    selected_islands: set
        Set of selected island IDs
    """
    print(format_map(islands, selected_islands))


_ALLOWED_FILTER_KEYS = frozenset(
    {
        "x",
        "y",
        "id",
        "resource_type",
        "miracle_type",
        "wood_lvl",
        "luxury_lvl",
        "players",
    }
)


def filter_on_condition(island, condition):
    """Returns true if island satisfies condition
    Parameters
    ----------
    island : object
        Island to be tested on condition
    condition : str
        String that represents a valid python condition to be applied to filter the list of islands

    Returns
    -------
    is_satisfied : bool
        Bool indicating whether or not the island object satisfies the condition
    """
    tree = ast.parse(condition, mode="eval")

    def _eval_value(node):
        if isinstance(node, ast.Name):
            if node.id not in _ALLOWED_FILTER_KEYS:
                raise ValueError(f"Unknown island property: {node.id}")
            return int(island[node.id])
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)
        ):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd):
            return +_eval_value(node.operand)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -_eval_value(node.operand)
        raise ValueError(f"Unsupported value expression: {ast.dump(node)}")

    def _eval_bool(node):
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(_eval_bool(v) for v in node.values)
            if isinstance(node.op, ast.Or):
                return any(_eval_bool(v) for v in node.values)
            raise ValueError(f"Unsupported boolean operator: {ast.dump(node.op)}")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not _eval_bool(node.operand)
        if isinstance(node, ast.Compare):
            left = _eval_value(node.left)
            for op, comp in zip(node.ops, node.comparators):
                right = _eval_value(comp)
                if isinstance(op, ast.Eq):
                    ok = left == right
                elif isinstance(op, ast.NotEq):
                    ok = left != right
                elif isinstance(op, ast.Lt):
                    ok = left < right
                elif isinstance(op, ast.LtE):
                    ok = left <= right
                elif isinstance(op, ast.Gt):
                    ok = left > right
                elif isinstance(op, ast.GtE):
                    ok = left >= right
                else:
                    raise ValueError(f"Unsupported comparison operator: {ast.dump(op)}")
                if not ok:
                    return False
                left = right
            return True
        raise ValueError(f"Unsupported expression: {ast.dump(node)}")

    return bool(_eval_bool(tree.body))


def convert_to_shallow(islands):
    """Converts a list of islands from a deep dump into a shallow dump version of that list
    Parameters
    ----------
    islands : [object]
        List of island objects to be converted

    Returns
    -------
    islands : [object]
        List of objects that represent the stripped-down version of an island
    """
    return [
        {
            "x": str(island["x"]),
            "y": str(island["y"]),
            "id": island["id"],
            "name": island["name"],
            "resource_type": island["tradegood"],
            "miracle_type": island["wonder"],
            "wood_lvl": island["resourceLevel"],
            "luxury_lvl": island["tradegoodLevel"],
            "players": len(
                [city for city in island["cities"] if city["type"] != "empty"]
            ),
        }
        for island in islands
    ]


def unique_tuples(tuples):
    """Iterates over tuples with a unique first element"""
    seen = {}
    for t in tuples:
        if t[0] not in seen:
            seen[t[0]] = True
            yield t


def get_files(path):
    """
    Returns all full paths to every file in a directory and all it's subdirectories
    Parameters
    ----------
    path : str
        Path to directory
    Returns
    -------
    files : list
    """
    files = []
    for dirpath, dirnames, filenames in os.walk(path):
        for filename in filenames:
            files.append(os.path.join(dirpath, filename))
    return files

from ikabot.helpers.decorators import configurator
#! /usr/bin/env python3
# -*- coding: utf-8 -*-
"""Account status overview.

This command gathers the whole account in a single pass over the cities: each
city costs exactly two requests (the city page and one ``updateGlobalData``),
and everything shown afterwards is parsed from those responses.

The collected data is persisted to a per-account cache file in the OS temp
directory (like ikabot's log file) and reused on subsequent runs, so re-entering
this menu performs no requests at all. The menu (building-levels table/list and
per-city detail) is served entirely from that in-memory data. Option (3)
triggers an on-demand re-scan that refreshes the cache.
"""

import hashlib
import json
import os
import re
import tempfile
import time
from decimal import *

from ikabot.config import *
from ikabot.function.autoPirate import getPirateFortressPoints
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import bcolors
from ikabot.helpers.market import getGold
from ikabot.helpers.naval import *
from ikabot.helpers.pedirInfo import getIdsOfCities
from ikabot.helpers.resources import *
from ikabot.helpers.tui import tui_message, tui_select, tui_view
from ikabot.helpers.varios import *

getcontext().prec = 30

resources_abbr = {"1": "(W)", "2": "(M)", "3": "(C)", "4": "(S)"}


def getCacheFile(session):
    """Return the per-account cache file path.

    The data is not sensitive (no cookies), so like ikabot's own log file it
    lives in the OS temp directory (``%temp%`` on Windows, ``/tmp`` on Linux)
    and is cleaned up by the OS. The name is derived from the full canonical
    account key ``(mail, username, mundo, servidor)``, so different worlds on
    the same lobby email or token-only accounts never share cache data.
    """
    key_parts = (
        str(getattr(session, "mail", "") or "").strip().lower(),
        str(getattr(session, "username", "") or ""),
        str(getattr(session, "mundo", "") or ""),
        str(getattr(session, "servidor", "") or ""),
    )
    account = hashlib.sha256(
        ("ikabot-getstatus-" + "|".join(key_parts)).encode("utf-8")
    ).hexdigest()[:16]
    filename = "getstatus_{}.json".format(account)
    return (
        os.path.join(os.getenv("temp") or tempfile.gettempdir(), filename)
        if isWindows
        else os.path.join("/tmp", filename)
    )


def parseCityProduction(html, typeGood):
    """Extract the hourly wood and luxury-good production of a city from its HTML.

    Parameters
    ----------
    html : str
        The raw city page.
    typeGood : int
        The produced trade good (1=wine, 2=marble, 3=crystal, 4=sulfur).

    Returns
    -------
    (wood, good) : (int, int) or (None, None)
        The hourly productions, read straight from the already downloaded page
        so no extra request is needed. ``(None, None)`` when they cannot parse.
    """
    resource_search_pool = {
        1: "js_GlobalMenu_production_wine",
        2: "js_GlobalMenu_production_marble",
        3: "js_GlobalMenu_production_crystal",
        4: "js_GlobalMenu_production_sulfur",
    }
    production_pattern = r'<td id="{}"[^>]*>\s*([\d.,\s]+)\s*</td>'

    def clean_number(num_str):
        return re.sub(r'[^\d]', '', num_str)

    wood_match = re.search(
        production_pattern.format("js_GlobalMenu_resourceProduction"), html
    )
    luxury_match = re.search(
        production_pattern.format(resource_search_pool[typeGood]), html
    )
    if not wood_match or not luxury_match:
        return None, None
    return int(clean_number(wood_match.group(1))), int(
        clean_number(luxury_match.group(1))
    )


def formatBuildingLevel(level, isBusy):
    """Render a building level for tables, appending a '+' while it upgrades."""
    lvl = str(level)
    if level < 10:
        lvl = " " + lvl
    if isBusy:
        lvl += "+"
    return lvl


def formatBuildingTable(city_names, ids, city_buildings):
    """Build the building-levels table as a formatted multi-line string.

    Duplicated buildings (e.g. warehouses) are folded into a single row whose
    cell lists the level of every instance (``40,37,43``). Columns are packed
    according to the terminal width and stacked into sections for smooth
    scrolling inside ``tui_view``.
    """
    by_name = {}
    for cid in ids:
        for (name, level, isBusy, pos) in city_buildings[cid]:
            by_name.setdefault(name, {}).setdefault(cid, []).append((level, isBusy, pos))
    building_names = sorted(by_name)
    if not building_names:
        return "No buildings found."

    cells = {}
    for name in building_names:
        name_cells = {}
        for cid in ids:
            entries = by_name[name].get(cid)
            if entries is None:
                name_cells[cid] = "-"
            else:
                name_cells[cid] = ",".join(
                    formatBuildingLevel(level, isBusy).strip()
                    for (level, isBusy, pos) in entries
                )
        cells[name] = name_cells

    def city_width(cid):
        width = max(15, len(city_names[cid]))
        for name in building_names:
            width = max(width, len(cells[name][cid]))
        return width

    widths = {cid: city_width(cid) for cid in ids}

    try:
        term_width = os.get_terminal_size().columns
    except OSError:
        term_width = 120

    label_fixed = 26
    available = max(20, term_width - label_fixed)
    chunks = []
    chunk = []
    used = 0
    for cid in ids:
        w = widths[cid] + 1
        if chunk and used + w > available:
            chunks.append(chunk)
            chunk = []
            used = 0
        chunk.append(cid)
        used += w
    if chunk:
        chunks.append(chunk)

    lines = []
    for idx, page in enumerate(chunks, 1):
        if len(chunks) > 1:
            lines.append("Page {}/{}".format(idx, len(chunks)))
        col_width = max(widths[cid] for cid in page)
        header = "{:<25}".format("Building")
        for cid in page:
            header += "|{:>{}}".format(city_names[cid], col_width)
        lines.append(header)
        lines.append("-" * len(header))

        for name in building_names:
            row = "{:<25}".format(decodeUnicodeEscape(name)[:25])
            for cid in page:
                row += "|{:>{}}".format(cells[name][cid], col_width)
            lines.append(row)

        lines.append("-" * len(header))
        if idx < len(chunks):
            lines.append("")

    return "\n".join(lines)


def displayBuildingTable(city_names, ids, city_buildings):
    """Print the building-levels table."""
    print(formatBuildingTable(city_names, ids, city_buildings))


def formatBuildingList(city_names, ids, city_buildings, city_tradegoods):
    """Format every city's buildings in board order, tagged with slot position."""
    lines = []
    for cid in ids:
        buildings = city_buildings[cid]
        if not buildings:
            continue
        abbr = resources_abbr.get(str(city_tradegoods[cid]), "")
        lines.append("{} {}:".format(city_names[cid], abbr))
        for (name, level, isBusy, pos) in buildings:
            lines.append(
                "  {}: Lv{} (pos {})".format(
                    decodeUnicodeEscape(name),
                    formatBuildingLevel(level, isBusy).strip(),
                    pos + 1,
                )
            )
        lines.append("")

    if not lines:
        return "No buildings found."
    return "\n".join(lines).rstrip()


def displayBuildingList(city_names, ids, city_buildings, city_tradegoods):
    """Print every city's buildings in board order."""
    print(formatBuildingList(city_names, ids, city_buildings, city_tradegoods))


def formatCityDetail(city, city_header, wood_prod, good_prod, color_arr):
    """Build the ANSI-colored city detail string for ``tui_view``."""
    lines = []
    lines.append(
        "\033[1m{}{}{}".format(
            color_arr[int(city_header["producedTradegood"])],
            city["cityName"],
            color_arr[0],
        )
    )

    resources = city["availableResources"]
    storageCapacity = city["storageCapacity"]
    citizens = city["freeCitizens"]
    housing_space = int(city_header["currentResources"]["population"])

    color_resources = []
    for i in range(len(materials_names)):
        if resources[i] == storageCapacity:
            color_resources.append(bcolors.RED)
        else:
            color_resources.append(bcolors.ENDC)

    lines.append("Population:")
    lines.append(
        "{}: {} {}: {}".format(
            "Housing space",
            addThousandSeparator(housing_space),
            "Citizens",
            addThousandSeparator(citizens),
        )
    )
    lines.append("Storage: {}".format(addThousandSeparator(storageCapacity)))
    lines.append("Resources:")
    res_parts = []
    for i in range(len(materials_names)):
        res_parts.append(
            "{} {}{}{}".format(
                materials_names[i],
                color_resources[i],
                addThousandSeparator(resources[i]),
                bcolors.ENDC,
            )
        )
    lines.append(" ".join(res_parts))

    typeGood = int(city_header["producedTradegood"])
    lines.append("Production:")
    lines.append(
        "{}: {} {}: {}".format(
            materials_names[0],
            addThousandSeparator(wood_prod),
            materials_names[typeGood],
            addThousandSeparator(good_prod),
        )
    )

    hasTavern = "tavern" in [building["building"] for building in city["position"]]
    if hasTavern:
        consumption_per_hour = city["wineConsumptionPerHour"]
        if consumption_per_hour == 0:
            lines.append(
                "{}{}Does not consume wine!{}".format(
                    bcolors.RED, bcolors.BOLD, bcolors.ENDC
                )
            )
        else:
            if typeGood == 1 and good_prod >= consumption_per_hour:
                elapsed_time_run_out = "∞"
            else:
                consumption_per_second = Decimal(consumption_per_hour) / Decimal(3600)
                remaining_resources_to_consume = Decimal(resources[1]) / Decimal(
                    consumption_per_second
                )
                elapsed_time_run_out = daysHoursMinutes(remaining_resources_to_consume)
            lines.append("There is wine for: {}".format(elapsed_time_run_out))

    lines.append("")
    for building in city["position"]:
        if building["name"] in ("", "empty"):
            continue
        if building["isMaxLevel"] is True:
            color = bcolors.BLACK
        elif building["canUpgrade"] is True:
            color = bcolors.GREEN
        else:
            color = bcolors.RED

        lines.append(
            "lv:{}\t{}{}{}".format(
                formatBuildingLevel(building["level"], building["isBusy"]),
                color,
                building["name"],
                bcolors.ENDC,
            )
        )

    return "\n".join(lines)


def showCityDetail(city, city_header, wood_prod, good_prod, color_arr):
    print(formatCityDetail(city, city_header, wood_prod, good_prod, color_arr))


def formatAccountSummary(data):
    """Build the empire summary string from the cached/fresh data dict."""
    lines = []
    lines.append(
        "Ships {:d}/{:d}".format(int(data["available_ships"]), int(data["total_ships"]))
    )
    pirate_points = data.get("pirate_points")
    if pirate_points is not None:
        lines.append(str(pirate_points))
    lines.append("")
    lines.append("Total:")
    hdr = "{:>10}|".format(" ") + "|".join(
        "{:>12}".format(materials_names_english[i]) for i in range(len(materials_names))
    ) + "|"
    avail = "{:>10}|".format("Available") + "|".join(
        "{:>12}".format(addThousandSeparator(data["total_resources"][i]))
        for i in range(len(materials_names))
    ) + "|"
    prod = "{:>10}|".format("Production") + "|".join(
        "{:>12}".format(addThousandSeparator(data["total_production"][i]))
        for i in range(len(materials_names))
    ) + "|"
    lines.extend([hdr, avail, prod, ""])
    lines.append(
        "Housing Space: {}, Citizens: {}".format(
            addThousandSeparator(data["total_housing_space"]),
            addThousandSeparator(data["total_citizens"]),
        )
    )
    lines.append(
        "Gold: {}, Gold production: {}".format(
            addThousandSeparator(data["total_gold"]),
            addThousandSeparator(data["total_gold_production"]),
        )
    )
    lines.append(
        "Wine consumption: {}".format(
            addThousandSeparator(data["total_wine_consumption"])
        )
    )
    return "\n".join(lines)


def displayAccountSummary(data):
    """Print the account summary."""
    print(formatAccountSummary(data))


def saveCache(session, data):
    """Persist the collected account data to the per-account cache file.

    Stores a ``saved_at`` timestamp so the next run can show how old the data
    is. If the file cannot be written (e.g. read-only directory) a warning is
    printed with the attempted path instead of failing silently.
    """
    cache_file = getCacheFile(session)
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            data["saved_at"] = time.time()
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        print("Warning: could not write cache to {}".format(cache_file))


def loadCache(session):
    """Load the account data from the cache file.

    Returns
    -------
    dict or None
        The cached data, or ``None`` when the file is missing, cannot be parsed
        or does not hold any own city (in which case a fresh scan is required).
    """
    try:
        with open(getCacheFile(session), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not data.get("own_ids"):
        return None
    return data


async def collectData(session):
    """Scan the whole account in a single pass, with no unnecessary requests.

    For each city exactly two pages are fetched (the city page and one global
    update), and everything else is parsed from those responses: account-wide
    totals, city buildings with their slot positions and hourly productions.
    The pirate fortress is queried only once, after the loop. All the menu
    screens afterwards read from the returned dict. This is also used by the
    (3) refresh option.
    """
    (ids, __) = await getIdsOfCities(session)
    total_resources = [0] * len(materials_names)
    total_production = [0] * len(materials_names)
    total_wine_consumption = 0
    total_housing_space = 0
    total_citizens = 0
    available_ships = 0
    total_ships = 0
    total_gold = 0
    total_gold_production = 0
    pirate_city_id = None

    city_info = {}
    city_headers = {}
    city_names = {}
    city_tradegoods = {}
    city_productions = {}
    city_buildings = {}

    for id in ids:
        html = await session.get("view=city&cityId={}".format(id), noIndex=True)
        data = await session.get("view=updateGlobalData&ajax=1", noIndex=True)
        await wait(0.5)
        json_data = json.loads(data, strict=False)
        json_data = json_data[0][1]["headerData"]
        if json_data["relatedCity"]["owncity"] != 1:
            continue

        cid = str(id)
        city = getCity(html)
        city_info[cid] = city
        city_headers[cid] = json_data
        city_names[cid] = city["cityName"]
        city_tradegoods[cid] = json_data["producedTradegood"]
        typeGood = int(json_data["producedTradegood"])
        city_productions[cid] = parseCityProduction(html, typeGood)
        city_buildings[cid] = [
            (building["name"], building["level"], building["isBusy"], building["position"])
            for building in city["position"]
            if building["name"] not in ("", "empty")
        ]

        if pirate_city_id is None:
            for building in city["position"]:
                if building["building"] == "pirateFortress":
                    pirate_city_id = cid
                    break

        total_production[0] += int(Decimal(json_data["resourceProduction"]) * 3600)
        total_production[typeGood] += int(
            Decimal(json_data["tradegoodProduction"]) * 3600
        )
        total_wine_consumption += json_data["wineSpendings"]
        total_housing_space += int(json_data["currentResources"]["population"])
        total_citizens += int(json_data["currentResources"]["citizens"])
        total_resources[0] += json_data["currentResources"]["resource"]
        total_resources[1] += json_data["currentResources"]["1"]
        total_resources[2] += json_data["currentResources"]["2"]
        total_resources[3] += json_data["currentResources"]["3"]
        total_resources[4] += json_data["currentResources"]["4"]
        available_ships = json_data["freeTransporters"]
        total_ships = json_data["maxTransporters"]
        total_gold = int(Decimal(json_data["gold"]))
        total_gold_production = int(
            Decimal(
                json_data["income"]
                + json_data["godGoldResult"]
                + json_data["badTaxAccountant"]
                + json_data["upkeep"]
                + json_data["scientistsUpkeep"]
            )
        )

    pirate_points = None
    if pirate_city_id is not None:
        points = await getPirateFortressPoints(session, int(pirate_city_id))
        if points is not None:
            (capture_points, crew_points) = points
            pirate_points = "Pirate fortress: {} capture points, {} crew strength".format(
                addThousandSeparator(capture_points),
                addThousandSeparator(crew_points),
            )

    return {
        "own_ids": [cid for cid in city_info],
        "city_info": city_info,
        "city_headers": city_headers,
        "city_names": city_names,
        "city_tradegoods": city_tradegoods,
        "city_productions": city_productions,
        "city_buildings": city_buildings,
        "total_resources": total_resources,
        "total_production": total_production,
        "total_wine_consumption": total_wine_consumption,
        "total_housing_space": total_housing_space,
        "total_citizens": total_citizens,
        "available_ships": available_ships,
        "total_ships": total_ships,
        "total_gold": total_gold,
        "total_gold_production": total_gold_production,
        "pirate_points": pirate_points,
    }


@configurator
async def getStatus(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list

    The account is scanned once (or loaded from the disk cache when present),
    and both the building-levels and the city-detail menus are then served
    entirely from that in-memory data without any further requests. Selecting
    refresh re-scans the account on demand and refreshes the cache.
    """
    try:
        color_arr = [
            bcolors.ENDC,
            bcolors.HEADER,
            bcolors.STONE,
            bcolors.BLUE,
            bcolors.WARNING,
        ]

        data = loadCache(session)
        if data is None:
            data = await collectData(session)
            saveCache(session, data)
            cache_subtitle = "Freshly scanned empire status"
        else:
            saved_at = data.get("saved_at")
            if saved_at is None:
                stamp = ""
            else:
                stamp = " (from {})".format(
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(saved_at))
                )
            cache_subtitle = "Using cached data{} — select Refresh data to re-scan".format(stamp)

        own_ids = data["own_ids"]
        if not own_ids:
            await tui_message("Empire Status", "No own cities found.", level="warning")
            event.set()
            return None

        while True:
            summary_text = formatAccountSummary(data)
            selected = await tui_select(
                "Empire Status",
                [
                    ("summary", "View full empire summary"),
                    ("buildings_table", "Building levels (Table)"),
                    ("buildings_list", "Building levels (List)"),
                    ("city_detail", "City details"),
                    ("refresh", "Refresh data (re-scan account)"),
                ],
                subtitle=cache_subtitle,
                info=summary_text,
                allow_cancel=True,
                cancel_label="Exit",
            )

            if selected is None:
                event.set()
                return None

            if selected == "summary":
                await tui_view("Empire Status", summary_text, subtitle=cache_subtitle)
            elif selected == "refresh":
                data = await collectData(session)
                saveCache(session, data)
                own_ids = data["own_ids"]
                cache_subtitle = "Freshly refreshed empire status"
            elif selected == "buildings_table":
                table_text = formatBuildingTable(
                    data["city_names"], own_ids, data["city_buildings"]
                )
                await tui_view("Building Levels (Table)", table_text)
            elif selected == "buildings_list":
                list_text = formatBuildingList(
                    data["city_names"],
                    own_ids,
                    data["city_buildings"],
                    data["city_tradegoods"],
                )
                await tui_view("Building Levels (List)", list_text)
            elif selected == "city_detail":
                while True:
                    city_choices = [
                        (
                            cid,
                            "{} {}".format(
                                data["city_names"][cid],
                                resources_abbr.get(str(data["city_tradegoods"][cid]), ""),
                            ).strip(),
                        )
                        for cid in own_ids
                    ]
                    cid = await tui_select(
                        "City Details",
                        city_choices,
                        allow_cancel=True,
                        cancel_label="Back",
                    )
                    if cid is None:
                        break
                    wood_prod, good_prod = data["city_productions"][cid]
                    if wood_prod is None or good_prod is None:
                        wood_prod = int(
                            Decimal(data["city_headers"][cid]["resourceProduction"]) * 3600
                        )
                        good_prod = int(
                            Decimal(data["city_headers"][cid]["tradegoodProduction"]) * 3600
                        )
                    detail_text = formatCityDetail(
                        data["city_info"][cid],
                        data["city_headers"][cid],
                        wood_prod,
                        good_prod,
                        color_arr,
                    )
                    await tui_view(
                        f"City Details — {data['city_names'][cid]}",
                        detail_text,
                    )

    except KeyboardInterrupt:
        event.set()
        return None
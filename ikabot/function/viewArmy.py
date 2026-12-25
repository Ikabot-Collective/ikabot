import json
import re

from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import bcolors
from ikabot.helpers.pedirInfo import chooseCity, getIdsOfCities
from ikabot.helpers.tui import tui_message, tui_select, tui_view
from ikabot.helpers.varios import addThousandSeparator, wait, decodeUnicodeEscape


async def getCityMilitaryData(session, city_id):
    params = {
        "view": "cityMilitary",
        "activeTab": "tabUnits",
        "cityId": city_id,
        "currentTab": "tabUnits",
        "currentCityId": city_id,
        "templateView": "cityMilitary",
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    data = await session.post(params=params)
    data = json.loads(data, strict=False)
    return data[1][1][1]


def extractTooltipsAndValues(data):
    tooltips = re.findall(r'<div[^>]*class="[^"]*tooltip[^"]*"[^>]*>(.*?)</div>', data)
    values = re.findall(r"<td>\s*([^<]+)\s*</td>", data)
    return tooltips, values


def parseUnits(html):
    tooltips, values = extractTooltipsAndValues(html)
    ground = {}
    ships = {}
    for i, (tooltip, value) in enumerate(zip(tooltips, values)):
        clean = re.sub(r'[\.,\s]|&nbsp;', '', value)
        if clean.isdigit():
            count = int(clean)
            if count > 0:
                name = decodeUnicodeEscape(tooltip.strip())
                if i <= 14:
                    ground[name] = count
                else:
                    ships[name] = count
    return ground, ships


resources_abbr = {"1": "(W)", "2": "(M)", "3": "(C)", "4": "(S)"}


def formatTable(city_names, ids, city_ground, city_ships, cities, show_ships):
    city_data = {}
    all_units = set()
    for city_id in ids:
        data = city_ships[city_id] if show_ships else city_ground[city_id]
        city_data[city_id] = data
        all_units.update(data.keys())

    all_units = sorted(all_units)

    if not all_units:
        kind = "troops" if not show_ships else "ships"
        return "{}No {} found in selected {}.{}".format(
            bcolors.WARNING,
            kind,
            "city" if len(ids) == 1 else "cities",
            bcolors.ENDC,
        )

    col_width = max(12, max(len(city_names[city_id]) for city_id in ids))

    header_plain = "{:<25}".format("Unit" if not show_ships else "Ship")
    for city_id in ids:
        header_plain += "|{:>{}}".format(city_names[city_id][:col_width], col_width)
    header_plain += "|{:>{}}".format("Total", col_width)

    lines = [
        f"{bcolors.BOLD}{bcolors.CYAN}{header_plain}{bcolors.ENDC}",
        f"{bcolors.STONE}{'-' * len(header_plain)}{bcolors.ENDC}",
    ]

    grand_total = 0
    for unit_name in all_units:
        row = f"{bcolors.YELLOW}{unit_name[:25]:<25}{bcolors.ENDC}"
        unit_total = 0
        for city_id in ids:
            count = city_data[city_id].get(unit_name, 0)
            formatted = "{:>{}}".format(addThousandSeparator(count), col_width)
            if count == 0:
                row += f"|{bcolors.STONE}{formatted}{bcolors.ENDC}"
            else:
                row += f"|{formatted}"
            unit_total += count
        row += "|{}{:>{}}{}".format(
            bcolors.BOLD, addThousandSeparator(unit_total), col_width, bcolors.ENDC
        )
        lines.append(row)
        grand_total += unit_total

    lines.append(f"{bcolors.STONE}{'-' * len(header_plain)}{bcolors.ENDC}")
    total_plain = "{:<25}".format("Total")
    for city_id in ids:
        city_total = sum(city_data[city_id].values())
        total_plain += "|{:>{}}".format(addThousandSeparator(city_total), col_width)
    total_plain += "|{:>{}}".format(addThousandSeparator(grand_total), col_width)
    lines.append(f"{bcolors.BOLD}{bcolors.GREEN}{total_plain}{bcolors.ENDC}")
    return "\n".join(lines)


def displayTable(city_names, ids, city_ground, city_ships, cities, show_ships):
    print(formatTable(city_names, ids, city_ground, city_ships, cities, show_ships))


def formatSections(city_names, ids, city_ground, city_ships, cities, show_ships):
    lines = []
    grand_total = 0
    any_data = False
    for city_id in ids:
        data = city_ships[city_id] if show_ships else city_ground[city_id]
        if not data:
            continue
        any_data = True
        tg = str(cities.get(city_id, {}).get("tradegood", ""))
        abbr = resources_abbr.get(tg, "")
        title_suffix = f" {abbr}" if abbr else ""
        lines.append(f"{bcolors.BOLD}{bcolors.CYAN}{city_names[city_id]}{title_suffix}:{bcolors.ENDC}")
        city_total = 0
        for unit_name in sorted(data):
            count = data[unit_name]
            lines.append(
                f"  {bcolors.YELLOW}{unit_name}{bcolors.ENDC}: {addThousandSeparator(count)}"
            )
            city_total += count
        lines.append(
            f"  {bcolors.BOLD}Total:{bcolors.ENDC} {addThousandSeparator(city_total)}"
        )
        lines.append("")
        grand_total += city_total

    if not any_data:
        kind = "troops" if not show_ships else "ships"
        return "{}No {} found in selected {}.{}".format(
            bcolors.WARNING,
            kind,
            "city" if len(ids) == 1 else "cities",
            bcolors.ENDC,
        )
    lines.append(f"{bcolors.STONE}{'-' * 30}{bcolors.ENDC}")
    lines.append(
        f"{bcolors.BOLD}{bcolors.GREEN}Grand total: {addThousandSeparator(grand_total)}{bcolors.ENDC}"
    )
    return "\n".join(lines)


def displaySections(city_names, ids, city_ground, city_ships, cities, show_ships):
    print(formatSections(city_names, ids, city_ground, city_ships, cities, show_ships))


async def _load_military_data(session, target_ids, target_cities):
    city_names = {}
    city_ground = {}
    city_ships = {}
    for idx, city_id in enumerate(target_ids):
        city = target_cities[city_id]
        clean_name = decodeUnicodeEscape(city["name"])
        city_names[city_id] = clean_name
        html = await getCityMilitaryData(session, city["id"])
        ground, ships = parseUnits(html)
        city_ground[city_id] = ground
        city_ships[city_id] = ships
        if idx < len(target_ids) - 1:
            await wait(0.3, maxrandom=0.7)
    return city_names, city_ground, city_ships


@configurator
async def viewArmy(session, event, stdin_fd, predetermined_input):
    try:
        selected = await tui_select(
            "View Army",
            [
                ("all_troops", "All Cities — Troops"),
                ("all_ships", "All Cities — Fleet"),
                ("city_troops", "Single City — Troops"),
                ("city_ships", "Single City — Fleet"),
            ],
            subtitle="Choose scope and force type to inspect",
            allow_cancel=True,
            cancel_label="Back",
        )
        if selected is None:
            return None

        show_ships = selected.endswith("_ships")
        single_city_mode = selected.startswith("city_")

        all_ids, all_cities = await getIdsOfCities(session)
        if single_city_mode:
            chosen_city = await chooseCity(
                session,
                title="View Army — Select City",
                allow_none=True,
            )
            if chosen_city is None:
                return None
            cid = str(chosen_city["id"])
            city_meta = dict(all_cities.get(cid, chosen_city))
            city_meta.setdefault("id", cid)
            city_meta.setdefault("name", chosen_city.get("name", cid))
            active_ids = [cid]
            active_cities = {cid: city_meta}
        else:
            active_ids = list(all_ids)
            active_cities = dict(all_cities)

        if not active_ids:
            await tui_message("View Army", "No cities found.", level="warning")
            return None

        await tui_message(
            "View Army",
            "Gathering military data for {:d} {}...".format(
                len(active_ids), "city" if len(active_ids) == 1 else "cities"
            ),
            level="info",
            wait_enter=False,
        )
        city_names, city_ground, city_ships = await _load_military_data(
            session, active_ids, active_cities
        )

        loaded_all = not single_city_mode
        view_ids = list(active_ids)
        table_format = True

        while True:
            scope_label = (
                city_names[view_ids[0]] if len(view_ids) == 1 else "All Cities"
            )
            kind_label = "Fleet" if show_ships else "Troops"
            fmt_label = "Table" if table_format else "Sections"
            content = (
                formatTable(city_names, view_ids, city_ground, city_ships, active_cities, show_ships)
                if table_format
                else formatSections(city_names, view_ids, city_ground, city_ships, active_cities, show_ships)
            )
            await tui_view(
                f"{kind_label} — {scope_label}",
                content,
                subtitle=f"Format: {fmt_label}",
            )

            next_choices = [
                ("troops", "View Troops"),
                ("ships", "View Fleet"),
                (
                    "toggle_fmt",
                    f"Switch Format to {'Sections' if table_format else 'Table'}",
                ),
            ]
            if len(view_ids) == 1 and len(all_ids) > 1:
                next_choices.append(("all_cities", "View All Cities"))
            if len(all_ids) > 1:
                next_choices.append(("pick_city", "View Specific City"))

            action = await tui_select(
                "View Army — Options",
                next_choices,
                subtitle=f"Current: {kind_label} | {scope_label} | {fmt_label}",
                allow_cancel=True,
                cancel_label="Back to Menu",
            )
            if action is None:
                return None
            if action == "troops":
                show_ships = False
            elif action == "ships":
                show_ships = True
            elif action == "toggle_fmt":
                table_format = not table_format
            elif action == "all_cities":
                if not loaded_all:
                    await tui_message(
                        "View Army",
                        "Gathering military data for all {:d} cities...".format(len(all_ids)),
                        level="info",
                        wait_enter=False,
                    )
                    missing_ids = [cid for cid in all_ids if cid not in city_names]
                    m_names, m_ground, m_ships = await _load_military_data(
                        session, missing_ids, all_cities
                    )
                    city_names.update(m_names)
                    city_ground.update(m_ground)
                    city_ships.update(m_ships)
                    active_cities = dict(all_cities)
                    loaded_all = True
                view_ids = list(all_ids)
            elif action == "pick_city":
                chosen_city = await chooseCity(
                    session,
                    title="View Army — Select City",
                    allow_none=True,
                )
                if chosen_city is None:
                    continue
                cid = str(chosen_city["id"])
                if cid not in city_names:
                    city_meta = dict(all_cities.get(cid, chosen_city))
                    city_meta.setdefault("id", cid)
                    city_meta.setdefault("name", chosen_city.get("name", cid))
                    active_cities[cid] = city_meta
                    m_names, m_ground, m_ships = await _load_military_data(
                        session, [cid], active_cities
                    )
                    city_names.update(m_names)
                    city_ground.update(m_ground)
                    city_ships.update(m_ships)
                view_ids = [cid]

    except KeyboardInterrupt:
        return None

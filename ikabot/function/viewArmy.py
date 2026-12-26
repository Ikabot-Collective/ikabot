import json
import re

from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import bcolors
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.tui import Field, tui_form, tui_message, tui_view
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


def _format_army_view(
    city_names, view_ids, city_ground, city_ships, active_cities, unit_type, view_format
):
    fmt_fn = formatTable if view_format == "table" else formatSections
    if unit_type == "troops":
        return fmt_fn(city_names, view_ids, city_ground, city_ships, active_cities, False)
    if unit_type == "fleet":
        return fmt_fn(city_names, view_ids, city_ground, city_ships, active_cities, True)
    troops_body = fmt_fn(
        city_names, view_ids, city_ground, city_ships, active_cities, False
    )
    fleet_body = fmt_fn(
        city_names, view_ids, city_ground, city_ships, active_cities, True
    )
    return (
        f"{bcolors.BOLD}{bcolors.CYAN}=== TROOPS ==={bcolors.ENDC}\n"
        f"{troops_body}\n\n"
        f"{bcolors.BOLD}{bcolors.CYAN}=== FLEET ==={bcolors.ENDC}\n"
        f"{fleet_body}"
    )


@configurator
async def viewArmy(session, event, stdin_fd, predetermined_input):
    try:
        all_ids, all_cities = await getIdsOfCities(session)
        if not all_ids:
            await tui_message("View Army", "No cities found.", level="warning")
            return None

        city_opts = format_city_choices(all_ids, all_cities)

        fields = [
            Field(
                "scope",
                "Scope",
                kind="select",
                default="all",
                choices=[
                    ("all", f"All cities ({len(all_ids)})"),
                    ("single", "Single city"),
                ],
            ),
            Field(
                "city",
                "City",
                kind="select",
                default=city_opts[0][0],
                choices=city_opts,
                indent=2,
                visible_when=lambda v: v["scope"] == "single",
            ),
            Field(
                "unit_type",
                "Force type",
                kind="select",
                default="both",
                choices=[
                    ("troops", "Troops"),
                    ("fleet", "Fleet"),
                    ("both", "Both (Troops & Fleet)"),
                ],
            ),
            Field(
                "view_format",
                "Display format",
                kind="select",
                default="table",
                choices=[
                    ("table", "Table"),
                    ("sections", "Sections"),
                ],
            ),
        ]

        form_data = await tui_form(
            "View Army",
            fields,
            subtitle="Choose scope, force type, and display format to inspect",
            submit_label="View Army",
        )
        if form_data is None:
            return None

        scope = form_data["scope"]
        unit_type = form_data["unit_type"]
        view_format = form_data["view_format"]

        if scope == "single":
            cid = str(form_data["city"])
            city_meta = dict(all_cities.get(cid, {"id": cid, "name": cid}))
            city_meta.setdefault("id", cid)
            active_ids = [cid]
            active_cities = {cid: city_meta}
        else:
            active_ids = list(all_ids)
            active_cities = dict(all_cities)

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

        scope_label = (
            city_names[active_ids[0]] if len(active_ids) == 1 else "All Cities"
        )
        kind_labels = {"troops": "Troops", "fleet": "Fleet", "both": "Troops & Fleet"}
        kind_label = kind_labels.get(unit_type, "Army")
        fmt_label = "Table" if view_format == "table" else "Sections"
        content = _format_army_view(
            city_names,
            active_ids,
            city_ground,
            city_ships,
            active_cities,
            unit_type,
            view_format,
        )
        await tui_view(
            f"{kind_label} — {scope_label}",
            content,
            subtitle=f"Format: {fmt_label}",
        )
        return None
    except KeyboardInterrupt:
        return None

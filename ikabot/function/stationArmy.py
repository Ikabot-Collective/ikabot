import json
import re

from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import bcolors
from ikabot.helpers.naval import getAvailableShips
from ikabot.helpers.pedirInfo import chooseCity, getIdsOfCities, getShipCapacity
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
    tui_select,
    tui_view,
)
from ikabot.helpers.varios import addThousandSeparator, decodeUnicodeEscape

_UNIT_NAMES = {
    "301": "Slinger",
    "302": "Swordsman",
    "303": "Hoplite",
    "304": "Sulphur Carabineer",
    "305": "Mortar",
    "306": "Catapult",
    "307": "Battering Ram",
    "308": "Steam Giant",
    "309": "Balloon-Bombardier",
    "310": "Cook",
    "311": "Doctor",
    "312": "Gyrocopter",
    "313": "Archer",
    "315": "Spearman",
    "210": "Ram-Ship",
    "211": "Fire Ship",
    "212": "Diving Boat",
    "213": "Ballista Ship",
    "214": "Catapult Ship",
    "215": "Mortar Ship",
    "216": "Steam Ram",
    "217": "Rocket Ship",
    "218": "Paddle Speedboat",
    "219": "Balloon Carrier",
    "220": "Tender",
}

async def getCityMilitaryData(session, city_id):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : int

    returns
    -------
    data : dict
    """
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
    tooltips =  re.findall(r'<div[^>]*class="[^"]*tooltip[^"]*"[^>]*>(.*?)</div>', data)
    values = re.findall(r"<td>\s*([^<]+)\s*</td>", data)
    return tooltips, values


def calculateTotals(tooltips, values):
    total_units = 0
    total_ships = 0

    desc_value_dict = {}

    for i, (tooltip, value) in enumerate(zip(tooltips, values)):
        value = re.sub(r'[\.,\s]|&nbsp;', '', value)
        is_digit = value.isdigit()
        int_value = int(value) if is_digit else 0

        if is_digit and int_value > 0:
            desc_value_dict.setdefault(tooltip, []).append(int_value)

            if i <= 14:
                total_units += int_value
            else:
                total_ships += int_value

    return desc_value_dict, total_units, total_ships


def _parse_int(value):
    clean = re.sub(r"[\.,\s]|&nbsp;", "", str(value or ""))
    return int(clean) if clean.isdigit() else 0


async def _fetch_deployment_units(session, type_army, destination_city_id, origin_city_id):
    params = {
        "view": "deployment",
        "deploymentType": "army" if type_army else "fleet",
        "destinationCityId": destination_city_id,
        "backgroundView": "city",
        "currentCityId": origin_city_id,
        "actionRequest": actionRequest,
        "ajax": 1,
    }
    ship_capacity, _freighter_capacity = await getShipCapacity(session)

    data = await session.post(params=params)
    amount_results = re.findall(r'<div class=\\"amount\\">(.*?)<\\/div>', data)

    if type_army:
        army_results = re.findall(
            r'name=\\"cargo_army_([^\\]+)_upkeep\\"\\n\s+value=\\"([^\\"]+)\\"', data
        )
        weight_total_ships = int(await getAvailableShips(session)) * ship_capacity
        weight_results = re.findall(r'<div class=\\"weight\\">(.*?)<\\/div>', data)
    else:
        army_results = re.findall(
            r'name=\\"cargo_fleet_([^\\]+)_upkeep\\"\\n\s+value=\\"([^\\"]+)\\"', data
        )
        weight_total_ships = 0
        weight_results = []

    prefix = "army" if type_army else "fleet"
    entries = []
    for i, result in enumerate(army_results):
        if i >= len(amount_results):
            break
        army_code = result[0]
        upkeep = result[1]
        quantity = _parse_int(amount_results[i])
        if quantity <= 0:
            continue
        weight = _parse_int(weight_results[i]) if (type_army and i < len(weight_results)) else 0
        default_label = f"{'Unit' if type_army else 'Ship'} {army_code}"
        entries.append(
            {
                "code": army_code,
                "name": _UNIT_NAMES.get(str(army_code), default_label),
                "upkeep_key": f"cargo_{prefix}_{army_code}_upkeep",
                "upkeep": upkeep,
                "qty_key": f"cargo_{prefix}_{army_code}",
                "available": quantity,
                "weight": weight,
            }
        )
    return entries, weight_total_ships


async def getArmyAvailable(session, type_army, destination_city_id, origin_city_id, event, *, notify=True):
    entries, weight_total_ships = await _fetch_deployment_units(
        session, type_army, destination_city_id, origin_city_id
    )
    if not entries:
        return None

    army_available = {}
    weight_total_army = 0
    for entry in entries:
        army_available[entry["upkeep_key"]] = entry["upkeep"]
        army_available[entry["qty_key"]] = str(entry["available"])
        if type_army and entry["weight"] > 0:
            weight_total_army += entry["available"] * entry["weight"]

    if type_army and weight_total_army > weight_total_ships:
        if notify:
            await tui_message(
                "Station Army",
                "Not enough ships to transport all the units!",
                level="warning",
            )
        return None
    return army_available


async def sendArmy(session, origin_city, destination_city, type_army, army_available):
    params = {
        "action": "transportOperations",
        "function": "deployArmy" if type_army else "deployFleet",
        "actionRequest": actionRequest,
        "islandId": destination_city["islandId"],
        "destinationCityId": destination_city["id"],
        "deploymentType": "army" if type_army else "fleet",
        "backgroundView": "city",
        "currentCityId": origin_city["id"],
        "templateView": "deployment",
        "ajax": 1,
    }

    for army in army_available:
        params[army] = army_available[army]

    await session.post(params=params)


def _format_garrison_table(rows):
    name_w = max([12] + [len(name) for name, _, _ in rows])
    header = (
        f"{bcolors.BOLD}{bcolors.CYAN}"
        f"{'City':<{name_w}} | {'Units':>12} | {'Ships':>12}"
        f"{bcolors.ENDC}"
    )
    divider = "-" * (name_w + 30)
    lines = [header, divider]
    sum_units = 0
    sum_ships = 0
    for name, total_units, total_ships in rows:
        sum_units += total_units
        sum_ships += total_ships
        lines.append(
            f"{name:<{name_w}} | {addThousandSeparator(total_units):>12} | {addThousandSeparator(total_ships):>12}"
        )
    lines.append(divider)
    lines.append(
        f"{bcolors.BOLD}{bcolors.GREEN}"
        f"{'Total':<{name_w}} | {addThousandSeparator(sum_units):>12} | {addThousandSeparator(sum_ships):>12}"
        f"{bcolors.ENDC}"
    )
    return "\n".join(lines)


@configurator
async def stationArmy(session, event, stdin_fd, predetermined_input):
    try:
        ids, cities = await getIdsOfCities(session)
        garrison_rows = []
        for city_id in ids:
            city = cities[city_id]
            data = await getCityMilitaryData(session, city["id"])
            desc, values = extractTooltipsAndValues(data)
            _army, total_units, total_ships = calculateTotals(desc, values)
            garrison_rows.append(
                (decodeUnicodeEscape(city["name"]), total_units, total_ships)
            )

        full_table = _format_garrison_table(garrison_rows)
        compact_info = (
            full_table
            if len(garrison_rows) <= 5
            else "\n".join(full_table.splitlines()[:7] + [f"... ({len(garrison_rows)} cities total — choose Overview to view all)"])
        )

        choices = [
            (1, "Move troops (origin -> destination)"),
            (2, "Move ships (origin -> destination)"),
            (3, "Move all ground units to a city"),
            (4, "Move all maritime units to a city"),
            (5, "Move all units (troops & ships) to a city"),
        ]
        if len(garrison_rows) > 5:
            choices.append(("overview", "View full garrison overview"))

        while True:
            selected = await tui_select(
                "Station Army",
                choices,
                subtitle="Choose how to deploy your troops or fleet",
                info=compact_info,
                allow_cancel=True,
                cancel_label="Back",
            )
            if selected is None:
                return None
            if selected == "overview":
                await tui_view("Station Army — Garrison Overview", full_table)
                continue
            break

        if selected in (1, 2):
            type_army = selected == 1
            kind_label = "Troops" if type_army else "Ships"
            origin_city = await chooseCity(
                session,
                title=f"Station {kind_label} — Origin City",
                allow_none=True,
            )
            if origin_city is None:
                return None
            destination_city = await chooseCity(
                session,
                title=f"Station {kind_label} — Destination City",
                allow_none=True,
            )
            if destination_city is None:
                return None
            if str(origin_city["id"]) == str(destination_city["id"]):
                await tui_message(
                    "Station Army",
                    "The city of origin and the destination city cannot be the same!",
                    level="warning",
                )
                return None

            entries, weight_total_ships = await _fetch_deployment_units(
                session, type_army, destination_city["id"], origin_city["id"]
            )
            if not entries:
                await tui_message(
                    "Station Army",
                    "No {} units available in {}.".format(
                        "ground" if type_army else "maritime",
                        decodeUnicodeEscape(origin_city["name"]),
                    ),
                    level="warning",
                )
                return None

            fields = [
                Field(
                    key=f"unit_{entry['code']}",
                    label=f"{entry['name']} (max {addThousandSeparator(entry['available'])})",
                    kind="int",
                    default=entry["available"],
                    min_val=0,
                    max_val=entry["available"],
                )
                for entry in entries
            ]
            form_vals = await tui_form(
                f"Station {kind_label} — Select Quantities",
                fields,
                subtitle="{} -> {} (defaults to all available)".format(
                    decodeUnicodeEscape(origin_city["name"]),
                    decodeUnicodeEscape(destination_city["name"]),
                ),
                submit_label="Review Deployment",
            )
            if form_vals is None:
                return None

            army_payload = {}
            chosen_lines = []
            selected_weight = 0
            for entry in entries:
                qty = int(form_vals.get(f"unit_{entry['code']}") or 0)
                if qty > 0:
                    army_payload[entry["upkeep_key"]] = entry["upkeep"]
                    army_payload[entry["qty_key"]] = str(qty)
                    chosen_lines.append(
                        f"  {entry['name']}: {addThousandSeparator(qty)}"
                    )
                    if type_army and entry["weight"] > 0:
                        selected_weight += qty * entry["weight"]

            if not chosen_lines:
                await tui_message(
                    "Station Army",
                    "No units selected to deploy.",
                    level="info",
                )
                return None

            if type_army and selected_weight > weight_total_ships:
                await tui_message(
                    "Station Army",
                    "Not enough ships to transport the selected units!",
                    level="warning",
                )
                return None

            confirm_msg = "\n".join(
                [
                    "Origin:      {}".format(decodeUnicodeEscape(origin_city["name"])),
                    "Destination: {}".format(decodeUnicodeEscape(destination_city["name"])),
                    "",
                    "Units to deploy:",
                    *chosen_lines,
                    "",
                    "Send these units now?",
                ]
            )
            confirmed = await tui_confirm(
                f"Station {kind_label} — Confirm",
                confirm_msg,
                default=True,
            )
            if not confirmed:
                return None

            await sendArmy(
                session,
                origin_city,
                destination_city,
                type_army,
                army_payload,
            )
            await tui_message(
                "Station Army",
                "{} sent from {} to {}!".format(
                    kind_label,
                    decodeUnicodeEscape(origin_city["name"]),
                    decodeUnicodeEscape(destination_city["name"]),
                ),
                level="success",
            )
            return None

        if selected in (3, 4, 5):
            destination_city = await chooseCity(
                session,
                title="Station Army — Destination City",
                allow_none=True,
            )
            if destination_city is None:
                return None

            scope_desc = {
                3: "all ground units",
                4: "all maritime units",
                5: "all ground and maritime units",
            }[selected]
            confirmed = await tui_confirm(
                "Station Army — Confirm Mass Deployment",
                "Move {} from every other city to {}?".format(
                    scope_desc, decodeUnicodeEscape(destination_city["name"])
                ),
                default=True,
            )
            if not confirmed:
                return None

            ids, cities = await getIdsOfCities(session)
            report_lines = []

            if selected in (3, 5):
                for city_id in ids:
                    if str(city_id) == str(destination_city["id"]):
                        continue
                    city = cities[city_id]
                    cname = decodeUnicodeEscape(city["name"])
                    entries, weight_total_ships = await _fetch_deployment_units(
                        session, True, destination_city["id"], city["id"]
                    )
                    if not entries:
                        report_lines.append(f"  {cname}: no ground units available")
                        continue
                    total_w = sum(e["available"] * e["weight"] for e in entries if e["weight"] > 0)
                    if total_w > weight_total_ships:
                        report_lines.append(f"  {cname}: skipped ground units (not enough ships)")
                        continue
                    payload = {}
                    for e in entries:
                        payload[e["upkeep_key"]] = e["upkeep"]
                        payload[e["qty_key"]] = str(e["available"])
                    await sendArmy(session, city, destination_city, True, payload)
                    report_lines.append(f"  {cname}: ground units sent")

            if selected in (4, 5):
                for city_id in ids:
                    if str(city_id) == str(destination_city["id"]):
                        continue
                    city = cities[city_id]
                    cname = decodeUnicodeEscape(city["name"])
                    army_available = await getArmyAvailable(
                        session,
                        False,
                        destination_city["id"],
                        city["id"],
                        event,
                        notify=False,
                    )
                    if army_available is not None:
                        await sendArmy(
                            session,
                            city,
                            destination_city,
                            False,
                            army_available,
                        )
                        report_lines.append(f"  {cname}: maritime units sent")
                    else:
                        report_lines.append(f"  {cname}: no maritime units available")

            body = (
                "Mass deployment to {}:\n\n{}".format(
                    decodeUnicodeEscape(destination_city["name"]),
                    "\n".join(report_lines),
                )
                if report_lines
                else "No other cities to deploy from."
            )
            await tui_message("Station Army — Summary", body, level="success")
            return None
    except KeyboardInterrupt:
        return None

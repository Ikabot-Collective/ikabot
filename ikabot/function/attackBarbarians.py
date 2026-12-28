#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import math
import re
import time
import traceback
from decimal import *

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import getCity, getIsland
from ikabot.helpers.naval import *
from ikabot.helpers.pedirInfo import (
    format_city_choices,
    getIdsOfCities,
    getIslandsIds,
    getShipCapacity,
)
from ikabot.helpers.planRoutes import waitForArrival
from ikabot.helpers.process import set_child_mode
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.varios import *
from ikabot.helpers.taskConfig import asBool, asInt, getCityById, requireOwnCity
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
    tui_select,
)
from ikabot.function.sendResources import get_island

getcontext().prec = 30


def parse_game_int(text):
    """Parse a number rendered by the game, dropping any thousand separator."""
    for sep in (",", ".", " ", "\xa0", " "):
        text = text.replace(sep, "")
    return int(text.replace("-", "0"))


async def _load_islands(session):
    idsIslands = await getIslandsIds(session)
    islands = []
    for idIsland in idsIslands:
        html = await session.get(island_url + str(idIsland))
        island = getIsland(html)
        if isinstance(island.get("barbarians"), dict):
            islands.append(island)
    islands.sort(key=lambda island: island["id"])
    return islands


def _format_island_choices(islands):
    longest_name = max((len(str(island.get("name", ""))) for island in islands), default=0)
    choices = []
    for island in islands:
        name = str(island.get("name", ""))
        pad_name = " " * (longest_name - len(name)) + name
        barb = island.get("barbarians") or {}
        warn = " (currently destroyed)" if barb.get("destroyed") == 1 else ""
        tg = island.get("tradegood")
        tg_char = (
            materials_names[int(tg)][0].upper()
            if tg is not None and str(tg).isdigit() and 0 <= int(tg) < len(materials_names)
            else "?"
        )
        label = "[{}:{}] {} ({}) : barbarians lv: {} ({}){}".format(
            island.get("x", "?"),
            island.get("y", "?"),
            pad_name,
            tg_char,
            barb.get("level", "?"),
            barb.get("city", ""),
            warn,
        )
        choices.append((str(island["id"]), label))
    return choices


async def choose_island(session):
    islands = await _load_islands(session)
    if not islands:
        await tui_message("Attack Barbarians", "No barbarian islands found.", level="warning")
        return None
    if len(islands) == 1:
        return islands[0]
    island_by_id = {str(isl["id"]): isl for isl in islands}
    choices = [(island_by_id[iid], lbl) for iid, lbl in _format_island_choices(islands)]
    return await tui_select(
        "Attack Barbarians — Select Island",
        choices,
        subtitle="In which island do you want to attack the barbarians?",
        allow_cancel=True,
        cancel_label="Back",
    )


async def get_barbarians_lv(session, island, ship_capacity):
    params = {
        "view": "barbarianVillage",
        "destinationIslandId": island["id"],
        "oldBackgroundView": "city",
        "cityWorldviewScale": "1",
        "islandId": island["id"],
        "backgroundView": "island",
        "currentIslandId": island["id"],
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    resp = await session.post(params=params)
    resp = json.loads(resp, strict=False)

    level = int(math.ceil(resp[2][1]["js_islandBarbarianLevel"]["text"]))
    gold = parse_game_int(resp[2][1]["js_islandBarbarianResourcegold"]["text"])

    resources = [0] * len(materials_names)
    for i in range(len(materials_names)):
        if i == 0:
            resources[i] = parse_game_int(
                resp[2][1]["js_islandBarbarianResourceresource"]["text"]
            )
        else:
            resources[i] = parse_game_int(
                resp[2][1]["js_islandBarbarianResourcetradegood{:d}".format(i)]["text"]
            )

    html = resp[1][1][1]
    troops = re.findall(
        r'<div class="army \w*?">\s*<div class=".*?">(.*?)</div>\s*</div>\s*</td>\s*</tr>\s*<tr>\s*<td class="center">\s*([\d.,\xa0 ]+)',
        html,
    )
    troops = [(name, parse_game_int(amount)) for name, amount in troops]

    total_cargo = sum(resources)
    ships = math.ceil(Decimal(total_cargo) / Decimal(ship_capacity))

    info = {
        "island_id": island["id"],
        "level": level,
        "gold": gold,
        "resources": resources,
        "troops": troops,
        "ships": ships,
    }

    return info


async def get_units(session, city):
    params = {
        "view": "cityMilitary",
        "activeTab": "tabUnits",
        "cityId": city["id"],
        "backgroundView": "city",
        "currentCityId": city["id"],
        "currentTab": "multiTab1",
        "actionRequest": actionRequest,
        "ajax": "1",
    }

    resp = await session.post(params=params)
    resp = json.loads(resp, strict=False)
    html = resp[1][1][1]
    html = html.split('<div class="fleet')[0]

    unit_id_names = re.findall(
        r'<div class="army (.*?)">\s*<div class="tooltip">(.*?)<\/div>', html
    )
    unit_amounts = re.findall(r"<td>(.*?)\s*</td>", html)

    units = {}
    for i in range(len(unit_id_names)):
        amount = parse_game_int(unit_amounts[i])
        unit_id = unit_id_names[i][0][1:]
        unit_name = unit_id_names[i][1]
        units[unit_id] = {}
        units[unit_id]["name"] = unit_name
        units[unit_id]["amount"] = amount

    return units


def _format_barbarians_info(babarians_info):
    """Build a compact summary of the barbarian village garrison and loot."""
    if not isinstance(babarians_info, dict) or "troops" not in babarians_info:
        return None
    lines = []
    level = babarians_info.get("level")
    ships = babarians_info.get("ships")
    header_parts = []
    if level is not None:
        header_parts.append(f"Barbarians Lv.{level}")
    if ships is not None:
        header_parts.append(f"Ships to loot all: {ships}")
    if header_parts:
        lines.append(" | ".join(header_parts))
    troops = babarians_info.get("troops") or []
    if troops:
        troop_parts = [f"{addThousandSeparator(amount)} {name}" for name, amount in troops]
        lines.append("Garrison: " + ", ".join(troop_parts))
    return "\n".join(lines) if lines else None


def _format_plan_summary(plan, total_units):
    """Build a readable summary of planned attack/loot rounds."""
    lines = []
    for idx, ar in enumerate(plan, start=1):
        tag = "Loot round" if ar.get("loot") else f"Battle round {ar['round']}"
        unit_parts = [
            f"{addThousandSeparator(amt)} {total_units.get(uid, {}).get('name', uid)}"
            for uid, amt in ar["units"].items()
        ]
        ships_part = "" if ar.get("loot") else f" | Ships: {ar.get('ships', 0)}"
        lines.append(f"  {idx}. {tag}: {', '.join(unit_parts)}{ships_part}")
    return "\n".join(lines)


def _build_attack_breadcrumb(island, city, babarians_info, plan=None, total_units=None, *, compact=True):
    """Build a persistent context breadcrumb showing island, origin city, barbarian info & planned rounds."""
    lines = []
    header_parts = []
    if isinstance(island, dict):
        header_parts.append(
            "Island: [{}:{}] {}".format(
                island.get("x", "?"),
                island.get("y", "?"),
                decodeUnicodeEscape(str(island.get("name", island.get("id", "")))),
            )
        )
    if isinstance(city, dict):
        cname = decodeUnicodeEscape(str(city.get("name", city.get("id", ""))))
        header_parts.append(f"Origin: {cname}")
    if isinstance(babarians_info, dict) and babarians_info.get("level") is not None:
        lvl_str = f"Barbarians: Lv.{babarians_info['level']}"
        if babarians_info.get("ships") is not None:
            lvl_str += f" ({babarians_info['ships']} ships to loot all)"
        header_parts.append(lvl_str)
    if header_parts:
        lines.append(" | ".join(header_parts))

    if isinstance(babarians_info, dict) and babarians_info.get("troops"):
        troop_parts = [
            f"{addThousandSeparator(amount)} {name}"
            for name, amount in babarians_info["troops"]
        ]
        lines.append("Garrison: " + ", ".join(troop_parts))

    if plan:
        lines.append(f"Planned rounds ({len(plan)}):")
        plan_lines = _format_plan_summary(plan, total_units or {}).splitlines()
        if compact and len(plan_lines) > 4:
            lines.append(plan_lines[0])
            lines.append(f"  ... ({len(plan_lines) - 3} more round(s))")
            lines.extend(plan_lines[-2:])
        else:
            lines.extend(plan_lines)

    return "\n".join(lines) if lines else None


async def plan_attack(session, city, babarians_info, *, island=None, total_units=None):
    if total_units is None:
        total_units = await get_units(session, city)

    if sum(total_units[unit_id]["amount"] for unit_id in total_units) == 0:
        await tui_message(
            "Attack Barbarians",
            "You don't have any troops in this city!",
            level="warning",
        )
        return None

    plan = []
    total_ships = None
    last = False

    while True:
        units_available = {}
        for unit_id in total_units:
            already_sent = sum(
                p["units"][u] for p in plan for u in p["units"] if u == unit_id
            )
            if already_sent < total_units[unit_id]["amount"]:
                units_available[unit_id] = {
                    "amount": total_units[unit_id]["amount"] - already_sent,
                    "name": total_units[unit_id]["name"],
                }

        if len(units_available) == 0:
            await tui_message(
                "Attack Barbarians",
                "No more troops available to send.",
                level="info",
            )
            break

        fields = []
        for idx, (unit_id, uinfo) in enumerate(units_available.items()):
            unit_amount = uinfo["amount"]
            unit_name = uinfo["name"]
            fields.append(
                Field(
                    key=f"unit_{unit_id}",
                    label=f"{unit_name} (max {addThousandSeparator(unit_amount)})",
                    kind="int",
                    default=0,
                    min_val=0,
                    max_val=unit_amount,
                    section="Troops for this Round" if idx == 0 else None,
                )
            )

        max_ships = 0
        if last is False:
            options_section_set = False
            if len(plan) > 0:
                round_def = len(plan) + 1
                fields.append(
                    Field(
                        key="round",
                        label="Battle round",
                        kind="int",
                        default=round_def,
                        min_val=2,
                        section="Round Options",
                        help_text="Battle round in which these troops arrive (min 2)",
                    )
                )
                options_section_set = True
            if total_ships is None:
                total_ships = await getTotalShips(session)
            max_ships = total_ships - sum(ar.get("ships", 0) for ar in plan)
            if max_ships > 0:
                fields.append(
                    Field(
                        key="ships",
                        label=f"Merchant ships (max {max_ships})",
                        kind="int",
                        default=0,
                        min_val=0,
                        max_val=max_ships,
                        section=None if options_section_set else "Round Options",
                        help_text="Merchant ships to send in this round",
                    )
                )
                options_section_set = True
            fields.append(
                Field(
                    key="next_action",
                    label="After this round",
                    kind="select",
                    default="finish",
                    choices=[
                        ("finish", "Finish planning & review attack"),
                        ("attack", "Add another battle round"),
                        ("loot", "Add final looting round (collect remaining resources)"),
                    ],
                    section=None if options_section_set else "Round Options",
                    help_text="Choose whether to add another round after this one",
                )
            )

        round_title = (
            "Attack Barbarians — Looting Round"
            if last
            else f"Attack Barbarians — Round {len(plan) + 1}"
        )
        round_subtitle = (
            "Select troops to collect remaining resources (they need to destroy the wall)"
            if last
            else "Enter troop quantities and options for this round"
        )
        breadcrumb = _build_attack_breadcrumb(
            island, city, babarians_info, plan, total_units, compact=True
        )
        form_data = await tui_form(
            round_title,
            fields,
            subtitle=round_subtitle,
            info=breadcrumb,
            submit_label="Finish Loot Round" if last else "Continue",
        )
        if form_data is None:
            return None

        round_units = {}
        for unit_id in units_available:
            amount_to_send = int(form_data.get(f"unit_{unit_id}") or 0)
            if amount_to_send > 0:
                round_units[unit_id] = amount_to_send

        if not round_units:
            await tui_message(
                "Attack Barbarians",
                "Please select at least one unit for this round.",
                level="warning",
            )
            continue

        attack_round = {"units": round_units, "loot": last}
        if last:
            attack_round["round"] = len(plan) + 1
        else:
            if len(plan) > 0:
                attack_round["round"] = int(form_data["round"])
            else:
                attack_round["round"] = 1
            attack_round["ships"] = int(form_data.get("ships") or 0) if max_ships > 0 else 0

        plan.append(attack_round)

        if last:
            break

        next_action = form_data.get("next_action", "finish")
        if next_action == "finish":
            break
        if next_action == "loot":
            last = True

    if not plan:
        return None

    plan.sort(key=lambda ar: (ar.get("loot", False), ar["round"]))
    if plan and plan[-1].get("loot", False):
        non_loot_rounds = [ar["round"] for ar in plan[:-1]]
        plan[-1]["round"] = (max(non_loot_rounds) + 1) if non_loot_rounds else 1
    return plan




async def get_unit_data(session, city_id, unit_id):
    params_w = {
        "view": "unitdescription",
        "unitId": unit_id,
        "helpId": 9,
        "subHelpId": 0,
        "backgroundView": "city",
        "currentCityId": city_id,
        "templateView": "unitdescription",
        "actionRequest": actionRequest,
        "ajax": 1,
    }
    resp = await session.post(params=params_w)
    resp = json.loads(resp, strict=False)
    html = resp[1][1][1]

    weight = re.search(
        r'<li class="weight fifthpos" title=".*?"><span\s*class="accesshint">\'.*?\': </span>(\d+)</li>',
        html,
    ).group(1)
    weight = int(weight)

    speed = re.search(
        r'<span class="textLabel">.*?</span>\s*(\d+)\s*<br/>',
        html,
    ).group(1)
    speed = int(speed)

    name = re.search(r'<div class="contentBox01h">\s*<h3 class="header">([^<]+)</h3>', html).group(1)
    name = str(name)

    return {"speed": speed, "weight": weight, "name": name}


def city_is_in_island(city, island):
    return city["x"] == island["x"] and city["y"] == island["y"]


async def get_barbarians_info(session, island_id):
    query = {
        "view": "barbarianVillage",
        "destinationIslandId": island_id,
        "backgroundView": "island",
        "currentIslandId": island_id,
        "actionRequest": actionRequest,
        "ajax": 1,
    }
    resp = await session.post(params=query)
    resp = json.loads(resp, strict=False)
    return resp


async def wait_until_can_attack(session, city, island, travel_time=0):
    html = await session.get(island_url + island["id"])
    island = getIsland(html)

    if (
        island["barbarians"]["underAttack"] == 0
        and island["barbarians"]["destroyed"] == 0
    ):
        # an attack might be on its way
        await wait_for_arrival(session, city, island)
        html = await session.get(island_url + island["id"])
        island = getIsland(html)

    if island["barbarians"]["underAttack"] == 1:
        # a battle is taking place
        attacks = await get_current_attacks(session, city["id"], island["id"])
        attacks_fighting = filter_fighting(attacks)
        eventTimes = [attack["eventTime"] for attack in attacks_fighting]
        if len(eventTimes) > 0:
            wait_time = max(eventTimes)
            wait_time -= time.time()
            await wait(wait_time + 5)
        else:
            # someone else's battle: it is not listed in our movements, check again later
            await wait(60)
        await wait_until_can_attack(session, city, island, travel_time)

    if island["barbarians"]["destroyed"] == 1:
        # the barbarians are destroyed and can't be attacked
        resp = await get_barbarians_info(session, island["id"])
        if "barbarianCityCooldownTimer" in resp[2][1]:
            wait_time = resp[2][1]["barbarianCityCooldownTimer"]["countdown"]["enddate"]
            wait_time -= time.time()
            wait_time -= travel_time
            await wait(wait_time + 5)
        else:
            # no cooldown shown yet: check again later instead of asking the game in a loop
            await wait(60)
        await wait_until_can_attack(session, city, island, travel_time)


async def get_movements(session, city_id=None):
    if city_id is None:
        city_id = await getCurrentCityId(session)
    query = {
        "view": "militaryAdvisor",
        "oldView": "updateGlobalData",
        "cityId": city_id,
        "backgroundView": "city",
        "currentCityId": city_id,
        "templateView": "militaryAdvisor",
        "actionRequest": actionRequest,
        "ajax": 1,
    }

    resp = await session.post(params=query)
    resp = json.loads(resp, strict=False)
    movements = resp[1][1][2]["viewScriptParams"]["militaryAndFleetMovements"]

    return movements


async def get_current_attacks(session, city_id, island_id):

    movements = await get_movements(session, city_id)
    curr_attacks = []

    for movement in movements:
        if movement["event"]["mission"] != 13:
            continue
        if movement["target"]["islandId"] != int(island_id):
            continue
        if movement["event"]["isReturning"] != 0:
            continue
        if movement["origin"]["cityId"] == -1:
            continue

        curr_attacks.append(movement)

    return curr_attacks


async def wait_for_arrival(session, city, island):
    attacks = await get_current_attacks(session, city["id"], island["id"])
    attacks = filter_loading(attacks) + filter_traveling(attacks)
    eventTimes = [attack["eventTime"] for attack in attacks]

    if len(eventTimes) == 0:
        return

    wait_time = max(eventTimes)
    wait_time -= time.time()
    await wait(wait_time + 5)

    await wait_for_arrival(session, city, island)


async def wait_for_round(session, city, island, travel_time, battle_start, round_number):
    if round_number == 1:
        await wait_until_can_attack(session, city, island, travel_time)
    else:
        wait_time = battle_start + (round_number - 2) * 15 * 60
        wait_time -= time.time()
        wait_time -= travel_time
        await wait(wait_time + 5)

        if battle_start < time.time():
            # the island's id: it used to read the island with the city's id
            html = await session.get(island_url + str(island["id"]))
            island = getIsland(html)
            assert (
                island["barbarians"]["underAttack"] == 1
            ), "the battle ended before expected"


def calc_travel_time(city, island, speed):
    if city["x"] == island["x"] and city["y"] == island["y"]:
        return math.ceil(36000 / speed)
    else:
        return math.ceil(
            1200
            * math.sqrt(
                ((city["x"] - island["x"]) ** 2) + ((city["y"] - island["y"]) ** 2)
            )
        )


def filter_loading(attacks):
    return [attack for attack in attacks if attack["event"]["missionState"] == 1]


def filter_traveling(attacks,onlyCanAbort=True):
    return [
        attack
        for attack in attacks
        if attack["event"]["missionState"] == 2 and (onlyCanAbort is False or (onlyCanAbort is True and attack["event"]["canAbort"]))
    ]


def filter_fighting(attacks):
    return [
        attack
        for attack in attacks
        if attack["event"]["missionState"] == 2 and attack["event"]["canRetreat"]
    ]


async def wait_until_attack_is_over(session, city, island):
    html = await session.get(island_url + island["id"])
    island = getIsland(html)

    while island["barbarians"]["destroyed"] == 0:

        attacks = await get_current_attacks(session, city["id"], island["id"])
        # the attack probably failed
        if len(attacks) == 0:
            return

        eventTimes = [attack["eventTime"] for attack in attacks]
        wait_time = min(eventTimes)
        wait_time -= time.time()
        await wait(wait_time + 5)

        html = await session.get(island_url + island["id"])
        island = getIsland(html)


async def load_troops(
    session, city, island, attack_round, units_data, attack_data, ship_capacity, extra_cargo=0
):
    ships_needed = Decimal(extra_cargo) / Decimal(ship_capacity)
    speeds = []
    current_units = await get_units(session, city)
    for unit_id in attack_round["units"]:
        amount_to_send = min(
            attack_round["units"][unit_id], current_units[unit_id]["amount"]
        )
        attack_data["cargo_army_{}".format(unit_id)] = amount_to_send

        if unit_id not in units_data:
            units_data[unit_id] = await get_unit_data(session, city["id"], unit_id)

        speeds.append(units_data[unit_id]["speed"])

        if city_is_in_island(city, island) is False:
            weight = units_data[unit_id]["weight"]
            ships_needed += Decimal(amount_to_send * weight) / Decimal(ship_capacity)

    ships_needed = math.ceil(ships_needed)
    speed = min(speeds)
    travel_time = calc_travel_time(city, island, speed)
    return attack_data, ships_needed, travel_time


async def loot(session, island, city, units_data, loot_round, ship_capacity):
    while True:

        attack_data = {
            "action": "transportOperations",
            "function": "attackBarbarianVillage",
            "actionRequest": actionRequest,
            "islandId": island["id"],
            "destinationCityId": 0,
            "cargo_army_304_upkeep": 3,
            "cargo_army_304": 0,
            "cargo_army_315_upkeep": 1,
            "cargo_army_315": 0,
            "cargo_army_302_upkeep": 4,
            "cargo_army_302": 0,
            "cargo_army_303_upkeep": 3,
            "cargo_army_303": 0,
            "cargo_army_312_upkeep": 15,
            "cargo_army_312": 0,
            "cargo_army_309_upkeep": 45,
            "cargo_army_309": 0,
            "cargo_army_307_upkeep": 15,
            "cargo_army_307": 0,
            "cargo_army_306_upkeep": 25,
            "cargo_army_306": 0,
            "cargo_army_305_upkeep": 30,
            "cargo_army_305": 0,
            "cargo_army_311_upkeep": 20,
            "cargo_army_311": 0,
            "cargo_army_310_upkeep": 10,
            "cargo_army_310": 0,
            "transporter": 0,
            "barbarianVillage": 1,
            "backgroundView": "island",
            "currentIslandId": island["id"],
            "templateView": "plunder",
            "ajax": 1,
        }

        # make sure we have ships on the port
        ships_available = await waitForArrival(session)

        # if the barbarians are active again or all the resources were stolen, return
        html = await session.get(island_url + island["id"])
        island = getIsland(html)
        destroyed = island["barbarians"]["destroyed"] == 1
        resources = (await get_barbarians_lv(session, island, ship_capacity))["resources"]
        if destroyed is False or sum(resources) == 0:
            return

        # if we already sent an attack and we still have ships on the port, it was the last one
        attacks = await get_current_attacks(session, city["id"], island["id"])
        attacks = filter_loading(attacks) + filter_traveling(attacks)
        if len(attacks) > 0:
            return

        attack_data, ships_needed, travel_time = await load_troops(
            session, city, island, loot_round, units_data, attack_data, ship_capacity, sum(resources)
        )
        attack_data["transporter"] = min(ships_available, ships_needed)

        # make sure we have time to send the attack
        time_left = None
        resp = await get_barbarians_info(session, island["id"])
        if "barbarianCityCooldownTimer" in resp[2][1]:
            time_left = resp[2][1]["barbarianCityCooldownTimer"]["countdown"]["enddate"]
            time_left -= time.time()
        if time_left is not None and travel_time > time_left:
            return

        # send attack
        await session.post(params=attack_data)


def unit_id(units, value, name):
    """The id of one of the city's units ("303"), given its id or its name in the game"""
    text = str(value).strip().lower()
    for uid, unit in units.items():
        if text in (str(uid), str(unit["name"]).strip().lower()):
            return str(uid)
    raise ValueError("{} {!r} is not a unit of the city. Units: {}".format(
        name, value, ", ".join("{} = {}".format(uid, unit["name"]) for uid, unit in units.items())))


def check_plan(plan, units, total_ships):
    """Checks an attack plan against the units of the city and the ships of the account
    Parameters
    ----------
    plan : list[dict]
        rounds like the menu builds them: {"round", "units", "ships"}, and optionally one
        last {"loot": true, "units"} that collects the resources once the wall is destroyed
    units : dict
        the city's units, as returned by get_units
    total_ships : int

    Returns
    -------
    plan : list[dict]
        sorted by round, the loot round last, units by id
    """
    if not isinstance(plan, (list, tuple)) or not plan:
        raise ValueError('plan must be a list of rounds like [{{"round": 1, "units": {{"303": 50}}, "ships": 0}}], got {!r}'.format(plan))
    rounds = []
    loot_round = None
    sent = {}
    for i, attack_round in enumerate(plan):
        name = "plan[{}]".format(i)
        if not isinstance(attack_round, dict):
            raise ValueError("{} must be an object, got {!r}".format(name, attack_round))
        if loot_round is not None:
            raise ValueError("the loot round must be the last one of the plan")
        amounts = {}
        round_units = attack_round.get("units")
        if not isinstance(round_units, dict):
            raise ValueError('{}.units must be an object like {{"303": 50}}, got {!r}'.format(name, round_units))
        for unit, amount in round_units.items():
            uid = unit_id(units, unit, name + ".units")
            amounts[uid] = amounts.get(uid, 0) + asInt(amount, "{}.units.{}".format(name, unit), minimum=0)
        amounts = {uid: amount for uid, amount in amounts.items() if amount > 0}
        if not amounts:
            raise ValueError("{} sends no units".format(name))
        for uid, amount in amounts.items():
            sent[uid] = sent.get(uid, 0) + amount
        if asBool(attack_round.get("loot", False), name + ".loot"):
            loot_round = {"units": amounts, "loot": True}
            continue
        rounds.append({
            "round": asInt(attack_round.get("round"), name + ".round", minimum=1),
            "units": amounts,
            "ships": asInt(attack_round.get("ships", 0), name + ".ships", minimum=0),
            "loot": False,
        })
    if not rounds:
        raise ValueError("the plan needs a first round of attack before the loot round")
    rounds.sort(key=lambda r: r["round"])
    if rounds[0]["round"] != 1 or any(r["round"] == 1 for r in rounds[1:]):
        raise ValueError("the plan needs exactly one round 1; the other rounds go in battle round 2 or later")
    ships = sum(r["ships"] for r in rounds)
    if ships > total_ships:
        raise ValueError("the plan sends {} ships and the account has {}".format(ships, total_ships))
    for uid, amount in sent.items():
        if amount > units[uid]["amount"]:
            raise ValueError("the city has {} {} ({}), the plan sends {}".format(
                units[uid]["amount"], units[uid]["name"], uid, amount))
    if loot_round is not None:
        loot_round["round"] = len(rounds) + 1
        rounds.append(loot_round)
    return rounds


def ids_from_saved(island_id, city_id, island, city):
    """An older menu saved the whole island and city"""
    if isinstance(island, dict):
        island_id = island.get("id")
    if isinstance(city, dict):
        city_id = city.get("id")
    return island_id, city_id


async def prepare_attackBarbarians(session, island_id=None, city_id=None, plan=None, island=None, city=None,
                                   babarians_info=None, ship_capacity=None):
    """Checks the config of an attackBarbarians task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    island_id : int or str
        the island of the barbarians, by id or "X:Y"
    city_id : int or str
        one of your cities, the troops leave from it
    plan : list[dict]
        the rounds, see check_plan
    island, city, babarians_info, ship_capacity :
        saved by older menus

    Returns
    -------
    config : dict
    """
    island_id, city_id = ids_from_saved(island_id, city_id, island, city)
    for key, value in (("island_id", island_id), ("city_id", city_id), ("plan", plan)):
        if value is None:
            raise ValueError("{} is needed".format(key))
    city_id = await requireOwnCity(session, city_id, "city_id")
    found = await get_island(session, island_id, "island_id")
    if not isinstance(found.get("barbarians"), dict):
        raise ValueError("island {}:{} has no barbarian village".format(found["x"], found["y"]))
    units = await get_units(session, await getCityById(session, city_id))
    return {
        "island_id": str(found["id"]),
        "city_id": city_id,
        "plan": check_plan(plan, units, await getTotalShips(session)),
    }


@task("attackBarbarians", prepare=prepare_attackBarbarians)
async def do_it(session, island_id=None, city_id=None, plan=None, island=None, city=None, babarians_info=None,
                ship_capacity=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    island_id : str
    city_id : str
    plan : list[dict]
    island, city, babarians_info, ship_capacity :
        saved by older menus; the task reads them from the game
    """
    island_id, city_id = ids_from_saved(island_id, city_id, island, city)
    island = getIsland(await session.get(island_url + str(island_id)))
    city = await getCityById(session, city_id)
    ship_capacity, _ = await getShipCapacity(session)
    info = "\nI attack the barbarians in [{}:{}]\n".format(island["x"], island["y"])
    setInfoSignal(session, info)

    units_data = {}

    battle_start = None

    for attack_round in plan:

        # this round is supposed to get the resources
        if attack_round["loot"]:
            break

        attack_data = {
            "action": "transportOperations",
            "function": "attackBarbarianVillage",
            "actionRequest": actionRequest,
            "islandId": island["id"],
            "destinationCityId": 0,
            "cargo_army_304_upkeep": 3,
            "cargo_army_304": 0,
            "cargo_army_315_upkeep": 1,
            "cargo_army_315": 0,
            "cargo_army_302_upkeep": 4,
            "cargo_army_302": 0,
            "cargo_army_303_upkeep": 3,
            "cargo_army_303": 0,
            "cargo_army_312_upkeep": 15,
            "cargo_army_312": 0,
            "cargo_army_309_upkeep": 45,
            "cargo_army_309": 0,
            "cargo_army_307_upkeep": 15,
            "cargo_army_307": 0,
            "cargo_army_306_upkeep": 25,
            "cargo_army_306": 0,
            "cargo_army_305_upkeep": 30,
            "cargo_army_305": 0,
            "cargo_army_311_upkeep": 20,
            "cargo_army_311": 0,
            "cargo_army_310_upkeep": 10,
            "cargo_army_310": 0,
            "transporter": 0,
            "barbarianVillage": 1,
            "backgroundView": "island",
            "currentIslandId": island["id"],
            "templateView": "plunder",
            "ajax": 1,
        }

        attack_data, ships_needed, travel_time = await load_troops(
            session, city, island, attack_round, units_data, attack_data, ship_capacity
        )

        session.setStatus("Barbarians [{}:{}]: waiting to send round {}".format(island["x"], island["y"], attack_round["round"]))
        try:
            await wait_for_round(
                session, city, island, travel_time, battle_start, attack_round["round"]
            )
        except AssertionError:
            # battle ended before expected
            break

        ships_available = await waitForArrival(session)
        while ships_available < ships_needed:
            ships_available = await waitForArrival(session)
        ships_available -= ships_needed

        # if the number of available troops changed, the POST request might not work as intended

        babarians_info = await get_barbarians_lv(session, island, ship_capacity)
        attack_data["transporter"] = min(
            babarians_info["ships"], attack_round["ships"], ships_available
        )

        # send new round
        await session.post(params=attack_data)
        session.setStatus("Barbarians [{}:{}]: round {} sent, waiting for the battle".format(
            island["x"], island["y"], attack_round["round"]))

        if attack_round["round"] == 1:
            battle_start = time.time() + travel_time

    await wait_until_attack_is_over(session, city, island)

    last_round = plan[-1]
    if last_round["loot"]:
        session.setStatus("Collecting the resources of the barbarians [{}:{}]".format(island["x"], island["y"]))
        await loot(session, island, city, units_data, last_round, ship_capacity)
    session.setStatus("Attack on the barbarians [{}:{}] finished @{}".format(island["x"], island["y"], getDateTime()))


@configurator
async def attackBarbarians(session, event, stdin_fd, predetermined_input):
    islands = await _load_islands(session)
    if not islands:
        await tui_message("Attack Barbarians", "No barbarian islands found.", level="warning")
        return None

    all_ids, all_cities = await getIdsOfCities(session)
    if not all_ids:
        await tui_message("Attack Barbarians", "No cities found.", level="warning")
        return None

    island_by_id = {str(isl["id"]): isl for isl in islands}
    island_choices = _format_island_choices(islands)
    city_opts = format_city_choices(all_ids, all_cities)

    def _stage1_info(vals):
        isl = island_by_id.get(str(vals.get("island") or ""))
        cid = str(vals.get("city") or "")
        cname = decodeUnicodeEscape(str((all_cities.get(cid) or {}).get("name", cid)))
        if not isl:
            return f"Origin: {cname}"
        barb = isl.get("barbarians") or {}
        warn = " (DESTROYED)" if barb.get("destroyed") == 1 else ""
        return (
            f"Target: [{isl.get('x', '?')}:{isl.get('y', '?')}] "
            f"{decodeUnicodeEscape(str(isl.get('name', '')))} — "
            f"Barbarians Lv.{barb.get('level', '?')}{warn} | Origin: {cname}"
        )

    stage1 = await tui_form(
        "Attack Barbarians",
        [
            Field(
                "island",
                "Target island",
                kind="select",
                default=island_choices[0][0],
                choices=island_choices,
                help_text="Island with the barbarian village to attack",
            ),
            Field(
                "city",
                "Origin city",
                kind="select",
                default=city_opts[0][0],
                choices=city_opts,
                help_text="City from which your troops will launch",
            ),
        ],
        subtitle="Select target barbarian island and origin city",
        info_fn=_stage1_info,
        submit_label="Load Village & Troops",
    )
    if stage1 is None:
        return None

    island = island_by_id[str(stage1["island"])]
    selected_city_id = str(stage1["city"])

    ship_capacity, _freighter_capacity = await getShipCapacity(session)
    babarians_info = await get_barbarians_lv(session, island, ship_capacity)
    city = getCity(await session.get(city_url + selected_city_id))

    total_units = await get_units(session, city)
    plan = await plan_attack(
        session, city, babarians_info, island=island, total_units=total_units
    )
    if not plan:
        return None

    header_breadcrumb = _build_attack_breadcrumb(
        island, city, babarians_info, compact=True
    )
    summary_lines = [
        "Target: [{}:{}] {} (Lv.{})".format(
            island["x"],
            island["y"],
            decodeUnicodeEscape(str(island.get("name", ""))),
            babarians_info.get("level", "?"),
        ),
        "Origin: {}".format(decodeUnicodeEscape(str(city.get("name", city["id"])))),
        "Rounds planned ({}):".format(len(plan)),
        _format_plan_summary(plan, total_units),
    ]
    barb_text = _format_barbarians_info(babarians_info)
    if barb_text:
        summary_lines.append("")
        summary_lines.append(barb_text)
    summary_lines.append("\nLaunch this barbarian attack?")

    confirmed = await tui_confirm(
        "Attack Barbarians — Confirm",
        "\n".join(summary_lines),
        info=header_breadcrumb,
        default=True,
    )
    if not confirmed:
        return None

    await tui_message(
        "Attack Barbarians",
        "The barbarians in [{}:{}] will be attacked.".format(
            island["x"], island["y"]
        ),
        level="success",
    )

    # the task reads the island, the city and the barbarians again: the config keeps ids
    return {
        "session": session,
        "island_id": str(island["id"]),
        "city_id": str(city["id"]),
        "plan": plan,
    }

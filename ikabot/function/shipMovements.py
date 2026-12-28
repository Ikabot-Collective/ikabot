#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import math
from decimal import Decimal

from ikabot.config import actionRequest, materials_names, materials_names_tec
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import bcolors
from ikabot.helpers.naval import getAvailableShips, getTotalShips
from ikabot.helpers.pedirInfo import getShipCapacity
from ikabot.helpers.tui import tui_message, tui_view
from ikabot.helpers.varios import (
    addThousandSeparator,
    daysHoursMinutes,
    getCurrentCityId,
)


def isHostile(movement):
    """
    Parameters
    ----------
    movement : dict

    Returns
    -------
    is hostile : bool
    """
    if movement["army"]["amount"]:
        return True
    for mov in movement["fleet"]["ships"]:
        if mov["cssClass"] != "ship_transport":
            return True
    return False


@configurator
async def shipMovements(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    try:
        available_ships = await getAvailableShips(session)
        total_ships = await getTotalShips(session)
        ships_summary = "Ships {:d}/{:d}".format(available_ships, total_ships)

        cityId = await getCurrentCityId(session)
        url = "view=militaryAdvisor&oldView=city&oldBackgroundView=city&backgroundView=city&currentCityId={}&actionRequest={}&ajax=1".format(
            cityId, actionRequest
        )
        resp = await session.post(url)
        resp = json.loads(resp, strict=False)
        movements = resp[1][1][2]["viewScriptParams"]["militaryAndFleetMovements"]
        time_now = int(resp[0][1]["time"])

        if len(movements) == 0:
            await tui_message(
                "Ship Movements",
                "{}\n\nThere are no movements.".format(ships_summary),
                level="info",
            )
            event.set()
            return None

        lines = [ships_summary, ""]
        ship_capacity = None

        for movement in movements:
            color = ""
            if movement["isHostile"]:
                color = bcolors.RED + bcolors.BOLD
            elif movement["isOwnArmyOrFleet"]:
                color = bcolors.BLUE + bcolors.BOLD
            elif movement["isSameAlliance"]:
                color = bcolors.GREEN + bcolors.BOLD

            origin = "{} ({})".format(
                movement["origin"]["name"], movement["origin"]["avatarName"]
            )
            destination = "{} ({})".format(
                movement["target"]["name"], movement["target"]["avatarName"]
            )
            arrow = "<-" if movement["event"]["isFleetReturning"] else "->"
            time_left = int(movement["eventTime"]) - time_now
            lines.append(
                "{}{} {} {}: {} ({}){}".format(
                    color,
                    origin,
                    arrow,
                    destination,
                    movement["event"]["missionText"],
                    daysHoursMinutes(time_left),
                    bcolors.ENDC,
                )
            )

            if movement["isHostile"]:
                troops = movement["army"]["amount"]
                fleets = movement["fleet"]["amount"]
                lines.append(
                    "  Troops: {}\n  Fleets: {}".format(
                        addThousandSeparator(troops), addThousandSeparator(fleets)
                    )
                )
            elif isHostile(movement):
                troops = movement["army"]["amount"]
                ships = 0
                fleets = 0
                for mov in movement["fleet"]["ships"]:
                    if mov["cssClass"] == "ship_transport":
                        ships += int(mov["amount"])
                    else:
                        fleets += int(mov["amount"])
                lines.append(
                    "  Troops: {}\n  Fleets: {}\n  Ships: {}".format(
                        addThousandSeparator(troops),
                        addThousandSeparator(fleets),
                        addThousandSeparator(ships),
                    )
                )
            else:
                assert len(materials_names) == 5
                total_load = 0
                for resource in movement["resources"]:
                    amount = resource["amount"]
                    tradegood = resource["cssClass"].split()[1]
                    # gold won't be translated
                    if tradegood != "gold":
                        index = materials_names_tec.index(tradegood)
                        tradegood = materials_names[index]
                    total_load += int(
                        amount.replace(",", "")
                        .replace(".", "")
                        .replace(" ", "")
                        .replace("\xa0", "")
                    )
                    lines.append("  {} of {}".format(amount, tradegood))
                if ship_capacity is None:
                    ship_capacity, _freighter_capacity = await getShipCapacity(session)
                ships = int(math.ceil((Decimal(total_load) / Decimal(ship_capacity))))
                lines.append("  {:d} Ships".format(ships))
            lines.append("")

        await tui_view(
            "Ship Movements",
            "\n".join(lines).rstrip(),
            subtitle="{} | {} movement(s)".format(ships_summary, len(movements)),
        )
        event.set()
        return None
    except KeyboardInterrupt:
        event.set()
        return None

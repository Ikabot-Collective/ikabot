#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import re
import time
import datetime
import traceback
from decimal import *
import json

from ikabot.config import *
from ikabot.helpers.botComm import checkTelegramData, discordDataIsValidAsync, sendToBot
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import getIdsOfCities
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.resources import getWineConsumptionPerHour, getAvailableResources, getProductionPerHour
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asBool, asInt, requireNotificationsAsync
from ikabot.helpers.tui import Field, tui_form, tui_message
from ikabot.helpers.varios import daysHoursMinutes
from ikabot.helpers.planRoutes import executeRoutes

getcontext().prec = 30

async def getMovementsFromHtml(session):
    """
    Extract fleet movements using the same approach as See movements.
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    Returns
    -------
    list
        A list of movements.
    """
    html = await session.get()
    cityId = re.search(r"currentCityId:\s*(\d+),", html).group(1)
    url = "view=militaryAdvisor&oldView=city&oldBackgroundView=city&backgroundView=city&currentCityId={}&actionRequest={}&ajax=1".format(
        cityId, actionRequest
    )
    resp = await session.post(url)
    resp = json.loads(resp, strict=False)
    movements = resp[1][1][2]["viewScriptParams"]["militaryAndFleetMovements"]
    return movements

async def isWineTransportInProgress(session, destinationCityId):
    """
    Check if there is an ongoing wine transport to the specified city.
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    destinationCityId : str
    Returns
    -------
    str or None
    """
    movements = await getMovementsFromHtml(session)
    for movement in movements:
        target = movement.get("target", {})
        resources = movement.get("resources", [])

        # Convert both IDs to the same type for comparison
        target_city_id = str(target.get("cityId"))
        destination_city_id_str = str(destinationCityId)

        # Check if the target city matches and the transport includes wine
        if target_city_id == destination_city_id_str:
            wine_resource = next((res for res in resources if res["cssClass"] == "resource_icon wine"), None)
            if wine_resource:
                origin = movement.get("origin", {}).get("name", "Unknown")
                amount = wine_resource.get("amount", "Unknown")
                destination_name = movement.get("target", {}).get("name", "Unknown")
                return f"Active wine transport: {amount} wine from {origin} to {destination_name}."

    return None

CHECK_MINUTES = 60


def check_status():
    """Returns the status shown in the process list after a check
    Returns
    -------
    status : str
    """
    return "Every {} min, last check {}".format(CHECK_MINUTES, time.strftime("%H:%M"))


async def prepare_alertLowWine(session, hours, auto_transfer=False, transfer_amount=0):
    """Checks the config of an alertLowWine task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    hours : int
    auto_transfer : bool
    transfer_amount : int

    Returns
    -------
    config : dict
    """
    await requireNotificationsAsync(session)
    auto_transfer = asBool(auto_transfer, "auto_transfer")
    return {
        "hours": asInt(hours, "hours", minimum=1),
        "auto_transfer": auto_transfer,
        "transfer_amount": asInt(transfer_amount, "transfer_amount", minimum=1) if auto_transfer else 0,
    }


@task("alertLowWine", prepare=prepare_alertLowWine)
async def do_it(session, hours, auto_transfer=False, transfer_amount=0):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    hours : int
    auto_transfer : bool
    transfer_amount : int
    """
    info = "\nI alert if the wine runs out in less than {:d} hours\n".format(hours)
    setInfoSignal(session, info)
    was_alerted = {}
    message_log = []
    routes = []  # Store all routes for batch execution
    last_reset_time = datetime.datetime.now()
    
    while True:
        current_time = datetime.datetime.now()
        time_elapsed = (current_time - last_reset_time).total_seconds()
        if time_elapsed >= 12 * 60 * 60:  # 12 h to reset the alerted list
            was_alerted.clear()  # Reset all alerts
            last_reset_time = current_time  # Update the last time reseted the list
            
        ids, cities = await getIdsOfCities(session)

        for cityId in cities:
            if cityId not in was_alerted:
                was_alerted[cityId] = False

        for cityId in cities:
            html = await session.get(city_url + cityId)
            city = getCity(html)

            if "tavern" not in [building["building"] for building in city["position"]]:
                continue

            consumption_per_hour = getWineConsumptionPerHour(html)

            # Determine Wine Press reduction
            wine_press_level = 0
            for building in city["position"]:
                if building.get("building") == "vineyard":
                    wine_press_level = building.get("level", 0)
                    break

            # Apply reduction to wine consumption
            reduction_factor = Decimal(1 - (wine_press_level / 100))
            consumption_per_hour *= reduction_factor

            wine_available = Decimal(city["availableResources"][1])

            consumption_net = Decimal(consumption_per_hour)

            if consumption_net == 0:
                was_alerted[cityId] = False
                continue

            consumption_per_seg = consumption_net / Decimal(3600)
            seconds_left = wine_available / consumption_per_seg

            if seconds_left < hours * 60 * 60:
                if was_alerted[cityId] is False:
                    time_left = daysHoursMinutes(seconds_left)
                    message_log.append(f"In {city['name']} you have: {city['availableResources'][1]:,.0f} wine. Consumption: {consumption_per_hour:.2f} per hour.\nThe wine will run out in {time_left}")

                    if auto_transfer:
                        transport_status = await isWineTransportInProgress(session, cityId)
                        if transport_status:
                            message_log.append(transport_status)
                            message_log.append(f"A wine transport is already in progress to {city['name']}. No additional transport initiated.")
                            was_alerted[cityId] = True
                            continue

                        donor_city_id = None
                        donor_city = None

                        # Find the donor city among wine-producing cities with the most wine available
                        max_wine_available = 0
                        for donor_id, donor in cities.items():
                            wood_prod, luxury_prod, tradegood = await getProductionPerHour(session, donor_id)
                                
                            if tradegood != 1:  # Skip if not wine-producing
                                continue

                            donor_html = await session.get(city_url + donor_id)
                            donor_info = getCity(donor_html)

                            if donor_id == cityId:
                                continue

                            # Check if the city has enough wine to send
                            wine_available = donor_info.get("availableResources", [0, 0, 0, 0, 0])[1]
                            if wine_available >= transfer_amount and wine_available > max_wine_available:
                                donor_city_id = donor_id
                                donor_city = donor
                                max_wine_available = wine_available

                        if donor_city_id:
                            routes.append((
                                donor_city,  # Origin
                                city,  # Destination
                                city["islandId"],  # Island ID
                                0,  # Wood
                                transfer_amount,  # Wine
                                0,  # Marble
                                0,  # Crystal
                                0,  # Sulfur
                            ))
                            
                            message_log.append(f"Will transfer {transfer_amount:,d} from {donor_city['name']}.")

                        else:
                            message_log.append(f"No city has sufficient wine to transfer to {city['name']}.")

                    was_alerted[cityId] = True
            else:
                was_alerted[cityId] = False

        session.setStatus(check_status())

        if message_log:

            await sendToBot(session, "\n".join(message_log))
            message_log.clear()

        if routes:
            await executeRoutes(session, routes, useFreighters=False)
            routes.clear()
        await asyncio.sleep(CHECK_MINUTES * 60)


@configurator
async def alertLowWine(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : list
    """
    if not await discordDataIsValidAsync(session) and await checkTelegramData(session) is False:
        return None

    form = await tui_form(
        "Alert Low Wine",
        [
            Field(
                "hours",
                "Alert threshold (hours)",
                kind="int",
                required=True,
                min_val=1,
                help_text="Alert when wine in any city will run out in fewer than this many hours",
            ),
            Field(
                "auto_transfer",
                "Auto-transfer wine if low",
                kind="bool",
                default=False,
                help_text="Automatically send wine from a wine-producing city when needed",
            ),
            Field(
                "amount",
                "Wine amount to transfer",
                kind="int",
                required=True,
                min_val=1,
                indent=2,
                visible_when=lambda v: v["auto_transfer"],
                help_text="Amount of wine to send automatically",
            ),
        ],
        subtitle="Configure low-wine alert threshold and optional automatic wine transfer.",
        submit_label="Start Alert",
    )
    if form is None:
        return None

    hours = form["hours"]
    auto_transfer = bool(form["auto_transfer"])
    transfer_amount = form["amount"] if auto_transfer else 0

    if auto_transfer:
        summary = (
            "It will be alerted when the wine runs out in less than {:d} hours in any city,\n"
            "and {:,d} wine will be transferred if necessary."
        ).format(hours, transfer_amount)
    else:
        summary = (
            "It will be alerted when the wine runs out in less than {:d} hours in any city\n"
            "(automatic wine transfer disabled)."
        ).format(hours)

    await tui_message("Alert Low Wine", summary, level="success")
    return {
        "session": session,
        "hours": hours,
        "auto_transfer": auto_transfer,
        "transfer_amount": transfer_amount,
    }


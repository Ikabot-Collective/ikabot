#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import traceback
import datetime

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.planRoutes import executeRoutes, splitCargoBetweenFleets
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.resources import *
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asInt, requireOwnCity
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
)
from ikabot.helpers.varios import addThousandSeparator, getDateTime

SHIP_TYPE_TRADE_SHIPS = 1
SHIP_TYPE_FREIGHTERS = 2
SHIP_TYPE_BOTH = 3

SHIP_TYPE_NAMES = {
    SHIP_TYPE_TRADE_SHIPS: 'Trade ships',
    SHIP_TYPE_FREIGHTERS: 'Freighters',
    SHIP_TYPE_BOTH: 'Trade ships and freighters',
}

async def prepare_consolidateResources(session, limits, sourceCityIds, destinationCityId, intervalInHours=1, shipType=SHIP_TYPE_TRADE_SHIPS):
    """Checks the config of a consolidateResources task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    limits : list[int]
        amount of wood, wine, marble, crystal and sulfur to keep, -1 keeps everything
    sourceCityIds : list[int or str]
    destinationCityId : int or str
    intervalInHours : int
    shipType : int

    Returns
    -------
    config : dict
    """
    if not isinstance(limits, (list, tuple)) or len(limits) != len(materials_names):
        raise ValueError(
            "limits must be a list of {} amounts to keep ({}), -1 keeps everything, got {!r}".format(
                len(materials_names), ", ".join(materials_names), limits
            )
        )
    if not isinstance(sourceCityIds, (list, tuple)):
        raise ValueError("sourceCityIds must be a list of city ids, got {!r}".format(sourceCityIds))
    destination = await requireOwnCity(session, destinationCityId, "destinationCityId")
    sources = [await requireOwnCity(session, city_id, "sourceCityIds") for city_id in sourceCityIds]
    # the configurator also drops the destination from the sources
    sources = [city_id for city_id in dict.fromkeys(sources) if city_id != destination]
    if not sources:
        raise ValueError("sourceCityIds needs at least one city other than the destination")
    return {
        "limits": [asInt(limit, "limits", minimum=-1) for limit in limits],
        "sourceCityIds": sources,
        "destinationCityId": destination,
        "intervalInHours": asInt(intervalInHours, "intervalInHours", minimum=1),
        "shipType": asInt(shipType, "shipType", minimum=SHIP_TYPE_TRADE_SHIPS, maximum=SHIP_TYPE_BOTH),
    }


@task("consolidateResources", prepare=prepare_consolidateResources, prepare_in_menu=True)
async def do_it(session, limits, sourceCityIds, destinationCityId, intervalInHours=1, shipType=SHIP_TYPE_TRADE_SHIPS):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    limits : array
    sourceCityIds : list[str]
    destinationCityId : int
    intervalInHours : int
    shipType : int
        one of SHIP_TYPE_TRADE_SHIPS, SHIP_TYPE_FREIGHTERS or SHIP_TYPE_BOTH
    """
    source_city_names = [getCity(await session.get(city_url + str(city_id)))['name'] for city_id in sourceCityIds]
    source_city_names_str = ', '.join(source_city_names)
    destinationCityName = getCity(await session.get(city_url + str(destinationCityId)))['name']
    info = 'Consolidate resources from {} to {} every {:d} hours using {}'.format(source_city_names_str, destinationCityName, intervalInHours, SHIP_TYPE_NAMES[shipType].lower())
    setInfoSignal(session, info)

    firstRun = True
    nextRunTime = datetime.datetime.now()
    total_amount_sent = 0

    while True:
        currentTime = datetime.datetime.now()
        loop_amount_sent = 0
        if currentTime < nextRunTime and not firstRun:
            await asyncio.sleep(60)
            continue
            
        # Loop through each source city ID in the provided list
        for sourceCityId in sourceCityIds:
            try:
                sourceCity = getCity(await session.get(city_url + str(sourceCityId)))
                destinationCity = getCity(await session.get(city_url + str(destinationCityId)))
            except Exception as e:
                print(f"Failed to get data for source city ID {sourceCityId}: {e}")
                continue # Skip to the next city if one fails

            toSend = [0] * len(materials_names)
            totalToSend = 0

            session.setStatus(
                f"{sourceCity['name']} -> {destinationCity['name']}| Processing..."
            )

            for i, resource in enumerate(materials_names):
                limit = limits[i]
                
                sourceAmount = sourceCity['availableResources'][i]
                destinationSpace = destinationCity['freeSpaceForResources'][i]

                if limit == -1 or limit < 0:  # Handle any negative number as "keep all"
                    toSend[i] = 0
                else:
                    excess = max(0, sourceAmount - limit)
                    sendable = min(excess, destinationSpace)
                    toSend[i] = sendable
                    totalToSend += sendable

            if totalToSend != 0:
                if shipType == SHIP_TYPE_BOTH:
                    tradeShipCargo, freighterCargo = await splitCargoBetweenFleets(session, toSend)
                elif shipType == SHIP_TYPE_FREIGHTERS:
                    tradeShipCargo, freighterCargo = [0] * len(toSend), toSend
                else:
                    tradeShipCargo, freighterCargo = toSend, [0] * len(toSend)

                for cargo, useFreighters in ((tradeShipCargo, False), (freighterCargo, True)):
                    if sum(cargo) == 0:
                        continue
                    route = (
                        sourceCity,
                        destinationCity,
                        destinationCity["islandId"],
                        *cargo,
                    )
                    await executeRoutes(session, [route], useFreighters=useFreighters)

                loop_amount_sent += totalToSend
                total_amount_sent += totalToSend

        nextRunTime = datetime.datetime.now() + datetime.timedelta(hours=intervalInHours)
        
        # Get the name of each source city by its ID for the final status message
        source_city_names = [getCity(await session.get(city_url + str(city_id)))['name'] for city_id in sourceCityIds]
        source_city_names_str = ', '.join(source_city_names)
        # Get the destination city's name for the status message
        destinationCityName = getCity(await session.get(city_url + str(destinationCityId)))['name']

        session.setStatus(
            f"Sent {addThousandSeparator(loop_amount_sent)} resources from {source_city_names_str} -> {destinationCityName} | Total sent: {addThousandSeparator(total_amount_sent)} | Next shipment at {getDateTime(nextRunTime.timestamp())}"
        )

        firstRun = False

        await asyncio.sleep(60 * 60)
@configurator
async def consolidateResources(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    try:
        citiesIds, all_cities = await getIdsOfCities(session)
        if len(citiesIds) == 0:
            return None

        if len(citiesIds) == 1:
            await tui_message(
                "Consolidate Resources",
                "You need at least two cities to consolidate resources.",
                level="warning",
            )
            return None

        city_opts = format_city_choices(citiesIds, all_cities)
        all_city_ids = [cid for cid, _lbl in city_opts]
        resource_keys = ("wood", "wine", "marble", "crystal", "sulfur")

        def _form_info(vals):
            dest_id = str(vals.get("destination", ""))
            dest_name = all_cities.get(dest_id, {}).get("name", dest_id)
            origins = [
                str(cid)
                for cid in (vals.get("origins") or [])
                if str(cid) != dest_id
            ]
            ship_name = SHIP_TYPE_NAMES.get(
                vals.get("ship_type", SHIP_TYPE_TRADE_SHIPS), ""
            )
            return "From: {} city(ies) -> To: {} | Ships: {}".format(
                len(origins), dest_name, ship_name
            )

        form_fields = [
            Field(
                key="destination",
                label="Destination city",
                kind="select",
                default=city_opts[0][0],
                required=True,
                choices=city_opts,
                section="Route",
            ),
            Field(
                key="origins",
                label="Origin cities",
                kind="multi_select",
                default=all_city_ids,
                choices_fn=lambda v: [
                    (cid, lbl)
                    for cid, lbl in city_opts
                    if cid != v.get("destination")
                ],
                require_one=True,
                help_text="Select source cities that will send excess resources to the destination",
            ),
        ]
        for i in range(len(materials_names)):
            form_fields.append(
                Field(
                    key=resource_keys[i],
                    label="Keep {}".format(materials_names[i]),
                    kind="int",
                    default="",
                    min_val=-1,
                    allow_empty=True,
                    section="Keep Limits" if i == 0 else None,
                    help_text="Blank or -1 = keep all (ignore); 0 = send all",
                )
            )
        form_fields.extend([
            Field(
                key="interval",
                label="Interval (hours)",
                kind="int",
                default=1,
                min_val=1,
                required=True,
                section="Schedule",
                help_text="Run every N hours (min 1)",
            ),
            Field(
                key="ship_type",
                label="Ship type",
                kind="select",
                default=SHIP_TYPE_TRADE_SHIPS,
                required=True,
                choices=[
                    (SHIP_TYPE_TRADE_SHIPS, SHIP_TYPE_NAMES[SHIP_TYPE_TRADE_SHIPS]),
                    (SHIP_TYPE_FREIGHTERS, SHIP_TYPE_NAMES[SHIP_TYPE_FREIGHTERS]),
                    (SHIP_TYPE_BOTH, SHIP_TYPE_NAMES[SHIP_TYPE_BOTH]),
                ],
            ),
        ])

        while True:
            form_vals = await tui_form(
                "Consolidate Resources",
                form_fields,
                subtitle="Configure destination, origins, keep limits, and schedule",
                info_fn=_form_info,
                submit_label="Review Plan",
            )
            if form_vals is None:
                return None

            destination_id_str = str(form_vals["destination"])
            selected_sources = [
                str(cid)
                for cid in (form_vals.get("origins") or [])
                if str(cid) != destination_id_str
            ]
            if not selected_sources:
                await tui_message(
                    "Consolidate Resources",
                    "No source cities selected (other than the destination).",
                    level="warning",
                )
                return None

            limits = [
                -1 if form_vals[k] is None else int(form_vals[k])
                for k in resource_keys
            ]
            if all(x < 0 for x in limits):
                await tui_message(
                    "Consolidate Resources",
                    "Configure at least one resource limit (0 to send all, or a positive keep limit).",
                    level="warning",
                )
                continue

            intervalInHours = int(form_vals["interval"])
            shipType = int(form_vals["ship_type"])

            summary_lines = [
                "The process will transfer everything above these limits:",
                "",
            ]
            for i, resource in enumerate(materials_names):
                if limits[i] < 0:
                    summary_lines.append("  - Keep all {} (ignored)".format(resource))
                elif limits[i] == 0:
                    summary_lines.append("  - Send all {}".format(resource))
                else:
                    summary_lines.append(
                        "  - Keep up to {} {} and send excess".format(
                            addThousandSeparator(limits[i]), resource
                        )
                    )

            destination_name = all_cities.get(destination_id_str, {}).get(
                "name", destination_id_str
            )
            source_city_names_str = ", ".join(
                all_cities.get(cid, {}).get("name", cid) for cid in selected_sources
            )
            summary_lines.extend([
                "",
                "From:     {}".format(source_city_names_str),
                "To:       {}".format(destination_name),
                "Interval: Every {} hour(s)".format(intervalInHours),
                "Ships:    {}".format(SHIP_TYPE_NAMES[shipType]),
            ])

            proceed = await tui_confirm(
                "Confirm Resource Consolidation",
                "\n".join(summary_lines),
                default=True,
                yes_label="Start Consolidation",
                no_label="Cancel",
            )
            if not proceed:
                return None
            break
    except KeyboardInterrupt:
        return None

    return {
        "session": session,
        "limits": limits,
        "sourceCityIds": selected_sources,
        "destinationCityId": destination_id_str,
        "intervalInHours": intervalInHours,
        "shipType": shipType,
    }


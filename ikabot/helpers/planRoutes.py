#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import inspect
import json
import math
import random
import re
from collections import deque
from decimal import *

from ikabot.config import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.naval import *
from ikabot.helpers.varios import wait
from ikabot.helpers.pedirInfo import getShipCapacity


async def sendGoods(session, originCityId, destinationCityId, islandId, ships, send, useFreighters=False):
    """This function will execute one route
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    originCityId : int
        integer representing the ID of the origin city
    destinationCityId : int
        integer representing the ID of the destination city
    islandId : int
        integer representing the ID of the destination city's island
    ships : int
        integer representing the amount of ships needed to execute the route
    send : list
        array of resources to send
    """
    # this can fail if a random request is made in between this two posts
    while True:
        html = await session.get()
        current_city = getCity(html)  # the city the bot is right now
        city = getCity(await session.get(city_url + str(originCityId)))  # the origin city
        currId = current_city["id"]

        # Change from the city the bot is sitting right now to the city we want to load resources from
        data = {
            "action": "header",
            "function": "changeCurrentCity",
            "actionRequest": actionRequest,
            "oldView": "city",
            "cityId": originCityId,
            "backgroundView": "city",
            "currentCityId": currId,
            "ajax": "1",
        }

        await session.post(params=data)

        # Request to send the resources from the origin to the target
        data = {
            "action": "transportOperations",
            "function": "loadTransportersWithFreight",
            "destinationCityId": destinationCityId,
            "islandId": islandId,
            "oldView": "",
            "position": "",
            "avatar2Name": "",
            "city2Name": "",
            "type": "",
            "activeTab": "",
            "transportDisplayPrice": "0",
            "premiumTransporter": "0",
            "capacity": "5",
            "max_capacity": "5",
            "jetPropulsion": "0",
            "backgroundView": "city",
            "currentCityId": originCityId,
            "templateView": "transport",
            "currentTab": "tabSendTransporter",
            "actionRequest": actionRequest,
            "ajax": "1",
        }
        
        if useFreighters is False:
            shiptype = "transporters"
            data[shiptype] = ships
        else:
            shiptype = "usedFreightersShips"
            data[shiptype] = ships
            data["transporters"] = "0"
        # add amounts of resources to send
        for i in range(len(send)):
            if city["availableResources"][i] > 0:
                key = "cargo_resource" if i == 0 else "cargo_tradegood{:d}".format(i)
                data[key] = send[i]

        resp = await session.post(params=data)
        resp = json.loads(resp, strict=False)
        if resp[3][1][0]["type"] == 10:
            break
        elif resp[3][1][0]["type"] == 11:
            await wait(await getMinimumWaitingTime(session))
        await asyncio.sleep(5)


async def executeRoutes(session, routes, useFreighters=False):
    """This function will execute all the routes passed to it, regardless if there are enough ships available to do so
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    routes : list
        a list of tuples, each of which represent a route. A route is defined like so : (originCity,destinationCity,islandId,wood,wine,marble,crystal,sulfur). originCity and destintionCity should be passed as City objects
    """
    ship_capacity, freighter_capacity = await getShipCapacity(session)
    pending = deque()
    for (origin, destination, island, *toSend) in routes:
        clamped = [max(0, amount) for amount in toSend]
        if sum(clamped) > 0:
            pending.append((origin, destination, island, clamped))
    # how many routes in a row could not send anything
    blocked = 0
    while pending:
        (origin_city, destination_city, island_id, toSend) = pending[0]
        if sum(toSend) <= 0:
            pending.popleft()
            continue
        destination_city_id = destination_city["id"]

        status_res = session.setStatus(
            f' Sending {toSend[0]}W, {toSend[1]}V, {toSend[2]}M, {toSend[3]}C, {toSend[4]}S | {origin_city["name"]} ---> {destination_city["name"]} '
        )
        if inspect.isawaitable(status_res):
            await status_res
        ships_available = await waitForArrival(session, useFreighters)
        if useFreighters is False:
            storageCapacityInShips = ships_available * ship_capacity
        else:
            storageCapacityInShips = ships_available * freighter_capacity

        html = await session.get(city_url + str(origin_city["id"]))
        origin_city = getCity(html)
        html = await session.get(city_url + str(destination_city_id))
        fetched_destination = getCity(html)
        foreign = str(fetched_destination["id"]) != str(destination_city_id)
        if foreign is False:
            destination_city = fetched_destination
            storageCapacityInCity = destination_city["freeSpaceForResources"]
        pending[0] = (origin_city, destination_city, island_id, toSend)

        send = []
        for i in range(len(toSend)):
            if foreign is False:
                min_val = min(
                    origin_city["availableResources"][i],
                    toSend[i],
                    storageCapacityInShips,
                    storageCapacityInCity[i],
                )
            else:
                min_val = min(
                    origin_city["availableResources"][i],
                    toSend[i],
                    storageCapacityInShips,
                )
            min_val = max(0, min_val)
            send.append(min_val)
            storageCapacityInShips -= send[i]

        resources_to_send = sum(send)
        if resources_to_send == 0:
            # no space available: the other routes may carry other resources. When none can, wait an hour and
            # try again
            pending.rotate(-1)
            blocked += 1
            if blocked >= len(pending):
                await wait(60 * 60)
                blocked = 0
            continue
        blocked = 0
        for i in range(len(toSend)):
            toSend[i] -= send[i]

        if useFreighters is False:
            available_ships = int(
                math.ceil((Decimal(resources_to_send) / Decimal(ship_capacity)))
            )
        else:
            available_ships = int(
                math.ceil((Decimal(resources_to_send) / Decimal(freighter_capacity)))
            )
        await sendGoods(
            session,
            origin_city["id"],
            destination_city_id,
            island_id,
            available_ships,
            send,
            useFreighters,
        )
        await asyncio.sleep(random.randint(5, 15))


async def splitCargoBetweenFleets(session, toSend):
    """This function splits a cargo between trade ships and freighters. Trade ships are filled first because they are faster, and whatever doesn't fit in the currently available trade ships is assigned to the freighters. If only one of the two fleets has ships available, the whole cargo is assigned to it
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    toSend : list
        array of resources to send

    Returns
    -------
    (tradeShipCargo, freighterCargo) : tuple
        two arrays of resources, the first one to be sent with trade ships and the second one with freighters
    """
    tradeShipCargo = [0] * len(toSend)
    freighterCargo = [0] * len(toSend)

    if await getAvailableFreighters(session) == 0:
        return list(toSend), freighterCargo

    ship_capacity, _ = await getShipCapacity(session)
    tradeShipSpace = (await getAvailableShips(session)) * ship_capacity
    if tradeShipSpace == 0:
        return tradeShipCargo, list(toSend)

    for i in range(len(toSend)):
        tradeShipCargo[i] = min(toSend[i], tradeShipSpace)
        tradeShipSpace -= tradeShipCargo[i]
        freighterCargo[i] = toSend[i] - tradeShipCargo[i]

    return tradeShipCargo, freighterCargo


def get_random_wait_time():
    return random.randint(0, 20) * 3


async def getMinimumWaitingTime(session):
    """This function returns the time needed to wait for the closest fleet to arrive. If all ships are unavailable, this represents the minimum time needed to wait for any ships to become available. A random waiting time between 0 and 10 seconds is added to the waiting time to avoid race conditions between multiple concurrently running processes.
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    timeToWait : int
        the minimum waiting time for the closest fleet to arrive
    """
    html = await session.get()
    idCiudad = re.search(r"currentCityId:\s(\d+),", html).group(1)
    url = "view=militaryAdvisor&oldView=city&oldBackgroundView=city&backgroundView=city&currentCityId={}&actionRequest={}&ajax=1".format(
        idCiudad, actionRequest
    )
    posted = await session.post(url)
    postdata = json.loads(posted, strict=False)
    militaryMovements = postdata[1][1][2]["viewScriptParams"][
        "militaryAndFleetMovements"
    ]
    current_time = int(postdata[0][1]["time"])
    delivered_times = []
    for militaryMovement in [mv for mv in militaryMovements if mv["isOwnArmyOrFleet"]]:
        remaining_time = int(militaryMovement["eventTime"]) - current_time
        delivered_times.append(remaining_time)
    if delivered_times:
        return min(delivered_times) + get_random_wait_time()
    else:
        return 0


async def waitForArrival(session, useFreighters=False):
    """This function will return the number of available ships, and if there aren't any, it will wait for the closest fleet to arrive and then return the number of available ships
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    ships : int
        number of available ships
    """
    if useFreighters is False:
        available_ships = await getAvailableShips(session)
    else:
        available_ships = await getAvailableFreighters(session)
    while available_ships == 0:
        minimum_waiting_time_for_ship = await getMinimumWaitingTime(session)
        await wait(minimum_waiting_time_for_ship)
        if useFreighters is False:
            available_ships = await getAvailableShips(session)
        else:
            available_ships = await getAvailableFreighters(session)
    return available_ships

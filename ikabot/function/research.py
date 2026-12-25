#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import json
import re
import time
import traceback

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import chooseCity, getIdsOfCities
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asInt, findBuildingPosition, getCityById, requireOwnCity
from ikabot.helpers.tui import (
    tui_input,
    tui_message,
    tui_multi_select,
    tui_select,
)
from ikabot.helpers.varios import *



async def get_studies(session):
    html = await session.get()
    city = getCity(html)
    city_id = city["id"]
    url = "view=researchAdvisor&oldView=updateGlobalData&cityId={0}&backgroundView=city&currentCityId={0}&templateView=researchAdvisor&actionRequest={1}&ajax=1".format(
        city_id, actionRequest
    )
    resp = await session.post(url)
    resp = json.loads(resp, strict=False)
    return resp[2][1]


async def study(session, studies, num_study):
    html = await session.get()
    city = getCity(html)
    city_id = city["id"]
    research_type = studies["js_researchAdvisorChangeResearchType{}".format(num_study)][
        "ajaxrequest"
    ].split("=")[-1]
    url = "action=Advisor&function=doResearch&actionRequest={}&type={}&backgroundView=city&currentCityId={}&templateView=researchAdvisor&ajax=1".format(
        actionRequest, research_type, city_id
    )
    await session.post(url)


async def city_crystal(session, city_id):
    """Crystal of a city, read from the response that opens it, so another process switching
    the account's current city can not mix in another city's resources.

    Returns
    -------
    crystal : int or None
        None when the page came back showing another city
    """
    html = await session.get(city_url + str(city_id))
    shown = re.search(r"currentCityId:\s*(\d+)", html)
    city = getCity(html)
    if shown is None or shown.group(1) != str(city_id) or str(city["id"]) != str(city_id):
        return None
    return int(city["availableResources"][3])


async def experiment(session, experiments, automatic):
    while experiments["qty"] > 0:
        if automatic is True: experiments["qty"] = 999999
        # Validate if material is still there..oterwhise log it and send it via bot
        current_glass = await city_crystal(session, experiments["cityID"])
        if current_glass is None:
            await asyncio.sleep(60)  # another process switched the city: read it again
            continue

        if current_glass < 300000:
            if automatic is False:
                await sendToBot(
                    session,
                    f"Experiment process ended on {experiments['cityName']}, not enough crystal ({addThousandSeparator(current_glass)})",
                )
                break
            else:
                session.setStatus(
                    f"Experiment skipped in {experiments['cityName']}, not enough crystal ({addThousandSeparator(current_glass)}) @{getDateTime()}"
                )
                await asyncio.sleep(241 * 60)# Re-try after 4h1m
                continue

        while True:
            cooldown_url = f'view=academy&cityId={experiments["cityID"]}&position={experiments["pos"]}&backgroundView=city&currentCityId={experiments["cityID"]}&templateView=academy&actionRequest={actionRequest}&ajax=1'
            cooldown_html = await session.get(cooldown_url)
            if 'experimentCooldown' in cooldown_html: # Check if a cooldown is still in effect
                session.setStatus(
                    f"Cooldown is still in effect in {experiments['cityName']} @{getDateTime()}",
                )
                await asyncio.sleep(300) # Check again after 5 minutes
                continue
            else:
                break

        url = f'action=CityScreen&function=buyResearch&cityId={experiments["cityID"]}&position={experiments["pos"]}&backgroundView=city&currentCityId={experiments["cityID"]}&templateView=academy&actionRequest={actionRequest}&ajax=1'
        await session.post(url)

        experiments["qty"] = experiments["qty"] - 1
        if automatic is False:
            session.setStatus(
                f"Experiment done in {experiments['cityName']} @{getDateTime()}, left = {experiments['qty']} time (s)",
            )
        else:
            session.setStatus(
                f"Experiment done in {experiments['cityName']} @{getDateTime()}"
            )

        # Terminate it if no of experiments = 0
        if experiments["qty"] == 0:
            break

        # Every 4h, added 1m extra
        await asyncio.sleep(241 * 60)


async def find_academy_cities(session):
    cities_ids, cities_info = await getIdsOfCities(session)
    academy_cities = []
    for city_id in cities_ids:
        html = await session.get(city_url + str(city_id))
        city_data = getCity(html)
        for building in city_data.get("position", []):
            if building.get("building") == "academy":
                academy_cities.append({
                    "cityID": city_data["id"],
                    "cityName": city_data["name"],
                    "pos": building["position"],
                })
                break
    return academy_cities


async def experiment_multi(session, cities):
    for city in cities:
        city["qty"] = 999999
        city["last_experiment"] = 0

    COOLDOWN_MINUTES = 235  # 3h55m, slightly less than 4h

    while True:
        done = []
        skipped_crystal = []
        skipped_cooldown = []
        recheck = []
        all_done = True
        next_ready_time = float('inf')
        now = time.time()

        for city in cities:
            if city["qty"] <= 0:
                continue

            all_done = False

            # Skip if experiment was done recently (no API check needed)
            minutes_since = (now - city["last_experiment"]) / 60
            if minutes_since < COOLDOWN_MINUTES:
                remaining = COOLDOWN_MINUTES - minutes_since
                next_ready_time = min(next_ready_time, now + remaining * 60)
                skipped_cooldown.append(city['cityName'])
                continue

            # API checks
            current_glass = await city_crystal(session, city["cityID"])
            if current_glass is None:
                # another process switched the city: read it again in a minute
                recheck.append(city['cityName'])
                next_ready_time = min(next_ready_time, now + 60)
                continue

            if current_glass < 300000:
                skipped_crystal.append(f"{city['cityName']} ({addThousandSeparator(current_glass)})")
                next_ready_time = min(next_ready_time, now + 30 * 60)
                continue

            cooldown_url = f'view=academy&cityId={city["cityID"]}&position={city["pos"]}&backgroundView=city&currentCityId={city["cityID"]}&templateView=academy&actionRequest={actionRequest}&ajax=1'
            cooldown_html = await session.get(cooldown_url)
            if 'experimentCooldown' in cooldown_html:
                skipped_cooldown.append(city['cityName'])
                next_ready_time = min(next_ready_time, now + 5 * 60)
                continue

            url = f'action=CityScreen&function=buyResearch&cityId={city["cityID"]}&position={city["pos"]}&backgroundView=city&currentCityId={city["cityID"]}&templateView=academy&actionRequest={actionRequest}&ajax=1'
            await session.post(url)

            done.append(city['cityName'])
            city["last_experiment"] = now
            next_ready_time = min(next_ready_time, now + COOLDOWN_MINUTES * 60)

        if all_done:
            break

        parts = []
        if len(cities) <= 3:
            if done:
                parts.append(f"Done: {', '.join(done)}")
            if skipped_crystal:
                parts.append(f"No crystal: {', '.join(skipped_crystal)}")
            if skipped_cooldown:
                parts.append(f"Cooldown: {', '.join(skipped_cooldown)}")
            if recheck:
                parts.append(f"Rechecking: {', '.join(recheck)}")
        else:
            if done:
                parts.append(f"Done: {len(done)}")
            if skipped_crystal:
                parts.append(f"No crystal: {len(skipped_crystal)}")
            if skipped_cooldown:
                parts.append(f"Cooldown: {len(skipped_cooldown)}")
            if recheck:
                parts.append(f"Rechecking: {len(recheck)}")
        summary = " | ".join(parts) if parts else "No experiments possible"
        session.setStatus(f"{summary} @{getDateTime()}")

        if not done:
            wait_seconds = max(60, next_ready_time - now)
            await asyncio.sleep(wait_seconds)


EXPERIMENT_CRYSTAL = 300000


def ids_from_saved_config(experiments=None, cities=None, automatic=None):
    """(cities_ids, qty) of a config saved by an older menu, which held the academy cities"""
    if experiments is not None:
        if not isinstance(experiments, dict) or "cityID" not in experiments:
            raise ValueError("experiments must be an object with 'cityID', got {!r}".format(experiments))
        if automatic:
            return [experiments["cityID"]], None
        if "qty" not in experiments:
            raise ValueError("experiments must include 'qty', got {!r}".format(experiments))
        return [experiments["cityID"]], experiments["qty"]
    if cities is not None:
        if not isinstance(cities, (list, tuple)):
            raise ValueError("cities must be a list of objects, got {!r}".format(cities))
        ids = []
        for city in cities:
            if not isinstance(city, dict) or "cityID" not in city:
                raise ValueError("each entry in cities must be an object with 'cityID', got {!r}".format(city))
            ids.append(city["cityID"])
        return ids, None
    return None, None


async def academy_city(session, city_id):
    """{"cityID", "cityName", "pos"} of a city with an academy, None when it has none"""
    city = await getCityById(session, city_id)
    pos = findBuildingPosition(city, "academy")
    if pos is None:
        return None
    return {"cityID": city["id"], "cityName": city["name"], "pos": pos}


async def prepare_research(session, cities_ids=None, qty=None, mode=None, experiments=None, automatic=None, cities=None, info=""):
    """Checks the config of a research (experiments) task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list
        cities whose academy does the experiments; None uses every city with an academy
    qty : int or None
        a number does that many experiments in the only city of cities_ids, every 4 hours, and
        stops when the crystal runs out; None keeps doing them in every city, every 4 hours
    mode, experiments, automatic, cities, info
        a config saved by an older menu; turned into cities_ids and qty

    Returns
    -------
    config : dict
    """
    if cities_ids is None and qty is None:
        cities_ids, qty = ids_from_saved_config(experiments, cities, automatic)
    if qty is not None:
        qty = asInt(qty, "qty", minimum=1)
    if cities_ids is not None and not isinstance(cities_ids, (list, tuple)):
        cities_ids = [cities_ids]

    if cities_ids is None:
        if qty is not None:
            raise ValueError("qty needs the city to do the experiments in, in cities_ids")
        academies = await find_academy_cities(session)
        if not academies:
            raise ValueError("none of your cities has an academy")
        return {"cities_ids": [str(city["cityID"]) for city in academies], "qty": None}

    cities_ids = list(dict.fromkeys([await requireOwnCity(session, city_id, "cities_ids") for city_id in cities_ids]))
    if not cities_ids:
        raise ValueError("cities_ids is empty; leave it out to use every city with an academy")
    if qty is not None and len(cities_ids) != 1:
        raise ValueError("qty works on one city, got {} in cities_ids".format(len(cities_ids)))
    for city_id in cities_ids:
        city = await getCityById(session, city_id)
        if findBuildingPosition(city, "academy") is None:
            raise ValueError("cities_ids {} ({}) has no academy".format(city_id, city["name"]))
        if qty is not None and int(city["availableResources"][3]) < EXPERIMENT_CRYSTAL:
            raise ValueError(
                "not enough crystal in {} for an experiment: {} of {}".format(
                    city["name"],
                    addThousandSeparator(int(city["availableResources"][3])),
                    addThousandSeparator(EXPERIMENT_CRYSTAL),
                )
            )
    return {"cities_ids": cities_ids, "qty": qty}


@task("research", prepare=prepare_research)
async def do_it(session, cities_ids=None, qty=None, mode=None, experiments=None, automatic=None, cities=None, info=""):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_ids : list
        cities whose academy does the experiments; None uses every city with an academy
    qty : int or None
        number of experiments in the only city of cities_ids; None keeps doing them in every city
    mode, experiments, automatic, cities, info
        a config saved by an older menu
    """
    if cities_ids is None and qty is None:
        cities_ids, qty = ids_from_saved_config(experiments, cities, automatic)
    if cities_ids is None:
        academies = await find_academy_cities(session)
    else:
        academies = [city for city in [await academy_city(session, city_id) for city_id in cities_ids] if city]
    if not academies:
        msg = "Experiments stopped: none of the selected cities has an academy"
        session.setStatus(msg)
        await sendToBot(session, msg)
        return
    names = ", ".join(city["cityName"] for city in academies)

    if qty is not None:
        setInfoSignal(session, f"Process: Experiments\n\nWill excecute {qty} times every 4h in {names}")
        await experiment(session, dict(academies[0], qty=qty), False)
    else:
        setInfoSignal(session, f"Process: Experiments (automatic)\n\nCities: {names}\nWill execute every 4h per city")
        await experiment_multi(session, academies)

@configurator
async def research(session, event, stdin_fd, predetermined_input):
    while True:
        option = await tui_select(
            "Research & Experiments",
            [
                ("study", "Study a research field"),
                ("experiment", "Conduct experiment (single city)"),
                ("auto", "Conduct experiments automatically (multi-city)"),
            ],
            subtitle="Select an action",
            allow_cancel=True,
            cancel_label="Back",
        )
        if option is None:
            return None

        if option == "study":
            studies = await get_studies(session)
            keys = list(studies.keys())
            num_studies = len(
                [
                    key
                    for key in keys
                    if "js_researchAdvisorChangeResearchTypeTxt" in key
                ]
            )

            available = []
            for num_study in range(num_studies):
                if "js_researchAdvisorProgressTxt{}".format(num_study) in studies:
                    available.append(num_study)

            if not available:
                await tui_message(
                    "Research — Study",
                    "There are no available studies right now.",
                    level="warning",
                )
                continue

            study_choices = [
                (
                    num_study,
                    str(studies["js_researchAdvisorNextResearchName{}".format(num_study)]),
                )
                for num_study in available
            ]
            picked_study = await tui_select(
                "Research — Select Study",
                study_choices,
                subtitle="Choose a field to study",
                allow_cancel=True,
                cancel_label="Back",
            )
            if picked_study is None:
                continue

            await study(session, studies, picked_study)
            study_name = studies.get(
                "js_researchAdvisorNextResearchName{}".format(picked_study), "Study"
            )
            await tui_message(
                "Research Completed",
                f"Completed study: {study_name}",
                level="success",
            )
        elif option == "auto":
            academy_cities = await find_academy_cities(session)

            if not academy_cities:
                await tui_message(
                    "Automatic Experiments",
                    "No academy found in any city.",
                    level="warning",
                )
                continue

            if len(academy_cities) == 1:
                selected_cities = academy_cities
            else:
                city_choices = [(ac, ac["cityName"], True) for ac in academy_cities]
                selected_cities = await tui_multi_select(
                    "Automatic Experiments — Select Cities",
                    city_choices,
                    subtitle="Toggle cities with an academy using [Space], then press [Enter]",
                    allow_cancel=True,
                    require_one=True,
                    confirm_label="Start",
                )
                if not selected_cities:
                    continue

            city_names = ", ".join(c["cityName"] for c in selected_cities)
            info = f"Process: Experiments (automatic)\n\nCities: {city_names}\nWill execute every 4h per city"
            await sendToBot(session, info)
            await tui_message(
                "Automatic Experiments Scheduled",
                f"Cities: {city_names}\nWill execute every 4h per city.",
                level="success",
            )
            return {
                "session": session,
                "cities_ids": [c["cityID"] for c in selected_cities],
                "qty": None,
            }
        else:
            city = None
            total_glass = 0
            while True:
                picked_city = await chooseCity(
                    session,
                    title="Conduct Experiment — Select City",
                    allow_none=True,
                )
                if picked_city is None:
                    city = None
                    break

                found_academy = -1
                for building in picked_city["position"]:
                    if building["building"] == "academy":
                        found_academy = building["position"]
                        break

                if found_academy < 0:
                    await tui_message(
                        "No Academy Found",
                        f"No academy found in {picked_city['name']}. Please try another city.",
                        level="warning",
                    )
                    continue

                total_glass = int(picked_city["availableResources"][3])
                if total_glass < EXPERIMENT_CRYSTAL:
                    await tui_message(
                        "Insufficient Crystal",
                        f"Not enough crystal in {picked_city['name']} "
                        f"({addThousandSeparator(total_glass)}), "
                        f"minimum is {addThousandSeparator(EXPERIMENT_CRYSTAL)}. "
                        "Please try another city.",
                        level="warning",
                    )
                    continue

                city = picked_city
                break

            if city is None:
                continue

            max_experiments = total_glass // EXPERIMENT_CRYSTAL
            choice = await tui_input(
                f"Conduct Experiment — {city['name']}",
                f"Number of experiments (1-{max_experiments})",
                subtitle=(
                    f"Available crystal: {addThousandSeparator(total_glass)} "
                    f"({addThousandSeparator(EXPERIMENT_CRYSTAL)} per experiment)"
                ),
                default=1,
                digit=True,
                min_val=1,
                max_val=max_experiments,
            )
            if choice is None:
                continue

            info = f"Process: Experiments\n\nWill excecute {choice} times every 4h"
            await sendToBot(session, info)
            await tui_message(
                "Experiments Scheduled",
                f"City: {city['name']}\nRuns: {choice} time(s) (every 4h)",
                level="success",
            )
            # the task finds the academy again: the saved config only holds the city id
            return {
                "session": session,
                "cities_ids": [city["id"]],
                "qty": choice,
            }

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import re

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.varios import *
from ikabot.helpers.varios import addThousandSeparator
from ikabot.helpers.taskConfig import asInt, getCityById, findBuildingPosition, requireOwnCity
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
)


async def getBuildingInfo(session, city, trainTroops):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    trainTroops : bool

    Returns
    -------
    response : dict
    """
    view = "barracks" if trainTroops else "shipyard"
    params = {
        "view": view,
        "cityId": city["id"],
        "position": city["pos"],
        "backgroundView": "city",
        "currentCityId": city["id"],
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    data = await session.post(params=params)
    return json.loads(data, strict=False)


async def train(session, city, trainings, trainTroops):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    trainings : list[dict]
    trainTroops : bool
    """
    templateView = "barracks" if trainTroops else "shipyard"
    function = "buildUnits" if trainTroops else "buildShips"
    payload = {
        "action": "CityScreen",
        "function": function,
        "actionRequest": "REQUESTID",
        "cityId": city["id"],
        "position": city["pos"],
        "backgroundView": "city",
        "currentCityId": city["id"],
        "templateView": templateView,
        "ajax": "1",
    }
    for training in trainings:
        payload[training["unit_type_id"]] = training["train"]
    await session.post(params=payload)


async def waitForTraining(session, city, trainTroops):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    trainTroops : bool
    """
    data = await getBuildingInfo(session, city, trainTroops)
    html = data[1][1][1]
    seconds = re.search(r"\'buildProgress\', (\d+),", html)
    if seconds:
        seconds = seconds.group(1)
        seconds = int(seconds) - data[0][1]["time"]
        await wait(seconds + 5)


async def planTrainings(session, city, trainings, trainTroops):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    trainings : list[list[dict]]
    trainTroops : bool

    Returns
    -------
    finished : bool
        False when it stopped for lack of resources
    """
    buildingPos = city["pos"]

    # trainings might be divided in multriple rounds
    while True:

        # total number of units to create
        total = sum([unit["cantidad"] for training in trainings for unit in training])
        if total == 0:
            return True

        for training in trainings:
            # skip rounds that are already finished (pass 2+) or empty (units unavailable in a replicated city)
            if sum(unit["cantidad"] for unit in training) == 0:
                continue
            await waitForTraining(session, city, trainTroops)
            html = await session.get(city_url + city["id"])
            city = getCity(html)
            city["pos"] = buildingPos

            resourcesAvailable = city["availableResources"].copy()
            resourcesAvailable.append(city["freeCitizens"])

            # for each unit type in training
            for unit in training:

                # calculate how many units can actually be trained based on the resources available
                unit["train"] = unit["cantidad"]

                for i in range(len(materials_names_english)):
                    material_name = materials_names_english[i].lower()
                    if material_name in unit["costs"]:
                        limiting = resourcesAvailable[i] // unit["costs"][material_name]
                        unit["train"] = min(unit["train"], limiting)

                if "citizens" in unit["costs"]:
                    limiting = (
                        resourcesAvailable[len(materials_names_english)]
                        // unit["costs"]["citizens"]
                    )
                    unit["train"] = min(unit["train"], limiting)

                # calculate the resources that will be left
                for i in range(len(materials_names_english)):
                    material_name = materials_names_english[i].lower()
                    if material_name in unit["costs"]:
                        resourcesAvailable[i] -= (
                            unit["costs"][material_name] * unit["train"]
                        )

                if "citizens" in unit["costs"]:
                    resourcesAvailable[len(materials_names_english)] -= (
                        unit["costs"]["citizens"] * unit["train"]
                    )

                unit["cantidad"] -= unit["train"]

            # amount of units that will be trained
            total = sum([unit["train"] for unit in training])
            if total == 0:
                msg = "It was not possible to finish the training in {} due to lack of resources.".format(city["name"])
                await sendToBot(session, msg)
                return False

            await train(session, city, training, trainTroops)


def generateArmyData(units_info):
    """
    Parameters
    ----------
    units_info : dict

    Returns
    -------
    units : list[dict]
    """
    i = 1
    units = []
    while "js_barracksSlider{:d}".format(i) in units_info:
        # {'identifier':'phalanx','unit_type_id':303,'costs':{'citizens':1,'wood':27,'sulfur':30,'upkeep':3,'completiontime':71.169695412658},'local_name':'Hoplita'}
        info = units_info["js_barracksSlider{:d}".format(i)]["slider"]["control_data"]
        info = json.loads(info, strict=False)
        units.append(info)
        i += 1
    return units

from ikabot.helpers.decorators import configurator, task

TYPES = {"troops": "barracks", "ships": "shipyard"}


async def building_units(session, city, troops):
    """The units the barracks (or shipyard) of ``city`` trains, with their costs
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
        with the building's position in ``pos``
    troops : bool

    Returns
    -------
    units : list[dict]
    """
    return generateArmyData((await getBuildingInfo(session, city, troops))[2][1])


async def city_with_building(session, city_id, troops):
    """The city, with its barracks' (or shipyard's) position in ``pos``
    Raises ValueError when it does not have one"""
    city = await getCityById(session, city_id)
    pos = findBuildingPosition(city, TYPES["troops" if troops else "ships"])
    if pos is None:
        raise ValueError("{} has no {}".format(city["name"], TYPES["troops" if troops else "ships"]))
    city["pos"] = str(pos)
    return city


def unit_key(units, value, name):
    """The identifier of one of ``units``, given its identifier, id or name"""
    text = str(value).strip().lower()
    for unit in units:
        if text in (str(unit["identifier"]).lower(), str(unit["unit_type_id"]), str(unit["local_name"]).lower()):
            return unit["identifier"]
    raise ValueError("{} {!r} is not trained there. Units: {}".format(
        name, value, ", ".join("{} = {} ({})".format(u["identifier"], u["local_name"], u["unit_type_id"]) for u in units)))


def rounds_from_saved(tranings):
    """An older menu saved each round as the building's units with their amounts"""
    if not isinstance(tranings, (list, tuple)):
        raise ValueError("tranings must be a list, got {!r}".format(tranings))
    rounds = []
    for training in tranings:
        if not isinstance(training, (list, tuple)):
            raise ValueError("each entry in tranings must be a list, got {!r}".format(training))
        amounts = {}
        for unit in training:
            if not isinstance(unit, dict) or "identifier" not in unit:
                raise ValueError("invalid saved unit entry: {!r}".format(unit))
            if unit.get("cantidad"):
                amounts[unit["identifier"]] = unit["cantidad"]
        if amounts:
            rounds.append(amounts)
    return rounds


def trainings_for(units, rounds):
    """What planTrainings takes: one list of units with their amounts for each round"""
    return [
        [dict(unit, cantidad=training[unit["identifier"]]) for unit in units if training.get(unit["identifier"])]
        for training in rounds
    ]


async def prepare_trainArmy(session, city_id=None, type=None, rounds=None, repeat=0, replicate_to=None, city=None, tranings=None,
                      trainTroops=None, replicate=None, countRepeat=None, cityTrainings=None, units=None):
    """Checks the config of a trainArmy task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : int or str
        one of your cities with barracks (troops) or a shipyard (ships)
    type : str
        "troops" or "ships"
    rounds : list[dict]
        trained one after another, each one when the previous has finished, e.g.
        [{"phalanx": 20, "archer": 10}]; units by identifier, id or name
    repeat : int
        how many more times to train all the rounds
    replicate_to : list
        other city ids that train the same rounds; null trains only in city_id
    city, tranings, trainTroops, replicate, countRepeat, cityTrainings, units :
        saved by older menus

    Returns
    -------
    config : dict
    """
    if city is not None:
        if not isinstance(city, dict):
            raise ValueError("city must be an object, got {!r}".format(city))
        city_id = city.get("id")
        type = "troops" if trainTroops else "ships"
        rounds = rounds_from_saved(tranings or [])
        repeat = countRepeat or 0
        replicate_to = cityTrainings if str(replicate).lower() == "y" else None
    type = str(type).strip().lower() if type is not None else None
    if type not in TYPES:
        raise ValueError('type must be "troops" (barracks) or "ships" (shipyard), got {!r}'.format(type))
    troops = type == "troops"
    if city_id is None:
        raise ValueError("city_id is needed: one of your cities with {}".format(TYPES[type]))
    city_id = await requireOwnCity(session, city_id, "city_id")
    repeat = asInt(repeat if repeat is not None else 0, "repeat", minimum=0)
    main = await city_with_building(session, city_id, troops)
    known = await building_units(session, main, troops)
    if not isinstance(rounds, (list, tuple)) or not rounds:
        raise ValueError('rounds must be a list like [{{"{}": 10}}], got {!r}'.format(known[0]["identifier"] if known else "phalanx", rounds))
    checked = []
    for i, training in enumerate(rounds):
        if not isinstance(training, dict):
            raise ValueError("rounds[{}] must be an object with units and amounts, got {!r}".format(i, training))
        amounts = {}
        for unit, amount in training.items():
            key = unit_key(known, unit, "rounds[{}]".format(i))
            amounts[key] = amounts.get(key, 0) + asInt(amount, "rounds[{}].{}".format(i, unit), minimum=0)
        amounts = {key: amount for key, amount in amounts.items() if amount > 0}
        if not amounts:
            raise ValueError("rounds[{}] trains nothing".format(i))
        checked.append(amounts)
    others = []
    if replicate_to is not None:
        if not isinstance(replicate_to, (list, tuple)):
            raise ValueError("replicate_to must be a list of your city ids or null, got {!r}".format(replicate_to))
        for i, other in enumerate(replicate_to):
            other = await requireOwnCity(session, other, "replicate_to[{}]".format(i))
            # the menu's "all cities" also lists the city itself
            if other != city_id and other not in others:
                await city_with_building(session, other, troops)
                others.append(other)
    return {"city_id": city_id, "type": type, "rounds": checked, "repeat": repeat, "replicate_to": others or None}


@task("trainArmy", prepare=prepare_trainArmy)
async def do_trainArmy(session, city_id=None, type=None, rounds=None, repeat=0, replicate_to=None, city=None, tranings=None,
                 trainTroops=None, replicate=None, countRepeat=None, cityTrainings=None, units=None):
    """Trains the rounds one after another in city_id and in each city of replicate_to, and
    all of it ``repeat`` more times. Costs and units are read from the building each time
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str
    type : str
        "troops" or "ships"
    rounds : list[dict]
        identifier -> amount, one dict per round
    repeat : int
    replicate_to : list[str] or None
    city, tranings, trainTroops, replicate, countRepeat, cityTrainings, units :
        saved by older menus
    """
    if city is not None:
        if not isinstance(city, dict):
            raise ValueError("city must be an object, got {!r}".format(city))
        city_id = city.get("id")
        type = "troops" if trainTroops else "ships"
        rounds = rounds_from_saved(tranings or [])
        repeat = countRepeat or 0
        replicate_to = cityTrainings if str(replicate).lower() == "y" else None
    troops = type == "troops"
    cities = [str(city_id)] + [str(c) for c in (replicate_to or []) if str(c) != str(city_id)]
    passes = (repeat or 0) + 1
    setInfoSignal(session, "\nI train {} in {} cities, {} round(s), {} time(s)\n".format(type, len(cities), len(rounds), passes))
    problems = []
    for done in range(passes):
        for cid in cities:
            try:
                city_now = await city_with_building(session, cid, troops)
            except ValueError as e:
                problems.append(str(e))
                continue
            session.setStatus("Training {} in {} ({}/{})".format(type, city_now["name"], done + 1, passes))
            trainings = trainings_for(await building_units(session, city_now, troops), rounds)
            if not await planTrainings(session, city_now, trainings, troops):
                problems.append("{}: not enough resources".format(city_now["name"]))
    msg = "Trained {} in {} @{}".format(type, ", ".join(cities), getDateTime())
    if problems:
        msg = "Trained {} @{}, with problems: {}".format(type, getDateTime(), "; ".join(dict.fromkeys(problems)))
        await sendToBot(session, msg)
    session.setStatus(msg)


_REPLICATE_RESOURCE_MAP = {
    "wine": "1",
    "marble": "2",
    "crystal": "3",
    "sulfur": "4",
}


def _compute_training_cost(units):
    cost = [0] * (len(materials_names_english) + 3)
    for unit in units:
        qty = int(unit.get("cantidad") or 0)
        if qty <= 0:
            continue
        for i in range(len(materials_names_english)):
            material_name = materials_names_english[i].lower()
            if material_name in unit["costs"]:
                cost[i] += unit["costs"][material_name] * qty
        if "citizens" in unit["costs"]:
            cost[len(materials_names_english) + 0] += unit["costs"]["citizens"] * qty
        if "upkeep" in unit["costs"]:
            cost[len(materials_names_english) + 1] += unit["costs"]["upkeep"] * qty
        if "completiontime" in unit["costs"]:
            cost[len(materials_names_english) + 2] += unit["costs"]["completiontime"] * qty
    return cost


@configurator
async def trainArmy(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    all_ids, all_cities = await getIdsOfCities(session)
    if not all_ids:
        await tui_message("Train Army", "No cities found.", level="warning")
        return None

    city_opts = format_city_choices(all_ids, all_cities)

    stage1 = await tui_form(
        "Train Army",
        [
            Field(
                "city",
                "City",
                kind="select",
                default=city_opts[0][0],
                choices=city_opts,
                help_text="City whose barracks or shipyard will train the units",
            ),
            Field(
                "unit_type",
                "Unit type",
                kind="select",
                default="troops",
                choices=[
                    ("troops", "Troops (Barracks)"),
                    ("ships", "Ships (Shipyard)"),
                ],
            ),
        ],
        subtitle="Select city and training building",
        submit_label="Load Building",
    )
    if stage1 is None:
        return None

    selected_city_id = str(stage1["city"])
    trainTroops = stage1["unit_type"] == "troops"
    kind_label = "Troops" if trainTroops else "Fleet"
    building_label = "Barracks" if trainTroops else "Shipyard"

    html = await session.get(city_url + selected_city_id)
    city = getCity(html)
    city_name = decodeUnicodeEscape(str(city.get("name", selected_city_id)))

    lookfor = "barracks" if trainTroops else "shipyard"
    for i in range(len(city["position"])):
        if city["position"][i]["building"] == lookfor:
            city["pos"] = str(i)
            break
    else:
        await tui_message(
            f"Train {kind_label}",
            "Barracks not built." if trainTroops else "Shipyard not built.",
            level="warning",
        )
        return None

    data = await getBuildingInfo(session, city, trainTroops)
    units_info = data[2][1]
    units = generateArmyData(units_info)

    if not units:
        await tui_message(
            f"Train {kind_label}",
            "No units can be trained in this city right now.",
            level="warning",
        )
        return None

    other_ids = [cid for cid in all_ids if str(cid) != str(city["id"])]
    other_city_opts = format_city_choices(other_ids, all_cities)
    replicate_choices = [
        ("none", "Do not replicate (this city only)"),
        ("wine", "All wine cities"),
        ("marble", "All marble cities"),
        ("crystal", "All crystal cities"),
        ("sulfur", "All sulfur cities"),
        ("specific", "Select specific cities"),
        ("all", "All cities"),
    ]

    breadcrumb = f"City: {city_name} | Building: {building_label}"

    def _live_cost_info(vals):
        preview_units = []
        total_qty = 0
        for idx, unit in enumerate(units):
            q = vals.get(f"unit_{idx}")
            qty = int(q) if isinstance(q, int) and q > 0 else 0
            if qty > 0:
                total_qty += qty
                preview_units.append(dict(unit, cantidad=qty))
        if not preview_units:
            return "Selected: 0 units"
        cost = _compute_training_cost(preview_units)
        parts = [f"Selected: {addThousandSeparator(total_qty)}"]
        for i in range(len(materials_names_english)):
            if cost[i] > 0:
                parts.append(f"{materials_names_english[i]}: {addThousandSeparator(cost[i])}")
        if cost[len(materials_names_english) + 0] > 0:
            parts.append(f"Citizens: {addThousandSeparator(cost[len(materials_names_english) + 0])}")
        if cost[len(materials_names_english) + 2] > 0:
            parts.append(f"Duration: {daysHoursMinutes(int(cost[len(materials_names_english) + 2]))}")
        return " | ".join(parts)

    fields = [
        Field(
            key=f"unit_{idx}",
            label=unit["local_name"],
            kind="int",
            default=0,
            min_val=0,
            section=f"{kind_label} Quantities" if idx == 0 else None,
        )
        for idx, unit in enumerate(units)
    ]
    fields.extend(
        [
            Field(
                key="repeat_count",
                label="Additional repeats",
                kind="int",
                default=0,
                min_val=0,
                section="Schedule & Replication",
                help_text="0 = train once, N = repeat N additional times",
            ),
            Field(
                key="replicate_mode",
                label="Replicate to cities",
                kind="select",
                default="none",
                choices=replicate_choices,
            ),
            Field(
                key="replicate_cities",
                label="Specific cities",
                kind="multi_select",
                default=[],
                choices=other_city_opts,
                indent=2,
                require_one=bool(other_city_opts),
                visible_when=lambda v: v["replicate_mode"] == "specific",
                help_text="Select other cities where this training will be replicated",
            ),
        ]
    )

    form_vals = await tui_form(
        f"Train {kind_label} — Quantities & Schedule",
        fields,
        subtitle="Enter quantities to train (0 to skip) and optional schedule/replication",
        info=breadcrumb,
        info_fn=_live_cost_info,
        submit_label="Review Training",
    )
    if form_vals is None:
        return None

    for idx, unit in enumerate(units):
        val = form_vals.get(f"unit_{idx}")
        unit["cantidad"] = int(val) if val is not None else 0

    tranings = [units]
    rounds = rounds_from_saved(tranings)
    if not rounds:
        await tui_message(
            f"Train {kind_label}",
            "No units selected.",
            level="warning",
        )
        return None

    countRepeat = int(form_vals.get("repeat_count") or 0)
    replicate_mode = form_vals.get("replicate_mode", "none")

    cityTrainings = []
    if replicate_mode in _REPLICATE_RESOURCE_MAP:
        cityTrainings = filterCitiesByResource(
            all_cities, _REPLICATE_RESOURCE_MAP[replicate_mode], cityTrainings
        )
    elif replicate_mode == "specific":
        cityTrainings = list(form_vals.get("replicate_cities") or [])
    elif replicate_mode == "all":
        cityTrainings = list(all_ids)

    cost = _compute_training_cost(units)

    # calculate if the city has enough resources
    resourcesAvailable = city["availableResources"].copy()
    resourcesAvailable.append(city["freeCitizens"])
    for unit in units:
        if unit["cantidad"] != 0:
            for i in range(len(materials_names_english)):
                material_name = materials_names_english[i].lower()
                if material_name in unit["costs"]:
                    resourcesAvailable[i] -= (
                        unit["costs"][material_name] * unit["cantidad"]
                    )
            if "citizens" in unit["costs"]:
                resourcesAvailable[len(materials_names_english)] -= (
                    unit["costs"]["citizens"] * unit["cantidad"]
                )

    not_enough = [elem for elem in resourcesAvailable if elem < 0] != []

    summary_lines = ["Units:"]
    for u in units:
        if u["cantidad"] > 0:
            summary_lines.append(
                f"  {u['local_name']}: {addThousandSeparator(u['cantidad'])}"
            )
    summary_lines.append("")
    summary_lines.append("Total cost:")
    for i in range(len(materials_names_english)):
        if cost[i] > 0:
            summary_lines.append(
                "  {}: {}".format(
                    materials_names_english[i], addThousandSeparator(cost[i])
                )
            )
    if cost[len(materials_names_english) + 0] > 0:
        summary_lines.append(
            "  Citizens: {}".format(
                addThousandSeparator(cost[len(materials_names_english) + 0])
            )
        )
    if cost[len(materials_names_english) + 1] > 0:
        summary_lines.append(
            "  Maintenance: {}".format(
                addThousandSeparator(cost[len(materials_names_english) + 1])
            )
        )
    if cost[len(materials_names_english) + 2] > 0:
        summary_lines.append(
            "  Duration: {}".format(
                daysHoursMinutes(int(cost[len(materials_names_english) + 2]))
            )
        )
    if countRepeat > 0:
        summary_lines.append(f"  Repeats: {countRepeat} additional time(s)")
    if replicate_mode != "none":
        summary_lines.append(f"  Replication: {replicate_mode}")

    if not_enough:
        summary_lines.append("")
        summary_lines.append(f"Warning — insufficient resources in {city_name}:")
        for i in range(len(materials_names_english)):
            if resourcesAvailable[i] < 0:
                summary_lines.append(
                    "  {}: {}".format(
                        materials_names[i],
                        addThousandSeparator(resourcesAvailable[i] * -1),
                    )
                )
        if resourcesAvailable[len(materials_names_english)] < 0:
            summary_lines.append(
                "  Citizens: {}".format(
                    addThousandSeparator(
                        resourcesAvailable[len(materials_names_english)] * -1
                    )
                )
            )
        summary_lines.append("\nProceed anyway?")
    else:
        summary_lines.append("\nProceed with this training?")

    confirmed = await tui_confirm(
        f"Train {kind_label} — Confirm",
        "\n".join(summary_lines),
        info=breadcrumb,
        default=True,
    )
    if not confirmed:
        return None

    # Filter replicate_to to cities that actually have the required building
    # (barracks for troops, shipyard for ships), matching do_trainArmy's skip
    # semantics so "Replicate -> All cities" never fails prepare_trainArmy.
    replicate_to = []
    skipped_msgs = []
    for cid in dict.fromkeys(str(c) for c in cityTrainings):
        if cid == str(city["id"]):
            continue
        try:
            await city_with_building(session, cid, trainTroops)
            replicate_to.append(cid)
        except ValueError as e:
            skipped_msgs.append("Skipping {}: {}".format(cid, e))

    done_lines = [
        "The selected troops will be trained."
        if trainTroops
        else "The selected fleet will be trained."
    ]
    if skipped_msgs:
        done_lines.append("")
        done_lines.extend(skipped_msgs)

    await tui_message(
        f"Train {kind_label}",
        "\n".join(done_lines),
        level="success",
    )

    # the task reads the units and their costs from the building: the config keeps the
    # amounts the user chose
    return {
        "session": session,
        "city_id": str(city["id"]),
        "type": "troops" if trainTroops else "ships",
        "rounds": rounds,
        "repeat": countRepeat,
        "replicate_to": replicate_to or None,
    }


def filterCitiesByResource(cities, resource_id, cityTrainings):
    for cityId, cityData in cities.items():
        if str(cityData.get("tradegood")) == str(resource_id):
            cityTrainings.append(cityData.get("id", cityId))
    return cityTrainings


resourceMapping = {
    1: "1",  # Wine
    2: "2",  # Marble
    3: "3",  # Cristal
    4: "4",  # Sulfur
}

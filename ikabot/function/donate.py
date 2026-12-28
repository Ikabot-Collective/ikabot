#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import re

from ikabot.config import *
from ikabot.helpers.botComm import sendToBot
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import *
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.resources import *
from ikabot.helpers.taskConfig import asInt, getCityById, requireOwnCity
from ikabot.helpers.tui import Field, tui_confirm, tui_form, tui_message, tui_select
from ikabot.helpers.varios import *

TYPES = {"resource": "resource", "wood": "resource", "sawmill": "resource", "saw mill": "resource",
         "tradegood": "tradegood", "luxury": "tradegood", "mine": "tradegood"}


def _wood_counts(html):
    """(needed, donated, on_inventory) of a mine's donation page"""
    matches = re.findall(r'<li class="wood">(.*?)</li>', html)
    # if there are 3 matches, the third one is the wood on inventory
    if len(matches) >= 3:
        needed, donated, on_inventory = matches[:3]
    elif len(matches) == 2:
        needed, donated = matches
        on_inventory = "0"
    elif len(matches) == 1:
        needed, donated, on_inventory = matches[0], "0", "0"
    else:
        needed, donated, on_inventory = "0", "0", "0"
    # remove all characters that are not numbers
    return tuple(int(re.sub(r'[^0-9]', '', value) or 0) for value in (needed, donated, on_inventory))


async def donation_info(session, city):
    """The levels, the upgrades and the donations of the saw mill and the luxury good mine of
    the city's island
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict

    Returns
    -------
    info : dict
        "resource" and "tradegood", each {"name", "level", "upgrading", "endUpgradeTime",
        "needed", "donated"}, plus "islandId" and "woodOnInventory"
    """
    islandId = city["islandId"]
    island = getIsland(await session.get(island_url + islandId))
    island_type = island["tipo"]

    # get resource information
    url = "view=resource&type=resource&islandId={0}&backgroundView=island&currentIslandId={0}&actionRequest={1}&ajax=1".format(
        islandId, actionRequest
    )
    resp = json.loads(await session.post(url), strict=False)
    background = resp[0][1]["backgroundData"]
    needed, donated, _ = _wood_counts(resp[1][1][1])
    info = {
        "islandId": islandId,
        "resource": {
            "name": tradegoods_names[0],
            "level": background["resourceLevel"],
            "endUpgradeTime": int(background["resourceEndUpgradeTime"]),
            "needed": needed,
            "donated": donated,
        },
    }

    # get tradegood information
    url = "view=tradegood&type={0}&islandId={1}&backgroundView=island&currentIslandId={1}&actionRequest={2}&ajax=1".format(
        island_type, islandId, actionRequest
    )
    resp = json.loads(await session.post(url), strict=False)
    needed, donated, on_inventory = _wood_counts(resp[1][1][1])
    info["tradegood"] = {
        "name": tradegoods_names[int(island_type)],
        "level": background["tradegoodLevel"],
        "endUpgradeTime": int(background["tradegoodEndUpgradeTime"]),
        "needed": needed,
        "donated": donated,
    }
    info["woodOnInventory"] = on_inventory
    for kind in ("resource", "tradegood"):
        info[kind]["upgrading"] = info[kind]["endUpgradeTime"] > 0
    return info


def donation_amount(amount, wood_available):
    """A number, or "all" / "half" of the wood the city has"""
    if isinstance(amount, str) and amount.strip().lower() in ("all", "half"):
        return wood_available if amount.strip().lower() == "all" else wood_available // 2
    return amount


def rejection(response):
    """The text of the game's rejection (feedback type 11) in a response, or None"""
    try:
        data = json.loads(response, strict=False)
    except (TypeError, ValueError):
        return None
    for entry in data if isinstance(data, list) else []:
        if isinstance(entry, list) and len(entry) >= 2 and entry[0] == "provideFeedback":
            for item in entry[1] if isinstance(entry[1], list) else []:
                if isinstance(item, dict) and item.get("type") == 11:
                    return re.sub(r"<[^>]+>", " ", str(item.get("text", ""))).strip() or "rejected"
    return None


async def prepare_donate(session, city_id=None, type=None, amount=None, show_results=False):
    """Checks the config of a donate task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : int or str
        one of your cities; it donates to its island
    type : str
        "resource" (the saw mill) or "tradegood" (the luxury good mine)
    amount : int or str
        wood to donate, or "all" / "half" of what the city has when it donates
    show_results : bool
        the menu shows the result and waits for Enter; never from the CLI

    Returns
    -------
    config : dict
    """
    if city_id is None:
        raise ValueError("city_id is needed")
    city_id = await requireOwnCity(session, city_id, "city_id")
    kind = TYPES.get(str(type).strip().lower()) if type is not None else None
    if kind is None:
        raise ValueError('type must be "resource" (the saw mill) or "tradegood" (the luxury good mine), got {!r}'.format(type))
    if amount is None:
        raise ValueError('amount is needed: a number, "all" or "half"')
    city = await getCityById(session, city_id)
    wood = city["availableResources"][0]
    if isinstance(amount, str) and amount.strip().lower() in ("all", "half"):
        amount = amount.strip().lower()
        if donation_amount(amount, wood) < 1:
            raise ValueError("{} has no wood to donate".format(city["name"]))
    else:
        amount = asInt(amount, "amount", minimum=1)
        if amount > wood:
            raise ValueError("{} has {} wood, asked to donate {}".format(
                city["name"], addThousandSeparator(wood), addThousandSeparator(amount)))
    info = await donation_info(session, city)
    if info[kind]["upgrading"]:
        raise ValueError("the {} of {} is being upgraded (ends in {}): donations are not possible now".format(
            info[kind]["name"], city["name"], daysHoursMinutes(info[kind]["endUpgradeTime"])))
    return {"city_id": city_id, "type": kind, "amount": amount}


@task("donate", prepare=prepare_donate)
async def do_donate(session, city_id=None, type=None, amount=None, show_results=False):
    """Donates wood once to the saw mill or the luxury good mine of the city's island
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str
    type : str
        "resource" or "tradegood"
    amount : int or str
        a number, "all" or "half"
    show_results : bool
    """
    city = await getCityById(session, city_id)
    info = await donation_info(session, city)
    name = info[type]["name"]
    wood = donation_amount(amount, city["availableResources"][0])
    problem = None
    if info[type]["upgrading"]:
        problem = "the {} is being upgraded".format(name)
    elif wood < 1:
        problem = "{} has no wood to donate".format(city["name"])
    else:
        wood = min(wood, city["availableResources"][0])
        # do the donation
        resp = await session.post(
            params={
                "islandId": info["islandId"],
                "type": type,
                "action": "IslandScreen",
                "function": "donate",
                "donation": wood,
                "backgroundView": "island",
                "templateView": "resource",
                "actionRequest": actionRequest,
                "ajax": "1",
            }
        )
        problem = rejection(resp)

    if problem is None:
        msg = "Donated {} wood to the {} from {} @{}".format(addThousandSeparator(wood), name, city["name"], getDateTime())
    else:
        msg = "Nothing was donated to the {} from {}: {}".format(name, city["name"], problem)
        if not show_results:
            await sendToBot(session, msg)
    session.setStatus(msg)
    if show_results:
        await tui_message(
            "Donate",
            "Donation successful." if problem is None else msg,
            level="success" if problem is None else "warning",
        )


@configurator(blocking=True)
async def donate(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    try:
        own_ids, own_cities = await getIdsOfCities(session)
        if not own_ids:
            await tui_message(
                "Donate",
                "No cities found for this account.",
                level="warning",
            )
            return None

        city_choices = format_city_choices(own_ids, own_cities)
        selected_city_id = await tui_select(
            "Donate — Select City",
            city_choices,
            subtitle="Select a city to donate wood from",
            allow_cancel=True,
            cancel_label="Cancel",
        )
        if selected_city_id is None:
            return None
        city = await getCityById(session, str(selected_city_id))

        woodAvailable = city["availableResources"][0]
        if woodAvailable <= 0:
            await tui_message(
                "Donate",
                "{} has no wood available to donate.".format(city["name"]),
                level="warning",
            )
            return None
        info = await donation_info(session, city)
        resource, tradegood = info["resource"], info["tradegood"]
        resource_name, tradegood_name = resource["name"], tradegood["name"]
        resourceUpgrading, tradegoodUpgrading = resource["upgrading"], tradegood["upgrading"]

        if resourceUpgrading and tradegoodUpgrading:
            await tui_message(
                "Donate",
                "Both the {} (ends in: {}) and the {} (ends in: {}) are being upgraded right now.".format(
                    resource_name,
                    daysHoursMinutes(resource["endUpgradeTime"]),
                    tradegood_name,
                    daysHoursMinutes(tradegood["endUpgradeTime"]),
                ),
                level="warning",
            )
            return None

        res_maxed = not resourceUpgrading and resource["needed"] == 0
        tg_maxed = not tradegoodUpgrading and tradegood["needed"] == 0
        res_pct = (
            int((100 * resource["donated"]) / resource["needed"])
            if resource["needed"]
            else 0
        )
        tg_pct = (
            int((100 * tradegood["donated"]) / tradegood["needed"])
            if tradegood["needed"]
            else 0
        )
        res_status = (
            "upgrading, ends in {}".format(daysHoursMinutes(resource["endUpgradeTime"]))
            if resourceUpgrading
            else "maxed"
            if res_maxed
            else "{} / {} ({}%)".format(
                addThousandSeparator(resource["donated"]),
                addThousandSeparator(resource["needed"]),
                addThousandSeparator(res_pct),
            )
        )
        tg_status = (
            "upgrading, ends in {}".format(daysHoursMinutes(tradegood["endUpgradeTime"]))
            if tradegoodUpgrading
            else "maxed"
            if tg_maxed
            else "{} / {} ({}%)".format(
                addThousandSeparator(tradegood["donated"]),
                addThousandSeparator(tradegood["needed"]),
                addThousandSeparator(tg_pct),
            )
        )
        wood_on_inventory = info["woodOnInventory"]
        city_x = city.get("x") if city.get("x") is not None else city.get("islandXCoord")
        city_y = city.get("y") if city.get("y") is not None else city.get("islandYCoord")
        coords_str = (
            " [{}:{}]".format(city_x, city_y)
            if city_x not in (None, "") and city_y not in (None, "")
            else ""
        )
        info_text = "\n".join([
            "City: {}{}".format(city["name"], coords_str),
            "{} lv.{}: {}".format(resource_name, resource["level"], res_status),
            "{} lv.{}: {}".format(tradegood_name, tradegood["level"], tg_status),
            "Wood in city: {} | Inventory: {} | Total: {}".format(
                addThousandSeparator(woodAvailable),
                addThousandSeparator(wood_on_inventory),
                addThousandSeparator(woodAvailable + wood_on_inventory),
            ),
        ])

        target_choices = []
        if not resourceUpgrading and not res_maxed:
            target_choices.append(
                ("resource", "{} (lv.{} — {}%)".format(resource_name, resource["level"], res_pct))
            )
        if not tradegoodUpgrading and not tg_maxed:
            target_choices.append(
                ("tradegood", "{} (lv.{} — {}%)".format(tradegood_name, tradegood["level"], tg_pct))
            )
        if not target_choices:
            await tui_message(
                "Donate",
                "Neither the {} nor the {} of {} accepts donations right now (maxed or upgrading).".format(
                    resource_name, tradegood_name, city["name"]
                ),
                level="warning",
            )
            return None

        def _validate_amount(val):
            raw = str(val if val is not None else "").strip().lower()
            if raw in ("all", "half"):
                resolved = woodAvailable if raw == "all" else woodAvailable // 2
                if resolved < 1:
                    return "'{}' resolves to 0 wood; enter at least 1.".format(raw)
                return None
            if not (raw.isascii() and raw.isdigit()):
                return "Enter a wood amount (1..{}), 'all', or 'half'.".format(
                    addThousandSeparator(woodAvailable)
                )
            num = int(raw)
            if num < 1 or num > woodAvailable:
                return "Amount must be between 1 and {}.".format(
                    addThousandSeparator(woodAvailable)
                )
            return None

        form_vals = await tui_form(
            "Donate — Wood Donation",
            [
                Field(
                    key="target",
                    label="Target",
                    kind="select",
                    default=target_choices[0][0],
                    required=True,
                    choices=target_choices,
                ),
                Field(
                    key="amount",
                    label="Amount of wood",
                    kind="text",
                    default=str(woodAvailable),
                    required=True,
                    validator=_validate_amount,
                    help_text="Number (1..{}), 'all', or 'half'".format(
                        addThousandSeparator(woodAvailable)
                    ),
                ),
            ],
            subtitle="Select mine and wood amount to donate",
            info=info_text,
            submit_label="Review Donation",
        )
        if form_vals is None:
            return None

        donation_type = form_vals["target"]
        name = resource_name if donation_type == "resource" else tradegood_name
        raw_amount = form_vals["amount"]

        if isinstance(raw_amount, str):
            lowered = raw_amount.strip().lower()
            if lowered == "all":
                amount = woodAvailable
            elif lowered == "half":
                amount = woodAvailable // 2
            elif lowered.isascii() and lowered.isdigit():
                amount = int(lowered)
            else:
                await tui_message(
                    "Donate",
                    "Invalid wood amount {!r}.".format(raw_amount),
                    level="warning",
                )
                return None
        else:
            amount = int(raw_amount)

        if amount <= 0 or amount > woodAvailable:
            await tui_message(
                "Donate",
                "Wood amount must be between 1 and {}.".format(
                    addThousandSeparator(woodAvailable)
                ),
                level="warning",
            )
            return None

        proceed = await tui_confirm(
            "Confirm Donation",
            "Donate {} wood from {} to the {}?".format(
                addThousandSeparator(amount), city["name"], name
            ),
            default=True,
            yes_label="Donate",
            no_label="Cancel",
        )
        if not proceed:
            return None
    except KeyboardInterrupt:
        return None

    # the task donates while the menu waits and shows the result
    return {
        "session": session,
        "city_id": str(city["id"]),
        "type": donation_type,
        "amount": amount,
        "show_results": True,
    }

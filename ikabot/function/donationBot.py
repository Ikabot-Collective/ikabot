#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import re
import time
import traceback

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity, getInventoryItem
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.resources import getAvailableResources, getProductionPerHour
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asId, asInt, requireOwnCity
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
)
from ikabot.helpers.varios import wait, getDateTime


async def _get_donation_config(cities, donate_method, cityId, *, all_cities=False):
    """
    Get donation configuration for a single city using one dynamic form.

    Parameters
    ----------
    cities : dict
    donate_method : int
    cityId : str | int
    all_cities : bool

    Returns
    -------
    tuple[str|None, int|None] | None
        (donation_type, percentage), or None if cancelled.
    """
    if all_cities:
        subtitle = "Settings applied to all selected cities"
    else:
        raw_tg = cities[cityId].get("tradegood", "")
        tg_name = (
            materials_names[int(raw_tg)]
            if str(raw_tg).isdigit() and 0 <= int(raw_tg) < len(materials_names)
            else ""
        )
        subtitle = (
            "{} ({})".format(cities[cityId]["name"], tg_name)
            if tg_name
            else cities[cityId]["name"]
        )

    if donate_method == 1:
        val_field = Field(
            key="value",
            label="Storage threshold (%)",
            kind="int",
            default=80,
            min_val=0,
            max_val=100,
            indent=2,
            allow_empty=True,
            help_text="Max storage % to keep occupied (100 disables)",
            visible_when=lambda v: v.get("target") != "none",
        )
    elif donate_method == 2:
        val_field = Field(
            key="value",
            label="Production to donate (%)",
            kind="int",
            default=50,
            min_val=0,
            max_val=100,
            indent=2,
            allow_empty=True,
            help_text="Percentage of wood production to donate (0 disables)",
            visible_when=lambda v: v.get("target") != "none",
        )
    else:
        val_field = Field(
            key="value",
            label="Fixed wood amount",
            kind="int",
            default=10000,
            min_val=0,
            indent=2,
            allow_empty=True,
            help_text="Fixed wood amount to donate (0 disables)",
            visible_when=lambda v: v.get("target") != "none",
        )

    vals = await tui_form(
        "Donation Bot — City Settings",
        [
            Field(
                key="target",
                label="Donation target",
                kind="select",
                default="both",
                required=True,
                choices=[
                    ("resource", "Forest (Saw mill)"),
                    ("tradegood", "Luxury mine (Tradegood)"),
                    ("both", "Both (split 50/50)"),
                    ("none", "None (disable donation)"),
                ],
            ),
            val_field,
        ],
        subtitle=subtitle,
        submit_label="Next",
    )
    if vals is None:
        return None
    target = vals["target"]
    if target == "none":
        return (None, None)

    raw_val = vals.get("value")
    if raw_val in (None, ""):
        value = DEFAULT_PERCENTAGE[donate_method]
    else:
        value = int(raw_val)
    if value == NO_DONATION_PERCENTAGE[donate_method]:
        return (None, None)
    return (target, value)


DONATION_TYPES = {
    "resource": "resource", "forest": "resource", "wood": "resource", "f": "resource",
    "tradegood": "tradegood", "luxury": "tradegood", "t": "tradegood",
    "both": "both", "b": "both",
    "none": None, "n": None,
}
# default value per donate_method, and the value that disables the donation, as in the menu
DEFAULT_PERCENTAGE = {1: 80, 2: 50, 3: 10000}
NO_DONATION_PERCENTAGE = {1: 100, 2: 0, 3: 0}


async def prepare_donationBot(session, cities_dict, waiting_time=24 * 60, donate_method=1, cities_ids=None):
    """Checks the config of a donationBot task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    cities_dict : dict
        {city id: {"donation_type": ..., "percentage": ...}}; the key "all" applies to every own city
    waiting_time : int
        minutes between donations
    donate_method : int
        1 = storage percentage to keep, 2 = percentage of production, 3 = fixed amount
    cities_ids : list
        built from cities_dict

    Returns
    -------
    config : dict
    """
    donate_method = asInt(donate_method, "donate_method", minimum=1, maximum=3)
    if not isinstance(cities_dict, dict) or not cities_dict:
        raise ValueError(
            'cities_dict must map city ids (or "all") to {{"donation_type": ..., "percentage": ...}}, got {!r}'.format(cities_dict)
        )
    own_ids = (await getIdsOfCities(session))[0]
    settings = {}
    if "all" in cities_dict:
        for city_id in own_ids:
            settings[city_id] = cities_dict["all"]
    for key, value in cities_dict.items():
        if key == "all":
            continue
        city_id = asId(key, "cities_dict")
        if city_id not in own_ids:
            await requireOwnCity(session, city_id, "cities_dict")  # raises, listing the own cities
        settings[city_id] = value

    normalized = {}
    for city_id, value in settings.items():
        name = "cities_dict[{}]".format(city_id)
        if not isinstance(value, dict):
            raise ValueError('{} must be {{"donation_type": ..., "percentage": ...}}, got {!r}'.format(name, value))
        donation_type = value.get("donation_type")
        key = "none" if donation_type is None else str(donation_type).strip().lower()
        if key not in DONATION_TYPES:
            raise ValueError(
                "{}.donation_type must be resource, tradegood, both or none, got {!r}".format(name, donation_type)
            )
        donation_type = DONATION_TYPES[key]
        percentage = value.get("percentage")
        if percentage is None:
            percentage = DEFAULT_PERCENTAGE[donate_method]
        percentage = asInt(
            percentage, name + ".percentage", minimum=0, maximum=None if donate_method == 3 else 100
        )
        if donation_type is None or percentage == NO_DONATION_PERCENTAGE[donate_method]:
            donation_type, percentage = None, None
        normalized[city_id] = {"donation_type": donation_type, "percentage": percentage}

    return {
        "cities_ids": list(normalized),
        "cities_dict": normalized,
        "waiting_time": asInt(waiting_time, "waiting_time", minimum=1),
        "donate_method": donate_method,
    }


@task("donationBot", prepare=prepare_donationBot, prepare_in_menu=True)
async def do_it(
    session,
    cities_dict,
    waiting_time=24 * 60,
    donate_method=1,
    cities_ids=None,
):
    if cities_ids is None:
        cities_ids = list(cities_dict)
    info = "\nI donate every {} minutes\n".format(waiting_time)
    setInfoSignal(session, info)
    for cityId in cities_ids:
        try:
            html = await session.get(city_url + cityId)
            city = getCity(html)
            cities_dict[cityId]["island"] = city["islandId"]
        except Exception:
            continue

    total_general_donated = 0

    while True:
        session.setStatus(f"Checking cities... | Total Donated: {total_general_donated}")
        
        for cityId in cities_ids:
            donation_type = cities_dict[cityId]["donation_type"]
            if donation_type is None:
                continue

            try:
                html_init = await session.get(city_url + cityId)
                city_init = getCity(html_init)
                wood_init = int(city_init["availableResources"][0])
                storage = int(city_init["storageCapacity"])
                
                inv_init = await getInventoryItem(session, 2201)
                amount_inv_init = 0
                if inv_init is not None:
                    raw_count = str(inv_init.get("count", "0"))
                    amount_inv_init = int(re.sub(r'[^0-9]', '', raw_count))
                
                current_total_init = wood_init + amount_inv_init

                to_donate = 0
                if donate_method == 1:
                    max_keep = int(storage * (float(cities_dict[cityId]["percentage"]) / 100))
                    to_donate = current_total_init - max_keep
                elif donate_method == 2:
                    (wood_prod, _, _) = await getProductionPerHour(session, cityId)
                    to_donate = int((float(wood_prod) * float(cities_dict[cityId]["percentage"]) / 100) * (waiting_time / 60))
                elif donate_method == 3:
                    to_donate = int(cities_dict[cityId]["percentage"])

                if to_donate <= 0:
                    continue

                islandId = cities_dict[cityId]["island"]
                
                async def execute_donation(d_type, d_amount):
                    if d_amount <= 0:
                        return 0
                    
                    # Baseline before this specific donation
                    inv_ref = await getInventoryItem(session, 2201)
                    amount_ref = int(re.sub(r'[^0-9]', '', str(inv_ref.get("count", "0")))) if inv_ref else 0
                    
                    resp = await session.post(params={
                        "islandId": islandId,
                        "type": d_type,
                        "action": "IslandScreen",
                        "function": "donate",
                        "donation": int(d_amount),
                        "backgroundView": "island",
                        "templateView": "resource",
                        "actionRequest": actionRequest,
                        "ajax": "1",
                    })
                    
                    # 1. Check for rejection feedback (e.g., building expanding)
                    json_resp = json.loads(resp, strict=False)
                    for r in json_resp:
                        if r[0] == "provideFeedback":
                            for fb in r[1]:
                                if fb.get("type") == 11: # Rejected
                                    return 0
                    
                    # 2. Verify wood reduction in inventory
                    # We wait a brief moment for the server to update the inventory count
                    await wait(1)
                    inv_post = await getInventoryItem(session, 2201)
                    amount_post = int(re.sub(r'[^0-9]', '', str(inv_post.get("count", "0")))) if inv_post else 0
                    
                    # Actual spent wood is the difference
                    spent = amount_ref - amount_post
                    
                    # If difference is 0 but no error was shown, it might be a small donation
                    # from city wood instead of inventory. We return d_amount as fallback.
                    if spent <= 0:
                        # Scan city wood to be sure
                        html_city = await session.get(city_url + cityId)
                        wood_city_post = int(getCity(html_city)["availableResources"][0])
                        spent = wood_init - wood_city_post
                    
                    return max(0, spent) if spent > 0 else int(d_amount)

                city_total = 0
                if donation_type == "both":
                    half = to_donate // 2
                    city_total += await execute_donation("resource", half + (to_donate % 2))
                    await wait(2, maxrandom=4)
                    city_total += await execute_donation("tradegood", half)
                else:
                    city_total += await execute_donation(donation_type, to_donate)

                if city_total > 0:
                    total_general_donated += city_total
                    session.setStatus(f"Donated: {city_total} | Total: {total_general_donated} @{getDateTime()}")
                
                await wait(2, maxrandom=5)
            except Exception:
                continue

        session.setStatus(checked_status(waiting_time, total_general_donated))
        await wait(waiting_time * 60)


def checked_status(waiting_time, total_donated):
    return "Every {} min, last check {} | Total donated: {}".format(
        waiting_time, time.strftime("%H:%M"), total_donated
    )


@configurator
async def donationBot(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    try:
        cities_ids, cities = await getIdsOfCities(session)
        if not cities_ids:
            await tui_message(
                "Donation Bot",
                "No cities found for this account.",
                level="warning",
            )
            return None

        city_opts = format_city_choices(cities_ids, cities)
        all_city_ids = [cid for cid, _lbl in city_opts]

        target_labels = {
            "resource": "Forest (Saw mill)",
            "tradegood": "Luxury mine",
            "both": "Both (50/50)",
        }

        def _form_info(vals):
            scope = vals.get("city_scope", "all")
            if scope == "all":
                city_part = "All {} cities".format(len(cities_ids))
            elif scope == "select":
                city_part = "{}/{} selected cities".format(
                    len(vals.get("cities") or []), len(cities_ids)
                )
            else:
                city_part = "Per-city ({} cities)".format(len(cities_ids))
            method = vals.get("method", 1)
            interval = vals.get("interval")
            interval_str = "{} min".format(interval) if interval else "?"
            if scope == "per_city":
                return "Scope: {} | Method: {} | Every {}".format(
                    city_part,
                    {1: "Storage %", 2: "Production %", 3: "Fixed amount"}.get(method, ""),
                    interval_str,
                )
            tgt = target_labels.get(vals.get("target", "both"), "")
            if method == 1:
                amt = "keep {}% storage".format(vals.get("storage_percentage"))
            elif method == 2:
                amt = "{}% wood prod".format(vals.get("production_percentage"))
            else:
                amt = "{} wood".format(vals.get("amount"))
            return "Scope: {} | Target: {} | {} | Every {}".format(
                city_part, tgt, amt, interval_str
            )

        form_vals = await tui_form(
            "Donation Bot",
            [
                Field(
                    key="city_scope",
                    label="Cities",
                    kind="select",
                    default="all",
                    required=True,
                    section="Cities",
                    choices=[
                        ("all", "All cities"),
                        ("select", "Specific cities"),
                        ("per_city", "Configure each city separately"),
                    ],
                ),
                Field(
                    key="cities",
                    label="Participating cities",
                    kind="multi_select",
                    default=all_city_ids,
                    choices=city_opts,
                    indent=2,
                    require_one=True,
                    visible_when=lambda v: v.get("city_scope") == "select",
                    help_text="Toggle cities to participate in automatic donations",
                ),
                Field(
                    key="target",
                    label="Donation target",
                    kind="select",
                    default="both",
                    required=True,
                    section="Donation",
                    choices=[
                        ("resource", "Forest (Saw mill)"),
                        ("tradegood", "Luxury mine (Tradegood)"),
                        ("both", "Both (split 50/50)"),
                    ],
                    visible_when=lambda v: v.get("city_scope") != "per_city",
                ),
                Field(
                    key="method",
                    label="Donation method",
                    kind="select",
                    default=1,
                    required=True,
                    choices=[
                        (1, "Exceeding % of storage capacity"),
                        (2, "Percentage of wood production"),
                        (3, "Fixed wood amount"),
                    ],
                ),
                Field(
                    key="storage_percentage",
                    label="Storage threshold (%)",
                    kind="int",
                    default=80,
                    min_val=0,
                    max_val=100,
                    indent=2,
                    required=True,
                    visible_when=lambda v: (
                        v.get("city_scope") != "per_city" and v.get("method") == 1
                    ),
                    help_text="Max storage % to keep occupied (100 disables)",
                ),
                Field(
                    key="production_percentage",
                    label="Production to donate (%)",
                    kind="int",
                    default=50,
                    min_val=0,
                    max_val=100,
                    indent=2,
                    required=True,
                    visible_when=lambda v: (
                        v.get("city_scope") != "per_city" and v.get("method") == 2
                    ),
                    help_text="Percentage of wood production to donate (0 disables)",
                ),
                Field(
                    key="amount",
                    label="Fixed wood amount",
                    kind="int",
                    default=10000,
                    min_val=0,
                    indent=2,
                    required=True,
                    visible_when=lambda v: (
                        v.get("city_scope") != "per_city" and v.get("method") == 3
                    ),
                    help_text="Fixed wood amount to donate (0 disables)",
                ),
                Field(
                    key="interval",
                    label="Check interval (minutes)",
                    kind="int",
                    default=24 * 60,
                    min_val=1,
                    required=True,
                    section="Schedule",
                    help_text="How often to donate in minutes (default: 1440 = 1 day)",
                ),
            ],
            subtitle="Configure automatic island wood donations",
            info_fn=_form_info,
            submit_label="Start Donation Bot",
        )
        if form_vals is None:
            return None

        city_scope = form_vals["city_scope"]
        waiting_time = int(form_vals["interval"])
        donate_method = int(form_vals["method"])
        cities_dict = {}

        if city_scope in ("all", "select"):
            if city_scope == "all":
                selected_set = set(cities_ids)
            else:
                selected_ids = list(form_vals.get("cities") or [])
                if not selected_ids:
                    await tui_message(
                        "Donation Bot",
                        "No cities selected.",
                        level="warning",
                    )
                    return None
                selected_set = {str(cid) for cid in selected_ids}

            if donate_method == 1:
                raw_val = form_vals.get("storage_percentage")
            elif donate_method == 2:
                raw_val = form_vals.get("production_percentage")
            else:
                raw_val = form_vals.get("amount")

            value = (
                DEFAULT_PERCENTAGE[donate_method]
                if raw_val in (None, "")
                else int(raw_val)
            )
            donation_type = form_vals["target"]
            if value == NO_DONATION_PERCENTAGE[donate_method]:
                donation_type, percentage = None, None
            else:
                percentage = value

            for cityId in cities_ids:
                if str(cityId) in selected_set:
                    cities_dict[cityId] = {
                        "donation_type": donation_type,
                        "percentage": percentage,
                    }
                else:
                    cities_dict[cityId] = {
                        "donation_type": None,
                        "percentage": None,
                    }
        else:
            for cityId in cities_ids:
                cfg = await _get_donation_config(cities, donate_method, cityId)
                if cfg is None:
                    return None
                donation_type, percentage = cfg
                cities_dict[cityId] = {
                    "donation_type": donation_type,
                    "percentage": percentage,
                }

            method_labels = {
                1: "Exceeding storage %",
                2: "% of production",
                3: "Fixed wood amount",
            }
            summary_lines = [
                "Interval: Every {} minute(s)".format(waiting_time),
                "Method:   {}".format(method_labels[donate_method]),
                "",
                "Cities:",
            ]
            for cityId in cities_ids:
                entry = cities_dict[cityId]
                if entry["donation_type"] is None:
                    desc = "Disabled"
                else:
                    unit = "%" if donate_method in (1, 2) else " wood"
                    desc = "{} ({}{})".format(
                        entry["donation_type"], entry["percentage"], unit
                    )
                summary_lines.append("  {}: {}".format(cities[cityId]["name"], desc))

            proceed = await tui_confirm(
                "Confirm Donation Bot",
                "\n".join(summary_lines),
                default=True,
                yes_label="Start Donation Bot",
                no_label="Cancel",
            )
            if not proceed:
                return None

    except KeyboardInterrupt:
        return None

    return {
        "session": session,
        "cities_ids": cities_ids,
        "cities_dict": cities_dict,
        "waiting_time": waiting_time,
        "donate_method": donate_method,
    }


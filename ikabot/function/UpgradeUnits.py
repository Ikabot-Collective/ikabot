#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import re
import time
import sys
import os
import json
from ikabot.config import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import getIdsOfCities
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.varios import decodeUnicodeEscape, getDateTime
from ikabot.helpers.botComm import *
from ikabot.helpers.process import set_child_mode

def getActionRequestFromHTML(html):
    match = re.search(r'name="actionRequest"\s+value="(\w+)"', html)
    if match:
        return match.group(1)
    return None

async def getWorkshopTab(session, city_id, position, action_request, tab):
    data = {
        "view": "workshop",
        "activeTab": tab,
        "cityId": city_id,
        "position": position,
        "backgroundView": "city",
        "currentCityId": city_id,
        "templateView": "workshop",
        "actionRequest": action_request,
        "ajax": "1"
    }
    return await session.post(params=data)

async def send_upgrade_request(session, city_id, position, unit_id, upgrade_type, action_request, tab):
    payload = {
        "action": "StartWorkshopUpgrade",
        "cityId": city_id,
        "position": position,
        "unitId": unit_id,
        "upgradeType": upgrade_type,
        "activeTab": tab,
        "backgroundView": "city",
        "currentCityId": city_id,
        "templateView": "workshop",
        "actionRequest": action_request,
        "ajax": "1"
    }
    try:
        resp = await session.post(params=payload)
        try:
            resp_text = resp if isinstance(resp, str) else resp.text
        except Exception:
            resp_text = str(resp)

        low = resp_text.lower()

        # a genuinely successful response is a full game-state blob that can
        # legitimately contain a provideFeedback message not recognized below
        # (e.g. "Tu orden se ha cumplido" -- "Your order was fulfilled"), so the
        # success marker must be checked before any failure-keyword matching.
        if resp_text.startswith('[["updateGlobalData"'):
            return True, None

        if "not enough" in low or "insufficient resources" in low or "insufficient" in low:
            return False, "insufficient_resources"

        try:
            resp_json = json.loads(resp_text)
            if isinstance(resp_json, list):
                for entry in resp_json:
                    if isinstance(entry, list) and len(entry) >= 2 and entry[0] == "provideFeedback":
                        feedback_items = entry[1]
                        if isinstance(feedback_items, list) and feedback_items:
                            messages = []
                            for item in feedback_items:
                                if isinstance(item, dict) and "text" in item:
                                    messages.append(item.get("text", ""))
                            combined = " ".join(messages).lower()

                            if combined:
                                if "nivelul" in combined or "level" in combined or "workshop" in combined:
                                    return False, "insufficient_workshop_level"
                                return False, "insufficient_resources"
                            return False, "feedback"
        except Exception:
            pass

        if ("upgrade failed" in low or "cannot upgrade" in low or "invalid request" in low or
            "server error" in low or "exception" in low):
            return False, "server_error"

        return False, "unknown_response"
    except Exception as e:
        session.setStatus(f"Failed to upgrade {unit_id} ({upgrade_type})")
        return False, "exception"

async def wait_for_upgrade_completion(session, city_id, position, tab, label=None):
    prefix = "{}: ".format(label) if label else ""
    first_check = True
    logged_duration = False
    while True:
        html = await session.get(city_url + str(city_id))
        action_request = getActionRequestFromHTML(html)
        response = await getWorkshopTab(session, city_id, position, action_request, tab)

        try:
            data = json.loads(response, strict=False)
            template_data = next((b[1] for b in data if isinstance(b, list) and b[0] == "updateTemplateData"), None)
            if template_data:
                # Check for building upgrade in progress
                if template_data.get("buildingInProgress"):
                    end_time = int(template_data["buildingInProgress"].get("endTime", 0))
                    current_time = int(template_data.get("currentdate", int(time.time())))
                    seconds_left = max(0, end_time - current_time)
                    mins = seconds_left // 60
                    hours = mins // 60
                    if not logged_duration:
                        logged_duration = True
                    session.setStatus(f"{prefix}Workshop upgrade in progress (~{mins}m)...")
                    await asyncio.sleep(min(300, seconds_left))
                    continue
                # Check for unit/ship upgrade in progress
                if template_data.get("inProgress"):
                    end_time = int(template_data["inProgress"].get("endTime", 0))
                    current_time = int(template_data.get("currentdate", int(time.time())))
                    seconds_left = max(0, end_time - current_time)
                    mins = seconds_left // 60
                    hours = mins // 60
                    if not logged_duration:
                        logged_duration = True
                    session.setStatus(f"{prefix}Upgrade in progress (~{mins}m)...")
                    await asyncio.sleep(min(300, seconds_left))
                    continue
        except Exception:
            session.setStatus("Error checking upgrade/building progress")

        break

async def wait_for_upgrade_start(session, city_id, position, tab):
    session.setStatus("Waiting for upgrade to start...")
    max_attempts = 30  # ~30 seconds with 1-second sleeps
    attempts = 0
    while attempts < max_attempts:
        html = await session.get(city_url + str(city_id))
        action_request = getActionRequestFromHTML(html)
        response = await getWorkshopTab(session, city_id, position, action_request, tab)

        try:
            data = json.loads(response, strict=False)
            template_data = next((b[1] for b in data if isinstance(b, list) and b[0] == "updateTemplateData"), None)
            if template_data and template_data.get("inProgress"):
                return
        except Exception:
            pass

        await asyncio.sleep(1)
        attempts += 1

from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.taskConfig import asId, asInt, getCityById, requireOwnCity
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
)

TABS = ("tabUnits", "tabShips")
MAX_UPGRADE_LEVEL = 25


async def workshop_tab_data(session, city_id, position, tab):
    """The workshop tab's template data ("completeData", "unitDetails", "inProgress"), or None"""
    html = await session.get(city_url + str(city_id))
    response = await getWorkshopTab(session, city_id, position, getActionRequestFromHTML(html), tab)
    try:
        data = json.loads(response, strict=False)
    except Exception:
        return None
    return next((b[1] for b in data if isinstance(b, list) and b[0] == "updateTemplateData"), None)


async def find_workshop(session, city_id):
    """The city and its workshop (a "position" entry, with "position" and "level"), or None"""
    city = await getCityById(session, city_id)
    workshop = next((b for b in city["position"] if b.get("building") == "workshop"), None)
    return city, workshop


async def workshop_upgrades(session, city_id, position, tabs=TABS):
    """What the workshop can upgrade, from the game
    Returns
    -------
    upgrades : dict
        {unit id: {"tab", "name", "types": {upgrade type: {"level", "desc"}}}}
    """
    upgrades = {}
    for tab in tabs:
        data = await workshop_tab_data(session, city_id, position, tab) or {}
        names = data.get("unitDetails")
        if not isinstance(names, dict):
            names = {}
        complete = data.get("completeData")
        if not isinstance(complete, dict):
            continue
        for unit_id, types in complete.items():
            if not isinstance(types, dict):
                continue
            unit_info = names.get(str(unit_id))
            upgrades[str(unit_id)] = {
                "tab": tab,
                "name": unit_info.get("unitName", "Unit {}".format(unit_id)) if isinstance(unit_info, dict) else "Unit {}".format(unit_id),
                "types": {
                    upgrade_type: {
                        "level": int(upgrade.get("currentLevel", {}).get("upgradeLevel", 0)),
                        "desc": upgrade.get("upgradeTypeDesc", upgrade_type),
                    }
                    for upgrade_type, upgrade in types.items()
                    if isinstance(upgrade, dict)
                },
            }
    return upgrades


def job_from_saved(job):
    """A job as {"city_id", "upgrades": [{"unitId", "upgradeType", "target"}]}; an older
    menu saved every single level to upgrade in "tasks", with the city's name and workshop"""
    if not isinstance(job, dict) or "tasks" not in job:
        return job
    tasks = job.get("tasks")
    if not isinstance(tasks, (list, tuple)):
        raise ValueError("tasks must be a list, got {!r}".format(tasks))
    targets = {}
    for step in tasks:
        if not isinstance(step, dict) or "unitId" not in step or "upgradeType" not in step or "to" not in step:
            raise ValueError("invalid saved task entry: {!r}".format(step))
        to_lvl = asInt(step["to"], "to", minimum=1)
        key = (str(step["unitId"]), step["upgradeType"])
        targets[key] = max(targets.get(key, 0), to_lvl)
    return {
        "city_id": job.get("city_id"),
        "upgrades": [{"unitId": unit_id, "upgradeType": upgrade_type, "target": target}
                     for (unit_id, upgrade_type), target in targets.items()],
    }


async def prepare_UpgradeUnits(session, jobs):
    """Checks the config of an UpgradeUnits task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    jobs : list
        [{"city_id": city id, "upgrades": [{"unitId": unit id, "upgradeType": "offensive" or
        "defensive", "target": level}, ...]}, ...]

    Returns
    -------
    config : dict
    """
    usage = '{"city_id": ..., "upgrades": [{"unitId": ..., "upgradeType": "offensive", "target": ...}]}'
    if not isinstance(jobs, (list, tuple)) or not jobs:
        raise ValueError("jobs must be a list of {}, got {!r}".format(usage, jobs))
    checked = []
    cities_seen = {}
    pending = False
    for i, job in enumerate(jobs):
        name = "jobs[{}]".format(i)
        job = job_from_saved(job)
        if not isinstance(job, dict):
            raise ValueError("{} must be {}, got {!r}".format(name, usage, job))
        city_id = await requireOwnCity(session, job.get("city_id"), name + ".city_id")
        if city_id in cities_seen:
            raise ValueError("{}.city_id {} is already in jobs[{}]".format(name, city_id, cities_seen[city_id]))
        cities_seen[city_id] = i
        upgrades = job.get("upgrades")
        if not isinstance(upgrades, (list, tuple)) or not upgrades:
            raise ValueError(
                '{}.upgrades must be a list of {{"unitId": ..., "upgradeType": "offensive", "target": ...}}, got {!r}'.format(name, upgrades)
            )
        city, workshop = await find_workshop(session, city_id)
        city_name = city["name"]
        if workshop is None:
            raise ValueError("{}.city_id {}: {} has no workshop".format(name, city_id, city_name))
        max_level = min(MAX_UPGRADE_LEVEL, int(workshop.get("level") or 0))
        available = await workshop_upgrades(session, city_id, workshop["position"])

        checked_upgrades = []
        for j, upgrade in enumerate(upgrades):
            up_name = "{}.upgrades[{}]".format(name, j)
            if not isinstance(upgrade, dict):
                raise ValueError('{} must be {{"unitId": ..., "upgradeType": ..., "target": ...}}, got {!r}'.format(up_name, upgrade))
            unit_id = asId(upgrade.get("unitId"), up_name + ".unitId")
            if unit_id not in available:
                units = ", ".join("{} = {}".format(uid, unit["name"]) for uid, unit in available.items())
                raise ValueError("{}.unitId {} cannot be upgraded in the workshop of {}. Units: {}".format(up_name, unit_id, city_name, units))
            unit = available[unit_id]
            upgrade_type = str(upgrade.get("upgradeType", "")).strip().lower()
            if upgrade_type not in unit["types"]:
                raise ValueError("{}.upgradeType must be {}, got {!r}".format(
                    up_name, " or ".join(unit["types"]), upgrade.get("upgradeType")))
            target = asInt(upgrade.get("target"), up_name + ".target", minimum=1)
            if target > max_level:
                raise ValueError("{}.target {} is above what the workshop of {} allows: {} (workshop level {}, at most {})".format(
                    up_name, target, city_name, max_level, workshop.get("level"), MAX_UPGRADE_LEVEL))
            if unit["types"][upgrade_type]["level"] < target:
                pending = True
            checked_upgrades.append({"unitId": unit_id, "upgradeType": upgrade_type, "target": target})
        checked.append({"city_id": city_id, "upgrades": checked_upgrades})

    if not pending:
        raise ValueError("every upgrade is already at its target level")
    return {"jobs": checked}


async def run_city_upgrades(session, city_id, upgrades):
    """Takes each upgrade of one city's workshop to its target level, one level at a time"""
    city, workshop = await find_workshop(session, city_id)
    city_name = city["name"]
    if workshop is None:
        session.setStatus("{}: no workshop".format(city_name))
        await sendToBot(session, "Upgrade aborted in city {}: it has no workshop.".format(city_name))
        return
    position = workshop["position"]
    available = await workshop_upgrades(session, city_id, position)
    # the workshop does one upgrade at a time across both tabs (units and ships)
    pending = list(upgrades)
    while pending:
        upgrade = pending[0]
        unit_id, upgrade_type, target = str(upgrade["unitId"]), upgrade["upgradeType"], int(upgrade["target"])
        if unit_id not in available or upgrade_type not in available[unit_id]["types"]:
            session.setStatus("{}: unit {} cannot be upgraded".format(city_name, unit_id))
            await sendToBot(session, "Upgrade aborted in city {}: the workshop cannot upgrade unit {} ({}).".format(city_name, unit_id, upgrade_type))
            return
        tab = available[unit_id]["tab"]
        for t in TABS:
            await wait_for_upgrade_completion(session, city_id, position, t, label=city_name)

        # the level is read from the game each time, so a relaunched task goes on where it was
        available.update(await workshop_upgrades(session, city_id, position, tabs=(tab,)))
        unit = available[unit_id]
        level = unit["types"][upgrade_type]["level"]
        if level >= target:
            pending.pop(0)
            continue

        html = await session.get(city_url + str(city_id))
        action_request = getActionRequestFromHTML(html)
        desc = unit["types"][upgrade_type]["desc"]
        session.setStatus("{}: upgrading {} ({}) {}→{}, target {}".format(city_name, unit["name"], desc, level, level + 1, target))
        success, error = await send_upgrade_request(session, city_id, position, unit_id, upgrade_type, action_request, tab)
        if not success:
            if error in ("insufficient_resources", "insufficient_workshop_level", "feedback"):
                session.setStatus("{}: upgrade aborted: {}".format(city_name, error))
                try:
                    await sendToBot(session, f"Upgrade aborted in city {city_name}: {error} for {unit['name']} ({desc}).")
                except Exception:
                    session.setStatus("Failed to send Telegram notification")
                return
            await asyncio.sleep(60)
        else:
            await wait_for_upgrade_start(session, city_id, position, tab)

    session.setStatus("{}: all workshop upgrades completed @{}".format(city_name, getDateTime()))


@task("UpgradeUnits", prepare=prepare_UpgradeUnits)
async def execute_sequential_upgrades(session, jobs):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    jobs : list
        [{"city_id", "upgrades": [{"unitId", "upgradeType", "target"}]}]; the task reads
        the workshop and the current levels from the game
    """
    jobs = [job_from_saved(job) for job in jobs]
    plural = "city" if len(jobs) == 1 else "cities"
    info = f"Workshop upgrade: {len(jobs)} {plural} queued"
    setInfoSignal(session, info)
    results = await asyncio.gather(
        *(
            run_city_upgrades(session, job["city_id"], job["upgrades"])
            for job in jobs
        ),
        return_exceptions=True,
    )
    errors = [r for r in results if isinstance(r, BaseException)]
    for err in errors:
        if isinstance(err, asyncio.CancelledError):
            raise err
    if errors:
        raise errors[0]


async def _collect_workshop_tasks(session, workshop, filter_type):
    """Fetch available upgrade tasks for a single workshop city & tab."""
    city_id = workshop["city_id"]
    position = workshop["position"]
    action_request = workshop["action_request"]
    workshop_level = int(workshop.get("level") or 0)
    response = await getWorkshopTab(session, city_id, position, action_request, filter_type)

    try:
        data = json.loads(response, strict=False)
    except Exception:
        return None, "Could not parse workshop data from the game."

    template_data = next(
        (b[1] for b in data if isinstance(b, list) and b[0] == "updateTemplateData"),
        None,
    )
    if not template_data:
        return None, "Workshop data unavailable."

    complete_data = template_data.get("completeData")
    if not isinstance(complete_data, dict):
        complete_data = {}
    unit_details = template_data.get("unitDetails")
    if not isinstance(unit_details, dict):
        unit_details = {}

    max_target_level = min(MAX_UPGRADE_LEVEL, workshop_level)
    tasks = []
    for unit_id, upgrades in complete_data.items():
        if not isinstance(upgrades, dict):
            continue
        unit_info = unit_details.get(str(unit_id))
        unit_name = (
            unit_info.get("unitName", f"Unit {unit_id}")
            if isinstance(unit_info, dict)
            else f"Unit {unit_id}"
        )

        for upgrade_type, upgrade in upgrades.items():
            if not isinstance(upgrade, dict):
                continue

            cur = upgrade.get("currentLevel", {})
            nxt = upgrade.get("nextLevel", {})
            current_level = int(cur.get("upgradeLevel", 0))
            if max_target_level <= current_level:
                continue

            tasks.append({
                "city_id": str(city_id),
                "city_name": workshop["name"],
                "workshop_level": workshop_level,
                "max_target_level": max_target_level,
                "unit": unit_name,
                "type": upgrade.get("upgradeTypeDesc", upgrade_type),
                "from": current_level,
                "to": int(nxt.get("upgradeLevel", 0)),
                "effect_from": int(cur.get("upgradeEffect", 0)),
                "effect_to": int(nxt.get("upgradeEffect", 0)),
                "gold": str(nxt.get("goldCosts", "0")),
                "crystal": str(nxt.get("crystalCosts", "0")),
                "duration": nxt.get("duration", "?"),
                "unitId": str(unit_id),
                "upgradeType": upgrade_type,
            })
    return tasks, None


@configurator
async def UpgradeUnits(session, event, stdin_fd, predetermined_input):
    cities_ids, cities_info = await getIdsOfCities(session)

    workshops = []
    for city_id in cities_ids:
        html = await session.get(city_url + str(city_id))
        action_request = getActionRequestFromHTML(html)
        city_data = getCity(html)
        for building in city_data.get("position", []):
            if building.get("building") == "workshop":
                raw_name = cities_info.get(
                    city_id, cities_info.get(str(city_id), {})
                ).get("name", str(city_id))
                workshops.append({
                    "city_id": str(city_id),
                    "position": building.get("position"),
                    "level": int(building.get("level") or 0),
                    "action_request": action_request,
                    "name": decodeUnicodeEscape(raw_name),
                })
                break

    if not workshops:
        await tui_message(
            "Upgrade Units", "No workshop found in any city.", level="warning"
        )
        return None

    workshop_choices = [
        (w["city_id"], f"{w['name']} (Workshop Lv.{w.get('level', 0)})")
        for w in workshops
    ]

    stage1 = await tui_form(
        "Upgrade Units",
        [
            Field(
                "cities",
                "Workshop cities",
                kind="multi_select",
                default=[workshops[0]["city_id"]] if len(workshops) == 1 else [],
                choices=workshop_choices,
                require_one=True,
                help_text="Select one or more cities with a workshop",
            ),
            Field(
                "unit_type",
                "Unit type",
                kind="select",
                default="tabUnits",
                choices=[
                    ("tabUnits", "Troops (Ground Army)"),
                    ("tabShips", "Ships (Fleet)"),
                ],
            ),
        ],
        subtitle="Select workshop cities and force type to upgrade",
        submit_label="Load Upgrades",
    )
    if stage1 is None:
        return None

    selected_ids = [str(cid) for cid in (stage1.get("cities") or [])]
    workshop_by_id = {w["city_id"]: w for w in workshops}
    selected_workshops = [
        workshop_by_id[cid] for cid in selected_ids if cid in workshop_by_id
    ]
    if not selected_workshops:
        return None

    filter_type = stage1["unit_type"]
    type_label = "Troops" if filter_type == "tabUnits" else "Ships"

    city_tasks = []
    fetch_errors = []
    for w in selected_workshops:
        tasks, err = await _collect_workshop_tasks(session, w, filter_type)
        if err:
            fetch_errors.append(f"{w['name']}: {err}")
            continue
        if tasks:
            city_tasks.append((w, tasks))

    if not city_tasks:
        if fetch_errors:
            await tui_message(
                "Upgrade Units",
                "\n".join(fetch_errors),
                level="error",
            )
        else:
            await tui_message(
                "Upgrade Units",
                "No upgrade options available in the selected cities "
                "(workshop level may be too low or upgrades maxed).",
                level="warning",
            )
        return None

    city_names_str = ", ".join(w["name"] for w in selected_workshops)
    breadcrumb = f"Cities: {city_names_str} | Type: {type_label}"

    target_fields = []
    field_task_map = []
    for w, tasks in city_tasks:
        sec_title = f"{w['name']} (Workshop Lv.{w['level']})"
        for t_idx, t in enumerate(tasks):
            current_level = int(t["from"])
            max_lvl = int(t["max_target_level"])
            key = f"target_{w['city_id']}_{t['unitId']}_{t['upgradeType']}"
            target_fields.append(
                Field(
                    key=key,
                    label=f"{t['unit']} ({t['type']}) [Lv.{current_level}]",
                    kind="int",
                    default=0,
                    min_val=0,
                    max_val=max_lvl,
                    section=sec_title if t_idx == 0 else None,
                    help_text=f"Target level ({current_level + 1}..{max_lvl}), or 0 to skip",
                    validator=(
                        lambda v, cur=current_level, mx=max_lvl: (
                            None
                            if v == 0 or (cur < v <= mx)
                            else f"Enter a level between {cur + 1} and {mx}, or 0 to skip."
                        )
                    ),
                )
            )
            field_task_map.append((key, w, t))

    targets_form = await tui_form(
        "Upgrade Units — Target Levels",
        target_fields,
        subtitle="Enter desired target level for each upgrade (0 to skip)",
        info=breadcrumb,
        submit_label="Review Plan",
    )
    if targets_form is None:
        return None

    jobs_by_city = {}
    queued_steps = []
    total_gold = 0
    total_crystal = 0

    for key, w, base_task in field_task_map:
        current_level = int(base_task["from"])
        max_lvl = int(base_task["max_target_level"])
        target_level = int(targets_form.get(key) or 0)
        if not (current_level < target_level <= max_lvl):
            continue

        levels = target_level - current_level
        try:
            cost_gold = int(
                base_task["gold"]
                .replace(",", "")
                .replace(".", "")
                .replace(" ", "")
                .replace("\xa0", "")
            )
        except Exception:
            cost_gold = 0
        try:
            cost_crystal = int(
                base_task["crystal"]
                .replace(",", "")
                .replace(".", "")
                .replace(" ", "")
                .replace("\xa0", "")
            )
        except Exception:
            cost_crystal = 0

        total_gold += cost_gold * levels
        total_crystal += cost_crystal * levels

        for n in range(levels):
            queued_steps.append(
                f"{w['name']} — {base_task['unit']} ({base_task['type']}): "
                f"Level {current_level + n} -> {current_level + n + 1}"
            )

        jobs_by_city.setdefault(w["city_id"], []).append({
            "unitId": str(base_task["unitId"]),
            "upgradeType": base_task["upgradeType"],
            "target": target_level,
        })

    jobs = [
        {"city_id": cid, "upgrades": ups}
        for cid, ups in jobs_by_city.items()
        if ups
    ]
    if not jobs:
        await tui_message(
            "Upgrade Units",
            "No upgrades selected. Nothing to do.",
            level="info",
        )
        return None

    summary_lines = ["The following individual upgrades will be queued:"]
    for idx, step in enumerate(queued_steps, start=1):
        summary_lines.append(f"  [{idx}] {step}")
    summary_lines.extend([
        "",
        "Total estimated cost for all requested upgrades:",
        f"  Gold:    {total_gold:,}",
        f"  Crystal: {total_crystal:,}",
        "",
        "Proceed with these upgrades?",
    ])

    confirmed = await tui_confirm(
        "Upgrade Units — Confirmation",
        "\n".join(summary_lines),
        info=breadcrumb,
        default=True,
    )
    if not confirmed:
        await tui_message(
            "Upgrade Units",
            "Operation cancelled by user.",
            level="info",
        )
        return None

    plural = "city" if len(jobs) == 1 else "cities"
    await tui_message(
        "Upgrade Units",
        f"Queued workshop upgrades for {len(jobs)} {plural}.",
        level="success",
    )

    return {
        "session": session,
        "jobs": jobs,
    }

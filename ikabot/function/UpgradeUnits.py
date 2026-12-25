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
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import *
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.varios import *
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
    tui_multi_select,
    tui_select,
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
                raw_name = cities_info.get(city_id, cities_info.get(str(city_id), {})).get("name", str(city_id))
                workshops.append({
                    "city_id": city_id,
                    "position": building.get("position"),
                    "level": int(building.get("level") or 0),
                    "action_request": action_request,
                    "name": decodeUnicodeEscape(raw_name),
                })
                break

    if not workshops:
        await tui_message("Upgrade Units", "No workshop found in any city.", level="warning")
        return None

    selected_workshops = workshops
    if len(workshops) > 1:
        workshop_choices = [
            (w, f"{w['name']} (Workshop Lv.{w.get('level', 0)})", False)
            for w in workshops
        ]
        selected_workshops = await tui_multi_select(
            "Upgrade Units — Select Cities",
            workshop_choices,
            subtitle="Select one or more cities with a workshop",
            allow_cancel=True,
            require_one=True,
            confirm_label="Continue",
        )
        if not selected_workshops:
            return None

    jobs = []
    for w in selected_workshops:
        job = await run_workshop_upgrade_interface(
            session,
            w["city_id"],
            w["name"],
            w["position"],
            w["action_request"],
            w.get("level", 0),
        )
        if job:
            jobs.append(job)

    if not jobs:
        return None

    plural = "city" if len(jobs) == 1 else "cities"
    await tui_message(
        "Upgrade Units",
        f"Queued workshop upgrades for {len(jobs)} {plural}.",
        level="success",
    )

    return {
        "session": session,
        "jobs": jobs
    }


async def run_workshop_upgrade_interface(session, city_id, city_name, position, action_request, workshop_level=0):
    workshop_level = int(workshop_level or 0)
    filter_type = await tui_select(
        f"Workshop — {city_name} (Lv.{workshop_level})",
        [
            ("tabUnits", "Units (Ground Army)"),
            ("tabShips", "Ships (Fleet)"),
        ],
        subtitle="What would you like to upgrade?",
        allow_cancel=True,
        cancel_label="Skip / Back",
    )
    if filter_type is None:
        return None

    response = await getWorkshopTab(session, city_id, position, action_request, filter_type)

    try:
        data = json.loads(response, strict=False)
    except Exception:
        await tui_message(
            f"Workshop — {city_name}",
            "Could not parse workshop data from the game.",
            level="error",
        )
        return None

    template_data = next((b[1] for b in data if isinstance(b, list) and b[0] == "updateTemplateData"), None)
    if not template_data:
        await tui_message(
            f"Workshop — {city_name}",
            "Workshop data unavailable.",
            level="error",
        )
        return None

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
                "unit": unit_name,
                "type": upgrade.get("upgradeTypeDesc", upgrade_type),
                "from": current_level,
                "to": int(nxt.get("upgradeLevel", 0)),
                "effect_from": int(cur.get("upgradeEffect", 0)),
                "effect_to": int(nxt.get("upgradeEffect", 0)),
                "gold": str(nxt.get("goldCosts", "0")),
                "crystal": str(nxt.get("crystalCosts", "0")),
                "duration": nxt.get("duration", "?"),
                "unitId": unit_id,
                "upgradeType": upgrade_type
            })

    if not tasks:
        await tui_message(
            f"Workshop — {city_name}",
            "No upgrade options available in this city (workshop level may be too low or upgrades maxed).",
            level="warning",
        )
        return None

    task_choices = [
        (
            idx,
            f"{t['unit']} ({t['type']}) — Lv.{t['from']} (max Lv.{max_target_level})",
            False,
        )
        for idx, t in enumerate(tasks)
    ]
    selected_indices = await tui_multi_select(
        f"Workshop — {city_name} (Lv.{workshop_level})",
        task_choices,
        subtitle="Select the unit/ship upgrades to queue",
        allow_cancel=True,
        require_one=True,
        confirm_label="Set Targets",
    )
    if not selected_indices:
        return None

    selected_tasks = [tasks[idx] for idx in selected_indices]

    target_fields = []
    for idx, t in enumerate(selected_tasks):
        current_level = int(t["from"])
        target_fields.append(
            Field(
                key=f"target_{idx}",
                label=f"{t['unit']} ({t['type']}) [Lv.{current_level}]",
                kind="int",
                default=min(current_level + 1, max_target_level),
                min_val=0,
                max_val=max_target_level,
                help_text=f"Target level ({current_level + 1}..{max_target_level}), or 0 to skip",
                validator=(
                    lambda v, cur=current_level, mx=max_target_level: (
                        None
                        if v == 0 or (cur < v <= mx)
                        else f"Enter a level between {cur + 1} and {mx}, or 0 to skip."
                    )
                ),
            )
        )

    targets_form = await tui_form(
        f"Workshop — {city_name} Target Levels",
        target_fields,
        subtitle=f"Workshop Lv.{workshop_level} — Choose desired target level for each upgrade (0 to skip)",
        submit_label="Review Plan",
    )
    if targets_form is None:
        return None

    upgrade_levels = {}
    for idx, t in enumerate(selected_tasks):
        current_level = int(t["from"])
        target_level = int(targets_form.get(f"target_{idx}") or 0)
        if current_level < target_level <= max_target_level:
            upgrade_levels[idx] = target_level - current_level

    queued_tasks = []
    total_gold = 0
    total_crystal = 0

    for idx, base_task in enumerate(selected_tasks):
        levels = upgrade_levels.get(idx, 0)
        if levels <= 0:
            continue

        try:
            cost_gold = int(base_task['gold'].replace(',', '').replace('.', '').replace(' ', '').replace('\xa0', ''))
        except Exception:
            cost_gold = 0
        try:
            cost_crystal = int(base_task['crystal'].replace(',', '').replace('.', '').replace(' ', '').replace('\xa0', ''))
        except Exception:
            cost_crystal = 0

        total_gold += cost_gold * levels
        total_crystal += cost_crystal * levels

        current_level = int(base_task['from'])
        effect_step = int(base_task.get('effect_to', 0)) - int(base_task.get('effect_from', 0))
        for n in range(levels):
            new_task = base_task.copy()
            new_task['from'] = str(current_level + n)
            new_task['to'] = str(current_level + n + 1)
            new_task['effect_from'] = str(int(base_task.get('effect_from', 0)) + effect_step * n)
            new_task['effect_to'] = str(int(base_task.get('effect_from', 0)) + effect_step * (n + 1))
            queued_tasks.append(new_task)

    base_tasks = selected_tasks
    selected_tasks = queued_tasks

    if not selected_tasks:
        await tui_message(
            f"Workshop — {city_name}",
            "No upgrades selected after target evaluation. Nothing to do.",
            level="info",
        )
        return None

    summary_lines = ["The following individual upgrades will be queued:"]
    for i, t in enumerate(selected_tasks, start=1):
        summary_lines.append(
            f"  [{i}] {t['unit']} ({t['type']}): Level {t.get('from', '?')} -> {t.get('to', '?')}"
        )
    summary_lines.extend([
        "",
        "Total estimated cost for all requested upgrades:",
        f"  Gold:    {total_gold:,}",
        f"  Crystal: {total_crystal:,}",
        "",
        "Proceed with these upgrades?",
    ])

    confirmed = await tui_confirm(
        f"Workshop — {city_name} Confirmation",
        "\n".join(summary_lines),
        default=True,
    )
    if not confirmed:
        await tui_message(
            f"Workshop — {city_name}",
            "Operation cancelled by user.",
            level="info",
        )
        return None

    # the task reads the workshop and the current levels again: the config only holds the targets
    return {
        "city_id": city_id,
        "upgrades": [
            {"unitId": str(t["unitId"]), "upgradeType": t["upgradeType"], "target": int(t["from"]) + upgrade_levels[idx]}
            for idx, t in enumerate(base_tasks)
            if upgrade_levels.get(idx, 0) > 0
        ],
    }

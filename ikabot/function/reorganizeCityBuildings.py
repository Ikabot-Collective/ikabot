#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import random
from collections import defaultdict

from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import chooseCity, ignoreCities
from ikabot.helpers.tui import tui_confirm, tui_message, tui_select


# palace and palaceColony occupy the same logical role — treat as equivalent
_GOVERNMENT_BUILDINGS = {'palace', 'palaceColony'}


def _normalize(building):
    return 'government' if building in _GOVERNMENT_BUILDINGS else building


def _compute_moves(template_city, target_city):
    """
    Returns a list of (from_pos, to_pos) swaps that transform the target
    city's building layout to match the template city's layout.
    Buildings that exist in the template but not in the target are skipped.
    """
    # Group template positions by normalized building type (sorted)
    template_by_type = defaultdict(list)
    for slot in template_city['position']:
        if slot['building'] != 'empty':
            template_by_type[_normalize(slot['building'])].append(slot['position'])
    for k in template_by_type:
        template_by_type[k].sort()

    # Group target positions by normalized building type (sorted)
    target_by_type = defaultdict(list)
    for slot in target_city['position']:
        if slot['building'] != 'empty':
            target_by_type[_normalize(slot['building'])].append(slot['position'])
    for k in target_by_type:
        target_by_type[k].sort()

    # Build assignment: desired_pos → original_pos
    # "the building originally at original_pos should end up at desired_pos"
    assignment = {}
    for btype, template_positions in template_by_type.items():
        available = target_by_type.get(btype, [])
        for i, desired_pos in enumerate(template_positions):
            if i >= len(available):
                break
            original_pos = available[i]
            if original_pos != desired_pos:
                assignment[desired_pos] = original_pos

    if not assignment:
        return []

    # Track current position of each building being relocated
    # key: original_pos, value: current_pos (changes as swaps are applied)
    tracker = {orig: orig for orig in assignment.values()}
    reverse_tracker = {v: k for k, v in tracker.items()}

    moves = []
    for desired_pos, original_pos in assignment.items():
        current = tracker[original_pos]
        if current == desired_pos:
            continue

        moves.append((current, desired_pos))

        # Update tracker to reflect the swap
        displaced_original = reverse_tracker.get(desired_pos)
        tracker[original_pos] = desired_pos
        reverse_tracker[desired_pos] = original_pos
        if desired_pos in reverse_tracker:
            reverse_tracker.pop(current, None)
        if displaced_original is not None:
            tracker[displaced_original] = current
            reverse_tracker[current] = displaced_original

    return moves


def _slot_label(slot):
    if slot["building"] == "empty":
        return f"Pos {slot['position']:>2} | empty ({slot.get('type', '?')})"
    return f"Pos {slot['position']:>2} | {slot['name']} (lv {slot.get('level', 0)})"


async def _apply_moves(session, city_id, moves):
    # Open the reorganization dialog (mimics clicking the button in-game)
    dialog_params = (
        'view=saveCityBuildingsPositions'
        '&cityId={city_id}'
        '&backgroundView=city'
        '&currentCityId={city_id}'
        '&actionRequest={actionRequest}'
        '&ajax=1'
    ).format(city_id=city_id, actionRequest=actionRequest)
    await session.post(dialog_params, noIndex=True)

    # Simulate time spent looking at the layout before dragging
    await asyncio.sleep(random.uniform(2.0, 5.0))

    # Simulate drag-and-drop: ~1–3 s per move
    await asyncio.sleep(random.uniform(1.0, 3.0) * len(moves))

    params = {
        'action': 'SaveBuildingPositions',
        'backgroundView': 'city',
        'currentCityId': city_id,
        'templateView': 'saveCityBuildingsPositions',
        'actionRequest': actionRequest,
        'ajax': '1',
        'cityId': city_id,
    }
    for i, (from_pos, to_pos) in enumerate(moves):
        params['moves[{}][from]'.format(i)] = from_pos
        params['moves[{}][to]'.format(i)] = to_pos

    await session.post(params=params, noIndex=True)


@configurator
async def reorganizeCityBuildings(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd : int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    mode = await tui_select(
        "Reorganize City Buildings",
        [
            ("template", "Copy layout from a template city to target cities"),
            ("swap", "Swap two building slots in a single city"),
        ],
        subtitle="Select reorganization mode",
        allow_cancel=True,
        cancel_label="Back",
    )
    if mode is None:
        return None

    if mode == "swap":
        city = await chooseCity(
            session,
            title="Reorganize Buildings — Select City",
            allow_none=True,
        )
        if city is None:
            return None

        source_choices = [
            (slot["position"], _slot_label(slot))
            for slot in city["position"]
            if slot["building"] != "empty"
        ]
        if not source_choices:
            await tui_message(
                "Reorganize City Buildings",
                f"No buildings found in {city['cityName']}.",
                level="warning",
            )
            return None

        from_pos = await tui_select(
            f"Reorganize {city['cityName']} — Source Building",
            source_choices,
            subtitle="Select the building slot to move",
            allow_cancel=True,
            cancel_label="Cancel",
        )
        if from_pos is None:
            return None

        from_slot = next(s for s in city["position"] if s["position"] == from_pos)
        target_choices = [
            (slot["position"], _slot_label(slot))
            for slot in city["position"]
            if slot["position"] != from_pos
        ]
        to_pos = await tui_select(
            f"Reorganize {city['cityName']} — Target Slot",
            target_choices,
            subtitle=f"Moving: {_slot_label(from_slot)}",
            allow_cancel=True,
            cancel_label="Cancel",
        )
        if to_pos is None:
            return None

        to_slot = next(s for s in city["position"] if s["position"] == to_pos)
        confirmed = await tui_confirm(
            "Confirm Building Swap",
            f"Swap these two slots in {city['cityName']}?",
            default=True,
            info=f"  From: {_slot_label(from_slot)}\n  To:   {_slot_label(to_slot)}",
        )
        if not confirmed:
            return None

        await _apply_moves(session, city["id"], [(from_pos, to_pos)])
        await tui_message(
            "Reorganization Complete",
            f"{city['cityName']}: swapped position {from_pos} with position {to_pos}.",
            level="success",
        )
        return None

    template_city = await chooseCity(
        session,
        title="Reorganize Buildings — Select Template City",
        allow_none=True,
    )
    if template_city is None:
        return None

    selected_res = await ignoreCities(
        session,
        msg="Toggle cities to IGNORE; remaining cities will be reorganized to match the template.",
        title="Reorganize Buildings — Select Target Cities",
        allow_none=True,
    )
    if selected_res is None:
        return None
    target_city_ids, _ = selected_res

    target_ids = [
        cid for cid in target_city_ids if str(cid) != str(template_city['id'])
    ]
    if not target_ids:
        await tui_message(
            "Reorganize City Buildings",
            "No target cities selected (other than the template city).",
            level="warning",
        )
        return None

    plan = []
    plan_lines = []
    for city_id in target_ids:
        html = await session.get(city_url + str(city_id))
        target_city = getCity(html)
        moves = _compute_moves(template_city, target_city)
        plan.append((city_id, target_city, moves))
        if not moves:
            plan_lines.append(
                f"  - {target_city['cityName']}: layout already matches template"
            )
        else:
            moves_str = ", ".join(f"{f}->{t}" for f, t in moves)
            plan_lines.append(
                f"  - {target_city['cityName']}: {len(moves)} move(s) ({moves_str})"
            )

    actionable = [(cid, tc, m) for cid, tc, m in plan if m]
    plan_text = f"Template: {template_city['cityName']}\n\n" + "\n".join(plan_lines)
    if not actionable:
        await tui_message(
            "Reorganize City Buildings",
            plan_text + "\n\nNo changes needed.",
            level="info",
        )
        return None

    confirmed = await tui_confirm(
        "Confirm Reorganization Plan",
        f"Apply building moves to {len(actionable)} city/cities?",
        default=True,
        info=plan_text,
    )
    if not confirmed:
        return None

    result_lines = []
    for idx, (city_id, target_city, moves) in enumerate(actionable):
        await _apply_moves(session, city_id, moves)
        result_lines.append(
            f"  - {target_city['cityName']}: reorganized with {len(moves)} move(s)"
        )
        # Pause between cities to avoid looking like a bot
        if idx < len(actionable) - 1:
            await asyncio.sleep(random.uniform(3.0, 7.0))

    await tui_message(
        "Reorganization Complete",
        "\n".join(result_lines),
        level="success",
    )
    return None

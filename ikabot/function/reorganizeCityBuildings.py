#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import random
from collections import defaultdict

from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.getJson import getCity
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.tui import Field, tui_confirm, tui_form, tui_message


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


def _city_display(city, meta=None):
    name = (
        city.get("cityName")
        or city.get("name")
        or (meta or {}).get("name")
        or str(city.get("id", ""))
    )
    coords = ""
    if meta and meta.get("coords"):
        coords = str(meta["coords"]).strip()
    elif city.get("x") not in (None, "") and city.get("y") not in (None, ""):
        coords = f"[{city['x']}:{city['y']}]"
    elif city.get("islandXCoord") not in (None, "") and city.get("islandYCoord") not in (None, ""):
        coords = f"[{city['islandXCoord']}:{city['islandYCoord']}]"
    return f"{name} {coords}" if coords else name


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
    ids, cities = await getIdsOfCities(session)
    if not ids:
        await tui_message("Reorganize City Buildings", "No cities found.", level="warning")
        return None
    city_opts = format_city_choices(ids, cities)
    default_mode = "template" if len(ids) > 1 else "swap"

    def _stage1_info(values):
        mode = values.get("mode")
        if mode == "swap":
            cid = str(values.get("swap_city") or "")
            disp = _city_display(cities.get(cid, {"id": cid}), cities.get(cid))
            return f"Mode: Swap Two Slots | City: {disp}"
        tpl_id = str(values.get("template_city") or "")
        disp = _city_display(cities.get(tpl_id, {"id": tpl_id}), cities.get(tpl_id))
        targets = [str(c) for c in (values.get("target_cities") or []) if str(c) != tpl_id]
        if len(ids) < 2:
            return f"Mode: Copy Template Layout | Template: {disp} (need >= 2 cities)"
        return f"Mode: Copy Template Layout | Template: {disp} | Targets: {len(targets)} city/cities"

    mode_choices = [("swap", "Swap two building slots in a single city")]
    if len(ids) >= 2:
        mode_choices.insert(0, ("template", "Copy layout from a template city to target cities"))

    stage1 = await tui_form(
        "Reorganize City Buildings",
        [
            Field(
                "mode",
                "Mode",
                kind="select",
                default=default_mode,
                choices=mode_choices,
            ),
            Field(
                "swap_city",
                "City",
                kind="select",
                default=city_opts[0][0],
                choices=city_opts,
                indent=2,
                section="Swap Two Slots",
                visible_when=lambda v: v.get("mode") == "swap",
            ),
            Field(
                "template_city",
                "Template city",
                kind="select",
                default=city_opts[0][0],
                choices=city_opts,
                indent=2,
                section="Copy Template Layout",
                visible_when=lambda v: v.get("mode") == "template",
            ),
            Field(
                "target_cities",
                "Target cities",
                kind="multi_select",
                default=[str(cid) for cid in ids],
                choices_fn=lambda v: [
                    (cid, lbl)
                    for cid, lbl in city_opts
                    if str(cid) != str(v.get("template_city"))
                ],
                require_one=True,
                indent=2,
                visible_when=lambda v: v.get("mode") == "template",
                help_text="Toggle target cities with [Space] (template city excluded automatically)",
            ),
        ],
        subtitle="Choose reorganization mode and target city/cities",
        info_fn=_stage1_info,
        submit_label="Continue",
    )
    if stage1 is None:
        return None

    mode = stage1["mode"]

    if mode == "swap":
        swap_cid = str(stage1["swap_city"])
        html = await session.get(city_url + swap_cid)
        city = getCity(html)
        city_disp = _city_display(city, cities.get(swap_cid))

        if len(city["position"]) < 2:
            await tui_message(
                "Reorganize City Buildings",
                f"{city_disp} has fewer than 2 building slots to swap.",
                level="warning",
            )
            return None

        source_choices = [
            (slot["position"], _slot_label(slot))
            for slot in city["position"]
            if slot["building"] != "empty"
        ]
        if not source_choices:
            await tui_message(
                "Reorganize City Buildings",
                f"No buildings found in {city_disp}.",
                level="warning",
            )
            return None

        slot_by_pos = {slot["position"]: slot for slot in city["position"]}
        breadcrumb = f"Mode: Swap Two Slots | City: {city_disp}"

        def _swap_info(values):
            f_slot = slot_by_pos.get(values.get("from_pos"))
            t_slot = slot_by_pos.get(values.get("to_pos"))
            lines = [breadcrumb]
            if f_slot is not None and t_slot is not None:
                lines.append(f"  From: {_slot_label(f_slot)}")
                lines.append(f"  To:   {_slot_label(t_slot)}")
            return "\n".join(lines)

        swap_form = await tui_form(
            f"Reorganize {city['cityName']} — Swap Slots",
            [
                Field(
                    "from_pos",
                    "Source building",
                    kind="select",
                    default=source_choices[0][0],
                    choices=source_choices,
                    help_text="Building slot to move",
                ),
                Field(
                    "to_pos",
                    "Target slot",
                    kind="select",
                    choices_fn=lambda v: [
                        (slot["position"], _slot_label(slot))
                        for slot in city["position"]
                        if slot["position"] != v.get("from_pos")
                    ],
                    help_text="Destination slot to swap with",
                ),
            ],
            subtitle="Select the source building and target slot to swap",
            info_fn=_swap_info,
            submit_label="Continue",
        )
        if swap_form is None:
            return None

        from_pos = swap_form["from_pos"]
        to_pos = swap_form["to_pos"]
        if from_pos is None or to_pos is None or from_pos == to_pos:
            return None

        from_slot = slot_by_pos[from_pos]
        to_slot = slot_by_pos[to_pos]
        confirmed = await tui_confirm(
            "Confirm Building Swap",
            f"Swap these two slots in {city['cityName']}?",
            default=True,
            info=(
                f"{breadcrumb}\n"
                f"  From: {_slot_label(from_slot)}\n"
                f"  To:   {_slot_label(to_slot)}"
            ),
        )
        if not confirmed:
            return None

        await _apply_moves(session, city["id"], [(from_pos, to_pos)])
        await tui_message(
            "Reorganization Complete",
            f"{city_disp}: swapped position {from_pos} with position {to_pos}.",
            level="success",
        )
        return None

    template_cid = str(stage1["template_city"])
    target_ids = [
        str(cid) for cid in (stage1.get("target_cities") or []) if str(cid) != template_cid
    ]
    if not target_ids:
        await tui_message(
            "Reorganize City Buildings",
            "No target cities selected (other than the template city).",
            level="warning",
        )
        return None

    template_html = await session.get(city_url + template_cid)
    template_city = getCity(template_html)
    template_disp = _city_display(template_city, cities.get(template_cid))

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
    breadcrumb = (
        f"Mode: Copy Template Layout | Template: {template_disp} | "
        f"Targets: {len(target_ids)} city/cities"
    )
    plan_body = "\n".join(plan_lines)
    if not actionable:
        await tui_message(
            "Reorganize City Buildings",
            f"{breadcrumb}\n\n{plan_body}\n\nNo changes needed.",
            level="info",
        )
        return None

    confirmed = await tui_confirm(
        "Confirm Reorganization Plan",
        f"Apply building moves to {len(actionable)} city/cities?\n\n{plan_body}",
        default=True,
        info=breadcrumb,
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
        f"{breadcrumb}\n\n" + "\n".join(result_lines),
        level="success",
    )
    return None

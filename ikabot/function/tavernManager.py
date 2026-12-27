#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import sys
import time
import json
import re
import traceback
from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import bcolors
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.process import set_child_mode
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.tui import (
    Field,
    tui_form,
    tui_message,
    tui_view,
)
from ikabot.helpers.varios import *

SATISFACTION_BUFFER = 5


class TavernManager:
    def __init__(self, session, notification_mode=3):
        self.session = session
        self.notification_mode = notification_mode
        self._cache = {}

    async def _get_tavern_data(self, city, tavern, force_refresh=False):
        city_id = city['id']
        if not force_refresh and city_id in self._cache:
            return self._cache[city_id]

        building_position = tavern['position']
        tavern_params = {
            'view': 'tavern',
            'cityId': city_id,
            'position': building_position,
            'backgroundView': 'city',
            'currentCityId': city_id,
            'ajax': '1',
        }
        tavern_response = await self.session.post(params=tavern_params)

        try:
            response_data = json.loads(tavern_response)
        except (json.JSONDecodeError, ValueError):
            return None

        current_level = 0
        action_code = None
        consumption_values = []
        sat_per_wine = []

        for item in response_data:
            if not isinstance(item, list) or len(item) < 2:
                continue

            if item[0] == "changeView" and isinstance(item[1], list) and len(item[1]) >= 2:
                tavern_html = item[1][1]
                dropdown_pattern = re.findall(
                    r'<option[^>]*value="(\d+)"[^>]*>(\d+)', tavern_html
                )
                for level_str, wine_str in dropdown_pattern:
                    consumption_values.append((int(level_str), int(wine_str)))

            elif item[0] == "updateTemplateData" and isinstance(item[1], dict):
                load_js = item[1].get("load_js", {})
                if isinstance(load_js, dict) and "params" in load_js:
                    try:
                        js_data = json.loads(load_js["params"])
                        if "wineServeLevel" in js_data:
                            current_level = int(js_data["wineServeLevel"])
                        if "satPerWine" in js_data:
                            sat_per_wine = js_data["satPerWine"]
                    except (json.JSONDecodeError, ValueError, KeyError):
                        pass

            elif item[0] == "updateGlobalData" and isinstance(item[1], dict):
                if "actionRequest" in item[1]:
                    action_code = item[1]["actionRequest"]

        result = {
            'current_level': current_level,
            'action_code': action_code,
            'consumption_values': consumption_values,
            'sat_per_wine': sat_per_wine,
        }
        self._cache[city_id] = result
        return result

    def _wine_at_level(self, consumption_values, level):
        return next((w for l, w in consumption_values if l == level), 0)

    async def _apply_level(self, city, tavern, target_level, tavern_data):
        params = {
            'action': 'CityScreen',
            'function': 'assignWinePerTick',
            'cityId': city['id'],
            'position': tavern['position'],
            'amount': target_level,
            'backgroundView': 'city',
            'currentCityId': city['id'],
            'templateView': 'tavern',
            'actionRequest': tavern_data['action_code'],
            'ajax': '1',
        }
        await self.session.post(params=params)
        self._cache.pop(city['id'], None)

    async def _get_town_hall_data(self, city_id, city_data):
        town_hall_position = next(
            (b['position'] for b in city_data['position'] if b['building'] == 'townHall'),
            None
        )
        if town_hall_position is None:
            return None

        th_params = {
            'view': 'townHall',
            'cityId': city_id,
            'position': town_hall_position,
            'backgroundView': 'city',
            'currentCityId': city_id,
            'ajax': '1',
        }
        th_response = await self.session.post(params=th_params)

        try:
            th_data = json.loads(th_response)
        except (json.JSONDecodeError, ValueError):
            return None

        th_html = next(
            (item[1][1] for item in th_data
             if isinstance(item, list) and item[0] == "changeView"
             and isinstance(item[1], list) and len(item[1]) >= 2),
            None
        )
        if not th_html:
            return None

        growth_match = re.search(r'id="js_TownHallPopulationGrowthValue">([0-9,.\xa0\s-]+)', th_html)
        satisfaction_match = re.search(
            r'id="js_TownHallHappinessLargeValue"[^>]*>([0-9,.\xa0\s-]+)', th_html
        )
        occupied_match = re.search(
            r'id="js_TownHallOccupiedSpace"[^>]*>([0-9,.\xa0\s]+)', th_html
        )
        max_inhabitants_match = re.search(
            r'id="js_TownHallMaxInhabitants"[^>]*>([0-9,.\xa0\s]+)', th_html
        )

        if not growth_match or not satisfaction_match:
            return None

        resource_shortage = bool(
            re.search(r'class="[^"]*shortage[^"]*"', th_html, re.IGNORECASE)
        )

        return {
            'growth_rate': self._parse_decimal(growth_match.group(1)),
            'total_satisfaction': self._parse_signed_int(satisfaction_match.group(1)),
            'resource_shortage': resource_shortage,
            'current_pop': self._parse_int(occupied_match.group(1)) if occupied_match else None,
            'max_pop': self._parse_int(max_inhabitants_match.group(1)) if max_inhabitants_match else None,
        }

    @staticmethod
    def _parse_int(s):
        digits = re.sub(r'\D', '', s)
        return int(digits) if digits else 0

    @staticmethod
    def _parse_signed_int(s):
        # Integer that may carry a sign and thousands separators; e.g. "-1,234"
        negative = '-' in s
        digits = re.sub(r'\D', '', s)
        if not digits:
            return 0
        n = int(digits)
        return -n if negative else n

    @staticmethod
    def _parse_decimal(s):
        s = s.strip().replace('\xa0', '').replace(' ', '')
        if not s or s in ('-', '.'):
            return 0.0
        # Decide which separator is the decimal mark: whichever comes last.
        last_dot = s.rfind('.')
        last_comma = s.rfind(',')
        if last_comma > last_dot:
            # comma is decimal mark
            s = s.replace('.', '').replace(',', '.')
        else:
            # dot is decimal mark (or no decimal mark)
            s = s.replace(',', '')
        try:
            return float(s)
        except ValueError:
            return 0.0

    async def _optimize_for_satisfaction(self, city, tavern, tavern_data, current_satisfaction):
        sat_per_wine = tavern_data['sat_per_wine']
        current_level = tavern_data['current_level']
        consumption_values = tavern_data['consumption_values']

        if not sat_per_wine:
            return None

        if current_level < len(sat_per_wine):
            base_satisfaction = current_satisfaction - sat_per_wine[current_level]
        else:
            base_satisfaction = current_satisfaction

        optimal_level = current_level
        for level in range(len(sat_per_wine)):
            projected = base_satisfaction + sat_per_wine[level]
            if projected >= SATISFACTION_BUFFER:
                optimal_level = level
                break

        if optimal_level == current_level:
            return None

        current_wine = self._wine_at_level(consumption_values, current_level)
        new_wine = self._wine_at_level(consumption_values, optimal_level)
        await self._apply_level(city, tavern, optimal_level, tavern_data)
        return f"L{current_level}({current_wine}/h)→L{optimal_level}({new_wine}/h)"

    async def process_equilibrium(self, cities_ids, cities):
        self._cache.clear()
        results = []

        for i, city_id in enumerate(cities_ids):
            # space out the cities, as modifyProduction does, instead of hitting the server back to back
            if i > 0:
                await wait(3, 4)
            city = cities[city_id]
            result = {
                'name': city['name'],
                'status': None,
                'pop': '',
                'satisfaction': '',
                'note': '',
            }

            try:
                html = await self.session.get(city_url + str(city_id))
                city_data = getCity(html)

                tavern = next(
                    (b for b in city_data['position'] if b['building'] == 'tavern'),
                    None
                )

                if not tavern:
                    result.update({'status': 'SKIP', 'note': 'No tavern'})
                    results.append(result)
                    continue

                th_data = await self._get_town_hall_data(city_id, city_data)
                if not th_data:
                    result.update({'status': 'SKIP', 'note': 'Could not load town hall'})
                    results.append(result)
                    continue

                current_pop = th_data['current_pop']
                max_pop = th_data['max_pop']
                if current_pop is None or max_pop is None:
                    result.update({'status': 'SKIP', 'note': 'Could not read population'})
                    results.append(result)
                    continue
                result['pop'] = f"{current_pop}/{max_pop}"

                tavern_data = await self._get_tavern_data(city, tavern)
                if not tavern_data or not tavern_data['action_code']:
                    result.update({'status': 'SKIP', 'note': 'Could not load tavern data'})
                    results.append(result)
                    continue

                if current_pop < max_pop:
                    consumption_values = tavern_data['consumption_values']
                    max_level = max((l for l, w in consumption_values), default=tavern['level'])
                    current_level = tavern_data['current_level']

                    if current_level == max_level:
                        result.update({'status': 'OK', 'note': 'Growing, already MAX'})
                    else:
                        current_wine = self._wine_at_level(consumption_values, current_level)
                        new_wine = self._wine_at_level(consumption_values, max_level)
                        await self._apply_level(city, tavern, max_level, tavern_data)
                        result.update({
                            'status': 'CHANGED',
                            'note': f"L{current_level}({current_wine}/h)→L{max_level}({new_wine}/h) [MAX]",
                        })
                    results.append(result)
                    continue

                growth_rate = th_data['growth_rate']
                total_satisfaction = th_data['total_satisfaction']
                result['satisfaction'] = str(total_satisfaction)

                if growth_rate > 0:
                    result.update({'status': 'OK', 'note': f"Growth {growth_rate:+.1f}/h"})
                    results.append(result)
                    continue

                if th_data['resource_shortage']:
                    result.update({'status': 'WARN', 'note': 'Growth=0 due to resource shortage'})
                    results.append(result)
                    continue

                if total_satisfaction < SATISFACTION_BUFFER:
                    result.update({
                        'status': 'WARN',
                        'note': f"Satisfaction {total_satisfaction} below buffer {SATISFACTION_BUFFER}, not reducing wine",
                    })
                    results.append(result)
                    continue

                change = await self._optimize_for_satisfaction(city, tavern, tavern_data, total_satisfaction)
                if change:
                    result.update({'status': 'CHANGED', 'note': change})
                else:
                    result.update({'status': 'OK', 'note': 'Already optimal'})

            except Exception as e:
                if type(e).__name__ == "SessionExpiredError":
                    raise
                result.update({'status': 'ERROR', 'note': str(e)})
                if self.notification_mode in (1, 2):
                    await sendToBot(self.session, f"❌ Tavern Equilibrium Error\n{city['name']}: {str(e)}")

            results.append(result)

        changes = [r for r in results if r['status'] == 'CHANGED']
        if self.notification_mode == 1 and changes:
            msg = "🍷 Tavern Equilibrium Changes\n\n"
            for r in changes:
                msg += f"📍 {r['name']}: {r['note']}\n"
            await sendToBot(self.session, msg)

        return results

    async def set_tavern_simple(self, city, percentage, report_lines=None):
        def _emit(line):
            if report_lines is not None:
                report_lines.append(line)
            else:
                print(line)

        city_id = city['id']

        html = await self.session.get(city_url + str(city_id))
        city_data = getCity(html)

        tavern = next(
            (b for b in city_data['position'] if b['building'] == 'tavern'),
            None
        )

        if not tavern:
            _emit(f"  {city['name']}: No tavern")
            return False

        tavern_data = await self._get_tavern_data(city, tavern, force_refresh=True)
        if not tavern_data or not tavern_data['action_code']:
            _emit(f"  {city['name']}: Could not load tavern data")
            return False

        consumption_values = tavern_data['consumption_values']
        current_level = tavern_data['current_level']

        # Calculate the maximum level available in the dropdown
        max_available_level = max((l for l, w in consumption_values), default=0)
        
        # apply the percentage
        target_level = int(max_available_level * (percentage / 100.0))

        current_wine = self._wine_at_level(consumption_values, current_level)
        new_wine = self._wine_at_level(consumption_values, target_level)
        
        if target_level == current_level:
            _emit(f"  {city['name']}: already at L{current_level}({current_wine}/h)")
            return True
            
        await self._apply_level(city, tavern, target_level, tavern_data)
        _emit(f"  {city['name']}: L{current_level}({current_wine}/h) → L{target_level}({new_wine}/h) ({percentage}%)")
        return True


def _format_results_table(results):
    col_city = max((len(r['name']) for r in results), default=8)
    col_city = max(col_city, 8)

    status_colors = {
        'OK':      bcolors.GREEN,
        'CHANGED': bcolors.BLUE,
        'WARN':    bcolors.WARNING,
        'SKIP':    bcolors.STONE,
        'ERROR':   bcolors.RED,
    }

    header = f"{'City':<{col_city}}  {'Status':<7}  {'Pop':<11}  {'Sat':>5}  Note"
    divider = "─" * (col_city + 7 + 11 + 5 + 4 * 4 + 30)

    lines = [header, divider]
    for r in results:
        color = status_colors.get(r['status'], '')
        status_str = f"{color}{r['status']:<7}{bcolors.ENDC}" if color else f"{r['status']:<7}"
        lines.append(
            f"{r['name']:<{col_city}}  {status_str}  {r['pop']:<11}  {r['satisfaction']:>5}  {r['note']}"
        )

    lines.append(divider)
    changed = sum(1 for r in results if r['status'] == 'CHANGED')
    ok      = sum(1 for r in results if r['status'] == 'OK')
    warned  = sum(1 for r in results if r['status'] in ('WARN', 'ERROR', 'SKIP'))
    lines.append(
        f"{bcolors.GREEN}{changed} changed{bcolors.ENDC}  "
        f"{ok} ok  "
        f"{bcolors.WARNING}{warned} skipped/warned{bcolors.ENDC}"
    )
    return "\n".join(lines)


from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.taskConfig import asBool, asInt, requireOwnCity


async def prepare_tavernManager(session, run_hours, cities_ids=None, cities=None, notification_mode=2, check_now=True):
    """Checks the config of a tavernManager task (equilibrium mode) started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    run_hours : int
        hours between checks, 0 checks once and stops
    cities_ids : list or None
        None checks all own cities
    cities : dict
        not needed, the names are fetched by the task
    notification_mode : int
        1 = every change, 2 = only errors, 3 = none
    check_now : bool
        whether to run an equilibrium pass immediately on task start (default True)

    Returns
    -------
    config : dict
    """
    if cities_ids is not None:
        if not isinstance(cities_ids, (list, tuple)) or not cities_ids:
            raise ValueError("cities_ids must be a non-empty list of city ids or null, got {!r}".format(cities_ids))
        cities_ids = list(dict.fromkeys([await requireOwnCity(session, city_id, "cities_ids") for city_id in cities_ids]))
    check_now = True if check_now is None else asBool(check_now, "check_now")
    return {
        "run_hours": asInt(run_hours, "run_hours", minimum=0, maximum=24),
        "cities_ids": cities_ids,
        "notification_mode": asInt(notification_mode, "notification_mode", minimum=1, maximum=3),
        "check_now": check_now,
    }


@task("tavernManager", prepare=prepare_tavernManager, prepare_in_menu=True)
async def do_tavernManager(session, run_hours, cities_ids=None, cities=None, notification_mode=2, check_now=True):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    run_hours : int
        hours between checks, 0 checks once and stops
    cities_ids : list or None
        None checks all own cities
    cities : dict or None
        the cities' data as returned by getIdsOfCities; None fetches it on each check
    notification_mode : int
    check_now : bool
        False when the configurator already ran the first check
    """
    mgr = TavernManager(session, notification_mode)
    async def run_check():
        if cities is not None and cities_ids is not None:
            return await mgr.process_equilibrium(cities_ids, cities)
        own_ids, own_cities = await getIdsOfCities(session)
        ids = [city_id for city_id in (cities_ids if cities_ids is not None else own_ids) if city_id in own_cities]
        return await mgr.process_equilibrium(ids, own_cities)

    which = "{} cities".format(len(cities_ids)) if cities_ids is not None else "all cities"
    info = f"\nTavern Equilibrium: {which}, every {run_hours}h\n"
    setInfoSignal(session, info)

    if check_now:
        await run_check()
        if run_hours == 0:
            session.setStatus(f"Equilibrium check @{getDateTime()}")
            return
        session.setStatus(checked_status(run_hours))
    elif run_hours == 0:
        return

    while True:
        await wait(run_hours * 3600)
        await run_check()
        session.setStatus(checked_status(run_hours))


def checked_status(run_hours):
    return "Every {}h, last check {}".format(run_hours, time.strftime("%H:%M"))


@configurator
async def tavernManager(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    all_city_ids, all_cities = await getIdsOfCities(session)
    if not all_city_ids:
        await tui_message("Tavern Wine Consumption Manager", "No cities found.", level="warning")
        return None
    city_opts = format_city_choices(all_city_ids, all_cities)
    city_label_map = {cid: lbl for cid, lbl in city_opts}

    def _validate_ignored(ignored_vals):
        if len(ignored_vals or []) >= len(all_city_ids):
            return "Cannot ignore every city; leave at least one city managed."
        return None

    def _tavern_info(values):
        mode = values.get("mode")
        if mode == "set":
            pct = values.get("percentage")
            pct_txt = f"{pct}%" if pct is not None else "?"
            if values.get("set_scope") == "single":
                cid = values.get("city")
                target_txt = city_label_map.get(str(cid), str(cid or "?"))
            else:
                target_txt = f"All {len(all_city_ids)} cities"
            return f"Mode: Set Tavern Level | Target: {target_txt} | Wine: {pct_txt}"
        ignored_count = (
            len(values.get("ignored_cities") or [])
            if values.get("eq_scope") == "ignore"
            else 0
        )
        managed_count = max(0, len(all_city_ids) - ignored_count)
        hrs = values.get("run_hours")
        sched = "One-time run" if hrs == 0 else (f"Every {hrs}h" if hrs is not None else "?")
        return (
            f"Mode: Equilibrium (sat >= +{SATISFACTION_BUFFER}) | "
            f"Cities: {managed_count}/{len(all_city_ids)} | Schedule: {sched}"
        )

    form = await tui_form(
        "Tavern Wine Consumption Manager",
        [
            Field(
                "mode",
                "Operation mode",
                kind="select",
                default="set",
                choices=[
                    ("set", "Set tavern level (simple percentage)"),
                    (
                        "equilibrium",
                        f"Equilibrium mode (keep satisfaction >= +{SATISFACTION_BUFFER})",
                    ),
                ],
            ),
            Field(
                "set_scope",
                "Target cities",
                kind="select",
                default="all",
                choices=[
                    ("all", "All cities"),
                    ("single", "Single city"),
                ],
                indent=2,
                section="Set Tavern Level",
                visible_when=lambda v: v.get("mode") == "set",
            ),
            Field(
                "city",
                "City",
                kind="select",
                default=city_opts[0][0],
                choices=city_opts,
                indent=4,
                visible_when=lambda v: v.get("mode") == "set" and v.get("set_scope") == "single",
            ),
            Field(
                "percentage",
                "Wine consumption (%)",
                kind="int",
                default=100,
                required=True,
                min_val=0,
                max_val=100,
                indent=2,
                visible_when=lambda v: v.get("mode") == "set",
                help_text="100 = maximum, 50 = half, 0 = none",
            ),
            Field(
                "notification_mode",
                "Notifications",
                kind="select",
                default=2,
                choices=[
                    (1, "Notify on every change"),
                    (2, "Notify only on errors"),
                    (3, "No notifications"),
                ],
                indent=2,
                section="Equilibrium Mode",
                visible_when=lambda v: v.get("mode") == "equilibrium",
            ),
            Field(
                "eq_scope",
                "Cities",
                kind="select",
                default="all",
                choices=[
                    ("all", "All cities"),
                    ("ignore", "Ignore specific cities"),
                ],
                indent=2,
                visible_when=lambda v: v.get("mode") == "equilibrium",
            ),
            Field(
                "ignored_cities",
                "Cities to ignore",
                kind="multi_select",
                default=[],
                choices=city_opts,
                indent=4,
                visible_when=lambda v: v.get("mode") == "equilibrium" and v.get("eq_scope") == "ignore",
                validator=_validate_ignored,
                help_text="Toggle cities to IGNORE with [Space]; remaining cities will be managed",
            ),
            Field(
                "run_hours",
                "Check interval (hours)",
                kind="int",
                default=0,
                required=True,
                min_val=0,
                max_val=24,
                indent=2,
                visible_when=lambda v: v.get("mode") == "equilibrium",
                help_text="0 = run once now and exit; 1-24 = run continuously every X hours",
            ),
        ],
        subtitle="Set tavern wine levels directly or maintain satisfaction equilibrium",
        info_fn=_tavern_info,
        submit_label="Continue",
    )
    if form is None:
        return None

    if form["mode"] == "set":
        await _apply_set_mode(session, form, all_city_ids, all_cities)
        return None
    return await _apply_equilibrium_mode(session, form, all_city_ids, all_cities)


def _city_with_id(city_id, city_data):
    entry = dict(city_data)
    entry.setdefault("id", str(city_id))
    return entry


async def _apply_set_mode(session, form, all_city_ids, all_cities):
    percentage = int(form["percentage"])
    if form.get("set_scope") == "single":
        selected_id = str(form["city"])
        city_data = all_cities.get(selected_id)
        if city_data is None:
            await tui_message("Set Tavern Levels", "Selected city was not found.", level="warning")
            return
        cities_to_process = [_city_with_id(selected_id, city_data)]
    else:
        cities_to_process = [_city_with_id(cid, all_cities[cid]) for cid in all_city_ids]

    mgr = TavernManager(session)
    report_lines = []
    success_count = 0
    for city in cities_to_process:
        if await mgr.set_tavern_simple(city, percentage, report_lines=report_lines):
            success_count += 1

    body = "\n".join(report_lines)
    if body:
        body += "\n\n"
    body += f"Successfully updated {success_count}/{len(cities_to_process)} cities."
    await tui_message(
        "Tavern Levels Updated",
        body,
        level="success" if success_count == len(cities_to_process) else "warning",
    )


async def _apply_equilibrium_mode(session, form, all_city_ids, all_cities):
    notification_mode = int(form["notification_mode"])
    run_hours = int(form["run_hours"])
    ignored_set = (
        {str(cid) for cid in (form.get("ignored_cities") or [])}
        if form.get("eq_scope") == "ignore"
        else set()
    )
    cities_ids = [cid for cid in all_city_ids if str(cid) not in ignored_set]
    if not cities_ids:
        await tui_message("Tavern Equilibrium", "No cities selected.", level="warning")
        return None

    cities = {cid: all_cities[cid] for cid in cities_ids}
    all_selected = len(cities_ids) == len(all_city_ids)

    mgr = TavernManager(session, notification_mode)
    results = await mgr.process_equilibrium(cities_ids, cities)
    table_text = _format_results_table(results)

    if run_hours == 0:
        await tui_view(
            "Tavern Equilibrium — Results",
            table_text,
            subtitle=f"Processed {len(cities_ids)} city/cities (one-time run)",
        )
        return None

    await tui_view(
        "Tavern Equilibrium — Initial Check Results",
        table_text,
        subtitle=f"Scheduled every {run_hours}h for {len(cities_ids)} city/cities",
    )

    return {
        "session": session,
        "run_hours": run_hours,
        "cities_ids": None if all_selected else cities_ids,
        # no "cities": the task fetches them on each check, so the saved config stays small
        "notification_mode": notification_mode,
        "check_now": False,
    }

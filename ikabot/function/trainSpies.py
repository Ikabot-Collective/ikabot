#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import json
import random
import re
import traceback

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import bcolors
from ikabot.helpers.market import getGold
from ikabot.helpers.pedirInfo import format_city_choices, getIdsOfCities
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.taskConfig import asBool, asInt, requireOwnCity
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
    tui_view,
)
from ikabot.helpers.varios import *

CRYSTAL = 3  # index of crystal in the 5 resource list
FEEDBACK_SUCCESS = 10  # provideFeedback type the game uses for an accepted order
DEFAULT_SETTINGS = {
    "target": 0,
    "goldFloor": 0,
    "crystalFloor": 0,
    "maxPerPass": 100,
}

# random pauses, in seconds, so a pass over many cities does not fire a burst of requests
READ_DELAY = (2, 6)  # between reading one city and the next
OPEN_DELAY = (1, 3)  # between opening a city and opening its safehouse
ORDER_DELAY = (10, 25)  # between two training orders


# why a city got fewer spies than it needs
PASS_LIMIT = "pass limit"
GOLD_FLOOR = "gold floor"
CRYSTAL_FLOOR = "crystal floor"
UNKNOWN_COST = "unknown cost"


async def pause(bounds):
    """Sleeps a random time within bounds, like a person moving between screens"""
    await asyncio.sleep(random.uniform(*bounds))


def parseSafehouse(html):
    """Reads what the safehouse view tells about the spies of one city.

    Only markup is used, never translated text, so it works on every server language.

    Parameters
    ----------
    html : str
        the safehouse HTML found in changeView[1][1]

    Returns
    -------
    safehouse : dict
        orderMax : int | None
            the maxValue of the train slider, the most spies one order may ask for right now
        capacity : int | None
            the spies the safehouse can hold
        freeSlots : int | None
            the empty slots, the spies that could still be trained
        goldPerSpy : int | None
        crystalPerSpy : int | None
    """
    safehouse = {
        "orderMax": None,
        "capacity": None,
        "freeSlots": None,
        "goldPerSpy": None,
        "crystalPerSpy": None,
    }
    if not html:
        return safehouse

    # the game leaves the train form out when nothing can be trained (a full safehouse)
    match = re.search(r'id:\s*"slider_spy"\s*,\s*maxValue:\s*(\d+)', html)
    safehouse["orderMax"] = int(match.group(1)) if match else 0

    # <div class="spy_stats_content"><b>{label} 40</b><ul class="disc-list">
    #   <li>{free slots}</li><li>{at home, in defence}</li><li>{on missions}</li></ul></div>
    # the labels are translated, so the numbers are taken by position
    stats = re.search(
        r'class="spy_stats_content"[^>]*>\s*<b>(.*?)</b>\s*<ul[^>]*>(.*?)</ul>',
        html,
        re.DOTALL,
    )
    if stats:
        safehouse["capacity"] = _number(stats.group(1))
        counts = re.findall(r"<li[^>]*>(.*?)</li>", stats.group(2), re.DOTALL)
        if counts:
            safehouse["freeSlots"] = _number(counts[0])

    safehouse["goldPerSpy"] = _number_by_id(html, "js_spygold")
    safehouse["crystalPerSpy"] = _number_by_id(html, "js_spyglass")
    return safehouse


def _number(text):
    """The first whole number in a piece of HTML, thousands separators included"""
    match = re.search(r"\d{1,3}(?:[.,\s\xa0]\d{3})+|\d+", re.sub(r"<[^>]+>", "", text))
    if match is None:
        return None
    return int(re.sub(r"\D", "", match.group(0)))


def _number_by_id(html, element_id):
    match = re.search(r'id="{}"[^>]*>([^<]*)<'.format(element_id), html)
    return _number(match.group(1)) if match else None


def cityNeed(safehouse, target):
    """How many spies one city should be ordered.

    Parameters
    ----------
    safehouse : dict
        as returned by parseSafehouse
    target : int
        0 fills the safehouse, any other value keeps that many spies in the city

    Returns
    -------
    need : int
    """
    capacity = safehouse.get("capacity")
    free = safehouse.get("freeSlots")
    order_max = safehouse.get("orderMax")

    if target <= 0:
        # filling up: the empty slots, or what the slider allows when they are unknown
        need = free if free is not None else order_max
    else:
        if capacity is None or free is None:
            # without knowing how many spies are there, a target cannot be honoured
            return 0
        current = capacity - free
        need = min(target, capacity) - current

    if need is None:
        return 0
    if order_max is not None:
        need = min(need, order_max)
    return max(0, need)


def planSpyTraining(cities, gold, settings):
    """Decides how many spies to order in each city without touching the game.

    Parameters
    ----------
    cities : list[dict]
        one entry per city with a safehouse: id, name, position, crystal (available in the
        city) and safehouse (as returned by parseSafehouse)
    gold : int
        the gold the account has
    settings : dict
        target, goldFloor, crystalFloor and maxPerPass (0 for no limit)

    Returns
    -------
    (orders, notes) : tuple
        orders is a list of {id, name, position, amount, gold, crystal}, biggest need first;
        notes maps a city id to {amount, need, reason} when it got fewer spies than it
        needs; reason is PASS_LIMIT, GOLD_FLOOR, CRYSTAL_FLOOR or UNKNOWN_COST
    """
    gold_budget = max(0, gold - settings["goldFloor"])
    # None means no limit on the spies ordered in one run
    left = settings["maxPerPass"] or None

    wanted = []
    for city in cities:
        need = cityNeed(city["safehouse"], settings["target"])
        if need > 0:
            wanted.append((need, city))
    wanted.sort(key=lambda w: -w[0])

    orders = []
    notes = {}
    for need, city in wanted:
        gold_per_spy = city["safehouse"].get("goldPerSpy")
        crystal_per_spy = city["safehouse"].get("crystalPerSpy")
        if not gold_per_spy or not crystal_per_spy:
            notes[city["id"]] = {"amount": 0, "need": need, "reason": UNKNOWN_COST}
            continue

        spare_crystal = max(0, city["crystal"] - settings["crystalFloor"])
        # on a tie the missing resource is the reason, the next run would not fix it
        limits = {
            CRYSTAL_FLOOR: spare_crystal // crystal_per_spy,
            GOLD_FLOOR: gold_budget // gold_per_spy,
            PASS_LIMIT: need if left is None else max(0, left),
        }
        amount = min(need, *limits.values())
        if amount < need:
            notes[city["id"]] = {
                "amount": amount,
                "need": need,
                "reason": min(limits, key=limits.get),
            }
        if amount <= 0:
            continue

        orders.append(
            {
                "id": city["id"],
                "name": city["name"],
                "position": city["position"],
                "amount": amount,
                "gold": amount * gold_per_spy,
                "crystal": amount * crystal_per_spy,
            }
        )
        gold_budget -= amount * gold_per_spy
        if left is not None:
            left -= amount

    return orders, notes


def describeShortfall(note):
    """Tells the user why a city got fewer spies than it needs.

    Parameters
    ----------
    note : dict
        {amount, need, reason} as found in the notes of planSpyTraining

    Returns
    -------
    text : str
    """
    missing = note["need"] - note["amount"]
    if note["reason"] == PASS_LIMIT:
        return "{:d} left for the next run".format(missing)
    if note["reason"] == GOLD_FLOOR:
        return "{:d} not trained, not enough gold above the floor".format(missing)
    if note["reason"] == CRYSTAL_FLOOR:
        return "{:d} not trained, not enough crystal above the floor".format(missing)
    return "could not read the cost of a spy"


def orderAccepted(response):
    """Tells whether the game accepted an order from its AJAX response.

    Parameters
    ----------
    response : list
        the decoded AJAX response

    Returns
    -------
    accepted : bool
    """
    for entry in response:
        if (
            not isinstance(entry, list)
            or len(entry) < 2
            or entry[0] != "provideFeedback"
        ):
            continue
        feedback = entry[1] if isinstance(entry[1], list) else [entry[1]]
        if any(
            isinstance(f, dict) and f.get("type") == FEEDBACK_SUCCESS for f in feedback
        ):
            return True
    return False


class SpyTrainer:
    def __init__(self, session, settings, notification_mode=3):
        self.session = session
        self.settings = settings
        self.notification_mode = notification_mode

    async def _read_safehouse(self, city_id, position):
        params = {
            "view": "safehouse",
            "cityId": city_id,
            "position": position,
            "backgroundView": "city",
            "currentCityId": city_id,
            "ajax": "1",
        }
        response = json.loads(await self.session.post(params=params), strict=False)
        html = next(
            (
                entry[1][1]
                for entry in response
                if isinstance(entry, list)
                and entry[0] == "changeView"
                and isinstance(entry[1], list)
                and len(entry[1]) > 1
            ),
            "",
        )
        return parseSafehouse(html)

    async def _train(self, order):
        params = {
            "action": "Espionage",
            "function": "buildSpy",
            "cityId": order["id"],
            "position": order["position"],
            "textfield_spy": order["amount"],
            "backgroundView": "city",
            "currentCityId": order["id"],
            "templateView": "safehouse",
            "actionRequest": actionRequest,
            "ajax": "1",
        }
        response = json.loads(await self.session.post(params=params), strict=False)
        return orderAccepted(response)

    async def _gather(self, cities_ids, cities, results):
        """Reads the safehouse of every city, the cities that cannot train go to results"""
        gathered = []
        for i, city_id in enumerate(cities_ids):
            if i:
                await pause(READ_DELAY)
            # the names keep the unicode escapes without the backslash (Atenu00e9a)
            name = decodeUnicodeEscape(cities[city_id]["name"])
            try:
                city = getCity(await self.session.get(city_url + str(city_id)))
                safehouse = next(
                    (b for b in city["position"] if b["building"] == "safehouse"), None
                )
                if safehouse is None:
                    results.append(
                        {"name": name, "status": "SKIP", "note": "No safehouse"}
                    )
                    continue
                await pause(OPEN_DELAY)
                gathered.append(
                    {
                        "id": city_id,
                        "name": name,
                        "position": safehouse["position"],
                        "crystal": city["availableResources"][CRYSTAL],
                        "safehouse": await self._read_safehouse(
                            city_id, safehouse["position"]
                        ),
                    }
                )
            except Exception as e:
                if type(e).__name__ == "SessionExpiredError":
                    raise
                results.append(
                    {
                        "name": name,
                        "status": "ERROR",
                        "note": "Could not read the safehouse",
                    }
                )
        return gathered

    async def run_pass(self, cities_ids, cities):
        """Reads every city, plans and sends the orders.

        Returns
        -------
        results : list[dict]
            one {name, status, note} per city
        """
        results = []
        gathered = await self._gather(cities_ids, cities, results)
        if not gathered:
            return results

        gold, _ = await getGold(self.session, cities[cities_ids[0]])
        orders, notes = planSpyTraining(gathered, gold, self.settings)
        ordered = {order["id"] for order in orders}

        for i, order in enumerate(orders):
            if i:
                await pause(ORDER_DELAY)
            note = "{:d} {} ({} gold, {} crystal)".format(
                order["amount"],
                "spy" if order["amount"] == 1 else "spies",
                addThousandSeparator(order["gold"]),
                addThousandSeparator(order["crystal"]),
            )
            if order["id"] in notes:
                note += ", " + describeShortfall(notes[order["id"]])
            try:
                if await self._train(order):
                    results.append(
                        {"name": order["name"], "status": "TRAINED", "note": note}
                    )
                else:
                    results.append(
                        {
                            "name": order["name"],
                            "status": "ERROR",
                            "note": "The game refused the order",
                        }
                    )
            except Exception as e:
                if type(e).__name__ == "SessionExpiredError":
                    raise
                results.append(
                    {
                        "name": order["name"],
                        "status": "ERROR",
                        "note": "Could not send the order",
                    }
                )

        for city in gathered:
            if city["id"] in ordered:
                continue
            shortfall = notes.get(city["id"])
            if shortfall is None:
                status, note = "OK", "nothing to train"
            elif shortfall["reason"] == PASS_LIMIT:
                status, note = "NEXT", describeShortfall(shortfall)
            else:
                status, note = "WARN", describeShortfall(shortfall)
            house = city["safehouse"]
            if house.get("capacity") is not None and house.get("freeSlots") is not None:
                note = "{:d}/{:d} spies, {}".format(
                    house["capacity"] - house["freeSlots"], house["capacity"], note
                )
            results.append({"name": city["name"], "status": status, "note": note})

        await self._notify(results)
        return results

    async def _notify(self, results):
        if self.notification_mode == 3:
            return
        if self.notification_mode == 1:
            shown = [r for r in results if r["status"] in ("TRAINED", "ERROR")]
        else:
            shown = [r for r in results if r["status"] == "ERROR"]
        if not shown:
            return
        msg = "🕵️ Train spies\n\n"
        for r in shown:
            msg += "{} {}: {}\n".format(
                "✅" if r["status"] == "TRAINED" else "❌", r["name"], r["note"]
            )
        await sendToBot(self.session, msg)


def _format_results_table(results):
    status_colors = {
        "OK": bcolors.GREEN,
        "TRAINED": bcolors.BLUE,
        "NEXT": bcolors.CYAN,
        "WARN": bcolors.WARNING,
        "SKIP": bcolors.STONE,
        "ERROR": bcolors.RED,
    }
    col_city = max([8] + [len(r["name"]) for r in results])
    lines = [
        "{:<{w}}  {:<7}  Note".format("City", "Status", w=col_city),
        "─" * (col_city + 50),
    ]
    for r in results:
        color = status_colors.get(r["status"], "")
        lines.append(
            "{:<{w}}  {}{:<7}{}  {}".format(
                r["name"], color, r["status"], bcolors.ENDC, r["note"], w=col_city
            )
        )
    return "\n".join(lines)


def _print_results_table(results):
    print()
    print(_format_results_table(results))
    print()


async def prepare_trainSpies(
    session,
    run_hours,
    cities_ids=None,
    cities=None,
    settings=None,
    notification_mode=3,
    check_now=True,
):
    """Checks the config of a trainSpies task started from the CLI.
    Parameters
    ----------
    session : ikabot.web.session.Session
    run_hours : int
        hours between passes, 0 runs once and stops
    cities_ids : list or None
        None checks all own cities
    cities : dict
        ignored, fetched fresh by the task
    settings : dict or None
        target, goldFloor, crystalFloor, maxPerPass
    notification_mode : int
        1 = every training/error, 2 = only errors, 3 = never
    check_now : bool
        always on from the CLI

    Returns
    -------
    config : dict
    """
    run_hours = asInt(run_hours, "run_hours", minimum=0, maximum=24)
    notification_mode = asInt(notification_mode, "notification_mode", minimum=1, maximum=3)

    if cities_ids is not None:
        if not isinstance(cities_ids, (list, tuple)) or not cities_ids:
            raise ValueError(
                "cities_ids must be a non-empty list of city ids or null, got {!r}".format(
                    cities_ids
                )
            )
        normalized_ids = []
        for cid in cities_ids:
            normalized_ids.append(await requireOwnCity(session, cid, "cities_ids"))
        cities_ids = list(dict.fromkeys(normalized_ids))

    if settings is None:
        checked_settings = dict(DEFAULT_SETTINGS)
    else:
        if not isinstance(settings, dict):
            raise ValueError("settings must be an object, got {!r}".format(settings))
        unknown = [k for k in settings if k not in DEFAULT_SETTINGS]
        if unknown:
            raise ValueError(
                "unknown settings key(s): {}. Expected: {}".format(
                    unknown, sorted(DEFAULT_SETTINGS)
                )
            )
        checked_settings = {
            key: asInt(settings.get(key, default), "settings." + key, minimum=0)
            for key, default in DEFAULT_SETTINGS.items()
        }

    check_now = True if check_now is None else asBool(check_now, "check_now")

    return {
        "run_hours": run_hours,
        "cities_ids": cities_ids,
        "settings": checked_settings,
        "notification_mode": notification_mode,
        "check_now": check_now,
    }


@task("trainSpies", prepare=prepare_trainSpies, prepare_in_menu=True)
async def do_trainSpies(
    session,
    run_hours,
    cities_ids=None,
    cities=None,
    settings=None,
    notification_mode=3,
    check_now=True,
):
    settings = {**DEFAULT_SETTINGS, **(settings or {})}
    trainer = SpyTrainer(session, settings, notification_mode)
    which = "{:d} cities".format(len(cities_ids)) if cities_ids is not None else "all cities"
    setInfoSignal(
        session,
        "\nTrain spies: {}, every {:d}h\n".format(which, run_hours),
    )

    async def run_pass():
        try:
            own_ids, own_cities = await getIdsOfCities(session)
            if cities_ids is None:
                ids = own_ids
            else:
                ids = [str(cid) for cid in cities_ids if str(cid) in own_cities]
            if ids:
                await trainer.run_pass(ids, own_cities)
        except Exception as e:
            if type(e).__name__ == "SessionExpiredError":
                raise
            if notification_mode in (1, 2):
                await sendToBot(session, "❌ Train spies\n{}".format(traceback.format_exc()))
        session.setStatus("Spies checked @{}".format(getDateTime()))

    if check_now:
        await run_pass()
        if run_hours == 0:
            return
    elif run_hours == 0:
        return

    while True:
        await wait(run_hours * 3600, maxrandom=600)
        await run_pass()


@configurator
async def trainSpies(session, event, stdin_fd, predetermined_input):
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
        await tui_message("Train Spies", "No cities found.", level="warning")
        return None

    city_opts = format_city_choices(all_ids, all_cities)

    def _validate_ignored(chosen):
        if len(chosen) >= len(all_ids):
            return "At least one city must remain active."
        return None

    def _info_fn(vals):
        if vals.get("scope") == "select":
            ignored_set = {str(c) for c in (vals.get("ignored_cities") or [])}
            active_cnt = sum(1 for cid in all_ids if str(cid) not in ignored_set)
            return f"Active cities: {active_cnt}/{len(all_ids)} (ignoring {len(ignored_set)})"
        return f"Active cities: All ({len(all_ids)})"

    fields = [
        Field(
            "scope",
            "Cities scope",
            kind="select",
            default="all",
            choices=[
                ("all", f"All cities ({len(all_ids)})"),
                ("select", "Select cities (exclude ignored)"),
            ],
            section="City Selection",
        ),
        Field(
            "ignored_cities",
            "Cities to ignore",
            kind="multi_select",
            default=[],
            choices=city_opts,
            indent=2,
            visible_when=lambda v: v["scope"] == "select",
            validator=_validate_ignored,
            help_text="Toggle cities to leave out of spy training",
        ),
        Field(
            "target",
            "Target spies per city",
            kind="int",
            default=0,
            min_val=0,
            section="Training Settings",
            help_text="0 = fill safehouse, N = keep N spies per city",
        ),
        Field(
            "goldFloor",
            "Gold floor (keep)",
            kind="int",
            default=0,
            min_val=0,
            help_text="Gold never to spend (150 gold/spy; 0 = no limit)",
        ),
        Field(
            "crystalFloor",
            "Crystal floor per city",
            kind="int",
            default=0,
            min_val=0,
            help_text="Crystal never to spend in each city (40 crystal/spy; 0 = no limit)",
        ),
        Field(
            "maxPerPass",
            "Max spies per pass",
            kind="int",
            default=100,
            min_val=0,
            help_text="Max spies across all cities per run (0 = no limit)",
        ),
        Field(
            "notification_mode",
            "Notifications",
            kind="select",
            default=3,
            choices=[
                (1, "Every time spies are trained"),
                (2, "Only on errors"),
                (3, "Never"),
            ],
            help_text="Telegram/Discord notifications",
        ),
        Field(
            "run_hours",
            "Repeat every (hours)",
            kind="int",
            default=0,
            min_val=0,
            max_val=24,
            help_text="0 = run once now & stop, 1-24 = repeat in background",
        ),
    ]

    form_data = await tui_form(
        "Train Spies",
        fields,
        subtitle="Trains spies in your safehouses (150 gold + 40 crystal per spy)",
        info_fn=_info_fn,
        submit_label="Continue",
    )
    if form_data is None:
        return None

    all_cities_mode = form_data["scope"] == "all"
    if all_cities_mode:
        cities_ids = list(all_ids)
        cities = dict(all_cities)
    else:
        ignored_set = {str(c) for c in (form_data.get("ignored_cities") or [])}
        cities_ids = [cid for cid in all_ids if str(cid) not in ignored_set]
        cities = {
            cid: cdata
            for cid, cdata in all_cities.items()
            if str(cid) not in ignored_set
        }
        if not cities_ids:
            await tui_message("Train Spies", "No cities selected.", level="warning")
            return None

    city_summary = (
        "All cities ({:d})".format(len(cities_ids))
        if all_cities_mode
        else "{:d} selected {}".format(
            len(cities_ids), "city" if len(cities_ids) == 1 else "cities"
        )
    )

    target = int(form_data["target"])
    gold_floor = int(form_data["goldFloor"])
    crystal_floor = int(form_data["crystalFloor"])
    max_per_pass = int(form_data["maxPerPass"])
    notification_mode = int(form_data["notification_mode"])
    run_hours = int(form_data["run_hours"])

    notif_labels = {1: "Every training", 2: "Errors only", 3: "Never"}
    confirm_body = "\n".join(
        [
            f"Cities:        {city_summary}",
            f"Target/city:   {'Fill safehouse' if target == 0 else target}",
            f"Gold floor:    {addThousandSeparator(gold_floor)}",
            f"Crystal floor: {addThousandSeparator(crystal_floor)}",
            f"Max per pass:  {'No limit' if max_per_pass == 0 else max_per_pass}",
            f"Notifications: {notif_labels.get(notification_mode, notification_mode)}",
            f"Schedule:      {'Run once now' if run_hours == 0 else f'Run now & every {run_hours}h'}",
            "\nRun immediate spy training pass now?",
        ]
    )
    confirmed = await tui_confirm("Train Spies — Confirm", confirm_body, default=True)
    if not confirmed:
        return None

    settings = {
        "target": target,
        "goldFloor": gold_floor,
        "crystalFloor": crystal_floor,
        "maxPerPass": max_per_pass,
    }

    await tui_message(
        "Train Spies",
        "Training spies in {:d} {}...".format(
            len(cities_ids), "city" if len(cities_ids) == 1 else "cities"
        ),
        level="info",
        wait_enter=False,
    )
    results = await SpyTrainer(session, settings, notification_mode).run_pass(
        cities_ids, cities
    )
    table_text = (
        _format_results_table(results) if results else "No cities processed."
    )
    await tui_view(
        "Train Spies — Pass Results",
        table_text,
        subtitle="Checked {:d} {}".format(
            len(cities_ids), "city" if len(cities_ids) == 1 else "cities"
        ),
    )

    if run_hours == 0:
        return None

    await tui_message(
        "Train Spies",
        "Background spy training scheduled every {:d}h.".format(run_hours),
        level="success",
    )

    return {
        "session": session,
        "run_hours": run_hours,
        "cities_ids": None if all_cities_mode else cities_ids,
        "settings": settings,
        "notification_mode": notification_mode,
        "check_now": False,
    }

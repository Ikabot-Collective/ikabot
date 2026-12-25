#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import traceback
import time
import datetime
import json
import os
import re
import weakref

from ikabot.config import *
from ikabot.executor.context import get_current_task_id
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity, getIsland
from ikabot.helpers.pedirInfo import (
    chooseCity,
    getIdsOfCities,
    getShipCapacity,
    ignoreCities,
)
from ikabot.helpers.planRoutes import executeRoutes
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.naval import getAvailableShips, getAvailableFreighters
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
    tui_select,
)
from ikabot.helpers.varios import addThousandSeparator, decodeUnicodeEscape, getDateTime
from ikabot.helpers.taskConfig import asBool, asId, asInt, requireOwnCity
from ikabot.function.sendResources import RESOURCE_KEYS, get_island


# Per-(id(loop), account_key, ship_type) asyncio.Lock registry so tasks on the
# same account & ship type coordinate cooperatively inside the single Executor,
# while different accounts (or merchant ships vs freighters) never block each
# other and separate event loops (e.g. across tests) never collide.
_SHIPPING_LOCKS = {}
_SHIPPING_LOCK_HOLDERS = {}
_LOOP_FINALIZERS = {}


def _evict_loop_locks(loop_id):
    _LOOP_FINALIZERS.pop(loop_id, None)
    for key in [k for k in list(_SHIPPING_LOCKS) if k[0] == loop_id]:
        _SHIPPING_LOCKS.pop(key, None)
        _SHIPPING_LOCK_HOLDERS.pop(key, None)


def _clean_session_attr(session, attr):
    val = getattr(session, attr, None)
    if isinstance(val, (str, int, float)) and not isinstance(val, bool):
        return str(val)
    return ""


def _shipping_account_key(session):
    ak = getattr(session, "account_key", None)
    if isinstance(ak, (tuple, list)) and len(ak) == 4:
        return (
            str(ak[0] or "").strip().lower(),
            str(ak[1] or ""),
            str(ak[2] if ak[2] is not None else ""),
            str(ak[3] or ""),
        )
    account_key_fn = getattr(session, "_account_key", None)
    if callable(account_key_fn):
        try:
            ak = account_key_fn()
            if isinstance(ak, (tuple, list)) and len(ak) == 4:
                return (
                    str(ak[0] or "").strip().lower(),
                    str(ak[1] or ""),
                    str(ak[2] if ak[2] is not None else ""),
                    str(ak[3] or ""),
                )
        except Exception:
            pass
    return (
        _clean_session_attr(session, "mail").strip().lower(),
        _clean_session_attr(session, "username"),
        _clean_session_attr(session, "mundo"),
        _clean_session_attr(session, "servidor"),
    )


def _shipping_lock_key(session, use_freighters=False, loop=None):
    if loop is None:
        loop = asyncio.get_running_loop()
    ship_type = "freighters" if use_freighters else "merchant_ships"
    return (id(loop), _shipping_account_key(session), ship_type)


def _get_shipping_lock(session, use_freighters=False):
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    if loop_id not in _LOOP_FINALIZERS:
        try:
            _LOOP_FINALIZERS[loop_id] = weakref.finalize(loop, _evict_loop_locks, loop_id)
        except TypeError:
            pass
    key = _shipping_lock_key(session, use_freighters, loop=loop)
    entry = _SHIPPING_LOCKS.get(key)
    if entry is not None:
        loop_ref, lock = entry
        if loop_ref() is loop:
            return key, lock
        _SHIPPING_LOCKS.pop(key, None)
        _SHIPPING_LOCK_HOLDERS.pop(key, None)
    lock = asyncio.Lock()
    try:
        loop_ref = weakref.ref(loop)
    except TypeError:
        loop_ref = lambda: loop
    _SHIPPING_LOCKS[key] = (loop_ref, lock)
    return key, lock


def _lock_owner_id():
    return f"{os.getpid()}:{get_current_task_id() or 0}"


def get_lock_file_path(session, use_freighters=False):
    """
    Get the path to the SHARED shipping lock file
    Uses a standardized naming convention for ship locks that can be shared across ALL scripts
    
    Lock file format: .ikabot_shared_{ship_type}_{server}_{username}.lock
    - merchant_ships: .ikabot_shared_merchant_ships_s1-en_PlayerOne.lock
    - freighters: .ikabot_shared_freighters_s1-en_PlayerOne.lock
    
    Any script using ships should use this same naming convention to coordinate properly.
    
    Parameters
    ----------
    session : ikabot.web.session.Session
    use_freighters : bool
    
    Returns
    -------
    lock_file_path : str
    """
    ship_type = "freighters" if use_freighters else "merchant_ships"
    _, username, mundo, servidor = _shipping_account_key(session)
    # Sanitize server and username to be filesystem-safe
    safe_mundo = mundo.replace('/', '_').replace('\\', '_')
    safe_server = servidor.replace('/', '_').replace('\\', '_')
    safe_username = username.replace('/', '_').replace('\\', '_')
    server_tag = f"s{safe_mundo}-{safe_server}" if safe_mundo else safe_server
    # SHARED lock file format - recognized by all scripts
    lock_filename = f".ikabot_shared_{ship_type}_{server_tag}_{safe_username}.lock"
    return os.path.join(os.path.expanduser("~"), lock_filename)



async def acquire_shipping_lock(session, use_freighters=False, timeout=300):
    """
    Try to acquire shipping lock, wait up to timeout seconds.

    Inside the Executor, contention between tasks for the same
    ``(account_key, ship_type)`` is coordinated via a per-loop ``asyncio.Lock``
    so multi-account tasks never block each other. A shared lockfile with owner
    ``f"{os.getpid()}:{get_current_task_id() or 0}"`` is also created so
    coexisting legacy subprocesses coordinate safely.
    
    Parameters
    ----------
    session : ikabot.web.session.Session
    use_freighters : bool
        If True, use freighter lock file, otherwise use merchant lock file
    timeout : int or float
        Maximum seconds to wait for lock
    
    Returns
    -------
    success : bool
        True if lock acquired, False if timeout
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    key, lock = _get_shipping_lock(session, use_freighters)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        if lock.locked():
            return False
        await lock.acquire()
    else:
        try:
            await asyncio.wait_for(lock.acquire(), timeout=remaining)
        except asyncio.TimeoutError:
            return False

    _SHIPPING_LOCK_HOLDERS[key] = asyncio.current_task()
    lock_file = get_lock_file_path(session, use_freighters)
    owner = _lock_owner_id()
    _, username, _, servidor = _shipping_account_key(session)
    file_acquired = False

    try:
        while True:
            try:
                fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    with os.fdopen(fd, 'w') as f:
                        lock_data = {
                            'pid': os.getpid(),
                            'owner': owner,
                            'timestamp': time.time(),
                            'ship_type': 'freighters' if use_freighters else 'merchant_ships',
                            'server': servidor,
                            'username': username,
                        }
                        json.dump(lock_data, f)
                except BaseException:
                    try:
                        os.remove(lock_file)
                    except OSError:
                        pass
                    raise
                file_acquired = True
                return True
            except FileExistsError:
                # Lock exists, check if it's stale (older than 10 minutes) or corrupted
                removed = False
                try:
                    with open(lock_file, 'r') as f:
                        lock_data = json.load(f)
                    is_stale = time.time() - float(lock_data['timestamp']) > 600
                except Exception:
                    is_stale = True
                if is_stale:
                    try:
                        os.remove(lock_file)
                        removed = True
                    except OSError:
                        pass
                if removed:
                    continue
            except OSError:
                pass

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            # Wait asynchronously before trying again
            await asyncio.sleep(min(5.0, remaining))
    finally:
        if not file_acquired:
            if _SHIPPING_LOCK_HOLDERS.get(key) is asyncio.current_task():
                _SHIPPING_LOCK_HOLDERS.pop(key, None)
                if lock.locked():
                    lock.release()


def release_shipping_lock(session, use_freighters=False):
    """
    Release the shipping lock by deleting the lock file and releasing the
    per-(account_key, ship_type) asyncio.Lock.
    
    Parameters
    ----------
    session : ikabot.web.session.Session
    use_freighters : bool
        If True, release freighter lock, otherwise release merchant lock
    """
    lock_file = get_lock_file_path(session, use_freighters)
    owner = _lock_owner_id()
    try:
        if os.path.exists(lock_file):
            # Verify this task/process owns the lock before removing
            should_remove = False
            try:
                with open(lock_file, 'r') as f:
                    lock_data = json.load(f)
                lock_owner = lock_data.get('owner')
                if lock_owner == owner or (lock_owner is None and lock_data.get('pid') == os.getpid()):
                    should_remove = True
            except Exception:
                # If we can't read it, just try to remove it
                should_remove = True
            if should_remove:
                try:
                    os.remove(lock_file)
                except OSError:
                    pass
    except Exception:
        pass

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    key = _shipping_lock_key(session, use_freighters, loop=loop)
    entry = _SHIPPING_LOCKS.get(key)
    if entry is None:
        return
    loop_ref, lock = entry
    if loop_ref() is not loop:
        return
    current = asyncio.current_task()
    holder = _SHIPPING_LOCK_HOLDERS.get(key)
    if lock.locked() and (holder is None or holder is current):
        _SHIPPING_LOCK_HOLDERS.pop(key, None)
        lock.release()


MODES = ("consolidate", "distribute")
SEND_MODES = {"keep": 1, "send": 2}
NOTIFY = ("none", "start", "all")


def city_id_from_saved(value):
    """An older menu saved whole cities: keep their id"""
    return value.get("id") if isinstance(value, dict) else value


def amounts_config(value, name, ignore_allowed):
    """The 5 resource amounts as a list; ``None`` means the resource is left out"""
    if isinstance(value, dict):
        unknown = [key for key in value if key not in RESOURCE_KEYS]
        if unknown:
            raise ValueError("{} has unknown resources {}, use {}".format(name, unknown, ", ".join(RESOURCE_KEYS)))
        value = [value.get(key) for key in RESOURCE_KEYS]
    if not isinstance(value, (list, tuple)) or len(value) != len(RESOURCE_KEYS):
        raise ValueError(
            '{} must be 5 amounts (wood, wine, marble, crystal, sulfur) or an object like {{"wood": 5000}}, got {!r}'.format(name, value)
        )
    amounts = []
    for key, amount in zip(RESOURCE_KEYS, value):
        if amount is None:
            amounts.append(None if ignore_allowed else 0)
        else:
            amounts.append(asInt(amount, "{}.{}".format(name, key), minimum=0))
    return amounts


def notify_from_saved(notify, telegram_enabled, notify_on_start):
    """An older menu saved two flags: telegram_enabled (every shipment) and notify_on_start"""
    if notify is not None:
        return notify
    if telegram_enabled:
        return "all"
    if notify_on_start:
        return "start"
    return "none"


async def prepare_resourceTransportManager(
    session, mode, origin_cities=None, destination_city=None, island=None, interval_hours=0, resource_config=None,
    useFreighters=False, send_mode=None, notify=None, origin_city=None, destination_cities=None,
    info=None, telegram_enabled=None, notify_on_start=None,
):
    """Checks the config of a resourceTransportManager task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    mode : str
        "consolidate": from origin_cities to destination_city; "distribute": from
        origin_city to each of destination_cities
    origin_cities, destination_city, origin_city, destination_cities : city ids
    island : int or str
        id or "X:Y" of destination_city's island, only when it is another player's city
    interval_hours : int
        0 sends once
    resource_config : list or dict
        consolidate "keep": amount to keep, 0 sends all, null leaves the resource out;
        consolidate "send" and distribute: amount to send
    useFreighters : bool
    send_mode : str
        "keep" or "send", for consolidate
    notify : str
        "none", "start" (when each round starts) or "all" (every shipment)
    info, telegram_enabled, notify_on_start :
        saved by older menus

    Returns
    -------
    config : dict
    """
    mode = str(mode).strip().lower()
    if mode not in MODES:
        raise ValueError('mode must be "consolidate" (several cities to one) or "distribute" (one city to several), got {!r}'.format(mode))
    interval_hours = asInt(interval_hours, "interval_hours", minimum=0)
    useFreighters = asBool(useFreighters, "useFreighters")
    notify = str(notify_from_saved(notify, telegram_enabled, notify_on_start)).strip().lower()
    if notify not in NOTIFY:
        raise ValueError('notify must be "none", "start" or "all", got {!r}'.format(notify))
    if notify != "none" and not (telegramDataIsValid(session) or discordDataIsValid(session)):
        raise ValueError('notify "{}" needs Telegram or Discord, set one of them up first (Options > Notifications) or use "none"'.format(notify))
    own_ids, _ = await getIdsOfCities(session)
    config = {"mode": mode, "interval_hours": interval_hours, "useFreighters": useFreighters, "notify": notify}

    if mode == "consolidate":
        if isinstance(send_mode, int) and not isinstance(send_mode, bool):
            send_mode = {1: "keep", 2: "send"}.get(send_mode, send_mode)
        send_mode = str(send_mode).strip().lower() if send_mode is not None else None
        if send_mode not in SEND_MODES:
            raise ValueError('send_mode must be "keep" (keep these amounts, send the rest) or "send" (send these amounts), got {!r}'.format(send_mode))
        if destination_city is None:
            raise ValueError("destination_city is needed")
        destination = asId(city_id_from_saved(destination_city), "destination_city")
        if not isinstance(origin_cities, (list, tuple)) or not origin_cities:
            raise ValueError("origin_cities must be a list of your city ids, got {!r}".format(origin_cities))
        origins = []
        for i, city in enumerate(origin_cities):
            city_id = await requireOwnCity(session, city_id_from_saved(city), "origin_cities[{}]".format(i))
            # like the menu, the destination does not send to itself
            if city_id != destination and city_id not in origins:
                origins.append(city_id)
        if not origins:
            raise ValueError("origin_cities has no city other than destination_city")
        amounts = amounts_config(resource_config, "resource_config", ignore_allowed=True)
        sends = any(a is not None for a in amounts) if send_mode == "keep" else any(a for a in amounts)
        if not sends:
            raise ValueError("resource_config sends nothing")
        config.update({"origin_cities": origins, "destination_city": destination, "send_mode": send_mode, "resource_config": amounts})
        if destination not in own_ids:
            if isinstance(island, dict):
                island = island.get("id")
            if island is None:
                raise ValueError('island is needed when destination_city is not your city: the id of its island or its "X:Y" coordinates')
            found = await get_island(session, island, "island")
            if not any(str(c.get("id")) == destination for c in found["cities"] if c.get("type") == "city"):
                raise ValueError("destination_city {} is not on island {}:{}".format(destination, found["x"], found["y"]))
            config["island"] = str(found["id"])
        return config

    if origin_city is None:
        raise ValueError("origin_city is needed")
    origin = await requireOwnCity(session, city_id_from_saved(origin_city), "origin_city")
    if not isinstance(destination_cities, (list, tuple)) or not destination_cities:
        raise ValueError("destination_cities must be a list of your city ids, got {!r}".format(destination_cities))
    destinations = []
    for i, city in enumerate(destination_cities):
        city_id = await requireOwnCity(session, city_id_from_saved(city), "destination_cities[{}]".format(i))
        if city_id != origin and city_id not in destinations:
            destinations.append(city_id)
    if not destinations:
        raise ValueError("destination_cities has no city other than origin_city")
    amounts = amounts_config(resource_config, "resource_config", ignore_allowed=False)
    if not any(amounts):
        raise ValueError("resource_config sends nothing")
    config.update({"origin_city": origin, "destination_cities": destinations, "resource_config": amounts})
    return config


@task("resourceTransportManager", prepare=prepare_resourceTransportManager)
async def do_it_unified(session, mode, origin_cities=None, destination_city=None, island=None, interval_hours=0, resource_config=None,
                        useFreighters=False, send_mode=None, notify=None, origin_city=None, destination_cities=None,
                        info="", telegram_enabled=None, notify_on_start=None):
    """The config holds city ids; the task reads the cities and islands from the game"""
    notify = notify_from_saved(notify, telegram_enabled, notify_on_start)
    # telegram_enabled: a message for every shipment; notify_on_start: one when each round starts
    every_shipment = True if notify == "all" else None
    on_start = notify in ("all", "start")
    own_ids, _ = await getIdsOfCities(session)

    if mode == "consolidate":
        origins = [getCity(await session.get(city_url + str(city_id_from_saved(city_id)))) for city_id in origin_cities]
        destination_id = str(city_id_from_saved(destination_city))
        if destination_id in own_ids:
            destination = getCity(await session.get(city_url + destination_id))
            dest_island = getIsland(await session.get(island_url + str(destination["islandId"])))
        else:
            island_id = island.get("id") if isinstance(island, dict) else island
            dest_island = getIsland(await session.get(island_url + str(island_id)))
            name = next((c.get("name") for c in dest_island["cities"] if str(c.get("id")) == destination_id), destination_id)
            destination = {"id": destination_id, "name": name, "islandId": str(dest_island["id"])}
        destination["isOwnCity"] = destination_id in own_ids
        setInfoSignal(session, "\nAuto-send resources from {} to {} every {} hour(s)\n".format(
            ", ".join(c["name"] for c in origins), destination["name"], interval_hours))
        send_mode = SEND_MODES.get(send_mode, send_mode)
        await do_it(session, origins, destination, dest_island, interval_hours, resource_config, useFreighters, send_mode, every_shipment, on_start)
    elif mode == "distribute":
        origin = getCity(await session.get(city_url + str(city_id_from_saved(origin_city))))
        destinations = [getCity(await session.get(city_url + str(city_id_from_saved(city_id)))) for city_id in destination_cities]
        setInfoSignal(session, "\nDistribute resources from {} to {} cities every {} hour(s)\n".format(
            origin["name"], len(destinations), interval_hours))
        await do_it_distribute(session, origin, destinations, interval_hours, [a or 0 for a in resource_config], useFreighters, every_shipment, on_start)


@configurator
async def resourceTransportManager(session, event, stdin_fd, predetermined_input):
    # Check telegram with skip option
    telegram_enabled = await checkTelegramData(session)
    if telegram_enabled is False:
        cont = await tui_confirm(
            "Resource Transport Manager",
            "Telegram notifications are not configured.\n\nDo you want to continue without notifications?",
            default=True,
            yes_label="Continue",
            no_label="Cancel",
        )
        if not cont:
            return None
        telegram_enabled = None  # Mark as intentionally skipped

    shipping_mode = await tui_select(
        "Resource Transport Manager",
        [
            ("consolidate", "Consolidate / Single Shipments (Multiple cities -> One destination)"),
            ("distribute", "Distribute (One city -> Multiple destinations)"),
        ],
        subtitle="Select shipping mode",
    )
    if shipping_mode is None:
        return None

    if shipping_mode == "consolidate":
        return await consolidateMode(session, telegram_enabled)
    return await distributeMode(session, telegram_enabled)


async def _configure_schedule_and_notify(telegram_enabled, title_prefix):
    """Prompt for notification mode (when Telegram is configured) and interval in hours."""
    fields = []
    if telegram_enabled is not None:
        fields.append(
            Field(
                key="notify",
                label="Notifications",
                kind="select",
                default="start",
                required=True,
                choices=[
                    ("start", "Partial — when each scheduled round starts"),
                    ("all", "All — every individual shipment"),
                    ("none", "None — no notifications"),
                ],
            )
        )
    fields.append(
        Field(
            key="interval_hours",
            label="Interval (hours)",
            kind="int",
            default=0,
            min_val=0,
            required=True,
            help_text="0 = one-time shipment; >= 1 = recurring every N hours",
        )
    )
    sched = await tui_form(
        f"{title_prefix} — Schedule & Notifications",
        fields,
        submit_label="Review Summary",
    )
    if sched is None:
        return None
    interval_hours = int(sched["interval_hours"])
    if telegram_enabled is None:
        return interval_hours, None, False
    notif = sched["notify"]
    if notif == "start":
        return interval_hours, None, True
    if notif == "all":
        return interval_hours, True, True
    return interval_hours, None, False


async def consolidateMode(session, telegram_enabled):
    """
    Multiple source cities -> Single destination city
    """
    try:
        useFreighters = await tui_select(
            "Resource Transport Manager — Ship Type",
            [
                (False, "Merchant ships"),
                (True, "Freighters"),
            ],
            subtitle="What type of ships do you want to use?",
        )
        if useFreighters is None:
            return None

        source_option = await tui_select(
            "Resource Transport Manager — Source Cities",
            [
                ("single", "Single city"),
                ("multiple", "Multiple cities"),
            ],
            subtitle="Select source city option",
        )
        if source_option is None:
            return None

        origin_cities = []
        if source_option == "single":
            origin_city = await chooseCity(
                session,
                title="Resource Transport Manager — Source City",
                allow_none=True,
            )
            if origin_city is None:
                return None
            origin_cities.append(origin_city)
        else:
            source_msg = "Toggle cities to EXCLUDE as sources (unchecked cities will send):"
            ignored_res = await ignoreCities(
                session,
                msg=source_msg,
                title="Resource Transport Manager — Source Cities",
                allow_none=True,
            )
            if ignored_res is None:
                return None
            source_city_ids, _source_cities_dict = ignored_res
            if not source_city_ids:
                await tui_message(
                    "Resource Transport Manager",
                    "No source cities selected.",
                    level="warning",
                )
                return None
            for city_id in source_city_ids:
                html = await session.get(city_url + city_id)
                origin_cities.append(getCity(html))

        if len(origin_cities) == 1:
            source_cities_summary = origin_cities[0]["name"]
        else:
            source_cities_summary = ", ".join(city["name"] for city in origin_cities)

        send_mode = await tui_select(
            "Resource Transport Manager — Sending Mode",
            [
                (1, "Keep reserve — send ALL resources EXCEPT reserve amount"),
                (2, "Send specific — send EXACT specified amounts"),
            ],
            subtitle=f"Source cities: {source_cities_summary}",
        )
        if send_mode is None:
            return None

        info_lines = [f"Source cities: {source_cities_summary}"]
        if send_mode == 1:
            info_lines.append("Blank = IGNORE resource | 0 = send ALL | >0 = keep reserve")
        else:
            info_lines.append("0 or blank = do NOT send | >0 = send exact amount")
            if len(origin_cities) == 1:
                html = await session.get(city_url + str(origin_cities[0]["id"]))
                single_city_data = getCity(html)
                avail_str = " | ".join(
                    f"{materials_names[i]}: {addThousandSeparator(single_city_data['availableResources'][i])}"
                    for i in range(len(materials_names))
                )
                info_lines.append(f"Available in {origin_cities[0]['name']}: {avail_str}")

        while True:
            fields = [
                Field(
                    key=RESOURCE_KEYS[i],
                    label=materials_names[i],
                    kind="int",
                    default="" if send_mode == 1 else 0,
                    min_val=0,
                    allow_empty=True,
                    help_text=(
                        "Blank = ignore, 0 = send all"
                        if send_mode == 1
                        else "0 or blank = don't send"
                    ),
                )
                for i in range(len(materials_names))
            ]
            form_vals = await tui_form(
                "Resource Transport Manager — Resources",
                fields,
                subtitle="Keep reserve mode" if send_mode == 1 else "Send specific amounts",
                info="\n".join(info_lines),
                submit_label="Choose Destination",
            )
            if form_vals is None:
                return None

            if send_mode == 1:
                resource_config = [form_vals[k] for k in RESOURCE_KEYS]
                has_any = any(a is not None for a in resource_config)
            else:
                resource_config = [
                    0 if form_vals[k] is None else int(form_vals[k])
                    for k in RESOURCE_KEYS
                ]
                has_any = any(a > 0 for a in resource_config)

            if not has_any:
                await tui_message(
                    "Resource Transport Manager",
                    "Configure at least one resource to send.",
                    level="warning",
                )
                continue
            break

        destination_type = await tui_select(
            "Resource Transport Manager — Destination Type",
            [
                ("internal", "Internal city (choose from your cities)"),
                ("external", "External city (enter island coordinates)"),
            ],
            subtitle=f"Source cities: {source_cities_summary}",
        )
        if destination_type is None:
            return None

        if destination_type == "external":
            while True:
                coords = await tui_form(
                    "Resource Transport Manager — Island Coordinates",
                    [
                        Field("x", "X coordinate", kind="int", min_val=0, max_val=100, required=True),
                        Field("y", "Y coordinate", kind="int", min_val=0, max_val=100, required=True),
                    ],
                    subtitle="Enter destination island coordinates [X:Y]",
                    submit_label="Find Island",
                )
                if coords is None:
                    return None

                x_coord, y_coord = coords["x"], coords["y"]
                html = await session.get(f"view=island&xcoord={x_coord}&ycoord={y_coord}")
                try:
                    island = getIsland(html)
                except Exception:
                    await tui_message(
                        "Resource Transport Manager",
                        f"Could not find island at [{x_coord}:{y_coord}].",
                        level="error",
                    )
                    continue

                cities_on_island = [c for c in island["cities"] if c["type"] == "city"]
                if not cities_on_island:
                    await tui_message(
                        "Resource Transport Manager",
                        f"Island [{x_coord}:{y_coord}] has no cities.",
                        level="warning",
                    )
                    continue

                city_choices = [
                    (
                        c,
                        f"{decodeUnicodeEscape(c.get('name', 'Unknown'))} ({decodeUnicodeEscape(c.get('Name', 'Unknown'))})",
                    )
                    for c in cities_on_island
                ]
                destination_city_data = await tui_select(
                    "Resource Transport Manager — Select External City",
                    city_choices,
                    subtitle=(
                        f"Island: {island['name']} [{island['x']}:{island['y']}] "
                        f"({materials_names[int(island['tradegood'])]})"
                    ),
                    cancel_label="Re-enter Coords",
                )
                if destination_city_data is None:
                    continue

                destination_city_id = destination_city_data["id"]
                is_own_city = (
                    destination_city_data.get("state", "") == ""
                    and destination_city_data.get("Name", "") == session.username
                )
                if is_own_city:
                    html = await session.get(city_url + str(destination_city_id))
                    destination_city = getCity(html)
                else:
                    destination_city = {
                        "id": str(destination_city_id),
                        "name": decodeUnicodeEscape(
                            destination_city_data.get("name", str(destination_city_id))
                        ),
                        "islandId": str(island["id"]),
                    }
                destination_city["isOwnCity"] = is_own_city

                confirm_dest = await tui_confirm(
                    "Confirm Destination",
                    (
                        f"Selected: {destination_city['name']}\n"
                        f"Player:   {destination_city_data.get('Name', 'Unknown')}\n"
                        f"Island:   {island['name']} [{island['x']}:{island['y']}]"
                    ),
                    default=True,
                    yes_label="Confirm",
                    no_label="Re-select",
                )
                if confirm_dest is None:
                    return None
                if confirm_dest:
                    break
        else:
            destination_city = await chooseCity(
                session,
                title="Resource Transport Manager — Destination City",
                allow_none=True,
            )
            if destination_city is None:
                return None
            html = await session.get(city_url + str(destination_city["id"]))
            destination_city = getCity(html)
            island_id = destination_city["islandId"]
            html = await session.get(island_url + island_id)
            island = getIsland(html)
            destination_city["isOwnCity"] = True

        # AUTOMATICALLY EXCLUDE destination city from origin cities if present
        origin_cities = [
            city for city in origin_cities if str(city["id"]) != str(destination_city["id"])
        ]
        if len(origin_cities) == 0:
            await tui_message(
                "Resource Transport Manager",
                "No source cities remaining after excluding the destination city.",
                level="error",
            )
            return None

        sched_res = await _configure_schedule_and_notify(
            telegram_enabled, "Resource Transport Manager"
        )
        if sched_res is None:
            return None
        interval_hours, telegram_enabled, notify_on_start = sched_res

        # Calculate total resources to be sent from all cities
        total_resources_to_send = [0] * len(materials_names)
        grand_total = 0
        for origin_city in origin_cities:
            html = await session.get(city_url + str(origin_city["id"]))
            origin_city_data = getCity(html)
            for i in range(len(materials_names)):
                if resource_config[i] is None:
                    continue
                available = origin_city_data["availableResources"][i]
                if send_mode == 1:
                    sendable = (
                        available
                        if resource_config[i] == 0
                        else max(0, available - resource_config[i])
                    )
                else:
                    sendable = (
                        0
                        if resource_config[i] == 0
                        else min(resource_config[i], available)
                    )
                total_resources_to_send[i] += sendable
                grand_total += sendable

        summary_lines = [
            f"Ship type:   {'Freighters' if useFreighters else 'Merchant ships'}",
            f"Mode:        {'Keep reserve' if send_mode == 1 else 'Send specific amounts'}",
            f"Sources ({len(origin_cities)}): {', '.join(c['name'] for c in origin_cities)}",
            f"Destination: {destination_city['name']} [{island['x']}:{island['y']}]",
            f"Schedule:    {f'Every {interval_hours} hour(s)' if interval_hours > 0 else 'One-time shipment'}",
            "",
            "Resource Configuration:",
        ]
        for i, resource in enumerate(materials_names):
            if send_mode == 1:
                if resource_config[i] is None:
                    summary_lines.append(f"  {resource:<10} IGNORED")
                elif resource_config[i] == 0:
                    summary_lines.append(f"  {resource:<10} Send ALL")
                else:
                    summary_lines.append(
                        f"  {resource:<10} Keep {addThousandSeparator(resource_config[i])}"
                    )
            else:
                if resource_config[i] is None or resource_config[i] == 0:
                    summary_lines.append(f"  {resource:<10} NOT sending")
                else:
                    summary_lines.append(
                        f"  {resource:<10} Send {addThousandSeparator(resource_config[i])}"
                    )

        summary_lines.append("")
        summary_lines.append(
            f"Estimated total to send now: {addThousandSeparator(grand_total)}"
        )

        proceed = await tui_confirm(
            "Confirm Consolidation Schedule",
            "\n".join(summary_lines),
            default=True,
            yes_label="Start Task",
            no_label="Cancel",
        )
        if not proceed:
            return None

    except KeyboardInterrupt:
        return None

    # the task reads the cities and the island again: the config only holds their ids
    config = {
        "session": session,
        "mode": "consolidate",
        "origin_cities": [str(city["id"]) for city in origin_cities],
        "destination_city": str(destination_city["id"]),
        "interval_hours": interval_hours,
        "resource_config": resource_config,
        "useFreighters": useFreighters,
        "send_mode": "keep" if send_mode == 1 else "send",
        "notify": notify_from_saved(None, telegram_enabled, notify_on_start),
    }
    if not destination_city["isOwnCity"]:
        config["island"] = str(island["id"])
    return config


async def distributeMode(session, telegram_enabled):
    """
    Single source city -> Multiple destination cities
    """
    try:
        useFreighters = await tui_select(
            "Resource Transport Manager — Ship Type",
            [
                (False, "Merchant ships"),
                (True, "Freighters"),
            ],
            subtitle="What type of ships do you want to use?",
        )
        if useFreighters is None:
            return None

        origin_city = await chooseCity(
            session,
            title="Resource Transport Manager — Source City",
            allow_none=True,
        )
        if origin_city is None:
            return None

        dest_msg = (
            f"Toggle cities to EXCLUDE as destinations "
            f"({origin_city['name']} is excluded automatically):"
        )
        ignored_res = await ignoreCities(
            session,
            msg=dest_msg,
            title="Resource Transport Manager — Destination Cities",
            allow_none=True,
        )
        if ignored_res is None:
            return None
        destination_city_ids, _destination_cities_dict = ignored_res

        source_city_id = str(origin_city["id"])
        destination_city_ids = [
            str(cid) for cid in destination_city_ids if str(cid) != source_city_id
        ]
        if not destination_city_ids:
            await tui_message(
                "Resource Transport Manager",
                "No valid destination cities selected.",
                level="warning",
            )
            return None

        destination_cities = []
        for city_id in destination_city_ids:
            html = await session.get(city_url + city_id)
            destination_cities.append(getCity(html))

        dest_cities_summary = ", ".join(city["name"] for city in destination_cities)
        while True:
            fields = [
                Field(
                    key=RESOURCE_KEYS[i],
                    label=materials_names[i],
                    kind="int",
                    default=0,
                    min_val=0,
                    allow_empty=True,
                    help_text="Amount to send to EACH destination (0 or blank = skip)",
                )
                for i in range(len(materials_names))
            ]
            form_vals = await tui_form(
                "Resource Transport Manager — Resources per City",
                fields,
                subtitle=f"From {origin_city['name']} -> {dest_cities_summary}",
                submit_label="Configure Schedule",
            )
            if form_vals is None:
                return None

            resource_config = [
                0 if form_vals[k] is None else int(form_vals[k])
                for k in RESOURCE_KEYS
            ]
            if not any(resource_config):
                await tui_message(
                    "Resource Transport Manager",
                    "Enter at least one resource amount greater than 0.",
                    level="warning",
                )
                continue
            break

        sched_res = await _configure_schedule_and_notify(
            telegram_enabled, "Resource Transport Manager"
        )
        if sched_res is None:
            return None
        interval_hours, telegram_enabled, notify_on_start = sched_res

        total_resources_needed = [
            amount * len(destination_cities) for amount in resource_config
        ]
        grand_total = sum(total_resources_needed)

        summary_lines = [
            f"Ship type:    {'Freighters' if useFreighters else 'Merchant ships'}",
            f"Source city:  {origin_city['name']}",
            f"Destinations ({len(destination_cities)}): {dest_cities_summary}",
            f"Schedule:     {f'Every {interval_hours} hour(s)' if interval_hours > 0 else 'One-time shipment'}",
            "",
            "Resources per destination:",
        ]
        for i, resource in enumerate(materials_names):
            if resource_config[i] > 0:
                summary_lines.append(
                    f"  {resource:<10} {addThousandSeparator(resource_config[i])} "
                    f"(total: {addThousandSeparator(total_resources_needed[i])})"
                )
        summary_lines.append("")
        summary_lines.append(f"Grand total needed: {addThousandSeparator(grand_total)}")

        proceed = await tui_confirm(
            "Confirm Distribution Schedule",
            "\n".join(summary_lines),
            default=True,
            yes_label="Start Task",
            no_label="Cancel",
        )
        if not proceed:
            return None

    except KeyboardInterrupt:
        return None

    # the task reads the cities again: the config only holds their ids
    return {
        "session": session,
        "mode": "distribute",
        "origin_city": str(origin_city["id"]),
        "destination_cities": [str(city["id"]) for city in destination_cities],
        "interval_hours": interval_hours,
        "resource_config": resource_config,
        "useFreighters": useFreighters,
        "notify": notify_from_saved(None, telegram_enabled, notify_on_start),
    }


async def do_it(session, origin_cities, destination_city, island, interval_hours, resource_config, useFreighters, send_mode, telegram_enabled, notify_on_start):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    origin_cities : list[dict]
    destination_city : dict
    island : dict
    interval_hours : int
    resource_config : list
    useFreighters : bool
    send_mode : int
    telegram_enabled : bool or None
    notify_on_start : bool
    """
    
    first_run = True
    next_run_time = datetime.datetime.now()
    total_shipments = 0
    consecutive_failures = 0  # Track consecutive lock acquisition failures
    
    while True:
        current_time = datetime.datetime.now()
        
        if current_time < next_run_time and not first_run:
            await asyncio.sleep(60)
            continue
        
        # Send start notification if enabled
        if notify_on_start:
            # Calculate total resources to be sent this cycle
            total_resources_this_cycle = [0] * len(materials_names)
            grand_total_this_cycle = 0
            
            for origin_city in origin_cities:
                html_temp = await session.get(city_url + str(origin_city['id']))
                origin_city_temp = getCity(html_temp)
                
                for i, resource in enumerate(materials_names):
                    if resource_config[i] is None:
                        continue
                    
                    available = origin_city_temp['availableResources'][i]
                    
                    if send_mode == 1:
                        if resource_config[i] == 0:
                            sendable = available
                        else:
                            sendable = max(0, available - resource_config[i])
                    else:
                        if resource_config[i] == 0:
                            sendable = 0
                        else:
                            sendable = min(resource_config[i], available)
                    
                    total_resources_this_cycle[i] += sendable
                    grand_total_this_cycle += sendable
            
            # Send notification
            resources_list = []
            for i, amount in enumerate(total_resources_this_cycle):
                if amount > 0:
                    resources_list.append(f"{addThousandSeparator(amount)} {materials_names[i]}")
            
            if resources_list:
                source_cities_names = ', '.join([city['name'] for city in origin_cities])
                ship_type_name = "freighters" if useFreighters else "merchant ships"
                start_msg = f"🚢 SHIPMENT STARTING\nAccount: {session.username}\nFrom: {source_cities_names}\nTo: [{island['x']}:{island['y']}] {destination_city['name']}\nShip type: {ship_type_name}\nTotal resources: {', '.join(resources_list)}\nGrand total: {addThousandSeparator(grand_total_this_cycle)}"
                await sendToBot(session, start_msg)
        
        # Get updated destination city data once per cycle. Only for an own city: getCity
        # marks every city as own, and another player's city has no storage data for us
        if destination_city.get('isOwnCity', False):
            html = await session.get(city_url + str(destination_city['id']))
            destination_city = getCity(html)
        
        # Loop through each origin city
        for origin_city in origin_cities:
            # Get updated origin city data
            html = await session.get(city_url + str(origin_city['id']))
            origin_city = getCity(html)
        
            # Calculate resources to send
            toSend = [0] * len(materials_names)
            total_to_send = 0
            
            for i, resource in enumerate(materials_names):
                # Skip if resource is ignored (None)
                if resource_config[i] is None:
                    toSend[i] = 0
                    continue
                
                available = origin_city['availableResources'][i]
                
                if send_mode == 1:
                    # Mode 1: Send all EXCEPT reserves (keep X, send rest)
                    if resource_config[i] == 0:
                        # Send all
                        sendable = available
                    else:
                        # Keep reserve, send excess
                        sendable = max(0, available - resource_config[i])
                else:
                    # Mode 2: Send SPECIFIC amounts (send exactly X)
                    if resource_config[i] == 0:
                        # Don't send
                        sendable = 0
                    else:
                        # Send specific amount (up to what's available)
                        sendable = min(resource_config[i], available)
                
                # Check destination space
                if destination_city.get('isOwnCity', False):
                    destination_space = destination_city['freeSpaceForResources'][i]
                    sendable = min(sendable, destination_space)
                
                toSend[i] = sendable
                total_to_send += sendable
            
            # Send resources if there's anything to send
            if total_to_send > 0:
                # Check for available ships every 2 minutes until we can send
                ship_type = 'freighters' if useFreighters else 'merchant ships'
                ships_available = False
                ship_check_start = time.time()
                
                while not ships_available:
                    # Check ship availability
                    if useFreighters:
                        available_ships = await getAvailableFreighters(session)
                    else:
                        available_ships = await getAvailableShips(session)
                    
                    if available_ships > 0:
                        ships_available = True
                        session.setStatus(
                            f"{origin_city['name']} -> {destination_city['name']} | Found {available_ships} {ship_type}, attempting to send..."
                        )
                    else:
                        # No ships available, wait 2 minutes and check again
                        wait_time = 120
                        elapsed = int(time.time() - ship_check_start)
                        session.setStatus(
                            f"{origin_city['name']} -> {destination_city['name']} | Waiting for {ship_type} (checked for {elapsed}s)..."
                        )
                        await asyncio.sleep(wait_time)
                
                # Try to acquire shipping lock with retries
                max_retries = 3
                retry_count = 0
                lock_acquired = False
                
                while retry_count < max_retries and not lock_acquired:
                    session.setStatus(
                        f"{origin_city['name']} -> {destination_city['name']} | Waiting for shipping lock (attempt {retry_count + 1}/{max_retries})..."
                    )
                    
                    if await acquire_shipping_lock(session, use_freighters=useFreighters, timeout=300):
                        lock_acquired = True
                    else:
                        retry_count += 1
                        if retry_count < max_retries and telegram_enabled:
                            msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{island['x']}:{island['y']}] {destination_city['name']}\nProblem: Failed to acquire shipping lock on attempt {retry_count}/{max_retries}\nAction: Retrying in 1 minute..."
                            await sendToBot(session, msg)
                        await asyncio.sleep(60)  # Wait 1 minute before retry
            
                if lock_acquired:
                    try:
                        route = (
                            origin_city,
                            destination_city,
                            island["id"],
                            *toSend,
                        )
                        
                        session.setStatus(
                            f"{origin_city['name']} -> {destination_city['name']} | Sending resources..."
                        )
                        
                        await executeRoutes(session, [route], useFreighters)
                        total_shipments += 1
                        
                        # Reset consecutive failures on success
                        consecutive_failures = 0
                        
                        # Calculate ships used
                        ship_capacity, freighter_capacity = await getShipCapacity(session)
                        capacity = freighter_capacity if useFreighters else ship_capacity
                        ships_used = (total_to_send + capacity - 1) // capacity  # Ceiling division
                        ship_type_name = "freighters" if useFreighters else "merchant ships"
                        
                        # Create summary message
                        resources_sent = []
                        for i, amount in enumerate(toSend):
                            if amount > 0:
                                resources_sent.append(f"{addThousandSeparator(amount)} {materials_names[i]}")
                        
                        if telegram_enabled:
                            msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{island['x']}:{island['y']}] {destination_city['name']}\nShips: {ships_used} {ship_type_name}\nSent: {', '.join(resources_sent)}"
                            await sendToBot(session, msg)
                        
                    finally:
                        release_shipping_lock(session, use_freighters=useFreighters)
                else:
                    # Failed all retry attempts
                    consecutive_failures += 1
                    if telegram_enabled:
                        msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{island['x']}:{island['y']}] {destination_city['name']}\nProblem: Could not acquire shipping lock\nAttempts: {max_retries}\nConsecutive failures: {consecutive_failures}\nAction: Skipping this cycle"
                        await sendToBot(session, msg)
                    
                    # Alert if too many consecutive failures
                    if consecutive_failures >= 3 and telegram_enabled:
                        alert_msg = f"⚠️ WARNING\nAccount: {session.username}\nFrom: {origin_city['name']}\nTo: [{island['x']}:{island['y']}] {destination_city['name']}\nProblem: {consecutive_failures} consecutive shipping failures\nPlease check for issues!"
                        await sendToBot(session, alert_msg)
            else:
                if telegram_enabled:
                    msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{island['x']}:{island['y']}] {destination_city['name']}\nStatus: No resources to send (all below thresholds or no space)"
                    await sendToBot(session, msg)
        
        # End of origin cities loop
        
        # Exit if one-time shipment (interval = 0)
        if interval_hours == 0:
            source_cities_names = ', '.join([city['name'] for city in origin_cities])
            session.setStatus(f"One-time shipment completed: {source_cities_names} -> {destination_city['name']}")
            return
        
        # Schedule next run for recurring shipments
        next_run_time = datetime.datetime.now() + datetime.timedelta(hours=interval_hours)
        
        # Create summary of all source cities for status
        source_cities_names = ', '.join([city['name'] for city in origin_cities])
        
        session.setStatus(
            f"{source_cities_names} -> {destination_city['name']} | Shipments: {total_shipments} | Next: {getDateTime(next_run_time.timestamp())}"
        )
        
        first_run = False
        await asyncio.sleep(60 * 60)  # Sleep for 1 hour, then check if it's time


async def do_it_distribute(session, origin_city, destination_cities, interval_hours, resource_config, useFreighters, telegram_enabled, notify_on_start):
    """
    Distribute resources from one city to multiple destinations
    
    Parameters
    ----------
    session : ikabot.web.session.Session
    origin_city : dict
    destination_cities : list[dict]
    interval_hours : int
    resource_config : list
    useFreighters : bool
    telegram_enabled : bool or None
    notify_on_start : bool
    """
    
    first_run = True
    next_run_time = datetime.datetime.now()
    total_shipments = 0
    consecutive_failures = 0
    
    while True:
        current_time = datetime.datetime.now()
        
        if current_time < next_run_time and not first_run:
            await asyncio.sleep(60)
            continue
        
        # Send start notification if enabled
        if notify_on_start:
            # Calculate total resources needed
            total_resources_needed = [amount * len(destination_cities) for amount in resource_config]
            grand_total = sum(total_resources_needed)
            
            resources_list = []
            for i, amount in enumerate(total_resources_needed):
                if amount > 0:
                    resources_list.append(f"{addThousandSeparator(amount)} {materials_names[i]}")
            
            if resources_list:
                dest_names = ', '.join([city['name'] for city in destination_cities])
                ship_type_name = "freighters" if useFreighters else "merchant ships"
                start_msg = f"🚢 SHIPMENT STARTING\nAccount: {session.username}\nFrom: {origin_city['name']}\nTo: {len(destination_cities)} cities ({dest_names})\nShip type: {ship_type_name}\nTotal resources: {', '.join(resources_list)}\nGrand total: {addThousandSeparator(grand_total)}"
                await sendToBot(session, start_msg)
        
        # Get updated origin city data once per cycle
        html = await session.get(city_url + str(origin_city['id']))
        origin_city = getCity(html)
        
        # Get origin island data
        origin_island_id = origin_city['islandId']
        html_island = await session.get(island_url + str(origin_island_id))
        origin_island = getIsland(html_island)
        
        # Loop through each destination city
        for destination_city in destination_cities:
            # Get updated destination city data
            html = await session.get(city_url + str(destination_city['id']))
            destination_city = getCity(html)
            
            # Get destination island data
            dest_island_id = destination_city['islandId']
            html_dest_island = await session.get(island_url + str(dest_island_id))
            dest_island = getIsland(html_dest_island)
            
            # Calculate resources to send
            toSend = [0] * len(materials_names)
            total_to_send = 0
            
            for i, resource in enumerate(materials_names):
                # Skip if not configured
                if resource_config[i] == 0:
                    toSend[i] = 0
                    continue
                
                available = origin_city['availableResources'][i]
                requested = resource_config[i]
                
                # Send up to the requested amount
                sendable = min(requested, available)
                
                # Check destination space
                if destination_city.get('isOwnCity', True):  # Assume own city in distribute mode
                    destination_space = destination_city['freeSpaceForResources'][i]
                    sendable = min(sendable, destination_space)
                
                toSend[i] = sendable
                total_to_send += sendable
            
            # Send resources if there's anything to send
            if total_to_send > 0:
                # Check for available ships
                ship_type = 'freighters' if useFreighters else 'merchant ships'
                ships_available = False
                ship_check_start = time.time()
                
                while not ships_available:
                    if useFreighters:
                        available_ships = await getAvailableFreighters(session)
                    else:
                        available_ships = await getAvailableShips(session)
                    
                    if available_ships > 0:
                        ships_available = True
                        session.setStatus(
                            f"{origin_city['name']} -> {destination_city['name']} | Found {available_ships} {ship_type}, attempting to send..."
                        )
                    else:
                        wait_time = 120
                        elapsed = int(time.time() - ship_check_start)
                        session.setStatus(
                            f"{origin_city['name']} -> {destination_city['name']} | Waiting for {ship_type} (checked for {elapsed}s)..."
                        )
                        await asyncio.sleep(wait_time)
                
                # Try to acquire shipping lock with retries
                max_retries = 3
                retry_count = 0
                lock_acquired = False
                
                while retry_count < max_retries and not lock_acquired:
                    session.setStatus(
                        f"{origin_city['name']} -> {destination_city['name']} | Waiting for shipping lock (attempt {retry_count + 1}/{max_retries})..."
                    )
                    
                    if await acquire_shipping_lock(session, use_freighters=useFreighters, timeout=300):
                        lock_acquired = True
                    else:
                        retry_count += 1
                        if retry_count < max_retries and telegram_enabled:
                            msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{dest_island['x']}:{dest_island['y']}] {destination_city['name']}\nProblem: Failed to acquire shipping lock on attempt {retry_count}/{max_retries}\nAction: Retrying in 1 minute..."
                            await sendToBot(session, msg)
                        await asyncio.sleep(60)
                
                if lock_acquired:
                    try:
                        route = (
                            origin_city,
                            destination_city,
                            dest_island["id"],
                            *toSend,
                        )
                        
                        session.setStatus(
                            f"{origin_city['name']} -> {destination_city['name']} | Sending resources..."
                        )
                        
                        await executeRoutes(session, [route], useFreighters)
                        total_shipments += 1
                        
                        # Reset consecutive failures on success
                        consecutive_failures = 0
                        
                        # Calculate ships used
                        ship_capacity, freighter_capacity = await getShipCapacity(session)
                        capacity = freighter_capacity if useFreighters else ship_capacity
                        ships_used = (total_to_send + capacity - 1) // capacity  # Ceiling division
                        ship_type_name = "freighters" if useFreighters else "merchant ships"
                        
                        # Create summary message
                        resources_sent = []
                        for i, amount in enumerate(toSend):
                            if amount > 0:
                                resources_sent.append(f"{addThousandSeparator(amount)} {materials_names[i]}")
                        
                        if telegram_enabled:
                            msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{dest_island['x']}:{dest_island['y']}] {destination_city['name']}\nShips: {ships_used} {ship_type_name}\nSent: {', '.join(resources_sent)}"
                            await sendToBot(session, msg)
                        
                    finally:
                        release_shipping_lock(session, use_freighters=useFreighters)
                else:
                    # Failed all retry attempts
                    consecutive_failures += 1
                    if telegram_enabled:
                        msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{dest_island['x']}:{dest_island['y']}] {destination_city['name']}\nProblem: Could not acquire shipping lock\nAttempts: {max_retries}\nConsecutive failures: {consecutive_failures}\nAction: Skipping this destination"
                        await sendToBot(session, msg)
                    
                    if consecutive_failures >= 3 and telegram_enabled:
                        alert_msg = f"⚠️ WARNING\nAccount: {session.username}\nFrom: {origin_city['name']}\nTo: [{dest_island['x']}:{dest_island['y']}] {destination_city['name']}\nProblem: {consecutive_failures} consecutive shipping failures\nPlease check for issues!"
                        await sendToBot(session, alert_msg)
            else:
                if telegram_enabled:
                    msg = f"Account: {session.username}\nFrom: {origin_city['name']}\nTo: [{dest_island['x']}:{dest_island['y']}] {destination_city['name']}\nStatus: No resources to send (insufficient or no space)"
                    await sendToBot(session, msg)
        
        # End of destination cities loop
        
        # Exit if one-time shipment
        if interval_hours == 0:
            dest_names = ', '.join([city['name'] for city in destination_cities])
            session.setStatus(f"One-time distribution completed: {origin_city['name']} -> {dest_names}")
            return
        
        # Schedule next run
        next_run_time = datetime.datetime.now() + datetime.timedelta(hours=interval_hours)
        
        dest_names = ', '.join([city['name'] for city in destination_cities])
        session.setStatus(
            f"{origin_city['name']} -> {len(destination_cities)} cities | Shipments: {total_shipments} | Next: {getDateTime(next_run_time.timestamp())}"
        )
        
        first_run = False
        await asyncio.sleep(60 * 60)  # Sleep for 1 hour, then check if it's time


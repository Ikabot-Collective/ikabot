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
    format_city_choices,
    getIdsOfCities,
    getShipCapacity,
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
    if notify != "none" and not (
        await telegramDataIsValidAsync(session)
        or await discordDataIsValidAsync(session)
    ):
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


@task("resourceTransportManager", prepare=prepare_resourceTransportManager, prepare_in_menu=True)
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
    try:
        own_ids, own_cities = await getIdsOfCities(session)
        if not own_ids:
            await tui_message(
                "Resource Transport Manager",
                "No cities found for this account.",
                level="warning",
            )
            return None

        city_opts = format_city_choices(own_ids, own_cities)
        all_city_ids = [cid for cid, _lbl in city_opts]
        notifications_available = bool(
            await telegramDataIsValidAsync(session)
            or await discordDataIsValidAsync(session)
        )

        def _city_name(cid):
            return decodeUnicodeEscape(
                str(own_cities.get(str(cid), {}).get("name", cid))
            )

        def _city_coords(cid):
            raw = str(own_cities.get(str(cid), {}).get("coords", "") or "").strip()
            return f" {raw}" if raw else ""

        def _consolidate_origin_choices(vals):
            if vals.get("destination_type") == "internal":
                dest_id = vals.get("destination_city")
                return [(cid, lbl) for cid, lbl in city_opts if cid != dest_id]
            return list(city_opts)

        def _form_info(vals):
            mode = vals.get("mode", "consolidate")
            ship_lbl = "Freighters" if vals.get("use_freighters") else "Merchant ships"
            if mode == "consolidate":
                src_mode = vals.get("source_mode", "multiple")
                if src_mode == "single":
                    src = _city_name(vals.get("origin_city_single", ""))
                else:
                    srcs = vals.get("origin_cities") or []
                    src = f"{len(srcs)} city(ies)"
                if vals.get("destination_type") == "external":
                    x = vals.get("x")
                    y = vals.get("y")
                    coords = f"[{x}:{y}]" if x is not None and y is not None else "[?:?]"
                    dst = f"External {coords}"
                else:
                    dst = _city_name(vals.get("destination_city", ""))
                return f"Consolidate | {src} -> {dst} | Ships: {ship_lbl}"
            origin_lbl = _city_name(vals.get("origin_city", ""))
            dests = vals.get("destination_cities") or []
            return f"Distribute | {origin_lbl} -> {len(dests)} city(ies) | Ships: {ship_lbl}"

        defaults = {
            "mode": "consolidate",
            "use_freighters": False,
            "destination_type": "internal" if len(city_opts) > 1 else "external",
            "destination_city": city_opts[0][0],
            "x": "",
            "y": "",
            "source_mode": "multiple" if len(city_opts) > 2 else "single",
            "origin_city_single": city_opts[1][0] if len(city_opts) > 1 else city_opts[0][0],
            "origin_cities": list(all_city_ids),
            "origin_city": city_opts[0][0],
            "destination_cities": list(all_city_ids),
            "send_mode": "keep",
            "interval_hours": 0,
            "notify": "start" if notifications_available else "none",
        }
        for key in RESOURCE_KEYS:
            defaults[f"keep_{key}"] = ""
            defaults[f"send_{key}"] = 0

        while True:
            mode_choices = (
                [
                    ("consolidate", "Consolidate (Multiple/Single cities -> One destination)"),
                    ("distribute", "Distribute (One city -> Multiple destinations)"),
                ]
                if len(city_opts) > 1
                else [("consolidate", "Consolidate (Send to external destination)")]
            )
            dest_type_choices = (
                [
                    ("internal", "Internal city (your cities)"),
                    ("external", "External city (island coordinates)"),
                ]
                if len(city_opts) > 1
                else [("external", "External city (island coordinates)")]
            )

            fields = [
                Field(
                    key="mode",
                    label="Transport mode",
                    kind="select",
                    default=defaults["mode"],
                    required=True,
                    section="Mode",
                    choices=mode_choices,
                ),
                Field(
                    key="use_freighters",
                    label="Ship type",
                    kind="select",
                    default=defaults["use_freighters"],
                    required=True,
                    choices=[
                        (False, "Merchant ships"),
                        (True, "Freighters"),
                    ],
                ),
                # --- Route (consolidate) ---
                Field(
                    key="destination_type",
                    label="Destination type",
                    kind="select",
                    default=defaults["destination_type"],
                    required=True,
                    section="Route",
                    choices=dest_type_choices,
                    visible_when=lambda v: v.get("mode") == "consolidate",
                ),
                Field(
                    key="destination_city",
                    label="Destination city",
                    kind="select",
                    default=defaults["destination_city"],
                    required=True,
                    indent=2,
                    choices=city_opts,
                    visible_when=lambda v: (
                        v.get("mode") == "consolidate"
                        and v.get("destination_type") == "internal"
                    ),
                ),
                Field(
                    key="x",
                    label="Island X coord",
                    kind="int",
                    default=defaults["x"],
                    min_val=0,
                    max_val=100,
                    required=True,
                    indent=2,
                    visible_when=lambda v: (
                        v.get("mode") == "consolidate"
                        and v.get("destination_type") == "external"
                    ),
                ),
                Field(
                    key="y",
                    label="Island Y coord",
                    kind="int",
                    default=defaults["y"],
                    min_val=0,
                    max_val=100,
                    required=True,
                    indent=2,
                    visible_when=lambda v: (
                        v.get("mode") == "consolidate"
                        and v.get("destination_type") == "external"
                    ),
                ),
                Field(
                    key="source_mode",
                    label="Source cities",
                    kind="select",
                    default=defaults["source_mode"],
                    required=True,
                    choices=[
                        ("single", "Single city"),
                        ("multiple", "Multiple cities"),
                    ],
                    visible_when=lambda v: v.get("mode") == "consolidate",
                ),
                Field(
                    key="origin_city_single",
                    label="Origin city",
                    kind="select",
                    default=defaults["origin_city_single"],
                    required=True,
                    indent=2,
                    choices_fn=_consolidate_origin_choices,
                    visible_when=lambda v: (
                        v.get("mode") == "consolidate"
                        and v.get("source_mode") == "single"
                    ),
                ),
                Field(
                    key="origin_cities",
                    label="Origin cities",
                    kind="multi_select",
                    default=defaults["origin_cities"],
                    indent=2,
                    require_one=True,
                    choices_fn=_consolidate_origin_choices,
                    visible_when=lambda v: (
                        v.get("mode") == "consolidate"
                        and v.get("source_mode") == "multiple"
                    ),
                    help_text="Toggle cities that will send resources",
                ),
                # --- Route (distribute) ---
                Field(
                    key="origin_city",
                    label="Origin city",
                    kind="select",
                    default=defaults["origin_city"],
                    required=True,
                    choices=city_opts,
                    visible_when=lambda v: v.get("mode") == "distribute",
                ),
                Field(
                    key="destination_cities",
                    label="Destination cities",
                    kind="multi_select",
                    default=defaults["destination_cities"],
                    indent=2,
                    require_one=True,
                    choices_fn=lambda v: [
                        (cid, lbl)
                        for cid, lbl in city_opts
                        if cid != v.get("origin_city")
                    ],
                    visible_when=lambda v: v.get("mode") == "distribute",
                    help_text="Toggle cities that will receive resources",
                ),
                # --- Resources ---
                Field(
                    key="send_mode",
                    label="Sending mode",
                    kind="select",
                    default=defaults["send_mode"],
                    required=True,
                    section="Resources",
                    choices=[
                        ("keep", "Keep reserve — send ALL except reserve"),
                        ("send", "Send specific — send EXACT amounts"),
                    ],
                    visible_when=lambda v: v.get("mode") == "consolidate",
                ),
            ]
            for i, key in enumerate(RESOURCE_KEYS):
                fields.append(
                    Field(
                        key=f"keep_{key}",
                        label=f"Keep {materials_names[i]}",
                        kind="int",
                        default=defaults[f"keep_{key}"],
                        min_val=0,
                        allow_empty=True,
                        indent=2,
                        help_text="Blank = ignore | 0 = send all | >0 = keep reserve",
                        visible_when=lambda v: (
                            v.get("mode") == "consolidate"
                            and v.get("send_mode") == "keep"
                        ),
                    )
                )
            for i, key in enumerate(RESOURCE_KEYS):
                fields.append(
                    Field(
                        key=f"send_{key}",
                        label=f"Send {materials_names[i]}",
                        kind="int",
                        default=defaults[f"send_{key}"],
                        min_val=0,
                        allow_empty=True,
                        indent=2,
                        help_text="0 or blank = don't send | >0 = exact amount",
                        visible_when=lambda v: (
                            v.get("mode") == "distribute"
                            or v.get("send_mode") == "send"
                        ),
                    )
                )
            # --- Schedule ---
            fields.append(
                Field(
                    key="interval_hours",
                    label="Interval (hours)",
                    kind="int",
                    default=defaults["interval_hours"],
                    min_val=0,
                    required=True,
                    section="Schedule",
                    help_text="0 = one-time shipment; >= 1 = recurring every N hours",
                )
            )
            fields.append(
                Field(
                    key="notify",
                    label="Notifications",
                    kind="select",
                    default=defaults["notify"],
                    required=True,
                    choices=[
                        ("start", "Partial — when each scheduled round starts"),
                        ("all", "All — every individual shipment"),
                        ("none", "None — no notifications"),
                    ],
                    visible_when=lambda _v: notifications_available,
                )
            )

            form_vals = await tui_form(
                "Resource Transport Manager",
                fields,
                subtitle="Configure transport mode, route, resources, and schedule",
                info_fn=_form_info,
                submit_label="Continue",
            )
            if form_vals is None:
                return None

            # Preserve answers in case validation or island lookup loops back
            for k in defaults:
                if k in form_vals and form_vals[k] is not None:
                    defaults[k] = form_vals[k]
                elif k.startswith("keep_") and k in form_vals:
                    defaults[k] = "" if form_vals[k] is None else form_vals[k]

            mode = form_vals["mode"]
            useFreighters = bool(form_vals["use_freighters"])
            interval_hours = int(form_vals["interval_hours"])
            notify = (
                str(form_vals.get("notify") or "none")
                if notifications_available
                else "none"
            )

            if mode == "consolidate":
                send_mode = form_vals["send_mode"]
                if send_mode == "keep":
                    resource_config = [form_vals.get(f"keep_{k}") for k in RESOURCE_KEYS]
                    has_any = any(a is not None for a in resource_config)
                else:
                    resource_config = [
                        0 if form_vals.get(f"send_{k}") is None else int(form_vals[f"send_{k}"])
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

                if form_vals["source_mode"] == "single":
                    raw_origins = (
                        [str(form_vals["origin_city_single"])]
                        if form_vals.get("origin_city_single") is not None
                        else []
                    )
                else:
                    raw_origins = [str(cid) for cid in (form_vals.get("origin_cities") or [])]

                dest_type = form_vals["destination_type"]
                island_id = None
                dest_is_own = True

                if dest_type == "external":
                    x_coord = int(form_vals["x"])
                    y_coord = int(form_vals["y"])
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
                    if (
                        "x" in island
                        and "y" in island
                        and (
                            str(island["x"]) != str(x_coord)
                            or str(island["y"]) != str(y_coord)
                        )
                    ):
                        await tui_message(
                            "Resource Transport Manager",
                            f"No island found at [{x_coord}:{y_coord}].",
                            level="error",
                        )
                        continue

                    cities_on_island = [
                        c
                        for c in island["cities"]
                        if c["type"] == "city" and c.get("state", "") == ""
                    ]
                    if not cities_on_island:
                        await tui_message(
                            "Resource Transport Manager",
                            f"Island [{x_coord}:{y_coord}] has no cities.",
                            level="warning",
                        )
                        continue

                    res_parts = []
                    for i, amt in enumerate(resource_config):
                        if send_mode == "keep":
                            if amt is not None:
                                res_parts.append(
                                    f"{materials_names[i]}: {'ALL' if amt == 0 else 'keep ' + addThousandSeparator(amt)}"
                                )
                        elif amt and amt > 0:
                            res_parts.append(
                                f"{materials_names[i]}: {addThousandSeparator(amt)}"
                            )
                    from_summary = ", ".join(_city_name(cid) for cid in raw_origins)
                    breadcrumb = (
                        f"From: {from_summary} | Coords: [{x_coord}:{y_coord}] | "
                        f"Resources: {', '.join(res_parts)}"
                    )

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
                        info=breadcrumb,
                        cancel_label="Cancel",
                    )
                    if destination_city_data is None:
                        return None

                    dest_city_id = str(destination_city_data["id"])
                    dest_is_own = str(dest_city_id) in {str(i) for i in own_ids}
                    dest_display = (
                        f"{decodeUnicodeEscape(destination_city_data.get('name', dest_city_id))} "
                        f"[{island['x']}:{island['y']}]"
                    )
                    island_id = str(island["id"])
                else:
                    dest_city_id = str(form_vals["destination_city"])
                    dest_is_own = True
                    dest_display = f"{_city_name(dest_city_id)}{_city_coords(dest_city_id)}"

                origin_ids = [
                    cid for cid in dict.fromkeys(raw_origins) if cid != dest_city_id
                ]
                if not origin_ids:
                    await tui_message(
                        "Resource Transport Manager",
                        "No source cities remaining after excluding the destination city.",
                        level="error",
                    )
                    continue

                summary_lines = [
                    f"Ship type:     {'Freighters' if useFreighters else 'Merchant ships'}",
                    f"Mode:          {'Keep reserve' if send_mode == 'keep' else 'Send specific amounts'}",
                    f"Sources ({len(origin_ids)}):   {', '.join(_city_name(cid) for cid in origin_ids)}",
                    f"Destination:   {dest_display}",
                    f"Schedule:      {f'Every {interval_hours} hour(s)' if interval_hours > 0 else 'One-time shipment'}",
                    f"Notifications: {notify}",
                    "",
                    "Resource Configuration:",
                ]
                for i, resource in enumerate(materials_names):
                    if send_mode == "keep":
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

                proceed = await tui_confirm(
                    "Confirm Consolidation Schedule",
                    "\n".join(summary_lines),
                    default=True,
                    yes_label="Start Task",
                    no_label="Cancel",
                )
                if not proceed:
                    return None

                config = {
                    "session": session,
                    "mode": "consolidate",
                    "origin_cities": origin_ids,
                    "destination_city": dest_city_id,
                    "interval_hours": interval_hours,
                    "resource_config": resource_config,
                    "useFreighters": useFreighters,
                    "send_mode": send_mode,
                    "notify": notify,
                }
                if not dest_is_own and island_id is not None:
                    config["island"] = island_id
                return config

            # mode == "distribute"
            resource_config = [
                0 if form_vals.get(f"send_{k}") is None else int(form_vals[f"send_{k}"])
                for k in RESOURCE_KEYS
            ]
            if not any(resource_config):
                await tui_message(
                    "Resource Transport Manager",
                    "Enter at least one resource amount greater than 0.",
                    level="warning",
                )
                continue

            origin_id = str(form_vals["origin_city"])
            dest_ids = [
                str(cid)
                for cid in dict.fromkeys(form_vals.get("destination_cities") or [])
                if str(cid) != origin_id
            ]
            if not dest_ids:
                await tui_message(
                    "Resource Transport Manager",
                    "No valid destination cities selected.",
                    level="warning",
                )
                return None

            total_resources_needed = [amount * len(dest_ids) for amount in resource_config]
            grand_total = sum(total_resources_needed)
            summary_lines = [
                f"Ship type:     {'Freighters' if useFreighters else 'Merchant ships'}",
                f"Source city:   {_city_name(origin_id)}",
                f"Destinations ({len(dest_ids)}): {', '.join(_city_name(cid) for cid in dest_ids)}",
                f"Schedule:      {f'Every {interval_hours} hour(s)' if interval_hours > 0 else 'One-time shipment'}",
                f"Notifications: {notify}",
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

            return {
                "session": session,
                "mode": "distribute",
                "origin_city": origin_id,
                "destination_cities": dest_ids,
                "interval_hours": interval_hours,
                "resource_config": resource_config,
                "useFreighters": useFreighters,
                "notify": notify,
            }
    except KeyboardInterrupt:
        return None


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


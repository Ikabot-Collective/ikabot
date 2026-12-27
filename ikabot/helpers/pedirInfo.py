#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import re
import sys
import threading
from decimal import *
from typing import Any, List, Mapping, Sequence, Tuple

from ikabot import config
from ikabot.config import *
from ikabot.executor.context import preparing_config
from ikabot.helpers.getJson import *
from ikabot.helpers.gui import *
from ikabot.helpers.varios import decodeUnicodeEscape

getcontext().prec = 30

_cache_lock = threading.RLock()
_ids_cache_by_account = {}
_cities_cache_by_account = {}
_menu_cities_by_account = {}

# Module-level compatibility attributes (external code / tests may reset these to None)
ids_cache = None
cities_cache = None
menu_cities = ""


def _account_cache_key(session_or_key):
    """Return canonical account_key tuple (mail_lower, username, mundo, servidor)."""
    if isinstance(session_or_key, (tuple, list)) and len(session_or_key) == 4:
        mail, username, mundo, servidor = session_or_key
    else:
        mail = getattr(session_or_key, "mail", None)
        username = getattr(session_or_key, "username", None)
        mundo = getattr(session_or_key, "mundo", None)
        servidor = getattr(session_or_key, "servidor", None)
    return (
        (mail or "").strip().lower(),
        str(username or ""),
        str(mundo if mundo is not None else ""),
        str(servidor or ""),
    )


def clear_city_cache(account_key=None):
    """Clear cached city IDs, city dicts, and formatted city menus.

    Parameters
    ----------
    account_key : tuple | list | Session | None
        When given, clears only that account's cache entries. When ``None``,
        clears all accounts' cached city data.
    """
    global ids_cache, cities_cache, menu_cities
    with _cache_lock:
        if account_key is None:
            _ids_cache_by_account.clear()
            _cities_cache_by_account.clear()
            _menu_cities_by_account.clear()
            ids_cache = None
            cities_cache = None
            menu_cities = ""
        else:
            ak = _account_cache_key(account_key)
            _ids_cache_by_account.pop(ak, None)
            _cities_cache_by_account.pop(ak, None)
            _menu_cities_by_account.pop(ak, None)
            if not _ids_cache_by_account:
                ids_cache = None
                cities_cache = None
                menu_cities = ""


def read(
    min=None,
    max=None,
    digit=False,
    msg=prompt,
    values=None,
    empty=False,
    additionalValues=None,
    default=None,
    _retries=0,
    _max_retries=20
):
    """Reads input from user
    Parameters
    ----------
    min : int
        smallest number acceptable as input
    max : int
        greatest number acceptable as input
    digit : bool
        boolean indicating whether or not the input MUST be an int
    msg : str
        string printed before the user is asked for input
    values : list
        list of strings which are acceptable as input
    empty : bool
        a boolean indicating whether or not an empty string is acceptable as input
    additionalValues : list
        list of strings which are additional valid inputs. Can be used with digit = True to validate a string as an input among all digits
    Returns
    -------
    result : int | str
        int representing the user's choice
    """
    if _retries >= _max_retries:
        print('Error: Max recursion depth reached for read function. Returning None!')
        return None
        
    if min is not None and max is not None and min > max:
        print('Error: minimum input value is greater than maximum input value!')
        return None
        
    try:
        if len(config.predetermined_input) != 0:
            return config.predetermined_input.pop(0)
    except Exception:
        pass
    
    def _invalid():
        print("\033[1A\033[KInvalid option")
        return read(min=min, max=max, digit=digit, msg=msg, values=values, empty=empty, additionalValues=additionalValues, default=default, _retries=_retries+1, _max_retries=_max_retries)
    
    try:
        read_input = input(msg)
    except EOFError:
        if default is not None:
            return default
        if empty is True:
            return ""
        return None
    
    if additionalValues is not None and read_input in additionalValues:
        return read_input
    if read_input == "" and default is not None:
        return default
    if read_input == "" and empty is True:
        return read_input
    
    if digit is True or min is not None or max is not None:
        allow_neg = min is None or min < 0
        pattern = r"-?\d+" if allow_neg else r"\d+"
        if not re.fullmatch(pattern, read_input):
            return _invalid()
        else:
            try:
                read_input = int(read_input)
            except ValueError:
                return _invalid()
    
    if min is not None and read_input < min:
        return _invalid()
    if max is not None and read_input > max:
        return _invalid()
    if values is not None and read_input not in values:
        return _invalid()
    return read_input


_TRADEGOOD_ABBREVIATIONS = {
    "1": "(W)",
    "2": "(M)",
    "3": "(C)",
    "4": "(S)",
}


def format_city_choices(
    ids: Sequence[Any], cities: Mapping[Any, Mapping[str, Any]]
) -> List[Tuple[str, str]]:
    """Build consistently padded ``(city_id, label)`` choices for TUI pickers.

    Each label uses ``name``, padded tradegood abbreviation ``(W)``/``(M)``/``(C)``/``(S)``,
    and coordinates (when present), e.g. ``"Athens     (W) [10:10]"``.
    """
    city_ids = list(ids or [])
    if not city_ids:
        return []

    decoded_names = {}
    city_entries = {}
    for cid in city_ids:
        entry = cities.get(cid)
        if entry is None:
            entry = cities.get(str(cid), {})
        city_entries[cid] = entry or {}
        decoded_names[cid] = decodeUnicodeEscape(str((entry or {}).get("name", "")))

    longest_name = max((len(n) for n in decoded_names.values()), default=0)

    choices: List[Tuple[str, str]] = []
    for cid in city_ids:
        entry = city_entries[cid]
        cname = decoded_names[cid]
        tg = _TRADEGOOD_ABBREVIATIONS.get(str(entry.get("tradegood", "")), "")
        coords = str(entry.get("coords", "") or "").strip()
        pad = " " * (longest_name - len(cname) + 2)
        tag_parts = [p for p in (tg, coords) if p]
        label = f"{cname}{pad}{' '.join(tag_parts)}" if tag_parts else cname
        choices.append((str(cid), label))
    return choices


async def chooseCity(session, foreign=False, *, title=None, allow_none=False):
    """Prompts the user to chose a city
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    foreign : bool
        lets the user choose a foreign city
    title : str, optional
        Custom TUI header title when running in interactive TTY mode.
    allow_none : bool, optional
        When ``True``, cancelling in TTY mode returns ``None`` instead of
        raising ``KeyboardInterrupt``.

    Returns
    -------
    city : City | None
        a city object representing the chosen city
    """
    global menu_cities
    ak = _account_cache_key(session)
    (ids, cities) = await getIdsOfCities(session)

    from ikabot.helpers.tui.prompts import is_interactive_tty

    if is_interactive_tty():
        from ikabot.helpers.tui.components import tui_select

        choices = format_city_choices(ids, cities)
        if foreign:
            choices.append(("__foreign__", "Foreign city (enter island coordinates)"))

        picked = await tui_select(
            title or "Select a City",
            choices,
            allow_cancel=True,
            cancel_label="Cancel",
        )
        if picked is None:
            if allow_none:
                return None
            raise KeyboardInterrupt
        if picked == "__foreign__":
            return await chooseForeignCity(session, title=title, allow_none=allow_none)
        html = await session.get(city_url + picked)
        return getCity(html)

    with _cache_lock:
        if not menu_cities:
            _menu_cities_by_account.pop(ak, None)
        cached_menu = _menu_cities_by_account.get(ak, "")
    if not cached_menu:
        longest_city_name_length = 0
        for city_id in ids:
            length = len(cities[city_id]["name"])
            if length > longest_city_name_length:
                longest_city_name_length = length

        def pad(city_name):
            return " " * (longest_city_name_length - len(city_name) + 2)

        resources_abbreviations = {
            "1": "(W)",
            "2": "(M)",
            "3": "(C)",
            "4": "(S)",
        }

        lines = []
        for i, city_id in enumerate(ids, start=1):
            resource_index = str(cities[city_id]["tradegood"])
            resource_abb = resources_abbreviations[resource_index]
            city_name = decodeUnicodeEscape(cities[city_id]["name"])
            lines.append(
                "{: >2}: {}{}{}".format(
                    i, city_name, pad(city_name), resource_abb
                )
            )
        cached_menu = "\n".join(lines)
        with _cache_lock:
            _menu_cities_by_account[ak] = cached_menu
            menu_cities = cached_menu
    if foreign:
        print(" 0: foreign city")
    else:
        print("")
    print(cached_menu)

    if not ids:
        if allow_none:
            return None
        raise KeyboardInterrupt

    if foreign:
        selected_city_index = read(min=0, max=len(ids))
    else:
        selected_city_index = read(min=1, max=len(ids))
    if selected_city_index is None:
        if allow_none:
            return None
        raise KeyboardInterrupt
    try:
        selected_city_index = int(selected_city_index)
    except (TypeError, ValueError):
        if allow_none:
            return None
        raise KeyboardInterrupt
    if selected_city_index == 0:
        return await chooseForeignCity(session, title=title, allow_none=allow_none)
    else:
        if not (1 <= selected_city_index <= len(ids)):
            if allow_none:
                return None
            raise KeyboardInterrupt
        html = await session.get(city_url + ids[selected_city_index - 1])
        return getCity(html)


async def chooseForeignCity(session, *, title=None, allow_none=False):
    """Prompts the user to select an island, and a city on that island (is only used in chooseCity)
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    title : str, optional
        Custom TUI header title when running in interactive TTY mode.
    allow_none : bool, optional
        When ``True``, cancelling in TTY mode returns ``None`` instead of
        raising ``KeyboardInterrupt``.

    Returns
    -------
    city : City | None
        a city object representing the city the user chose
    """
    from ikabot.helpers.tui.prompts import is_interactive_tty

    if is_interactive_tty():
        from ikabot.helpers.tui.components import Field, tui_form, tui_message, tui_select

        while True:
            coords = await tui_form(
                title or "Choose Foreign City",
                [
                    Field("x", "Coordinate X", kind="int", min_val=0, max_val=100, required=True),
                    Field("y", "Coordinate Y", kind="int", min_val=0, max_val=100, required=True),
                ],
                subtitle="Enter target island coordinates [X:Y]",
                submit_label="Find Island",
            )
            if coords is None:
                if allow_none:
                    return None
                raise KeyboardInterrupt

            x, y = coords["x"], coords["y"]
            url = "view=worldmap_iso&islandX={}&islandY={}&oldBackgroundView=island&islandWorldviewScale=1".format(
                x, y
            )
            html = await session.get(url)
            try:
                islands_json = re.search(r"jsonData = \'(.*?)\';", html).group(1)
                islands_json = json.loads(islands_json, strict=False)
                island_id = islands_json["data"][str(x)][str(y)][0]
            except Exception:
                await tui_message(
                    title or "Choose Foreign City",
                    f"Incorrect coordinates [{x}:{y}]. Please try again.",
                    level="error",
                )
                continue

            html = await session.get(island_url + str(island_id))
            island = getIsland(html)
            city_options = [
                c
                for c in island["cities"]
                if c["type"] == "city"
                and c["state"] == ""
                and c["Name"] != session.username
            ]
            if not city_options:
                await tui_message(
                    title or "Choose Foreign City",
                    f"There are no cities where to send resources on island [{x}:{y}].",
                    level="warning",
                )
                continue

            choices = [
                (
                    c,
                    f"{decodeUnicodeEscape(c['name'])} ({decodeUnicodeEscape(c['Name'])})",
                )
                for c in city_options
            ]
            picked = await tui_select(
                title or f"Select Foreign City on [{x}:{y}]",
                choices,
                allow_cancel=True,
                cancel_label="Back",
            )
            if picked is None:
                if allow_none:
                    return None
                raise KeyboardInterrupt
            picked["islandId"] = island["id"]
            picked["cityName"] = decodeUnicodeEscape(picked["name"])
            picked["isOwnCity"] = False
            return picked

    banner(session)
    x = read(msg="coordinate x:", digit=True)
    y = read(msg="coordinate y:", digit=True)
    print("")
    url = "view=worldmap_iso&islandX={}&islandY={}&oldBackgroundView=island&islandWorldviewScale=1".format(
        x, y
    )
    html = await session.get(url)
    try:
        islands_json = re.search(r"jsonData = \'(.*?)\';", html).group(1)
        islands_json = json.loads(islands_json, strict=False)
        island_id = islands_json["data"][str(x)][str(y)][0]
    except Exception:
        print("Incorrect coordinates")
        enter()
        banner(session)
        return await chooseCity(session, foreign=True, title=title, allow_none=allow_none)
    html = await session.get(island_url + island_id)
    island = getIsland(html)

    i = 0
    city_options = []
    for city in island["cities"]:
        if (
            city["type"] == "city"
            and city["state"] == ""
            and city["Name"] != session.username
        ):
            i += 1
            num = " " + str(i) if i < 10 else str(i)
            print(
                "{: >2}: {: >{max_city_name_length}} ({})".format(
                    num,
                    decodeUnicodeEscape(city["name"]),
                    decodeUnicodeEscape(city["Name"]),
                    max_city_name_length=MAXIMUM_CITY_NAME_LENGTH,
                )
            )
            city_options.append(city)
    if i == 0:
        print("There are no cities where to send resources on this island")
        enter()
        return await chooseCity(session, foreign=True, title=title, allow_none=allow_none)
    selected_city_index = read(min=1, max=i)
    if selected_city_index is None:
        if allow_none:
            return None
        raise KeyboardInterrupt
    try:
        selected_city_index = int(selected_city_index)
    except (TypeError, ValueError):
        if allow_none:
            return None
        raise KeyboardInterrupt
    if not (1 <= selected_city_index <= len(city_options)):
        if allow_none:
            return None
        raise KeyboardInterrupt
    city = city_options[selected_city_index - 1]
    city["islandId"] = island["id"]
    city["cityName"] = decodeUnicodeEscape(city["name"])
    city["isOwnCity"] = False
    return city


def askForValue(text, max_val):
    """Displays text and asks the user to enter a value between 0 and max

    Parameters
    ----------
    text : str
        text to be displayed when asking the user for input
    max_val : int
        integer representing the number of input options

    Returns
    -------
    var : int
        integer representing the user's input
        if the user has inputed nothing, 0 will be returned instead
    """
    var = read(
        msg=text, min=0, max=max_val, default=0, additionalValues=["all", "half"]
    )
    if var == "all":
        var = max_val
    elif var == "half":
        var = max_val // 2
    return var


async def getIdsOfCities(session, all=False):
    """Gets the user's cities (cached per canonical account_key).
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    all : bool
        boolean indicating whether all cities should be returned, or only those that belong to the current user

    Returns
    -------
    (ids, cities) : tuple
        a tuple containing a list of city IDs and a dict of city objects
    """
    global cities_cache, ids_cache, menu_cities
    ak = _account_cache_key(session)
    # running tasks always read it again, so they notice new cities
    force_refresh = getattr(session, "padre", True) is False and not preparing_config.get()

    with _cache_lock:
        # Preserve backwards compatibility with callers that clear pedirInfo.ids_cache = None
        # or pedirInfo.cities_cache = None to force a fresh fetch.
        if ids_cache is None or cities_cache is None:
            _ids_cache_by_account.clear()
            _cities_cache_by_account.clear()
            _menu_cities_by_account.clear()
            menu_cities = ""
        cached_ids = _ids_cache_by_account.get(ak)
        cached_cities = _cities_cache_by_account.get(ak)

    if force_refresh or cached_ids is None or cached_cities is None:
        html = await session.get()
        raw_cities = (
            re.search(
                r'relatedCityData:\sJSON\.parse\(\'(.+?),\\"additionalInfo', html
            ).group(1)
            + "}"
        )
        raw_cities = raw_cities.replace("\\", "")
        raw_cities = raw_cities.replace("city_", "")
        parsed_cities = json.loads(raw_cities, strict=False)
        # removing the backslashes above leaves "Nu00e9stor" where the game sent "Néstor"
        for city in parsed_cities.values():
            if isinstance(city, dict) and isinstance(city.get("name"), str):
                city["name"] = decodeUnicodeEscape(city["name"])

        parsed_ids = sorted(city_id for city_id in parsed_cities)

        with _cache_lock:
            _cities_cache_by_account[ak] = parsed_cities
            _ids_cache_by_account[ak] = parsed_ids
            _menu_cities_by_account.pop(ak, None)
            ids_cache = _ids_cache_by_account
            cities_cache = _cities_cache_by_account
            cached_ids = parsed_ids
            cached_cities = parsed_cities

    # {'coords': '[x:y] ', 'id': idCiudad, 'tradegood': '..', 'name': 'nomberCiudad', 'relationship': 'ownCity'|'occupiedCities'|..}
    if all is False:
        ids_own = [
            city_id
            for city_id in cached_cities
            if cached_cities[city_id]["relationship"] == "ownCity"
        ]
        own_cities = {
            city_id: dict(cached_cities[city_id])
            for city_id in ids_own
        }
        return ids_own, own_cities
    else:
        all_cities = {
            city_id: dict(cached_cities[city_id])
            for city_id in cached_cities
        }
        return list(cached_ids), all_cities


async def getIslandsIds(session):
    """Gets the IDs of islands the user has cities on
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    islands_ids : list
        a list containing the IDs of the users islands
    """
    (cities_ids, cities) = await getIdsOfCities(session)
    islands_ids = set()
    for city_id in cities_ids:
        html = await session.get(city_url + city_id)
        city = getCity(html)
        island_id = city["islandId"]
        islands_ids.add(island_id)
    return list(islands_ids)


async def getShipCapacity(session):
    """Gets the ship capacity
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    capacity : int
        an integer representing the ship capacity of the user's current city
    """
    html = await session.get('view=merchantNavy')
    data = re.search(r'ajax.Responder, (\[\[[\S\s]*?\]\])\)\;', html).group(1)
    data = json.loads(data, strict=False)

    ship_capacity = data[3][1]['singleTransporterCapacity']
    freighter_capacity = data[3][1]['singleFreighterCapacity']

    return int(ship_capacity), int(freighter_capacity)



async def ignoreCities(session, msg=None, *, title=None, allow_none=False):
    """Prompts the user to select cities which should be ignored
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    msg : str, optional
        Optional prompt/subtitle displayed above the city list.
    title : str, optional
        Custom TUI header title when running in interactive TTY mode.
    allow_none : bool, optional
        When ``True``, cancelling in TTY mode returns ``None`` instead of
        raising ``KeyboardInterrupt``.

    Returns
    -------
    (cities_ids, cities) : tuple | None
        A tuple containing IDs and dict of cities that were NOT ignored.
    """
    (cities_ids, cities) = await getIdsOfCities(session)

    from ikabot.helpers.tui.prompts import is_interactive_tty

    if is_interactive_tty():
        from ikabot.helpers.tui.components import tui_multi_select

        choices = [
            (cid, label, False)
            for cid, label in format_city_choices(cities_ids, cities)
        ]

        ignored = await tui_multi_select(
            title or "Select Cities to Ignore",
            choices,
            subtitle=msg or "Toggle cities to IGNORE with [Space], then press [Enter] to continue",
            allow_cancel=True,
            require_one=False,
            confirm_label="Continue",
        )
        if ignored is None:
            if allow_none:
                return None
            raise KeyboardInterrupt

        ignored_set = {str(cid) for cid in ignored}
        remaining_ids = [cid for cid in cities_ids if str(cid) not in ignored_set]
        remaining_cities = {
            cid: city_data
            for cid, city_data in cities.items()
            if str(cid) not in ignored_set
        }
        return remaining_ids, remaining_cities

    choice = None
    ignored_cities = []
    while True:
        banner(session)
        if msg is not None: print(f"{msg}")
        displayed_string = (
            f'(currently ignoring: {", ".join(ignored_cities)})'
            if ignored_cities
            else ""
        )
        print(f"Select cities to ignore. {displayed_string}")
        print("0) Continue")
        choice_to_cityid_map = []
        for i, city in enumerate(cities.values()):
            choice_to_cityid_map.append(city["id"])
            tg_key = int(city["tradegood"])
            tg_name = materials_names[tg_key] if 0 <= tg_key < len(materials_names) else str(city["tradegood"])
            print(f'{i + 1}) {city["name"]} - {tg_name}')
        if not cities_ids:
            break
        choice = read(min=0, max=len(cities_ids))
        if choice is None:
            if allow_none:
                return None
            break
        try:
            choice = int(choice)
        except (TypeError, ValueError):
            if allow_none:
                return None
            break
        if choice == 0:
            break
        if not (1 <= choice <= len(choice_to_cityid_map)):
            continue
        city_id = choice_to_cityid_map[choice - 1]
        cities_ids = list(filter(lambda x: x != str(city_id), cities_ids))
        ignored_cities.append(cities[str(city_id)]["name"])
        del cities[str(city_id)]
        
    return cities_ids, cities

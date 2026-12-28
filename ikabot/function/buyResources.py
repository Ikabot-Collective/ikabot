#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import html as html_lib
import json
import math
import re
import traceback
from decimal import *

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.getJson import getCity
from ikabot.helpers.market import *
from ikabot.helpers.naval import getTotalShips
from ikabot.helpers.pedirInfo import getIdsOfCities, getShipCapacity
from ikabot.helpers.planRoutes import waitForArrival
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.resources import *
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.tui import Field, tui_confirm, tui_form, tui_message, tui_select
from ikabot.helpers.varios import addThousandSeparator, getDateTime
from ikabot.helpers.taskConfig import asInt, getCityById, requireOwnCity
from ikabot.function.sendResources import RESOURCE_KEYS


BUY_FROM_ANYONE = 1
BUY_FROM_PLAYER = 2
BUY_FROM_CITY = 3


async def chooseResource(session, city):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    """
    resource = await tui_select(
        "Buy Resources — Resource",
        [(index, material_name) for index, material_name in enumerate(materials_names)],
        subtitle="Trading post: {}".format(city["name"]),
    )
    if resource is None:
        return None
    await search_offers(session, city, resource)
    # return the chosen resource
    return resource


async def search_offers(session, city, resource):
    """Sets the resource the trading post of ``city`` lists offers of
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
        with the trading post's position (``pos``) and range (``rango``)
    resource : int
        0 (wood) to 4 (sulfur)
    """
    data = {
        "cityId": city["id"],
        "position": city["pos"],
        "view": "branchOffice",
        "activeTab": "bargain",
        "type": 444,
        "searchResource": "resource" if resource == 0 else resource,
        "range": city["rango"],
        "backgroundView": "city",
        "currentCityId": city["id"],
        "templateView": "branchOffice",
        "currentTab": "bargain",
        "actionRequest": actionRequest,
        "ajax": 1,
    }
    # this will set the chosen resource in the store
    await session.post(params=data)


async def getOffers(session, city):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    Returns
    -------
    offers : list[dict]
    """
    html = await getMarketHtml(session, city)

    resource_names = {
        "resource": "wood",
        "1": "wine",
        "2": "marble",
        "3": "glass",
        "4": "sulfur",
    }

    offers = []
    for row in re.findall(r'<tr[^>]*>([\s\S]*?)</tr>', html):
        city_match   = re.search(r'<td class="short_text80">(.*?)<br/>\((.*?)\)', row)
        amount_match = re.search(r'<div class="tooltip"[^>]*>(\d[^<]*)</div>', row)
        price_match  = re.search(r'<td style="white-space:nowrap;">(\d+)', row)
        href_match   = re.search(
            r'href="\?view=takeOffer&destinationCityId=(\d+)&oldView=branchOffice&activeTab=bargain&cityId=(\d+)&position=(\d+)&type=(\d+)&resource=(\w+)"',
            row,
        )

        if not all([city_match, amount_match, price_match, href_match]):
            continue

        resource_key = href_match.group(5)
        raw_amount = re.sub(r'\D', '', amount_match.group(1))
        offer = {
            "ciudadDestino": city_match.group(1).strip(),
            "jugadorAComprar": city_match.group(2).strip(),
            "amountAvailable": int(raw_amount),
            "tipo": resource_names.get(resource_key, resource_key),
            "precio": int(price_match.group(1)),
            "destinationCityId": href_match.group(1),
            "cityId": href_match.group(2),
            "position": href_match.group(3),
            "type": href_match.group(4),
            "resource": resource_key,
        }
        offers.append(offer)
    return offers


def calculateCost(offers, total_amount_to_buy):
    """
    Parameters
    ----------
    offers : list[dict]
    total_amount_to_buy : int
    Returns
    -------
    total_cost : int
    """
    total_cost = 0
    for offer in offers:
        if total_amount_to_buy == 0:
            break
        buy_amount = min(offer["amountAvailable"], total_amount_to_buy)
        total_amount_to_buy -= buy_amount
        total_cost += buy_amount * offer["precio"]
    return total_cost


async def chooseCommertialCity(commercial_cities):
    """
    Parameters
    ----------
    commercial_cities : list[dict]

    Returns
    -------
    commercial_city : dict or None
    """
    return await tui_select(
        "Buy Resources — Trading Post",
        [(city, city["name"]) for city in commercial_cities],
        subtitle="From which city do you want to buy resources?",
    )


async def filterOffers(offers):
    """Lets the user buy from one specific player or one specific city instead of always
    taking the cheapest offers. The lowest price is not always the desired one, the user
    might need to trade with someone in particular
    Parameters
    ----------
    offers : list[dict]

    Returns
    -------
    (offers, key, seller) : tuple
        the offers that belong to the chosen seller, the offer key the seller was chosen
        by ("jugadorAComprar" or "ciudadDestino") and its name (None if the user did not
        choose one). Returns (None, None, None) if cancelled.
    """
    choice = await tui_select(
        "Buy Resources — Seller Filter",
        [
            (BUY_FROM_ANYONE, "Anyone in range (cheapest first)"),
            (BUY_FROM_PLAYER, "A specific player"),
            (BUY_FROM_CITY, "A specific city"),
        ],
        subtitle="Filter available market offers",
    )
    if choice is None:
        return None, None, None
    if choice == BUY_FROM_ANYONE:
        return offers, None, None

    if choice == BUY_FROM_PLAYER:
        key = "jugadorAComprar"
        subtitle = "Which player do you want to buy from?"
    else:
        key = "ciudadDestino"
        subtitle = "Which city do you want to buy from?"

    # dict.fromkeys removes the duplicates without losing the order of the offers
    sellers = list(dict.fromkeys([offer[key] for offer in offers]))
    seller = await tui_select(
        "Buy Resources — Select Seller",
        [(s, s) for s in sellers],
        subtitle=subtitle,
    )
    if seller is None:
        return None, None, None

    return [offer for offer in offers if offer[key] == seller], key, seller


async def buy(session, city, offer, amount_to_buy, ships_available, ship_capacity, max_price=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    offer : dict
    amount_to_buy : int
    max_price : int
        the seller may have raised the price since the offers were read: nothing is
        bought when the price of the offer is now above it

    Returns
    -------
    (price, problem) : tuple
        the price paid per unit, and None; or None and why nothing was bought
    """
    ships = int(math.ceil((Decimal(amount_to_buy) / Decimal(ship_capacity))))
    data_dict = {
        "action": "transportOperations",
        "function": "buyGoodsAtAnotherBranchOffice",
        "cityId": offer["cityId"],
        "destinationCityId": offer["destinationCityId"],
        "oldView": "branchOffice",
        "position": city["pos"],
        "avatar2Name": offer["jugadorAComprar"],
        "city2Name": offer["ciudadDestino"],
        "type": int(offer["type"]),
        "activeTab": "bargain",
        "transportDisplayPrice": 0,
        "premiumTransporter": 0,
        "normalTransportersMax": ships_available,
        "capacity": 5,
        "max_capacity": 5,
        "jetPropulsion": 0,
        "transporters": ships,
        "backgroundView": "city",
        "currentCityId": offer["cityId"],
        "templateView": "takeOffer",
        "currentTab": "bargain",
        "actionRequest": actionRequest,
        "ajax": 1,
    }
    url = "view=takeOffer&destinationCityId={}&oldView=branchOffice&activeTab=bargain&cityId={}&position={}&type={}&resource={}&backgroundView=city&currentCityId={}&templateView=branchOffice&actionRequest={}&ajax=1".format(
        offer["destinationCityId"],
        offer["cityId"],
        offer["position"],
        offer["type"],
        offer["resource"],
        offer["cityId"],
        actionRequest,
    )
    data = await session.post(url)
    problem = rejection(data)
    if problem is not None:
        return None, "the offer of {} is no longer available: {}".format(offer["ciudadDestino"], problem)
    try:
        html = json.loads(data, strict=False)[1][1][1]
    except (IndexError, KeyError, TypeError, ValueError):
        return None, "could not open the offer of {}".format(offer["ciudadDestino"])
    hits = re.findall(r'"tradegood(\d)Price"\s*value="(\d+)', html)
    for hit in hits:
        data_dict["tradegood{}Price".format(hit[0])] = int(hit[1])
        data_dict["cargo_tradegood{}".format(hit[0])] = 0
    hit = re.search(r'"resourcePrice"\s*value="(\d+)', html)
    if hit:
        data_dict["resourcePrice"] = int(hit.group(1))
        data_dict["cargo_resource"] = 0
    resource = offer["resource"]
    price_key = "resourcePrice" if resource == "resource" else "tradegood{}Price".format(resource)
    price = data_dict.get(price_key)
    if max_price is not None and (price is None or price > max_price):
        if price is None:
            return None, "could not read the price of the offer of {}".format(offer["ciudadDestino"])
        return None, "the offer of {} now costs {} gold, above max_price {}".format(offer["ciudadDestino"], price, max_price)
    if resource == "resource":
        data_dict["cargo_resource"] = amount_to_buy
    else:
        data_dict["cargo_tradegood{}".format(resource)] = amount_to_buy
    problem = rejection(await session.post(params=data_dict))
    if problem is not None:
        return None, "the game did not take the purchase: {}".format(problem)
    msg = "I buy {} to {} from {}".format(
        addThousandSeparator(amount_to_buy),
        offer["ciudadDestino"],
        offer["jugadorAComprar"],
    )
    await sendToBotDebug(session, msg, debugON_buyResources)
    resource_name = offer['tipo']
    paid = price if price is not None else offer["precio"]
    session.setStatus(
        f"Bought {addThousandSeparator(amount_to_buy)} {resource_name} for {paid} gold from {offer['ciudadDestino']} ({offer['jugadorAComprar']}) ---> {city['name']} | {getDateTime()}"
    )
    return paid, None


def rejection(response):
    """The text of the game's rejection (feedback type 11) in a response, or None
    Parameters
    ----------
    response : str

    Returns
    -------
    text : str or None
    """
    try:
        data = json.loads(response, strict=False)
    except (TypeError, ValueError):
        return None
    for entry in data if isinstance(data, list) else []:
        if isinstance(entry, list) and len(entry) >= 2 and entry[0] == "provideFeedback":
            for item in entry[1] if isinstance(entry[1], list) else []:
                if isinstance(item, dict) and item.get("type") == 11:
                    return re.sub(r"<[^>]+>", " ", str(item.get("text", ""))).strip() or "rejected"
    return None


def resource_index(value, name="resource"):
    """0 (wood) to 4 (sulfur), from a number or a name"""
    text = "" if value is None or isinstance(value, bool) else str(value).strip().lower()
    if text.isdigit() and int(text) < len(RESOURCE_KEYS):
        return int(text)
    if text in RESOURCE_KEYS:
        return RESOURCE_KEYS.index(text)
    # how the trading post names wood and crystal
    if text in ("resource", "glass"):
        return {"resource": 0, "glass": 3}[text]
    raise ValueError("{} must be {} (or 0 to 4), got {!r}".format(name, ", ".join(RESOURCE_KEYS), value))


async def market_city(session, city_id):
    """One of the user's cities with its trading post: position (``pos``) and range (``rango``)
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str

    Returns
    -------
    city : dict
    """
    city = await getCityById(session, city_id)
    for pos, building in enumerate(city["position"]):
        if building["building"] == "branchOffice":
            city["pos"] = pos
            positions = re.findall(r"<option.*?>(\d+)</option>", await getMarketHtml(session, city))
            if not positions:
                raise ValueError("{} has no working trading post".format(city.get("name", city_id)))
            city["rango"] = int(positions[-1])
            return city
    raise ValueError("{} has no trading post".format(city.get("name", city_id)))


async def live_offers(session, city, resource):
    """The offers of ``resource`` in range of the trading post of ``city``, cheapest first"""
    await search_offers(session, city, resource)
    offers = await getOffers(session, city)
    offers.sort(key=lambda o: o["precio"])
    return offers


def matching_offers(offers, max_price=None, seller_player=None, seller_city=None):
    """The offers that can be bought from, cheapest first
    Parameters
    ----------
    offers : list[dict]
    max_price : int or None
    seller_player, seller_city : str or None
        only that player's offers, or only that city's

    Returns
    -------
    offers : list[dict]
    """
    def same(a, b):
        return html_lib.unescape(str(a)).strip().lower() == html_lib.unescape(str(b)).strip().lower()

    return sorted(
        (
            offer for offer in offers
            if offer["amountAvailable"] > 0
            and (max_price is None or offer["precio"] <= max_price)
            and (seller_player is None or same(offer["jugadorAComprar"], seller_player))
            and (seller_city is None or same(offer["ciudadDestino"], seller_city))
        ),
        key=lambda o: o["precio"],
    )


def next_purchase(offers, remaining, ship_space, gold, max_price=None, seller_player=None, seller_city=None):
    """The offer to buy from next and how much: the cheapest one that matches, as much as
    the ships carry and the gold pays for
    Parameters
    ----------
    offers : list[dict]
        the offers on the market now
    remaining : int
        what is left to buy
    ship_space : int
        what the available ships carry
    gold : int

    Returns
    -------
    (offer, amount) : tuple
        (None, 0) when no offer matches; amount is 0 when the gold does not pay for one unit
    """
    candidates = matching_offers(offers, max_price, seller_player, seller_city)
    if not candidates:
        return None, 0
    offer = candidates[0]
    return offer, max(0, min(remaining, offer["amountAvailable"], ship_space, gold // offer["precio"]))


def price_cap(offers, amount):
    """The highest price among the cheapest offers that cover ``amount``"""
    cap = None
    for offer in sorted(offers, key=lambda o: o["precio"]):
        if amount <= 0:
            break
        if offer["amountAvailable"] > 0:
            cap = offer["precio"]
            amount -= offer["amountAvailable"]
    return cap


def config_from_saved(city, offers, amount_to_buy):
    """An older menu saved the trading post's city and the offers it showed: buy the same
    amount, never above the highest price it showed for that amount"""
    if not isinstance(city, dict):
        raise ValueError("city must be an object, got {!r}".format(city))
    if offers is not None and not isinstance(offers, (list, tuple)):
        raise ValueError("offers must be a list, got {!r}".format(offers))
    parsed_amount = asInt(amount_to_buy, "amount_to_buy", minimum=1) if amount_to_buy is not None else None
    try:
        cap = price_cap(offers or [], parsed_amount) if parsed_amount is not None else None
    except (KeyError, TypeError, ValueError):
        raise ValueError("offers has an invalid entry: {!r}".format(offers))
    config = {"city_id": city.get("id"), "amount": parsed_amount, "max_price": cap}
    if offers:
        if not isinstance(offers[0], dict) or "resource" not in offers[0]:
            raise ValueError("offers[0] must include 'resource', got {!r}".format(offers[0]))
        config["resource"] = resource_index(offers[0]["resource"])
    return config


def offers_text(resource, max_price, seller_player, seller_city):
    text = "{} offers".format(RESOURCE_KEYS[resource])
    if max_price is not None:
        text += " at or below {} gold".format(max_price)
    if seller_player is not None:
        text += " from {}".format(seller_player)
    if seller_city is not None:
        text += " from the city {}".format(seller_city)
    return text


async def prepare_buyResources(session, city_id=None, resource=None, amount=None, max_price=None, seller_player=None,
                               seller_city=None, city=None, offers=None, amount_to_buy=None):
    """Checks the config of a buyResources task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : int or str
        one of your cities with a trading post; it receives what is bought
    resource : str or int
        wood, wine, marble, crystal or sulfur (or 0 to 4)
    amount : int
    max_price : int
        highest price per unit to pay; null pays what the offers ask
    seller_player, seller_city : str
        buy only from that player, or only from that city (names as the trading post shows them)
    city, offers, amount_to_buy :
        saved by older menus

    Returns
    -------
    config : dict
    """
    if city is not None:
        saved = config_from_saved(city, offers, amount_to_buy)
        city_id = saved["city_id"]
        amount = saved["amount"]
        resource = saved.get("resource", resource)
        if max_price is None:
            max_price = saved["max_price"]
    if city_id is None:
        raise ValueError("city_id is needed: one of your cities with a trading post")
    if resource is None:
        raise ValueError("resource is needed: {}".format(", ".join(RESOURCE_KEYS)))
    if amount is None:
        raise ValueError("amount is needed")
    city_id = await requireOwnCity(session, city_id, "city_id")
    resource = resource_index(resource)
    amount = asInt(amount, "amount", minimum=1)
    if max_price is not None:
        max_price = asInt(max_price, "max_price", minimum=1)
    sellers = {}
    for key, value in (("seller_player", seller_player), ("seller_city", seller_city)):
        if value is not None and not str(value).strip():
            raise ValueError("{} must be a name or null, got {!r}".format(key, value))
        sellers[key] = str(value).strip() if value is not None else None

    market = await market_city(session, city_id)
    name = market["name"]
    free = market["freeSpaceForResources"][resource]
    if amount > free:
        raise ValueError("{} has room for {} {}, asked to buy {}".format(
            name, addThousandSeparator(free), RESOURCE_KEYS[resource], addThousandSeparator(amount)))
    matching = matching_offers(await live_offers(session, market, resource), max_price, **sellers)
    on_offer = sum(o["amountAvailable"] for o in matching)
    what = offers_text(resource, max_price, sellers["seller_player"], sellers["seller_city"])
    if on_offer == 0:
        raise ValueError("there are no {} in range of {}".format(what, name))
    if amount > on_offer:
        raise ValueError("the {} in range of {} add up to {}, asked to buy {}".format(
            what, name, addThousandSeparator(on_offer), addThousandSeparator(amount)))
    cost = calculateCost(matching, amount)
    gold, _ = await getGold(session, market)
    if cost > gold:
        raise ValueError("buying {} {} costs {} gold and you have {}".format(
            addThousandSeparator(amount), RESOURCE_KEYS[resource], addThousandSeparator(cost), addThousandSeparator(gold)))
    return {"city_id": city_id, "resource": RESOURCE_KEYS[resource], "amount": amount, "max_price": max_price, **sellers}


@task("buyResources", prepare=prepare_buyResources)
async def do_it(session, city_id=None, resource=None, amount=None, max_price=None, seller_player=None, seller_city=None,
                city=None, offers=None, amount_to_buy=None):
    """Buys from the cheapest offers that match, reading them again before each purchase.
    Ends when it bought ``amount``, or when no offer matches any more
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_id : str
    resource : str
    amount : int
    max_price : int or None
    seller_player, seller_city : str or None
    city, offers, amount_to_buy :
        saved by older menus
    """
    if city is not None:
        saved = config_from_saved(city, offers, amount_to_buy)
        city_id, amount = saved["city_id"], saved["amount"]
        resource = saved.get("resource", resource)
        max_price = saved["max_price"] if max_price is None else max_price
    resource = resource_index(resource)
    name = RESOURCE_KEYS[resource]
    try:
        market = await market_city(session, city_id)
    except ValueError as e:
        msg = "Nothing was bought: {}".format(e)
        session.setStatus(msg)
        await sendToBot(session, msg)
        return

    setInfoSignal(session, "\nI will buy {} {} to {}\n".format(addThousandSeparator(amount), name, market["name"]))
    # what is bought travels to the city: only what fits in its warehouse now
    total = min(amount, max(0, market["freeSpaceForResources"][resource]))
    ship_capacity, _ = await getShipCapacity(session)
    bought = 0
    spent = 0
    cap_problem = None
    if total < amount:
        cap_problem = "{} has room for {} {}".format(market["name"], addThousandSeparator(total), name)
    problem = None
    while bought < total:
        session.setStatus("Buying {} {} for {}: waiting for free ships".format(
            addThousandSeparator(total - bought), name, market["name"]))
        ships_available = await waitForArrival(session)
        # read after the wait: the offers may have changed meanwhile
        offers_now = await live_offers(session, market, resource)
        gold, _ = await getGold(session, market)
        offer, buy_amount = next_purchase(
            offers_now, total - bought, ships_available * ship_capacity, gold, max_price, seller_player, seller_city
        )
        if offer is None:
            problem = "there are no more {}".format(offers_text(resource, max_price, seller_player, seller_city))
            break
        if buy_amount == 0:
            problem = "not enough gold: {} gold, the cheapest offer asks {} per unit".format(
                addThousandSeparator(gold), offer["precio"])
            break
        price, problem = await buy(session, market, offer, buy_amount, ships_available, ship_capacity, max_price)
        if problem is not None:
            break
        bought += buy_amount
        spent += buy_amount * price

    problem = problem or cap_problem
    msg = "Bought {} of {} {} for {} gold @{}".format(
        addThousandSeparator(bought), addThousandSeparator(amount), name, addThousandSeparator(spent), getDateTime())
    if problem is not None:
        msg += ": {}".format(problem)
        await sendToBot(session, msg)
    session.setStatus(msg)


@configurator
async def buyResources(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    event : multiprocessing.Event
    stdin_fd: int
    predetermined_input : multiprocessing.managers.SyncManager.list
    """
    try:
        # get all the cities with a store
        commercial_cities = await getCommercialCities(session)
        if len(commercial_cities) == 0:
            await tui_message(
                "Buy Resources",
                "There is no trading post built.",
                level="warning",
            )
            return None

        city_by_id = {str(c["id"]): c for c in commercial_cities}
        city_choices = [(str(c["id"]), c["name"]) for c in commercial_cities]

        def _stage1_info(vals):
            c = city_by_id.get(str(vals.get("city_id", "")))
            r = vals.get("resource")
            if c is None or not isinstance(r, int) or not (0 <= r < len(materials_names)):
                return None
            free = max(0, c.get("freeSpaceForResources", [0] * 5)[r])
            return "Trading post: {} | Free space for {}: {}".format(
                c["name"], materials_names[r], addThousandSeparator(free)
            )

        stage1 = await tui_form(
            "Buy Resources",
            [
                Field(
                    key="city_id",
                    label="Trading post",
                    kind="select",
                    default=city_choices[0][0],
                    required=True,
                    choices=city_choices,
                ),
                Field(
                    key="resource",
                    label="Resource",
                    kind="select",
                    default=0,
                    required=True,
                    choices=[
                        (index, material_name)
                        for index, material_name in enumerate(materials_names)
                    ],
                ),
            ],
            subtitle="Select trading post and resource to search offers",
            info_fn=_stage1_info,
            submit_label="Search Offers",
        )
        if stage1 is None:
            return None

        city = city_by_id[str(stage1["city_id"])]
        resource = int(stage1["resource"])

        await search_offers(session, city, resource)
        offers = await getOffers(session, city)
        offers.sort(key=lambda o: o["precio"])
        if len(offers) == 0:
            await tui_message(
                "Buy Resources",
                "There are no offers available.",
                level="warning",
            )
            return None

        available = max(0, city["freeSpaceForResources"][resource])
        total_all_amount = sum(o["amountAvailable"] for o in offers)
        if total_all_amount <= 0:
            await tui_message(
                "Buy Resources",
                "There are no offers available.",
                level="warning",
            )
            return None
        if available <= 0:
            await tui_message(
                "Buy Resources",
                "{} has no free warehouse space for {}.".format(
                    city["name"], materials_names[resource]
                ),
                level="warning",
            )
            return None

        gold, __ = await getGold(session, city)
        if gold <= 0:
            await tui_message(
                "Buy Resources",
                "You have no gold to buy {}.".format(materials_names[resource]),
                level="warning",
            )
            return None
        players = list(dict.fromkeys(o["jugadorAComprar"] for o in offers))
        seller_cities = list(dict.fromkeys(o["ciudadDestino"] for o in offers))

        def _filter_offers(vals):
            mode = vals.get("filter_mode", BUY_FROM_ANYONE)
            if mode == BUY_FROM_PLAYER:
                sel = vals.get("seller_player")
                return (
                    [o for o in offers if o["jugadorAComprar"] == sel],
                    sel,
                    None,
                )
            if mode == BUY_FROM_CITY:
                sel = vals.get("seller_city")
                return (
                    [o for o in offers if o["ciudadDestino"] == sel],
                    None,
                    sel,
                )
            return offers, None, None

        breadcrumb = "City: {} | Resource: {} | Gold: {}".format(
            city["name"],
            materials_names[resource],
            addThousandSeparator(gold),
        )

        def _stage2_info(vals):
            cur_offers, _sp, _sc = _filter_offers(vals)
            tot_amt = sum(o["amountAvailable"] for o in cur_offers)
            tot_price = sum(o["amountAvailable"] * o["precio"] for o in cur_offers)
            max_buy = min(tot_amt, available)
            lines = [
                "Market: {} for {} gold ({} offer(s)) | Max buyable: {}".format(
                    addThousandSeparator(tot_amt),
                    addThousandSeparator(tot_price),
                    len(cur_offers),
                    addThousandSeparator(max_buy),
                )
            ]
            for o in cur_offers[:4]:
                lines.append(
                    "  {} ({}): {} @ {} gold".format(
                        o["jugadorAComprar"],
                        o["ciudadDestino"],
                        addThousandSeparator(o["amountAvailable"]),
                        o["precio"],
                    )
                )
            if len(cur_offers) > 4:
                lines.append("  ... and {} more offer(s)".format(len(cur_offers) - 4))
            return "\n".join(lines)

        stage2_defaults = {
            "filter_mode": BUY_FROM_ANYONE,
            "seller_player": players[0],
            "seller_city": seller_cities[0],
            "amount": min(total_all_amount, available),
        }

        while True:
            stage2 = await tui_form(
                "Buy Resources — Offers & Amount",
                [
                    Field(
                        key="filter_mode",
                        label="Seller filter",
                        kind="select",
                        default=stage2_defaults["filter_mode"],
                        required=True,
                        choices=[
                            (BUY_FROM_ANYONE, "Anyone in range (cheapest first)"),
                            (BUY_FROM_PLAYER, "A specific player"),
                            (BUY_FROM_CITY, "A specific city"),
                        ],
                    ),
                    Field(
                        key="seller_player",
                        label="Player",
                        kind="select",
                        default=stage2_defaults["seller_player"],
                        required=True,
                        indent=2,
                        choices=[(p, p) for p in players],
                        visible_when=lambda v: v.get("filter_mode") == BUY_FROM_PLAYER,
                    ),
                    Field(
                        key="seller_city",
                        label="City",
                        kind="select",
                        default=stage2_defaults["seller_city"],
                        required=True,
                        indent=2,
                        choices=[(c, c) for c in seller_cities],
                        visible_when=lambda v: v.get("filter_mode") == BUY_FROM_CITY,
                    ),
                    Field(
                        key="amount",
                        label="Amount to buy",
                        kind="int",
                        default=stage2_defaults["amount"],
                        min_val=1,
                        max_val=min(total_all_amount, available),
                        required=True,
                        help_text="Max warehouse space: {}".format(
                            addThousandSeparator(available)
                        ),
                    ),
                ],
                subtitle="Filter sellers and enter amount to buy",
                info=breadcrumb,
                info_fn=_stage2_info,
                submit_label="Review Purchase",
            )
            if stage2 is None:
                return None

            filtered_offers, seller_player, seller_city = _filter_offers(stage2)
            amount_to_buy = int(stage2["amount"])
            if amount_to_buy <= 0:
                await tui_message(
                    "Buy Resources",
                    "Purchase cancelled (amount must be at least 1).",
                    level="warning",
                )
                return None

            max_buyable = min(
                sum(o["amountAvailable"] for o in filtered_offers), available
            )
            if amount_to_buy > max_buyable:
                stage2_defaults["filter_mode"] = stage2["filter_mode"]
                if stage2.get("seller_player") is not None:
                    stage2_defaults["seller_player"] = stage2["seller_player"]
                if stage2.get("seller_city") is not None:
                    stage2_defaults["seller_city"] = stage2["seller_city"]
                stage2_defaults["amount"] = max_buyable
                await tui_message(
                    "Buy Resources",
                    "Only {} {} available for the selected filter / warehouse space.".format(
                        addThousandSeparator(max_buyable),
                        materials_names[resource],
                    ),
                    level="warning",
                )
                continue

            total_cost = calculateCost(filtered_offers, amount_to_buy)
            if total_cost > gold:
                stage2_defaults["filter_mode"] = stage2["filter_mode"]
                if stage2.get("seller_player") is not None:
                    stage2_defaults["seller_player"] = stage2["seller_player"]
                if stage2.get("seller_city") is not None:
                    stage2_defaults["seller_city"] = stage2["seller_city"]
                stage2_defaults["amount"] = amount_to_buy
                await tui_message(
                    "Buy Resources",
                    "Buying {} {} costs {} gold, but you only have {} gold. Lower the amount or change the filter.".format(
                        addThousandSeparator(amount_to_buy),
                        materials_names[resource],
                        addThousandSeparator(total_cost),
                        addThousandSeparator(gold),
                    ),
                    level="warning",
                )
                continue
            break

        cap = price_cap(filtered_offers, amount_to_buy)

        confirm_lines = [
            "City:         {}".format(city["name"]),
            "Resource:     {}".format(materials_names[resource]),
        ]
        if seller_player is not None:
            confirm_lines.append("Seller:       {} (player)".format(seller_player))
        elif seller_city is not None:
            confirm_lines.append("Seller:       {} (city)".format(seller_city))
        confirm_lines.extend([
            "Amount:       {}".format(addThousandSeparator(amount_to_buy)),
            "Max price:    {} gold/unit".format(cap),
            "",
            "Current gold: {}".format(addThousandSeparator(gold)),
            "Total cost:   {}".format(addThousandSeparator(total_cost)),
            "Final gold:   {}".format(addThousandSeparator(gold - total_cost)),
        ])
        proceed = await tui_confirm(
            "Confirm Purchase",
            "\n".join(confirm_lines),
            default=True,
            yes_label="Purchase",
            no_label="Cancel",
        )
        if not proceed:
            return None
    except KeyboardInterrupt:
        return None

    # the task reads the offers again before each purchase: the config keeps what the user
    # decided, and never more than the highest price shown for this amount
    return {
        "session": session,
        "city_id": str(city["id"]),
        "resource": RESOURCE_KEYS[resource],
        "amount": amount_to_buy,
        "max_price": cap,
        "seller_player": seller_player,
        "seller_city": seller_city,
    }


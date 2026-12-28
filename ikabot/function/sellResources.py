#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import math
import re
import traceback
from decimal import *

from ikabot.config import *
from ikabot.helpers.botComm import *
from ikabot.helpers.market import *
from ikabot.helpers.naval import getTotalShips
from ikabot.helpers.pedirInfo import getShipCapacity
from ikabot.helpers.planRoutes import waitForArrival
from ikabot.helpers.decorators import configurator, task
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
    tui_select,
)
from ikabot.helpers.varios import addThousandSeparator, wait, getDateTime
from ikabot.helpers.taskConfig import asId, asInt, getCityById, requireOwnCity
from ikabot.function.sendResources import RESOURCE_KEYS
from ikabot.function.buyResources import market_city, rejection, resource_index

MODES = ("sell_to_offers", "create_offer")
# the trade type of each good in the trading post's own offers
SELL = "444"
BUY = "333"
OFFER_KEYS = ("resource", "tradegood1", "tradegood2", "tradegood3", "tradegood4")


async def chooseCommercialCity(commercial_cities):
    """
    Parameters
    ----------
    commercial_cities : list[dict]

    Returns
    -------
    commercial_city : dict or None
    """
    return await tui_select(
        "Sell Resources — Trading Post",
        [(city, city["name"]) for city in commercial_cities],
        subtitle="In which city do you want to sell resources?",
    )


async def getMarketInfo(session, city):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict

    Returns
    -------
    response : dict
    """
    params = {
        "view": "branchOfficeOwnOffers",
        "activeTab": "tab_branchOfficeOwnOffers",
        "cityId": city["id"],
        "position": city["pos"],
        "backgroundView": "city",
        "currentCityId": city["id"],
        "templateView": "branchOfficeOwnOffers",
        "currentTab": "tab_branchOfficeOwnOffers",
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    resp = await session.post(params=params, noIndex=True)
    return json.loads(resp, strict=False)[1][1][1]


async def getOffers(session, my_market_city, resource_type):
    """The offers to buy ``resource_type`` in range of the trading post
    Parameters
    ----------
    session : ikabot.web.session.Session
    my_market_city : dict
    resource_type : int

    Returns
    -------
    offers : list
        (city name, player name, amount, price, distance, city id) for each offer
    """
    if resource_type == 0:
        resource_type = "resource"
    else:
        resource_type = str(resource_type)
    data = {
        "cityId": my_market_city["id"],
        "position": my_market_city["pos"],
        "view": "branchOffice",
        "activeTab": "bargain",
        "type": "333",
        "searchResource": resource_type,
        "range": my_market_city["rango"],
        "backgroundView": "city",
        "currentCityId": my_market_city["id"],
        "templateView": "branchOffice",
        "currentTab": "bargain",
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    resp = await session.post(params=data)
    html = json.loads(resp, strict=False)[1][1][1]

    processed_offers = []
    for row in re.findall(r'<tr[^>]*>([\s\S]*?)</tr>', html):
        city_match   = re.search(r'<td class="short_text80">(.*?)<br/>\((.*?)\)', row)
        amount_match = re.search(r'<div class="tooltip">([\d,.]+)</div>', row)
        price_match  = re.search(r'<td style="white-space:nowrap;">(\d+)', row)
        dist_match   = re.search(r'<td>(\d+)</td>', row)
        dest_match   = re.search(r'href="\?view=takeOffer&destinationCityId=(\d+)', row)

        if not all([city_match, amount_match, price_match, dist_match, dest_match]):
            continue

        raw_amount = amount_match.group(1).replace('.', '').replace(',', '')
        processed_offers.append((
            city_match.group(1).strip(),
            city_match.group(2).strip(),
            int(raw_amount),
            int(price_match.group(1)),
            int(dist_match.group(1)),
            int(dest_match.group(1)),
        ))

    return processed_offers


async def _try_get_gold(session, city):
    """Best-effort gold fetch for Stage 2 breadcrumb display."""
    try:
        gold, _ = await getGold(session, city)
        return gold
    except Exception:
        return None


def _sell_breadcrumb(city, resource_type, gold, available):
    gold_part = (
        " | Gold: {}".format(addThousandSeparator(gold))
        if gold is not None
        else ""
    )
    return "City: {} | Resource: {}{} | Available: {}".format(
        city["name"],
        materials_names[resource_type],
        gold_part,
        addThousandSeparator(available),
    )


async def sellToOffers(session, city_to_buy_from, resource_type, *, gold=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    city_to_buy_from : dict
    resource_type : int
    gold : int or None
    """
    offers = await getOffers(session, city_to_buy_from, resource_type)

    if len(offers) == 0:
        await tui_message(
            "Sell Resources",
            "No buy offers available in range.",
            level="warning",
        )
        return None

    available = city_to_buy_from["availableResources"][resource_type]
    if available <= 0:
        await tui_message(
            "Sell Resources",
            "{} has no {} available to sell.".format(
                city_to_buy_from["name"], materials_names[resource_type]
            ),
            level="warning",
        )
        return None

    offer_choices = []
    for idx, offer in enumerate(offers):
        cityname, username, amount, price, dist, destination_city_id = offer
        cityname = cityname.strip()
        amount = int(amount)
        price = int(price)
        label = "{} ({}): {} @ {:d} gold (total {}, dist {})".format(
            cityname,
            username,
            addThousandSeparator(amount),
            price,
            addThousandSeparator(price * amount),
            dist,
        )
        offer_choices.append((idx, label))

    breadcrumb = _sell_breadcrumb(city_to_buy_from, resource_type, gold, available)
    all_offer_indices = list(range(len(offers)))

    def _stage2_info(vals):
        sel_idxs = vals.get("selected_offers") or []
        chosen = [offers[i] for i in sel_idxs if 0 <= i < len(offers)]
        sel_total = sum(int(o[2]) for o in chosen)
        max_sell = min(available, sel_total)
        return "Selected offers total: {} | Max sellable: {}".format(
            addThousandSeparator(sel_total),
            addThousandSeparator(max_sell),
        )

    default_offers = list(all_offer_indices)
    default_amount = min(available, sum(int(o[2]) for o in offers))

    while True:
        form_vals = await tui_form(
            "Sell Resources — Buy Offers & Amount",
            [
                Field(
                    key="selected_offers",
                    label="Buy offers",
                    kind="multi_select",
                    default=default_offers,
                    choices=offer_choices,
                    require_one=True,
                    help_text="Toggle buy offers to sell to",
                ),
                Field(
                    key="amount",
                    label="Amount to sell",
                    kind="int",
                    default=default_amount,
                    min_val=1,
                    max_val=available,
                    required=True,
                    help_text="Max available in city: {}".format(
                        addThousandSeparator(available)
                    ),
                ),
            ],
            subtitle="Select offers and amount to sell",
            info=breadcrumb,
            info_fn=_stage2_info,
            submit_label="Review Sale",
        )
        if form_vals is None:
            return None

        selected_indices = list(form_vals.get("selected_offers") or [])
        if not selected_indices:
            return None

        chosen_offers = sorted(
            (offers[i] for i in selected_indices),
            key=lambda o: -int(o[3]),
        )
        total_amount = sum(int(offer[2]) for offer in chosen_offers)
        max_sellable = min(available, total_amount)
        amount_to_sell = int(form_vals["amount"])
        if amount_to_sell <= 0:
            await tui_message(
                "Sell Resources",
                "Sale cancelled (amount must be at least 1).",
                level="warning",
            )
            return None

        if amount_to_sell > max_sellable:
            default_offers = selected_indices
            default_amount = max_sellable
            await tui_message(
                "Sell Resources",
                "Selected offers only accept up to {} {}.".format(
                    addThousandSeparator(max_sellable),
                    materials_names[resource_type],
                ),
                level="warning",
            )
            continue
        break

    left_to_sell = amount_to_sell
    profit = 0
    for offer in chosen_offers:
        amount = int(offer[2])
        price = int(offer[3])
        sell_qty = min(amount, left_to_sell)
        left_to_sell -= sell_qty
        profit += sell_qty * price

    min_price = min(int(offer[3]) for offer in chosen_offers)
    proceed = await tui_confirm(
        "Confirm Sale",
        (
            "City:      {}\n"
            "Resource:  {}\n"
            "Amount:    {}\n"
            "Min price: {} gold/unit\n"
            "Profit:    {} gold"
        ).format(
            city_to_buy_from["name"],
            materials_names[resource_type],
            addThousandSeparator(amount_to_sell),
            min_price,
            addThousandSeparator(profit),
        ),
        default=True,
        yes_label="Sell Now",
        no_label="Cancel",
    )
    if not proceed:
        return None

    # the task reads the offers again before each sale: the config keeps the offers the
    # user chose (their cities) and never less than the lowest price among them
    return {
        "session": session,
        "mode": "sell_to_offers",
        "city_id": str(city_to_buy_from["id"]),
        "resource": RESOURCE_KEYS[resource_type],
        "amount": amount_to_sell,
        "min_price": min_price,
        "buyers": [str(offer[5]) for offer in chosen_offers],
    }


async def createOffer(session, my_offering_market_city, resource_type, *, gold=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    my_offering_market_city : dict
    resource_type : int
    gold : int or None
    """
    html = await getMarketInfo(session, my_offering_market_city)
    current = own_offers(html)[resource_type]
    if current["type"] == BUY and current["amount"] > 0:
        await tui_message(
            "Create Market Offer",
            "{} has an offer to buy {} {}: remove it first, the trading post has one offer per resource.".format(
                my_offering_market_city["name"],
                addThousandSeparator(current["amount"]),
                materials_names[resource_type],
            ),
            level="warning",
        )
        return None
    total_available_amount_of_resource = my_offering_market_city["availableResources"][
        resource_type
    ]
    if total_available_amount_of_resource <= 0:
        await tui_message(
            "Create Market Offer",
            "{} has no {} available to sell.".format(
                my_offering_market_city["name"], materials_names[resource_type]
            ),
            level="warning",
        )
        return None

    price_min, price_max = price_limits(html, resource_type)
    breadcrumb = _sell_breadcrumb(
        my_offering_market_city,
        resource_type,
        gold,
        total_available_amount_of_resource,
    )

    def _offer_info(vals):
        amt = vals.get("amount")
        prc = vals.get("price")
        if isinstance(amt, int) and isinstance(prc, int) and amt > 0 and prc > 0:
            return "Price range: {}..{} gold | Estimated revenue: {} gold".format(
                price_min, price_max, addThousandSeparator(amt * prc)
            )
        return "Allowed price range: {}..{} gold".format(price_min, price_max)

    form_vals = await tui_form(
        "Create Market Offer",
        [
            Field(
                key="amount",
                label="Amount to sell",
                kind="int",
                default=total_available_amount_of_resource,
                required=True,
                min_val=1,
                max_val=total_available_amount_of_resource,
                help_text="Max available: {}".format(
                    addThousandSeparator(total_available_amount_of_resource)
                ),
            ),
            Field(
                key="price",
                label="Price per unit (gold)",
                kind="int",
                default=price_max,
                required=True,
                min_val=price_min,
                max_val=price_max,
                help_text="Allowed range: {}..{} gold".format(price_min, price_max),
            ),
        ],
        subtitle="{} in {}".format(
            materials_names[resource_type], my_offering_market_city["name"]
        ),
        info=breadcrumb,
        info_fn=_offer_info,
        submit_label="Review Offer",
    )
    if form_vals is None:
        return None

    amount_to_sell = int(form_vals["amount"])
    if amount_to_sell <= 0:
        await tui_message(
            "Create Market Offer",
            "Offer cancelled (amount must be at least 1).",
            level="warning",
        )
        return None
    price = int(form_vals["price"])

    proceed = await tui_confirm(
        "Confirm Market Offer",
        (
            "City:     {}\n"
            "Resource: {}\n"
            "Amount:   {}\n"
            "Price:    {} gold/unit\n"
            "Total:    {} gold"
        ).format(
            my_offering_market_city["name"],
            materials_names[resource_type],
            addThousandSeparator(amount_to_sell),
            addThousandSeparator(price),
            addThousandSeparator(price * amount_to_sell),
        ),
        default=True,
        yes_label="Create Offer",
        no_label="Cancel",
    )
    if not proceed:
        return None

    # the task reads the trading post's capacity when it adds to the offer
    return {
        "session": session,
        "mode": "create_offer",
        "city_id": str(my_offering_market_city["id"]),
        "resource": RESOURCE_KEYS[resource_type],
        "amount": amount_to_sell,
        "price": price,
    }


def price_limits(html, resource):
    """The lowest and highest price the trading post accepts for ``resource``"""
    price_max, price_min = re.findall(r"\'upper\': (\d+),\s*\'lower\': (\d+)", html)[resource]
    return int(price_min), int(price_max)


def own_offers(html):
    """The trading post's own offers, one per good, as the game shows them
    Parameters
    ----------
    html : str
        the trading post's own offers page (getMarketInfo)

    Returns
    -------
    offers : list[dict]
        {"type": SELL or BUY, "amount": int, "price": int} for wood, wine, marble, crystal and sulfur
    """
    offers = []
    for key in OFFER_KEYS:
        select = re.search(r'<select[^>]*name="{}TradeType"[\s\S]*?</select>'.format(key), html)
        trade_type = re.search(r'<option\s+value="(\d+)"[^>]*\bselected', select.group(0)) if select else None
        amount = re.search(r'name="{0}"\s*id="{0}"\s*value="(\d+)"'.format(key), html)
        price = re.search(r'name="{0}Price"\s*id="{0}Price"[^>]*?value="(\d+)"'.format(key), html)
        if not (trade_type and amount and price):
            raise ValueError("could not read the offers of the trading post")
        offers.append({"type": trade_type.group(1), "amount": int(amount.group(1)), "price": int(price.group(1))})
    return offers


def offers_payload(city, offers, resource, amount, price):
    """The request that sets the trading post's offers: the current ones, with ``resource``
    offered for sale (``amount`` at ``price``). The game sets the five goods at once, so
    the others must be sent as they are or they would be removed
    Parameters
    ----------
    city : dict
    offers : list[dict]
        as returned by own_offers
    resource : int
    amount : int
    price : int

    Returns
    -------
    payload : dict
    """
    payload = {
        "cityId": city["id"],
        "position": city["pos"],
        "action": "CityScreen",
        "function": "updateOffers",
        "backgroundView": "city",
        "currentCityId": city["id"],
        "templateView": "branchOfficeOwnOffers",
        "currentTab": "tab_branchOfficeOwnOffers",
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    for i, key in enumerate(OFFER_KEYS):
        offer = {"type": SELL, "amount": amount, "price": price} if i == resource else offers[i]
        payload[key + "TradeType"] = offer["type"]
        payload[key] = offer["amount"]
        payload[key + "Price"] = offer["price"]
    return payload


def matching_buy_offers(offers, min_price=None, buyers=None):
    """The offers that can be sold to, the best paid first
    Parameters
    ----------
    offers : list[tuple]
        as returned by getOffers
    min_price : int or None
    buyers : list[str] or None
        only the offers of these cities

    Returns
    -------
    offers : list[tuple]
    """
    return sorted(
        (
            offer for offer in offers
            if offer[2] > 0
            and (min_price is None or offer[3] >= min_price)
            and (buyers is None or str(offer[5]) in buyers)
        ),
        key=lambda o: -o[3],
    )


def next_sale(offers, remaining, ship_space, available, min_price=None, buyers=None):
    """The offer to sell to next and how much: the best paid one that matches, as much as
    the ships carry and the city has
    Parameters
    ----------
    offers : list[tuple]
        the offers on the market now
    remaining : int
        what is left to sell
    ship_space : int
        what the available ships carry
    available : int
        what the city has of the resource

    Returns
    -------
    (offer, amount) : tuple
        (None, 0) when no offer matches; amount is 0 when the city has none left
    """
    candidates = matching_buy_offers(offers, min_price, buyers)
    if not candidates:
        return None, 0
    offer = candidates[0]
    return offer, max(0, min(remaining, offer[2], ship_space, available))


def config_from_saved(mode, amount_to_sell, offers, resource_type, city_to_buy_from, city):
    """An older menu saved the trading post's city, and the offers it showed"""
    if mode == "sell_to_offers" and city_to_buy_from is not None:
        if not isinstance(city_to_buy_from, dict):
            raise ValueError("city_to_buy_from must be an object, got {!r}".format(city_to_buy_from))
        if offers is not None and not isinstance(offers, (list, tuple)):
            raise ValueError("offers must be a list, got {!r}".format(offers))
        try:
            min_price = min(int(o[3]) for o in offers) if offers else None
            buyers = [str(o[5]) for o in offers] if offers else None
        except (IndexError, TypeError, ValueError):
            raise ValueError("offers has an invalid entry: {!r}".format(offers))
        return {
            "city_id": city_to_buy_from.get("id"), "resource": resource_type, "amount": amount_to_sell,
            "min_price": min_price, "buyers": buyers,
        }
    if mode == "create_offer" and city is not None:
        if not isinstance(city, dict):
            raise ValueError("city must be an object, got {!r}".format(city))
        return {"city_id": city.get("id"), "resource": resource_type, "amount": amount_to_sell}
    return {}


def offers_text(resource, min_price, buyers):
    text = "offers to buy {}".format(RESOURCE_KEYS[resource])
    if min_price is not None:
        text += " at {} gold or more".format(min_price)
    if buyers is not None:
        text += " from the cities {}".format(", ".join(buyers))
    return text


async def prepare_sellResources(session, mode=None, city_id=None, resource=None, amount=None, min_price=None, buyers=None,
                                price=None, amount_to_sell=None, offers=None, resource_type=None, city_to_buy_from=None,
                                sell_market_capacity=None, city=None):
    """Checks the config of a sellResources task started from the CLI
    Parameters
    ----------
    session : ikabot.web.session.Session
    mode : str
        "sell_to_offers": sell to other players' offers to buy; "create_offer": offer it for
        sale in your trading post
    city_id : int or str
        one of your cities with a trading post; the resource leaves from it
    resource : str or int
        wood, wine, marble, crystal or sulfur (or 0 to 4)
    amount : int
    min_price : int
        sell_to_offers: lowest price per unit to accept; null accepts any
    buyers : list
        sell_to_offers: only the offers of these city ids; null sells to anyone in range
    price : int
        create_offer: price per unit, within what the trading post accepts
    amount_to_sell, offers, resource_type, city_to_buy_from, sell_market_capacity, city :
        saved by older menus

    Returns
    -------
    config : dict
    """
    mode = str(mode).strip().lower() if mode is not None else None
    if mode not in MODES:
        raise ValueError('mode must be "sell_to_offers" (sell to offers to buy) or "create_offer" (offer it in your '
                         'trading post), got {!r}'.format(mode))
    saved = config_from_saved(mode, amount_to_sell, offers, resource_type, city_to_buy_from, city)
    if saved:
        city_id, resource, amount = saved["city_id"], saved["resource"], saved["amount"]
        if mode == "sell_to_offers":
            min_price = saved["min_price"] if min_price is None else min_price
            buyers = saved["buyers"] if buyers is None else buyers
    for key, value in (("city_id", city_id), ("resource", resource), ("amount", amount)):
        if value is None:
            raise ValueError("{} is needed".format(key))
    city_id = await requireOwnCity(session, city_id, "city_id")
    resource = resource_index(resource)
    amount = asInt(amount, "amount", minimum=1)
    name = RESOURCE_KEYS[resource]
    market = await market_city(session, city_id)
    have = market["availableResources"][resource]
    if amount > have:
        raise ValueError("{} has {} {}, asked to sell {}".format(
            market["name"], addThousandSeparator(have), name, addThousandSeparator(amount)))
    config = {"mode": mode, "city_id": city_id, "resource": name, "amount": amount}

    if mode == "sell_to_offers":
        if min_price is not None:
            min_price = asInt(min_price, "min_price", minimum=1)
        if buyers is not None:
            if not isinstance(buyers, (list, tuple)) or not buyers:
                raise ValueError("buyers must be a list of city ids or null, got {!r}".format(buyers))
            buyers = list(dict.fromkeys(asId(b, "buyers[{}]".format(i)) for i, b in enumerate(buyers)))
        matching = matching_buy_offers(await getOffers(session, market, resource), min_price, buyers)
        on_offer = sum(o[2] for o in matching)
        if on_offer == 0:
            raise ValueError("there are no {} in range of {}".format(offers_text(resource, min_price, buyers), market["name"]))
        if amount > on_offer:
            raise ValueError("the {} in range of {} add up to {}, asked to sell {}".format(
                offers_text(resource, min_price, buyers), market["name"], addThousandSeparator(on_offer), addThousandSeparator(amount)))
        config.update({"min_price": min_price, "buyers": buyers})
        return config

    if price is None:
        raise ValueError("price is needed for create_offer")
    html = await getMarketInfo(session, market)
    lowest, highest = price_limits(html, resource)
    price = asInt(price, "price", minimum=lowest, maximum=highest)
    current = own_offers(html)[resource]
    if current["type"] == BUY and current["amount"] > 0:
        raise ValueError("{} has an offer to buy {} {}: remove it first, the trading post has one offer per resource".format(
            market["name"], addThousandSeparator(current["amount"]), name))
    config["price"] = price
    return config


@task("sellResources", prepare=prepare_sellResources)
async def do_it(session, mode, city_id=None, resource=None, amount=None, min_price=None, buyers=None, price=None,
                amount_to_sell=None, offers=None, resource_type=None, city_to_buy_from=None, sell_market_capacity=None, city=None):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    mode : str
        "sell_to_offers" or "create_offer"
    city_id : str
    resource : str
    amount : int
    min_price : int or None
    buyers : list[str] or None
    price : int
    amount_to_sell, offers, resource_type, city_to_buy_from, sell_market_capacity, city :
        saved by older menus
    """
    saved = config_from_saved(mode, amount_to_sell, offers, resource_type, city_to_buy_from, city)
    if saved:
        city_id, resource, amount = saved["city_id"], saved["resource"], saved["amount"]
        if mode == "sell_to_offers":
            min_price = saved["min_price"] if min_price is None else min_price
            buyers = saved["buyers"] if buyers is None else buyers
    resource = resource_index(resource)
    try:
        market = await market_city(session, city_id)
    except ValueError as e:
        msg = "Nothing was sold: {}".format(e)
        session.setStatus(msg)
        await sendToBot(session, msg)
        return
    setInfoSignal(session, "\nI sell {} of {} in {}\n".format(
        addThousandSeparator(amount), materials_names[resource], market["name"]))
    if mode == "sell_to_offers":
        await sell_to_offers(session, market, resource, amount, min_price, buyers)
    elif mode == "create_offer":
        await create_offer(session, market, resource, amount, price)


@configurator
async def sellResources(session, event, stdin_fd, predetermined_input):
    try:
        commercial_cities = await getCommercialCities(session)
        if len(commercial_cities) == 0:
            await tui_message(
                "Sell Resources",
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
            avail = c.get("availableResources", [0] * 5)[r]
            return "Trading post: {} | Available {}: {}".format(
                c["name"], materials_names[r], addThousandSeparator(avail)
            )

        stage1 = await tui_form(
            "Sell Resources",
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
                Field(
                    key="mode",
                    label="Sell mode",
                    kind="select",
                    default="sell_to_offers",
                    required=True,
                    choices=[
                        ("sell_to_offers", "Sell to existing buy offers"),
                        ("create_offer", "Create your own sell offer"),
                    ],
                ),
            ],
            subtitle="Choose trading post, resource, and selling mode",
            info_fn=_stage1_info,
            submit_label="Continue",
        )
        if stage1 is None:
            return None

        city = city_by_id[str(stage1["city_id"])]
        resource = int(stage1["resource"])
        selected = stage1["mode"]
        gold = await _try_get_gold(session, city)

        if selected == "sell_to_offers":
            return await sellToOffers(session, city, resource, gold=gold)
        return await createOffer(session, city, resource, gold=gold)
    except KeyboardInterrupt:
        return None


async def sell(session, city, offer, amount, resource_type, ships_available, ship_capacity):
    """Sells ``amount`` to one offer to buy
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
    offer : tuple
        as returned by getOffers
    amount : int
    resource_type : int

    Returns
    -------
    problem : str or None
        why nothing was sold
    """
    cityname, username, _, precio, _, destination_city_id = offer
    ships_used = min(ships_available, math.ceil(Decimal(amount) / Decimal(ship_capacity)))
    data = {
        "action": "transportOperations",
        "function": "sellGoodsAtAnotherBranchOffice",
        "cityId": city["id"],
        "destinationCityId": destination_city_id,
        "oldView": "branchOffice",
        "position": city["pos"],
        "avatar2Name": username,
        "city2Name": cityname,
        "type": "333",
        "activeTab": "bargain",
        "transportDisplayPrice": "0",
        "premiumTransporter": "0",
        "normalTransportersMax": ships_available,
        "capacity": "5",
        "max_capacity": "5",
        "jetPropulsion": "0",
        "transporters": str(ships_used),
        "backgroundView": "city",
        "currentCityId": city["id"],
        "templateView": "takeOffer",
        "currentTab": "bargain",
        "actionRequest": actionRequest,
        "ajax": "1",
    }
    if resource_type == 0:
        data["cargo_resource"] = amount
        data["resourcePrice"] = precio
    else:
        data["tradegood{:d}Price".format(resource_type)] = precio
        data["cargo_tradegood{:d}".format(resource_type)] = amount

    await session.get(city_url + str(city["id"]), noIndex=True)
    problem = rejection(await session.post(params=data))
    if problem is not None:
        return "the game did not take the sale: {}".format(problem)
    session.setStatus(
        f"Sold {addThousandSeparator(amount)} {materials_names[resource_type]} for {precio} gold to {cityname} ({username}) <--- {city['name']} | {getDateTime()}"
    )
    return None


async def sell_to_offers(session, city, resource, amount, min_price=None, buyers=None):
    """Sells to the best paid offers that match, reading them again before each sale.
    Ends when it sold ``amount``, or when no offer matches any more
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
        the trading post's city (market_city)
    resource : int
    amount : int
    min_price : int or None
    buyers : list[str] or None
    """
    name = RESOURCE_KEYS[resource]
    ship_capacity, _ = await getShipCapacity(session)
    sold = 0
    earned = 0
    problem = None
    while sold < amount:
        session.setStatus("Selling {} {} from {}: waiting for free ships".format(
            addThousandSeparator(amount - sold), name, city["name"]))
        ships_available = await waitForArrival(session)
        available = (await getCityById(session, city["id"]))["availableResources"][resource]
        offer, sell_amount = next_sale(
            await getOffers(session, city, resource), amount - sold, ships_available * ship_capacity, available, min_price, buyers
        )
        if offer is None:
            problem = "there are no more {}".format(offers_text(resource, min_price, buyers))
            break
        if sell_amount == 0:
            problem = "{} has no {} left".format(city["name"], name)
            break
        problem = await sell(session, city, offer, sell_amount, resource, ships_available, ship_capacity)
        if problem is not None:
            break
        sold += sell_amount
        earned += sell_amount * offer[3]

    msg = "Sold {} of {} {} for {} gold @{}".format(
        addThousandSeparator(sold), addThousandSeparator(amount), name, addThousandSeparator(earned), getDateTime())
    if problem is not None:
        msg += ": {}".format(problem)
        await sendToBot(session, msg)
    session.setStatus(msg)


async def create_offer(session, city, resource, amount, price):
    """Offers ``amount`` for sale in the trading post at ``price``, adding it as the
    trading post makes room, and tells the user when it is sold
    Parameters
    ----------
    session : ikabot.web.session.Session
    city : dict
        the trading post's city (market_city)
    resource : int
    amount : int
    price : int
    """
    name = RESOURCE_KEYS[resource]

    async def stop(problem):
        msg = "Offered {} of {} {} at {} in {}: {}".format(
            addThousandSeparator(amount - left), addThousandSeparator(amount), name, price, city["name"], problem)
        session.setStatus(msg)
        await sendToBot(session, msg)

    left = amount
    current = own_offers(await getMarketInfo(session, city))[resource]
    if current["type"] == BUY and current["amount"] > 0:
        return await stop("there is an offer to buy {} {}".format(addThousandSeparator(current["amount"]), name))
    previous_on_sell = current["amount"]
    while True:
        html = await getMarketInfo(session, city)
        offers_now = own_offers(html)
        if offers_now[resource]["type"] == BUY and offers_now[resource]["amount"] > 0:
            return await stop("there is an offer to buy {} {}".format(addThousandSeparator(offers_now[resource]["amount"]), name))
        on_sale = offers_now[resource]["amount"]
        # if part of the pre-existing offer sold while we waited, lower the baseline so we wait for our own units
        previous_on_sell = min(previous_on_sell, on_sale)
        # trading post capacity is shared across all 5 goods
        total_on_market = sum(o["amount"] for o in offers_now)
        room = max(0, storageCapacityOfMarket(html) - total_on_market)
        available = (await getCityById(session, city["id"]))["availableResources"][resource]
        add = min(left, room, available)
        if add > 0:
            problem = rejection(await session.post(params=offers_payload(city, offers_now, resource, on_sale + add, price)))
            if problem is not None:
                return await stop("the game did not take the offer: {}".format(problem))
            left -= add
        if left == 0:
            break
        if room > 0 and available == 0:
            return await stop("{} has no {} left".format(city["name"], name))
        session.setStatus("Offered {} of {} {} at {} in {}: the rest when the trading post has room (checks every 2 hours)".format(
            addThousandSeparator(amount - left), addThousandSeparator(amount), name, price, city["name"]))
        await wait(60 * 60 * 2)

    # wait until the last of our offer is actually bought, and let the user know
    session.setStatus("Offered {} {} at {} in {}: waiting until it is sold".format(
        addThousandSeparator(amount), name, price, city["name"]))
    while True:
        current_offer = own_offers(await getMarketInfo(session, city))[resource]
        if current_offer["type"] != SELL or current_offer["amount"] <= previous_on_sell:
            break
        await wait(60 * 60 * 2)
    msg = "{} of {} was sold at {:d}".format(addThousandSeparator(amount), materials_names[resource], price)
    await sendToBot(session, msg)
    session.setStatus("{} @{}".format(msg, getDateTime()))

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import sys

import httpx

import ikabot.config as config
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import read


def _extract_proxy_url(proxy_dict):
    if not isinstance(proxy_dict, dict):
        return None
    return proxy_dict.get("https") or proxy_dict.get("http") or None


def _test_proxy_sync(session, proxy_dict):
    try:
        proxy_url = _extract_proxy_url(proxy_dict)
        client_kwargs = {
            "verify": config.do_ssl_verify,
            "timeout": 10.0,
            "follow_redirects": True,
        }
        if proxy_url:
            client_kwargs["proxy"] = proxy_url
        with httpx.Client(**client_kwargs) as client:
            client.get(session.urlBase)
    except Exception as e:
        print("Proxy test failure. Error: " + str(e))
        return False
    return True


def show_proxy(session):
    session_data = session.getSessionData()
    msg = "using proxy:"
    if "proxy" in session_data and session_data["proxy"]["set"] is True:
        curr_proxy = session_data["proxy"]["conf"]["https"]
        if _test_proxy_sync(session, session_data["proxy"]["conf"]) is False:
            session_data["proxy"]["set"] = False
            session.setSessionData(session_data)
            sys.exit(
                "the {} proxy does not work, it has been removed".format(curr_proxy)
            )
        if msg not in config.update_msg:
            # add proxy message
            config.update_msg += "{} {}\n".format(msg, curr_proxy)
        else:
            # delete old proxy message
            config.update_msg = config.update_msg.replace(
                "\n".join(config.update_msg.split("\n")[-2:]), ""
            )
            # add new proxy message
            config.update_msg += "{} {}\n".format(msg, curr_proxy)
    elif msg in config.update_msg:
        # delete old proxy message
        config.update_msg = config.update_msg.replace(
            "\n".join(config.update_msg.split("\n")[-2:]), ""
        )


async def test_proxy(session, proxy_dict):
    try:
        proxy_url = _extract_proxy_url(proxy_dict)
        client_kwargs = {
            "verify": config.do_ssl_verify,
            "timeout": 10.0,
            "follow_redirects": True,
        }
        if proxy_url:
            client_kwargs["proxy"] = proxy_url
        async with httpx.AsyncClient(**client_kwargs) as client:
            await client.get(session.urlBase)
    except Exception as e:
        print("Proxy test failure. Error: " + str(e))
        return False
    return True


async def read_proxy(session):
    print(
        "Enter the proxy: protocol://username:password@address:port\n(examples: socks5://127.0.0.1:9050, https://45.117.163.22:8080):"
    )
    print("Enter 0 to go back.")
    while True:
        proxy_str = read(msg="proxy: ", additionalValues=["0"])
        if proxy_str == "0":
            return None
        if not proxy_str.strip():
            print("The proxy address can't be empty.")
            continue
        break
    proxy_dict = {"http": proxy_str, "https": proxy_str}
    if await test_proxy(session, proxy_dict) is False:
        print("The proxy does not work.")
        enter()
        return None
    print("The proxy works and it will be used for all future requests sent by new ikabot processes.")
    enter()
    return proxy_dict


@configurator
async def proxyConf(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : Event
    stdin_fd: int
    predetermined_input : list
    """
    try:
        banner()
        print(
            "Warning: The proxy does not apply to the requests sent to the lobby!\n"
        )

        session_data = session.getSessionData()
        if inspect.isawaitable(session_data):
            session_data = await session_data
        if "proxy" not in session_data or session_data["proxy"]["set"] is False:
            print("Right now, there is no proxy configured.")
            proxy_dict = await read_proxy(session)
            if proxy_dict is None:
                event.set()
                return
            session_data["proxy"] = {}
            session_data["proxy"]["conf"] = proxy_dict
            session_data["proxy"]["set"] = True
        else:
            curr_proxy = session_data["proxy"]["conf"]["https"]
            print("Current proxy: {}".format(curr_proxy))
            print("What do you want to do?")
            print("0) Exit")
            print("1) Set a new proxy")
            print("2) Remove the current proxy")
            rta = read(min=0, max=2)

            if rta == 0:
                event.set()
                return
            if rta == 1:
                proxy_dict = await read_proxy(session)
                if proxy_dict is None:
                    event.set()
                    return
                session_data["proxy"]["conf"] = proxy_dict
                session_data["proxy"]["set"] = True
            if rta == 2:
                session_data["proxy"]["set"] = False
                print("The proxy has been removed.")
                enter()

        set_res = session.setSessionData(session_data)
        if inspect.isawaitable(set_res):
            await set_res
        event.set()
    except KeyboardInterrupt:
        event.set()
        return
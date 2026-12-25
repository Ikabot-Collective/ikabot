#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import sys

import httpx

import ikabot.config as config
from ikabot.helpers.decorators import configurator
from ikabot.helpers.tui import tui_input, tui_message, tui_select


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
    info_text = (
        "Warning: The proxy does not apply to requests sent to the lobby!\n\n"
        "Format: protocol://username:password@address:port\n"
        "Examples:\n"
        "  socks5://127.0.0.1:9050\n"
        "  https://45.117.163.22:8080\n"
        "  http://user:pass@1.2.3.4:8080"
    )
    proxy_str = await tui_input(
        "Configure Proxy",
        "Proxy URL",
        info=info_text,
        additional_values=["0"],
        validator=lambda v: None if str(v).strip() else "The proxy address can't be empty.",
    )
    if proxy_str is None or str(proxy_str).strip() == "0":
        return None
    proxy_str = str(proxy_str).strip()
    proxy_dict = {"http": proxy_str, "https": proxy_str}
    if await test_proxy(session, proxy_dict) is False:
        await tui_message(
            "Proxy Test Failed",
            f"The proxy '{proxy_str}' did not respond properly and was not saved.",
            level="error",
        )
        return None
    await tui_message(
        "Proxy Configured",
        "The proxy works and will be used for all future requests sent by new ikabot tasks.",
        level="success",
    )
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
        session_data = session.getSessionData()
        if inspect.isawaitable(session_data):
            session_data = await session_data

        has_proxy = (
            isinstance(session_data.get("proxy"), dict)
            and session_data["proxy"].get("set") is True
        )
        if not has_proxy:
            action = await tui_select(
                "Configure Proxy",
                [("set", "Enable / set a proxy")],
                subtitle="Current proxy: None",
                info="Warning: The proxy does not apply to the requests sent to the lobby!",
                allow_cancel=True,
                cancel_label="Back",
            )
            if action is None:
                event.set()
                return None
            proxy_dict = await read_proxy(session)
            if proxy_dict is None:
                event.set()
                return None
            session_data["proxy"] = {"conf": proxy_dict, "set": True}
        else:
            curr_proxy = _extract_proxy_url(session_data["proxy"].get("conf")) or ""
            action = await tui_select(
                "Configure Proxy",
                [
                    ("set", "Set a new proxy"),
                    ("test", "Test current proxy"),
                    ("remove", "Disable / remove current proxy"),
                ],
                subtitle=f"Current proxy: {curr_proxy}",
                info="Warning: The proxy does not apply to the requests sent to the lobby!",
                allow_cancel=True,
                cancel_label="Back",
            )
            if action is None:
                event.set()
                return None
            if action == "set":
                proxy_dict = await read_proxy(session)
                if proxy_dict is None:
                    event.set()
                    return None
                session_data["proxy"]["conf"] = proxy_dict
                session_data["proxy"]["set"] = True
            elif action == "test":
                ok = await test_proxy(session, session_data["proxy"].get("conf"))
                await tui_message(
                    "Proxy Test",
                    f"Proxy '{curr_proxy}' is working."
                    if ok
                    else f"Proxy '{curr_proxy}' test failed.",
                    level="success" if ok else "error",
                )
                event.set()
                return None
            elif action == "remove":
                session_data["proxy"]["set"] = False
                await tui_message(
                    "Proxy Removed",
                    "The proxy has been disabled and removed.",
                    level="success",
                )

        set_res = session.setSessionData(session_data)
        if inspect.isawaitable(set_res):
            await set_res
        event.set()
        return None
    except KeyboardInterrupt:
        event.set()
        return None

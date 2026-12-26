#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import sys

import httpx

import ikabot.config as config
from ikabot.helpers.decorators import configurator
from ikabot.helpers.tui import Field, tui_form, tui_message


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
        curr_conf = (
            session_data["proxy"].get("conf")
            if isinstance(session_data.get("proxy"), dict)
            else {}
        ) or {}
        curr_http = str(curr_conf.get("http") or "")
        curr_https = str(curr_conf.get("https") or "")
        curr_proxy = _extract_proxy_url(curr_conf) or ""

        if has_proxy:
            if curr_http and curr_https and curr_http != curr_https:
                status_line = f"Current proxy: HTTP={curr_http} | HTTPS={curr_https}"
            else:
                status_line = f"Current proxy: {curr_proxy}"
        else:
            status_line = "Current proxy: None"

        info_text = (
            f"{status_line}\n"
            "Warning: The proxy does not apply to requests sent to the lobby!\n"
            "Format: protocol://username:password@address:port "
            "(e.g. socks5://127.0.0.1:9050)"
        )

        action_choices = [
            ("set", "Set / Update proxy"),
            ("remove", "Remove proxy"),
        ]
        if has_proxy:
            action_choices.append(("test", "Test current proxy"))

        fields = [
            Field(
                "action",
                "Action",
                kind="select",
                default="set",
                choices=action_choices,
            ),
            Field(
                "http_proxy",
                "HTTP proxy",
                kind="text",
                default=curr_http if has_proxy else "",
                allow_empty=True,
                indent=2,
                visible_when=lambda v: v["action"] == "set",
                help_text="e.g. http://user:pass@1.2.3.4:8080 (defaults to HTTPS proxy if blank)",
            ),
            Field(
                "https_proxy",
                "HTTPS proxy",
                kind="text",
                default=curr_https if has_proxy else "",
                allow_empty=True,
                indent=2,
                visible_when=lambda v: v["action"] == "set",
                help_text="e.g. socks5://127.0.0.1:9050 (defaults to HTTP proxy if blank)",
            ),
        ]

        form_data = await tui_form(
            "Configure Proxy",
            fields,
            subtitle="Configure or remove the proxy used for game requests",
            info=info_text,
            submit_label="Apply",
        )
        if form_data is None:
            event.set()
            return None

        action = form_data["action"]
        if action == "set":
            http_val = str(form_data.get("http_proxy") or "").strip()
            https_val = str(form_data.get("https_proxy") or "").strip()
            if not http_val and not https_val:
                await tui_message(
                    "Configure Proxy",
                    "At least one proxy URL (HTTP or HTTPS) must be provided.",
                    level="error",
                )
                event.set()
                return None
            proxy_dict = {
                "http": http_val or https_val,
                "https": https_val or http_val,
            }
            if await test_proxy(session, proxy_dict) is False:
                shown_url = _extract_proxy_url(proxy_dict) or http_val
                await tui_message(
                    "Proxy Test Failed",
                    f"The proxy '{shown_url}' did not respond properly and was not saved.",
                    level="error",
                )
                event.set()
                return None
            session_data["proxy"] = {"conf": proxy_dict, "set": True}
            set_res = session.setSessionData(session_data)
            if inspect.isawaitable(set_res):
                await set_res
            await tui_message(
                "Proxy Configured",
                "The proxy works and will be used for all future requests sent by new ikabot tasks.",
                level="success",
            )
            event.set()
            return None

        if action == "test":
            ok = await test_proxy(session, curr_conf)
            await tui_message(
                "Proxy Test",
                f"Proxy '{curr_proxy}' is working."
                if ok
                else f"Proxy '{curr_proxy}' test failed.",
                level="success" if ok else "error",
            )
            event.set()
            return None

        if action == "remove":
            if not has_proxy:
                await tui_message(
                    "Configure Proxy",
                    "No proxy is currently configured.",
                    level="info",
                )
                event.set()
                return None
            session_data["proxy"]["set"] = False
            set_res = session.setSessionData(session_data)
            if inspect.isawaitable(set_res):
                await set_res
            await tui_message(
                "Proxy Removed",
                "The proxy has been disabled and removed.",
                level="success",
            )

        event.set()
        return None
    except KeyboardInterrupt:
        event.set()
        return None

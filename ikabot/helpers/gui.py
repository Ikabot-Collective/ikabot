#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import contextvars
import getpass
import inspect
import os

from ikabot import config
from ikabot.config import *

_active_banner_session = contextvars.ContextVar("_active_banner_session", default=None)
_default_active_session = None


def set_active_session(session):
    """Set the active session used by ``banner()`` when called without an explicit
    ``session`` argument. Pass ``None`` to clear and fall back to ``config`` globals.
    """
    global _default_active_session
    _active_banner_session.set(session)
    _default_active_session = session


def get_active_session():
    """Return the currently bound banner session, or ``None``."""
    sess = _active_banner_session.get()
    if sess is not None:
        return sess
    return _default_active_session


def format_session_banner_info(session):
    """Derive ``Server:..., World:..., Player:...`` directly from ``session``."""
    if session is None:
        return config.infoUser
    servidor = getattr(session, "servidor", None) or ""
    mundo = getattr(session, "mundo", None)
    word = getattr(session, "word", None) or (
        f"s{mundo}-{servidor}" if mundo not in (None, "") and servidor else ""
    )
    username = getattr(session, "username", None) or ""
    if not (servidor or word or username):
        return ""
    return "Server:{}, World:{}, Player:{}".format(servidor, word, username)


def format_session_proxy_msg(session):
    """Derive per-session proxy status line from ``session`` without using globals."""
    if session is None:
        return ""
    proxy = None
    cached_proxy = getattr(session, "_proxy_info", None)
    if isinstance(cached_proxy, dict):
        proxy = cached_proxy
    elif (
        hasattr(session, "getSessionData")
        and not inspect.iscoroutinefunction(getattr(session, "getSessionData", None))
    ):
        try:
            session_data = session.getSessionData()
            if inspect.isawaitable(session_data):
                if inspect.iscoroutine(session_data):
                    session_data.close()
                proxy = None
            elif isinstance(session_data, dict):
                proxy = session_data.get("proxy")
        except Exception:
            proxy = None
    if isinstance(proxy, dict) and proxy.get("set") is True:
        conf = proxy.get("conf") or {}
        curr_proxy = conf.get("https") or conf.get("http") or ""
        if curr_proxy:
            return "using proxy: {}\n".format(curr_proxy)
    return ""


def _strip_global_proxy_lines(update_msg):
    """Strip legacy global 'using proxy:' lines so Account A's proxy never leaks onto Account B."""
    if not update_msg:
        return ""
    kept = [
        line
        for line in str(update_msg).splitlines(keepends=True)
        if not line.lstrip().startswith("using proxy:")
    ]
    return "".join(kept)


def enter():
    """Wait for the user to press Enter"""
    try:
        if len(config.predetermined_input) > 0:
            return
    except Exception:
        pass
    try:
        if isWindows:
            input("\n[Enter]")  # TODO improve this
        else:
            getpass.getpass("\n[Enter]")
    except EOFError:
        pass


def clear():
    """Clears all text on the console"""
    if isWindows:
        os.system("cls")
    else:
        os.system("clear")


def banner(session=None):
    """Clears all text on the console and displays the Ikabot ASCII art banner.

    When ``session`` is provided (or an active session is bound via
    ``set_active_session``), the user header and proxy message are derived from
    that session rather than the process-global ``config.infoUser`` / proxy text
    in ``config.update_msg``.
    """
    clear()
    bner = f"""
    `7MMF'  `7MM                       `7MM\"""Yp,                 mm
      MM      MM                         MM    Yb                 MM
      MM      MM  ,MP'   ,6"Yb.          MM    dP    ,pW"Wq.    mmMMmm
      MM      MM ;Y     8)   MM          MM\"""bg.   6W'   `Wb     MM
      MM      MM;Mm      ,pm9MM          MM    `Y   8M     M8     MM
      MM      MM `Mb.   8M   MM          MM    ,9   YA.   ,A9     MM
    .JMML.  .JMML. YA.  `Moo9^Yo.      .JMMmmmd9     `Ybmd9'      `Mbmo
                                                            {IKABOT_VERSION_TAG}"""
    active = session if session is not None else get_active_session()
    if active is not None:
        info_user = format_session_banner_info(active)
        update_text = _strip_global_proxy_lines(config.update_msg) + format_session_proxy_msg(active)
    else:
        info_user = config.infoUser
        update_text = config.update_msg
    print("\n{}\n\n{}\n{}".format(bner, info_user, update_text))


def printChoiceList(list):
    """Prints the list with padded numbers next to each list entry.
    Parameters
    ----------
    list : list
        list to be printed
    """
    [
        print("{:>{pad}}) ".format(str(i + 1), pad=len(str(len(list)))) + str(item))
        for i, item in enumerate(list)
    ]


class bcolors:
    HEADER = "\033[95m"
    STONE = "\033[37m"
    BLUE = "\033[94m"
    GREEN = "\033[92m"
    WARNING = "\033[93m"
    RED = "\033[91m"
    BLACK = "\033[90m"
    ENDC = "\033[0m"
    BOLD = "\033[1m"
    UNDERLINE = "\033[4m"
    DARK_RED = "\033[31m"
    DARK_BLUE = "\033[34m"
    DARK_GREEN = "\033[32m"
    CYAN = "\033[36m"
    YELLOW = "\033[33m"

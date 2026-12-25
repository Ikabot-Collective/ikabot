#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import logging
import sys

from ikabot.config import *
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import enter, read


_LEVEL_CHOICES = {
    0: ("DEBUG", logging.DEBUG),
    1: ("INFO", logging.INFO),
    2: ("WARNING", logging.WARNING),
    3: ("ERROR", logging.ERROR),
}


def _get_executor_client(session):
    if session is None:
        return None
    if hasattr(session, "set_log_level") and hasattr(session, "get_logs"):
        return session
    client = getattr(session, "_executor_client", None)
    if (
        client is not None
        and hasattr(client, "set_log_level")
        and hasattr(client, "get_logs")
    ):
        return client
    return None


async def _get_current_log_level(client):
    """Return the active Executor log level if connected, else local root logger level."""
    if client is not None:
        for method_name, kwargs in (("ping", {}), ("get_logs", {"limit": 0})):
            fn = getattr(client, method_name, None)
            if fn is None:
                continue
            try:
                res = fn(**kwargs)
                if inspect.isawaitable(res):
                    res = await res
                if isinstance(res, dict) and res.get("log_level"):
                    return str(res["log_level"])
            except Exception:
                continue
    return logging.getLevelName(logging.getLogger().getEffectiveLevel())


@configurator
async def logs(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : Event
    stdin_fd: int
    predetermined_input : list
    """
    client = _get_executor_client(session)
    try:
        while True:
            banner()
            print("0) Back")
            print("1) Set log level")
            print("2) View logs")
            choice = read(min=0, max=2, digit=True)
            if choice == 0:
                event.set()
                return
            elif choice == 1:
                banner()
                current_level = await _get_current_log_level(client)
                print("The current log level is: " + current_level + "\n")
                print("0) DEBUG")
                print("1) INFO")
                print("2) WARN")
                print("3) ERROR")
                level_choice = read(min=0, max=3, digit=True)
                level_name, level_num = _LEVEL_CHOICES[level_choice]
                if client is not None:
                    res = client.set_log_level(level_name)
                    if inspect.isawaitable(res):
                        res = await res
                    applied = res.get("level", level_name)
                else:
                    logging.getLogger().setLevel(level_num)
                    applied = logging.getLevelName(
                        logging.getLogger().getEffectiveLevel()
                    )
                print(
                    "The log level for this session has been set to: "
                    + str(applied)
                    + "\n"
                )
                enter()
            else:
                await viewLogs(session)

    except KeyboardInterrupt:
        event.set()
        return


async def viewLogs(session=None):
    banner()
    client = _get_executor_client(session)
    if client is not None:
        res = client.get_logs(tail_bytes=10000, limit=200)
        if inspect.isawaitable(res):
            res = await res
        tail_text = res.get("tail") or ""
        records = res.get("records") or []
        log_file = res.get("log_file") or LOGS_DIRECTORY_FILE
        if tail_text:
            print(tail_text)
        elif records:
            for entry in records:
                print(entry.get("message") or entry.get("raw_message") or "")
        else:
            print("(No log entries available.)")
        print(
            bcolors.DARK_GREEN
            + f"Above are displayed the recent logs from the Executor. The log file can be found at {log_file}"
            + bcolors.ENDC
        )
        enter()
        return

    # Local fallback: display last 10kb of log from logfile
    try:
        with open(LOGS_DIRECTORY_FILE, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 10000))
            print(f.read().decode("utf-8", errors="replace"))
    except FileNotFoundError:
        print("(Log file does not exist yet.)")

    print(
        bcolors.DARK_GREEN
        + f"Above are displayed the last 10kb of the log file. The log file can be found at {LOGS_DIRECTORY_FILE}"
        + bcolors.ENDC
    )
    enter()

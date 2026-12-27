#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import logging

from ikabot.config import LOGS_DIRECTORY_FILE
from ikabot.helpers.botComm import (
    checkTelegramData,
    discordDataIsValidAsync,
    sendToBot,
    telegramDataIsValidAsync,
)
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import bcolors
from ikabot.helpers.tui import tui_message, tui_select, tui_view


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


async def _fetch_recent_logs(session=None):
    """Return ``(log_text, log_file, source_desc)`` from Executor RPC or local file."""
    client = _get_executor_client(session)
    if client is not None:
        res = client.get_logs(tail_bytes=10000, limit=200)
        if inspect.isawaitable(res):
            res = await res
        tail_text = res.get("tail") or ""
        records = res.get("records") or []
        log_file = res.get("log_file") or LOGS_DIRECTORY_FILE
        if tail_text:
            body = tail_text
        elif records:
            body = "\n".join(
                entry.get("message") or entry.get("raw_message") or ""
                for entry in records
            )
        else:
            body = "(No log entries available.)"
        return body, log_file, "Executor"

    try:
        with open(LOGS_DIRECTORY_FILE, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 10000))
            body = f.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        body = "(Log file does not exist yet.)"
    return body, LOGS_DIRECTORY_FILE, "local log file"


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
            current_level = await _get_current_log_level(client)
            choice = await tui_select(
                "Logs",
                [
                    ("level", "Set Executor log level"),
                    ("view", "View recent logs"),
                    ("send", "Send recent logs to bot"),
                ],
                subtitle=f"Current log level: {current_level}",
                allow_cancel=True,
                cancel_label="Back",
            )
            if choice is None:
                event.set()
                return None

            if choice == "level":
                level_choice = await tui_select(
                    "Set Log Level",
                    [
                        (0, "DEBUG"),
                        (1, "INFO"),
                        (2, "WARNING"),
                        (3, "ERROR"),
                    ],
                    subtitle=f"The current log level is: {current_level}",
                    allow_cancel=True,
                    cancel_label="Back",
                )
                if level_choice is None:
                    continue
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
                await tui_message(
                    "Log Level Updated",
                    f"The log level for this session has been set to: {applied}",
                    level="success",
                )
            elif choice == "view":
                await viewLogs(session)
            elif choice == "send":
                if not (
                    await telegramDataIsValidAsync(session)
                    or await discordDataIsValidAsync(session)
                ):
                    if not await checkTelegramData(session):
                        continue
                body, log_file, _src = await _fetch_recent_logs(session)
                snippet = body[-3500:] if len(body) > 3500 else body
                await sendToBot(session, f"Recent Ikabot logs ({log_file}):\n{snippet}")
                await tui_message(
                    "Logs Sent",
                    f"Recent logs from {log_file} were sent to your configured bot.",
                    level="success",
                )

    except KeyboardInterrupt:
        event.set()
        return None


async def viewLogs(session=None):
    body, log_file, source_desc = await _fetch_recent_logs(session)
    content = (
        f"{body}\n\n"
        f"{bcolors.DARK_GREEN}Showing recent logs from {source_desc}. "
        f"Log file: {log_file}{bcolors.ENDC}"
    )
    await tui_view("Recent Logs", content, subtitle=f"Log file: {log_file}")

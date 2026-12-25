#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect

from ikabot.helpers.botComm import discordDataIsValid, sendToBot
from ikabot.helpers.decorators import configurator
from ikabot.helpers.tui import tui_input, tui_message


async def _discord_is_valid_async(session):
    if inspect.iscoroutinefunction(getattr(session, "getSessionData", None)):
        session_data = await session.getSessionData()
        try:
            return len(session_data["shared"]["discord"]["webhookUrl"]) > 0
        except (KeyError, TypeError):
            return False
    return discordDataIsValid(session)


@configurator
async def testDiscordBot(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : Event
    stdin_fd: int
    predetermined_input : list
    """
    try:
        if not await _discord_is_valid_async(session):
            await tui_message(
                "Discord Not Configured",
                "No Discord webhook configured. Please set it up first.",
                level="warning",
            )
            event.set()
            return None
        user_input = await tui_input(
            "Test Discord Bot",
            "Message to send",
            default="Hello from Ikabot!",
        )
        if user_input is None:
            event.set()
            return None
        msg = "Test message: {}".format(user_input)
        await sendToBot(session, msg)
        await tui_message(
            "Discord Test Sent",
            f"Sent test message:\n\n{msg}",
            level="success",
        )
        event.set()
        return None
    except KeyboardInterrupt:
        event.set()
        return None

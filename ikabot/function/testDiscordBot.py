#! /usr/bin/env python3
# -*- coding: utf-8 -*-
import inspect
import sys

from ikabot.helpers.botComm import discordDataIsValid, sendToBot
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import enter, read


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
            print("No Discord webhook configured. Please set it up first.")
            enter()
            event.set()
            return
        user_input = read(msg="Enter the message you wish to see: ")
        msg = "Test message: {}".format(user_input)
        await sendToBot(session, msg)
        enter()
        event.set()
    except KeyboardInterrupt:
        event.set()

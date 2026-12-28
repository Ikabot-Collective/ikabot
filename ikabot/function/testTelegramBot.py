#! /usr/bin/env python3
# -*- coding: utf-8 -*-

from ikabot.helpers.botComm import checkTelegramData, sendToBot
from ikabot.helpers.decorators import configurator
from ikabot.helpers.tui import tui_input, tui_message


@configurator
async def testTelegramBot(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : Event
    stdin_fd: int
    predetermined_input : list
    """
    if not await checkTelegramData(session):
        event.set()
        return None
    user_input = await tui_input(
        "Test Telegram Bot",
        "Message to send",
        default="Hello from Ikabot!",
    )
    if user_input is None:
        event.set()
        return None
    msg = "Test message: {}".format(user_input)
    await sendToBot(session, msg)
    await tui_message(
        "Telegram Test Sent",
        f"Sent test message:\n\n{msg}",
        level="success",
    )
    event.set()
    return None

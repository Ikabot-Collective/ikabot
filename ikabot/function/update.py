#! /usr/bin/env python3
# -*- coding: utf-8 -*-

from ikabot.helpers.decorators import configurator
from ikabot.helpers.tui import tui_message


@configurator
async def update(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : Event
    stdin_fd: int
    predetermined_input : list
    """
    await tui_message(
        "Update Ikabot",
        "To update Ikabot, run the following command in your terminal:\n\n"
        "  python3 -m pip install --user --upgrade ikabot",
        level="info",
    )
    event.set()
    return None

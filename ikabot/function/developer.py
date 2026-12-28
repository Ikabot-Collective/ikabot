#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import inspect
import os

import ikabot
from ikabot.helpers.decorators import configurator
from ikabot.helpers.dns import getAddress
from ikabot.helpers.tui import tui_view


@configurator
async def developer(session, event, stdin_fd, *args):
    try:
        ikabot_dir = os.path.dirname(ikabot.__file__)
    except Exception as e:
        ikabot_dir = f"Error locating package: {e}"

    try:
        api_address = await asyncio.to_thread(getAddress)
    except Exception as e:
        api_address = f"Could not resolve: {e}"

    session_data = session.getSessionData()
    if inspect.isawaitable(session_data):
        session_data = await session_data
    cookies = (session_data or {}).get("cookies", {})

    lines = [
        f"Ikabot Install Directory: {ikabot_dir}",
        f"Ikabot API address:       {api_address}",
        f"CUSTOM_API_ADDRESS:       {os.getenv('CUSTOM_API_ADDRESS')}",
        "",
        f"Game host:                {getattr(session, 'host', 'Not available')}",
        f"Game URL base:            {getattr(session, 'urlBase', 'Not available')}",
        "",
        "Cookies:",
        f"  ikariam:                {cookies.get('ikariam', 'Not set')}",
        f"  gf-token-production:    {cookies.get('gf-token-production', 'Not set')}",
    ]
    await tui_view("Developer Data", "\n".join(lines))
    return None

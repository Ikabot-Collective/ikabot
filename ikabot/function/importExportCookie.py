#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import json
import sys
import time
from datetime import datetime

from ikabot.config import isWindows
from ikabot.helpers.botComm import sendToBot, telegramDataIsValid, updateTelegramData
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import bcolors
from ikabot.helpers.tui import (
    Field,
    tui_confirm,
    tui_form,
    tui_message,
    tui_view,
)


def wait_for_key_or_timeout(key, timeout_seconds):
    """Wait for a specific key or timeout, whichever comes first.

    Parameters
    ----------
    key : str
        The key to wait for
    timeout_seconds : int
        Maximum seconds to wait before returning

    Returns
    -------
    bool
        True if the key was pressed, False if timeout occurred
    """
    if isWindows:
        import msvcrt

        start_time = time.time()
        while (time.time() - start_time) < timeout_seconds:
            if msvcrt.kbhit():
                pressed = msvcrt.getch().decode("utf-8", errors="ignore")
                if pressed == key:
                    return True
            time.sleep(0.1)
        return False
    else:
        import select
        import termios
        import tty

        old_settings = termios.tcgetattr(sys.stdin)
        try:
            tty.setcbreak(sys.stdin.fileno())
            start_time = time.time()
            while (time.time() - start_time) < timeout_seconds:
                rlist, _, _ = select.select([sys.stdin], [], [], 0.1)
                if rlist:
                    pressed = sys.stdin.read(1)
                    if pressed == key:
                        return True
            return False
        finally:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)


@configurator
async def importExportCookie(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : Event
    stdin_fd: int
    predetermined_input : list
    """
    try:
        info_text = (
            f"{bcolors.WARNING}WARNING: INSERTING AN INVALID COOKIE WILL LOG YOU OUT "
            f"OF YOUR OTHER SESSIONS.{bcolors.ENDC}\n"
            "Synchronize two ikabot instances or play in browser without logging ikabot out."
        )
        form_data = await tui_form(
            "Import / Export Cookie",
            [
                Field(
                    "action",
                    "Action",
                    kind="select",
                    default="import",
                    choices=[
                        ("import", "Import 'ikariam' cookie"),
                        ("export", "Export 'ikariam' cookie"),
                    ],
                ),
                Field(
                    "cookie",
                    "ikariam cookie",
                    kind="text",
                    default="",
                    required=True,
                    indent=2,
                    visible_when=lambda v: v["action"] == "import",
                    validator=lambda v: None
                    if str(v).strip()
                    else "Cookie value cannot be empty.",
                    help_text="Paste your 'ikariam' cookie value (with or without 'ikariam=' prefix)",
                ),
            ],
            subtitle="Import an existing session cookie or export the active cookie.",
            info=info_text,
            submit_label="Continue",
        )
        if form_data is None:
            event.set()
            return None

        action = form_data["action"]
        if action == "import":
            await importCookie(session, cookie=form_data.get("cookie"))
        elif action == "export":
            await exportCookie(session)

        event.set()
        return None
    except KeyboardInterrupt:
        event.set()
        return None


async def _extract_ikariam_cookie(session):
    """Read the current 'ikariam' cookie safely via session.getSessionData()."""
    session_data = session.getSessionData()
    if inspect.isawaitable(session_data):
        session_data = await session_data
    cookies = (session_data or {}).get("cookies") or {}
    return cookies.get("ikariam")


async def importCookie(session, cookie=None):
    if cookie is None:
        info_text = (
            f"{bcolors.WARNING}WARNING: INSERTING AN INVALID COOKIE WILL LOG YOU OUT "
            f"OF YOUR OTHER SESSIONS.{bcolors.ENDC}\n\n"
            "Export the cookie from another ikabot instance or browser, then paste your "
            "'ikariam' cookie value below."
        )
        res = await tui_form(
            "Import Cookie",
            [
                Field(
                    "cookie",
                    "ikariam cookie",
                    kind="text",
                    default="",
                    required=True,
                    validator=lambda v: None
                    if str(v).strip()
                    else "Cookie value cannot be empty.",
                )
            ],
            info=info_text,
            submit_label="Import",
        )
        if res is None:
            return
        raw = res.get("cookie")
    else:
        raw = cookie
    if raw is None:
        return
    newcookie = str(raw).strip()
    if newcookie.startswith("ikariam="):
        newcookie = newcookie[len("ikariam="):].strip()
    elif "ikariam=" in newcookie:
        newcookie = newcookie.replace("ikariam=", "").strip()

    if not newcookie:
        await tui_message(
            "Cookie Import Failed",
            "The cookie you provided is empty.",
            level="error",
        )
        return

    result = session.import_ikariam_cookie(newcookie)
    if inspect.isawaitable(result):
        result = await result
    if result.get("ok"):
        await tui_message(
            "Cookie Imported",
            "Success! This ikabot session will now use the cookie you provided.",
            level="success",
        )
        get_res = session.get()
        if inspect.isawaitable(get_res):
            await get_res
        return

    default_msg = (
        "The cookie you provided is not valid. This session keeps using the previous cookie."
        if result.get("previous_alive")
        else "The cookie you provided is not valid and the previous session is no longer valid either."
    )
    await tui_message(
        "Cookie Import Failed",
        result.get("message") or default_msg,
        level="error",
    )


async def exportCookie(session):
    get_res = session.get()  # get valid cookie in case user has logged the bot out before running this feature
    if inspect.isawaitable(get_res):
        await get_res
    ikariam = await _extract_ikariam_cookie(session)
    if not ikariam:
        await tui_message(
            "Export Cookie Failed",
            "Could not read the 'ikariam' cookie from session data.",
            level="error",
        )
        return

    cookie = json.dumps({"ikariam": ikariam})
    cookies_js = (
        'cookies={};i=0;for(let cookie in cookies)'
        '{{document.cookie=Object.keys(cookies)[i]+"="+cookies[cookie];i++}}'
    ).format(cookie)
    export_text = (
        "Use this cookie to synchronise two ikabot instances on 2 different machines,\n"
        "or to play in the browser without logging ikabot out.\n\n"
        f"ikariam={ikariam}\n\n"
        "To prevent ikabot from logging you out while playing Ikariam:\n"
        f"  1. Open: https://{session.host}/robots.txt\n"
        "  2. Open browser DevTools Console (CTRL + SHIFT + J)\n"
        "  3. Paste the JavaScript snippet below and press Enter:\n\n"
        f"{cookies_js}\n\n"
        f"  4. Open: https://{session.host}"
    )
    await tui_view("Export Cookie", export_text)

    send_tg = await tui_confirm(
        "Send Cookie to Telegram",
        "Would you like to send this cookie snippet to your Telegram bot?",
        default=False,
        yes_label="Send to Telegram",
        no_label="Done",
    )
    if send_tg:
        await sendCookieToTelegram(session, cookies_js)


async def sendCookieToTelegram(session, cookies_js):
    """Send the cookie JavaScript code to Telegram.

    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    cookies_js : str
        The JavaScript code to send
    """
    if inspect.iscoroutinefunction(getattr(session, "getSessionData", None)):
        sdata = await session.getSessionData()
        try:
            tg_valid = (
                len(sdata["shared"]["telegram"]["botToken"]) > 0
                and len(sdata["shared"]["telegram"]["chatId"]) > 0
            )
        except (KeyError, TypeError):
            tg_valid = False
    else:
        tg_valid = telegramDataIsValid(session)

    if not tg_valid:
        result = await updateTelegramData(session)
        if not result:
            await tui_message(
                "Telegram Not Configured",
                "Telegram setup was not completed. Cannot export cookie.",
                level="warning",
            )
            return

    now = datetime.now()
    date_time_str = now.strftime("%H:%M %d %b %Y")

    msg = "Server:{}, World:{}, Player:{}, {}\n\n{}".format(
        session.servidor,
        session.word,
        session.username,
        date_time_str,
        cookies_js,
    )

    await sendToBot(session, msg, Token=True)

    await tui_message(
        "Cookie Sent to Telegram",
        "Sent successfully!\n\n"
        "The cookie has been sent to your Telegram bot.\n"
        "Paste it into the browser console while on the Ikariam website.",
        level="success",
    )

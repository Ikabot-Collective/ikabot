#! /usr/bin/env python3
# -*- coding: utf-8 -*-

from ikabot.helpers.logging import getLogger
logger = getLogger(__name__)
import asyncio
import inspect
import json
import os
import random
import re
import sys
import time

import httpx

import ikabot.config as config
from ikabot.config import *
from ikabot.executor.context import get_current_task_id
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import read


async def _get_session_data_async(session):
    res = session.getSessionData()
    if inspect.isawaitable(res):
        return await res
    return res


async def _set_session_data_async(session, data, shared=False):
    res = session.setSessionData(data, shared=shared)
    if inspect.isawaitable(res):
        await res


def _get_session_proxies(sessionData):
    """Extract proxy dict from sessionData, or None."""
    if not isinstance(sessionData, dict):
        return None
    proxy_data = sessionData.get("proxy")
    if (
        isinstance(proxy_data, dict)
        and proxy_data.get("set") is True
        and isinstance(proxy_data.get("conf"), dict)
    ):
        return dict(proxy_data["conf"])
    return None


def _get_session_data_sync_safe(session):
    """Read session data synchronously without leaking unawaited coroutines."""
    getter = getattr(session, "getSessionData", None)
    if getter is None:
        return {}
    if inspect.iscoroutinefunction(getter):
        in_running_loop = False
        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            pass
        if not in_running_loop and getattr(session, "_executor_client", None) is None:
            try:
                return asyncio.run(getter())
            except Exception:
                pass
        from ikabot.helpers.sessionStorage import get_session_data

        try:
            return get_session_data(session)
        except Exception:
            return {}
    res = getter()
    if inspect.isawaitable(res):
        if inspect.iscoroutine(res):
            res.close()
        from ikabot.helpers.sessionStorage import get_session_data

        try:
            return get_session_data(session)
        except Exception:
            return {}
    return res


def _get_session_proxy_url(sessionData):
    """Extract a single httpx proxy URL from sessionData, or None."""
    proxies = _get_session_proxies(sessionData)
    if not proxies:
        return None
    url = (proxies.get("https") or proxies.get("http") or "").strip() or None
    if url and "://" not in url:
        url = "http://" + url
    return url


async def sendToDiscord(session, msg):
    """Send a message to a Discord webhook if one is configured.
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    msg : str
    """
    sessionData = await _get_session_data_async(session)
    try:
        webhook_url = sessionData["shared"]["discord"]["webhookUrl"]
    except (KeyError, TypeError):
        return
    if not webhook_url:
        return
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            await client.post(webhook_url, json={"content": msg})
    except Exception:
        pass


def discordDataIsValid(session):
    """Return True if a Discord webhook URL is stored in session data.
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    """
    sessionData = _get_session_data_sync_safe(session)
    try:
        return len(sessionData["shared"]["discord"]["webhookUrl"]) > 0
    except (KeyError, TypeError):
        return False


async def discordDataIsValidAsync(session):
    """Async counterpart to ``discordDataIsValid`` supporting ``AsyncProxySession``."""
    sessionData = await _get_session_data_async(session)
    try:
        return len(sessionData["shared"]["discord"]["webhookUrl"]) > 0
    except (KeyError, TypeError):
        return False


async def updateDiscordData(session, event=None, stdin_fd=None, predetermined_input=None):
    """Ask the user for a Discord webhook URL and save it to session data.
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : multiprocessing.Event
    stdin_fd : int
    predetermined_input : list
    """
    if predetermined_input is None:
        predetermined_input = []
    if event is not None and stdin_fd is not None:
        sys.stdin = os.fdopen(stdin_fd, closefd=False)
    config.predetermined_input = predetermined_input

    from ikabot.helpers.tui.prompts import is_interactive_tty

    if is_interactive_tty():
        from ikabot.helpers.tui.components import tui_input, tui_message

        info_text = (
            "To create a Discord webhook:\n"
            "1. Open your Discord server settings > Integrations > Webhooks\n"
            "2. Click 'New Webhook', choose a channel, and copy the webhook URL"
        )
        raw_url = await tui_input(
            "Configure Discord Webhook",
            "Webhook URL",
            info=info_text,
            allow_empty=True,
        )
        webhook_url = (str(raw_url).strip() if raw_url is not None else "")
        if not webhook_url:
            if event is not None:
                event.set()
            return False
        discord_data = {"discord": {"webhookUrl": webhook_url}}
        await _set_session_data_async(session, discord_data, shared=True)
        try:
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                await client.post(
                    webhook_url,
                    json={"content": "Discord notifications successfully configured for ikabot."},
                )
            await tui_message(
                "Discord Configured",
                "A test message was sent to your Discord channel.",
                level="success",
            )
        except Exception:
            await tui_message(
                "Discord Webhook Saved",
                "Webhook URL saved, but the test message could not be sent. Please verify the URL.",
                level="warning",
            )
        if event is not None:
            event.set()
        return True

    banner()
    print("To create a Discord webhook:")
    print("1. Open your Discord server settings > Integrations > Webhooks")
    print("2. Click 'New Webhook', choose a channel, and copy the webhook URL\n")
    webhook_url = (read(msg="Webhook URL: ") or "").strip()
    if not webhook_url:
        if event is not None:
            event.set()
        return False
    discord_data = {"discord": {"webhookUrl": webhook_url}}
    await _set_session_data_async(session, discord_data, shared=True)
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            await client.post(
                webhook_url,
                json={"content": "Discord notifications successfully configured for ikabot."},
            )
        print("\nA test message was sent to your Discord channel.")
    except Exception:
        print("\nWebhook URL saved, but the test message could not be sent. Please verify the URL.")
    enter()
    if event is not None:
        event.set()
    return True


updateDiscordData._tui_native = True


async def sendToBotDebug(session, msg, debugON):
    """This function will send the ``msg`` argument passed to it as a message to the user on Telegram, only if ``debugON`` is ``True``
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    msg : str
        a string representing the message to send to the user on Telegram
    debugON : bool
        a boolean indicating whether or not to send the message.
    """
    if debugON:
        await sendToBot(session, msg)


async def sendToBot(session, msg, Token=False, Photo=None):
    """This function will send the ``msg`` argument passed to it as a message to the user on Telegram
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object
    msg : str
        a string representing the message to send to the user on Telegram
    Token : bool
        a boolean indicating whether or not to attach the task id, the user's server, world and Ikariam username to the message
    Photo : bytes
        a bytes object representing a picture to be sent.
    """

    logger.warning(f"MESSAGE TO TG BOT: {msg}", exc_info=True)

    await sendToDiscord(session, msg)

    if await checkTelegramData(session) is False:
        logger.error("Tried to message TG bot without correct tg data!", exc_info=True)
        return
    if Token is False:
        # Derive account identity from session rather than global config.infoUser.
        infoUser = "Server:{}, World:{}, Player:{}".format(
            session.servidor, session.word, session.username
        )
        msg = "task_id:{}\n{}\n{}".format(get_current_task_id(), infoUser, msg)

    sessionData = await _get_session_data_async(session)
    telegram_data = sessionData["shared"]["telegram"]
    if Photo is None:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            return await client.get(
                "https://api.telegram.org/bot{}/sendMessage".format(
                    telegram_data["botToken"]
                ),
                params={"chat_id": telegram_data["chatId"], "text": msg},
            )
    else:
        # Standalone httpx.AsyncClient with explicit headers/proxy so we never
        # touch or mutate the shared game HTTP client.
        proxy_url = _get_session_proxy_url(sessionData)
        client_kwargs = {"timeout": 60.0, "follow_redirects": True}
        if proxy_url:
            client_kwargs["proxy"] = proxy_url
        async with httpx.AsyncClient(**client_kwargs) as client:
            return await client.post(
                "https://api.telegram.org/bot{}/sendDocument".format(
                    telegram_data["botToken"]
                ),
                files={"document": ("captcha.png", Photo)},
                data={"chat_id": telegram_data["chatId"], "caption": msg},
                headers={"Connection": "close"},
            )


def telegramDataIsValid(session):
    """This function checks whether or not there is any Telegram data stored in the .ikabot file
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    valid : bool
        a boolean indicating whether or not there is any Telegram data stored in the .ikabot file
    """
    sessionData = _get_session_data_sync_safe(session)
    try:
        return (
            len(sessionData["shared"]["telegram"]["botToken"]) > 0
            and len(sessionData["shared"]["telegram"]["chatId"]) > 0
        )
    except (KeyError, TypeError):
        return False


async def telegramDataIsValidAsync(session):
    """Async counterpart to ``telegramDataIsValid`` supporting ``AsyncProxySession``."""
    sessionData = await _get_session_data_async(session)
    try:
        return (
            len(sessionData["shared"]["telegram"]["botToken"]) > 0
            and len(sessionData["shared"]["telegram"]["chatId"]) > 0
        )
    except (KeyError, TypeError):
        return False


_telegram_data_is_valid_async = telegramDataIsValidAsync


async def getUserResponse(session, fullResponse=False):
    """This function will retrieve a list of messages the user sent to the bot on Telegram.
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
        Session object

    Returns
    -------
    updates : list[str]
        a list containing all the messages the user sent to the bot on Telegram
    """
    if await checkTelegramData(session) is False:
        return []

    sessionData = await _get_session_data_async(session)
    telegram_data = sessionData["shared"]["telegram"]

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            resp = await client.get(
                "https://api.telegram.org/bot{}/getUpdates".format(
                    telegram_data["botToken"]
                )
            )
        updates = json.loads(resp.text, strict=False)
        if updates["ok"] is False:
            return []
        updates = updates["result"]
        # only return messages from the chatId of our user
        if fullResponse:
            return [
                update["message"]
                for update in updates
                if "message" in update
                and update["message"]["chat"]["id"] == int(telegram_data["chatId"])
            ]
        else:
            return [
                update["message"]["text"]
                for update in updates
                if "message" in update
                and update["message"]["chat"]["id"] == int(telegram_data["chatId"])
            ]
    except KeyError:
        return []
    except httpx.HTTPError as e:
        error = str(e).replace(telegram_data["botToken"], "<botToken>")
        logger.warning(
            "Could not reach api.telegram.org to read Telegram replies "
            "(network issue, firewall/antivirus or Telegram blocked?): {}".format(error)
        )
        return []


async def checkTelegramData(session):
    """Returns ``True`` if valid Telegram data is stored, otherwise prompts the user
    when running interactively (``session.padre`` is True).
    """
    if await _telegram_data_is_valid_async(session):
        return True
    else:
        if not getattr(session, "padre", False):  # stop asking people if process is detached
            return False

        from ikabot.helpers.tui.prompts import is_interactive_tty

        if is_interactive_tty():
            from ikabot.helpers.tui.components import tui_confirm

            want = await tui_confirm(
                "Telegram Credentials Required",
                "You must provide valid credentials to communicate by Telegram.\n"
                "You require the token of the bot you are going to use.\n\n"
                "Will you provide the credentials now?",
                default=False,
                info="Guide: https://github.com/Ikabot-Collective/ikabot",
            )
            if not want:
                return False
            return await updateTelegramData(session)

        banner()
        print("You must provide valid credentials to communicate by telegram.")
        print("You require the token of the bot you are going to use.")
        print(
            "For more information about how to obtain them read the readme at https://github.com/Ikabot-Collective/ikabot"
        )
        rta = read(
            msg="Will you provide the credentials now? [y/N]",
            values=["y", "Y", "n", "N", ""],
        )
        if not rta or rta.lower() != "y":
            return False
        else:
            return await updateTelegramData(session)


async def updateTelegramData(session, event=None, stdin_fd=None, predetermined_input=None):
    """Ask the user to input the Telegram bot token, verify ownership with a 4-digit code,
    and save the botToken and chatId to shared session data.
    """
    if predetermined_input is None:
        predetermined_input = []
    if event is not None and stdin_fd is not None:
        sys.stdin = os.fdopen(stdin_fd, closefd=False)  # give process access to terminal
    config.predetermined_input = predetermined_input

    from ikabot.helpers.tui.prompts import is_interactive_tty

    if is_interactive_tty():
        from ikabot.helpers.tui.components import tui_confirm, tui_input, tui_message

        info_text = (
            "To create your own Telegram bot:\n"
            "https://core.telegram.org/bots#3-how-do-i-create-a-bot\n\n"
            "1. Talk to @BotFather in Telegram, send /newbot and choose the bot's name.\n"
            "2. Obtain your new bot's token.\n"
            "3. Remember to keep the token secret!"
        )
        raw_token = await tui_input(
            "Configure Telegram Bot",
            "Bot's token",
            info=info_text,
            allow_empty=True,
        )
        if raw_token is None:
            if event is not None:
                event.set()
            return False
        botToken = str(raw_token).replace(" ", "").strip()
        if not botToken:
            await tui_message(
                "Invalid Telegram Bot",
                "Invalid Telegram bot, try again.",
                level="error",
            )
            if event is not None:
                event.set()
            return False

        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            try:
                updates = (
                    await client.get(
                        "https://api.telegram.org/bot{}/getUpdates".format(botToken)
                    )
                ).json()
                me = (
                    await client.get("https://api.telegram.org/bot{}/getMe".format(botToken))
                ).json()
            except Exception as exc:
                err_msg = str(exc).replace(botToken, "<botToken>")
                await tui_message(
                    "Telegram API Error",
                    f"Could not validate Telegram bot token: {err_msg}",
                    level="error",
                )
                if event is not None:
                    event.set()
                return False

            if "ok" not in updates or updates["ok"] is False or not me.get("ok", True):
                await tui_message(
                    "Invalid Telegram Bot",
                    "Invalid Telegram bot, try again.",
                    level="error",
                )
                if event is not None:
                    event.set()
                return False

            rand = str(random.randint(0, 9999)).zfill(4)
            bot_username = (me.get("result") or {}).get("username", "")
            user_id = None
            first_prompt = True

            while user_id is None:
                if first_prompt:
                    first_prompt = False
                    prompt_title = "Verify Telegram Bot"
                    prompt_msg = (
                        f"{bcolors.GREEN}SUCCESS!{bcolors.ENDC} Telegram token is good!\n\n"
                        f"4. Send your bot the command {bcolors.BLUE}/ikabot {rand}{bcolors.ENDC} on Telegram.\n"
                        f"Your bot's username is @{bot_username}\n\n"
                        "Select 'Check Now' after sending the command."
                    )
                    yes_lbl = "Check Now"
                else:
                    prompt_title = "Waiting for Telegram Command"
                    prompt_msg = (
                        f"Did not find command {bcolors.BLUE}/ikabot {rand}{bcolors.ENDC} "
                        f"from @{bot_username} yet.\n\n"
                        "Send the command on Telegram and select 'Check Again'."
                    )
                    yes_lbl = "Check Again"

                proceed = await tui_confirm(
                    prompt_title,
                    prompt_msg,
                    default=True,
                    yes_label=yes_lbl,
                    no_label="Cancel",
                )
                if not proceed:
                    await tui_message(
                        "Telegram Verification Failed",
                        f"Did not verify command /ikabot {rand}.",
                        level="warning",
                    )
                    if event is not None:
                        event.set()
                    return False

                try:
                    updates = (
                        await client.get(
                            "https://api.telegram.org/bot{}/getUpdates".format(botToken)
                        )
                    ).json()
                except Exception as exc:
                    err_msg = str(exc).replace(botToken, "<botToken>")
                    await tui_message(
                        "Telegram API Error",
                        f"Could not fetch updates from Telegram: {err_msg}",
                        level="error",
                    )
                    if event is not None:
                        event.set()
                    return False

                for update in updates.get("result") or []:
                    if "message" in update and "text" in update["message"]:
                        if update["message"]["text"].strip() == f"/ikabot {rand}":
                            user_id = update["message"]["chat"]["id"]
                            break

        telegram_data = {
            "telegram": {
                "botToken": botToken,
                "chatId": str(user_id),
            }
        }
        await _set_session_data_async(session, telegram_data, shared=True)
        await sendToBot(
            session, "You have successfully set up Telegram with ikabot.", Token=True
        )
        await tui_message(
            "Telegram Configured",
            "A message was sent to you on Telegram informing you about the successful setup of the Telegram bot.\n\n"
            "If you did not receive any message on Telegram then something has gone wrong and you will need to set up the Telegram data again!",
            level="success",
        )
        if event is not None:
            event.set()
        return True

    banner()
    print(
        "To create your own Telegram bot, read this: https://core.telegram.org/bots#3-how-do-i-create-a-bot"
    )
    print("1. Just talk to @botfather in Telegram, send /newbot and then choose the bot's name.")
    print("2. Obtain your new bot's token")
    print("3. Remember to keep the token secret!\n")
    botToken = (read(msg="Bot's token: ") or "").replace(" ", "").strip()
    if not botToken:
        print("Invalid Telegram bot, try again.")
        enter()
        if event is not None:
            event.set()
        return False

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        updates = (
            await client.get(
                "https://api.telegram.org/bot{}/getUpdates".format(botToken)
            )
        ).json()
        me = (
            await client.get("https://api.telegram.org/bot{}/getMe".format(botToken))
        ).json()
        if "ok" not in updates or updates["ok"] is False:
            print("Invalid Telegram bot, try again.")
            enter()
            if event is not None:
                event.set()
            return False

        rand = str(random.randint(0, 9999)).zfill(4)
        print(f"\n{bcolors.GREEN}SUCCESS!{bcolors.ENDC} Telegram token is good!")
        print(
            f"\n4. Now send your bot the command {bcolors.BLUE}/ikabot {rand}{bcolors.ENDC} on Telegram.\nYour bot's username is @{me['result']['username']}"
        )

        start = time.time()
        user_id = None
        try:
            while True:
                print(
                    f"Waiting to receive the command on Telegram... Press CTRL + C to abort.\tdt:{round(time.time()-start)}s",
                    end="\r",
                )
                updates = (
                    await client.get(
                        "https://api.telegram.org/bot{}/getUpdates".format(botToken)
                    )
                ).json()

                for update in updates["result"]:
                    if "message" in update:
                        if "text" in update["message"]:
                            if update["message"]["text"].strip() == f"/ikabot {rand}":
                                user_id = update["message"]["chat"]["id"]
                                break
                await asyncio.sleep(2)
                print(" " * 100, end="\r")
                if user_id:
                    break
        except (KeyboardInterrupt, asyncio.CancelledError):
            print(
                f"{bcolors.RED}FAILURE!{bcolors.ENDC} Did not find command {bcolors.BLUE}/ikabot {rand}{bcolors.ENDC} among received messages!\n\n{str(updates)}"
            )
            enter()
            if event is not None:
                event.set()
            return False

    telegram_data = {}
    telegram_data["telegram"] = {}
    telegram_data["telegram"]["botToken"] = botToken
    telegram_data["telegram"]["chatId"] = str(user_id)
    await _set_session_data_async(session, telegram_data, shared=True)

    await sendToBot(session, "You have successfully set up Telegram with ikabot.", Token=True)

    print(
        "\nA message was sent to you on Telegram informing you about the successful setup of the Telegram bot."
    )
    print(
        "If you did not receive any message on Telegram then something has gone wrong and you will need to set up the Telegram data again!"
    )
    enter()

    if event is not None:
        event.set()  # give main process control before exiting
    return True


updateTelegramData._tui_native = True

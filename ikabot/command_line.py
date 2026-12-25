#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import datetime
import inspect
import multiprocessing
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv()

from ikabot import config
from ikabot.config import *
from ikabot.client import AsyncExecutorClient, ExecutorClient
from ikabot.executor.daemon import ensure_executor_running
from ikabot.executor.protocol import session_account_key
from ikabot.function.activateMiracle import activateMiracle
from ikabot.function.activateShrine import activateShrine
from ikabot.function.alertAttacks import alertAttacks
from ikabot.function.alertLowWine import alertLowWine
from ikabot.function.attackBarbarians import attackBarbarians
from ikabot.function.autoBarbarians import autoBarbarians
from ikabot.function.autoPirate import autoPirate
from ikabot.function.buyResources import buyResources
from ikabot.function.checkForUpdate import checkForUpdate
from ikabot.function.consolidateResources import consolidateResources
from ikabot.function.constructionList import constructionList
from ikabot.function.decaptchaConf import decaptchaConf
from ikabot.function.developer import developer
from ikabot.function.distributeResources import distributeResources
from ikabot.function.donate import donate
from ikabot.function.donationBot import donationBot
from ikabot.function.dumpWorld import dumpWorld
from ikabot.function.getStatus import getStatus
from ikabot.function.importExportCookie import importExportCookie
from ikabot.function.killTasks import killTasks
from ikabot.function.loadCustomModule import loadCustomModule
from ikabot.function.loginDaily import loginDaily
from ikabot.function.logs import logs
from ikabot.function.modifyProduction import (
    modifyAcademyWorkers,
    modifyProduction,
    modifyTempleWorkers,
)
from ikabot.function.proxyConf import proxyConf, show_proxy
from ikabot.function.reorganizeCityBuildings import reorganizeCityBuildings
from ikabot.function.research import research
from ikabot.function.searchForIslandSpaces import searchForIslandSpaces
from ikabot.function.sellResources import sellResources
from ikabot.function.sendResources import sendResources
from ikabot.function.shipMovements import shipMovements
from ikabot.function.stationArmy import stationArmy
from ikabot.function.tavernManager import tavernManager
from ikabot.function.testDiscordBot import testDiscordBot
from ikabot.function.testTelegramBot import testTelegramBot
from ikabot.function.trainArmy import trainArmy
from ikabot.function.trainSpies import trainSpies
from ikabot.function.update import update
from ikabot.function.UpgradeUnits import UpgradeUnits
from ikabot.function.vacationMode import vacationMode
from ikabot.function.viewArmy import viewArmy
from ikabot.function.webServer import webServer
from ikabot.helpers.botComm import (
    discordDataIsValid,
    telegramDataIsValid,
    updateDiscordData,
    updateTelegramData,
)
from ikabot.helpers.gui import banner, clear, enter, set_active_session
from ikabot.helpers.pedirInfo import read
from ikabot.helpers.process import updateProcessList
from ikabot.helpers.sessionStorage import init_storage
from ikabot.helpers.tui.prompts import is_interactive_tty
from ikabot.web.session import AsyncSession, Session, SyncSessionBridge, _cookie_dict


def _submit_task_to_executor(session, task_name, config_dict, blocking=False):
    """Attach ``session`` (if not already a ProxySession) and start a task in the
    single background Executor daemon.
    """
    client = getattr(session, "_executor_client", None)
    owns_client = False
    if client is None:
        ensure_executor_running()
        client = ExecutorClient(client_name="legacy-menu", auto_start=True)
        client.connect()
        owns_client = True

        cookies = {}
        http_s = getattr(session, "s", None)
        if http_s is not None and hasattr(http_s, "cookies"):
            cookies = _cookie_dict(http_s.cookies)
        if not cookies:
            try:
                cookies = dict((session.getSessionData() or {}).get("cookies") or {})
            except Exception:
                cookies = {}

        if cookies:
            client.attach_session(
                email=getattr(session, "mail", "") or "",
                world=f"s{session.mundo}-{session.servidor}",
                server=session.servidor,
                player=session.username,
                cookies=cookies,
                user_agent=getattr(session, "user_agent", None),
                locale=getattr(session, "locale", None),
                gf_lang=getattr(session, "gf_lang", None),
                timezone_id=getattr(session, "timezone_id", None),
                account=getattr(session, "account", None),
                login_servidor=getattr(session, "login_servidor", None),
                account_group=getattr(session, "account_group", None),
                word=getattr(session, "word", None),
                verify=False,
            )

    try:
        ak = session_account_key(session)
        res = client.start_task(
            task=task_name,
            config=config_dict,
            account_key=ak,
        )
        if blocking:
            tid = int(res["task_id"])
            while True:
                info = client.get_task(tid).get("task", {})
                if info.get("state") != "running":
                    break
                time.sleep(0.25)
        return res
    finally:
        if owns_client:
            client.close()


def menu(session, checkUpdate=True):
    """Plain-stdin interactive menu fallback for non-TTY pipes and legacy
    ``predetermined_input`` scripted invocations.

    Parameters
    ----------
    session : ikabot.web.session.Session
    checkUpdate : bool
    """
    set_active_session(session)

    if checkUpdate:
        update_res = checkForUpdate()
        if inspect.isawaitable(update_res):
            loop = getattr(session, "_loop", None)
            if loop is not None and not loop.is_closed():
                asyncio.run_coroutine_threadsafe(update_res, loop).result()
            else:
                asyncio.run(update_res)

    show_proxy(session)

    banner(session)

    process_list = updateProcessList(session)
    if len(process_list) > 0:
        table = process_list.copy()
        table.insert(
            0, {"pid": "pid", "action": "task", "date": "date", "status": "status"}
        )
        maxPid, maxAction, maxStatus = [
            max(i)
            for i in [
                [len(str(r["pid"])) for r in table],
                [len(str(r["action"])) for r in table],
                [len(str(r["status"])) for r in table],
            ]
        ]
        print(
            "|{:^{maxPid}}|{:^{maxAction}}|{:^15}|{:^{maxStatus}}|".format(
                table[0]["pid"],
                table[0]["action"],
                table[0]["date"],
                table[0]["status"],
                maxPid=maxPid,
                maxAction=maxAction,
                maxStatus=maxStatus,
            )
        )
        for r in process_list:
            print(
                "|{:^{maxPid}}|{:^{maxAction}}|{:^15}|{:^{maxStatus}}|".format(
                    r["pid"],
                    r["action"],
                    datetime.datetime.fromtimestamp(r["date"]).strftime(
                        "%b %d %H:%M:%S"
                    ),
                    r["status"],
                    maxPid=maxPid,
                    maxAction=maxAction,
                    maxStatus=maxStatus,
                )
            )
        print("")

    menu_actions = {
        1: constructionList,
        2: sendResources,
        3: distributeResources,
        4: getStatus,
        5: activateShrine,
        6: loginDaily,
        701: alertAttacks,
        702: alertLowWine,
        801: buyResources,
        802: sellResources,
        901: donate,
        902: donationBot,
        10: vacationMode,
        11: activateMiracle,
        1201: trainArmy,
        1202: stationArmy,
        1203: UpgradeUnits,
        1204: viewArmy,
        1205: trainSpies,
        13: shipMovements,
        14: constructionList,
        15: update,
        16: webServer,
        17: autoPirate,
        18: research,
        1901: attackBarbarians,
        1902: autoBarbarians,
        2001: searchForIslandSpaces,
        2002: dumpWorld,
        2101: proxyConf,
        2103: killTasks,
        2104: decaptchaConf,
        2105: logs,
        2106: importExportCookie,
        2107: loadCustomModule,
        2108: developer,
        210211: updateTelegramData,
        210212: testTelegramBot,
        210221: updateDiscordData,
        210222: testDiscordBot,
        22: consolidateResources,
        2301: modifyProduction,
        2302: modifyAcademyWorkers,
        2303: tavernManager,
        2304: modifyTempleWorkers,
        24: reorganizeCityBuildings,
    }

    print("(0)  Exit")
    print("(1)  Construction list")
    print("(2)  Send resources")
    print("(3)  Distribute resources")
    print("(4)  Account status")
    print("(5)  Activate Shrine")
    print("(6)  Login daily")
    print("(7)  Alerts / Notifications")
    print("(8)  Marketplace")
    print("(9)  Donate")
    print("(10) Activate vacation mode")
    print("(11) Activate miracle")
    print("(12) Military actions")
    print("(13) See movements")
    print("(14) Construct building")
    print("(15) Update Ikabot")
    print("(16) Ikabot Web Server")
    print("(17) Auto-Pirate")
    print("(18) Research")
    print("(19) Attack / Grind barbarians")
    print("(20) Dump / Monitor world")
    print("(21) Options / Settings")
    print("(22) Consolidate resources")
    print("(23) Set Workers(Production-Academy-Tavern-Temple)")
    print("(24) Reorganize city buildings")

    total_options = len(menu_actions) + 1
    selected = read(min=0, max=total_options, digit=True, empty=True)

    if selected is None:
        return
    if selected == "":
        return menu(session, checkUpdate=False)

    if selected == 7:
        banner(session)
        print("(0) Back")
        print("(1) Alert attacks")
        print("(2) Alert wine running out")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 700

    if selected == 8:
        banner(session)
        print("(0) Back")
        print("(1) Buy resources")
        print("(2) Sell resources")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 800

    if selected == 9:
        banner(session)
        print("(0) Back")
        print("(1) Donate once")
        print("(2) Donate automatically")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 900

    if selected == 19:
        banner(session)
        print("(0) Back")
        print("(1) Simple Attack")
        print("(2) Auto Grind")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 1900

    if selected == 12:
        banner(session)
        print("(0) Back")
        print("(1) Train Army")
        print("(2) Send Troops/Ships")
        print("(3) Upgrade Army")
        print("(4) View Army")
        print("(5) Train Spies")
        selected = read(min=0, max=5, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 1200

    if selected == 23:
        banner(session)
        print("(0) Back")
        print("(1) Production")
        print("(2) Academy")
        print("(3) Tavern")
        print("(4) Temple")
        selected = read(min=0, max=4, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 2300

    if selected == 20:
        print("(0) Back")
        print("(1) Monitor islands")
        print("(2) Dump & Search world")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 2000

    if selected == 21:
        banner(session)
        print("(0) Back")
        print("(1) Configure Proxy")
        print("(2) Notifications")
        print("(3) Manage running tasks (kill / view / save)")
        print("(4) Configure captcha resolver")
        print("(5) Logs")
        print("(6) Import / Export cookie")
        print("(7) Load custom ikabot module")
        print("(8) Developer Data")
        selected = read(min=0, max=8, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 2100

    if selected == 2102:
        banner(session)
        print("(0) Back")
        print("(1) Telegram")
        print("(2) Discord")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 21020

    if selected == 21021:
        banner(session)
        print("(0) Back")
        if telegramDataIsValid(session):
            print("(1) Change the Telegram data")
        else:
            print("(1) Enter the Telegram data")
        print("(2) Test Telegram Bot")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 210210

    if selected == 21022:
        banner(session)
        print("(0) Back")
        if discordDataIsValid(session):
            print("(1) Change the Discord webhook")
        else:
            print("(1) Enter the Discord webhook")
        print("(2) Test Discord Bot")
        selected = read(min=0, max=2, digit=True)
        if not selected:
            return menu(session, checkUpdate=False)
        selected += 210220

    if selected not in menu_actions and selected != 0:
        print("Invalid option")
        enter()
        return menu(session, checkUpdate=False)

    if selected != 0:
        fn = menu_actions[selected]
        try:
            config.has_params = len(config.predetermined_input) > 0
            loop = getattr(session, "_loop", None)
            async_sess = getattr(session, "_async_session", session)
            if getattr(fn, "_is_configurator", False):
                if inspect.iscoroutinefunction(fn):
                    coro = fn(async_sess, None, None, config.predetermined_input)
                    result = (
                        asyncio.run_coroutine_threadsafe(coro, loop).result()
                        if loop is not None and not loop.is_closed()
                        else asyncio.run(coro)
                    )
                else:
                    result = fn(session, None, None, config.predetermined_input)
                    if inspect.isawaitable(result):
                        result = (
                            asyncio.run_coroutine_threadsafe(result, loop).result()
                            if loop is not None and not loop.is_closed()
                            else asyncio.run(result)
                        )
                if isinstance(result, dict):
                    clean_config = {k: v for k, v in result.items() if k != "session"}
                    task_name = getattr(fn, "_task_name", None) or fn.__name__
                    _submit_task_to_executor(
                        session,
                        task_name,
                        clean_config,
                        blocking=bool(getattr(fn, "_blocking", False)),
                    )
            else:
                if inspect.iscoroutinefunction(fn):
                    coro = fn(async_sess, None, None, config.predetermined_input)
                    if loop is not None and not loop.is_closed():
                        asyncio.run_coroutine_threadsafe(coro, loop).result()
                    else:
                        asyncio.run(coro)
                else:
                    fn(session, None, None, config.predetermined_input)
        except KeyboardInterrupt:
            pass
        return menu(session, checkUpdate=False)

    clear()


def init():
    home = "USERPROFILE" if isWindows else "HOME"
    home_dir = os.getenv(home)
    if home_dir and os.path.isdir(home_dir):
        os.chdir(home_dir)
    init_storage()


def _extract_session_cookies(session):
    """Best-effort extraction of session cookies without direct session.s.* syntax."""
    cookies = {}
    http_s = getattr(session, "s", None)
    if http_s is not None and hasattr(http_s, "cookies"):
        cookies = _cookie_dict(http_s.cookies)
    if not cookies:
        try:
            cookies = dict((session.getSessionData() or {}).get("cookies") or {})
        except Exception:
            cookies = {}
    return cookies


async def _attach_non_tty_session(session, loop, *, data_dir=None):
    """Attach a logged-in non-TTY session to the background Executor once and return
    ``(sync_proxy, async_client, sync_client)``.

    Falls back cleanly to ``(None, None, None)`` if the Executor cannot be started
    or the session cannot be attached.
    """
    async_client = None
    sync_client = None
    try:
        info = await asyncio.to_thread(ensure_executor_running, data_dir=data_dir)
        host = str(info["host"])
        port = int(info["port"])
        authkey = str(info["authkey"])

        async_client = AsyncExecutorClient(
            data_dir=data_dir,
            host=host,
            port=port,
            authkey=authkey,
            client_name="non-tty-menu",
            auto_start=False,
        )
        await async_client.connect()

        cookies = _extract_session_cookies(session)
        attach_kwargs = {
            "email": getattr(session, "mail", "") or "",
            "world": f"s{session.mundo}-{session.servidor}",
            "server": session.servidor,
            "player": session.username,
            "user_agent": getattr(session, "user_agent", None),
            "locale": getattr(session, "locale", None),
            "gf_lang": getattr(session, "gf_lang", None),
            "timezone_id": getattr(session, "timezone_id", None),
            "account": getattr(session, "account", None),
            "login_servidor": getattr(session, "login_servidor", None),
            "account_group": getattr(session, "account_group", None),
            "word": getattr(session, "word", None),
            "verify": False,
        }
        if cookies:
            attach_kwargs["cookies"] = cookies

        sess_summary = await async_client.attach_session(**attach_kwargs)

        sync_client = ExecutorClient(
            data_dir=data_dir,
            host=host,
            port=port,
            authkey=authkey,
            client_name="non-tty-menu-sync",
            auto_start=False,
        )
        await asyncio.to_thread(sync_client.connect)

        word = sess_summary.get("word") or getattr(session, "word", None)
        sess_host = sess_summary.get("host") or getattr(session, "host", None)
        proxy_info = sess_summary.get("proxy")

        async_proxy = async_client.proxy_session(sess_summary, word=word, host=sess_host)
        async_proxy._proxy_info = proxy_info

        sync_proxy = sync_client.proxy_session(sess_summary, word=word, host=sess_host)
        sync_proxy._proxy_info = proxy_info
        sync_proxy._async_session = async_proxy
        sync_proxy._loop = loop
        return sync_proxy, async_client, sync_client
    except Exception:
        if sync_client is not None:
            try:
                await asyncio.to_thread(sync_client.close)
            except Exception:
                pass
        if async_client is not None:
            try:
                await async_client.close()
            except Exception:
                pass
        return None, None, None


async def _run_non_tty_session():
    session = await AsyncSession.interactive_login()
    loop = asyncio.get_running_loop()
    sync_proxy, async_client, sync_client = await _attach_non_tty_session(session, loop)
    menu_session = (
        sync_proxy if sync_proxy is not None else SyncSessionBridge(session, loop)
    )
    try:
        await asyncio.to_thread(menu, menu_session)
    finally:
        set_active_session(None)
        if sync_client is not None:
            try:
                await asyncio.to_thread(sync_client.close)
            except Exception:
                pass
        if async_client is not None:
            try:
                await async_client.close()
            except Exception:
                pass
        await session.aclose()
        clear()


def start():
    init()
    config.has_params = len(sys.argv) > 1
    config.predetermined_input = []
    for arg in sys.argv[1:]:
        try:
            config.predetermined_input.append(int(arg))
        except ValueError:
            config.predetermined_input.append(arg)

    if is_interactive_tty():
        from ikabot.helpers.tui import run_tui

        run_tui()
        return

    # Non-TTY / predetermined_input fallback (preserves CI smoke test & legacy scripts)
    asyncio.run(_run_non_tty_session())


def main():
    if sys.platform.startswith("win"):
        multiprocessing.freeze_support()

    from ikabot.cli import is_cli_invocation, run_cli

    if is_cli_invocation(sys.argv):
        sys.exit(run_cli(sys.argv[1:]))

    try:
        start()
    except KeyboardInterrupt:
        clear()


if __name__ == "__main__":
    # On Windows calling this function is necessary.
    if sys.platform.startswith("win"):
        multiprocessing.freeze_support()
    main()

#############################################################
# This is necessary to ensure that flask and CLI-only tasks #
# are frozen together with other requirements in ikabot.exe #
try: import flask                                           #
except: pass                                                #
try: import ikabot.function.resourceTransportManager        #
except: pass                                                #
try: import ikabot.executor.daemon                          #
except: pass                                                #
try: import ikabot.helpers.tui                              #
except: pass                                                #
#############################################################

#! /usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio
import datetime
import inspect
import json
import sys

from ikabot.config import *
from ikabot.executor.context import current_task_manager
from ikabot.executor.protocol import session_account_key
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import *
from ikabot.helpers.ipc import build_task_command, save_batch_file, save_task_config
from ikabot.helpers.pedirInfo import enter, read
from ikabot.helpers.process import run, updateProcessList


def _get_executor_client(session):
    client = getattr(session, "_executor_client", None)
    if client is not None and hasattr(client, "stop_task"):
        return client
    return None


async def _list_running_tasks(session):
    client = _get_executor_client(session)
    if client is not None and hasattr(client, "list_tasks"):
        ak = getattr(session, "account_key", None)
        res = client.list_tasks(account_key=ak, include_finished=False)
        if inspect.isawaitable(res):
            res = await res
        return list(res.get("tasks", []))

    tm = current_task_manager.get() or getattr(session, "_task_manager", None)
    if tm is not None:
        return tm.list_tasks(
            account_key=session_account_key(session), include_finished=False
        )

    return updateProcessList(session)


async def _stop_running_task(session, process):
    tid = process.get("task_id", process.get("pid"))
    client = _get_executor_client(session)
    if client is not None:
        res = client.stop_task(task_id=int(tid))
        if inspect.isawaitable(res):
            res = await res
        return res

    tm = current_task_manager.get() or getattr(session, "_task_manager", None)
    if tm is not None:
        stopped = await tm.stop_task(int(tid))
        return {"stopped": [int(tid)] if stopped else []}

    if isWindows:
        run("taskkill /F /PID {}".format(tid))
    else:
        run("kill -9 {}".format(tid))
    return {"stopped": [int(tid)]}


def _save_one_config(session, process):
    path = save_task_config(session, process)
    print("Saved the task config to:\n{}\n".format(path))
    print("Relaunch it with:")
    print(build_task_command(session, process, path))


def _save_all_configs(session, processes):
    path, saved, skipped = save_batch_file(session, processes, "all")
    if skipped:
        print("Skipped (no config available): {}".format(", ".join(skipped)))
    if path is None:
        print("Nothing to save.")
        return
    print("Saved {} task config(s) to:\n{}\n".format(saved, path))
    print("Relaunch them all with:")
    print('ikabot --batch="@{}"'.format(path))
    print("\nAdd --player=<name> (or --world / --email) to launch them on another account.")


def _print_process_rows(process_list):
    print("    {:<35}{:>20} {:>10}".format("Task", "Started", "Task ID"))
    for idx, process in enumerate(process_list, start=1):
        tid = process.get("task_id", process.get("pid"))
        if "date" in process and process["date"] is not None:
            print(
                "({}) {:<35}{:>20} {:>10}".format(
                    idx,
                    process["action"],
                    datetime.datetime.fromtimestamp(process["date"]).strftime(
                        "%b %d %H:%M:%S"
                    ),
                    tid,
                )
            )
        else:
            print(
                "({}) {:<35} {:>10}".format(
                    idx,
                    process["action"],
                    tid,
                )
            )


@configurator
async def killTasks(session, event, stdin_fd, predetermined_input):
    """
    Parameters
    ----------
    session : ikabot.web.session.AsyncSession
    event : Event
    stdin_fd: int
    predetermined_input : list
    """
    try:
        while True:
            banner()
            process_list = await _list_running_tasks(session)
            process_list = [
                process for process in process_list if process["action"] != "killTasks"
            ]
            if len(process_list) == 0:
                print("There are no tasks running")
                enter()
                event.set()
                return
            print("Running tasks. Enter a task's number to stop it.\n")
            print("(0) Exit")
            _print_process_rows(process_list)
            print("\n(c) View / save a task config")
            print("(a) Save all task configs to a file")
            choise = read(
                min=0,
                max=len(process_list),
                digit=True,
                additionalValues=["c", "C", "a", "A"],
            )
            if choise == 0:
                event.set()
                return
            elif isinstance(choise, str) and choise.lower() == "a":
                banner()
                _save_all_configs(session, process_list)
                enter()
            elif isinstance(choise, str) and choise.lower() == "c":
                banner()
                print("Which task's config do you wish to view?\n")
                print("(0) Back")
                _print_process_rows(process_list)
                cfg_choice = read(min=0, max=len(process_list), digit=True)
                if cfg_choice == 0:
                    continue
                target = process_list[cfg_choice - 1]
                tid = target.get("task_id", target.get("pid"))
                banner()
                print(f"Task: {target['action']} (Task ID: {tid})\n")
                cfg = target.get("config")
                if cfg is None:
                    print("No config dictionary available for this task.")
                    enter()
                    continue
                print(json.dumps(cfg, indent=2, ensure_ascii=False))
                print("\nSingle-line JSON (--config):")
                print(json.dumps(cfg, ensure_ascii=False))
                print("\n(s) Save to a file to relaunch it from the command line")
                print("(Enter) Back")
                if str(read(values=["s", "S", ""])).lower() == "s":
                    _save_one_config(session, target)
                    enter()
            else:
                target = process_list[choise - 1]
                await _stop_running_task(session, target)
    except KeyboardInterrupt:
        event.set()
        return

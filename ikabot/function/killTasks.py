#! /usr/bin/env python3
# -*- coding: utf-8 -*-
import datetime
import inspect
import json

from ikabot.config import isWindows
from ikabot.executor.context import current_task_manager
from ikabot.executor.protocol import session_account_key
from ikabot.helpers.decorators import configurator
from ikabot.helpers.ipc import build_task_command, save_batch_file, save_task_config
from ikabot.helpers.process import run, updateProcessList
from ikabot.helpers.tui import tui_message, tui_multi_select, tui_select, tui_view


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


async def _running_tasks_by_account(session, own_tasks):
    """{account: tasks} of every account in the Executor, first the one of the session"""
    own_account = tuple(session_account_key(session))
    accounts = {own_account: own_tasks}
    client = _get_executor_client(session)
    if client is None or not hasattr(client, "list_tasks"):
        return accounts
    res = client.list_tasks(include_finished=False)
    if inspect.isawaitable(res):
        res = await res
    for process in res.get("tasks", []):
        account = tuple(process.get("account_key") or ())
        if account and account != own_account:
            accounts.setdefault(account, []).append(process)
    return accounts


async def _choose_tasks_to_save(session, own_tasks):
    """(tasks, True if every account was chosen), or None if cancelled"""
    title = "Save Task Configs"
    accounts = await _running_tasks_by_account(session, own_tasks)
    chosen = list(accounts)
    if len(accounts) > 1:
        chosen = await tui_multi_select(
            title,
            [
                (account, "{} @ s{}-{} ({} task(s))".format(*account[1:], len(tasks)), i == 0)
                for i, (account, tasks) in enumerate(accounts.items())
            ],
            subtitle="Choose the accounts with [Space], then press [Enter]",
            require_one=True,
        )
        if not chosen:
            return None

    can_save = []
    without_config = []
    for account in chosen:
        for process in accounts[account]:
            label = _format_task_label(process)
            if len(chosen) > 1:
                label = "{}@s{}-{} | {}".format(*account[1:], label)
            if process.get("config") is None:
                without_config.append(label)
            else:
                can_save.append((process, label, True))
    if not can_save:
        await tui_message(title, "None of these tasks has a config to save.", level="warning")
        return None
    info = "A task that runs only once, like sending resources, starts again from the beginning."
    if without_config:
        info += "\n{} task(s) can not be saved, they have no config.".format(len(without_config))
    picked = await tui_multi_select(
        title,
        can_save,
        subtitle="Unmark with [Space] the tasks that you do not want to save, then press [Enter]",
        info=info,
        confirm_label="Save",
    )
    if not picked:
        return None
    return picked, len(accounts) > 1 and len(chosen) == len(accounts)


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
    cmd = build_task_command(session, process, path)
    return (
        "Saved the task config to:\n{}\n\nRelaunch it with:\n{}".format(path, cmd)
    )


def _save_all_configs(session, processes, every_account):
    path, saved, _skipped = save_batch_file(
        session, processes, "all", every_account=every_account
    )
    accounts = {tuple(process.get("account_key") or ()) for process in processes}
    lines = ["Saved {} task config(s) to:\n{}".format(saved, path), ""]
    lines.append("Relaunch them all, each one in its account, with:")
    lines.append('ikabot --batch="@{}"'.format(path))
    lines.append("")
    lines.append("Run it when these tasks are stopped, or some of them will be running twice.")
    if len(accounts) == 1:
        lines.append(
            "Add --player=<name> (or --world / --email) to launch them on another account."
        )
    return "\n".join(lines)


def _format_task_label(process):
    tid = process.get("task_id", process.get("pid"))
    action = process.get("action", "")
    if "date" in process and process["date"] is not None:
        started = datetime.datetime.fromtimestamp(process["date"]).strftime(
            "%b %d %H:%M:%S"
        )
        return "{:<30} | {:>15} | Task ID: {}".format(action, started, tid)
    return "{:<30} | Task ID: {}".format(action, tid)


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
            process_list = await _list_running_tasks(session)
            process_list = [
                process for process in process_list if process["action"] != "killTasks"
            ]
            if len(process_list) == 0:
                await tui_message(
                    "Manage Running Tasks",
                    "There are no tasks running.",
                    level="info",
                )
                event.set()
                return None

            choices = [
                (("task", idx), _format_task_label(process))
                for idx, process in enumerate(process_list)
            ]
            choices.append((("save_all", None), "(a) Save task configs to a file, of one or more accounts"))

            picked = await tui_select(
                "Manage Running Tasks",
                choices,
                subtitle="Select a running task to view its config or kill it, or press (a) to save the configs of one or more accounts.",
                allow_cancel=True,
                cancel_label="Exit",
                shortcuts=[None] * len(process_list) + ["a"],
            )
            if picked is None:
                event.set()
                return None

            kind, idx = picked
            if kind == "save_all":
                to_save = await _choose_tasks_to_save(session, process_list)
                if to_save is not None:
                    await tui_message(
                        "Task Configs Saved",
                        _save_all_configs(session, *to_save),
                        level="success",
                    )
            else:
                target = process_list[idx]
                tid = target.get("task_id", target.get("pid"))
                cfg = target.get("config")
                subtitle_parts = []
                if "date" in target and target["date"] is not None:
                    subtitle_parts.append(
                        "Started: "
                        + datetime.datetime.fromtimestamp(target["date"]).strftime(
                            "%b %d %H:%M:%S"
                        )
                    )
                if target.get("status"):
                    subtitle_parts.append(f"Status: {target['status']}")
                subtitle = " | ".join(subtitle_parts) or None

                if cfg is not None:
                    pretty_json = json.dumps(cfg, indent=2, ensure_ascii=False)
                    compact_json = json.dumps(cfg, ensure_ascii=False)
                    body = (
                        f"Task: {target['action']} (Task ID: {tid})\n\n"
                        f"{pretty_json}\n\n"
                        f"Single-line JSON (--config):\n{compact_json}"
                    )
                    detail_actions = [
                        ("back", "Back"),
                        ("save", "Save config"),
                        ("kill", "Kill task"),
                    ]
                else:
                    body = (
                        f"Task: {target['action']} (Task ID: {tid})\n\n"
                        "No config dictionary available for this task."
                    )
                    detail_actions = [
                        ("back", "Back"),
                        ("kill", "Kill task"),
                    ]

                while True:
                    action = await tui_view(
                        f"Task Config — {target['action']}",
                        body,
                        subtitle=subtitle,
                        actions=detail_actions,
                        default_action=0,
                    )
                    if action in (None, "back"):
                        break
                    if action == "save":
                        msg = _save_one_config(session, target)
                        await tui_message("Task Config Saved", msg, level="success")
                        continue
                    if action == "kill":
                        await _stop_running_task(session, target)
                        break
    except KeyboardInterrupt:
        event.set()
        return None

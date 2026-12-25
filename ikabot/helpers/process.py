#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import inspect
import json
import os
import subprocess

import psutil

from ikabot.config import *
from ikabot.executor.context import current_task_manager, in_executor
from ikabot.helpers.sessionStorage import session_data_lock
from ikabot.helpers.signals import deactivate_sigint
from ikabot.helpers.varios import normalizeDicts


def set_child_mode(session):
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    """
    session.padre = False
    if not (in_executor() or getattr(session, "_in_executor", False)):
        deactivate_sigint()


def run(command):
    ret = subprocess.Popen(
        command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ).stdout.read()
    try:
        return ret.decode("utf-8").strip()
    except Exception:
        return ret


def updateProcessList(session, programprocesslist=None):
    """This function will return data about all the active ikabot processes. If it is passed the ``programprocesslist`` argument, it will write new processes from that list to the .ikabot file
    Parameters
    ----------
    session : ikabot.web.session.Session
        Session object
    programprocesslist : list[dict]
        a list of dictionaries containing relevant data about a running ikabot process ('pid', 'proxies' and 'action')

    Returns
    -------
    runningIkabotProcessList : list[dict]
        a list of dictionaries containing relevant data about a running ikabot process ('pid', 'proxies' and 'action')
    """
    if programprocesslist is None:
        programprocesslist = []

    client = getattr(session, "_executor_client", None)
    if client is not None and hasattr(client, "list_tasks"):
        if not inspect.iscoroutinefunction(client.list_tasks):
            ak = getattr(session, "account_key", None)
            res = client.list_tasks(account_key=ak, include_finished=False)
            if inspect.isawaitable(res):
                if inspect.iscoroutine(res):
                    res.close()
                return []
            return list(res.get("tasks", []))
        return []

    tm = current_task_manager.get() or getattr(session, "_task_manager", None)
    if tm is not None:
        ak = (
            (getattr(session, "mail", None) or "").strip().lower(),
            str(getattr(session, "username", None) or ""),
            str(getattr(session, "mundo", "") if getattr(session, "mundo", None) is not None else ""),
            str(getattr(session, "servidor", None) or ""),
        )
        return tm.list_tasks(account_key=ak, include_finished=False)

    if inspect.iscoroutinefunction(
        getattr(session, "getSessionData", None)
    ) or inspect.iscoroutinefunction(getattr(session, "setSessionData", None)):
        return []

    with session_data_lock():
        return _updateProcessList(session, programprocesslist)


async def updateProcessListAsync(session, programprocesslist=None):
    """Async counterpart to ``updateProcessList`` supporting ``AsyncProxySession``."""
    if programprocesslist is None:
        programprocesslist = []

    client = getattr(session, "_executor_client", None)
    if client is not None and hasattr(client, "list_tasks"):
        ak = getattr(session, "account_key", None)
        res = client.list_tasks(account_key=ak, include_finished=False)
        if inspect.isawaitable(res):
            res = await res
        return list(res.get("tasks", []))

    return updateProcessList(session, programprocesslist)


def _updateProcessList(session, programprocesslist=[]):
    # read from file
    sessionData = session.getSessionData()
    try:
        fileList = sessionData["processList"]
    except KeyError:
        fileList = []

    # check it's still running
    runningIkabotProcessList = []
    ika_process = psutil.Process(pid=os.getpid()).name()
    for process in fileList:
        try:
            proc = psutil.Process(pid=process["pid"])
        except psutil.NoSuchProcess:
            continue

        # windows doesn't support the status method
        isAlive = True if isWindows else proc.status() != "zombie"

        if proc.name() == ika_process and isAlive:
            runningIkabotProcessList.append(process)

    # add new to the list and write to file only if it's given (dedup by pid)
    existing_pids = {p["pid"] for p in runningIkabotProcessList}
    for process in programprocesslist:
        if process["pid"] not in existing_pids:
            runningIkabotProcessList.append(process)
            existing_pids.add(process["pid"])

    # check if all proceses have new status field
    if len([p for p in runningIkabotProcessList if "status" not in p]) == len(
        runningIkabotProcessList
    ) and len(runningIkabotProcessList):
        runningIkabotProcessList[0]["status"] = "running"

    # write to file
    sessionData["processList"] = runningIkabotProcessList
    session.setSessionData(sessionData, keep_process_list=False)

    # normalize process list (all processes must have properties pid, action, date and status)
    normalized_processes = normalizeDicts(runningIkabotProcessList)
    # remove dupes by pid
    return list({d["pid"]: d for d in normalized_processes}.values())

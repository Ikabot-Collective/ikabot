#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import signal
import threading

from ikabot.config import *
from ikabot.executor.context import current_task_id, current_task_manager, in_executor
from ikabot.helpers.botComm import *


def do_nothing(signal, frame):
    pass


def deactivate_sigint():
    if in_executor() or threading.current_thread() is not threading.main_thread():
        return
    signal.signal(signal.SIGINT, do_nothing)


def create_handler(s):
    def _handler(signum, frame):
        raise Exception("Signal number {:d} received".format(signum))

    return _handler


def setSignalsHandlers(s):
    if in_executor() or threading.current_thread() is not threading.main_thread():
        return
    signals = [
        signal.SIGINT,
        signal.SIGTERM,
    ]  # signal.SIGQUIT replaced with signal.SIGINT for compatibility
    for sgn in signals:
        signal.signal(sgn, create_handler(s))


def setInfoSignal(session, info):  # send process info to bot
    """
    Parameters
    ----------
    session : ikabot.web.session.Session
    info : str
    """
    tm = current_task_manager.get()
    tid = current_task_id.get()
    if tm is not None and tid is not None:
        tm.update_info(tid, str(info))
        return

    if threading.current_thread() is not threading.main_thread():
        return

    info = "information of the process {}:\n{}".format(os.getpid(), info)

    def _sendInfo(signum, frame):
        sendToBot(session, info)

    signal.signal(
        signal.SIGABRT, _sendInfo
    )  # kill -SIGUSR1 pid, SIGUSR1 replaced with SIGABRT for compatibility

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import inspect
import os
import signal
import threading

from ikabot.config import *
from ikabot.executor.context import current_task_id, current_task_manager, in_executor
from ikabot.helpers.botComm import *

_PENDING_SIGNAL_FUTURES = set()


def _dispatch_send_to_bot(session, info):
    """Safely dispatch async ``sendToBot`` from a synchronous signal handler."""
    target_session = getattr(session, "_async_session", session)
    loop = getattr(session, "_loop", None)
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

    if loop is not None and not loop.is_closed() and loop.is_running():
        coro = sendToBot(target_session, info)
        if inspect.isawaitable(coro):
            try:
                fut = asyncio.run_coroutine_threadsafe(coro, loop)
                _PENDING_SIGNAL_FUTURES.add(fut)
                fut.add_done_callback(_PENDING_SIGNAL_FUTURES.discard)
            except Exception:
                if inspect.iscoroutine(coro):
                    coro.close()
        return

    def _runner():
        try:
            res = sendToBot(target_session, info)
            if inspect.isawaitable(res):
                asyncio.run(res)
        except Exception:
            pass

    t = threading.Thread(target=_runner, daemon=True, name="ikabot-signal-info")
    t.start()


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
        _dispatch_send_to_bot(session, info)

    signal.signal(
        signal.SIGABRT, _sendInfo
    )  # kill -SIGUSR1 pid, SIGUSR1 replaced with SIGABRT for compatibility

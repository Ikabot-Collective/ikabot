#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Per-task execution context for the asyncio Executor.

This module intentionally has zero internal ikabot imports so low-level helpers
(varios, logging, signals, decorators, process, session) can import it safely
without circular dependencies.
"""

from contextvars import ContextVar
import os
import threading
from typing import Any, Optional, Tuple

AccountKey = Tuple[str, str, str, str]


class TaskCancelled(BaseException):
    """Raised inside a cancellable sync task thread (e.g. from wait()) when
    the Executor cancels the task.

    Inherits from BaseException (like asyncio.CancelledError) so broad
    ``except Exception:`` handlers inside legacy sync tasks do not swallow
    cancellation.
    """


current_task_id: ContextVar[Optional[int]] = ContextVar("ikabot_task_id", default=None)
current_player: ContextVar[Optional[str]] = ContextVar("ikabot_player", default=None)
current_account_key: ContextVar[Optional[AccountKey]] = ContextVar(
    "ikabot_account_key", default=None
)
current_cancel_event: ContextVar[Optional[threading.Event]] = ContextVar(
    "ikabot_cancel_event", default=None
)
current_task_manager: ContextVar[Optional[Any]] = ContextVar(
    "ikabot_task_manager", default=None
)
# True only while the config of a task is being checked, before the task starts
preparing_config: ContextVar[bool] = ContextVar("ikabot_preparing_config", default=False)


def get_current_task_id() -> int:
    """Return the active Executor task_id, falling back to os.getpid() outside the Executor."""
    task_id = current_task_id.get()
    return task_id if task_id is not None else os.getpid()


def in_executor() -> bool:
    """Return True when executing inside an Executor-managed task context."""
    return current_task_manager.get() is not None


def is_cancelled() -> bool:
    """Return True if the current task's cancellation event has been triggered."""
    event = current_cancel_event.get()
    return event is not None and event.is_set()


def check_cancelled() -> None:
    """Raise TaskCancelled immediately if the current task has been cancelled."""
    if is_cancelled():
        raise TaskCancelled()

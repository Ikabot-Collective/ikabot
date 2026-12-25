#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Ikabot single-process multi-account asyncio Executor package.

Submodule exports are loaded lazily (PEP 562) so low-level modules like
``ikabot.helpers.logging`` or ``ikabot.helpers.varios`` can import
``ikabot.executor.context`` before the rest of ``ikabot`` is initialized
without triggering circular imports.
"""

import importlib
from typing import Dict, Tuple

_EXPORTS: Dict[str, Tuple[str, str]] = {
    # context
    "AccountKey": ("ikabot.executor.context", "AccountKey"),
    "TaskCancelled": ("ikabot.executor.context", "TaskCancelled"),
    "check_cancelled": ("ikabot.executor.context", "check_cancelled"),
    "current_account_key": ("ikabot.executor.context", "current_account_key"),
    "current_cancel_event": ("ikabot.executor.context", "current_cancel_event"),
    "current_player": ("ikabot.executor.context", "current_player"),
    "current_task_id": ("ikabot.executor.context", "current_task_id"),
    "current_task_manager": ("ikabot.executor.context", "current_task_manager"),
    "get_current_task_id": ("ikabot.executor.context", "get_current_task_id"),
    "in_executor": ("ikabot.executor.context", "in_executor"),
    "is_cancelled": ("ikabot.executor.context", "is_cancelled"),
    # protocol
    "ERR_BAD_REQUEST": ("ikabot.executor.protocol", "ERR_BAD_REQUEST"),
    "ERR_INTERNAL": ("ikabot.executor.protocol", "ERR_INTERNAL"),
    "ERR_INVALID_CONFIG": ("ikabot.executor.protocol", "ERR_INVALID_CONFIG"),
    "ERR_MESSAGE_TOO_LARGE": ("ikabot.executor.protocol", "ERR_MESSAGE_TOO_LARGE"),
    "ERR_NOT_FOUND": ("ikabot.executor.protocol", "ERR_NOT_FOUND"),
    "ERR_SESSION_ERROR": ("ikabot.executor.protocol", "ERR_SESSION_ERROR"),
    "ERR_SESSION_EXPIRED": ("ikabot.executor.protocol", "ERR_SESSION_EXPIRED"),
    "ERR_TASK_ERROR": ("ikabot.executor.protocol", "ERR_TASK_ERROR"),
    "ERR_UNAUTHORIZED": ("ikabot.executor.protocol", "ERR_UNAUTHORIZED"),
    "ERR_UNKNOWN_ACTION": ("ikabot.executor.protocol", "ERR_UNKNOWN_ACTION"),
    "FROZEN_ACTIONS": ("ikabot.executor.protocol", "FROZEN_ACTIONS"),
    "FROZEN_EVENTS": ("ikabot.executor.protocol", "FROZEN_EVENTS"),
    "IKABOT_EXECUTOR_DIR_ENV": ("ikabot.executor.protocol", "IKABOT_EXECUTOR_DIR_ENV"),
    "MAX_MESSAGE_BYTES": ("ikabot.executor.protocol", "MAX_MESSAGE_BYTES"),
    "PROTOCOL_VERSION": ("ikabot.executor.protocol", "PROTOCOL_VERSION"),
    "ExecutorStartupLock": ("ikabot.executor.protocol", "ExecutorStartupLock"),
    "ProtocolError": ("ikabot.executor.protocol", "ProtocolError"),
    "RPCError": ("ikabot.executor.protocol", "RPCError"),
    "account_key_to_list": ("ikabot.executor.protocol", "account_key_to_list"),
    "get_executor_dir": ("ikabot.executor.protocol", "get_executor_dir"),
    "get_executor_info_path": ("ikabot.executor.protocol", "get_executor_info_path"),
    "get_executor_lock_path": ("ikabot.executor.protocol", "get_executor_lock_path"),
    "make_account_key": ("ikabot.executor.protocol", "make_account_key"),
    "normalize_account_key": ("ikabot.executor.protocol", "normalize_account_key"),
    "read_executor_info": ("ikabot.executor.protocol", "read_executor_info"),
    "remove_executor_info": ("ikabot.executor.protocol", "remove_executor_info"),
    "session_account_key": ("ikabot.executor.protocol", "session_account_key"),
    "write_executor_info": ("ikabot.executor.protocol", "write_executor_info"),
    # tasks
    "EventBus": ("ikabot.executor.tasks", "EventBus"),
    "TaskManager": ("ikabot.executor.tasks", "TaskManager"),
    "TaskRecord": ("ikabot.executor.tasks", "TaskRecord"),
    # sessions
    "SessionManager": ("ikabot.executor.sessions", "SessionManager"),
    # server
    "ExecutorServer": ("ikabot.executor.server", "ExecutorServer"),
    # daemon
    "build_daemon_command": ("ikabot.executor.daemon", "build_daemon_command"),
    "ensure_executor_running": ("ikabot.executor.daemon", "ensure_executor_running"),
    "is_executor_running": ("ikabot.executor.daemon", "is_executor_running"),
    "run_executor_foreground": ("ikabot.executor.daemon", "run_executor_foreground"),
    "spawn_executor_background": ("ikabot.executor.daemon", "spawn_executor_background"),
    "stop_executor": ("ikabot.executor.daemon", "stop_executor"),
}

__all__ = sorted(_EXPORTS.keys())


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    mod = importlib.import_module(mod_name)
    value = getattr(mod, attr_name)
    globals()[name] = value
    return value

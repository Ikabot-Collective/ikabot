#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Backwards-compatible IPC/CLI helper module.

CLI parsing and execution live in :mod:`ikabot.cli`, backed by the single-process
multi-account asyncio Executor (:mod:`ikabot.executor`). This module preserves
legacy re-exports (``is_cli_invocation``, ``run_cli_task``, ``ensure_ipc_server``,
``stop_ipc_server``, ``ping_ipc_server``) and task config export helpers used by
``killTasks``.
"""

import json
import os

from ikabot.cli import (
    _BATCH_ENTRY_KEYS,
    _CLI_FLAGS,
    _CLI_SUBCOMMANDS,
    _CliArgumentParser as _JsonArgumentParser,
    _check_task_or_batch,
    _extract_windows_raw_config,
    build_cli_parser,
    is_cli_invocation,
    parse_batch_arg,
    parse_cli_args,
    parse_config_arg,
    run_cli,
    run_cli_task,
)
from ikabot.executor.daemon import ensure_executor_running, is_executor_running
from ikabot.executor.protocol import IKABOT_EXECUTOR_DIR_ENV
from ikabot.executor.tasks import (
    resolve_task as _executor_resolve_task,
    validate_task_config as _executor_validate_task_config,
)
from ikabot.helpers.sessionStorage import get_ikabot_dir

# the game's order of the resources (a city's "tradegood" index)
_TRADEGOODS = ("wood", "wine", "marble", "crystal", "sulfur")


def _resolve_compat_data_dir(data_dir=None):
    if data_dir is not None:
        return data_dir
    env_dir = os.environ.get(IKABOT_EXECUTOR_DIR_ENV)
    if env_dir:
        return env_dir
    return get_ikabot_dir()


def get_tasks_dir():
    """Return path to ~/.ikabot/tasks (saved --batch / --config files)."""
    return os.path.join(get_ikabot_dir(), "tasks")


# ---------------------------------------------------------------------------
# Task config export helpers (used by killTasks.py)
# ---------------------------------------------------------------------------

def _task_account(session, process):
    """(email, player, world, lang) of the account that runs ``process``, by default the one
    of the session."""
    return tuple(
        process.get("account_key")
        or (getattr(session, "mail", ""), session.username, session.mundo, session.servidor)
    )


def build_batch_entry(session, process):
    """Build a --batch entry that relaunches a running task on the account that runs it."""
    mail, username, mundo, servidor = _task_account(session, process)
    entry = {
        "task": process["action"],
        "world": f"s{mundo}-{servidor}",
        "player": username,
        "config": process["config"],
    }
    if mail:
        entry = {"email": mail, **entry}
    return entry


def _account_file_name(account, name):
    _, username, mundo, servidor = account
    return f"{username}_s{mundo}-{servidor}_{name}"


def _write_tasks_file(stem, data):
    """Write ``data`` to ~/.ikabot/tasks/<stem>.json and return the path."""
    stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem)
    path = os.path.join(get_tasks_dir(), stem + ".json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return path


def save_task_config(session, process):
    """Write one running task's config as a --config file (see build_task_command).
    Returns the path, or None if the task has no config.
    """
    if process.get("config") is None:
        return None
    stem = _account_file_name(_task_account(session, process), process["action"])
    return _write_tasks_file(stem, process["config"])


def build_task_command(session, process, config_path):
    """Return the `ikabot --task=... --config=@...` command that relaunches ``process``."""
    entry = build_batch_entry(session, process)
    args = []
    if entry.get("email"):
        args.append(f'--email="{entry["email"]}"')
    args += [
        f'--world={entry["world"]}',
        f'--player="{entry["player"]}"',
        f'--task={entry["task"]}',
        f'--config="@{config_path}"',
    ]
    return "ikabot " + " ".join(args)


def save_batch_file(session, processes, name, every_account=False):
    """Write the configs of ``processes`` to a --batch file in ~/.ikabot/tasks:
    <player>_s<world>-<lang>_<name>.json if they are of one account, <players>_accounts.json if
    they are of several, or all_accounts.json with ``every_account``.
    Rows without a config are skipped.
    Returns (path, saved_count, skipped_actions).
    """
    entries = [build_batch_entry(session, p) for p in processes if p.get("config") is not None]
    skipped = [p["action"] for p in processes if p.get("config") is None]
    if not entries:
        return None, 0, skipped
    accounts = list(
        dict.fromkeys(_task_account(session, p) for p in processes if p.get("config") is not None)
    )
    if every_account:
        stem = "all_accounts"
    elif len(accounts) > 1:
        # short: the command to relaunch them is copied from the terminal
        stem = "_".join(username for _, username, _, _ in accounts)[:60] + "_accounts"
    else:
        stem = _account_file_name(accounts[0], name)
    return _write_tasks_file(stem, entries), len(entries), skipped


# ---------------------------------------------------------------------------
# Task resolution & validation (delegating to Executor TaskManager helpers)
# ---------------------------------------------------------------------------

def _resolve_task(task_name):
    """Locate (canonical_name, task_func) for a @task-decorated ikabot module."""
    return _executor_resolve_task(task_name)


def _validate_task_config(task_name, task_func, config_dict):
    """Validate config_dict against the @task function's parameter signature."""
    return _executor_validate_task_config(task_name, task_func, config_dict)


# ---------------------------------------------------------------------------
# Executor compatibility shims
# ---------------------------------------------------------------------------

def ping_ipc_server(data_dir=None):
    """Return True if a live background Ikabot Executor is running."""
    return is_executor_running(data_dir=_resolve_compat_data_dir(data_dir)) is not None


def ensure_ipc_server(default_session=None, data_dir=None):
    """Backwards-compatible shim ensuring the background Ikabot Executor is running."""
    return ensure_executor_running(data_dir=_resolve_compat_data_dir(data_dir))


def stop_ipc_server():
    """Backwards-compatible no-op (the background Executor is stopped explicitly via
    ``ikabot executor stop`` or :func:`ikabot.executor.daemon.stop_executor`).
    """
    return None

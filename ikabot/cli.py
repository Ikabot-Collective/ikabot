#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Command-line interface for the Ikabot single-process multi-account Executor.

Supports:
- New subcommands: ``executor``, ``accounts`` (alias ``sessions``), ``tasks``.
- Existing flag-based task/batch/cities interface (``--task``, ``--config``,
  ``--batch``, ``--cities``, ``--email``, ``--world``, ``--server``, ``--player``)
  with Windows PowerShell raw-cmdline JSON recovery and backwards-compatible
  JSON responses (including ``task_id``, ``executor_pid``, and deprecated ``pid``).

Frozen exports (consumed by ``ikabot/command_line.py`` and ``ikabot/helpers/ipc.py``):
- ``is_cli_invocation(argv: Sequence[str]) -> bool``
- ``run_cli(argv: Sequence[str]) -> int``
- ``run_cli_task(argv: Sequence[str]) -> None``
"""

import argparse
import ast
import asyncio
from collections import deque
import ctypes
import datetime
import json
import os
import sys
from typing import Any, Dict, List, NoReturn, Optional, Sequence, Tuple

import psutil

from ikabot import config
from ikabot.client import AsyncExecutorClient, ExecutorClient
from ikabot.executor.daemon import (
    ensure_executor_running,
    is_executor_running,
    run_executor_foreground,
    stop_executor,
)
from ikabot.executor.protocol import RPCError, is_pid_alive, read_executor_info
from ikabot.web.session import parse_world_spec

_CLI_SUBCOMMANDS = ("executor", "accounts", "sessions", "tasks")
_INTERNAL_SUBCOMMANDS = ("_legacy-child",)
_CLI_FLAGS = (
    "--task",
    "--email",
    "--world",
    "--player",
    "--config",
    "--batch",
    "--cities",
    "--server",
    "--data-dir",
    "--json",
    "--help",
    "-h",
)
_BATCH_ENTRY_KEYS = ("task", "config", "email", "world", "server", "player")


def _leading_subcommand(args_list: Sequence[str]) -> Optional[str]:
    """Return the CLI subcommand name if ``args_list`` begins with one,
    optionally preceded only by leading common flags (``--data-dir`` / ``--json``).
    """
    idx = 0
    n = len(args_list)
    while idx < n:
        tok = args_list[idx]
        if tok == "--json":
            idx += 1
            continue
        if tok == "--data-dir":
            idx += 2
            continue
        if tok.startswith("--data-dir="):
            idx += 1
            continue
        if tok in _CLI_SUBCOMMANDS:
            return tok
        return None
    return None


def is_cli_invocation(argv: Sequence[str]) -> bool:
    """Return True iff ``argv`` invokes CLI mode (subcommand at ``argv[1]``,
    optionally preceded by ``--data-dir``/``--json``, internal subcommand, or
    CLI flags) rather than interactive mode or legacy positional ``predetermined_input``.
    """
    if len(argv) <= 1:
        return False
    if argv[1] in _INTERNAL_SUBCOMMANDS:
        return True
    if _leading_subcommand(argv[1:]) is not None:
        return True
    for arg in argv[1:]:
        if arg in _CLI_FLAGS:
            return True
        for flag in _CLI_FLAGS:
            if flag.startswith("--") and arg.startswith(flag + "="):
                return True
    return False


# ---------------------------------------------------------------------------
# Flag-mode argument & JSON/config parsers (with PowerShell recovery)
# ---------------------------------------------------------------------------

def _extract_windows_raw_config(raw_cmdline: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Recover lossless JSON after ``--config`` from Windows ``GetCommandLineW()``
    when PowerShell 5.1 strips inner double quotes before building ``sys.argv``.
    """
    if raw_cmdline is None:
        if not config.isWindows:
            return None
        try:
            ctypes.windll.kernel32.GetCommandLineW.restype = ctypes.c_wchar_p
            raw_cmdline = ctypes.windll.kernel32.GetCommandLineW()
        except Exception:
            return None
    if not raw_cmdline:
        return None
    idx = raw_cmdline.rfind("--config")
    if idx == -1:
        return None
    brace_idx = raw_cmdline.find("{", idx)
    if brace_idx == -1:
        return None
    obj, _ = json.JSONDecoder().raw_decode(raw_cmdline[brace_idx:])
    return obj if isinstance(obj, dict) else None


def _read_arg_file(text: str, opening: str) -> str:
    """Return the contents of ``@file`` or bare file path arguments, else ``text`` unchanged."""
    if text.startswith("@"):
        filepath = text[1:].strip()
        if not os.path.isfile(filepath):
            raise ValueError(f"File not found: {filepath}")
        with open(filepath, "r", encoding="utf-8-sig") as f:
            return f.read().strip()
    if not text.startswith(opening) and os.path.isfile(text):
        with open(text, "r", encoding="utf-8-sig") as f:
            return f.read().strip()
    return text


def parse_config_arg(
    config_str: Optional[str], raw_cmdline: Optional[str] = None
) -> Dict[str, Any]:
    """Parse ``--config`` value from JSON string, Python dict literal, ``@file.json``,
    or Windows raw command line fallback.
    """
    if config_str is None or str(config_str).strip() == "":
        return {}
    text = _read_arg_file(str(config_str).strip(), "{")

    try:
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("--config must decode to a JSON object/dictionary.")
        return parsed
    except json.JSONDecodeError:
        pass

    try:
        parsed = ast.literal_eval(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    try:
        recovered = _extract_windows_raw_config(raw_cmdline=raw_cmdline)
        if isinstance(recovered, dict):
            return recovered
    except Exception:
        pass

    raise ValueError(
        f"Invalid --config dictionary: {config_str!r}. Pass a valid JSON object (e.g. '{{\"minutes\": 20}}')."
    )


def parse_batch_arg(
    batch_str: Optional[str], overrides: Optional[Dict[str, Any]] = None
) -> List[Dict[str, Any]]:
    """Parse ``--batch`` value (JSON list of task entries, single entry, or ``@file.json``)
    into a list of ``start_task`` request dicts.
    """
    if batch_str is None or str(batch_str).strip() == "":
        raise ValueError("--batch cannot be empty.")
    text = _read_arg_file(str(batch_str).strip(), "[")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid --batch JSON: {exc}")
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("--batch must be a non-empty JSON list of task entries.")

    overrides = overrides or {}
    requests: List[Dict[str, Any]] = []
    for idx, entry in enumerate(parsed, start=1):
        if not isinstance(entry, dict) or not entry.get("task"):
            raise ValueError(f"Batch entry {idx} must be an object with a 'task' key.")
        unknown = [k for k in entry if k not in _BATCH_ENTRY_KEYS]
        if unknown:
            raise ValueError(
                f"Batch entry {idx} has unknown key(s) {unknown}. Expected: {list(_BATCH_ENTRY_KEYS)}"
            )
        task_config = entry.get("config") or {}
        if not isinstance(task_config, dict):
            raise ValueError(f"Batch entry {idx}: 'config' must be an object.")
        request: Dict[str, Any] = {
            "action": "start_task",
            "task": entry["task"],
            "config": task_config,
        }
        for key in ("email", "world", "server", "player"):
            request[key] = overrides.get(key) or entry.get(key)
        requests.append(request)
    return requests


class _CliArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass raising ValueError instead of exiting on parse errors."""

    def error(self, message: str) -> NoReturn:
        raise ValueError(message)


def build_cli_parser() -> _CliArgumentParser:
    """Build parser for existing flag-based CLI invocations (``--task``, ``--batch``, ``--cities``)."""
    parser = _CliArgumentParser(
        prog="ikabot",
        description=(
            "Ikabot CLI: manage the background Executor, multi-account sessions, "
            "and background tasks."
        ),
        epilog=(
            "Subcommands:\n"
            "  ikabot executor {start,stop,status,run}   Manage the background Executor daemon\n"
            "  ikabot accounts {list,add,attach,detach}  Manage Gameforge lobbies & game accounts (alias: sessions)\n"
            "  ikabot tasks {list,stop,info,logs}        Inspect, control, and stream logs for tasks\n"
            "\n"
            "Run 'ikabot <subcommand> --help' for subcommand options."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--email", default=None, help="Saved account email address")
    parser.add_argument(
        "--world",
        default=None,
        help="Target world (e.g. s301, 301, s301-en, or world name)",
    )
    parser.add_argument(
        "--server",
        default=None,
        help="Optional server language disambiguator (e.g. en, de)",
    )
    parser.add_argument(
        "--player",
        default=None,
        help="In-game player name, needed when the lobby has several accounts on the same world",
    )
    parser.add_argument(
        "--task", default=None, help="Name of the @task module (e.g. alertAttacks)"
    )
    parser.add_argument(
        "--config",
        default=None,
        help="JSON config dict for the task (or @path/to/config.json)",
    )
    parser.add_argument(
        "--batch",
        default=None,
        help='JSON list of tasks to start, e.g. [{"task": "alertAttacks", "config": {"minutes": 20}}] '
        "(or @path/to/tasks.json). Entries may set email/world/server/player; "
        "those flags, when given on the command line, override them for every entry.",
    )
    parser.add_argument(
        "--cities",
        action="store_true",
        help="List the account's cities (id, name, island coordinates, trade good) instead of starting a task",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Optional Executor data directory (defaults to IKABOT_EXECUTOR_DIR or ~/.ikabot)",
    )
    return parser


def _check_task_or_batch(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.cities:
        if args.task is not None or args.config is not None or args.batch is not None:
            parser.error("--cities cannot be combined with --task, --config or --batch.")
    elif args.batch is not None:
        if args.task is not None or args.config is not None:
            parser.error("--batch cannot be combined with --task or --config.")
    elif not args.task:
        parser.error("one of the arguments --task, --batch or --cities is required")


def parse_cli_args(
    argv: Sequence[str], raw_cmdline: Optional[str] = None
) -> Tuple[argparse.Namespace, Dict[str, Any]]:
    """Parse legacy flag-mode CLI args and recover PowerShell-mangled ``--config`` JSON."""
    parser = build_cli_parser()
    args, extras = parser.parse_known_args(list(argv))
    _check_task_or_batch(parser, args)
    if not extras:
        return args, parse_config_arg(args.config, raw_cmdline=raw_cmdline)

    if not any(e.startswith("-") for e in extras):
        try:
            recovered = _extract_windows_raw_config(raw_cmdline=raw_cmdline)
            if isinstance(recovered, dict):
                return args, recovered
        except Exception:
            pass

    parser.error(f"unrecognized arguments: {' '.join(extras)}")


# ---------------------------------------------------------------------------
# Subcommand parsers
# ---------------------------------------------------------------------------

def _make_common_opts_parser() -> _CliArgumentParser:
    common = _CliArgumentParser(add_help=False)
    common.add_argument(
        "--data-dir",
        default=argparse.SUPPRESS,
        help="Executor data directory (defaults to IKABOT_EXECUTOR_DIR or ~/.ikabot)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output machine-readable JSON",
    )
    return common


def _build_subcommand_parser() -> _CliArgumentParser:
    common = _make_common_opts_parser()
    root = _CliArgumentParser(
        prog="ikabot",
        description="Ikabot Executor, multi-account, and task management CLI.",
        parents=[common],
    )
    sub = root.add_subparsers(dest="command")

    # --- executor ---
    p_exec = sub.add_parser(
        "executor",
        help="Manage the single-process background Executor daemon",
        parents=[common],
    )
    exec_sub = p_exec.add_subparsers(dest="subcommand")

    exec_sub.add_parser("start", help="Start the background Executor if not already running", parents=[common])

    p_exec_stop = exec_sub.add_parser("stop", help="Stop the running Executor daemon", parents=[common])
    p_exec_stop.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Forcefully terminate the Executor if graceful shutdown times out",
    )
    p_exec_stop.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Seconds to wait for graceful shutdown (default: 5.0)",
    )

    exec_sub.add_parser("status", help="Show whether the Executor daemon is running", parents=[common])

    p_exec_run = exec_sub.add_parser(
        "run",
        help="Run the Executor server in the foreground (Docker / systemd)",
        parents=[common],
    )
    p_exec_run.add_argument(
        "--foreground",
        action="store_true",
        default=True,
        help="Run in the foreground (default)",
    )
    p_exec_run.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host (default: 127.0.0.1)",
    )
    p_exec_run.add_argument(
        "--port",
        type=int,
        default=0,
        help="Bind port (default: 0 = ephemeral)",
    )

    # --- accounts (and alias sessions) ---
    p_acc = sub.add_parser(
        "accounts",
        aliases=["sessions"],
        help="Manage Gameforge lobbies and Ikariam account sessions",
        parents=[common],
    )
    acc_sub = p_acc.add_subparsers(dest="subcommand")

    acc_sub.add_parser(
        "list",
        help="List active sessions in Executor and saved accounts on disk",
        parents=[common],
    )

    p_acc_add = acc_sub.add_parser(
        "add",
        help="Add a lobby account via gf-token-production token and optionally attach worlds",
        parents=[common],
    )
    p_acc_add.add_argument(
        "--token",
        required=True,
        help="Gameforge lobby gf-token-production cookie value",
    )
    p_acc_add.add_argument("--email", default=None, help="Optional fallback email label")
    p_acc_add.add_argument(
        "--proxy",
        default=None,
        help="Proxy of this email, for the lobby and the accounts without their own "
        "(protocol://username:password@address:port, or '' for none)",
    )
    p_acc_add.add_argument("--world", default=None, help="Attach matching world (e.g. s301-en)")
    p_acc_add.add_argument("--server", default=None, help="Optional server language filter (e.g. en)")
    p_acc_add.add_argument("--player", default=None, help="Attach matching in-game player name")
    p_acc_add.add_argument(
        "--attach-all",
        action="store_true",
        default=False,
        help="Attach all unblocked game accounts discovered under this lobby",
    )

    p_acc_attach = acc_sub.add_parser(
        "attach",
        help="Attach a saved game account to the running Executor",
        parents=[common],
    )
    p_acc_attach.add_argument("--email", default=None, help="Saved lobby email")
    p_acc_attach.add_argument("--world", default=None, help="Target world (e.g. s301-en)")
    p_acc_attach.add_argument("--server", default=None, help="Optional server language")
    p_acc_attach.add_argument("--player", default=None, help="Target in-game player name")
    p_acc_attach.add_argument("--account-id", default=None, help="Optional Gameforge account ID")

    p_acc_detach = acc_sub.add_parser(
        "detach",
        help="Detach an active game account from the Executor",
        parents=[common],
    )
    p_acc_detach.add_argument("--world", required=True, help="Target world (e.g. s301-en)")
    p_acc_detach.add_argument("--player", required=True, help="Target in-game player name")
    p_acc_detach.add_argument("--email", default=None, help="Optional lobby email disambiguator")
    p_acc_detach.add_argument("--server", default=None, help="Optional server language disambiguator")
    p_acc_detach.add_argument(
        "--stop-tasks",
        action="store_true",
        default=False,
        help="Also stop all running tasks belonging to this account",
    )

    # --- tasks ---
    p_tasks = sub.add_parser(
        "tasks",
        help="List, inspect, stop, and stream logs for Executor tasks",
        parents=[common],
    )
    tasks_sub = p_tasks.add_subparsers(dest="subcommand")

    p_tasks_list = tasks_sub.add_parser(
        "list",
        help="List tasks across all accounts (or filtered by account)",
        parents=[common],
    )
    p_tasks_list.add_argument("--email", default=None, help="Filter by lobby email")
    p_tasks_list.add_argument("--world", default=None, help="Filter by world (e.g. s301-en)")
    p_tasks_list.add_argument("--server", default=None, help="Filter by server language")
    p_tasks_list.add_argument("--player", default=None, help="Filter by in-game player name")
    p_tasks_list.add_argument(
        "--all",
        action="store_true",
        default=False,
        help="Include finished, cancelled, and failed tasks",
    )

    p_tasks_stop = tasks_sub.add_parser(
        "stop",
        help="Stop a specific task by ID or stop all matching running tasks",
        parents=[common],
    )
    p_tasks_stop.add_argument(
        "task_id",
        nargs="?",
        type=int,
        default=None,
        help="Numeric task ID to stop",
    )
    p_tasks_stop.add_argument(
        "--all",
        action="store_true",
        default=False,
        help="Stop all running tasks (optionally scoped by --email/--world/--server/--player)",
    )
    p_tasks_stop.add_argument("--email", default=None, help="Filter by lobby email")
    p_tasks_stop.add_argument("--world", default=None, help="Filter by world (e.g. s301-en)")
    p_tasks_stop.add_argument("--server", default=None, help="Filter by server language")
    p_tasks_stop.add_argument("--player", default=None, help="Filter by in-game player name")

    p_tasks_info = tasks_sub.add_parser(
        "info",
        help="Show detailed information for a task",
        parents=[common],
    )
    p_tasks_info.add_argument("task_id", type=int, help="Numeric task ID")

    p_tasks_logs = tasks_sub.add_parser(
        "logs",
        help="Show recent Executor log records or follow live logs",
        parents=[common],
    )
    p_tasks_logs.add_argument(
        "--tail",
        type=int,
        default=50,
        help="Number of recent log records to show (default: 50)",
    )
    p_tasks_logs.add_argument(
        "--follow",
        "-f",
        action="store_true",
        default=False,
        help="Stream new log records live until interrupted or Executor stops",
    )
    p_tasks_logs.add_argument(
        "--email",
        default=None,
        help="Filter log records by lobby email",
    )
    p_tasks_logs.add_argument(
        "--player",
        default=None,
        help="Filter log records by in-game player name",
    )
    p_tasks_logs.add_argument(
        "--task-id",
        dest="task_id",
        type=int,
        default=None,
        help="Filter log records by numeric task ID",
    )

    return root


# ---------------------------------------------------------------------------
# Formatting & matching helpers
# ---------------------------------------------------------------------------

def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _format_timestamp(ts: Optional[float]) -> str:
    if ts is None:
        return "-"
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%b %d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "-"


def _format_account_key(ak: Sequence[Any]) -> str:
    if not isinstance(ak, (list, tuple)) or len(ak) != 4:
        return str(ak)
    email, username, mundo, servidor = ak
    world_str = f"s{mundo}-{servidor}" if mundo and servidor else str(mundo or servidor or "")
    label = f"{username} ({world_str})" if world_str else str(username)
    if email:
        return f"{label} [{email}]"
    return label


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _session_summary_matches(
    summary: Dict[str, Any],
    *,
    email: Optional[str] = None,
    world: Optional[str] = None,
    server: Optional[str] = None,
    player: Optional[str] = None,
) -> bool:
    if player and str(player).strip():
        if (summary.get("username") or "").strip().lower() != str(player).strip().lower():
            return False

    sess_mail = (summary.get("email") or "").strip().lower()
    if email and str(email).strip() and str(email).strip() != "default_user":
        if sess_mail != str(email).strip().lower():
            return False
    elif email == "default_user":
        if sess_mail != "":
            return False

    want_mundo, want_servidor, raw_world = parse_world_spec(world, server)
    if not raw_world and want_servidor is None:
        return True
    if want_servidor is not None:
        s_srv = (summary.get("servidor") or "").lower()
        if want_servidor != s_srv:
            return False
    if want_mundo is not None:
        return str(summary.get("mundo", "")) == want_mundo
    if raw_world:
        return (summary.get("word") or "").strip().lower() == raw_world.lower()
    return True


def _lobby_account_matches(
    acc: Dict[str, Any],
    *,
    world: Optional[str] = None,
    server: Optional[str] = None,
    player: Optional[str] = None,
) -> bool:
    if player and str(player).strip():
        if (acc.get("name") or "").strip().lower() != str(player).strip().lower():
            return False

    want_mundo, want_servidor, raw_world = parse_world_spec(world, server)
    if not raw_world and want_servidor is None:
        return True
    if want_servidor is not None:
        s_srv = (acc.get("servidor") or "").lower()
        l_srv = (acc.get("login_servidor") or "").lower()
        if want_servidor not in (s_srv, l_srv):
            return False
    if want_mundo is not None:
        return str(acc.get("mundo", "")) == want_mundo
    if raw_world:
        return (acc.get("word") or "").strip().lower() == raw_world.lower()
    return True


def _format_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    lines = [
        fmt.format(*headers),
        "  ".join("-" * w for w in widths),
    ]
    for row in rows:
        lines.append(fmt.format(*row))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def _handle_executor(args: argparse.Namespace, data_dir: Optional[str], use_json: bool) -> int:
    sub = args.subcommand
    if not sub:
        raise ValueError("Missing executor action. Expected one of: start, stop, status, run.")

    if sub == "run":
        run_executor_foreground(data_dir=data_dir, host=args.host, port=args.port)
        return 0

    if sub == "status":
        info = is_executor_running(data_dir=data_dir)
        if info is None:
            if use_json:
                _print_json({"status": "ok", "running": False})
            else:
                print("Executor is not running.", flush=True)
            return 0

        pid = info.get("executor_pid") or info.get("pid")
        payload = {
            "status": "ok",
            "running": True,
            "executor_pid": pid,
            "pid": pid,
            "host": info.get("host"),
            "port": info.get("port"),
            "version": info.get("version") or info.get("ikabot_version"),
            "uptime": info.get("uptime", 0.0),
            "task_count": info.get("task_count", 0),
            "session_count": info.get("session_count", 0),
            "client_count": info.get("client_count", 0),
        }
        if use_json:
            _print_json(payload)
        else:
            print("Executor is running", flush=True)
            print(f"  PID:      {payload['executor_pid']}", flush=True)
            print(f"  Endpoint: {payload['host']}:{payload['port']}", flush=True)
            print(f"  Version:  {payload['version']}", flush=True)
            print(f"  Uptime:   {_format_uptime(payload['uptime'])}", flush=True)
            print(f"  Sessions: {payload['session_count']}", flush=True)
            print(f"  Tasks:    {payload['task_count']}", flush=True)
            print(f"  Clients:  {payload['client_count']}", flush=True)
        return 0

    if sub == "start":
        existing = is_executor_running(data_dir=data_dir)
        if existing is not None:
            already_running = True
            info = existing
        else:
            already_running = False
            info = ensure_executor_running(data_dir=data_dir)
        pid = info.get("executor_pid") or info.get("pid")
        payload = {
            "status": "ok",
            "running": True,
            "already_running": already_running,
            "executor_pid": pid,
            "pid": pid,
            "host": info.get("host"),
            "port": info.get("port"),
            "version": info.get("version") or info.get("ikabot_version"),
            "uptime": info.get("uptime", 0.0),
            "task_count": info.get("task_count", 0),
            "session_count": info.get("session_count", 0),
            "client_count": info.get("client_count", 0),
        }
        if use_json:
            _print_json(payload)
        else:
            verb = "already running" if already_running else "started"
            print(
                f"Executor {verb} (PID {pid}, {payload['host']}:{payload['port']}).",
                flush=True,
            )
        return 0

    if sub == "stop":
        info = read_executor_info(data_dir=data_dir)
        running = is_executor_running(data_dir=data_dir)
        pid = (running or info or {}).get("pid")
        pid_alive = bool(pid and is_pid_alive(int(pid)))

        if running is None and not pid_alive:
            stop_executor(data_dir=data_dir, force=False)
            if use_json:
                _print_json(
                    {
                        "status": "ok",
                        "stopped": False,
                        "running": False,
                        "message": "Executor is not running.",
                    }
                )
            else:
                print("Executor is not running.", flush=True)
            return 0

        stopped = stop_executor(
            data_dir=data_dir, force=bool(args.force), timeout=float(args.timeout)
        )
        if not stopped:
            if read_executor_info(data_dir=data_dir) is None:
                msg = f"Executor is not running (removed stale executor.json for PID {pid})."
                if use_json:
                    _print_json(
                        {
                            "status": "ok",
                            "stopped": False,
                            "running": False,
                            "message": msg,
                        }
                    )
                else:
                    print(msg, flush=True)
                return 0
            retry_hint = "" if args.force else " Retry with --force."
            raise RuntimeError(
                f"Executor (PID {pid}) did not stop within {args.timeout}s.{retry_hint}"
            )
        if use_json:
            _print_json(
                {
                    "status": "ok",
                    "stopped": True,
                    "running": False,
                    "executor_pid": pid,
                }
            )
        else:
            print(f"Executor stopped (PID {pid}).", flush=True)
        return 0

    raise ValueError(f"Unknown executor subcommand: {sub!r}")


def _handle_accounts(args: argparse.Namespace, data_dir: Optional[str], use_json: bool) -> int:
    sub = args.subcommand
    if not sub:
        raise ValueError("Missing accounts action. Expected one of: list, add, attach, detach.")

    with ExecutorClient(data_dir=data_dir, client_name="cli", auto_start=True) as client:
        if sub == "list":
            sessions = client.list_sessions().get("sessions", [])
            lobbies = client.list_saved_accounts().get("lobbies", [])
            if use_json:
                _print_json({"status": "ok", "sessions": sessions, "lobbies": lobbies})
                return 0

            print("Active sessions:", flush=True)
            if not sessions:
                print("  (none)", flush=True)
            else:
                rows = []
                for s in sessions:
                    world_str = f"s{s.get('mundo', '')}-{s.get('servidor', '')}"
                    word = s.get("word") or ""
                    if word and word.lower() != world_str.lower():
                        world_str = f"{world_str} ({word})"
                    proxy_info = s.get("proxy") or {}
                    proxy_str = "yes" if proxy_info.get("set") else "no"
                    rows.append(
                        [
                            str(s.get("username", "")),
                            world_str,
                            str(s.get("email") or "default_user"),
                            str(s.get("state", "active")),
                            str(s.get("task_count", 0)),
                            proxy_str,
                        ]
                    )
                print(
                    _format_table(
                        ["PLAYER", "WORLD", "EMAIL", "STATE", "TASKS", "PROXY"], rows
                    ),
                    flush=True,
                )

            print("\nSaved accounts:", flush=True)
            if not lobbies:
                print("  (none)", flush=True)
            else:
                for lobby in lobbies:
                    email_label = lobby.get("email") or "default_user"
                    token_tag = " [token]" if lobby.get("has_lobby_token") else ""
                    print(f"  {email_label}{token_tag}", flush=True)
                    accs = lobby.get("accounts") or []
                    if not accs:
                        print("    (no saved worlds yet)", flush=True)
                    else:
                        for acc in accs:
                            tag = " [attached]" if acc.get("attached") else ""
                            print(
                                f"    - {acc.get('username', '')} "
                                f"(s{acc.get('mundo', '')}-{acc.get('servidor', '')}){tag}",
                                flush=True,
                            )
            return 0

        if sub == "add":
            proxy = None
            if args.proxy is not None:
                from ikabot.function.proxyConf import invalid_proxy_url, proxy_conf

                error = invalid_proxy_url(args.proxy)
                if error:
                    raise ValueError(f"--proxy: {error}")
                proxy = proxy_conf(args.proxy) or {}
            tok_res = client.login_with_token(
                gf_token=args.token, email=args.email, **({} if proxy is None else {"proxy": proxy})
            )
            resolved_email = tok_res.get("email", "")
            accounts = list(tok_res.get("accounts") or [])

            has_filter = any([args.world, args.server, args.player])
            attached: List[Dict[str, Any]] = []
            errors: List[Dict[str, Any]] = []

            if args.attach_all or has_filter:
                matched = (
                    [
                        acc
                        for acc in accounts
                        if _lobby_account_matches(
                            acc, world=args.world, server=args.server, player=args.player
                        )
                    ]
                    if has_filter
                    else list(accounts)
                )
                if has_filter and not matched:
                    avail = ", ".join(
                        f"s{a['mundo']}-{a['servidor']} ({a.get('word', '')}) - {a['name']}"
                        for a in accounts
                    )
                    raise ValueError(
                        f"No account in lobby '{resolved_email}' matched filter. "
                        f"Available: {avail or 'none'}"
                    )
                if not args.attach_all and len(matched) > 1:
                    avail = ", ".join(
                        f"s{a['mundo']}-{a['servidor']} ({a.get('word', '')}) - {a['name']}"
                        for a in matched
                    )
                    raise ValueError(
                        f"Multiple accounts in lobby '{resolved_email}' matched; "
                        f"specify --world/--server/--player or pass --attach-all. Matched: {avail}"
                    )

                attached_keys = set()
                for acc in matched:
                    try:
                        summary = client.attach_session(
                            email=resolved_email,
                            world=f"s{acc['mundo']}-{acc['servidor']}",
                            server=acc["servidor"],
                            player=acc["name"],
                            account_id=acc.get("account_id"),
                        )
                        attached.append(summary)
                        if isinstance(summary.get("account_key"), list):
                            attached_keys.add(tuple(summary["account_key"]))
                    except Exception as exc:
                        if not args.attach_all:
                            raise
                        errors.append(
                            {
                                "account": f"{acc.get('name', '')} (s{acc.get('mundo', '')}-{acc.get('servidor', '')})",
                                "error": str(exc),
                            }
                        )
                for acc in accounts:
                    ak = acc.get("account_key")
                    if isinstance(ak, list) and tuple(ak) in attached_keys:
                        acc["attached"] = True

            payload: Dict[str, Any] = {
                "status": "ok" if not errors else "error",
                "email": resolved_email,
                "lobby_user_id": tok_res.get("lobby_user_id"),
                "accounts": accounts,
                "attached": attached,
            }
            if errors:
                payload["errors"] = errors

            if use_json:
                _print_json(payload)
            else:
                print(
                    f"Added lobby '{resolved_email}' ({len(accounts)} game account(s) found).",
                    flush=True,
                )
                for acc in accounts:
                    tag = " [attached]" if acc.get("attached") else ""
                    print(
                        f"  - {acc.get('name', '')} "
                        f"(s{acc.get('mundo', '')}-{acc.get('servidor', '')}, {acc.get('word', '')}){tag}",
                        flush=True,
                    )
                if attached:
                    print(f"Attached {len(attached)} session(s).", flush=True)
                elif accounts and not errors:
                    print(
                        "Tip: pass --attach-all or --world/--player (or run 'ikabot accounts attach') to attach.",
                        flush=True,
                    )
                for err in errors:
                    print(
                        f"Error attaching {err['account']}: {err['error']}",
                        file=sys.stderr,
                        flush=True,
                    )
            return 0 if not errors else 1

        if sub == "attach":
            summary = client.attach_session(
                email=args.email,
                world=args.world,
                server=args.server,
                player=args.player,
                account_id=args.account_id,
            )
            if use_json:
                _print_json({"status": "ok", **summary})
            else:
                email_part = f" [{summary['email']}]" if summary.get("email") else ""
                print(
                    f"Attached {summary.get('username', '')} "
                    f"(s{summary.get('mundo', '')}-{summary.get('servidor', '')}, "
                    f"{summary.get('word', '')}){email_part}.",
                    flush=True,
                )
            return 0

        if sub == "detach":
            sessions = client.list_sessions().get("sessions", [])
            matches = [
                s
                for s in sessions
                if _session_summary_matches(
                    s,
                    email=args.email,
                    world=args.world,
                    server=args.server,
                    player=args.player,
                )
            ]
            if not matches:
                raise ValueError(
                    f"No active session matches world={args.world!r}, player={args.player!r}"
                    + (f", email={args.email!r}" if args.email else "")
                    + (f", server={args.server!r}" if args.server else "")
                    + "."
                )
            if len(matches) > 1:
                avail = ", ".join(_format_account_key(s["account_key"]) for s in matches)
                raise ValueError(
                    f"Multiple active sessions match; specify --email and/or --server. Matched: {avail}"
                )
            target = matches[0]
            res = client.detach_session(
                target["account_key"], stop_tasks=bool(args.stop_tasks)
            )
            if use_json:
                _print_json({"status": "ok", **res})
            else:
                stopped = res.get("stopped_tasks") or []
                suffix = (
                    f" Stopped {len(stopped)} task(s): {', '.join(str(t) for t in stopped)}."
                    if stopped
                    else ""
                )
                print(
                    f"Detached {target.get('username', '')} "
                    f"(s{target.get('mundo', '')}-{target.get('servidor', '')}).{suffix}",
                    flush=True,
                )
            return 0

    raise ValueError(f"Unknown accounts subcommand: {sub!r}")


def _log_record_matches(
    rec: Dict[str, Any],
    *,
    email: Optional[str] = None,
    player: Optional[str] = None,
    task_id: Optional[int] = None,
) -> bool:
    if task_id is not None:
        rec_tid = rec.get("task_id")
        try:
            if rec_tid is None or int(rec_tid) != int(task_id):
                return False
        except (TypeError, ValueError):
            return False

    ak = rec.get("account_key")
    if player and str(player).strip():
        want_player = str(player).strip().lower()
        rec_player = (rec.get("player") or "").strip().lower()
        ak_player = (
            str(ak[1]).strip().lower()
            if isinstance(ak, (list, tuple)) and len(ak) >= 2 and ak[1]
            else ""
        )
        if want_player not in (rec_player, ak_player):
            return False

    if email and str(email).strip():
        want_email = str(email).strip().lower()
        if not isinstance(ak, (list, tuple)) or len(ak) < 1:
            return False
        rec_email = str(ak[0] or "").strip().lower()
        if want_email == "default_user":
            if rec_email != "":
                return False
        elif rec_email != want_email:
            return False

    return True


async def _follow_logs_async(
    *,
    data_dir: Optional[str],
    tail: int,
    use_json: bool,
    email: Optional[str] = None,
    player: Optional[str] = None,
    task_id: Optional[int] = None,
) -> None:
    has_filter = any(v is not None for v in (email, player, task_id))
    async with AsyncExecutorClient(
        data_dir=data_dir, client_name="cli-logs", auto_start=True
    ) as client:
        await client.subscribe(
            events=["log_record", "executor_stopping"], include_logs=True
        )
        initial = await client.get_logs(limit=None if has_filter else tail)
        records = initial.get("records") or []
        if has_filter:
            records = [
                r
                for r in records
                if _log_record_matches(r, email=email, player=player, task_id=task_id)
            ]
            records = records[-tail:] if tail > 0 else []

        seen: deque = deque(maxlen=512)
        seen_set = set()

        def _emit(rec: Dict[str, Any]) -> None:
            key = (rec.get("ts"), rec.get("message") or rec.get("raw_message"))
            if key in seen_set:
                return
            if len(seen) == seen.maxlen:
                oldest = seen.popleft()
                seen_set.discard(oldest)
            seen.append(key)
            seen_set.add(key)
            if use_json:
                _print_json(rec)
            else:
                print(rec.get("message") or rec.get("raw_message", ""), flush=True)

        for rec in records:
            _emit(rec)

        async for ev in client.events():
            ev_name = ev.get("event")
            if ev_name == "executor_stopping":
                break
            if ev_name == "log_record":
                data = ev.get("data")
                if isinstance(data, dict) and (
                    not has_filter
                    or _log_record_matches(
                        data, email=email, player=player, task_id=task_id
                    )
                ):
                    _emit(data)


def _handle_tasks(args: argparse.Namespace, data_dir: Optional[str], use_json: bool) -> int:
    sub = args.subcommand
    if not sub:
        raise ValueError("Missing tasks action. Expected one of: list, stop, info, logs.")

    if sub == "logs":
        if args.tail < 0:
            raise ValueError("--tail must be >= 0.")
        log_email = getattr(args, "email", None)
        log_player = getattr(args, "player", None)
        log_task_id = getattr(args, "task_id", None)
        has_filter = any(v is not None for v in (log_email, log_player, log_task_id))
        if args.follow:
            try:
                asyncio.run(
                    _follow_logs_async(
                        data_dir=data_dir,
                        tail=args.tail,
                        use_json=use_json,
                        email=log_email,
                        player=log_player,
                        task_id=log_task_id,
                    )
                )
            except KeyboardInterrupt:
                pass
            return 0

        with ExecutorClient(data_dir=data_dir, client_name="cli", auto_start=True) as client:
            res = client.get_logs(limit=None if has_filter else args.tail)
        records = res.get("records") or []
        if has_filter:
            records = [
                r
                for r in records
                if _log_record_matches(
                    r, email=log_email, player=log_player, task_id=log_task_id
                )
            ]
            records = records[-args.tail:] if args.tail > 0 else []
        if use_json:
            _print_json(
                {
                    "status": "ok",
                    "records": records,
                    "log_file": res.get("log_file", ""),
                }
            )
        else:
            if not records:
                print("No log records.", flush=True)
            else:
                for rec in records:
                    print(rec.get("message") or rec.get("raw_message", ""), flush=True)
        return 0

    with ExecutorClient(data_dir=data_dir, client_name="cli", auto_start=True) as client:
        if sub == "list":
            res = client.list_tasks(
                email=args.email,
                world=args.world,
                server=args.server,
                player=args.player,
                include_finished=bool(args.all),
            )
            tasks = res.get("tasks") or []
            if use_json:
                _print_json({"status": "ok", "tasks": tasks})
                return 0
            if not tasks:
                print("No tasks found." if args.all else "No running tasks.", flush=True)
                return 0
            rows = []
            for t in tasks:
                rows.append(
                    [
                        str(t.get("task_id", "")),
                        _format_account_key(t.get("account_key") or []),
                        str(t.get("action", "")),
                        str(t.get("state", "")),
                        _format_timestamp(t.get("date")),
                        str(t.get("status", "")),
                    ]
                )
            print(
                _format_table(
                    ["ID", "ACCOUNT", "TASK", "STATE", "STARTED", "STATUS"], rows
                ),
                flush=True,
            )
            return 0

        if sub == "stop":
            if args.task_id is not None and args.all:
                raise ValueError("Cannot specify both <task_id> and --all.")
            if args.task_id is None and not args.all:
                raise ValueError("Specify <task_id> or --all.")

            has_filter = any([args.email, args.world, args.server, args.player])

            if args.task_id is not None:
                if has_filter:
                    matching = client.list_tasks(
                        email=args.email,
                        world=args.world,
                        server=args.server,
                        player=args.player,
                        include_finished=True,
                    ).get("tasks", [])
                    if not any(t.get("task_id") == args.task_id for t in matching):
                        raise ValueError(
                            f"Task {args.task_id} does not match the specified account filter."
                        )
                res = client.stop_task(task_id=args.task_id)
                stopped = list(res.get("stopped") or [])
                if not stopped:
                    # Verify task exists (raises RPCError NOT_FOUND if nonexistent)
                    task_info = client.get_task(args.task_id).get("task") or {}
                    state = task_info.get("state", "stopped")
                    if use_json:
                        _print_json(
                            {
                                "status": "ok",
                                "stopped": [],
                                "message": f"Task {args.task_id} is not running (state: {state}).",
                            }
                        )
                    else:
                        print(
                            f"Task {args.task_id} is not running (state: {state}).",
                            flush=True,
                        )
                    return 0
            else:
                if not has_filter:
                    stopped = list(client.stop_task(all=True).get("stopped") or [])
                else:
                    matching = client.list_tasks(
                        email=args.email,
                        world=args.world,
                        server=args.server,
                        player=args.player,
                        include_finished=False,
                    ).get("tasks", [])
                    stopped = []
                    for t in matching:
                        r = client.stop_task(task_id=t["task_id"])
                        stopped.extend(r.get("stopped") or [])

            if use_json:
                _print_json({"status": "ok", "stopped": stopped})
            else:
                if stopped:
                    print(
                        f"Stopped task(s): {', '.join(str(tid) for tid in stopped)}.",
                        flush=True,
                    )
                else:
                    print("No running tasks matched.", flush=True)
            return 0

        if sub == "info":
            res = client.get_task(args.task_id)
            task = res.get("task") or {}
            if use_json:
                _print_json({"status": "ok", "task": task})
                return 0
            print(f"Task ID:  {task.get('task_id')}", flush=True)
            print(f"Action:   {task.get('action')}", flush=True)
            print(f"Account:  {_format_account_key(task.get('account_key') or [])}", flush=True)
            print(f"State:    {task.get('state')}", flush=True)
            print(f"Kind:     {task.get('kind')}", flush=True)
            if task.get("os_pid") is not None:
                print(f"OS PID:   {task.get('os_pid')}", flush=True)
            print(f"Status:   {task.get('status')}", flush=True)
            print(f"Started:  {_format_timestamp(task.get('date'))}", flush=True)
            if task.get("finished_at") is not None:
                print(f"Finished: {_format_timestamp(task.get('finished_at'))}", flush=True)
            if task.get("info"):
                print(f"Info:     {task.get('info')}", flush=True)
            if task.get("error"):
                print(f"Error:    {task.get('error')}", flush=True)
            if task.get("config") is not None:
                print(
                    f"Config:   {json.dumps(task.get('config'), ensure_ascii=False)}",
                    flush=True,
                )
            return 0

    raise ValueError(f"Unknown tasks subcommand: {sub!r}")


def _run_subcommand(argv: Sequence[str]) -> int:
    use_json = "--json" in argv
    parser = _build_subcommand_parser()
    try:
        args = parser.parse_args(list(argv))
        use_json = bool(getattr(args, "json", False))
        data_dir = getattr(args, "data_dir", None)
        cmd = args.command
        if cmd == "executor":
            return _handle_executor(args, data_dir, use_json)
        if cmd in ("accounts", "sessions"):
            return _handle_accounts(args, data_dir, use_json)
        if cmd == "tasks":
            return _handle_tasks(args, data_dir, use_json)
        raise ValueError(f"Unknown command: {cmd!r}")
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0
    except Exception as exc:
        if use_json:
            payload: Dict[str, Any] = {"status": "error", "error": str(exc)}
            if isinstance(exc, RPCError):
                payload["code"] = exc.code
            _print_json(payload)
        else:
            print(f"Error: {exc}", file=sys.stderr, flush=True)
        return 1


# ---------------------------------------------------------------------------
# Legacy flag-mode handler (--task, --config, --batch, --cities)
# ---------------------------------------------------------------------------

def _run_legacy_flags(argv: Sequence[str]) -> int:
    if "-h" in argv or "--help" in argv:
        parser = build_cli_parser()
        parser.print_help()
        return 0

    try:
        args, config_dict = parse_cli_args(argv)
        account_flags = {
            "email": args.email,
            "world": args.world,
            "server": args.server,
            "player": args.player,
        }
        if args.cities:
            requests = [dict(account_flags, action="list_cities")]
        elif args.batch is not None:
            requests = parse_batch_arg(args.batch, overrides=account_flags)
        else:
            requests = [
                dict(
                    account_flags,
                    action="start_task",
                    task=args.task,
                    config=config_dict,
                )
            ]
    except Exception as exc:
        _print_json({"status": "error", "error": str(exc)})
        return 1

    try:
        responses: List[Dict[str, Any]] = []
        with ExecutorClient(
            data_dir=args.data_dir, client_name="cli", auto_start=True
        ) as client:
            for req in requests:
                action = req["action"]
                try:
                    if action == "list_cities":
                        res = client.list_cities(
                            email=req.get("email"),
                            world=req.get("world"),
                            server=req.get("server"),
                            player=req.get("player"),
                        )
                        responses.append(
                            {
                                "status": "ok",
                                "email": res.get("email", ""),
                                "world": res.get("world", ""),
                                "username": res.get("username", ""),
                                "account_key": res.get("account_key"),
                                "cities": res.get("cities", []),
                            }
                        )
                    elif action == "start_task":
                        res = client.start_task(
                            task=req["task"],
                            config=req.get("config") or {},
                            email=req.get("email"),
                            world=req.get("world"),
                            server=req.get("server"),
                            player=req.get("player"),
                        )
                        task_id = res["task_id"]
                        executor_pid = res["executor_pid"]
                        responses.append(
                            {
                                "status": "ok",
                                "task_id": task_id,
                                "pid": res.get("pid", task_id),
                                "executor_pid": executor_pid,
                                "host_pid": executor_pid,
                                "task": res["task"],
                                "email": res.get("email", ""),
                                "world": res.get("world", ""),
                                "username": res.get("username", ""),
                                "account_key": res.get("account_key"),
                            }
                        )
                    else:
                        responses.append(
                            {"status": "error", "error": f"Unknown action: {action!r}"}
                        )
                except Exception as exc:
                    err_resp: Dict[str, Any] = {"status": "error", "error": str(exc)}
                    if req.get("task"):
                        err_resp["task"] = req["task"]
                    responses.append(err_resp)
    except Exception as exc:
        _print_json({"status": "error", "error": str(exc)})
        return 1

    output: Any = responses if args.batch is not None else responses[0]
    _print_json(output)
    all_ok = all(r.get("status") == "ok" for r in responses)
    return 0 if all_ok else 1


# ---------------------------------------------------------------------------
# Frozen public entrypoints
# ---------------------------------------------------------------------------

def _run_legacy_child_cli(argv: Sequence[str]) -> int:
    """Internal CLI entrypoint for frozen PyInstaller legacy custom-module children."""
    parser = _CliArgumentParser(prog="ikabot _legacy-child", add_help=False)
    parser.add_argument("--bootstrap-port", type=int, required=True)
    try:
        args = parser.parse_args(list(argv))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr, flush=True)
        return 2
    from ikabot.executor.legacy_adapter import _main_bootstrap

    return _main_bootstrap(args.bootstrap_port)


def run_cli(argv: Sequence[str]) -> int:
    """Execute a CLI command (passed without program name, i.e. ``sys.argv[1:]``)
    and return exit code ``0`` or ``1``. Never calls ``os._exit(...)``.
    """
    args_list = list(argv)
    if args_list and args_list[0] == "_legacy-child":
        return _run_legacy_child_cli(args_list[1:])

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError, OSError):
        pass

    if _leading_subcommand(args_list) is not None:
        return _run_subcommand(args_list)
    return _run_legacy_flags(args_list)


def run_cli_task(argv: Sequence[str]) -> None:
    """Backwards-compatible wrapper calling ``sys.exit(run_cli(argv))``."""
    sys.exit(run_cli(argv))

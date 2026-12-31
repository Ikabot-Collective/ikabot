#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Isolated adapter for running custom Ikabot modules under the asyncio Executor.

Handles two custom-module styles:
1. Modern ``@configurator`` / ``@task`` modules: run the configurator directly
   (``event=None``), strip ``"session"``, and submit to the Executor via
   ``client.start_task(..., custom_path=filepath, action_label="lcm_" + name)``.
2. Legacy raw multiprocessing modules (``def mod(session, event, stdin_fd,
   predetermined_input)``): spawn an isolated subprocess that connects back to
   the Executor with ``SyncProxySession``, registers its OS PID via
   ``register_legacy_task``, forwards status/info updates via
   ``update_legacy_task``, and detaches from the terminal (``os.setsid()`` on
   POSIX) after ``event.set()``. ``@configurator`` modules written before asyncio
   (they call the helpers that are async now without ``await``) run this way too.
"""

import argparse
import asyncio
import contextlib
from contextvars import ContextVar
import ctypes
import functools
import importlib
import importlib.util
import inspect
import json
import multiprocessing
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ikabot import config
from ikabot.client import AsyncExecutorClient, ExecutorClient, SyncProxySession
from ikabot.executor.context import (
    current_account_key,
    current_player,
    current_task_id,
    current_task_manager,
)
from ikabot.executor.protocol import (
    IKABOT_EXECUTOR_DIR_ENV,
    account_key_to_list,
    read_executor_info,
    session_account_key,
    sync_read_message,
    sync_write_message,
    track_child_process,
)
from ikabot.helpers.decorators import _TASK_REGISTRY
from ikabot.helpers.logging import getLogger, setLoggedInPlayer

logger = getLogger(__name__)

_BOOTSTRAP_TOKEN_ENV = "IKABOT_LEGACY_BOOTSTRAP_TOKEN"

_LEGACY_CHILDREN_LOCK = threading.Lock()
_LEGACY_CHILDREN: Dict[int, subprocess.Popen] = {}


def _track_legacy_child(proc: subprocess.Popen) -> None:
    """Track a spawned legacy custom-module ``Popen`` handle and reap it in the
    background as soon as it exits so POSIX never accumulates ``<defunct>`` zombies.
    """
    track_child_process(proc)
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return

    with _LEGACY_CHILDREN_LOCK:
        _LEGACY_CHILDREN[proc.pid] = proc

    def _wait_and_reap(p: subprocess.Popen) -> None:
        try:
            p.wait()
        except Exception:
            pass
        finally:
            with _LEGACY_CHILDREN_LOCK:
                if _LEGACY_CHILDREN.get(p.pid) is p:
                    _LEGACY_CHILDREN.pop(p.pid, None)

    reaper = threading.Thread(
        target=_wait_and_reap,
        args=(proc,),
        name=f"ikabot-legacy-reap-{proc.pid}",
        daemon=True,
    )
    reaper.start()


def reap_legacy_children() -> List[int]:
    """Poll all tracked legacy child processes and return PIDs that have exited."""
    reaped: List[int] = []
    with _LEGACY_CHILDREN_LOCK:
        items = list(_LEGACY_CHILDREN.items())
    for pid, proc in items:
        try:
            if proc.poll() is not None:
                with _LEGACY_CHILDREN_LOCK:
                    if _LEGACY_CHILDREN.get(pid) is proc:
                        _LEGACY_CHILDREN.pop(pid, None)
                reaped.append(pid)
        except Exception:
            with _LEGACY_CHILDREN_LOCK:
                if _LEGACY_CHILDREN.get(pid) is proc:
                    _LEGACY_CHILDREN.pop(pid, None)
            reaped.append(pid)
    return reaped

# Phase 3 hook: guards sync wrappers around async I/O helpers inside the
# isolated legacy subprocess so nested async helper calls do not recurse.
_in_legacy_async: ContextVar[bool] = ContextVar("ikabot_in_legacy_async", default=False)

_LEGACY_ASYNC_HELPER_TARGETS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("ikabot.helpers.varios", ("wait", "async_wait", "getCurrentCityId")),
    (
        "ikabot.helpers.naval",
        (
            "getAvailableShips",
            "getTotalShips",
            "getAvailableFreighters",
            "getTotalFreighters",
        ),
    ),
    ("ikabot.helpers.market", ("getCommercialCities", "getMarketHtml", "getGold")),
    ("ikabot.helpers.resources", ("getProductionPerHour",)),
    ("ikabot.helpers.getJson", ("getInventory", "getInventoryItem")),
    (
        "ikabot.helpers.planRoutes",
        (
            "sendGoods",
            "executeRoutes",
            "splitCargoBetweenFleets",
            "getMinimumWaitingTime",
            "waitForArrival",
        ),
    ),
    ("ikabot.helpers.taskConfig", ("getCityById", "requireOwnCity")),
    ("ikabot.helpers.apiComm", ("getNewBlackBoxToken", "getPiratesCaptchaSolution")),
    (
        "ikabot.helpers.botComm",
        (
            "sendToBot",
            "sendToBotDebug",
            "sendToDiscord",
            "getUserResponse",
            "checkTelegramData",
            "updateTelegramData",
            "updateDiscordData",
        ),
    ),
    (
        "ikabot.helpers.pedirInfo",
        (
            "getIdsOfCities",
            "getIslandsIds",
            "getShipCapacity",
            "chooseCity",
            "chooseForeignCity",
            "ignoreCities",
        ),
    ),
    ("ikabot.web.session", ("normal_get",)),
)


def _unwrap_legacy_arg(value: Any) -> Any:
    if isinstance(value, SyncProxySession):
        in_main = threading.current_thread() is threading.main_thread()
        async_proxy = getattr(value, "_async_proxy" if in_main else "_thread_async_proxy", None)
        if async_proxy is not None:
            async_proxy.padre = getattr(value, "padre", False)
            return async_proxy
    return value


def _make_legacy_sync_shim(
    orig_async_fn: Any,
    loop: asyncio.AbstractEventLoop,
    thread_loop: Optional[asyncio.AbstractEventLoop] = None,
) -> Any:
    @functools.wraps(orig_async_fn)
    def _shimmed(*args: Any, **kwargs: Any) -> Any:
        if _in_legacy_async.get():
            return orig_async_fn(*args, **kwargs)

        unwrapped_args = tuple(_unwrap_legacy_arg(a) for a in args)
        unwrapped_kwargs = {k: _unwrap_legacy_arg(v) for k, v in kwargs.items()}

        async def _invoke():
            tok = _in_legacy_async.set(True)
            try:
                return await orig_async_fn(*unwrapped_args, **unwrapped_kwargs)
            finally:
                _in_legacy_async.reset(tok)

        if thread_loop is None or threading.current_thread() is threading.main_thread():
            return loop.run_until_complete(_invoke())
        # threads of the module share a second loop, so a long wait does not stop the others
        return asyncio.run_coroutine_threadsafe(_invoke(), thread_loop).result()

    _shimmed._legacy_shim_wrapped = orig_async_fn
    return _shimmed


def _install_legacy_async_shims(
    loop: asyncio.AbstractEventLoop,
    thread_loop: Optional[asyncio.AbstractEventLoop] = None,
) -> None:
    """Install sync wrappers around the 10 migrated async I/O helper modules.

    Called ONLY inside the isolated legacy custom-module subprocess so old raw
    sync custom modules calling ``getIdsOfCities``, ``executeRoutes``, ``wait``,
    ``sendToBot``, etc. continue working with zero duplicated helper code.
    """
    for mod_path, func_names in _LEGACY_ASYNC_HELPER_TARGETS:
        mod = importlib.import_module(mod_path)
        for fname in func_names:
            fn = getattr(mod, fname, None)
            if fn is None:
                continue
            orig = getattr(fn, "_legacy_shim_wrapped", fn)
            if inspect.iscoroutinefunction(orig):
                setattr(mod, fname, _make_legacy_sync_shim(orig, loop, thread_loop))


def _async_helpers_in(mod: Any) -> Dict[str, Any]:
    """Async ikabot functions that a module written before asyncio calls as sync ones.
    Empty when the module has async functions of its own: it was written for them.
    """
    found: Dict[str, Any] = {}
    for name, value in vars(mod).items():
        if inspect.iscoroutinefunction(value):
            origin = getattr(value, "__module__", None) or ""
            if origin == mod.__name__:
                return {}
            if origin.startswith("ikabot."):
                found[name] = value
    return found


def _load_module_file(filepath: str, module_name: Optional[str] = None) -> Tuple[str, Any]:
    abs_path = os.path.abspath(filepath)
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Custom module file not found: {abs_path}")
    mod_name = module_name or os.path.splitext(os.path.basename(abs_path))[0]
    spec = importlib.util.spec_from_file_location(mod_name, abs_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load custom module from: {abs_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod_name, mod


def inspect_custom_module(
    filepath: str, name: Optional[str] = None
) -> Tuple[str, str, Any, Optional[str]]:
    """Load and classify a custom module entry callable.

    Returns ``(kind, mod_name, fn, registered_task_name)`` where ``kind`` is one
    of ``"modern_configurator"``, ``"modern_task"``, or ``"legacy_raw"``.
    """
    abs_path = os.path.abspath(filepath)
    registry_before = dict(_TASK_REGISTRY)
    mod_name, mod = _load_module_file(abs_path, name)
    fn = getattr(mod, mod_name, None)
    if fn is None or not callable(fn):
        raise AttributeError(
            f"Custom module '{abs_path}' does not define callable '{mod_name}'."
        )

    new_keys = [k for k in _TASK_REGISTRY if k not in registry_before]

    def _find_registered_task(preferred: Optional[str]) -> Optional[str]:
        if preferred and preferred in _TASK_REGISTRY:
            return preferred
        if mod_name in _TASK_REGISTRY:
            return mod_name
        if len(new_keys) == 1:
            return new_keys[0]
        for reg_name, reg_fn in _TASK_REGISTRY.items():
            wrapped = getattr(reg_fn, "__wrapped__", reg_fn)
            code = getattr(wrapped, "__code__", None)
            if code is not None and os.path.abspath(code.co_filename) == abs_path:
                return reg_name
        return None

    if getattr(fn, "_is_configurator", False):
        if _async_helpers_in(mod):
            # its @task must not replace the one of ikabot with the same name
            _TASK_REGISTRY.clear()
            _TASK_REGISTRY.update(registry_before)
            return "legacy_raw", mod_name, fn, None
        return "modern_configurator", mod_name, fn, _find_registered_task(
            getattr(fn, "_task_name", None)
        )

    for reg_name, reg_fn in _TASK_REGISTRY.items():
        if fn is reg_fn or fn is getattr(reg_fn, "__wrapped__", None):
            return "modern_task", mod_name, fn, reg_name

    return "legacy_raw", mod_name, fn, None


def _resolve_client_endpoint(session: Any) -> Tuple[str, int, str, Optional[str]]:
    client = getattr(session, "_executor_client", None)
    data_dir = getattr(client, "_data_dir", None) if client is not None else None
    host = getattr(client, "_host", None) if client is not None else None
    port = getattr(client, "_port", None) if client is not None else None
    authkey = getattr(client, "_authkey", None) if client is not None else None
    if not (host and port and authkey):
        info = read_executor_info(data_dir=data_dir)
        if info is None:
            raise ConnectionError("Ikabot Executor is not running (executor.json not found).")
        host = host or info["host"]
        port = port or info["port"]
        authkey = authkey or info["authkey"]
    return (
        str(host),
        int(port),
        str(authkey),
        os.fspath(data_dir) if data_dir is not None else None,
    )


def run_modern_custom_module(
    session: Any,
    filepath: str,
    *,
    name: Optional[str] = None,
    fn: Any = None,
    task_name: Optional[str] = None,
    stdin_fd: Optional[int] = None,
    predetermined_input: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """Run a modern ``@configurator`` / ``@task`` custom module against the Executor."""
    client = getattr(session, "_executor_client", None)
    if client is None:
        raise RuntimeError("Modern custom module submission requires an Executor client.")

    abs_path = os.path.abspath(filepath)
    if fn is None:
        kind, mod_name, fn, resolved_task = inspect_custom_module(abs_path, name)
        if kind == "legacy_raw":
            return spawn_legacy_custom_module(
                session,
                abs_path,
                name=mod_name,
                predetermined_input=predetermined_input,
            )
        task_name = task_name or resolved_task
    else:
        mod_name = name or os.path.splitext(os.path.basename(abs_path))[0]

    action_label = f"lcm_{mod_name}"
    ak = account_key_to_list(session_account_key(session))

    if getattr(fn, "_is_configurator", False):
        result = fn(
            session,
            event=None,
            stdin_fd=stdin_fd,
            predetermined_input=predetermined_input,
        )
        if inspect.isawaitable(result):
            result = asyncio.run(result)
        if result is None or not task_name:
            return {"mode": "modern_config_only", "task_id": None, "action": action_label}
        if not isinstance(result, dict):
            raise ValueError(
                f"Custom configurator '{mod_name}' returned {type(result).__name__}; expected dict or None."
            )
        clean_cfg = json.loads(
            json.dumps({k: v for k, v in result.items() if k != "session"}, default=list)
        )
    else:
        if not task_name:
            raise ValueError(f"Custom module '{mod_name}' has no registered @task.")
        clean_cfg = {}

    resp = client.start_task(
        task=task_name,
        config=clean_cfg,
        account_key=ak,
        custom_path=abs_path,
        action_label=action_label,
    )
    return {
        "mode": "modern_task",
        "blocking": bool(getattr(fn, "_blocking", False)),
        **resp,
    }


@contextlib.contextmanager
def _suspend_tui_screen_ctx():
    """Lazily enter ``suspend_tui_screen()`` when running under an active TUI."""
    try:
        from ikabot.helpers.tui.components import suspend_tui_screen
    except ImportError:
        yield
        return
    with suspend_tui_screen():
        yield


def _terminate_legacy_proc(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1.0)
    except Exception:
        pass


def spawn_legacy_custom_module(
    session: Any,
    filepath: str,
    *,
    name: Optional[str] = None,
    predetermined_input: Optional[List[Any]] = None,
    event_timeout: Optional[float] = None,
    startup_timeout: float = 15.0,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Spawn an isolated subprocess for a legacy raw custom module and wait until
    it signals ``event.set()`` (or exits).
    """
    abs_path = os.path.abspath(filepath)
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Custom module file not found: {abs_path}")

    mod_name = name or os.path.splitext(os.path.basename(abs_path))[0]
    action_label = f"lcm_{mod_name}"
    exec_host, exec_port, exec_authkey, data_dir = _resolve_client_endpoint(session)

    token = secrets.token_hex(16)
    launch_payload = {
        "filepath": abs_path,
        "name": mod_name,
        "action": action_label,
        "account_key": account_key_to_list(session_account_key(session)),
        "word": getattr(session, "word", None),
        "session_host": getattr(session, "host", None),
        "executor_host": exec_host,
        "executor_port": exec_port,
        "executor_authkey": exec_authkey,
        "data_dir": data_dir,
        "predetermined_input": list(predetermined_input) if predetermined_input is not None else [],
    }

    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(1)
    bootstrap_port = srv_sock.getsockname()[1]

    sub_proc: Optional[subprocess.Popen] = None
    try:
        env = os.environ.copy()
        env[_BOOTSTRAP_TOKEN_ENV] = token
        if data_dir is not None:
            env[IKABOT_EXECUTOR_DIR_ENV] = data_dir

        if getattr(sys, "frozen", False):
            # Spawn the frozen binary via our internal CLI entrypoint so the
            # child inherits real terminal stdin/stdout (unlike multiprocessing
            # 'spawn', which unconditionally replaces sys.stdin with os.devnull).
            cmd = [
                sys.executable,
                "_legacy-child",
                "--bootstrap-port",
                str(bootstrap_port),
            ]
        else:
            pkg_root = os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            )
            existing_pypath = env.get("PYTHONPATH", "")
            parts = [p for p in existing_pypath.split(os.pathsep) if p]
            if pkg_root not in parts:
                env["PYTHONPATH"] = os.pathsep.join([pkg_root] + parts)

            cmd = [
                sys.executable,
                "-m",
                "ikabot.executor.legacy_adapter",
                "--bootstrap-port",
                str(bootstrap_port),
            ]

        popen_kwargs: Dict[str, Any] = {"env": env}
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        sub_proc = subprocess.Popen(cmd, **popen_kwargs)
        child_pid = sub_proc.pid
        child_alive = lambda: sub_proc.poll() is None

        # Wait for subprocess to connect to the one-shot bootstrap socket
        srv_sock.settimeout(0.1)
        conn = None
        start_deadline = time.monotonic() + startup_timeout
        while time.monotonic() < start_deadline:
            if cancel_event is not None and cancel_event.is_set():
                _terminate_legacy_proc(sub_proc)
                raise KeyboardInterrupt("Legacy custom module cancelled")
            try:
                conn, _ = srv_sock.accept()
                break
            except socket.timeout:
                if not child_alive():
                    rc = sub_proc.returncode
                    raise RuntimeError(
                        f"Legacy custom module subprocess exited prematurely (code={rc})."
                    )
        if conn is None:
            raise TimeoutError(
                f"Timed out waiting for legacy custom module '{mod_name}' subprocess to connect."
            )

        task_id: Optional[int] = None
        os_pid: Optional[int] = child_pid
        with conn:
            conn.settimeout(5.0)
            rfile = conn.makefile("rb", buffering=0)
            try:
                if cancel_event is not None and cancel_event.is_set():
                    _terminate_legacy_proc(sub_proc)
                    raise KeyboardInterrupt("Legacy custom module cancelled")
                hello = sync_read_message(rfile)
                if not isinstance(hello, dict) or not secrets.compare_digest(
                    str(hello.get("token", "")), token
                ):
                    raise RuntimeError("Invalid handshake token from legacy subprocess.")
                os_pid = int(hello.get("pid") or child_pid or 0) or os_pid
                sync_write_message(conn, launch_payload)

                conn.settimeout(0.2)
                ev_deadline = (
                    time.monotonic() + event_timeout if event_timeout is not None else None
                )
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        _terminate_legacy_proc(sub_proc)
                        raise KeyboardInterrupt("Legacy custom module cancelled")
                    if ev_deadline is not None and time.monotonic() >= ev_deadline:
                        raise TimeoutError(
                            f"Timed out waiting for legacy custom module '{mod_name}' to call event.set()."
                        )
                    try:
                        # rfile cannot be read again after a timeout, so wait on the socket
                        conn.recv(1, socket.MSG_PEEK)
                        msg = sync_read_message(rfile)
                    except socket.timeout:
                        if not child_alive():
                            break
                        continue
                    if msg is None:
                        break
                    mtype = msg.get("type")
                    if mtype == "registered":
                        task_id = int(msg["task_id"])
                        os_pid = int(msg.get("os_pid") or os_pid or 0) or os_pid
                    elif mtype == "event_set":
                        if msg.get("task_id") is not None:
                            task_id = int(msg["task_id"])
                        remaining = msg.get("remaining_input")
                        if isinstance(predetermined_input, list) and isinstance(remaining, list):
                            predetermined_input[:] = remaining
                        break
                    elif mtype == "error":
                        raise RuntimeError(
                            str(msg.get("error") or f"Legacy custom module '{mod_name}' failed.")
                        )
            finally:
                try:
                    rfile.close()
                except Exception:
                    pass

        return {
            "mode": "legacy_process",
            "task_id": task_id,
            "pid": task_id,
            "os_pid": os_pid,
            "action": action_label,
        }
    finally:
        try:
            srv_sock.close()
        except Exception:
            pass
        if sub_proc is not None:
            _track_legacy_child(sub_proc)


def run_custom_module(
    session: Any,
    filepath: str,
    *,
    name: Optional[str] = None,
    stdin_fd: Optional[int] = None,
    predetermined_input: Optional[List[Any]] = None,
    event_timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Inspect a custom module and run it via the Executor (modern) or isolated
    legacy subprocess (raw ``(session, event, stdin_fd, predetermined_input)``).
    """
    kind, mod_name, fn, task_name = inspect_custom_module(filepath, name)
    if kind in ("modern_configurator", "modern_task"):
        return run_modern_custom_module(
            session,
            filepath,
            name=mod_name,
            fn=fn,
            task_name=task_name,
            stdin_fd=stdin_fd,
            predetermined_input=predetermined_input,
        )
    return spawn_legacy_custom_module(
        session,
        filepath,
        name=mod_name,
        predetermined_input=predetermined_input,
        event_timeout=event_timeout,
    )


async def _run_legacy_custom_module_cancellable(
    session: Any,
    filepath: str,
    *,
    name: Optional[str] = None,
    predetermined_input: Optional[List[Any]] = None,
    event_timeout: Optional[float] = None,
) -> Dict[str, Any]:
    cancel_event = threading.Event()
    with _suspend_tui_screen_ctx():
        fut = asyncio.ensure_future(
            asyncio.to_thread(
                spawn_legacy_custom_module,
                session,
                filepath,
                name=name,
                predetermined_input=predetermined_input,
                event_timeout=event_timeout,
                cancel_event=cancel_event,
            )
        )
        try:
            return await fut
        except asyncio.CancelledError:
            cancel_event.set()
            try:
                await asyncio.wait_for(asyncio.shield(fut), timeout=2.0)
            except BaseException:
                pass
            raise


async def run_modern_custom_module_async(
    session: Any,
    filepath: str,
    *,
    name: Optional[str] = None,
    fn: Any = None,
    task_name: Optional[str] = None,
    stdin_fd: Optional[int] = None,
    predetermined_input: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """Async counterpart to :func:`run_modern_custom_module` for ``AsyncProxySession``
    / ``AsyncExecutorClient`` callers (e.g. TUI ``loadCustomModule``).
    """
    client = getattr(session, "_executor_client", None)
    if client is None:
        raise RuntimeError("Modern custom module submission requires an Executor client.")

    abs_path = os.path.abspath(filepath)
    if fn is None:
        kind, mod_name, fn, resolved_task = inspect_custom_module(abs_path, name)
        if kind == "legacy_raw":
            return await _run_legacy_custom_module_cancellable(
                session,
                abs_path,
                name=mod_name,
                predetermined_input=predetermined_input,
            )
        task_name = task_name or resolved_task
    else:
        mod_name = name or os.path.splitext(os.path.basename(abs_path))[0]

    action_label = f"lcm_{mod_name}"
    ak = account_key_to_list(session_account_key(session))

    if getattr(fn, "_is_configurator", False):
        if inspect.iscoroutinefunction(fn):
            result = await fn(
                session,
                event=None,
                stdin_fd=stdin_fd,
                predetermined_input=predetermined_input,
            )
        elif inspect.iscoroutinefunction(getattr(session, "get", None)):
            def _run_sync_cfg():
                exec_host, exec_port, exec_authkey, data_dir = _resolve_client_endpoint(session)
                with ExecutorClient(
                    host=exec_host,
                    port=exec_port,
                    authkey=exec_authkey,
                    data_dir=data_dir,
                    client_name=f"cfg-{mod_name}",
                ) as sync_client:
                    sync_proxy = sync_client.proxy_session(
                        ak,
                        word=getattr(session, "word", None),
                        host=getattr(session, "host", None),
                    )
                    return fn(sync_proxy, None, stdin_fd, predetermined_input)

            cm = (
                contextlib.nullcontext()
                if getattr(fn, "_tui_native", False)
                else _suspend_tui_screen_ctx()
            )
            with cm:
                result = await asyncio.to_thread(_run_sync_cfg)
        else:
            cm = (
                contextlib.nullcontext()
                if getattr(fn, "_tui_native", False)
                else _suspend_tui_screen_ctx()
            )
            with cm:
                result = await asyncio.to_thread(
                    fn,
                    session,
                    None,
                    stdin_fd,
                    predetermined_input,
                )
        if result is None or not task_name:
            return {"mode": "modern_config_only", "task_id": None, "action": action_label}
        if not isinstance(result, dict):
            raise ValueError(
                f"Custom configurator '{mod_name}' returned {type(result).__name__}; expected dict or None."
            )
        clean_cfg = json.loads(
            json.dumps({k: v for k, v in result.items() if k != "session"}, default=list)
        )
    else:
        if not task_name:
            raise ValueError(f"Custom module '{mod_name}' has no registered @task.")
        clean_cfg = {}

    # what the menu needs to start it again in another account
    request = {
        "task": task_name,
        "config": clean_cfg,
        "custom_path": abs_path,
        "action_label": action_label,
    }
    resp = client.start_task(account_key=ak, **request)
    if inspect.isawaitable(resp):
        resp = await resp
    return {
        "mode": "modern_task",
        "blocking": bool(getattr(fn, "_blocking", False)),
        "request": request,
        **resp,
    }


async def run_custom_module_async(
    session: Any,
    filepath: str,
    *,
    name: Optional[str] = None,
    stdin_fd: Optional[int] = None,
    predetermined_input: Optional[List[Any]] = None,
    event_timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Async counterpart to :func:`run_custom_module`."""
    kind, mod_name, fn, task_name = inspect_custom_module(filepath, name)
    if kind in ("modern_configurator", "modern_task"):
        return await run_modern_custom_module_async(
            session,
            filepath,
            name=mod_name,
            fn=fn,
            task_name=task_name,
            stdin_fd=stdin_fd,
            predetermined_input=predetermined_input,
        )
    return await _run_legacy_custom_module_cancellable(
        session,
        filepath,
        name=mod_name,
        predetermined_input=predetermined_input,
        event_timeout=event_timeout,
    )


# ---------------------------------------------------------------------------
# Isolated Legacy Subprocess Runtime
# ---------------------------------------------------------------------------

class _LegacyTaskManagerProxy:
    """Minimal TaskManager facade inside the legacy subprocess so helpers like
    ``setInfoSignal`` forward updates to the Executor.
    """

    def __init__(self, client: ExecutorClient, task_id: int):
        self._client = client
        self._task_id = task_id

    def update_status(self, _task_id: int, status: str) -> None:
        self._client.update_legacy_task(self._task_id, status=str(status))

    def update_info(self, _task_id: int, info: str) -> None:
        self._client.update_legacy_task(self._task_id, info=str(info))

    def list_tasks(self, **kwargs: Any) -> List[Dict[str, Any]]:
        return list(self._client.list_tasks(**kwargs).get("tasks", []))


class _LegacyEvent:
    """multiprocessing.Event-compatible signal passed to legacy custom modules."""

    def __init__(self, on_first_set):
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._on_first_set = on_first_set

    def set(self) -> None:
        with self._lock:
            first = not self._event.is_set()
            self._event.set()
        if first and self._on_first_set is not None:
            self._on_first_set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def clear(self) -> None:
        self._event.clear()

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self._event.wait(timeout=timeout)


def _get_child_stdin_fd() -> int:
    try:
        if sys.stdin is not None:
            fd = sys.stdin.fileno()
            if fd >= 0:
                return os.dup(fd)
    except Exception:
        pass
    return os.open(os.devnull, os.O_RDONLY)


def _has_real_windows_console() -> bool:
    """Return True iff the process has a real attached Windows console handle.

    On Windows ``open(os.devnull).isatty()`` returns ``True`` because ``NUL`` is
    a character device; ``GetConsoleMode`` distinguishes real consoles from NUL
    and pipes.
    """
    if os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        mode = ctypes.c_uint32(0)
        # STD_INPUT_HANDLE = -10, STD_OUTPUT_HANDLE = -11
        for std_id in (-10, -11):
            handle = kernel32.GetStdHandle(std_id)
            if handle and handle not in (-1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                    return True
        return False
    except Exception:
        return False


def _detach_after_event() -> None:
    """Detach the legacy subprocess from the client's controlling terminal once
    interactive configuration finishes (``event.set()``).
    """
    if os.name != "nt":
        try:
            os.setsid()
        except OSError:
            pass
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except (OSError, ValueError):
            pass
        for stream_name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
            stream = getattr(sys, stream_name, None)
            try:
                if stream is not None and stream.isatty():
                    setattr(sys, stream_name, open(os.devnull, mode))
            except Exception:
                pass
    else:
        # Detach from parent console only when attached to a real Windows console,
        # and redirect standard streams to os.devnull so subsequent print()/tracebacks
        # never raise OSError [WinError 6] after FreeConsole().
        try:
            if _has_real_windows_console():
                for stream_name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
                    try:
                        old_stream = getattr(sys, stream_name, None)
                        if mode == "w" and old_stream is not None and hasattr(old_stream, "flush"):
                            try:
                                old_stream.flush()
                            except Exception:
                                pass
                        setattr(sys, stream_name, open(os.devnull, mode, encoding="utf-8", errors="replace"))
                    except Exception:
                        pass
                ctypes.windll.kernel32.FreeConsole()
        except Exception:
            pass


def _run_legacy_child(bootstrap_port: int, token: str) -> int:
    notify_sock: Optional[socket.socket] = None
    client: Optional[ExecutorClient] = None
    async_client: Optional[AsyncExecutorClient] = None
    legacy_loop: Optional[asyncio.AbstractEventLoop] = None
    thread_client: Optional[AsyncExecutorClient] = None
    thread_loop: Optional[asyncio.AbstractEventLoop] = None
    task_id: Optional[int] = None
    cancelled_by_signal = False
    event_sent = False
    ctx_tokens: List[Tuple[Any, Any]] = []

    def _send_notify(msg: Dict[str, Any]) -> None:
        nonlocal notify_sock
        if notify_sock is None:
            return
        try:
            sync_write_message(notify_sock, msg)
        except Exception:
            pass

    def _close_notify() -> None:
        nonlocal notify_sock
        if notify_sock is not None:
            try:
                notify_sock.close()
            except Exception:
                pass
            notify_sock = None

    try:
        notify_sock = socket.create_connection(("127.0.0.1", int(bootstrap_port)), timeout=10.0)
        notify_sock.settimeout(10.0)
        sync_write_message(notify_sock, {"token": token, "pid": os.getpid()})
        rfile = notify_sock.makefile("rb")
        try:
            payload = sync_read_message(rfile)
        finally:
            rfile.close()
        if not isinstance(payload, dict):
            return 1

        legacy_loop = asyncio.new_event_loop()
        thread_loop = asyncio.new_event_loop()
        threading.Thread(target=thread_loop.run_forever, name="ikabot-legacy-loop", daemon=True).start()
        _install_legacy_async_shims(legacy_loop, thread_loop)

        client = ExecutorClient(
            host=payload["executor_host"],
            port=int(payload["executor_port"]),
            authkey=payload["executor_authkey"],
            data_dir=payload.get("data_dir"),
            client_name=f"legacy-{payload['name']}",
        )
        client.connect()

        # thread_client connects the first time a thread of the module uses it
        async_client, thread_client = (
            AsyncExecutorClient(
                host=payload["executor_host"],
                port=int(payload["executor_port"]),
                authkey=payload["executor_authkey"],
                data_dir=payload.get("data_dir"),
                client_name=f"legacy-async-{payload['name']}",
            )
            for _ in range(2)
        )
        legacy_loop.run_until_complete(async_client.connect())

        reg = client.register_legacy_task(
            action=payload["action"],
            account_key=payload["account_key"],
            os_pid=os.getpid(),
        )
        task_id = int(reg["task_id"])
        _send_notify({"type": "registered", "task_id": task_id, "os_pid": os.getpid()})

        proxy_session = client.proxy_session(
            payload["account_key"],
            word=payload.get("word"),
            host=payload.get("session_host"),
            task_id=task_id,
        )
        async_proxy, thread_async_proxy = (
            aclient.proxy_session(
                payload["account_key"],
                word=payload.get("word"),
                host=payload.get("session_host"),
                task_id=task_id,
            )
            for aclient in (async_client, thread_client)
        )
        # Keep setStatus synchronous on async_proxy inside legacy subprocesses
        # (matching AsyncSession.setStatus used by executeRoutes and other helpers).
        async_proxy.setStatus = proxy_session.setStatus
        thread_async_proxy.setStatus = proxy_session.setStatus
        proxy_session._async_proxy = async_proxy
        proxy_session._thread_async_proxy = thread_async_proxy

        ctx_tokens.append((current_task_id, current_task_id.set(task_id)))
        ctx_tokens.append((current_player, current_player.set(proxy_session.username)))
        ctx_tokens.append((current_account_key, current_account_key.set(proxy_session.account_key)))
        ctx_tokens.append(
            (current_task_manager, current_task_manager.set(_LegacyTaskManagerProxy(client, task_id)))
        )
        setLoggedInPlayer(proxy_session.username)

        config.predetermined_input = list(payload.get("predetermined_input") or [])

        def _on_sigterm(_signum, _frame):
            nonlocal cancelled_by_signal
            # Never perform socket RPC inside a signal handler (non-reentrant);
            # set the cancel flag and let except SystemExit / finally clean up.
            cancelled_by_signal = True
            raise SystemExit(0)

        try:
            signal.signal(signal.SIGTERM, _on_sigterm)
        except (OSError, ValueError):
            pass

        def _on_event_set() -> None:
            nonlocal event_sent
            if getattr(fn, "_is_configurator", False) and isinstance(sys.exc_info()[1], Exception):
                # @configurator sets the event before raising: let the error reach the menu
                return
            event_sent = True
            _send_notify(
                {
                    "type": "event_set",
                    "task_id": task_id,
                    "remaining_input": list(config.predetermined_input),
                }
            )
            _close_notify()
            _detach_after_event()

        legacy_event = _LegacyEvent(_on_event_set)
        stdin_fd = _get_child_stdin_fd()

        mod_name, mod = _load_module_file(payload["filepath"], payload["name"])
        for helper_name, helper in _async_helpers_in(mod).items():
            setattr(mod, helper_name, _make_legacy_sync_shim(helper, legacy_loop, thread_loop))
        fn = getattr(mod, mod_name)
        fn(proxy_session, legacy_event, stdin_fd, config.predetermined_input)

        if not event_sent:
            legacy_event.set()
        if not cancelled_by_signal:
            client.update_legacy_task(task_id, state="finished")
        return 0
    except SystemExit as exc:
        if not event_sent:
            _send_notify(
                {
                    "type": "event_set",
                    "task_id": task_id,
                    "remaining_input": list(config.predetermined_input),
                }
            )
            _close_notify()
        if client is not None and task_id is not None:
            try:
                if cancelled_by_signal:
                    # Drop any socket interrupted mid-frame by SIGTERM and reconnect cleanly
                    client.close()
                    client.update_legacy_task(task_id, state="cancelled")
                else:
                    code = exc.code if isinstance(exc.code, int) else 0
                    if code == 0:
                        client.update_legacy_task(task_id, state="finished")
                    else:
                        client.update_legacy_task(
                            task_id, state="failed", error=f"Exited with code {exc.code}"
                        )
            except Exception:
                pass
        return exc.code if isinstance(exc.code, int) else 0
    except KeyboardInterrupt:
        if not event_sent:
            _send_notify(
                {
                    "type": "event_set",
                    "task_id": task_id,
                    "remaining_input": list(config.predetermined_input),
                }
            )
            _close_notify()
        if client is not None and task_id is not None:
            try:
                client.update_legacy_task(task_id, state="cancelled")
            except Exception:
                pass
        return 0
    except Exception as exc:
        logger.error("Legacy custom module failed: %s", exc, exc_info=True)
        if not event_sent:
            _send_notify({"type": "error", "error": str(exc)})
            _close_notify()
        if client is not None and task_id is not None and not cancelled_by_signal:
            try:
                client.update_legacy_task(task_id, state="failed", error=str(exc))
            except Exception:
                pass
        return 1
    finally:
        for var, tok in reversed(ctx_tokens):
            try:
                var.reset(tok)
            except Exception:
                pass
        _close_notify()
        if async_client is not None and legacy_loop is not None and not legacy_loop.is_closed():
            try:
                legacy_loop.run_until_complete(async_client.close())
            except Exception:
                pass
        if legacy_loop is not None and not legacy_loop.is_closed():
            try:
                legacy_loop.close()
            except Exception:
                pass
        if thread_client is not None and thread_loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(thread_client.close(), thread_loop).result(timeout=5.0)
            except Exception:
                pass
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def _legacy_mp_entry(bootstrap_port: int, token: str) -> None:
    """Top-level spawn target for PyInstaller frozen binaries."""
    raise SystemExit(_run_legacy_child(bootstrap_port, token))


def _main_bootstrap(bootstrap_port: int) -> int:
    """Internal entrypoint for ``ikabot _legacy-child --bootstrap-port <port>``."""
    token = os.environ.pop(_BOOTSTRAP_TOKEN_ENV, "")
    if not token:
        return 2
    return _run_legacy_child(int(bootstrap_port), token)


def _main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ikabot-legacy-adapter",
        description="Run a legacy Ikabot custom module in an isolated subprocess.",
    )
    parser.add_argument("--bootstrap-port", type=int, required=True)
    args = parser.parse_args(argv)
    return _main_bootstrap(args.bootstrap_port)


if __name__ == "__main__":
    raise SystemExit(_main())

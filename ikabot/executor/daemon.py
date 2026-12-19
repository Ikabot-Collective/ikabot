#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Executor daemon lifecycle: foreground runner, detached background spawner,
ensure_executor_running(), and graceful stop_executor().
"""

import argparse
import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Union

import psutil

from ikabot.executor.protocol import (
    IKABOT_EXECUTOR_DIR_ENV,
    ExecutorStartupLock,
    make_request,
    read_executor_info,
    remove_executor_info,
    sync_read_message,
    sync_write_message,
)
from ikabot.executor.server import ExecutorServer
from ikabot.helpers.logging import getLogger
from ikabot.helpers.sessionStorage import init_storage

logger = getLogger(__name__)


def _send_oneshot(
    info: Dict[str, Any],
    action: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    connect_timeout: float = 1.5,
    read_timeout: float = 5.0,
) -> Optional[Dict[str, Any]]:
    host = info.get("host") or "127.0.0.1"
    port = info.get("port")
    authkey = info.get("authkey")
    if not port or not authkey:
        return None
    try:
        with socket.create_connection((host, int(port)), timeout=connect_timeout) as sock:
            sock.settimeout(read_timeout)
            sync_write_message(sock, make_request(1, action, params or {}, authkey=authkey))
            with sock.makefile("rb") as rfile:
                return sync_read_message(rfile)
    except Exception:
        return None


def is_executor_running(
    data_dir: Optional[Union[str, os.PathLike]] = None,
    timeout: float = 1.5,
) -> Optional[Dict[str, Any]]:
    """Return executor discovery + ping status dict if a live Executor responds, else None."""
    info = read_executor_info(data_dir=data_dir)
    if not info:
        return None
    pid = info.get("pid")
    if not pid or not psutil.pid_exists(int(pid)):
        return None
    resp = _send_oneshot(info, "ping", connect_timeout=timeout, read_timeout=timeout)
    if isinstance(resp, dict) and resp.get("status") == "ok":
        merged = dict(info)
        if isinstance(resp.get("result"), dict):
            merged.update(resp["result"])
        return merged
    return None


def build_daemon_command(
    data_dir: Optional[Union[str, os.PathLike]] = None,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> List[str]:
    """Build the subprocess argv for launching the detached Executor daemon.

    Supports both PyInstaller frozen binaries (``sys.frozen``) and standard Python
    invocations (``python -m ikabot.executor.daemon``).
    """
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "executor", "run", "--foreground"]
    else:
        cmd = [sys.executable, "-m", "ikabot.executor.daemon"]
    if data_dir is not None:
        cmd.extend(["--data-dir", os.fspath(data_dir)])
    if host != "127.0.0.1":
        cmd.extend(["--host", host])
    if port:
        cmd.extend(["--port", str(int(port))])
    return cmd


def spawn_executor_background(
    data_dir: Optional[Union[str, os.PathLike]] = None,
    *,
    wait_timeout: float = 10.0,
    host: str = "127.0.0.1",
    port: int = 0,
) -> Dict[str, Any]:
    """Spawn a detached Executor daemon process and wait until it answers ping."""
    cmd = build_daemon_command(data_dir=data_dir, host=host, port=port)
    env = os.environ.copy()
    if data_dir is not None:
        env[IKABOT_EXECUTOR_DIR_ENV] = os.fspath(data_dir)
    if not getattr(sys, "frozen", False):
        pkg_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        existing_pypath = env.get("PYTHONPATH", "")
        pypath_parts = [p for p in existing_pypath.split(os.pathsep) if p]
        if pkg_root not in pypath_parts:
            env["PYTHONPATH"] = os.pathsep.join([pkg_root] + pypath_parts)
    # Parent already holds ExecutorStartupLock when called from ensure_executor_running;
    # avoid blocking the spawned daemon on its own parent's lock file.
    env["IKABOT_EXECUTOR_SKIP_LOCK"] = "1"

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
    }
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)

    deadline = time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        status = is_executor_running(data_dir=data_dir, timeout=1.0)
        if status is not None:
            return status
        exit_code = proc.poll()
        if exit_code is not None:
            # Another process may have won the race just before exit; check once more
            status = is_executor_running(data_dir=data_dir, timeout=1.0)
            if status is not None:
                return status
            raise RuntimeError(
                f"Executor daemon exited prematurely with code {exit_code} (cmd={cmd!r})."
            )
        time.sleep(0.05)

    raise TimeoutError(
        f"Timed out after {wait_timeout}s waiting for Executor daemon to start."
    )


def ensure_executor_running(
    data_dir: Optional[Union[str, os.PathLike]] = None,
    *,
    wait_timeout: float = 10.0,
) -> Dict[str, Any]:
    """Return status dict of the running Executor, auto-starting it if needed.

    Uses ``executor.lock`` to prevent duplicate daemons under concurrent startup.
    """
    status = is_executor_running(data_dir=data_dir)
    if status is not None:
        return status

    with ExecutorStartupLock(data_dir=data_dir, timeout=wait_timeout):
        status = is_executor_running(data_dir=data_dir)
        if status is not None:
            return status
        # Clean up any stale executor.json whose PID is dead
        stale = read_executor_info(data_dir=data_dir)
        if stale and not psutil.pid_exists(int(stale["pid"])):
            remove_executor_info(expected_pid=int(stale["pid"]), data_dir=data_dir)
        return spawn_executor_background(data_dir=data_dir, wait_timeout=wait_timeout)


def stop_executor(
    data_dir: Optional[Union[str, os.PathLike]] = None,
    *,
    force: bool = False,
    timeout: float = 5.0,
) -> bool:
    """Stop the running Executor daemon gracefully (or forcefully if ``force=True``).

    Returns True if an Executor was stopped, False if none was running.
    """
    info = read_executor_info(data_dir=data_dir)
    if not info:
        return False
    pid = int(info["pid"])
    if not psutil.pid_exists(pid):
        remove_executor_info(expected_pid=pid, data_dir=data_dir)
        return False

    _send_oneshot(info, "shutdown", {"force": bool(force)}, connect_timeout=1.5, read_timeout=3.0)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not psutil.pid_exists(pid):
            remove_executor_info(expected_pid=pid, data_dir=data_dir)
            return True
        try:
            proc = psutil.Process(pid)
            if proc.status() == psutil.STATUS_ZOMBIE:
                remove_executor_info(expected_pid=pid, data_dir=data_dir)
                return True
        except psutil.NoSuchProcess:
            remove_executor_info(expected_pid=pid, data_dir=data_dir)
            return True
        except Exception:
            pass
        time.sleep(0.05)

    if force:
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        except psutil.NoSuchProcess:
            pass
        remove_executor_info(expected_pid=pid, data_dir=data_dir)
        return True

    return not psutil.pid_exists(pid)


async def _run_foreground_async(
    data_dir: Optional[Union[str, os.PathLike]] = None,
    host: str = "127.0.0.1",
    port: int = 0,
) -> None:
    if data_dir is None:
        init_storage()
    else:
        os.makedirs(os.fspath(data_dir), exist_ok=True)

    server = ExecutorServer(host=host, port=port, data_dir=data_dir, write_info=True)
    loop = asyncio.get_running_loop()

    def _on_signal(*_args):
        if not loop.is_closed():
            loop.call_soon_threadsafe(server.request_shutdown)

    installed_posix = []
    if os.name != "nt":
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, server.request_shutdown)
                installed_posix.append(sig)
            except (NotImplementedError, RuntimeError):
                pass
    else:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _on_signal)
            except (OSError, ValueError):
                pass

    skip_lock = os.environ.pop("IKABOT_EXECUTOR_SKIP_LOCK", None) == "1"
    if skip_lock:
        existing = is_executor_running(data_dir=data_dir, timeout=1.0)
        if existing is not None:
            logger.info("Executor is already running (pid=%s); exiting.", existing.get("pid"))
            return
        await server.start()
    else:
        with ExecutorStartupLock(data_dir=data_dir, timeout=5.0):
            existing = is_executor_running(data_dir=data_dir, timeout=1.0)
            if existing is not None:
                logger.info("Executor is already running (pid=%s); exiting.", existing.get("pid"))
                return
            await server.start()

    try:
        await server.serve_forever()
    finally:
        await server.stop()
        for sig in installed_posix:
            try:
                loop.remove_signal_handler(sig)
            except Exception:
                pass


def run_executor_foreground(
    data_dir: Optional[Union[str, os.PathLike]] = None,
    host: str = "127.0.0.1",
    port: int = 0,
) -> None:
    """Run the ExecutorServer in the foreground until SIGINT/SIGTERM or shutdown RPC."""
    try:
        asyncio.run(_run_foreground_async(data_dir=data_dir, host=host, port=port))
    except KeyboardInterrupt:
        pass


def _main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ikabot-executor",
        description="Run the Ikabot single-process multi-account asyncio Executor daemon.",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Directory for executor.json and executor.lock (defaults to IKABOT_EXECUTOR_DIR or ~/.ikabot).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1).")
    parser.add_argument("--port", type=int, default=0, help="Bind port (default 0 = ephemeral).")
    parser.add_argument(
        "--foreground",
        action="store_true",
        default=True,
        help="Run in foreground (always true for this module entrypoint).",
    )
    args = parser.parse_args(argv)
    run_executor_foreground(data_dir=args.data_dir, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())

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
from typing import Any, Dict, List, Optional, Tuple, Union

import psutil

from ikabot.executor.protocol import (
    IKABOT_EXECUTOR_DIR_ENV,
    ExecutorStartupLock,
    is_pid_alive,
    make_request,
    read_executor_info,
    reap_child_pid,
    remove_executor_info,
    sync_read_message,
    sync_write_message,
    track_child_process,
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
    if not pid or not is_pid_alive(int(pid)):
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
        # CREATE_NO_WINDOW gives the daemon its own hidden console (do NOT combine
        # with DETACHED_PROCESS per MSDN CreateProcessW docs), so closing the
        # user's terminal won't kill it and child console processes won't open
        # visible Windows Terminal tabs.
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    track_child_process(proc)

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
        # Clean up any stale executor.json whose PID is dead, zombie, or recycled
        stale = read_executor_info(data_dir=data_dir)
        if stale:
            stale_pid = int(stale["pid"])
            remove_stale = not is_pid_alive(stale_pid)
            if not remove_stale:
                try:
                    remove_stale = not _is_executor_process(psutil.Process(stale_pid), stale)
                except (psutil.Error, OSError):
                    remove_stale = True
            if remove_stale:
                remove_executor_info(expected_pid=stale_pid, data_dir=data_dir)
        return spawn_executor_background(data_dir=data_dir, wait_timeout=wait_timeout)


def _is_executor_process(proc: psutil.Process, info: Dict[str, Any]) -> bool:
    """Verify ``proc`` plausibly matches the Executor recorded in ``info``.

    Prevents ``stop_executor(force=True)`` from terminating an unrelated process
    when ``executor.json`` is stale and the OS has recycled the PID.
    """
    started_at = info.get("started_at")
    cmdline_match: Optional[bool] = None
    try:
        cmdline = proc.cmdline()
        if isinstance(cmdline, (list, tuple)) and cmdline:
            joined = " ".join(str(part) for part in cmdline).lower()
            cmdline_match = ("ikabot" in joined) or ("executor" in joined)
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False
    except (psutil.AccessDenied, Exception):
        cmdline_match = None

    time_match: Optional[bool] = None
    if isinstance(started_at, (int, float)) and started_at > 0:
        try:
            ct = proc.create_time()
            if isinstance(ct, (int, float)):
                time_match = ct <= float(started_at) + 5.0
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            return False
        except (psutil.AccessDenied, Exception):
            time_match = None

    if cmdline_match is False:
        return False
    if cmdline_match is True:
        return time_match is not False
    return time_match is True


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
    if not is_pid_alive(pid):
        reap_child_pid(pid)
        remove_executor_info(expected_pid=pid, data_dir=data_dir)
        return False

    resp = _send_oneshot(
        info, "shutdown", {"force": bool(force)}, connect_timeout=1.5, read_timeout=3.0
    )
    rpc_acked = isinstance(resp, dict) and resp.get("status") == "ok"

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not is_pid_alive(pid):
            reap_child_pid(pid)
            remove_executor_info(expected_pid=pid, data_dir=data_dir)
            return True
        time.sleep(0.05)

    if force:
        try:
            proc = psutil.Process(pid)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            reap_child_pid(pid)
            remove_executor_info(expected_pid=pid, data_dir=data_dir)
            return True

        try:
            if proc.status() == psutil.STATUS_ZOMBIE:
                reap_child_pid(pid)
                remove_executor_info(expected_pid=pid, data_dir=data_dir)
                return True
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            reap_child_pid(pid)
            remove_executor_info(expected_pid=pid, data_dir=data_dir)
            return True
        except psutil.AccessDenied:
            pass

        if not rpc_acked and not _is_executor_process(proc, info):
            logger.warning(
                "Refusing to force-kill PID %d from stale executor.json: process identity mismatch.",
                pid,
            )
            remove_executor_info(expected_pid=pid, data_dir=data_dir)
            return False

        try:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            pass
        finally:
            reap_child_pid(pid)
        remove_executor_info(expected_pid=pid, data_dir=data_dir)
        return not is_pid_alive(pid)

    reap_child_pid(pid)
    return not is_pid_alive(pid)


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

    installed_posix: List[int] = []
    saved_win_handlers: List[Tuple[int, Any]] = []
    if os.name != "nt":
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, server.request_shutdown)
                installed_posix.append(sig)
            except (NotImplementedError, RuntimeError):
                pass
    else:
        win_sigs = [signal.SIGINT, signal.SIGTERM]
        sigbreak = getattr(signal, "SIGBREAK", None)
        if sigbreak is not None:
            win_sigs.append(sigbreak)
        for sig in win_sigs:
            try:
                prev = signal.signal(sig, _on_signal)
                saved_win_handlers.append((sig, prev))
            except (OSError, ValueError):
                pass

    started = False
    try:
        skip_lock = os.environ.pop("IKABOT_EXECUTOR_SKIP_LOCK", None) == "1"
        if skip_lock:
            existing = is_executor_running(data_dir=data_dir, timeout=1.0)
            if existing is not None:
                logger.info("Executor is already running (pid=%s); exiting.", existing.get("pid"))
                return
            await server.start()
            started = True
        else:
            with ExecutorStartupLock(data_dir=data_dir, timeout=5.0):
                existing = is_executor_running(data_dir=data_dir, timeout=1.0)
                if existing is not None:
                    logger.info("Executor is already running (pid=%s); exiting.", existing.get("pid"))
                    return
                await server.start()
                started = True

        await server.serve_forever()
    finally:
        if started:
            await server.stop()
        for sig in installed_posix:
            try:
                loop.remove_signal_handler(sig)
            except Exception:
                pass
        for sig, prev in saved_win_handlers:
            try:
                signal.signal(sig, prev)
            except (OSError, ValueError):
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

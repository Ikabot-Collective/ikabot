#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import signal
import sys
from unittest.mock import MagicMock, patch

import psutil
import pytest

from ikabot.client import AsyncExecutorClient, ExecutorClient
from ikabot.executor.daemon import (
    _run_foreground_async,
    build_daemon_command,
    ensure_executor_running,
    is_executor_running,
    stop_executor,
)
from ikabot.executor.protocol import (
    PROTOCOL_VERSION,
    read_executor_info,
    write_executor_info,
)


def test_build_daemon_command_python_and_frozen(tmp_path):
    # Standard Python mode
    with patch.object(sys, "frozen", False, create=True):
        cmd = build_daemon_command(data_dir=tmp_path)
        assert cmd[:3] == [sys.executable, "-m", "ikabot.executor.daemon"]
        assert "--data-dir" in cmd

    # PyInstaller frozen binary mode (Pitfall #2)
    with patch.object(sys, "frozen", True, create=True):
        cmd = build_daemon_command(data_dir=tmp_path)
        assert cmd[:4] == [sys.executable, "executor", "run", "--foreground"]
        assert "--data-dir" in cmd


def test_daemon_start_idempotent_concurrent_and_stop(tmp_path, monkeypatch):
    """Gate 1 requirement: real detached daemon start/stop in an isolated data_dir,
    even when cwd != repo root, concurrent ensure_executor_running race safety,
    client ping, and clean executor.json removal.
    """
    # Simulate cli.py/command_line.py having chdir'd to user's home directory
    monkeypatch.chdir(tmp_path)
    pid = None
    try:
        assert is_executor_running(data_dir=tmp_path) is None
        assert stop_executor(data_dir=tmp_path) is False

        # Two concurrent threads racing to ensure_executor_running must spawn only ONE daemon
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(ensure_executor_running, tmp_path, wait_timeout=15.0)
            f2 = pool.submit(ensure_executor_running, tmp_path, wait_timeout=15.0)
            status1 = f1.result(timeout=20.0)
            status2 = f2.result(timeout=20.0)

        pid = int(status1["pid"])
        assert pid == int(status2["pid"])
        assert psutil.pid_exists(pid)

        # Verify executor.json schema (Section 2.2)
        info = read_executor_info(data_dir=tmp_path)
        assert info is not None
        assert info["version"] == PROTOCOL_VERSION
        assert info["pid"] == pid
        assert info["host"] == "127.0.0.1"
        assert isinstance(info["port"], int) and info["port"] > 0
        assert isinstance(info["authkey"], str) and len(info["authkey"]) == 64
        assert "started_at" in info
        assert "ikabot_version" in info

        # Subsequent ensure_executor_running reuses the same live daemon
        status3 = ensure_executor_running(data_dir=tmp_path)
        assert int(status3["pid"]) == pid

        # Connect with sync ExecutorClient and async AsyncExecutorClient
        with ExecutorClient(data_dir=tmp_path, client_name="daemon-sync-test") as sc:
            ping_sync = sc.ping()
            assert ping_sync["executor_pid"] == pid

        async def _async_ping():
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="daemon-async-test") as ac:
                res = await ac.ping()
                assert res["executor_pid"] == pid

        asyncio.run(_async_ping())

        # Graceful shutdown via stop_executor
        stopped = stop_executor(data_dir=tmp_path, timeout=8.0)
        assert stopped is True
        assert not psutil.pid_exists(pid)
        assert read_executor_info(data_dir=tmp_path) is None
        assert is_executor_running(data_dir=tmp_path) is None
        pid = None
    finally:
        # Guarantee zero orphan processes even on failure
        stop_executor(data_dir=tmp_path, force=True, timeout=3.0)
        if pid is not None and psutil.pid_exists(pid):
            try:
                psutil.Process(pid).kill()
            except Exception:
                pass


def test_stop_executor_reaps_zombie_and_ignores_already_zombie(tmp_path, monkeypatch):
    # Case 1: Process is ALREADY a zombie before stop_executor() -> reap, remove info, return False
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 77771,
            "host": "127.0.0.1",
            "port": 59991,
            "authkey": "a" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    zombie_proc = MagicMock()
    zombie_proc.status.return_value = psutil.STATUS_ZOMBIE
    reaped_pids = []

    with (
        patch("ikabot.executor.protocol.psutil.Process", return_value=zombie_proc),
        patch("ikabot.executor.protocol.reap_child_pid", side_effect=lambda p: reaped_pids.append(p)),
        patch("ikabot.executor.daemon.reap_child_pid", side_effect=lambda p: reaped_pids.append(p)),
        patch("ikabot.executor.daemon._send_oneshot") as mock_rpc,
    ):
        assert is_executor_running(data_dir=tmp_path) is None
        stopped = stop_executor(data_dir=tmp_path, timeout=0.5)
    assert stopped is False
    assert 77771 in reaped_pids
    mock_rpc.assert_not_called()
    assert read_executor_info(data_dir=tmp_path) is None

    # Case 2: Live daemon transitions to STATUS_ZOMBIE after shutdown RPC -> reaped, returns True
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 77772,
            "host": "127.0.0.1",
            "port": 59992,
            "authkey": "b" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    statuses = iter([psutil.STATUS_RUNNING, psutil.STATUS_ZOMBIE])
    proc_transition = MagicMock()
    proc_transition.status.side_effect = lambda: next(statuses, psutil.STATUS_ZOMBIE)
    proc_transition.is_running.return_value = True
    reaped_pids.clear()

    with (
        patch("ikabot.executor.protocol.psutil.Process", return_value=proc_transition),
        patch("ikabot.executor.protocol.reap_child_pid", side_effect=lambda p: reaped_pids.append(p)),
        patch("ikabot.executor.daemon.reap_child_pid", side_effect=lambda p: reaped_pids.append(p)),
        patch("ikabot.executor.daemon._send_oneshot", return_value={"status": "ok", "result": {"stopping": True}}),
    ):
        stopped = stop_executor(data_dir=tmp_path, timeout=1.0)
    assert stopped is True
    assert 77772 in reaped_pids
    assert read_executor_info(data_dir=tmp_path) is None


def test_stop_executor_force_refuses_to_kill_recycled_unrelated_pid(tmp_path):
    # Stale executor.json pointing to a recycled PID belonging to an unrelated process
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 88881,
            "host": "127.0.0.1",
            "port": 59993,
            "authkey": "c" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    unrelated_proc = MagicMock()
    unrelated_proc.status.return_value = psutil.STATUS_RUNNING
    unrelated_proc.is_running.return_value = True
    unrelated_proc.cmdline.return_value = ["/usr/bin/firefox", "--profile", "default"]
    unrelated_proc.create_time.return_value = 2000.0  # created long after started_at

    with (
        patch("ikabot.executor.protocol.psutil.Process", return_value=unrelated_proc),
        patch("ikabot.executor.daemon.psutil.Process", return_value=unrelated_proc),
        patch("ikabot.executor.daemon._send_oneshot", return_value=None),
    ):
        stopped = stop_executor(data_dir=tmp_path, force=True, timeout=0.1)

    assert stopped is False
    unrelated_proc.terminate.assert_not_called()
    unrelated_proc.kill.assert_not_called()
    assert read_executor_info(data_dir=tmp_path) is None

    # Older unrelated process with create_time <= started_at MUST ALSO not be killed
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 88883,
            "host": "127.0.0.1",
            "port": 59995,
            "authkey": "e" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    older_unrelated_proc = MagicMock()
    older_unrelated_proc.status.return_value = psutil.STATUS_RUNNING
    older_unrelated_proc.is_running.return_value = True
    older_unrelated_proc.cmdline.return_value = ["/usr/bin/firefox", "--profile", "default"]
    older_unrelated_proc.create_time.return_value = 900.0  # older than started_at!

    with (
        patch("ikabot.executor.protocol.psutil.Process", return_value=older_unrelated_proc),
        patch("ikabot.executor.daemon.psutil.Process", return_value=older_unrelated_proc),
        patch("ikabot.executor.daemon._send_oneshot", return_value=None),
    ):
        stopped = stop_executor(data_dir=tmp_path, force=True, timeout=0.1)

    assert stopped is False
    older_unrelated_proc.terminate.assert_not_called()
    older_unrelated_proc.kill.assert_not_called()
    assert read_executor_info(data_dir=tmp_path) is None

    # Unverifiable process (AccessDenied on both cmdline & create_time) MUST NOT be killed
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 88884,
            "host": "127.0.0.1",
            "port": 59996,
            "authkey": "f" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    denied_proc = MagicMock()
    denied_proc.status.return_value = psutil.STATUS_RUNNING
    denied_proc.is_running.return_value = True
    denied_proc.cmdline.side_effect = psutil.AccessDenied(88884)
    denied_proc.create_time.side_effect = psutil.AccessDenied(88884)

    with (
        patch("ikabot.executor.protocol.psutil.Process", return_value=denied_proc),
        patch("ikabot.executor.daemon.psutil.Process", return_value=denied_proc),
        patch("ikabot.executor.daemon._send_oneshot", return_value=None),
    ):
        stopped = stop_executor(data_dir=tmp_path, force=True, timeout=0.1)

    assert stopped is False
    denied_proc.terminate.assert_not_called()
    denied_proc.kill.assert_not_called()
    assert read_executor_info(data_dir=tmp_path) is None

    # Matching Ikabot executor process IS terminated and reaped on force=True
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 88882,
            "host": "127.0.0.1",
            "port": 59994,
            "authkey": "d" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    alive_flag = {"alive": True}
    exec_proc = MagicMock()
    exec_proc.status.side_effect = lambda: (
        psutil.STATUS_RUNNING if alive_flag["alive"] else psutil.STATUS_ZOMBIE
    )
    exec_proc.is_running.side_effect = lambda: alive_flag["alive"]
    exec_proc.cmdline.return_value = [sys.executable, "-m", "ikabot.executor.daemon"]
    exec_proc.create_time.return_value = 999.5

    def _do_term():
        alive_flag["alive"] = False

    exec_proc.terminate.side_effect = _do_term
    reaped = []

    with (
        patch("ikabot.executor.protocol.psutil.Process", return_value=exec_proc),
        patch("ikabot.executor.daemon.psutil.Process", return_value=exec_proc),
        patch("ikabot.executor.daemon.reap_child_pid", side_effect=lambda p: reaped.append(p)),
        patch("ikabot.executor.daemon._send_oneshot", return_value=None),
    ):
        stopped = stop_executor(data_dir=tmp_path, force=True, timeout=0.1)

    assert stopped is True
    exec_proc.terminate.assert_called_once()
    assert 88882 in reaped
    assert read_executor_info(data_dir=tmp_path) is None


def test_windows_signal_handlers_restored_and_sigbreak_registered(tmp_path, monkeypatch):
    monkeypatch.setattr("ikabot.executor.daemon.os.name", "nt")
    sigbreak_val = getattr(signal, "SIGBREAK", 21)
    monkeypatch.setattr("ikabot.executor.daemon.signal.SIGBREAK", sigbreak_val, raising=False)

    orig_handlers = {
        signal.SIGINT: "ORIG_SIGINT",
        signal.SIGTERM: "ORIG_SIGTERM",
        sigbreak_val: "ORIG_SIGBREAK",
    }
    current_handlers = dict(orig_handlers)
    recorded_calls = []

    def fake_signal(sig, handler):
        recorded_calls.append((sig, handler))
        prev = current_handlers.get(sig)
        current_handlers[sig] = handler
        return prev

    async def _run():
        with (
            patch("ikabot.executor.daemon.signal.signal", side_effect=fake_signal),
            patch("ikabot.executor.daemon.is_executor_running", return_value={"pid": 1234}),
        ):
            await _run_foreground_async(data_dir=tmp_path)

    asyncio.run(_run())

    installed_sigs = {sig for sig, _ in recorded_calls}
    assert {signal.SIGINT, signal.SIGTERM, sigbreak_val} <= installed_sigs
    assert current_handlers == orig_handlers


def test_spawn_executor_background_windows_flags_no_detached_conflict(tmp_path, monkeypatch):
    """On Windows, spawn_executor_background must pass CREATE_NEW_PROCESS_GROUP |
    CREATE_NO_WINDOW without the conflicting DETACHED_PROCESS flag."""
    import subprocess
    from ikabot.executor.daemon import spawn_executor_background

    create_new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    detached_process = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)

    captured = {}

    class _FakeProc:
        pid = 99999

        def poll(self):
            return None

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return _FakeProc()

    monkeypatch.setattr("ikabot.executor.daemon.os.name", "nt")
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", create_new_group, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", create_no_window, raising=False)
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", detached_process, raising=False)

    with (
        patch("ikabot.executor.daemon.subprocess.Popen", side_effect=_fake_popen),
        patch("ikabot.executor.daemon.track_child_process"),
        patch("ikabot.executor.daemon.is_executor_running", return_value={"pid": 99999}),
    ):
        res = spawn_executor_background(data_dir=tmp_path)

    assert res["pid"] == 99999
    flags = captured["kwargs"]["creationflags"]
    assert flags == (create_new_group | create_no_window)
    assert not (flags & detached_process)


def test_ensure_executor_running_removes_stale_recycled_pid_info(tmp_path):
    """ensure_executor_running must clean up stale executor.json when a live PID
    does not match an Executor process (or psutil raises Error/OSError)."""
    from ikabot.executor.daemon import ensure_executor_running

    # Case 1: live unrelated recycled PID
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 77771,
            "host": "127.0.0.1",
            "port": 59991,
            "authkey": "a" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    removed_pids = []

    def _spy_spawn(**_kw):
        assert read_executor_info(data_dir=tmp_path) is None
        return {"pid": 77772, "port": 59992}

    unrelated_proc = MagicMock()
    unrelated_proc.cmdline.return_value = ["/usr/bin/notepad"]
    unrelated_proc.create_time.return_value = 2000.0

    with (
        patch("ikabot.executor.daemon.is_executor_running", return_value=None),
        patch("ikabot.executor.daemon.is_pid_alive", return_value=True),
        patch("ikabot.executor.daemon.psutil.Process", return_value=unrelated_proc),
        patch("ikabot.executor.daemon.remove_executor_info", wraps=lambda expected_pid, data_dir: (removed_pids.append(expected_pid), __import__("ikabot.executor.protocol", fromlist=["remove_executor_info"]).remove_executor_info(expected_pid=expected_pid, data_dir=data_dir))),
        patch("ikabot.executor.daemon.spawn_executor_background", side_effect=_spy_spawn),
    ):
        res = ensure_executor_running(data_dir=tmp_path, wait_timeout=1.0)

    assert res["pid"] == 77772
    assert removed_pids == [77771]
    assert read_executor_info(data_dir=tmp_path) is None

    # Case 2: psutil.Process raises NoSuchProcess
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 77773,
            "host": "127.0.0.1",
            "port": 59993,
            "authkey": "b" * 64,
            "started_at": 1000.0,
        },
        data_dir=tmp_path,
    )
    with (
        patch("ikabot.executor.daemon.is_executor_running", return_value=None),
        patch("ikabot.executor.daemon.is_pid_alive", return_value=True),
        patch("ikabot.executor.daemon.psutil.Process", side_effect=psutil.NoSuchProcess(77773)),
        patch("ikabot.executor.daemon.spawn_executor_background", side_effect=_spy_spawn),
    ):
        res = ensure_executor_running(data_dir=tmp_path, wait_timeout=1.0)

    assert res["pid"] == 77772
    assert read_executor_info(data_dir=tmp_path) is None

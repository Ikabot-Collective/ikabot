#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
from concurrent.futures import ThreadPoolExecutor
import sys
from unittest.mock import patch

import psutil
import pytest

from ikabot.client import AsyncExecutorClient, ExecutorClient
from ikabot.executor.daemon import (
    build_daemon_command,
    ensure_executor_running,
    is_executor_running,
    stop_executor,
)
from ikabot.executor.protocol import PROTOCOL_VERSION, read_executor_info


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

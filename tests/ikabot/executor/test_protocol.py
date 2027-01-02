#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import os
import socket
import time
from unittest.mock import MagicMock, patch

import psutil
import pytest

from ikabot.executor.protocol import (
    ERR_BAD_REQUEST,
    ERR_MESSAGE_TOO_LARGE,
    FROZEN_ACTIONS,
    FROZEN_EVENTS,
    IKABOT_EXECUTOR_DIR_ENV,
    PROTOCOL_VERSION,
    ExecutorStartupLock,
    ProtocolError,
    account_key_to_list,
    async_read_message,
    async_write_message,
    decode_message,
    encode_message,
    get_executor_dir,
    get_executor_info_path,
    is_pid_alive,
    make_account_key,
    make_error_response,
    make_event,
    make_ok_response,
    make_request,
    normalize_account_key,
    read_executor_info,
    reap_child_pid,
    remove_executor_info,
    session_account_key,
    sync_read_message,
    sync_write_message,
    write_executor_info,
)


def test_account_key_normalization():
    ak = make_account_key("  Alice@Example.COM ", "Hero", 301, "en")
    assert ak == ("alice@example.com", "Hero", "301", "en")
    assert normalize_account_key(list(ak)) == ak
    assert account_key_to_list(ak) == ["alice@example.com", "Hero", "301", "en"]

    assert make_account_key(None, "Player", 1, "es") == ("", "Player", "1", "es")

    class DummySess:
        mail = "Bob@Test.IO"
        username = "Bob"
        mundo = 74
        servidor = "de"

    assert session_account_key(DummySess()) == ("bob@test.io", "Bob", "74", "de")

    with pytest.raises(ValueError):
        normalize_account_key(["only", "three", "items"])


def test_executor_dir_and_info_lifecycle(tmp_path, monkeypatch):
    env_dir = tmp_path / "env_dir"
    explicit_dir = tmp_path / "explicit_dir"
    monkeypatch.setenv(IKABOT_EXECUTOR_DIR_ENV, str(env_dir))

    assert get_executor_dir() == str(env_dir)
    assert get_executor_dir(explicit_dir) == str(explicit_dir)

    info = {
        "version": PROTOCOL_VERSION,
        "pid": os.getpid(),
        "host": "127.0.0.1",
        "port": 54321,
        "authkey": "a" * 64,
        "started_at": 1734630000.0,
        "ikabot_version": "7.8.0",
    }
    path = write_executor_info(info, data_dir=explicit_dir)
    assert path == get_executor_info_path(explicit_dir)
    assert read_executor_info(data_dir=explicit_dir) == info

    # Wrong expected_pid does not delete another process's executor.json
    assert remove_executor_info(expected_pid=os.getpid() + 99999, data_dir=explicit_dir) is False
    assert read_executor_info(data_dir=explicit_dir) == info

    # Matching PID deletes executor.json
    assert remove_executor_info(expected_pid=os.getpid(), data_dir=explicit_dir) is True
    assert read_executor_info(data_dir=explicit_dir) is None


def test_startup_lock_and_stale_pid_recovery(tmp_path):
    lock_path = tmp_path / "executor.lock"
    # Simulate a dead process holding the lock
    lock_path.write_text("999999999", encoding="utf-8")

    with ExecutorStartupLock(data_dir=tmp_path, timeout=2.0) as lock:
        assert lock.acquired is True
        assert lock_path.exists()
        assert lock_path.read_text(encoding="utf-8").strip() == str(os.getpid())

    assert not lock_path.exists()


def test_encode_decode_and_limits():
    payload = make_request(1, "ping", {"note": "line1\nline2 café"})
    raw = encode_message(payload)
    assert raw.endswith(b"\n")
    assert b"\n" not in raw[:-1]
    assert decode_message(raw) == payload

    with pytest.raises(ProtocolError) as exc_info:
        encode_message({"big": "x" * 200}, max_bytes=100)
    assert exc_info.value.code == ERR_MESSAGE_TOO_LARGE

    with pytest.raises(ProtocolError) as exc_info2:
        decode_message(b"not-json\n")
    assert exc_info2.value.code == ERR_BAD_REQUEST

    with pytest.raises(ProtocolError):
        decode_message(b"[1, 2, 3]\n")


def test_envelope_builders():
    ok = make_ok_response(7, {"x": 1})
    assert ok == {"id": 7, "type": "response", "status": "ok", "result": {"x": 1}}

    err = make_error_response(7, "boom", "BAD_REQUEST")
    assert err == {
        "id": 7,
        "type": "response",
        "status": "error",
        "error": "boom",
        "code": "BAD_REQUEST",
    }

    ev = make_event("task_started", {"task_id": 1}, ts=123.5)
    assert ev == {"type": "event", "event": "task_started", "ts": 123.5, "data": {"task_id": 1}}


def test_sync_framing_roundtrip_and_eof():
    s1, s2 = socket.socketpair()
    try:
        m1 = make_request(1, "ping", {"a": 1})
        m2 = make_ok_response(1, {"b": "hello\nworld"})
        sync_write_message(s1, m1)
        sync_write_message(s1, m2)
        s1.shutdown(socket.SHUT_WR)

        with s2.makefile("rb") as rfile:
            assert sync_read_message(rfile) == m1
            assert sync_read_message(rfile) == m2
            assert sync_read_message(rfile) is None
    finally:
        s1.close()
        s2.close()


def test_async_framing_large_payload_over_small_stream_limit():
    async def _run():
        # Intentionally tiny StreamReader limit (1 KiB) with a 64 KiB NDJSON message
        reader = asyncio.StreamReader(limit=1024)
        big_msg = make_ok_response(42, {"blob": "A" * 65536})
        reader.feed_data(encode_message(big_msg))
        reader.feed_data(encode_message(make_event("task_finished", {"task_id": 1})))
        reader.feed_eof()

        got1 = await async_read_message(reader)
        got2 = await async_read_message(reader)
        got3 = await async_read_message(reader)

        assert got1 == big_msg
        assert got2["event"] == "task_finished"
        assert got3 is None

        # Exceeding max_bytes raises ProtocolError(MESSAGE_TOO_LARGE)
        reader2 = asyncio.StreamReader(limit=256)
        reader2.feed_data(b'{"x":"' + b"z" * 2048 + b'"}\n')
        reader2.feed_eof()
        with pytest.raises(ProtocolError) as exc_info:
            await async_read_message(reader2, max_bytes=1024)
        assert exc_info.value.code == ERR_MESSAGE_TOO_LARGE

    asyncio.run(_run())


def test_frozen_contracts_complete():
    expected_actions = {
        "auth", "ping", "shutdown",
        "list_sessions", "list_saved_accounts", "login_with_token",
        "list_lobby_accounts", "attach_session", "detach_session",
        "session_http", "session_data_get", "session_data_set", "set_account_proxy",
        "set_lobby_proxy",
        "session_import_cookie", "list_cities",
        "list_tasks", "get_task", "start_task", "stop_task",
        "register_legacy_task", "update_legacy_task",
        "set_log_level", "get_logs", "subscribe", "unsubscribe",
    }
    expected_events = {
        "task_started", "task_status_changed", "task_info_changed",
        "task_finished", "task_failed", "task_cancelled",
        "session_attached", "session_detached", "session_expired",
        "log_record", "executor_stopping",
    }
    assert expected_actions <= FROZEN_ACTIONS
    assert expected_events <= FROZEN_EVENTS


def test_reap_child_pid_and_is_pid_alive_zombie_and_access_denied(monkeypatch):
    # 1. Simulate POSIX waitpid reaping on STATUS_ZOMBIE
    waitpid_calls = []
    monkeypatch.setattr("ikabot.executor.protocol.os.name", "posix")
    monkeypatch.setattr(
        "ikabot.executor.protocol.os.waitpid",
        lambda pid, flags: waitpid_calls.append((pid, flags)) or (pid, 0),
        raising=False,
    )
    monkeypatch.setattr("ikabot.executor.protocol.os.WNOHANG", 1, raising=False)

    zombie_proc = MagicMock()
    zombie_proc.status.return_value = psutil.STATUS_ZOMBIE
    zombie_proc.is_running.return_value = True

    with patch("ikabot.executor.protocol.psutil.Process", return_value=zombie_proc):
        assert is_pid_alive(42424) is False
    assert (42424, 1) in waitpid_calls

    # 2. psutil.ZombieProcess (subclass of AccessDenied!) MUST return False, not True
    with patch(
        "ikabot.executor.protocol.psutil.Process",
        side_effect=psutil.ZombieProcess(42425),
    ):
        assert is_pid_alive(42425) is False

    # 3. psutil.NoSuchProcess returns False
    with patch(
        "ikabot.executor.protocol.psutil.Process",
        side_effect=psutil.NoSuchProcess(42426),
    ):
        assert is_pid_alive(42426) is False

    # 4. psutil.AccessDenied returns True (process exists under another privilege level)
    with patch(
        "ikabot.executor.protocol.psutil.Process",
        side_effect=psutil.AccessDenied(42427),
    ):
        assert is_pid_alive(42427) is True

    # 5. Live running process returns True
    live_proc = MagicMock()
    live_proc.status.return_value = psutil.STATUS_RUNNING
    live_proc.is_running.return_value = True
    with patch("ikabot.executor.protocol.psutil.Process", return_value=live_proc):
        assert is_pid_alive(42428) is True

    # 6. reap_child_pid ignores ChildProcessError
    monkeypatch.setattr(
        "ikabot.executor.protocol.os.waitpid",
        MagicMock(side_effect=ChildProcessError("no child")),
        raising=False,
    )
    reap_child_pid(42429)


def test_startup_lock_zombie_holder_corrupt_age_oserror_and_timeout(tmp_path):
    lock_path = tmp_path / "executor.lock"

    # 1. Zombie holder PID is reclaimed immediately (never waits stale_seconds)
    lock_path.write_text("55555", encoding="utf-8")
    zombie_proc = MagicMock()
    zombie_proc.status.return_value = psutil.STATUS_ZOMBIE
    with patch("ikabot.executor.protocol.psutil.Process", return_value=zombie_proc):
        with ExecutorStartupLock(data_dir=tmp_path, timeout=0.5, stale_seconds=30.0) as lock:
            assert lock.acquired is True
            assert lock_path.read_text(encoding="utf-8").strip() == str(os.getpid())
    assert not lock_path.exists()

    # 2. Live holder PID raises TimeoutError at deadline instead of returning acquired=False
    lock_path.write_text(str(os.getpid()), encoding="utf-8")
    with pytest.raises(TimeoutError):
        with ExecutorStartupLock(data_dir=tmp_path, timeout=0.15, stale_seconds=30.0):
            pass
    assert lock_path.exists()

    # 3. Fresh corrupt lock (< 1s old) is NOT stolen immediately; times out cleanly
    lock_path.write_text("not-a-pid", encoding="utf-8")
    with pytest.raises(TimeoutError):
        with ExecutorStartupLock(data_dir=tmp_path, timeout=0.15, stale_seconds=30.0):
            pass
    assert lock_path.exists()

    # 4. Aged corrupt lock (> 1s old) IS removed and acquired
    old_ts = time.time() - 5.0
    os.utime(lock_path, (old_ts, old_ts))
    with ExecutorStartupLock(data_dir=tmp_path, timeout=1.0, stale_seconds=30.0) as lock:
        assert lock.acquired is True
    assert not lock_path.exists()

    # 5. Unreadable lock (OSError) enforces deadline without busy-spinning forever
    lock_path.write_text(str(os.getpid()), encoding="utf-8")
    with patch("builtins.open", side_effect=PermissionError("locked")):
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            with ExecutorStartupLock(data_dir=tmp_path, timeout=0.15, stale_seconds=30.0):
                pass
        assert time.monotonic() - t0 >= 0.1
    lock_path.unlink(missing_ok=True)

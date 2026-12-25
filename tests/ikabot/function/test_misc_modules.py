#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import logging
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ikabot import config
from ikabot.function import checkForUpdate as cfu_mod
from ikabot.function import developer as dev_mod
from ikabot.function import getStatus as gs_mod
from ikabot.function import loadCustomModule as lcm_mod
from ikabot.function import logs as logs_mod


# ---------------------------------------------------------------------------
# getStatus.getCacheFile
# ---------------------------------------------------------------------------

def test_getStatus_cache_file_isolates_multi_world_and_token_only_accounts(monkeypatch):
    s_world1 = SimpleNamespace(mail="Player@Example.com", username="Hero", mundo="1", servidor="en")
    s_world2 = SimpleNamespace(mail="player@example.com", username="Hero", mundo="2", servidor="de")
    s_other_player = SimpleNamespace(mail="player@example.com", username="Alt", mundo="1", servidor="en")
    s_token_a = SimpleNamespace(mail="", username="TokA", mundo="10", servidor="en")
    s_token_b = SimpleNamespace(mail="", username="TokB", mundo="11", servidor="en")

    p1 = gs_mod.getCacheFile(s_world1)
    p2 = gs_mod.getCacheFile(s_world2)
    p3 = gs_mod.getCacheFile(s_other_player)
    pt_a = gs_mod.getCacheFile(s_token_a)
    pt_b = gs_mod.getCacheFile(s_token_b)

    # All distinct accounts/worlds produce unique cache paths
    assert len({p1, p2, p3, pt_a, pt_b}) == 5

    # Email casing is canonicalized
    s_world1_lower = SimpleNamespace(mail="player@example.com", username="Hero", mundo="1", servidor="en")
    assert gs_mod.getCacheFile(s_world1_lower) == p1


def test_getStatus_cache_file_windows_fallback_when_temp_env_missing(monkeypatch):
    monkeypatch.setattr(gs_mod, "isWindows", True)
    monkeypatch.delenv("temp", raising=False)
    monkeypatch.delenv("TEMP", raising=False)
    sess = SimpleNamespace(mail="a@b.com", username="Hero", mundo="1", servidor="en")
    path = gs_mod.getCacheFile(sess)
    assert path.startswith(tempfile.gettempdir())
    assert os.path.basename(path).startswith("getstatus_")


# ---------------------------------------------------------------------------
# checkForUpdate
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "current,latest,should_notify",
    [
        ("7.8.0", "6.9.2", False),
        ("7.8.0", "7.8.0", False),
        ("7.8.0", "7.8", False),
        ("7.8", "7.8.0", False),
        ("7.8.0", "7.8.1", True),
        ("7.8.0", "7.10.0", True),
        ("6.9.2", "6.10.0", True),
        ("7.8.0", "v8.0.0", True),
        ("7.8.0", "not-a-version", False),
    ],
)
def test_checkForUpdate_compares_parsed_version_tuples(monkeypatch, current, latest, should_notify):
    monkeypatch.setattr(config, "IKABOT_VERSION", current)
    monkeypatch.setattr(config, "update_msg", "")

    fake_resp = MagicMock(status_code=200)
    fake_resp.json.return_value = {"info": {"version": latest}}
    client = MagicMock()
    client.get = AsyncMock(return_value=fake_resp)
    client_cm = AsyncMock()
    client_cm.__aenter__.return_value = client

    with patch.object(cfu_mod.httpx, "AsyncClient", return_value=client_cm):
        asyncio.run(cfu_mod.checkForUpdate())

    if should_notify:
        assert latest in config.update_msg
    else:
        assert config.update_msg == ""


# ---------------------------------------------------------------------------
# logs.py — displays Executor log_level instead of local client root logger
# ---------------------------------------------------------------------------

def test_logs_displays_executor_log_level_from_ping_and_get_logs(capsys):
    root_logger = logging.getLogger()
    prev_level = root_logger.level
    root_logger.setLevel(logging.ERROR)  # Local client is ERROR; Executor is DEBUG!
    try:
        async_client = MagicMock()
        async_client.ping = AsyncMock(return_value={"ok": True, "log_level": "DEBUG"})
        async_client.get_logs = AsyncMock(return_value={"records": [], "log_level": "DEBUG"})
        async_client.set_log_level = AsyncMock(return_value={"level": "INFO"})
        proxy_session = SimpleNamespace(_executor_client=async_client)

        # Menu: 1 (Set log level) -> 1 (INFO) -> 0 (Back)
        reads = iter([1, 1, 0])
        ev = MagicMock()
        with (
            patch.object(logs_mod, "banner"),
            patch.object(logs_mod, "enter"),
            patch.object(logs_mod, "read", side_effect=lambda *a, **k: next(reads)),
        ):
            asyncio.run(logs_mod.logs(proxy_session, ev, None, []))

        out = capsys.readouterr().out
        assert "The current log level is: DEBUG" in out
        assert "The current log level is: ERROR" not in out
        async_client.set_log_level.assert_awaited_once_with("INFO")

        # Fallback to get_logs when ping lacks log_level
        sync_client = MagicMock()
        sync_client.ping = MagicMock(return_value={"ok": True})
        sync_client.get_logs = MagicMock(return_value={"records": [], "log_level": "INFO"})
        sync_client.set_log_level = MagicMock(return_value={"level": "WARNING"})
        sync_proxy = SimpleNamespace(_executor_client=sync_client)
        reads2 = iter([1, 2, 0])
        with (
            patch.object(logs_mod, "banner"),
            patch.object(logs_mod, "enter"),
            patch.object(logs_mod, "read", side_effect=lambda *a, **k: next(reads2)),
        ):
            asyncio.run(logs_mod.logs(sync_proxy, ev, None, []))
        out2 = capsys.readouterr().out
        assert "The current log level is: INFO" in out2
    finally:
        root_logger.setLevel(prev_level)


# ---------------------------------------------------------------------------
# developer.py — uses enter() instead of raw input()
# ---------------------------------------------------------------------------

def test_developer_uses_enter_instead_of_raw_input():
    session = SimpleNamespace(
        host="s1-en.ikariam.gameforge.com",
        urlBase="https://s1-en.ikariam.gameforge.com/index.php?",
        getSessionData=AsyncMock(return_value={"cookies": {"ikariam": "ck", "gf-token-production": "tok"}}),
    )
    with (
        patch.object(dev_mod, "getAddress", return_value="https://api.example"),
        patch.object(dev_mod, "enter") as mock_enter,
        patch("builtins.input", side_effect=AssertionError("developer.py must not call raw input()")),
    ):
        res = asyncio.run(dev_mod.developer(session, None, None, []))
    assert res is None
    mock_enter.assert_called_once()


# ---------------------------------------------------------------------------
# loadCustomModule.py — importlib.util, SyncProxySession async path, enter(), CancelledError
# ---------------------------------------------------------------------------

def test_loadCustomModule_standalone_uses_importlib_util(tmp_path):
    mod_file = tmp_path / "standalone_mod.py"
    marker_file = tmp_path / "ran.txt"
    mod_file.write_text(
        "async def standalone_mod(session, event, stdin_fd, predetermined_input):\n"
        f"    open({str(marker_file)!r}, 'w', encoding='utf-8').write('ok')\n",
        encoding="utf-8",
    )
    session = SimpleNamespace(
        getSessionData=lambda: {"shared": {"customModules": [str(mod_file)]}},
        setSessionData=MagicMock(),
        updateProcessEntry=MagicMock(),
    )
    with (
        patch.object(lcm_mod, "banner"),
        patch.object(lcm_mod, "read", return_value=3),
    ):
        res = asyncio.run(lcm_mod.loadCustomModule(session, None, None, []))

    assert res is None
    assert marker_file.read_text(encoding="utf-8") == "ok"


def test_loadCustomModule_sync_proxy_session_runs_async_configurator_without_asyncio_run_crash(tmp_path):
    """Under SyncProxySession (sync client.start_task), running an async custom
    @configurator must use await run_custom_module_async(...) instead of sync
    run_custom_module(...) -> asyncio.run() which crashes inside a running loop.
    """
    mod_file = tmp_path / "async_custom_sync_proxy.py"
    mod_file.write_text(
        "from ikabot.helpers.decorators import configurator, task\n"
        "@task('async_custom_sync_proxy')\n"
        "async def do_work(session, val=1):\n"
        "    return val\n"
        "@configurator\n"
        "async def async_custom_sync_proxy(session, event, stdin_fd, predetermined_input):\n"
        "    return {'session': session, 'val': 42}\n",
        encoding="utf-8",
    )

    sync_client = MagicMock()
    sync_client.start_task = MagicMock(return_value={"task_id": 77, "task": "async_custom_sync_proxy"})
    proxy_session = SimpleNamespace(
        _executor_client=sync_client,
        mail="u@example.com",
        username="Hero",
        mundo="1",
        servidor="en",
        getSessionData=lambda: {"shared": {"customModules": [str(mod_file)]}},
        setSessionData=MagicMock(),
    )

    from ikabot.helpers.decorators import _TASK_REGISTRY

    try:
        with (
            patch.object(lcm_mod, "banner"),
            patch.object(lcm_mod, "read", return_value=3),
            patch.object(lcm_mod, "enter") as mock_enter,
        ):
            res = asyncio.run(lcm_mod.loadCustomModule(proxy_session, None, None, []))
    finally:
        _TASK_REGISTRY.pop("async_custom_sync_proxy", None)

    assert res is None
    sync_client.start_task.assert_called_once()
    assert sync_client.start_task.call_args.kwargs["config"] == {"val": 42}
    # Non-blocking start must call enter() so TUI doesn't wipe the message
    mock_enter.assert_called_once()


def test_loadCustomModule_blocking_wait_catches_cancelled_error_and_stops_task(tmp_path):
    mod_file = tmp_path / "blocking_mod.py"
    mod_file.write_text("def blocking_mod(session, event, stdin_fd, pred): pass\n", encoding="utf-8")

    fake_client = MagicMock()
    fake_client.start_task = AsyncMock()
    fake_client.get_task = AsyncMock(return_value={"task": {"state": "running"}})
    fake_client.stop_task = AsyncMock(return_value={"stopped": [99]})
    proxy_session = SimpleNamespace(
        _executor_client=fake_client,
        getSessionData=AsyncMock(return_value={"shared": {"customModules": [str(mod_file)]}}),
        setSessionData=AsyncMock(),
    )

    with (
        patch.object(lcm_mod, "banner"),
        patch.object(lcm_mod, "read", return_value=3),
        patch.object(
            lcm_mod,
            "run_custom_module_async",
            new_callable=AsyncMock,
            return_value={"mode": "modern_task", "task_id": 99, "blocking": True},
        ),
        patch.object(lcm_mod.asyncio, "sleep", new_callable=AsyncMock, side_effect=asyncio.CancelledError),
    ):
        res = asyncio.run(lcm_mod.loadCustomModule(proxy_session, None, None, []))

    assert res is None
    fake_client.stop_task.assert_awaited_once_with(task_id=99)

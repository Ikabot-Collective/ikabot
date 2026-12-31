#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import importlib.util
import json
import logging
import os
import pickle
import signal
import socket
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import psutil
import pytest
import requests

from ikabot.client import AsyncExecutorClient, ExecutorClient
from ikabot.executor.context import current_task_id
from ikabot.executor.legacy_adapter import (
    _BOOTSTRAP_TOKEN_ENV,
    _LEGACY_CHILDREN,
    _detach_after_event,
    _has_real_windows_console,
    _run_legacy_child,
    inspect_custom_module,
    reap_legacy_children,
    run_custom_module,
    spawn_legacy_custom_module,
)
from ikabot.executor.protocol import sync_read_message, sync_write_message
from ikabot.executor.server import ExecutorServer
from ikabot.function import (
    importExportCookie,
    killTasks,
    loadCustomModule,
    logs as logs_mod,
    vacationMode,
    webServer,
)
from ikabot.helpers import botComm
from ikabot.helpers.decorators import _TASK_REGISTRY, task
from ikabot.helpers.logging import getLogger
from ikabot.helpers.sessionStorage import init_storage
from ikabot.helpers.varios import wait


def _mock_response(
    body,
    status_code=200,
    url="https://s1-en.ikariam.gameforge.com/index.php?",
    headers=None,
):
    content = body.encode("utf-8") if isinstance(body, str) else body
    return httpx.Response(
        status_code,
        content=content,
        headers=headers or {},
        request=httpx.Request("GET", url),
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_condition(predicate, timeout=5.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


# ---------------------------------------------------------------------------
# 1. Legacy raw custom-module subprocess E2E tests
# ---------------------------------------------------------------------------

def test_legacy_raw_custom_module_subprocess_e2e(tmp_path, monkeypatch):
    """E2E subprocess test: real legacy raw (session, event, stdin_fd, predetermined_input)
    custom module connects via SyncProxySession, calls session.get(), registers as
    legacy_process in TaskManager, updates status/info, and terminates cleanly via stop_task.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    mod_file = tmp_path / "raw_custom_mod.py"
    mod_file.write_text(
        "import os, sys, time\n"
        "from ikabot.helpers.signals import setInfoSignal\n"
        "\n"
        "def raw_custom_mod(session, event, stdin_fd, predetermined_input):\n"
        "    assert isinstance(stdin_fd, int) and stdin_fd >= 0\n"
        "    sys.stdin = os.fdopen(stdin_fd)\n"
        "    label = predetermined_input.pop(0) if predetermined_input else 'none'\n"
        "    html = session.get('view=city')\n"
        "    assert 'legacy-ok-marker' in html\n"
        "    session.setStatus('configured:' + label)\n"
        "    setInfoSignal(session, 'info:' + label)\n"
        "    event.set()\n"
        "    session.setStatus('running:' + label)\n"
        "    while True:\n"
        "        time.sleep(0.1)\n",
        encoding="utf-8",
    )

    kind, mod_name, _, reg_task = inspect_custom_module(str(mod_file))
    assert kind == "legacy_raw"
    assert mod_name == "raw_custom_mod"
    assert reg_task is None

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        spawned_pid = None
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="legacy-e2e") as aclient:
                info = await aclient.attach_session(
                    email="legacy@example.com",
                    world="s1-en",
                    player="LegacyHero",
                    word="Alpha",
                    cookies={"ikariam": "ck-leg", "PHPSESSID": "php-leg"},
                )
                ak = info["account_key"]
                srv_sess = server.session_manager.get_session(ak)
                srv_sess.s.get = AsyncMock(
                    return_value=_mock_response("<html>legacy-ok-marker</html>", 200)
                )

                pred = ["alpha", "leftover"]

                def _launch():
                    with ExecutorClient(data_dir=tmp_path, client_name="legacy-launcher") as sclient:
                        sproxy = sclient.proxy_session(info)
                        return run_custom_module(
                            sproxy,
                            str(mod_file),
                            predetermined_input=pred,
                            event_timeout=15.0,
                        )

                result = await asyncio.to_thread(_launch)
                spawned_pid = result["os_pid"]

                assert result["mode"] == "legacy_process"
                assert result["action"] == "lcm_raw_custom_mod"
                assert isinstance(result["task_id"], int)
                assert result["pid"] == result["task_id"]
                assert isinstance(spawned_pid, int) and spawned_pid > 0
                assert pred == ["leftover"]
                assert srv_sess.s.get.called

                # Wait briefly for post-event.set() status update
                deadline = time.monotonic() + 5.0
                task_dict = None
                while time.monotonic() < deadline:
                    task_dict = (await aclient.get_task(result["task_id"]))["task"]
                    if task_dict["status"] == "running:alpha":
                        break
                    await asyncio.sleep(0.05)

                assert task_dict is not None
                assert task_dict["kind"] == "legacy_process"
                assert task_dict["state"] == "running"
                assert task_dict["action"] == "lcm_raw_custom_mod"
                assert task_dict["os_pid"] == spawned_pid
                assert task_dict["status"] == "running:alpha"
                assert task_dict["info"] == "info:alpha"
                assert psutil.pid_exists(spawned_pid)

                # Terminate cleanly via stop_task RPC
                stopped = await aclient.stop_task(task_id=result["task_id"])
                assert stopped["stopped"] == [result["task_id"]]

                final_task = (await aclient.get_task(result["task_id"]))["task"]
                assert final_task["state"] == "cancelled"

                # Verify OS process is gone
                assert await asyncio.to_thread(
                    _wait_for_condition,
                    lambda: not psutil.pid_exists(spawned_pid),
                    3.0,
                )
        finally:
            if spawned_pid and psutil.pid_exists(spawned_pid):
                try:
                    psutil.Process(spawned_pid).kill()
                except Exception:
                    pass
            await server.stop()

    asyncio.run(_run())


def test_legacy_raw_custom_module_short_lived_finishes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    mod_file = tmp_path / "short_raw_mod.py"
    mod_file.write_text(
        "def short_raw_mod(session, event, stdin_fd, predetermined_input):\n"
        "    session.setStatus('done-once')\n"
        "    event.set()\n",
        encoding="utf-8",
    )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="short-e2e") as aclient:
                info = await aclient.attach_session(
                    email="short@example.com",
                    world="s2-en",
                    player="ShortHero",
                    word="Beta",
                    cookies={"ikariam": "ck-s", "PHPSESSID": "php-s"},
                )

                def _launch():
                    with ExecutorClient(data_dir=tmp_path, client_name="short-launcher") as sclient:
                        return run_custom_module(
                            sclient.proxy_session(info),
                            str(mod_file),
                            event_timeout=15.0,
                        )

                result = await asyncio.to_thread(_launch)
                tid = result["task_id"]
                assert result["mode"] == "legacy_process"
                assert result["action"] == "lcm_short_raw_mod"

                deadline = time.monotonic() + 5.0
                final_task = None
                while time.monotonic() < deadline:
                    final_task = (await aclient.get_task(tid))["task"]
                    if final_task["state"] == "finished":
                        break
                    await asyncio.sleep(0.05)
                assert final_task is not None
                assert final_task["state"] == "finished"
                assert final_task["status"] == "done-once"
        finally:
            await server.stop()

    asyncio.run(_run())


def test_legacy_subprocess_sync_shims_for_async_helpers(tmp_path, monkeypatch):
    """Gate 3 E2E test: a raw sync legacy custom module running in the isolated
    subprocess synchronously calls converted async I/O helpers (wait,
    getIdsOfCities, getAvailableShips, sendToBot) via the `_in_legacy_async`
    ContextVar shim with zero duplicated helper code.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    mod_file = tmp_path / "legacy_shim_mod.py"
    mod_file.write_text(
        "from ikabot.helpers.botComm import sendToBot\n"
        "from ikabot.helpers.naval import getAvailableShips\n"
        "from ikabot.helpers.pedirInfo import getIdsOfCities\n"
        "from ikabot.helpers.process import set_child_mode\n"
        "from ikabot.helpers.varios import wait\n"
        "\n"
        "def legacy_shim_mod(session, event, stdin_fd, predetermined_input):\n"
        "    set_child_mode(session)\n"
        "    wait(0.05)\n"
        "    ids, cities = getIdsOfCities(session)\n"
        "    ships = getAvailableShips(session)\n"
        "    sendToBot(session, 'nested-async-shim-check')\n"
        "    city_name = cities[ids[0]]['name']\n"
        "    session.setStatus(f'cities={ids}|name={city_name}|ships={ships}')\n"
        "    event.set()\n",
        encoding="utf-8",
    )

    sample_html = (
        'relatedCityData: JSON.parse(\'{\\"city_101\\":{\\"id\\":101,\\"name\\":\\"Athens\\",'
        '\\"coords\\":\\"[50:50] \\",\\"tradegood\\":\\"1\\",\\"relationship\\":\\"ownCity\\"}'
        ',\\"additionalInfo\\":{}}\') '
        '<span id="js_GlobalMenu_freeTransporters">42</span>'
    )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="shim-e2e") as aclient:
                info = await aclient.attach_session(
                    email="shim@example.com",
                    world="s9-en",
                    player="ShimHero",
                    word="Iota",
                    cookies={"ikariam": "ck-shim", "PHPSESSID": "php-shim"},
                )
                ak = info["account_key"]
                srv_sess = server.session_manager.get_session(ak)
                srv_sess.s.get = AsyncMock(
                    return_value=_mock_response(sample_html, 200)
                )

                def _launch():
                    with ExecutorClient(data_dir=tmp_path, client_name="shim-launcher") as sclient:
                        return run_custom_module(
                            sclient.proxy_session(info),
                            str(mod_file),
                            event_timeout=15.0,
                        )

                result = await asyncio.to_thread(_launch)
                tid = result["task_id"]
                assert result["mode"] == "legacy_process"
                assert result["action"] == "lcm_legacy_shim_mod"

                deadline = time.monotonic() + 5.0
                final_task = None
                while time.monotonic() < deadline:
                    final_task = (await aclient.get_task(tid))["task"]
                    if final_task["state"] == "finished":
                        break
                    await asyncio.sleep(0.05)

                assert final_task is not None
                assert final_task["state"] == "finished"
                assert final_task["status"] == "cities=['101']|name=Athens|ships=42"
        finally:
            await server.stop()

    asyncio.run(_run())


def test_custom_modules_written_before_asyncio(tmp_path, monkeypatch):
    """The menu waits while the module asks its questions, and the helpers that are
    async now still work without ``await``, with and without ``@configurator`` and in
    the threads of the module. An error before the task starts reaches the menu.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    raw_mod = tmp_path / "old_raw_mod.py"
    raw_mod.write_text(
        "import threading\n"
        "import time\n"
        "from ikabot.helpers.varios import *\n"
        "\n"
        "def in_thread(session):\n"
        "    start = time.monotonic()\n"
        "    wait(0.3)\n"
        "    session.setStatus('waited' if time.monotonic() - start > 0.25 else 'did not wait')\n"
        "\n"
        "def old_raw_mod(session, event, stdin_fd, predetermined_input):\n"
        "    time.sleep(0.7)  # the user is answering\n"
        "    event.set()\n"
        "    threading.Timer(0.2, in_thread, args=(session,)).start()\n"
        "    wait(60)  # must not stop the thread\n",
        encoding="utf-8",
    )
    # same name as a task of ikabot, which must not be replaced in the menu
    configurator_mod = tmp_path / "trainSpies.py"
    configurator_mod.write_text(
        "import time\n"
        "from ikabot.helpers.decorators import configurator, task\n"
        "from ikabot.helpers.varios import *\n"
        "\n"
        "@task('trainSpies')\n"
        "def do_it(session, seconds):\n"
        "    start = time.monotonic()\n"
        "    wait(seconds)\n"
        "    session.setStatus('waited' if time.monotonic() - start > 0.25 else 'did not wait')\n"
        "    time.sleep(60)\n"
        "\n"
        "@configurator\n"
        "def trainSpies(session, event, stdin_fd, predetermined_input):\n"
        "    wait(0.7)  # the user is answering\n"
        "    return {'session': session, 'seconds': 0.3}\n",
        encoding="utf-8",
    )
    failing_mod = tmp_path / "old_failing_mod.py"
    failing_mod.write_text(
        "from ikabot.helpers.decorators import configurator\n"
        "from ikabot.helpers.varios import *\n"
        "\n"
        "@configurator\n"
        "def old_failing_mod(session, event, stdin_fd, predetermined_input):\n"
        "    raise ValueError('bad answer')\n",
        encoding="utf-8",
    )
    own_task = object()
    monkeypatch.setitem(_TASK_REGISTRY, "trainSpies", own_task)

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="old-e2e") as aclient:
                info = await aclient.attach_session(
                    email="old@example.com",
                    world="s1-en",
                    player="OldHero",
                    word="Alpha",
                    cookies={"ikariam": "ck-o", "PHPSESSID": "php-o"},
                )

                def _launch(mod_file):
                    with ExecutorClient(data_dir=tmp_path, client_name="old-launcher") as sclient:
                        return run_custom_module(
                            sclient.proxy_session(info), str(mod_file), event_timeout=15.0
                        )

                async def _status_of(mod_file):
                    result = await asyncio.to_thread(_launch, mod_file)
                    assert result["mode"] == "legacy_process"
                    deadline = time.monotonic() + 5.0
                    status = None
                    while time.monotonic() < deadline:
                        status = (await aclient.get_task(result["task_id"]))["task"]["status"]
                        if "wait" in status:
                            break
                        await asyncio.sleep(0.05)
                    await aclient.stop_task(task_id=result["task_id"])
                    return status

                statuses = await asyncio.gather(_status_of(raw_mod), _status_of(configurator_mod))
                assert statuses == ["waited", "waited"]
                assert _TASK_REGISTRY["trainSpies"] is own_task
                with pytest.raises(RuntimeError, match="bad answer"):
                    await asyncio.to_thread(_launch, failing_mod)
        finally:
            await server.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Modern @configurator/@task custom module + loadCustomModule integration
# ---------------------------------------------------------------------------

def test_modern_custom_module_runs_inside_executor_with_lcm_label(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    mod_file = tmp_path / "modern_custom_mod.py"
    mod_file.write_text(
        "from ikabot.helpers.decorators import configurator, task\n"
        "from ikabot.helpers.varios import wait\n"
        "\n"
        "@configurator\n"
        "def modern_custom_mod(session, event, stdin_fd, predetermined_input):\n"
        "    tag = predetermined_input.pop(0) if predetermined_input else 'default'\n"
        "    return {'session': session, 'tag': tag}\n"
        "\n"
        "@task('modern_custom_mod')\n"
        "async def do_modern(session, tag):\n"
        "    html = await session.get('view=city')\n"
        "    assert 'modern-html' in html\n"
        "    session.setStatus('modern:' + tag)\n"
        "    await wait(60)\n",
        encoding="utf-8",
    )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="modern-e2e") as aclient:
                info = await aclient.attach_session(
                    email="modern@example.com",
                    world="s3-en",
                    player="ModernHero",
                    word="Gamma",
                    cookies={"ikariam": "ck-m", "PHPSESSID": "php-m"},
                )
                ak = info["account_key"]
                srv_sess = server.session_manager.get_session(ak)
                srv_sess.s.get = AsyncMock(
                    return_value=_mock_response("<html>modern-html</html>", 200)
                )

                def _launch():
                    with ExecutorClient(data_dir=tmp_path, client_name="modern-launcher") as sclient:
                        sproxy = sclient.proxy_session(info)
                        return run_custom_module(
                            sproxy,
                            str(mod_file),
                            predetermined_input=["rocket"],
                        )

                result = await asyncio.to_thread(_launch)
                assert result["mode"] == "modern_task"
                assert result["task"] == "lcm_modern_custom_mod"
                tid = result["task_id"]

                deadline = time.monotonic() + 3.0
                task_dict = None
                while time.monotonic() < deadline:
                    task_dict = (await aclient.get_task(tid))["task"]
                    if task_dict["status"] == "modern:rocket":
                        break
                    await asyncio.sleep(0.05)

                assert task_dict is not None
                assert task_dict["kind"] == "async"
                assert task_dict["action"] == "lcm_modern_custom_mod"
                assert task_dict["status"] == "modern:rocket"
                assert task_dict["config"] == {"tag": "rocket"}
                assert srv_sess.s.get.called

                stopped = await aclient.stop_task(task_id=tid)
                assert stopped["stopped"] == [tid]
                assert (await aclient.get_task(tid))["task"]["state"] == "cancelled"
        finally:
            await server.stop()
            _TASK_REGISTRY.pop("modern_custom_mod", None)

    asyncio.run(_run())


def test_loadCustomModule_routes_through_legacy_adapter_for_proxy_session(tmp_path):
    mod_file = tmp_path / "demo_mod.py"
    mod_file.write_text("def demo_mod(session, event, stdin_fd, predetermined_input): pass\n", encoding="utf-8")

    fake_client = MagicMock()
    proxy_session = SimpleNamespace(
        _executor_client=fake_client,
        getSessionData=lambda: {"shared": {"customModules": [str(mod_file)]}},
        setSessionData=MagicMock(),
    )

    with (
        patch.object(
            loadCustomModule,
            "tui_select",
            new_callable=AsyncMock,
            return_value=("run", str(mod_file)),
        ),
        patch.object(loadCustomModule, "tui_message", new_callable=AsyncMock) as mock_msg,
        patch.object(
            loadCustomModule,
            "run_custom_module_async",
            new_callable=AsyncMock,
            return_value={"mode": "modern_task", "task_id": 42, "blocking": False},
        ) as mock_run,
    ):
        res = asyncio.run(loadCustomModule.loadCustomModule(proxy_session, event=None))

    assert res is None
    mock_run.assert_called_once()
    assert mock_run.call_args.args[0] is proxy_session
    assert mock_run.call_args.args[1] == str(mod_file)
    assert mock_run.call_args.kwargs["name"] == "demo_mod"
    mock_msg.assert_awaited_once()


# ---------------------------------------------------------------------------
# 3. killTasks unit/integration test (stop_task RPC + config export)
# ---------------------------------------------------------------------------

def test_killTasks_uses_stop_task_rpc_and_preserves_config_export(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    started_ev = threading.Event()

    @task("_test_kill_target")
    async def kill_target(session, minutes=10):
        session.setStatus(f"watching every {minutes}m")
        started_ev.set()
        await wait(60)

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="kill-test") as aclient:
                info = await aclient.attach_session(
                    email="kill@example.com",
                    world="s4-en",
                    player="KillHero",
                    word="Delta",
                    cookies={"ikariam": "ck-k", "PHPSESSID": "php-k"},
                )
                ak = info["account_key"]
                started = await aclient.start_task(
                    "_test_kill_target", {"minutes": 15}, account_key=ak
                )
                tid = started["task_id"]
                await asyncio.to_thread(started_ev.wait, 2.0)

                # New killTasks flow:
                # 1) ("save_all", None) -> save the task configs, with all of them marked
                # 2) ("task", 0) -> open task 0 config/detail view:
                #      action 1: "save" (saves single task config and stays in detail view)
                #      action 2: "kill" (stops task 0 immediately via RPC with no confirm)
                select_answers = iter([("save_all", None), ("task", 0)])
                view_actions = iter(["save", "kill"])
                viewed_bodies = []
                viewed_actions = []

                async def _fake_view(title, body, **kw):
                    viewed_bodies.append(body)
                    viewed_actions.append(kw.get("actions"))
                    return next(view_actions)

                def _run_kill_tasks():
                    with (
                        ExecutorClient(data_dir=tmp_path, client_name="kill-ui") as sclient,
                        patch.object(
                            killTasks,
                            "tui_select",
                            new_callable=AsyncMock,
                            side_effect=lambda *a, **kw: next(select_answers),
                        ),
                        patch.object(
                            killTasks,
                            "tui_multi_select",
                            new_callable=AsyncMock,
                            side_effect=lambda _title, options, **kw: [o[0] for o in options],
                        ),
                        patch.object(killTasks, "tui_view", side_effect=_fake_view),
                        patch.object(killTasks, "tui_message", new_callable=AsyncMock),
                        patch.object(killTasks, "run") as mock_os_kill,
                    ):
                        sproxy = sclient.proxy_session(info)
                        asyncio.run(killTasks.killTasks(sproxy, event=None))
                        mock_os_kill.assert_not_called()

                await asyncio.to_thread(_run_kill_tasks)

                assert viewed_actions[0] == [
                    ("back", "Back"),
                    ("save", "Save config"),
                    ("kill", "Kill task"),
                ]

                # Verify task was cancelled via Executor stop_task RPC
                after = (await aclient.get_task(tid))["task"]
                assert after["state"] == "cancelled"

                # Verify exported config files exist in ~/.ikabot/tasks/
                tasks_dir = tmp_path / ".ikabot" / "tasks"
                saved_files = list(tasks_dir.glob("*.json"))
                assert len(saved_files) >= 2
                all_cfg_files = [f for f in saved_files if f.name.endswith("_all.json")]
                assert len(all_cfg_files) == 1
                batch = json.loads(all_cfg_files[0].read_text(encoding="utf-8"))
                assert batch[0]["task"] == "_test_kill_target"
                assert batch[0]["config"] == {"minutes": 15}

                assert any(f"Task ID: {tid}" in b for b in viewed_bodies)
        finally:
            await server.stop()
            _TASK_REGISTRY.pop("_test_kill_target", None)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. logs unit/integration test (set_log_level & get_logs RPC)
# ---------------------------------------------------------------------------

def test_logs_uses_executor_rpc_set_log_level_and_get_logs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    prev_level = logging.getLogger().level

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            getLogger("test.logs_rpc").warning("executor-rpc-log-sentinel")

            # Choose: "level" -> 1 (INFO), then "view" (View logs), then None (Back)
            answers = iter(["level", 1, "view", None])

            def _run_logs():
                with (
                    ExecutorClient(data_dir=tmp_path, client_name="logs-ui") as sclient,
                    patch.object(
                        logs_mod,
                        "tui_select",
                        new_callable=AsyncMock,
                        side_effect=lambda *a, **kw: next(answers),
                    ),
                    patch.object(logs_mod, "tui_message", new_callable=AsyncMock),
                    patch.object(logs_mod, "tui_view", new_callable=AsyncMock),
                ):
                    sproxy = sclient.proxy_session(("a@b.com", "Hero", "1", "en"))
                    asyncio.run(logs_mod.logs(sproxy, event=None))

            await asyncio.to_thread(_run_logs)
            assert logging.getLogger().level == logging.INFO

            # Also verify viewLogs falls back to records when tail is empty
            mock_client = MagicMock()
            mock_client.set_log_level = AsyncMock(return_value={"level": "DEBUG"})
            mock_client.get_logs = AsyncMock(
                return_value={
                    "tail": "",
                    "records": [{"message": "ring-buffer-line-123"}],
                    "log_file": "/fake/ikabot.log",
                }
            )
            fake_proxy = SimpleNamespace(_executor_client=mock_client)
            viewed = []
            with patch.object(
                logs_mod,
                "tui_view",
                new_callable=AsyncMock,
                side_effect=lambda title, body, **_kw: viewed.append(body),
            ):
                await logs_mod.viewLogs(fake_proxy)
            mock_client.get_logs.assert_called_once()
            assert any("ring-buffer-line-123" in b for b in viewed)
        finally:
            logging.getLogger().setLevel(prev_level)
            await server.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. importExportCookie & vacationMode: zero session.s.* access
# ---------------------------------------------------------------------------

def test_zero_direct_session_s_accesses_in_owned_modules():
    repo_root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..")
    )
    for rel in (
        os.path.join("ikabot", "function", "importExportCookie.py"),
        os.path.join("ikabot", "function", "vacationMode.py"),
        os.path.join("ikabot", "helpers", "botComm.py"),
    ):
        with open(os.path.join(repo_root, rel), "r", encoding="utf-8") as f:
            source = f.read()
        assert "session.s." not in source, f"Found forbidden 'session.s.' access in {rel}"


def test_importExportCookie_uses_import_ikariam_cookie_and_session_data(capsys):
    class ProxyWithoutS:
        host = "s1-en.ikariam.gameforge.com"
        servidor = "en"
        word = "Alpha"
        username = "Hero"

        def __init__(self):
            self.imported = []
            self.get_calls = 0

        def import_ikariam_cookie(self, cookie):
            self.imported.append(cookie)
            if cookie == "good-cookie":
                return {"ok": True, "previous_alive": True, "message": "ok"}
            return {
                "ok": False,
                "previous_alive": True,
                "message": "Invalid cookie, kept previous.",
            }

        def get(self, *args, **kwargs):
            self.get_calls += 1
            return "<html>ok</html>"

        def getSessionData(self):
            return {"cookies": {"ikariam": "exported-ck-999"}}

    proxy = ProxyWithoutS()
    with (
        patch.object(
            importExportCookie,
            "tui_form",
            new_callable=AsyncMock,
            return_value={"cookie": "ikariam=good-cookie"},
        ),
        patch.object(importExportCookie, "tui_message", new_callable=AsyncMock),
    ):
        asyncio.run(importExportCookie.importCookie(proxy))
    assert proxy.imported == ["good-cookie"]
    assert proxy.get_calls == 1

    # Invalid cookie path
    with (
        patch.object(
            importExportCookie,
            "tui_form",
            new_callable=AsyncMock,
            return_value={"cookie": "bad-cookie"},
        ),
        patch.object(importExportCookie, "tui_message", new_callable=AsyncMock),
    ):
        asyncio.run(importExportCookie.importCookie(proxy))
    assert proxy.imported == ["good-cookie", "bad-cookie"]
    assert proxy.get_calls == 1  # did not call session.get() on failure

    # Dynamic single-screen configurator form (import + export + cancel)
    captured_iec = {}

    async def _cap_iec(title, fields, **kwargs):
        captured_iec["fields"] = list(fields)
        return None

    with patch.object(importExportCookie, "tui_form", new_callable=AsyncMock, side_effect=_cap_iec):
        assert asyncio.run(importExportCookie.importExportCookie(proxy, None, None, [])) is None
    iec_by_key = {f.key: f for f in captured_iec["fields"]}
    assert iec_by_key["cookie"].indent == 2
    assert iec_by_key["cookie"].required is True
    assert iec_by_key["cookie"].visible_when({"action": "import"}) is True
    assert iec_by_key["cookie"].visible_when({"action": "export"}) is False

    # Export cookie path via configurator (reads via getSessionData, no session.s)
    viewed_export = []
    with (
        patch.object(
            importExportCookie,
            "tui_form",
            new_callable=AsyncMock,
            return_value={"action": "export", "cookie": ""},
        ),
        patch.object(
            importExportCookie,
            "tui_view",
            new_callable=AsyncMock,
            side_effect=lambda title, body, **_kw: viewed_export.append(body),
        ),
        patch.object(
            importExportCookie, "tui_confirm", new_callable=AsyncMock, return_value=False
        ),
    ):
        asyncio.run(importExportCookie.importExportCookie(proxy, None, None, []))
    assert any("ikariam=exported-ck-999" in b for b in viewed_export)


def test_vacationMode_uses_raw_request():
    class ProxyWithoutS:
        def __init__(self, post_text, get_text=""):
            self.raw_calls = []
            self.saved = []
            self._post_text = post_text
            self._get_text = get_text

        async def get(self):
            return 'actionRequest: "tok-vm-1"'

        async def raw_request(self, method, url="", params=None, payload=None, allow_redirects=True, **kw):
            self.raw_calls.append((method, url, payload, allow_redirects))
            return SimpleNamespace(text=self._post_text if method == "POST" else self._get_text)

        async def getSessionData(self):
            return {"actionRequestToken": "tok-vm-1", "shared": {"x": 1}}

        async def setSessionData(self, data):
            self.saved.append(dict(data))

    async def _run():
        # Case 1: POST response directly indicates vacation mode
        proxy1 = ProxyWithoutS(post_text="<html>nologin_umod</html>")
        with patch.object(vacationMode, "getCity", return_value={"id": "42"}):
            assert await vacationMode.activateVacationMode(proxy1) is True
        assert len(proxy1.raw_calls) == 1
        method, url, payload, allow_redirects = proxy1.raw_calls[0]
        assert method == "POST"
        assert url == ""
        assert payload["action"] == "ActivateVacationMode"
        assert payload["actionRequest"] == "tok-vm-1"
        assert payload["currentCityId"] == "42"
        assert allow_redirects is False
        assert proxy1.saved == [{}]

        # Case 2: POST doesn't contain nologin_umod, falls back to raw GET check
        proxy2 = ProxyWithoutS(post_text="", get_text='actionRequest: "still-logged-in"')
        with patch.object(vacationMode, "getCity", return_value={"id": "42"}):
            assert await vacationMode.activateVacationMode(proxy2) is False
        assert [c[0] for c in proxy2.raw_calls] == ["POST", "GET"]
        assert proxy2.raw_calls[1][3] is False

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. botComm: get_current_task_id() + photo upload without mutating session.s.headers
# ---------------------------------------------------------------------------

def test_botComm_task_id_and_photo_upload_never_mutates_session_s_headers():
    original_headers = {"Host": "s1-en.ikariam.gameforge.com", "Connection": "keep-alive"}
    session_with_s = SimpleNamespace(
        servidor="en",
        word="Alpha",
        username="BotHero",
        padre=False,
        s=SimpleNamespace(headers=dict(original_headers)),
        getSessionData=lambda: {
            "shared": {
                "telegram": {"botToken": "123:ABC", "chatId": "999"},
            },
            "proxy": {"set": True, "conf": {"https": "http://127.0.0.1:8888"}},
        },
    )

    created_clients = []

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            self.init_kwargs = dict(kwargs)
            self.get = AsyncMock(return_value=SimpleNamespace(status_code=200))
            self.post = AsyncMock(return_value=SimpleNamespace(status_code=200))
            created_clients.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _run():
        with patch.object(botComm.httpx, "AsyncClient", _FakeAsyncClient):
            # Inside Executor context: message includes Executor task_id (77)
            tok = current_task_id.set(77)
            try:
                await botComm.sendToBot(session_with_s, "attack incoming")
            finally:
                current_task_id.reset(tok)
            sent_text = created_clients[-1].get.call_args.kwargs["params"]["text"]
            assert "77" in sent_text
            assert "attack incoming" in sent_text

            # Outside Executor context: falls back to os.getpid()
            await botComm.sendToBot(session_with_s, "outside-msg")
            sent_text = created_clients[-1].get.call_args.kwargs["params"]["text"]
            assert str(os.getpid()) in sent_text

            # Photo upload: uses standalone httpx.AsyncClient, preserves session.s.headers untouched
            await botComm.sendToBot(session_with_s, "solve captcha", Photo=b"\x89PNG\r\n\x1a\n")
            photo_client = created_clients[-1]
            photo_client.post.assert_called_once()
            assert photo_client.post.call_args.kwargs["headers"] == {"Connection": "close"}
            assert photo_client.init_kwargs.get("proxy") == "http://127.0.0.1:8888"
            assert session_with_s.s.headers == original_headers

            # ProxySession without .s attribute at all still uploads photos cleanly
            proxy_no_s = SimpleNamespace(
                servidor="en",
                word="Alpha",
                username="ProxyBotHero",
                padre=False,
                getSessionData=lambda: {
                    "shared": {"telegram": {"botToken": "123:ABC", "chatId": "999"}},
                },
            )
            await botComm.sendToBot(proxy_no_s, "proxy photo", Photo=b"\x89PNG")
            no_s_client = created_clients[-1]
            no_s_client.post.assert_called_once()
            assert "proxy" not in no_s_client.init_kwargs

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 7. webServer: werkzeug make_server clean cancellation, ID column & cache lock
# ---------------------------------------------------------------------------

@pytest.mark.skipif(importlib.util.find_spec("flask") is None, reason="flask not installed")
def test_webServer_make_server_clean_cancellation_and_id_table(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    cache_path = tmp_path / "ikabot.webcache"
    monkeypatch.setattr(webServer, "web_cache_file", str(cache_path))
    port = _free_port()

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="ws-test") as aclient:
                info = await aclient.attach_session(
                    email="ws@example.com",
                    world="s7-en",
                    player="WebHero",
                    word="Eta",
                    cookies={"ikariam": "ck-ws", "PHPSESSID": "php-ws"},
                )
                ak = info["account_key"]
                srv_sess = server.session_manager.get_session(ak)

                sandbox_payload = json.dumps(
                    [
                        ["updateGlobalData", {}],
                        [
                            "changeView",
                            [
                                "version",
                                '<ul class="tabmenu"><li>old</li></ul><div>body</div>',
                            ],
                        ],
                    ]
                )

                def _fake_get(url="", params=None, **_kw):
                    if str(url).endswith(".png"):
                        return _mock_response(
                            b"\x89PNG\r\n\x1a\nFAKEPNG",
                            200,
                            headers={"Content-Type": "image/png"},
                        )
                    return _mock_response(
                        sandbox_payload,
                        200,
                        headers={"Content-Type": "text/html"},
                    )

                srv_sess.get = AsyncMock(side_effect=_fake_get)
                srv_sess.warmConnections = MagicMock()

                started = await aclient.start_task(
                    "webServer",
                    {"port": str(port), "local_network_ip": "127.0.0.1"},
                    account_key=ak,
                )
                tid = started["task_id"]

                # Wait for make_server to bind and update status
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    t = (await aclient.get_task(tid))["task"]
                    if f"127.0.0.1:{port}" in t["status"]:
                        assert t["kind"] == "async"
                        break
                    await asyncio.sleep(0.05)

                # Query sandbox view: verify ID column and live Executor task_id
                resp = await asyncio.to_thread(
                    requests.get,
                    f"http://127.0.0.1:{port}/index.php?view=ikabotSandbox",
                    timeout=5.0,
                )
                assert resp.status_code == 200
                body = resp.text
                assert "<th>ID</th>" in body
                assert f"<td>{tid}</td>" in body
                assert "<td>webServer</td>" in body

                # Query an image twice to exercise thread-safe cache store & hit
                img1 = await asyncio.to_thread(
                    requests.get,
                    f"http://127.0.0.1:{port}/skin/test_icon.png",
                    timeout=5.0,
                )
                img2 = await asyncio.to_thread(
                    requests.get,
                    f"http://127.0.0.1:{port}/skin/test_icon.png",
                    timeout=5.0,
                )
                assert img1.content == b"\x89PNG\r\n\x1a\nFAKEPNG"
                assert img2.content == b"\x89PNG\r\n\x1a\nFAKEPNG"

                # Cancel via stop_task and verify rapid, clean server.shutdown()
                t0 = time.monotonic()
                stopped = await aclient.stop_task(task_id=tid)
                elapsed = time.monotonic() - t0
                assert stopped["stopped"] == [tid]
                assert elapsed < 3.0
                assert (await aclient.get_task(tid))["task"]["state"] == "cancelled"

                # Verify port is cleanly released and immediately re-bindable
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check_sock:
                    check_sock.bind(("127.0.0.1", port))

                # Verify cache file was atomically persisted on shutdown
                assert cache_path.is_file()
                with open(cache_path, "rb") as f:
                    persisted = pickle.load(f)
                assert any("test_icon.png" in k for k in persisted)
        finally:
            await server.stop()

    asyncio.run(_run())


def test_webServer_concurrent_cache_locking_no_corruption(tmp_path):
    cache_path = str(tmp_path / "shared_ikabot.webcache")
    errors = []
    barrier = threading.Barrier(8)

    def _worker(idx):
        try:
            barrier.wait(timeout=5.0)
            local_cache = {}
            for j in range(5):
                key = f"acct{idx}/img_{j}.png"
                local_cache[key] = f"PNGDATA-{idx}-{j}".encode("utf-8")
                webServer._save_web_cache(local_cache, cache_path=cache_path)
                loaded = webServer._load_web_cache(cache_path=cache_path)
                assert isinstance(loaded, dict)
                assert loaded.get(key) == local_cache[key]
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert not errors, f"Concurrent cache access raised errors: {errors}"
    final_cache = webServer._load_web_cache(cache_path=cache_path)
    assert len(final_cache) == 8 * 5
    for idx in range(8):
        for j in range(5):
            assert final_cache[f"acct{idx}/img_{j}.png"] == f"PNGDATA-{idx}-{j}".encode("utf-8")


def test_legacy_adapter_error_before_event_set_and_posix_setsid(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    # 1. Verify POSIX detach calls os.setsid()
    setsid_calls = []
    monkeypatch.setattr("ikabot.executor.legacy_adapter.os.name", "posix")
    monkeypatch.setattr("ikabot.executor.legacy_adapter.os.setsid", lambda: setsid_calls.append(1), raising=False)
    _detach_after_event()
    assert setsid_calls == [1]

    # Restore os.name for subprocess spawning on current platform
    monkeypatch.undo()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    # 2. Verify legacy module raising before event.set() reports error promptly
    bad_mod = tmp_path / "failing_raw_mod.py"
    bad_mod.write_text(
        "def failing_raw_mod(session, event, stdin_fd, predetermined_input):\n"
        "    raise RuntimeError('boom-before-event')\n",
        encoding="utf-8",
    )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="fail-e2e") as aclient:
                info = await aclient.attach_session(
                    email="fail@example.com",
                    world="s8-en",
                    player="FailHero",
                    word="Theta",
                    cookies={"ikariam": "ck-f", "PHPSESSID": "php-f"},
                )

                def _launch():
                    with ExecutorClient(data_dir=tmp_path, client_name="fail-launcher") as sclient:
                        return run_custom_module(
                            sclient.proxy_session(info),
                            str(bad_mod),
                            event_timeout=10.0,
                        )

                with pytest.raises(RuntimeError, match="boom-before-event"):
                    await asyncio.to_thread(_launch)

                # Confirm Executor recorded the failure state
                tasks = (await aclient.list_tasks(include_finished=True))["tasks"]
                assert len(tasks) == 1
                assert tasks[0]["action"] == "lcm_failing_raw_mod"
                assert tasks[0]["state"] == "failed"
                assert "boom-before-event" in (tasks[0]["error"] or "")
        finally:
            await server.stop()

    asyncio.run(_run())


@pytest.mark.skipif(importlib.util.find_spec("flask") is None, reason="flask not installed")
def test_multi_account_concurrent_webServers_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()
    monkeypatch.setattr(webServer, "web_cache_file", str(tmp_path / "multi.webcache"))

    port_a = _free_port()
    port_b = _free_port()
    while port_b == port_a:
        port_b = _free_port()

    sandbox_payload = json.dumps(
        [
            ["updateGlobalData", {}],
            ["changeView", ["version", '<ul class="tabmenu"></ul>']],
        ]
    )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="multi-ws") as aclient:
                info_a = await aclient.attach_session(
                    email="a@example.com",
                    world="s1-en",
                    player="Alice",
                    word="Alpha",
                    cookies={"ikariam": "ck-a", "PHPSESSID": "php-a"},
                )
                info_b = await aclient.attach_session(
                    email="b@example.com",
                    world="s2-en",
                    player="Bob",
                    word="Beta",
                    cookies={"ikariam": "ck-b", "PHPSESSID": "php-b"},
                )

                for info in (info_a, info_b):
                    sess = server.session_manager.get_session(info["account_key"])
                    sess.warmConnections = MagicMock()
                    sess.get = AsyncMock(
                        return_value=_mock_response(
                            sandbox_payload, 200, headers={"Content-Type": "text/html"}
                        )
                    )

                r_a = await aclient.start_task(
                    "webServer",
                    {"port": str(port_a), "local_network_ip": "127.0.0.1"},
                    account_key=info_a["account_key"],
                )
                r_b = await aclient.start_task(
                    "webServer",
                    {"port": str(port_b), "local_network_ip": "127.0.0.1"},
                    account_key=info_b["account_key"],
                )
                tid_a, tid_b = r_a["task_id"], r_b["task_id"]

                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    ta = (await aclient.get_task(tid_a))["task"]
                    tb = (await aclient.get_task(tid_b))["task"]
                    if str(port_a) in ta["status"] and str(port_b) in tb["status"]:
                        break
                    await asyncio.sleep(0.05)

                # Account A's sandbox lists ONLY tid_a, Account B's lists ONLY tid_b
                resp_a = await asyncio.to_thread(
                    requests.get,
                    f"http://127.0.0.1:{port_a}/index.php?view=ikabotSandbox",
                    timeout=5.0,
                )
                resp_b = await asyncio.to_thread(
                    requests.get,
                    f"http://127.0.0.1:{port_b}/index.php?view=ikabotSandbox",
                    timeout=5.0,
                )
                assert f"<td>{tid_a}</td>" in resp_a.text
                assert f"<td>{tid_b}</td>" not in resp_a.text
                assert f"<td>{tid_b}</td>" in resp_b.text
                assert f"<td>{tid_a}</td>" not in resp_b.text

                # Stop Account A's webServer; Account B keeps serving cleanly!
                await aclient.stop_task(task_id=tid_a)
                resp_b2 = await asyncio.to_thread(
                    requests.get,
                    f"http://127.0.0.1:{port_b}/index.php?view=ikabotSandbox",
                    timeout=5.0,
                )
                assert resp_b2.status_code == 200
                assert f"<td>{tid_b}</td>" in resp_b2.text

                await aclient.stop_task(task_id=tid_b)
        finally:
            await server.stop()

    asyncio.run(_run())


def test_windows_detach_after_event_checks_console_mode_and_redirects_streams(monkeypatch):
    monkeypatch.setattr("ikabot.executor.legacy_adapter.os.name", "nt")

    # Case 1: GetConsoleMode returns 0 (NUL/pipe where isatty() may be True) -> FreeConsole NOT called
    fake_k32_no_con = SimpleNamespace(
        GetStdHandle=MagicMock(return_value=123),
        GetConsoleMode=MagicMock(return_value=0),
        FreeConsole=MagicMock(),
    )
    fake_windll_no_con = SimpleNamespace(kernel32=fake_k32_no_con)
    monkeypatch.setattr("ikabot.executor.legacy_adapter.ctypes.windll", fake_windll_no_con, raising=False)
    assert _has_real_windows_console() is False
    _detach_after_event()
    fake_k32_no_con.FreeConsole.assert_not_called()

    # Case 2: Real Windows console -> redirects stdin/stdout/stderr to os.devnull AND calls FreeConsole
    fake_k32_real = SimpleNamespace(
        GetStdHandle=MagicMock(return_value=456),
        GetConsoleMode=MagicMock(return_value=1),
        FreeConsole=MagicMock(),
    )
    fake_windll_real = SimpleNamespace(kernel32=fake_k32_real)
    monkeypatch.setattr("ikabot.executor.legacy_adapter.ctypes.windll", fake_windll_real, raising=False)

    orig_in, orig_out, orig_err = sys.stdin, sys.stdout, sys.stderr
    try:
        assert _has_real_windows_console() is True
        _detach_after_event()
        fake_k32_real.FreeConsole.assert_called_once()
        # Standard streams were replaced with valid os.devnull streams; printing works cleanly
        assert sys.stdin is not orig_in
        assert sys.stdout is not orig_out
        assert sys.stderr is not orig_err
        print("post-FreeConsole print must not raise [WinError 6]", flush=True)
    finally:
        new_in, new_out, new_err = sys.stdin, sys.stdout, sys.stderr
        sys.stdin, sys.stdout, sys.stderr = orig_in, orig_out, orig_err
        for st in (new_in, new_out, new_err):
            if st not in (orig_in, orig_out, orig_err):
                try:
                    st.close()
                except Exception:
                    pass


def test_frozen_spawn_legacy_uses_popen_legacy_child_subcommand_and_tracks_child(tmp_path, monkeypatch):
    mod_file = tmp_path / "frozen_mod.py"
    mod_file.write_text("def frozen_mod(s, e, fd, p): e.set()\n", encoding="utf-8")

    captured = {}

    class _FakePopen:
        def __init__(self, cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["env"] = dict(kwargs.get("env") or {})
            self.pid = 91919
            self.returncode = None
            self._exited = threading.Event()
            # Connect back to the bootstrap socket from a background thread
            port = int(cmd[cmd.index("--bootstrap-port") + 1])
            token = captured["env"][_BOOTSTRAP_TOKEN_ENV]

            def _handshake():
                with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
                    sync_write_message(sock, {"token": token, "pid": self.pid})
                    with sock.makefile("rb") as rf:
                        payload = sync_read_message(rf)
                        captured["payload"] = payload
                    sync_write_message(sock, {"type": "registered", "task_id": 77, "os_pid": self.pid})
                    sync_write_message(sock, {"type": "event_set", "task_id": 77, "remaining_input": []})

            threading.Thread(target=_handshake, daemon=True).start()

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self._exited.wait(timeout=timeout)
            return self.returncode

    fake_session = SimpleNamespace(
        mail="f@example.com",
        username="FrozenHero",
        mundo="1",
        servidor="en",
        word="Alpha",
        host="s1-en.ikariam.gameforge.com",
        _executor_client=SimpleNamespace(
            _data_dir=str(tmp_path),
            _host="127.0.0.1",
            _port=54321,
            _authkey="k" * 64,
        ),
    )

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    fake_proc_holder = []

    def _make_popen(cmd, **kwargs):
        p = _FakePopen(cmd, **kwargs)
        fake_proc_holder.append(p)
        return p

    with (
        patch("ikabot.executor.legacy_adapter.subprocess.Popen", side_effect=_make_popen),
        patch("ikabot.executor.legacy_adapter.multiprocessing.get_context") as mock_mp,
    ):
        res = spawn_legacy_custom_module(fake_session, str(mod_file), event_timeout=5.0)

    mock_mp.assert_not_called()
    assert captured["cmd"][:3] == [sys.executable, "_legacy-child", "--bootstrap-port"]
    assert res["task_id"] == 77
    assert res["os_pid"] == 91919

    # Verify spawned handle is tracked and cleanly reaped once exited
    fake_proc = fake_proc_holder[0]
    assert 91919 in _LEGACY_CHILDREN
    fake_proc.returncode = 0
    fake_proc._exited.set()
    deadline = time.monotonic() + 2.0
    while 91919 in _LEGACY_CHILDREN and time.monotonic() < deadline:
        reap_legacy_children()
        time.sleep(0.02)
    assert 91919 not in _LEGACY_CHILDREN


def test_legacy_sigterm_handler_performs_no_rpc_in_signal_frame(tmp_path):
    """Verify _on_sigterm only sets a flag + raises SystemExit(0) without doing socket RPC
    inside the signal handler, and cancellation RPC happens safely in except SystemExit after close().
    """
    mod_file = tmp_path / "sigterm_mod.py"
    mod_file.write_text(
        "def sigterm_mod(session, event, stdin_fd, predetermined_input):\n"
        "    event.set()\n"
        "    raise RuntimeError('should be interrupted by sigterm')\n",
        encoding="utf-8",
    )

    installed_handlers = {}
    rpc_calls_during_handler = []
    rpc_events = []

    def fake_signal(sig, handler):
        installed_handlers[sig] = handler

    fake_sync_client = MagicMock()
    fake_sync_client.register_legacy_task.return_value = {"task_id": 55}
    fake_sync_client.proxy_session.return_value = SimpleNamespace(
        username="SigHero",
        account_key=("s@e.com", "SigHero", "1", "en"),
        setStatus=MagicMock(),
    )
    fake_sync_client.close.side_effect = lambda: rpc_events.append("close")
    fake_sync_client.update_legacy_task.side_effect = (
        lambda tid, **kw: rpc_events.append(("update", tid, kw))
    )

    fake_async_client = MagicMock()
    fake_async_client.connect = AsyncMock()
    fake_async_client.close = AsyncMock()
    fake_async_client.proxy_session.return_value = SimpleNamespace(setStatus=MagicMock())

    # Bootstrap server socket sending launch payload
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def _serve_bootstrap():
        conn, _ = srv.accept()
        with conn:
            with conn.makefile("rb") as rf:
                sync_read_message(rf)
            sync_write_message(
                conn,
                {
                    "filepath": str(mod_file),
                    "name": "sigterm_mod",
                    "action": "lcm_sigterm_mod",
                    "account_key": ["s@e.com", "SigHero", "1", "en"],
                    "word": "Alpha",
                    "session_host": "s1-en.ikariam.gameforge.com",
                    "executor_host": "127.0.0.1",
                    "executor_port": 54321,
                    "executor_authkey": "k" * 64,
                    "data_dir": str(tmp_path),
                    "predetermined_input": [],
                },
            )
            try:
                conn.recv(4096)
            except Exception:
                pass
        srv.close()

    t = threading.Thread(target=_serve_bootstrap, daemon=True)
    t.start()

    def _fake_load_module(filepath, name):
        def _entry(session, event, stdin_fd, pred):
            # Invoke the installed SIGTERM handler directly to verify zero RPC inside handler
            handler = installed_handlers[signal.SIGTERM]
            before_calls = len(rpc_events)
            try:
                handler(signal.SIGTERM, None)
            except SystemExit:
                rpc_calls_during_handler.extend(rpc_events[before_calls:])
                raise

        return name, SimpleNamespace(**{name: _entry})

    with (
        patch("ikabot.executor.legacy_adapter.signal.signal", side_effect=fake_signal),
        patch("ikabot.executor.legacy_adapter.ExecutorClient", return_value=fake_sync_client),
        patch("ikabot.executor.legacy_adapter.AsyncExecutorClient", return_value=fake_async_client),
        patch("ikabot.executor.legacy_adapter._load_module_file", side_effect=_fake_load_module),
        patch("ikabot.executor.legacy_adapter._install_legacy_async_shims"),
        patch("ikabot.executor.legacy_adapter.setLoggedInPlayer"),
    ):
        rc = _run_legacy_child(port, "tok-sig")

    t.join(timeout=2.0)
    assert rc == 0
    # Zero RPC or close calls occurred inside the signal handler itself
    assert rpc_calls_during_handler == []
    # Outside the signal handler (except SystemExit), client.close() ran BEFORE update_legacy_task(cancelled)
    assert ("update", 55, {"state": "cancelled"}) in rpc_events
    assert rpc_events.index("close") < rpc_events.index(("update", 55, {"state": "cancelled"}))


def test_normal_get_is_in_legacy_async_helper_targets_and_shimmed(monkeypatch):
    import importlib
    from ikabot.executor.legacy_adapter import (
        _LEGACY_ASYNC_HELPER_TARGETS,
        _install_legacy_async_shims,
    )
    from ikabot.web import session as session_mod

    assert any(
        mod == "ikabot.web.session" and "normal_get" in funcs
        for mod, funcs in _LEGACY_ASYNC_HELPER_TARGETS
    )

    saved = []
    for mod_path, func_names in _LEGACY_ASYNC_HELPER_TARGETS:
        mod = importlib.import_module(mod_path)
        for fname in func_names:
            if hasattr(mod, fname):
                saved.append((mod, fname, getattr(mod, fname)))

    async def _fake_normal_get(url, params=None):
        return f"resp:{url}:{params}"

    monkeypatch.setattr(session_mod, "normal_get", _fake_normal_get)
    loop = asyncio.new_event_loop()
    try:
        _install_legacy_async_shims(loop)
        assert session_mod.normal_get("https://example.test", params={"a": 1}) == "resp:https://example.test:{'a': 1}"
    finally:
        for mod, fname, orig_fn in saved:
            setattr(mod, fname, orig_fn)
        loop.close()


def test_spawn_legacy_custom_module_cancel_event_terminates_child(tmp_path):
    from ikabot.executor.legacy_adapter import (
        _run_legacy_custom_module_cancellable,
        spawn_legacy_custom_module,
    )

    mod_file = tmp_path / "cancel_mod.py"
    mod_file.write_text("def cancel_mod(session, event, stdin_fd, pred):\n    pass\n", encoding="utf-8")

    fake_session = SimpleNamespace(
        mail="u@e.com",
        username="U",
        mundo="1",
        servidor="en",
        word="Alpha",
        host="s1-en.ikariam.gameforge.com",
        _executor_client=SimpleNamespace(
            _host="127.0.0.1", _port=54321, _authkey="k" * 64, _data_dir=str(tmp_path)
        ),
    )

    # 1. Cancel during srv_sock.accept() loop
    fake_proc = MagicMock()
    fake_proc.pid = 42424
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0

    cancel_ev = threading.Event()
    cancel_ev.set()

    with (
        patch("ikabot.executor.legacy_adapter.subprocess.Popen", return_value=fake_proc),
        patch("ikabot.executor.legacy_adapter._track_legacy_child"),
    ):
        with pytest.raises(KeyboardInterrupt, match="Legacy custom module cancelled"):
            spawn_legacy_custom_module(
                fake_session, str(mod_file), cancel_event=cancel_ev
            )

    fake_proc.terminate.assert_called_once()
    fake_proc.wait.assert_called()

    # 2. Cancel during sync_read_message() loop (with fallback kill on TimeoutExpired)
    import subprocess as sp

    fake_proc2 = MagicMock()
    fake_proc2.pid = 42425
    fake_proc2.poll.return_value = None
    fake_proc2.wait.side_effect = [sp.TimeoutExpired("child", 1.0), -9]

    fake_conn = MagicMock()
    fake_conn.__enter__.return_value = fake_conn
    fake_conn.__exit__.return_value = False
    fake_rfile = MagicMock()
    fake_conn.makefile.return_value = fake_rfile

    fake_srv = MagicMock()
    fake_srv.getsockname.return_value = ("127.0.0.1", 55555)
    fake_srv.accept.return_value = (fake_conn, ("127.0.0.1", 55556))

    cancel_ev2 = threading.Event()
    captured_tokens = []

    def _capture_env(_cmd, **kwargs):
        captured_tokens.append(kwargs["env"]["IKABOT_LEGACY_BOOTSTRAP_TOKEN"])
        return fake_proc2

    def _fake_read(_rfile):
        if len(captured_tokens) == 1:
            tok = captured_tokens[0]
            captured_tokens.append("sent")
            return {"token": tok, "pid": 42425}
        cancel_ev2.set()
        raise socket.timeout("timed out")

    with (
        patch("ikabot.executor.legacy_adapter.socket.socket", return_value=fake_srv),
        patch("ikabot.executor.legacy_adapter.subprocess.Popen", side_effect=_capture_env),
        patch("ikabot.executor.legacy_adapter.sync_read_message", side_effect=_fake_read),
        patch("ikabot.executor.legacy_adapter.sync_write_message"),
        patch("ikabot.executor.legacy_adapter._track_legacy_child"),
    ):
        with pytest.raises(KeyboardInterrupt, match="Legacy custom module cancelled"):
            spawn_legacy_custom_module(
                fake_session, str(mod_file), cancel_event=cancel_ev2
            )

    fake_proc2.terminate.assert_called_once()
    fake_proc2.kill.assert_called_once()

    # 3. _run_legacy_custom_module_cancellable sets cancel_event and re-raises CancelledError
    saw_cancel = threading.Event()
    started = threading.Event()

    def _blocking_spawn(*_args, cancel_event=None, **_kwargs):
        started.set()
        assert cancel_event is not None
        assert cancel_event.wait(timeout=2.0)
        saw_cancel.set()
        raise KeyboardInterrupt("Legacy custom module cancelled")

    async def _run_cancel():
        with patch(
            "ikabot.executor.legacy_adapter.spawn_legacy_custom_module",
            side_effect=_blocking_spawn,
        ):
            t = asyncio.create_task(
                _run_legacy_custom_module_cancellable(fake_session, str(mod_file))
            )
            await asyncio.to_thread(started.wait, 2.0)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

    asyncio.run(_run_cancel())
    assert saw_cancel.is_set()


def test_run_modern_custom_module_async_suspends_tui_for_sync_non_native_only(tmp_path):
    import contextlib
    from ikabot.executor.legacy_adapter import run_modern_custom_module_async

    mod_file = tmp_path / "sync_cfg.py"
    mod_file.write_text("# dummy\n", encoding="utf-8")

    entered = []

    @contextlib.contextmanager
    def _fake_suspend():
        entered.append("enter")
        try:
            yield
        finally:
            entered.append("exit")

    def _sync_cfg(session, event, stdin_fd, predetermined_input):
        return None

    _sync_cfg._is_configurator = True
    _sync_cfg._tui_native = False

    fake_session = SimpleNamespace(
        mail="u@e.com",
        username="U",
        mundo="1",
        servidor="en",
        word="Alpha",
        host="s1-en.ikariam.gameforge.com",
        _executor_client=SimpleNamespace(
            _host="127.0.0.1", _port=54321, _authkey="k" * 64, _data_dir=str(tmp_path)
        ),
    )

    async def _run():
        with patch(
            "ikabot.executor.legacy_adapter._suspend_tui_screen_ctx",
            _fake_suspend,
        ):
            await run_modern_custom_module_async(
                fake_session, str(mod_file), name="sync_cfg", fn=_sync_cfg
            )
            assert entered == ["enter", "exit"]

            _sync_cfg._tui_native = True
            await run_modern_custom_module_async(
                fake_session, str(mod_file), name="sync_cfg", fn=_sync_cfg
            )
            assert entered == ["enter", "exit"]

    asyncio.run(_run())

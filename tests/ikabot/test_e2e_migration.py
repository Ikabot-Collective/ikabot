#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""End-to-end integration test for the complete Ikabot asyncio single-executor
multi-account migration (Gate 5).

Exercises:
1. One live ExecutorServer hosting 2 accounts (Account A & Account B added via
   login_with_token + attach_session).
2. Two concurrent AsyncExecutorClient subscribers receiving live push events.
3. CLI subcommands (`accounts list`, `tasks list`, `tasks info`, `tasks stop`)
   against that same live Executor.
4. A real legacy raw custom-module subprocess running concurrently alongside
   native async `@task`s (and invoking converted async helpers through the
   `_in_legacy_async` shim).
5. Single-account `session_expired` isolation: Account A expires -> cancels
   ONLY Account A's async task while Account B's async task and session keep
   running untouched.
6. Graceful Executor shutdown (`shutdown` RPC + `executor status`) leaving zero
   stray child OS processes.
"""

import asyncio
import io
import json
import time
from unittest.mock import AsyncMock, patch

import httpx
import psutil
import pytest

from ikabot.cli import run_cli
from ikabot.client import AsyncExecutorClient, ExecutorClient
from ikabot.executor.legacy_adapter import run_custom_module
from ikabot.executor.protocol import IKABOT_EXECUTOR_DIR_ENV
from ikabot.executor.server import ExecutorServer
from ikabot.helpers.decorators import _TASK_REGISTRY, task
from ikabot.helpers.sessionStorage import init_storage
from ikabot.helpers.varios import wait
from ikabot.web.session import Session, SessionExpiredError


def _mock_httpx_response(body: str, status_code: int = 200, url: str = "https://s1-en.ikariam.gameforge.com/index.php?"):
    return httpx.Response(
        status_code,
        content=body.encode("utf-8"),
        request=httpx.Request("GET", url),
    )


def _invoke_cli_sync(argv):
    out = io.StringIO()
    err = io.StringIO()
    with patch("sys.stdout", out), patch("sys.stderr", err):
        code = run_cli(argv)
    return code, out.getvalue(), err.getvalue()


def test_full_multi_account_executor_cli_legacy_and_expiry_e2e(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv(IKABOT_EXECUTOR_DIR_ENV, str(tmp_path))
    init_storage()

    # Legacy raw custom module invoking converted async helpers inside its subprocess
    legacy_mod = tmp_path / "e2e_legacy_worker.py"
    legacy_mod.write_text(
        "import time\n"
        "from ikabot.helpers.pedirInfo import getIdsOfCities\n"
        "from ikabot.helpers.process import set_child_mode\n"
        "from ikabot.helpers.varios import wait\n"
        "\n"
        "def e2e_legacy_worker(session, event, stdin_fd, predetermined_input):\n"
        "    set_child_mode(session)\n"
        "    wait(0.02)\n"
        "    ids, cities = getIdsOfCities(session)\n"
        "    session.setStatus(f'legacy-ok:{ids[0]}:{cities[ids[0]][\"name\"]}')\n"
        "    event.set()\n"
        "    while True:\n"
        "        time.sleep(0.1)\n",
        encoding="utf-8",
    )

    sample_city_html = (
        'relatedCityData: JSON.parse(\'{\\"city_501\\":{\\"id\\":501,\\"name\\":\\"Sparta\\",'
        '\\"coords\\":\\"[40:40] \\",\\"tradegood\\":\\"1\\",\\"relationship\\":\\"ownCity\\"}'
        ',\\"additionalInfo\\":{}}\')'
    )

    started_a = asyncio.Event()
    started_b = asyncio.Event()

    @task("_e2e_native_async_worker")
    async def native_async_worker(session, tag):
        session.setStatus(f"async-running:{tag}")
        if tag == "A":
            started_a.set()
        else:
            started_b.set()
        await wait(60)

    async def fake_validate_lobby_token(token, **_kwargs):
        return (
            {"id": 500, "email": "e2e@example.com"},
            [
                {
                    "id": 1001,
                    "name": "HeroA",
                    "blocked": False,
                    "accountGroup": "en_1",
                    "lastLogin": "2026-01-01T00:00:00+00:00",
                    "server": {"language": "en", "number": 1},
                },
                {
                    "id": 1002,
                    "name": "HeroB",
                    "blocked": False,
                    "accountGroup": "de_2",
                    "lastLogin": "2026-01-02T00:00:00+00:00",
                    "server": {"language": "de", "number": 2},
                },
            ],
            [
                {"accountGroup": "en_1", "name": "Alpha", "language": "en"},
                {"accountGroup": "de_2", "name": "Beta", "language": "de"},
            ],
        )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        serve_task = asyncio.create_task(server.serve_forever())

        legacy_os_pid = None
        c1 = AsyncExecutorClient(data_dir=tmp_path, client_name="e2e-sub-1")
        c2 = AsyncExecutorClient(data_dir=tmp_path, client_name="e2e-sub-2")
        events_1 = []
        events_2 = []

        async def _drain(client, bucket):
            async for ev in client.events():
                bucket.append(ev)

        try:
            await c1.connect()
            await c2.connect()
            await c1.subscribe(include_logs=False)
            await c2.subscribe(include_logs=False)
            t1 = asyncio.create_task(_drain(c1, events_1))
            t2 = asyncio.create_task(_drain(c2, events_2))

            # 1. Token login + attach 2 accounts (Account A & Account B)
            with patch("ikabot.executor.sessions.validate_lobby_token", side_effect=fake_validate_lobby_token):
                tok_res = await c1.login_with_token("gf-token-production=e2e-token-123")
                assert tok_res["email"] == "e2e@example.com"
                assert {a["name"] for a in tok_res["accounts"]} == {"HeroA", "HeroB"}

            info_a = await c1.attach_session(
                email="e2e@example.com",
                world="s1-en",
                player="HeroA",
                word="Alpha",
                cookies={"ikariam": "ck-a", "PHPSESSID": "php-a"},
            )
            info_b = await c2.attach_session(
                email="e2e@example.com",
                world="s2-de",
                player="HeroB",
                word="Beta",
                cookies={"ikariam": "ck-b", "PHPSESSID": "php-b"},
            )
            ak_a = info_a["account_key"]
            ak_b = info_b["account_key"]

            sess_a = server.session_manager.get_session(ak_a)
            sess_b = server.session_manager.get_session(ak_b)
            sess_a.s.get = AsyncMock(return_value=_mock_httpx_response(sample_city_html))
            sess_b.s.get = AsyncMock(return_value=_mock_httpx_response(sample_city_html))

            # 2. Start native async @tasks on Account A and Account B
            task_a = await c1.start_task("_e2e_native_async_worker", {"tag": "A"}, account_key=ak_a)
            task_b = await c2.start_task("_e2e_native_async_worker", {"tag": "B"}, account_key=ak_b)
            await asyncio.wait_for(started_a.wait(), timeout=3.0)
            await asyncio.wait_for(started_b.wait(), timeout=3.0)
            tid_a = task_a["task_id"]
            tid_b = task_b["task_id"]

            # 3. Launch a real legacy raw custom module subprocess on Account B
            def _launch_legacy():
                with ExecutorClient(data_dir=tmp_path, client_name="e2e-legacy-launcher") as sc:
                    return run_custom_module(
                        sc.proxy_session(info_b),
                        str(legacy_mod),
                        event_timeout=15.0,
                    )

            leg_res = await asyncio.to_thread(_launch_legacy)
            tid_leg = leg_res["task_id"]
            legacy_os_pid = leg_res["os_pid"]
            assert leg_res["mode"] == "legacy_process"
            assert leg_res["action"] == "lcm_e2e_legacy_worker"
            assert psutil.pid_exists(legacy_os_pid)

            # 4. Run real CLI subcommands against the live Executor
            code, out, err = await asyncio.to_thread(
                _invoke_cli_sync, ["accounts", "list", "--data-dir", str(tmp_path), "--json"]
            )
            assert code == 0, err
            acct_data = json.loads(out)
            assert {s["username"] for s in acct_data["sessions"]} == {"HeroA", "HeroB"}

            code, out, err = await asyncio.to_thread(
                _invoke_cli_sync, ["tasks", "list", "--data-dir", str(tmp_path), "--json"]
            )
            assert code == 0, err
            listed_tasks = json.loads(out)["tasks"]
            assert {t["task_id"] for t in listed_tasks} == {tid_a, tid_b, tid_leg}
            by_id = {t["task_id"]: t for t in listed_tasks}
            assert by_id[tid_a]["kind"] == "async"
            assert by_id[tid_b]["kind"] == "async"
            assert by_id[tid_leg]["kind"] == "legacy_process"
            assert by_id[tid_leg]["status"] == "legacy-ok:501:Sparta"

            code, out, err = await asyncio.to_thread(
                _invoke_cli_sync, ["tasks", "info", str(tid_leg), "--data-dir", str(tmp_path), "--json"]
            )
            assert code == 0, err
            assert json.loads(out)["task"]["status"] == "legacy-ok:501:Sparta"

            # Stop the legacy subprocess cleanly via CLI `tasks stop`
            code, out, err = await asyncio.to_thread(
                _invoke_cli_sync, ["tasks", "stop", str(tid_leg), "--data-dir", str(tmp_path), "--json"]
            )
            assert code == 0, err
            assert json.loads(out)["stopped"] == [tid_leg]

            deadline = time.monotonic() + 3.0
            while psutil.pid_exists(legacy_os_pid) and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert not psutil.pid_exists(legacy_os_pid)

            # 5. Single-account session_expired isolation: Account A expires, Account B keeps running!
            reload_payload = '[["custom",["reload",{"link":"https:\\/\\/lobby.ikariam.gameforge.com\\/en_GB","isDevHost":0}]]]'
            sess_a.s.get = AsyncMock(return_value=_mock_httpx_response(reload_payload))
            sess_b.s.get = AsyncMock(return_value=_mock_httpx_response('<html>still-alive actionRequest: "tokB"</html>'))

            with patch("ikabot.helpers.botComm.sendToBot", new_callable=AsyncMock):
                with pytest.raises(SessionExpiredError):
                    await sess_a.get()

                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    ta = (await c1.get_task(tid_a))["task"]
                    if ta["state"] == "cancelled":
                        break
                    await asyncio.sleep(0.05)

            assert (await c1.get_task(tid_a))["task"]["state"] == "cancelled"
            assert (await c2.get_task(tid_b))["task"]["state"] == "running"
            assert "still-alive" in await sess_b.get()

            # 6. Graceful shutdown via shutdown RPC (leaves zero stray tasks/processes)
            sd = await c1.shutdown()
            assert sd["stopping"] is True
            await asyncio.wait_for(serve_task, timeout=5.0)
            await asyncio.wait_for(asyncio.gather(t1, t2), timeout=3.0)

            # Verify BOTH concurrent subscribers received live push events
            for bucket in (events_1, events_2):
                ev_types = {e["event"] for e in bucket}
                assert "task_started" in ev_types
                assert "task_cancelled" in ev_types
                assert "session_expired" in ev_types
                assert "executor_stopping" in ev_types

            # Verify CLI `executor status` reports stopped (never auto-starts)
            code, out, err = await asyncio.to_thread(
                _invoke_cli_sync, ["executor", "status", "--data-dir", str(tmp_path), "--json"]
            )
            assert code == 0, err
            assert json.loads(out) == {"status": "ok", "running": False}
        finally:
            _TASK_REGISTRY.pop("_e2e_native_async_worker", None)
            if legacy_os_pid is not None and psutil.pid_exists(legacy_os_pid):
                try:
                    psutil.Process(legacy_os_pid).kill()
                except Exception:
                    pass
            await c1.close()
            await c2.close()
            if not serve_task.done():
                await server.stop()
                serve_task.cancel()

    asyncio.run(_run())

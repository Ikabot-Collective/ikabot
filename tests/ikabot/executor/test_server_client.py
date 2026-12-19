#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import logging
import os
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from ikabot.client import AsyncExecutorClient, ExecutorClient
from ikabot.executor.protocol import ERR_NOT_FOUND, ERR_UNAUTHORIZED, RPCError
from ikabot.executor.server import ExecutorServer
from ikabot.helpers.decorators import _TASK_REGISTRY, task
from ikabot.helpers.logging import getLogger
from ikabot.helpers.process import updateProcessList
from ikabot.helpers.sessionStorage import init_storage
from ikabot.helpers.varios import wait


def _mock_response(body, status_code=200, url="https://s1-en.ikariam.gameforge.com/index.php?", headers=None):
    content = body.encode("utf-8") if isinstance(body, str) else body
    return httpx.Response(
        status_code,
        content=content,
        headers=headers or {},
        request=httpx.Request("GET", url),
    )


def test_server_auth_rejection_and_oneshot_rpc(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            # Wrong authkey fails with UNAUTHORIZED
            bad_client = AsyncExecutorClient(
                host=server.host, port=server.port, authkey="wrong-key"
            )
            with pytest.raises(RPCError) as exc_info:
                await bad_client.connect()
            assert exc_info.value.code == ERR_UNAUTHORIZED

            # Valid one-shot sync call works directly via data_dir
            ping = await asyncio.to_thread(
                ExecutorClient.one_shot, "ping", data_dir=tmp_path
            )
            assert ping["executor_pid"] == os.getpid()
            assert ping["task_count"] == 0
            assert ping["session_count"] == 0
        finally:
            await server.stop()

    asyncio.run(_run())


def test_two_concurrent_clients_receive_filtered_push_events(tmp_path, monkeypatch):
    """Gate 1 requirement: two concurrent clients receiving live push events,
    multiplexed RPCs, and per-account event filtering + log_record forwarding.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    entered_a = threading.Event()
    entered_b = threading.Event()

    @task("_test_srv_worker")
    async def srv_worker(session, label):
        session.setStatus(f"running-{label}")
        getLogger("test.srv").warning(f"worker log {label}")
        if label == "A":
            entered_a.set()
        else:
            entered_b.set()
        await wait(60)

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()

        c1 = AsyncExecutorClient(data_dir=tmp_path, client_name="tui-all")
        c2 = AsyncExecutorClient(data_dir=tmp_path, client_name="tui-accA")

        c1_events = []
        c2_events = []

        async def collect(client, bucket):
            async for ev in client.events():
                bucket.append(ev)

        try:
            await c1.connect()
            await c2.connect()

            # Attach two separate accounts via cookies RPC
            s_a = await c1.attach_session(
                email="a@example.com",
                world="s1-en",
                player="Alice",
                word="Alpha",
                cookies={"ikariam": "ck-a", "PHPSESSID": "php-a"},
            )
            s_b = await c1.attach_session(
                email="b@example.com",
                world="s2-de",
                player="Bob",
                word="Beta",
                cookies={"ikariam": "ck-b", "PHPSESSID": "php-b"},
            )
            ak_a = s_a["account_key"]
            ak_b = s_b["account_key"]

            # Subscribe: c1 receives all events + logs; c2 receives ONLY Account A events (no logs)
            await c1.subscribe(include_logs=True)
            await c2.subscribe(account_key=ak_a, include_logs=False)

            t1 = asyncio.create_task(collect(c1, c1_events))
            t2 = asyncio.create_task(collect(c2, c2_events))

            # Multiplexed concurrent RPCs from both clients
            r_a, r_b, ping1, ping2 = await asyncio.gather(
                c1.start_task("_test_srv_worker", {"label": "A"}, account_key=ak_a),
                c2.start_task("_test_srv_worker", {"label": "B"}, account_key=ak_b),
                c1.ping(),
                c2.ping(),
            )
            assert r_a["pid"] == r_a["task_id"]
            assert r_b["pid"] == r_b["task_id"]
            assert r_a["executor_pid"] == os.getpid()
            assert ping1["client_count"] >= 2
            assert ping2["session_count"] == 2

            await asyncio.to_thread(entered_a.wait, 2.0)
            await asyncio.to_thread(entered_b.wait, 2.0)
            await asyncio.sleep(0.1)

            # List tasks filtering
            all_tasks = (await c1.list_tasks())["tasks"]
            assert len(all_tasks) == 2
            only_a = (await c1.list_tasks(account_key=ak_a))["tasks"]
            assert [t["task_id"] for t in only_a] == [r_a["task_id"]]
            by_player = (await c1.list_tasks(player="Bob"))["tasks"]
            assert [t["task_id"] for t in by_player] == [r_b["task_id"]]

            # Stop Account A task, then Account B task
            stop_a = await c1.stop_task(task_id=r_a["task_id"])
            assert stop_a["stopped"] == [r_a["task_id"]]
            stop_all = await c1.stop_task(all=True)
            assert stop_all["stopped"] == [r_b["task_id"]]
            await asyncio.sleep(0.1)

            # Verify c1 received events for BOTH accounts AND log_record
            c1_started = [e for e in c1_events if e["event"] == "task_started"]
            c1_cancelled = [e for e in c1_events if e["event"] == "task_cancelled"]
            c1_logs = [e for e in c1_events if e["event"] == "log_record"]
            assert {e["data"]["task_id"] for e in c1_started} == {r_a["task_id"], r_b["task_id"]}
            assert {e["data"]["task_id"] for e in c1_cancelled} == {r_a["task_id"], r_b["task_id"]}
            assert any("worker log A" in e["data"]["raw_message"] for e in c1_logs)

            # Verify c2 received ONLY Account A's events and NO Account B events or logs
            c2_task_ids = {
                e["data"]["task_id"]
                for e in c2_events
                if e["event"] in ("task_started", "task_status_changed", "task_cancelled")
            }
            assert c2_task_ids == {r_a["task_id"]}
            assert not any(e["event"] == "log_record" for e in c2_events)

            # Verify get_logs & set_log_level RPCs (restore root level afterwards)
            prev_level = logging.getLogger().level
            try:
                lvl = await c1.set_log_level("INFO")
                assert lvl["level"] == "INFO"
                logs_res = await c1.get_logs(limit=20)
                assert isinstance(logs_res["records"], list)
                assert any("worker log A" in r["raw_message"] for r in logs_res["records"])
            finally:
                logging.getLogger().setLevel(prev_level)

            # Verify get_task for finished/cancelled task & NOT_FOUND error
            got = await c1.get_task(r_a["task_id"])
            assert got["task"]["state"] == "cancelled"
            with pytest.raises(RPCError) as nf_err:
                await c1.get_task(999999)
            assert nf_err.value.code == ERR_NOT_FOUND

            # Verify unsubscribe stops further events
            await c2.unsubscribe()

            await c1.close()
            await c2.close()
            await asyncio.gather(t1, t2)
        finally:
            await server.stop()
            _TASK_REGISTRY.pop("_test_srv_worker", None)

    asyncio.run(_run())


def test_proxy_sessions_http_data_cookie_and_update_process_list(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    @task("_test_proxy_bg")
    async def proxy_bg(session):
        await wait(60)

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="proxy-test") as aclient:
                info = await aclient.attach_session(
                    email="p@example.com",
                    world="s5-en",
                    player="ProxyHero",
                    word="Delta",
                    cookies={"ikariam": "orig-ck", "PHPSESSID": "php-5"},
                )
                ak = info["account_key"]

                # Mock HTTP on the server-side AsyncSession object
                srv_sess = server.session_manager.get_session(ak)
                srv_sess.s.get = AsyncMock(
                    return_value=_mock_response('<html>city page actionRequest: "tok5"</html>', 200)
                )
                srv_sess.s.post = AsyncMock(
                    return_value=_mock_response('{"ok": true}', 200)
                )
                srv_sess.s.request = AsyncMock(
                    return_value=_mock_response("raw-body", 200, headers={"Content-Type": "image/png"})
                )

                # AsyncProxySession
                aproxy = aclient.proxy_session(info)
                html = await aproxy.get("view=city")
                assert "city page" in html

                # Verify allow_redirects is forwarded as follow_redirects on non-raw session_http GET
                await aclient.session_http(ak, "GET", "view=city", allow_redirects=False)
                assert srv_sess.s.get.call_args.kwargs.get("follow_redirects") is False

                raw_resp = await aproxy.raw_request("GET", "img.png")
                assert raw_resp.status_code == 200
                assert raw_resp.content == b"raw-body"

                # Session data get/set via proxy
                sdata = await aproxy.getSessionData()
                sdata["customFlag"] = "yes"
                await aproxy.setSessionData(sdata)
                sdata2 = await aproxy.getSessionData()
                assert sdata2["customFlag"] == "yes"

                # Import cookie via proxy (validates on temporary httpx.AsyncClient)
                with patch.object(
                    httpx.AsyncClient,
                    "get",
                    new_callable=AsyncMock,
                    return_value=_mock_response('<html>valid imported page</html>', 200),
                ):
                    imp = await aproxy.import_ikariam_cookie("ikariam=new-ck")
                assert imp["ok"] is True

                # Start a task on this account and verify SyncProxySession + updateProcessList(proxy)
                started = await aclient.start_task("_test_proxy_bg", {}, account_key=ak)

                def _sync_client_checks():
                    with ExecutorClient(data_dir=tmp_path, client_name="sync-proxy") as sclient:
                        sproxy = sclient.proxy_session(info)
                        assert "city page" in sproxy.get("view=city")
                        post_txt = sproxy.post("view=test", payloadPost={"a": "1"})
                        assert post_txt == '{"ok": true}'
                        # updateProcessList(proxy) queries live Executor tasks for this account!
                        procs = updateProcessList(sproxy)
                        assert [p["task_id"] for p in procs] == [started["task_id"]]
                        assert procs[0]["pid"] == started["task_id"]

                        # Register & update legacy task via sync client
                        reg = sclient.register_legacy_task("lcm_demo", ak, os.getpid())
                        upd = sclient.update_legacy_task(
                            reg["task_id"], status="custom status", info="custom info", state="finished"
                        )
                        assert upd["task"]["status"] == "custom status"
                        assert upd["task"]["info"] == "custom info"
                        assert upd["task"]["state"] == "finished"

                await asyncio.to_thread(_sync_client_checks)

                # Detach session with stop_tasks=True
                det = await aclient.detach_session(ak, stop_tasks=True)
                assert det["detached"] is True
                assert started["task_id"] in det["stopped_tasks"]
        finally:
            await server.stop()
            _TASK_REGISTRY.pop("_test_proxy_bg", None)

    asyncio.run(_run())


def test_rpc_login_with_token_list_cities_and_shutdown_event(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def fake_validate(token, **_kwargs):
        return (
            {"id": 42, "email": "rpc@example.com"},
            [
                {
                    "id": 700,
                    "name": "RpcHero",
                    "blocked": False,
                    "accountGroup": "en_9",
                    "server": {"language": "en", "number": 9},
                }
            ],
            [{"accountGroup": "en_9", "name": "Iota", "language": "en"}],
        )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        serve_task = asyncio.create_task(server.serve_forever())

        received = []

        async def collect(client):
            async for ev in client.events():
                received.append(ev)

        try:
            async with AsyncExecutorClient(data_dir=tmp_path, client_name="rpc-all") as client:
                await client.subscribe()
                collector = asyncio.create_task(collect(client))

                with patch("ikabot.executor.sessions.validate_lobby_token", side_effect=fake_validate):
                    tok_res = await client.login_with_token("gf-token-production=rpc-tok")
                    assert tok_res["email"] == "rpc@example.com"
                    assert len(tok_res["accounts"]) == 1

                    saved = await client.list_saved_accounts()
                    assert any(l["email"] == "rpc@example.com" for l in saved["lobbies"])

                    lobby = await client.list_lobby_accounts("rpc@example.com")
                    assert lobby["accounts"][0]["name"] == "RpcHero"

                info = await client.attach_session(
                    email="rpc@example.com",
                    world="s9-en",
                    player="RpcHero",
                    word="Iota",
                    cookies={"ikariam": "ck9", "PHPSESSID": "php9"},
                )
                with patch(
                    "ikabot.helpers.pedirInfo.getIdsOfCities",
                    new_callable=AsyncMock,
                    return_value=(
                        ["101"],
                        {"101": {"name": "Athens", "coords": "[50:50]", "tradegood": "1"}},
                    ),
                ):
                    cities_res = await client.list_cities(account_key=info["account_key"])
                    assert cities_res["cities"] == [
                        {"id": "101", "name": "Athens", "coords": "50:50", "tradegood": "wine"}
                    ]

                # Shutdown RPC emits executor_stopping before server exits
                sd = await client.shutdown()
                assert sd["stopping"] is True
                await asyncio.wait_for(serve_task, timeout=5.0)
                await asyncio.wait_for(collector, timeout=2.0)

                assert any(e["event"] == "executor_stopping" for e in received)
        finally:
            if not serve_task.done():
                await server.stop()
                serve_task.cancel()

    asyncio.run(_run())

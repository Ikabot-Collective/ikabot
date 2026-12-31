#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import io
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from ikabot import config
from ikabot.client import AsyncExecutorClient, AsyncProxySession, SyncProxySession
from ikabot.executor.protocol import normalize_account_key
from ikabot.executor.server import ExecutorServer
from ikabot.helpers import gui, pedirInfo
from ikabot.helpers.decorators import _TASK_REGISTRY, configurator, task
from ikabot.helpers.sessionStorage import init_storage
from ikabot.helpers.tui import enter_async, is_interactive_tty, read_async, run_tui
from ikabot.helpers.tui.app import IkabotTUI, MENU_GROUPS, TUIDashboardState
from ikabot.helpers.tui.prompts import (
    prompt_choice_async,
    prompt_confirm_async,
    prompt_multi_choice_async,
)
from ikabot.helpers.varios import wait


def _make_city_html(cities_json_inner):
    return f"relatedCityData: JSON.parse('{cities_json_inner},\\\"additionalInfo\":{{}}')"


def _mock_http_response(body, status_code=200, url="https://s1-en.ikariam.gameforge.com/index.php?"):
    return httpx.Response(
        status_code=status_code,
        content=body.encode("utf-8") if isinstance(body, str) else body,
        request=httpx.Request("GET", url),
    )


async def _wait_until(predicate, timeout=3.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return bool(predicate())


# ---------------------------------------------------------------------------
# 1. is_interactive_tty() & non-TTY prompts.py fallback
# ---------------------------------------------------------------------------

class _FakeStream(io.StringIO):
    def __init__(self, tty: bool):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


def test_is_interactive_tty_checks(monkeypatch):
    monkeypatch.setattr(config, "has_params", False)
    monkeypatch.setattr(config, "predetermined_input", [])

    # Both TTY -> True
    monkeypatch.setattr(sys, "stdin", _FakeStream(True))
    monkeypatch.setattr(sys, "stdout", _FakeStream(True))
    assert is_interactive_tty() is True

    # Piped stdin -> False
    monkeypatch.setattr(sys, "stdin", _FakeStream(False))
    monkeypatch.setattr(sys, "stdout", _FakeStream(True))
    assert is_interactive_tty() is False

    # Piped stdout -> False
    monkeypatch.setattr(sys, "stdin", _FakeStream(True))
    monkeypatch.setattr(sys, "stdout", _FakeStream(False))
    assert is_interactive_tty() is False

    # has_params=True -> False even when TTY
    monkeypatch.setattr(sys, "stdin", _FakeStream(True))
    monkeypatch.setattr(sys, "stdout", _FakeStream(True))
    monkeypatch.setattr(config, "has_params", True)
    assert is_interactive_tty() is False

    # predetermined_input non-empty -> False even when TTY
    monkeypatch.setattr(config, "has_params", False)
    monkeypatch.setattr(config, "predetermined_input", ["1"])
    assert is_interactive_tty() is False


def test_non_tty_prompts_fallback_without_prompt_toolkit(monkeypatch):
    monkeypatch.setattr(config, "has_params", False)
    monkeypatch.setattr(config, "predetermined_input", [])
    monkeypatch.setattr(sys, "stdin", _FakeStream(False))
    monkeypatch.setattr(sys, "stdout", _FakeStream(False))

    answers = iter(["bad", "2", "1,3", "y", ""])
    monkeypatch.setattr("builtins.input", lambda _msg="": next(answers))

    # Block any accidental prompt_toolkit PromptSession / Application creation
    with patch("prompt_toolkit.PromptSession", side_effect=AssertionError("Must not init prompt_toolkit on non-TTY")):
        async def _run():
            val = await read_async(min=1, max=3, digit=True, msg="pick: ")
            assert val == 2

            picked = await prompt_multi_choice_async(
                "Pick worlds",
                [("w1", "World 1"), ("w2", "World 2"), ("w3", "World 3")],
            )
            assert picked == ["w1", "w3"]

            confirmed = await prompt_confirm_async("Continue?", default=False)
            assert confirmed is True

            await enter_async()

        asyncio.run(_run())


def test_read_async_consumes_predetermined_input_and_handles_eof(monkeypatch):
    monkeypatch.setattr(config, "has_params", False)
    monkeypatch.setattr(config, "predetermined_input", [7])
    monkeypatch.setattr(sys, "stdin", _FakeStream(False))
    monkeypatch.setattr(sys, "stdout", _FakeStream(False))

    async def _run():
        assert await read_async(min=1, max=10, digit=True) == 7
        with patch("builtins.input", side_effect=EOFError):
            assert await read_async(default="fallback") == "fallback"
            assert await read_async(empty=True) == ""
            assert await read_async(digit=True) is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Multi-account cache isolation in pedirInfo.py
# ---------------------------------------------------------------------------

def test_pedirinfo_multi_account_city_cache_isolation(capsys):
    pedirInfo.clear_city_cache()

    async def _run():
        html_a = _make_city_html(
            '{\\"city_101\\":{\\"id\\":\\"101\\",\\"name\\":\\"Athens\\",\\"coords\\":\\"[10:10]\\",\\"tradegood\\":\\"1\\",\\"relationship\\":\\"ownCity\\"}'
        )
        html_b = _make_city_html(
            '{\\"city_202\\":{\\"id\\":\\"202\\",\\"name\\":\\"Sparta\\",\\"coords\\":\\"[20:20]\\",\\"tradegood\\":\\"2\\",\\"relationship\\":\\"ownCity\\"},'
            '\\"city_203\\":{\\"id\\":\\"203\\",\\"name\\":\\"Corinth\\",\\"coords\\":\\"[20:21]\\",\\"tradegood\\":\\"3\\",\\"relationship\\":\\"ownCity\\"}'
        )

        sess_a = MagicMock(
            mail="Alice@Example.com",
            username="Alice",
            mundo="1",
            servidor="en",
            padre=True,
        )
        sess_a.get = AsyncMock(return_value=html_a)

        sess_b = MagicMock(
            mail="bob@example.com",
            username="Bob",
            mundo="2",
            servidor="de",
            padre=True,
        )
        sess_b.get = AsyncMock(return_value=html_b)

        # First fetch for A and B
        ids_a, cities_a = await pedirInfo.getIdsOfCities(sess_a)
        ids_b, cities_b = await pedirInfo.getIdsOfCities(sess_b)
        assert ids_a == ["101"]
        assert cities_a["101"]["name"] == "Athens"
        assert ids_b == ["202", "203"]
        assert cities_b["202"]["name"] == "Sparta"
        assert sess_a.get.await_count == 1
        assert sess_b.get.await_count == 1

        # Mutating caller's dict must not corrupt cache
        del cities_a["101"]

        # Switching back to A (even with lowercase email) hits A's cache without leaking B
        sess_a_lower = MagicMock(
            mail="alice@example.com",
            username="Alice",
            mundo="1",
            servidor="en",
            padre=True,
        )
        sess_a_lower.get = AsyncMock(side_effect=AssertionError("Should have hit Account A cache!"))
        ids_a2, cities_a2 = await pedirInfo.getIdsOfCities(sess_a_lower)
        assert ids_a2 == ["101"]
        assert cities_a2["101"]["name"] == "Athens"

        # chooseCity renders separate menus per account (never leaks menu_cities!)
        with patch.object(pedirInfo, "read", return_value=1), patch.object(
            pedirInfo, "getCity", side_effect=lambda h: {"html": h}
        ):
            await pedirInfo.chooseCity(sess_a)
            out_a = capsys.readouterr().out
            assert "Athens" in out_a
            assert "Sparta" not in out_a

            await pedirInfo.chooseCity(sess_b)
            out_b = capsys.readouterr().out
            assert "Sparta" in out_b
            assert "Corinth" in out_b
            assert "Athens" not in out_b

            # Switch back to A again
            await pedirInfo.chooseCity(sess_a)
            out_a_again = capsys.readouterr().out
            assert "Athens" in out_a_again
            assert "Sparta" not in out_a_again

        # Clearing only Account A preserves Account B's cache
        b_calls_before = sess_b.get.await_count
        a_calls_before = sess_a.get.await_count
        pedirInfo.clear_city_cache(sess_a)
        ids_b2, _ = await pedirInfo.getIdsOfCities(sess_b)
        assert ids_b2 == ["202", "203"]
        assert sess_b.get.await_count == b_calls_before  # Still cached for B!

        # Account A re-fetches cleanly
        await pedirInfo.getIdsOfCities(sess_a)
        assert sess_a.get.await_count == a_calls_before + 1

        # Legacy external reset: pedirInfo.ids_cache = None forces refresh
        pedirInfo.ids_cache = None
        await pedirInfo.getIdsOfCities(sess_b)
        assert sess_b.get.await_count == b_calls_before + 1

    try:
        asyncio.run(_run())
    finally:
        pedirInfo.clear_city_cache()


# ---------------------------------------------------------------------------
# 3. Per-session banner & proxy derivation in gui.py
# ---------------------------------------------------------------------------

def test_gui_per_session_banner_and_proxy_isolation(monkeypatch, capsys):
    monkeypatch.setattr(gui, "clear", lambda: None)
    monkeypatch.setattr(config, "infoUser", "Server:en, World:Alpha, Player:LegacyAlice")
    monkeypatch.setattr(
        config,
        "update_msg",
        "[+] ikabot version 9.9.9 is available\nusing proxy: socks5://127.0.0.1:9050\n",
    )
    gui.set_active_session(None)

    sess_a = MagicMock(servidor="en", word="Alpha", mundo="1", username="Alice")
    sess_a._proxy_info = {"set": True, "conf": {"https": "socks5://127.0.0.1:9050"}}

    sess_b = MagicMock(servidor="de", word="Beta", mundo="2", username="Bob")
    sess_b._proxy_info = {"set": False, "conf": {}}

    try:
        # Banner for Account A shows A's info & A's proxy
        gui.banner(sess_a)
        out_a = capsys.readouterr().out
        assert "Server:en, World:Alpha, Player:Alice" in out_a
        assert "using proxy: socks5://127.0.0.1:9050" in out_a
        assert "[+] ikabot version 9.9.9 is available" in out_a

        # Banner for Account B shows B's info, NO proxy leak from A or config.update_msg
        gui.banner(sess_b)
        out_b = capsys.readouterr().out
        assert "Server:de, World:Beta, Player:Bob" in out_b
        assert "Alice" not in out_b
        assert "socks5://127.0.0.1:9050" not in out_b
        assert "[+] ikabot version 9.9.9 is available" in out_b

        # Active session binding makes zero-arg banner() isolate Account B too
        gui.set_active_session(sess_b)
        gui.banner()
        out_b2 = capsys.readouterr().out
        assert "Server:de, World:Beta, Player:Bob" in out_b2
        assert "socks5://127.0.0.1:9050" not in out_b2

        # Clearing active session restores legacy config.infoUser / config.update_msg fallback
        gui.set_active_session(None)
        gui.banner()
        out_legacy = capsys.readouterr().out
        assert "LegacyAlice" in out_legacy
        assert "socks5://127.0.0.1:9050" in out_legacy
    finally:
        gui.set_active_session(None)


# ---------------------------------------------------------------------------
# 4. Live Multi-Account TUI against real in-process ExecutorServer
# ---------------------------------------------------------------------------

def test_tui_multi_account_token_saved_switch_detach_and_live_events(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    started_flag = threading.Event()

    @task("_test_tui_live_worker")
    async def live_worker(session, tag):
        session.setStatus(f"working-{tag}")
        started_flag.set()
        await wait(60)

    async def _fake_validate_lobby(token, **_kwargs):
        if token == "tok-multi":
            me = {"id": 42, "email": "multi@example.com"}
            accounts = [
                {
                    "id": 1001,
                    "name": "Alice",
                    "blocked": False,
                    "accountGroup": "en_1",
                    "server": {"number": 1, "language": "en"},
                    "lastLogin": 1700000000,
                },
                {
                    "id": 1002,
                    "name": "AliceTwo",
                    "blocked": False,
                    "accountGroup": "de_2",
                    "server": {"number": 2, "language": "de"},
                    "lastLogin": 1700000001,
                },
            ]
            servers = [
                {"accountGroup": "en_1", "name": "Alpha", "language": "en"},
                {"accountGroup": "de_2", "name": "Beta", "language": "de"},
            ]
            return me, accounts, servers
        raise ValueError("Invalid token")

    async def _fake_from_saved(cls, mail=None, world=None, server=None, player=None, account_id=None, **_kwargs):
        mundo = "1" if (str(world or "").startswith("s1") or player == "Alice") else "2"
        srv = server or ("en" if mundo == "1" else "de")
        word = "Alpha" if mundo == "1" else "Beta"
        uname = player or ("Alice" if mundo == "1" else "AliceTwo")
        return await cls.from_cookies(
            mail=mail or "multi@example.com",
            username=uname,
            mundo=mundo,
            servidor=srv,
            cookies={"ikariam": f"ck-{mundo}", "PHPSESSID": f"php-{mundo}"},
            word=word,
            verify=False,
        )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()

        tui1 = IkabotTUI(
            data_dir=tmp_path,
            host=server.host,
            port=server.port,
            authkey=server.authkey,
            auto_start=False,
        )
        tui2 = IkabotTUI(
            data_dir=tmp_path,
            host=server.host,
            port=server.port,
            authkey=server.authkey,
            auto_start=False,
        )
        try:
            await tui1.connect()
            await tui2.connect()
            assert tui1.state.executor_pid == os.getpid()

            # Add two worlds from one lobby via gf-token-production
            with patch("ikabot.executor.sessions.validate_lobby_token", side_effect=_fake_validate_lobby), patch(
                "ikabot.executor.sessions.Session.from_saved",
                classmethod(_fake_from_saved),
            ):
                attached = await tui1.add_account_with_token(
                    "gf-token-production=tok-multi",
                    selected_indices=[0, 1],
                    allow_cookie_fallback=False,
                )
                assert len(attached) == 2

                # Saved accounts flow lists the persisted lobby and re-attaches cleanly
                saved_attached = await tui2.add_account_from_saved(
                    email="multi@example.com",
                    selected_indices=[1],
                    allow_cookie_fallback=False,
                )
                assert len(saved_attached) == 1

            ak_a = normalize_account_key(attached[0]["account_key"])
            ak_b = normalize_account_key(attached[1]["account_key"])

            # Both TUIs see both attached accounts via live session_attached events
            assert await _wait_until(lambda: ak_a in tui2.state.sessions and ak_b in tui2.state.sessions)
            tui1.select_account(ak_a)
            tui2.select_account(ak_b)
            assert "Alice @ s1-en (Alpha)" in tui1.state.format_status_bar()
            assert "AliceTwo @ s2-de (Beta)" in tui2.state.format_status_bar()

            # Start tasks on Account A and Account B
            r_a = await tui1.client.start_task(
                task="_test_tui_live_worker", config={"tag": "A"}, account_key=ak_a
            )
            r_b = await tui2.client.start_task(
                task="_test_tui_live_worker", config={"tag": "B"}, account_key=ak_b
            )
            tid_a, tid_b = r_a["task_id"], r_b["task_id"]

            # Live push events update both TUIs' task tables automatically
            assert await _wait_until(
                lambda: tui1.state.tasks.get(tid_a, {}).get("status") == "working-A"
                and tui1.state.tasks.get(tid_b, {}).get("status") == "working-B"
                and tui2.state.tasks.get(tid_a, {}).get("status") == "working-A"
            )

            # View mode default is All Accounts; toggle switches to Current Account
            assert tui1.state.view_mode == "all"
            assert [t["task_id"] for t in tui1.state.visible_tasks()] == [tid_a, tid_b]
            table_all = tui1.state.format_tasks_table()
            assert "Running Tasks" not in table_all
            assert "press 'v' to toggle" not in table_all
            assert "working-A" in table_all
            assert "working-B" in table_all
            assert "Account" in table_all

            assert tui1.toggle_view_mode() == "current"
            assert "Task view:" not in tui1.state.notice
            assert [t["task_id"] for t in tui1.state.visible_tasks()] == [tid_a]
            table_cur = tui1.state.format_tasks_table()
            assert "Running Tasks" not in table_cur
            assert "working-A" in table_cur
            assert "working-B" not in table_cur

            # Instant account switch updates status bar with zero re-login
            assert tui1.select_account(ak_b) is True
            assert "AliceTwo @ s2-de" in tui1.state.format_status_bar()

            # Detach Account B (stopping its tasks) -> Account A stays alive!
            det = await tui1.detach_account(ak_b, stop_tasks=True)
            assert det["detached"] is True
            assert tid_b in det["stopped_tasks"]
            assert await _wait_until(lambda: ak_b not in tui2.state.sessions)
            assert ak_a in tui1.state.sessions
            assert tui1.state.tasks[tid_a]["state"] == "running"

            # Exiting tui1 NEVER stops the Executor or Account A's running task
            await tui1.close()
            ping = await tui2.client.ping()
            assert ping["task_count"] == 1
            assert ping["session_count"] == 1
        finally:
            await tui1.close()
            await tui2.close()
            await server.stop()
            _TASK_REGISTRY.pop("_test_tui_live_worker", None)

    asyncio.run(_run())


def test_tui_session_expired_banner_and_cookie_reauth(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        tui = IkabotTUI(
            data_dir=tmp_path,
            host=server.host,
            port=server.port,
            authkey=server.authkey,
            auto_start=False,
        )
        try:
            await tui.connect()
            s_a = await tui.client.attach_session(
                email="a@example.com",
                world="s1-en",
                player="Alice",
                word="Alpha",
                cookies={"ikariam": "old-a", "PHPSESSID": "php-a"},
            )
            s_b = await tui.client.attach_session(
                email="b@example.com",
                world="s2-de",
                player="Bob",
                word="Beta",
                cookies={"ikariam": "old-b", "PHPSESSID": "php-b"},
            )
            ak_a = normalize_account_key(s_a["account_key"])
            ak_b = normalize_account_key(s_b["account_key"])
            await tui.refresh()
            tui.select_account(ak_a)
            assert tui.state.format_expired_banner() is None

            # Expire Account A only
            await server.session_manager.handle_session_expired(ak_a, "rotated_by_browser")
            assert await _wait_until(lambda: tui.state.format_expired_banner() is not None)
            banner_txt = tui.state.format_expired_banner()
            assert "SESSION EXPIRED" in banner_txt
            assert "Alice" in banner_txt
            assert "rotated_by_browser" in banner_txt
            # Account B remains completely active
            assert tui.state.sessions[ak_b]["state"] == "active"

            # Re-authenticate Account A via cookie import RPC
            ok_html = "<html><body>city view OK</body></html>"
            with patch.object(
                httpx.AsyncClient,
                "get",
                new_callable=AsyncMock,
                return_value=_mock_http_response(ok_html),
            ):
                reauthed = await tui.reauth_account(ak_a, mode="cookie", cookie="new-valid-cookie")
            assert reauthed is True
            assert await _wait_until(lambda: tui.state.format_expired_banner() is None)
            assert tui.state.sessions[ak_a]["state"] == "active"
        finally:
            await tui.close()
            await server.stop()

    asyncio.run(_run())


def test_tui_configurator_host_and_blocking_detach_and_cancel(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    seen_proxy = {}
    blocking_started = threading.Event()

    @configurator
    def _test_nonblocking_cfg(session, event, stdin_fd, predetermined_input):
        seen_proxy["is_sync_proxy"] = isinstance(session, SyncProxySession)
        seen_proxy["data"] = session.getSessionData()
        return {"session": session, "label": "from-cfg"}

    @task("_test_nonblocking_cfg")
    async def _test_nonblocking_task(session, label):
        session.setStatus(f"nb-{label}")
        await wait(60)

    @configurator(blocking=True)
    def _test_blocking_cfg(session, event, stdin_fd, predetermined_input):
        return {"session": session, "mode": "slow"}

    @task("_test_blocking_cfg")
    async def _test_blocking_task(session, mode):
        session.setStatus(f"blocking-{mode}")
        blocking_started.set()
        await wait(60)

    @configurator
    async def _test_async_cfg(session, event, stdin_fd, predetermined_input):
        seen_proxy["is_async_proxy"] = isinstance(session, AsyncProxySession)
        seen_proxy["async_data"] = await session.getSessionData()
        return {"session": session, "label": "from-async-cfg"}

    @task("_test_async_cfg")
    async def _test_async_cfg_task(session, label):
        session.setStatus(f"acfg-{label}")
        await wait(60)

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        tui = IkabotTUI(
            data_dir=tmp_path,
            host=server.host,
            port=server.port,
            authkey=server.authkey,
            auto_start=False,
        )
        try:
            await tui.connect()
            s = await tui.client.attach_session(
                email="cfg@example.com",
                world="s1-en",
                player="ConfiguratorUser",
                word="Alpha",
                cookies={"ikariam": "ck-cfg", "PHPSESSID": "php-cfg"},
            )
            ak = normalize_account_key(s["account_key"])
            await tui.refresh()
            tui.select_account(ak)

            # 1) Non-blocking configurator receives SyncProxySession, strips 'session', submits start_task
            res = await tui.run_configurator(_test_nonblocking_cfg)
            assert res is not None
            assert seen_proxy["is_sync_proxy"] is True
            assert isinstance(seen_proxy["data"], dict)
            nb_tid = res["task_id"]
            assert await _wait_until(
                lambda: tui.state.tasks.get(nb_tid, {}).get("status") == "nb-from-cfg"
            )

            # 1b) Async configurator receives AsyncProxySession natively
            res_acfg = await tui.run_configurator(_test_async_cfg)
            assert res_acfg is not None
            assert seen_proxy["is_async_proxy"] is True
            assert isinstance(seen_proxy["async_data"], dict)
            acfg_tid = res_acfg["task_id"]
            assert await _wait_until(
                lambda: tui.state.tasks.get(acfg_tid, {}).get("status") == "acfg-from-async-cfg"
            )

            # 2) Blocking configurator + DETACH: leaves task running in Executor!
            blocking_started.clear()
            detach_ev = asyncio.Event()

            async def _trigger_detach():
                await _wait_until(lambda: blocking_started.is_set(), timeout=2.0)
                detach_ev.set()

            async def _watch_detach(started):
                trigger = asyncio.create_task(_trigger_detach())
                try:
                    outcome = await tui.watch_blocking_task(
                        started["task_id"], started["task"], detach_event=detach_ev
                    )
                    assert outcome == "detached"
                finally:
                    await trigger

            res_blk1 = await tui.run_configurator(_test_blocking_cfg, on_blocking=_watch_detach)
            blk1_tid = res_blk1["task_id"]
            # Task must STILL be running inside the Executor after detaching!
            snap1 = (await tui.client.get_task(blk1_tid))["task"]
            assert snap1["state"] == "running"

            # 3) Blocking configurator + CANCEL: calls stop_task and cancels task in Executor!
            blocking_started.clear()
            cancel_ev = asyncio.Event()

            async def _trigger_cancel():
                await _wait_until(lambda: blocking_started.is_set(), timeout=2.0)
                cancel_ev.set()

            async def _watch_cancel(started):
                trigger = asyncio.create_task(_trigger_cancel())
                try:
                    outcome = await tui.watch_blocking_task(
                        started["task_id"], started["task"], cancel_event=cancel_ev
                    )
                    assert outcome == "cancelled"
                finally:
                    await trigger

            res_blk2 = await tui.run_configurator(_test_blocking_cfg, on_blocking=_watch_cancel)
            blk2_tid = res_blk2["task_id"]
            snap2 = (await tui.client.get_task(blk2_tid))["task"]
            assert snap2["state"] == "cancelled"
        finally:
            await tui.close()
            await server.stop()
            _TASK_REGISTRY.pop("_test_nonblocking_cfg", None)
            _TASK_REGISTRY.pop("_test_blocking_cfg", None)
            _TASK_REGISTRY.pop("_test_async_cfg", None)

    asyncio.run(_run())


def test_dashboard_prompt_toolkit_app_keybindings_and_menu_coverage():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    # Every number of the menu is there once
    ids = [item["id"] for _, items in MENU_GROUPS for item in items]
    assert len(ids) == len(set(ids)) == 31

    tui = IkabotTUI(auto_start=False)
    tui.state.executor_pid = 12345
    tui.state.apply_sessions(
        [
            {
                "account_key": ["a@example.com", "Alice", "1", "en"],
                "email": "a@example.com",
                "username": "Alice",
                "mundo": "1",
                "servidor": "en",
                "word": "Alpha",
                "host": "s1-en.ikariam.gameforge.com",
                "state": "active",
                "proxy": {"set": False, "conf": {}},
                "task_count": 0,
            }
        ]
    )

    async def _run():
        with create_pipe_input() as pipe_in:
            app = tui.build_dashboard_app(input=pipe_in, output=DummyOutput())
            pipe_in.send_text("vq")
            result = await app.run_async()
            assert tui.state.view_mode == "current"
            assert result == ("quit", None)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. command_line.py routing & non-TTY CI smoke test
# ---------------------------------------------------------------------------

def test_command_line_routes_cli_and_interactive_tty(monkeypatch):
    from ikabot import command_line

    # CLI routing via frozen ikabot.cli interface
    mock_cli = MagicMock()
    mock_cli.is_cli_invocation.return_value = True
    mock_cli.run_cli.return_value = 0
    monkeypatch.setitem(sys.modules, "ikabot.cli", mock_cli)
    monkeypatch.setattr(sys, "argv", ["ikabot", "executor", "status"])
    with pytest.raises(SystemExit) as exc_info:
        command_line.main()
    assert exc_info.value.code == 0
    mock_cli.is_cli_invocation.assert_called_once_with(["ikabot", "executor", "status"])
    mock_cli.run_cli.assert_called_once_with(["executor", "status"])

    # Interactive TTY routes to run_tui()
    called = {}
    monkeypatch.setattr(sys, "argv", ["ikabot"])
    monkeypatch.setattr(command_line, "init", lambda: None)
    monkeypatch.setattr(command_line, "is_interactive_tty", lambda: True)
    with patch("ikabot.helpers.tui.run_tui", side_effect=lambda: called.setdefault("tui", True)):
        command_line.start()
    assert called.get("tui") is True


def test_non_tty_ci_smoke_pipe_preserves_blackbox_message_without_prompt_toolkit(tmp_path):
    """Exact CI pitfall check (.github/workflows/test_and_run.yml:48):
    piping '\\n\\n\\n' into python -m ikabot must NOT initialize prompt_toolkit
    and must reach 'Obtaining new blackbox token, please wait...'.
    """
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["USERPROFILE"] = str(tmp_path)
    env["IKABOT_EXECUTOR_DIR"] = str(tmp_path)

    script = (
        "import getpass, runpy, sys, ikabot.web.session as sess_mod\n"
        "getpass.getpass = lambda prompt='Password: ', stream=None: input(prompt)\n"
        "sess_mod.getNewBlackBoxToken = lambda _s: (_ for _ in ()).throw(RuntimeError('stop-after-banner'))\n"
        "sys.argv = ['ikabot']\n"
        "try:\n"
        "    runpy.run_module('ikabot', run_name='__main__', alter_sys=True)\n"
        "except SystemExit:\n"
        "    pass\n"
        "assert 'prompt_toolkit' not in sys.modules, 'prompt_toolkit MUST NOT load on non-TTY stdin!'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        input="\n\n\n\n\n",
        text=True,
        capture_output=True,
        env=env,
        timeout=20,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert "Obtaining new blackbox token, please wait..." in combined, combined
    assert "prompt_toolkit MUST NOT load" not in combined, combined
    assert proc.returncode == 0, combined


def test_tui_email_password_2fa_flow_and_attach(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    mauth_calls = []

    async def _fake_get(self, url, **_kwargs):
        if "configuration.js" in str(url):
            return _mock_http_response('"gameEnvironmentId":"env1","platformGameId":"pg1"', 200, str(url))
        return _mock_http_response("ok", 200, str(url))

    async def _fake_post(self, url, json=None, **_kwargs):
        if "mauth/sessions" in str(url):
            mauth_calls.append(dict(json or {}))
            if "otpCode" not in (json or {}):
                return _mock_http_response('{"error":"OTP_REQUIRED"}', 409, str(url))
            return _mock_http_response('{"token":"gf-tok-from-2fa"}', 200, str(url))
        return _mock_http_response("ok", 200, str(url))

    async def _fake_validate_lobby(token, **_kwargs):
        assert token == "gf-tok-from-2fa"
        return (
            {"id": 99, "email": "otpuser@example.com"},
            [
                {
                    "id": 500,
                    "name": "OtpHero",
                    "blocked": False,
                    "accountGroup": "en_5",
                    "server": {"number": 5, "language": "en"},
                    "lastLogin": 1700000000,
                }
            ],
            [{"accountGroup": "en_5", "name": "Epsilon", "language": "en"}],
        )

    async def _fake_from_saved(cls, mail=None, world=None, server=None, player=None, account_id=None, **_kwargs):
        return await cls.from_cookies(
            mail=mail or "otpuser@example.com",
            username=player or "OtpHero",
            mundo="5",
            servidor=server or "en",
            cookies={"ikariam": "ck-otp", "PHPSESSID": "php-otp"},
            word="Epsilon",
            verify=False,
        )

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        tui = IkabotTUI(
            data_dir=tmp_path,
            host=server.host,
            port=server.port,
            authkey=server.authkey,
            auto_start=False,
        )
        try:
            await tui.connect()
            with patch(
                "ikabot.web.session.getNewBlackBoxToken",
                new_callable=AsyncMock,
                return_value="tra:AbC12345",
            ), patch.object(httpx.AsyncClient, "get", _fake_get), patch.object(
                httpx.AsyncClient, "post", _fake_post
            ), patch(
                "ikabot.helpers.tui.app.prompt_text_async",
                new_callable=AsyncMock,
                return_value="123456",
            ), patch(
                "ikabot.executor.sessions.validate_lobby_token", side_effect=_fake_validate_lobby
            ), patch(
                "ikabot.executor.sessions.Session.from_saved", classmethod(_fake_from_saved)
            ):
                attached = await tui.add_account_with_credentials(
                    email="otpuser@example.com",
                    password="secret-password",
                    selected_indices=[0],
                    allow_cookie_fallback=False,
                )
            assert len(mauth_calls) == 2
            assert mauth_calls[1]["otpCode"] == "123456"
            assert len(attached) == 1
            assert attached[0]["username"] == "OtpHero"
            assert tui.state.active_account_key == ("otpuser@example.com", "OtpHero", "5", "en")
        finally:
            await tui.close()
            await server.stop()

    asyncio.run(_run())


def test_watch_blocking_task_auto_closes_when_finished_during_app_startup():
    """Regression #18: if a blocking task finishes between the initial get_task
    snapshot and prompt_toolkit Application entering running state, the monitor
    must NOT die on 'Application is not running' and must auto-close cleanly.
    """
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    tui = IkabotTUI(auto_start=False)
    fake_client = MagicMock()
    tid = 77

    async def _fake_get_task(task_id):
        # Immediately after initial snapshot returns "running", mutate state to "finished"
        # BEFORE progress_app.run_async() enters running state!
        def _mark_done_early():
            tui.state.tasks[tid] = {
                "task_id": tid,
                "action": "fast_blocking",
                "state": "finished",
                "status": "done",
            }
            for w in list(tui._task_waiters.get(tid, [])):
                w.set()

        asyncio.get_running_loop().call_soon(_mark_done_early)
        return {
            "task": {
                "task_id": tid,
                "action": "fast_blocking",
                "state": "running",
                "status": "almost done",
            }
        }

    fake_client.get_task = _fake_get_task
    fake_client.stop_task = AsyncMock(return_value={"stopped": [tid]})
    tui.client = fake_client

    async def _run():
        with create_pipe_input() as pipe_in:
            outcome = await asyncio.wait_for(
                tui.watch_blocking_task(
                    tid,
                    "fast_blocking",
                    input=pipe_in,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert outcome == "finished"

    asyncio.run(_run())


def test_dashboard_state_all_push_events():
    st = TUIDashboardState()
    ak = ["u@example.com", "Hero", "1", "en"]
    st.apply_event(
        {
            "event": "session_attached",
            "data": {
                "account_key": ak,
                "email": "u@example.com",
                "username": "Hero",
                "mundo": "1",
                "servidor": "en",
                "word": "Alpha",
                "host": "s1-en.ikariam.gameforge.com",
                "state": "active",
                "proxy": {"set": True, "conf": {"https": "http://127.0.0.1:8080"}},
                "task_count": 0,
            },
        }
    )
    assert "http://127.0.0.1:8080" in st.format_status_bar()
    st.apply_event(
        {
            "event": "task_started",
            "data": {"task_id": 7, "pid": 7, "action": "alertAttacks", "account_key": ak, "status": "started", "date": time.time()},
        }
    )
    assert st.running_task_count() == 1
    st.apply_event({"event": "task_status_changed", "data": {"task_id": 7, "status": "watching"}})
    assert st.tasks[7]["status"] == "watching"
    st.apply_event({"event": "task_info_changed", "data": {"task_id": 7, "info": "details"}})
    assert st.tasks[7]["info"] == "details"
    st.apply_event({"event": "task_failed", "data": {"task_id": 7, "error": "boom", "status": "failed: boom"}})
    assert st.tasks[7]["state"] == "failed"
    assert st.running_task_count() == 0
    st.apply_event({"event": "executor_stopping", "data": {"executor_pid": 99}})
    assert st.executor_stopping is True


# ---------------------------------------------------------------------------
# 6. Audit regression tests: TUI error/Ctrl+C resilience, event pause,
#    force_refresh reauth, startup update notice, fast blocking task,
#    refresh error guard, 24-row Tasks Window cap, and non-TTY Executor attach
# ---------------------------------------------------------------------------

def test_tui_run_configurator_catches_unexpected_exception_and_pauses_events(capsys):
    from ikabot.helpers.tui import app as tui_app

    call_log = []

    fake_client = MagicMock()
    fake_client.connected = True
    fake_client.unsubscribe = AsyncMock(side_effect=lambda: call_log.append("unsubscribe"))
    fake_client.subscribe = AsyncMock(side_effect=lambda **kw: call_log.append(("subscribe", kw)))
    fake_client.list_sessions = AsyncMock(return_value={"sessions": [
        {
            "account_key": ["u@example.com", "Hero", "1", "en"],
            "email": "u@example.com",
            "username": "Hero",
            "mundo": "1",
            "servidor": "en",
            "word": "Alpha",
            "host": "s1-en.ikariam.gameforge.com",
            "state": "active",
            "proxy": {"set": False, "conf": {}},
            "task_count": 0,
        }
    ]})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})
    fake_client.proxy_session = lambda info, **kw: SimpleNamespace(
        account_key=normalize_account_key(info["account_key"]),
        _executor_client=fake_client,
        servidor="en",
        mundo="1",
        username="Hero",
        word="Alpha",
    )

    tui = IkabotTUI(client=fake_client, auto_start=False)
    tui._connected = True
    tui.state.apply_sessions(fake_client.list_sessions.return_value["sessions"])
    tui.select_account(["u@example.com", "Hero", "1", "en"])

    @configurator
    async def _boom_cfg(session, event, stdin_fd, pred):
        call_log.append("in_cfg")
        raise ValueError("unexpected parse failure")

    with patch.object(tui_app, "enter_async", new_callable=AsyncMock) as mock_enter:
        res = asyncio.run(tui.run_configurator(_boom_cfg))

    assert res is None
    mock_enter.assert_awaited_once()
    assert "unexpected parse failure" in tui.state.notice
    assert "[ERROR]" in capsys.readouterr().out
    # Push events must be unsubscribed before fn runs, then re-subscribed in finally
    assert call_log == ["unsubscribe", "in_cfg", ("subscribe", {"include_logs": False})]
    fake_client.list_sessions.assert_awaited_once()
    fake_client.list_tasks.assert_awaited_once()


def test_tui_wizard_and_account_manager_catch_keyboard_interrupt():
    from ikabot.helpers.tui import app as tui_app

    fake_client = MagicMock()
    fake_client.list_sessions = AsyncMock(return_value={"sessions": []})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})
    tui = IkabotTUI(client=fake_client, auto_start=False)

    async def _run():
        with patch.object(tui_app, "prompt_choice_async", new_callable=AsyncMock, side_effect=KeyboardInterrupt):
            assert await tui.add_account_wizard() == []
            assert "Cancelled" in tui.state.notice

        with patch.object(tui_app, "prompt_choice_async", new_callable=AsyncMock, side_effect=KeyboardInterrupt):
            ok_non_startup = await tui.account_manager_flow(startup=False)
            assert ok_non_startup is True

    asyncio.run(_run())


def test_tui_reauth_account_passes_force_refresh_true():
    from ikabot.helpers.tui import app as tui_app

    ak = ("u@example.com", "Hero", "1", "en")
    fake_client = MagicMock()
    fake_client.login_with_token = AsyncMock(return_value={"email": "u@example.com", "accounts": []})
    fake_client.attach_session = AsyncMock(return_value={"account_key": list(ak), "state": "active"})
    fake_client.list_sessions = AsyncMock(return_value={"sessions": []})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})

    tui = IkabotTUI(client=fake_client, auto_start=False)

    async def _run():
        assert await tui.reauth_account(ak, mode="token", gf_token="fresh-tok") is True
        assert fake_client.attach_session.await_args.kwargs.get("force_refresh") is True

        fake_client.attach_session.reset_mock()
        assert await tui.reauth_account(ak, mode="retry") is True
        assert fake_client.attach_session.await_args.kwargs.get("force_refresh") is True

        fake_client.attach_session.reset_mock()
        with patch.object(
            tui, "_ask_lobby_proxy", new_callable=AsyncMock, return_value={}
        ), patch.object(
            tui_app,
            "interactive_email_password_login",
            new_callable=AsyncMock,
            return_value={
                "gf_token": "tok2",
                "email": "u@example.com",
                "user_agent": "UA-X",
                "locale": "en-US",
                "gf_lang": "en",
                "timezone_id": "UTC",
            },
        ):
            assert await tui.reauth_account(ak, mode="credentials") is True
        kw = fake_client.attach_session.await_args.kwargs
        assert kw.get("force_refresh") is True
        assert kw.get("user_agent") == "UA-X"

    asyncio.run(_run())


def test_tui_asks_for_the_proxy_of_the_email_before_logging_in():
    from ikabot.helpers.tui import app as tui_app

    working = {"http": "http://good:1", "https": "http://good:1"}
    client = MagicMock()
    client.list_saved_accounts = AsyncMock(
        return_value={
            "lobbies": [
                {"email": "a@b.com", "has_lobby_token": True, "accounts": [],
                 "proxy": {"set": True, "conf": {"https": "http://old:1"}}}
            ]
        }
    )
    client.login_with_token = AsyncMock(return_value={"email": "a@b.com", "accounts": []})
    client.set_lobby_proxy = AsyncMock()
    client.list_lobby_accounts = AsyncMock(return_value={"accounts": []})
    tui = IkabotTUI(client=client, auto_start=False)

    async def _proxy_error(_url, proxy_url):
        return None if "good" in proxy_url else "dead"

    async def _run(flow, answers, **kwargs):
        with (
            patch.object(tui_app, "tui_input", new_callable=AsyncMock, side_effect=answers) as ask,
            patch.object(tui_app, "tui_message", new_callable=AsyncMock),
            patch("ikabot.function.proxyConf.proxy_error", side_effect=_proxy_error),
            patch.object(
                tui_app, "interactive_email_password_login", new_callable=AsyncMock,
                return_value={"gf_token": "tok", "email": "a@b.com"},
            ) as login,
        ):
            assert await flow(**kwargs) == []
        return ask, login

    # the saved one is offered, and one that does not work is asked again
    ask, login = asyncio.run(
        _run(tui.add_account_with_credentials, ["a@b.com", "http://old:1", "http://good:1"])
    )
    assert ask.await_args_list[1].kwargs["default"] == "http://old:1"
    assert login.await_args.kwargs["proxy"] == working
    assert client.login_with_token.await_args.kwargs["proxy"] == working

    # cancelling sends nothing to Gameforge
    client.login_with_token.reset_mock()
    _, login = asyncio.run(_run(tui.add_account_with_credentials, ["a@b.com", None]))
    login.assert_not_awaited()
    asyncio.run(_run(tui.add_account_with_token, [None], gf_token="tok"))
    client.login_with_token.assert_not_awaited()
    asyncio.run(_run(tui.add_account_from_saved, [None]))
    client.list_lobby_accounts.assert_not_awaited()

    # with only the token the email is not known: blank must not remove the proxy it has
    asyncio.run(_run(tui.add_account_with_token, [""], gf_token="tok"))
    assert "proxy" not in client.login_with_token.await_args.kwargs


def test_tui_connect_launches_non_blocking_update_check_and_surfaces_notice(monkeypatch):
    from ikabot.helpers.tui import app as tui_app

    monkeypatch.setattr(config, "update_msg", "")

    async def _fake_check_for_update():
        config.update_msg = "[+] ikabot version 9.9.9 is available\n"

    async def _empty_events():
        if False:
            yield {}

    fake_client = MagicMock()
    fake_client.connected = True
    fake_client.ping = AsyncMock(return_value={"executor_pid": 42, "version": "7.8.0"})
    fake_client.subscribe = AsyncMock(return_value={"ok": True})
    fake_client.list_sessions = AsyncMock(return_value={"sessions": []})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})
    fake_client.events = _empty_events

    tui = IkabotTUI(client=fake_client, auto_start=False)

    async def _run():
        with patch.object(tui_app, "checkForUpdate", side_effect=_fake_check_for_update):
            await tui.connect()
            assert await _wait_until(lambda: "9.9.9" in tui.state.notice, timeout=2.0)
        await tui.close()

    asyncio.run(_run())


def test_tui_fast_blocking_task_prints_status_and_awaits_enter():
    from ikabot.helpers.tui import app as tui_app

    fake_client = MagicMock()
    fake_client.get_task = AsyncMock(
        return_value={
            "task": {
                "task_id": 12,
                "action": "donate",
                "state": "finished",
                "status": "Donated 500 wood",
            }
        }
    )
    tui = IkabotTUI(client=fake_client, auto_start=False)

    with (
        patch.object(tui_app, "is_interactive_tty", return_value=True),
        patch.object(tui_app, "tui_message", new_callable=AsyncMock) as mock_msg,
    ):
        outcome = asyncio.run(tui.watch_blocking_task(12, "donate"))

    assert outcome == "finished"
    mock_msg.assert_awaited_once()
    args, kwargs = mock_msg.await_args
    assert "Task #12 (donate) finished" in args[0]
    assert "Donated 500 wood" in args[1]
    assert kwargs["wait_enter"] is True


def test_tui_dashboard_r_keybind_handles_refresh_error_and_tasks_window_has_max_height():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    fake_client = MagicMock()
    fake_client.list_sessions = AsyncMock(side_effect=ConnectionError("executor disconnected"))
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})

    tui = IkabotTUI(client=fake_client, auto_start=False)
    tui.state.executor_pid = 12345
    ak = ["a@example.com", "Alice", "1", "en"]
    tui.state.apply_sessions([
        {
            "account_key": ak,
            "email": "a@example.com",
            "username": "Alice",
            "mundo": "1",
            "servidor": "en",
            "word": "Alpha",
            "host": "s1-en.ikariam.gameforge.com",
            "state": "active",
            "proxy": {"set": False, "conf": {}},
            "task_count": 30,
        }
    ])
    tui.state.apply_tasks([
        {
            "task_id": i,
            "pid": i,
            "action": f"task_{i}",
            "account_key": ak,
            "state": "running",
            "status": "ok",
            "date": time.time(),
        }
        for i in range(1, 31)
    ])

    async def _run():
        with create_pipe_input() as pipe_in:
            app = tui.build_dashboard_app(input=pipe_in, output=DummyOutput())
            # Verify the Tasks Window enforces a Dimension max height and no green notice bar exists
            hsplit = app.layout.container
            tasks_win = hsplit.children[2]
            assert tasks_win.height().max is not None and tasks_win.height().max <= 11
            assert not any(
                getattr(getattr(ch, "content", None), "style", None) == "class:notice"
                for ch in hsplit.children
            )

            pipe_in.send_text("r")
            await asyncio.sleep(0.05)
            pipe_in.send_text("q")
            result = await app.run_async()
            assert result == ("quit", None)
            assert await _wait_until(lambda: "Refresh failed" in tui.state.notice, timeout=2.0)
        await tui.close()

    asyncio.run(_run())


def test_non_tty_session_attaches_to_executor_and_falls_back_cleanly(tmp_path, monkeypatch):
    from ikabot import command_line
    from ikabot.helpers.process import updateProcessList

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    @task("_test_non_tty_worker")
    async def _non_tty_worker(session):
        session.setStatus("running-non-tty")
        await wait(60)

    async def _run():
        server = ExecutorServer(data_dir=tmp_path)
        await server.start()
        fake_sess = SimpleNamespace(
            mail="nt@example.com",
            username="NonTTYHero",
            mundo="1",
            servidor="en",
            word="Alpha",
            host="s1-en.ikariam.gameforge.com",
            s=SimpleNamespace(cookies={"ikariam": "ck-nt", "PHPSESSID": "php-nt"}),
            getSessionData=lambda: {"cookies": {"ikariam": "ck-nt", "PHPSESSID": "php-nt"}},
        )
        loop = asyncio.get_running_loop()
        info = {"host": server.host, "port": server.port, "authkey": server.authkey}
        sync_client = None
        async_client = None
        try:
            with patch.object(command_line, "ensure_executor_running", return_value=info):
                sync_proxy, async_client, sync_client = await command_line._attach_non_tty_session(
                    fake_sess, loop, data_dir=tmp_path
                )
            assert sync_proxy is not None
            assert getattr(sync_proxy, "_executor_client", None) is sync_client
            assert getattr(sync_proxy._async_session, "_executor_client", None) is async_client

            # Start a task in Executor and verify updateProcessList(sync_proxy) sees it!
            started = await async_client.start_task(
                task="_test_non_tty_worker", config={}, account_key=sync_proxy.account_key
            )
            tasks = await asyncio.to_thread(updateProcessList, sync_proxy)
            assert any(t.get("task_id") == started["task_id"] for t in tasks)

            # Fallback cleanly when Executor cannot start
            with patch.object(
                command_line, "ensure_executor_running", side_effect=RuntimeError("no daemon")
            ):
                fb_proxy, fb_async, fb_sync = await command_line._attach_non_tty_session(
                    fake_sess, loop, data_dir=tmp_path
                )
            assert (fb_proxy, fb_async, fb_sync) == (None, None, None)
        finally:
            if sync_client is not None:
                await asyncio.to_thread(sync_client.close)
            if async_client is not None:
                await async_client.close()
            await server.stop()
            _TASK_REGISTRY.pop("_test_non_tty_worker", None)

    asyncio.run(_run())


def test_tui_prompts_and_blocking_watcher_use_full_screen():
    """Selectors and blocking progress must run with full_screen=True so menus
    stay in the alternate screen buffer instead of accumulating scrollback."""
    import prompt_toolkit.application as pt_app_mod
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    full_screen_flags = []
    real_application = pt_app_mod.Application

    def _spy_application(*args, **kwargs):
        full_screen_flags.append(kwargs.get("full_screen"))
        return real_application(*args, **kwargs)

    async def _run():
        with (
            patch.object(pt_app_mod, "Application", side_effect=_spy_application),
            create_pipe_input() as pipe_in,
        ):
            pipe_in.send_text("q")
            assert (
                await prompt_choice_async(
                    "Options",
                    [("a", "Alpha"), ("b", "Beta")],
                    input=pipe_in,
                    output=DummyOutput(),
                )
                is None
            )

            pipe_in.send_text("q")
            assert (
                await prompt_multi_choice_async(
                    "Worlds",
                    [("w1", "World 1"), ("w2", "World 2")],
                    input=pipe_in,
                    output=DummyOutput(),
                )
                is None
            )

            tui = IkabotTUI(auto_start=False)
            fake_client = MagicMock()
            fake_client.get_task = AsyncMock(
                return_value={
                    "task": {
                        "task_id": 55,
                        "action": "dumpWorld",
                        "state": "running",
                        "status": "working",
                    }
                }
            )
            tui.client = fake_client
            pipe_in.send_text("d")
            outcome = await tui.watch_blocking_task(
                55, "dumpWorld", input=pipe_in, output=DummyOutput()
            )
            assert outcome == "detached"

    asyncio.run(_run())
    assert full_screen_flags == [True, True, True]


def test_run_cancellable_subtask_isolates_sigint_from_outer_task():
    """Ctrl+C (SIGINT) inside a configurator must cancel only the child subtask
    (both during sync input and while awaiting) and restore the prior handler."""
    import signal

    tui = IkabotTUI(auto_start=False)

    async def _run():
        outer_task = asyncio.current_task()
        orig_handler = signal.getsignal(signal.SIGINT)

        # Case 1: SIGINT arrives while subtask is actively executing (cur is subtask)
        async def _sync_prompt():
            handler = signal.getsignal(signal.SIGINT)
            assert handler is not orig_handler
            handler(signal.SIGINT, None)
            return "unreachable"

        cancelled, val = await tui._run_cancellable_subtask(
            _sync_prompt(), cancel_notice="Action cancelled."
        )
        assert cancelled is True
        assert val is None
        assert tui.state.notice == "Action cancelled."
        assert signal.getsignal(signal.SIGINT) is orig_handler
        assert not outer_task.cancelling()

        # Case 2: SIGINT arrives while subtask is suspended at an await (cur is not subtask)
        tui.state.notice = ""
        ev = asyncio.Event()

        async def _awaiting_coro():
            await ev.wait()
            return "unreachable"

        async def _trigger_sigint_from_outside():
            await asyncio.sleep(0.02)
            handler = signal.getsignal(signal.SIGINT)
            assert handler is not orig_handler
            handler(signal.SIGINT, None)

        trigger = asyncio.create_task(_trigger_sigint_from_outside())
        cancelled2, val2 = await tui._run_cancellable_subtask(
            _awaiting_coro(), cancel_notice="Action cancelled."
        )
        await trigger
        assert cancelled2 is True
        assert val2 is None
        assert tui.state.notice == "Action cancelled."
        assert signal.getsignal(signal.SIGINT) is orig_handler
        assert not outer_task.cancelling()

    asyncio.run(_run())


def test_run_configurator_double_sigint_swallowed_by_decorator_returns_to_dashboard():
    """Even when @configurator catches KeyboardInterrupt and returns None,
    double SIGINT inside run_configurator must NOT cancel the outer tui.run() task."""
    import signal

    fake_client = MagicMock()
    fake_client.connected = False
    fake_client.start_task = AsyncMock()
    tui = IkabotTUI(client=fake_client, auto_start=False)
    ak = ("a@example.com", "Alice", "1", "en")
    tui.state.apply_sessions(
        [
            {
                "account_key": list(ak),
                "email": "a@example.com",
                "username": "Alice",
                "mundo": "1",
                "servidor": "en",
                "word": "Alpha",
                "host": "s1-en.ikariam.gameforge.com",
                "state": "active",
                "proxy": {"set": False, "conf": {}},
                "task_count": 0,
            }
        ]
    )

    @configurator
    async def _mock_cfg(session, event, stdin_fd, predetermined_input):
        handler = signal.getsignal(signal.SIGINT)
        # Simulate user pressing Ctrl+C (twice in succession)
        try:
            handler(signal.SIGINT, None)
        except KeyboardInterrupt:
            handler(signal.SIGINT, None)
            raise

    async def _run():
        outer_task = asyncio.current_task()
        orig_handler = signal.getsignal(signal.SIGINT)
        with patch("ikabot.helpers.tui.app.is_interactive_tty", return_value=False):
            res = await tui.run_configurator(_mock_cfg, ak)
        assert res is None
        assert tui.state.notice == "Action cancelled."
        assert fake_client.start_task.await_count == 0
        assert signal.getsignal(signal.SIGINT) is orig_handler
        assert not outer_task.cancelling()

    asyncio.run(_run())


def test_run_configurator_avoids_clear_flicker_for_native_tui_but_clears_for_legacy():
    """Native async @configurator modules (including loadCustomModule) skip clear()
    to prevent full-screen flicker, while sync/legacy configurators suspend the
    persistent alt-screen and call clear()."""
    from ikabot.helpers.tui import app as tui_app

    fake_client = MagicMock()
    fake_client.connected = False
    fake_client.list_sessions = AsyncMock(return_value={"sessions": []})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})
    ak = ("a@example.com", "Alice", "1", "en")
    fake_client.proxy_session = lambda info, **kw: SimpleNamespace(
        account_key=normalize_account_key(info["account_key"]),
        _executor_client=fake_client,
        servidor="en",
        mundo="1",
        username="Alice",
        word="Alpha",
    )

    tui = IkabotTUI(client=fake_client, auto_start=False)
    tui.state.apply_sessions(
        [
            {
                "account_key": list(ak),
                "email": "a@example.com",
                "username": "Alice",
                "mundo": "1",
                "servidor": "en",
                "word": "Alpha",
                "host": "s1-en.ikariam.gameforge.com",
                "state": "active",
                "proxy": {"set": False, "conf": {}},
                "task_count": 0,
            }
        ]
    )

    @configurator
    async def _native_async_cfg(session, event, stdin_fd, predetermined_input):
        return None

    @configurator
    async def loadCustomModule(session, event, stdin_fd, predetermined_input):
        return None

    @configurator
    def _legacy_sync_cfg(session, event, stdin_fd, predetermined_input):
        return None

    clear_calls = []
    fake_sync_client = MagicMock()
    fake_sync_proxy = SimpleNamespace(
        account_key=ak, servidor="en", mundo="1", username="Alice", word="Alpha"
    )

    async def _run():
        with (
            patch.object(tui_app, "is_interactive_tty", return_value=True),
            patch.object(tui_app, "clear", side_effect=lambda: clear_calls.append("clear")),
            patch.object(tui, "make_sync_proxy_session", return_value=(fake_sync_client, fake_sync_proxy)),
        ):
            await tui.run_configurator(_native_async_cfg, ak)
            assert clear_calls == []

            await tui.run_configurator(loadCustomModule, ak)
            assert clear_calls == []

            await tui.run_configurator(_legacy_sync_cfg, ak)
            assert len(clear_calls) == 1

    asyncio.run(_run())


def test_account_manager_flow_syncs_and_restores_banner_session_after_detach():
    """Detaching the active account inside account_manager_flow updates the
    active banner session before the next Account Manager render and restores
    the previous banner session on exit."""
    from ikabot.helpers.tui import app as tui_app

    ak_a = ["a@example.com", "Alice", "1", "en"]
    ak_b = ["b@example.com", "Bob", "2", "de"]
    sessions_holder = [
        {
            "account_key": ak_a,
            "email": "a@example.com",
            "username": "Alice",
            "mundo": "1",
            "servidor": "en",
            "word": "Alpha",
            "host": "s1-en.ikariam.gameforge.com",
            "state": "active",
            "proxy": {"set": False, "conf": {}},
            "task_count": 0,
        },
        {
            "account_key": ak_b,
            "email": "b@example.com",
            "username": "Bob",
            "mundo": "2",
            "servidor": "de",
            "word": "Beta",
            "host": "s2-de.ikariam.gameforge.com",
            "state": "active",
            "proxy": {"set": False, "conf": {}},
            "task_count": 0,
        },
    ]

    fake_client = MagicMock()
    fake_client.list_sessions = AsyncMock(side_effect=lambda: {"sessions": list(sessions_holder)})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})

    async def _fake_detach(ak, stop_tasks=False):
        sessions_holder[:] = [s for s in sessions_holder if tuple(s["account_key"]) != tuple(ak)]
        return {"detached": True, "stopped_tasks": []}

    fake_client.detach_session = AsyncMock(side_effect=_fake_detach)

    tui = IkabotTUI(client=fake_client, auto_start=False)
    observed_users = []
    prompt_replies = iter([("detach", None), tuple(ak_a), None])

    async def _fake_choice(title, choices, **_kw):
        sess = gui.get_active_session()
        if title == "Multi-Account Manager:":
            observed_users.append(getattr(sess, "username", None))
        return next(prompt_replies)

    sentinel_prev = SimpleNamespace(username="PrevOuter")
    orig = gui.get_active_session()
    gui.set_active_session(sentinel_prev)
    try:
        with patch.object(tui_app, "prompt_choice_async", side_effect=_fake_choice):
            ok = asyncio.run(tui.account_manager_flow(startup=False))
        assert ok is True
        assert observed_users == ["Alice", "Bob"]
        assert gui.get_active_session() is sentinel_prev
    finally:
        gui.set_active_session(orig)


def test_account_manager_startup_exit_returns_false_even_with_multiple_accounts():
    from ikabot.helpers.tui import app as tui_app

    sessions = [
        {
            "account_key": ["a@example.com", "Alice", "1", "en"],
            "email": "a@example.com",
            "username": "Alice",
            "mundo": "1",
            "servidor": "en",
            "word": "Alpha",
            "host": "s1-en.ikariam.gameforge.com",
            "state": "active",
            "proxy": {"set": False, "conf": {}},
            "task_count": 0,
        },
        {
            "account_key": ["b@example.com", "Bob", "2", "de"],
            "email": "b@example.com",
            "username": "Bob",
            "mundo": "2",
            "servidor": "de",
            "word": "Beta",
            "host": "s2-de.ikariam.gameforge.com",
            "state": "active",
            "proxy": {"set": False, "conf": {}},
            "task_count": 0,
        },
    ]
    fake_client = MagicMock()
    fake_client.list_sessions = AsyncMock(return_value={"sessions": sessions})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})
    tui = IkabotTUI(client=fake_client, auto_start=False)

    async def _run():
        with patch.object(tui_app, "prompt_choice_async", new_callable=AsyncMock, return_value=None):
            assert await tui.account_manager_flow(startup=True) is False
            assert tui.state.active_account_key is not None
            assert await tui.account_manager_flow(startup=False) is True

        with patch.object(tui_app, "prompt_choice_async", new_callable=AsyncMock, side_effect=KeyboardInterrupt):
            assert await tui.account_manager_flow(startup=True) is False
            assert await tui.account_manager_flow(startup=False) is True

    asyncio.run(_run())


def test_watch_blocking_task_and_run_loop_catch_rpc_error():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from ikabot.executor.protocol import RPCError
    from ikabot.helpers.tui import app as tui_app

    fake_client = MagicMock()
    fake_client.get_task = AsyncMock(
        return_value={
            "task": {
                "task_id": 77,
                "action": "dumpWorld",
                "state": "running",
                "status": "scanning",
            }
        }
    )
    fake_client.stop_task = AsyncMock(side_effect=RPCError("task already gone"))
    tui = IkabotTUI(client=fake_client, auto_start=False)

    async def _run():
        with create_pipe_input() as pi:
            pi.send_text("\x03")
            outcome = await asyncio.wait_for(
                tui.watch_blocking_task(77, "dumpWorld", input=pi, output=DummyOutput()),
                timeout=3.0,
            )
        assert outcome == "cancelled"
        assert "Failed to cancel task #77" in tui.state.notice

        # IkabotTUI.run() catches RPCError from command handlers and stays alive
        ak = ("a@example.com", "Alice", "1", "en")
        tui.state.apply_sessions(
            [
                {
                    "account_key": list(ak),
                    "email": "a@example.com",
                    "username": "Alice",
                    "mundo": "1",
                    "servidor": "en",
                    "word": "Alpha",
                    "host": "s1-en.ikariam.gameforge.com",
                    "state": "active",
                    "proxy": {"set": False, "conf": {}},
                    "task_count": 0,
                }
            ]
        )
        tui.connect = AsyncMock()
        tui.close = AsyncMock()
        tui._resolve_menu_selection = AsyncMock(side_effect=RPCError("rpc boom"))

        results = iter([("menu", {"id": 1, "label": "X"}), ("quit", None)])

        class _FakeApp:
            async def run_async(self):
                return next(results)

        with (
            patch.object(tui, "build_dashboard_app", return_value=_FakeApp()),
            patch.object(tui_app, "tui_screen_session") as mock_sess,
            patch.object(tui_app, "render_tui_loading"),
        ):
            mock_sess.return_value.__enter__ = lambda _s: None
            mock_sess.return_value.__exit__ = lambda _s, *a: False
            await tui.run()
        assert "Executor error: rpc boom" in tui.state.notice

    asyncio.run(_run())


def test_open_menu_closes_when_the_executor_is_gone():
    """Left open, its next request would start a new Executor without accounts."""
    from ikabot.helpers.tui import app as tui_app
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    class _LostConnection:
        connected = False

        async def events(self):
            return
            yield

    tui = IkabotTUI(client=_LostConnection(), auto_start=False)
    tui.state.executor_pid = 999

    async def _run():
        with create_pipe_input() as pipe_in, patch.object(
            tui_app, "is_pid_alive", return_value=False
        ):
            app = tui.build_dashboard_app(input=pipe_in, output=DummyOutput())
            tui._active_app = app
            running = asyncio.create_task(app.run_async())
            assert await _wait_until(lambda: app.is_running, timeout=2.0)
            await tui._consume_events()
            assert await asyncio.wait_for(running, timeout=2.0) is None

    asyncio.run(_run())


def test_several_accounts_do_not_share_cities_nor_repeat_the_task():
    """A city of the first account in the config of another one would only fail in the game."""
    accounts = [("a@x", name, "1", "en") for name in ("One", "Two", "Three")]
    client = MagicMock()
    client.start_task = AsyncMock(return_value={"task_id": 9})
    tui = IkabotTUI(client=client, auto_start=False)
    tui.refresh = AsyncMock()
    tui.state.apply_tasks(
        [{"task_id": 5, "action": "autoPirate", "account_key": list(accounts[0]), "state": "running"}]
    )
    tui.run_configurator = AsyncMock(return_value={"pirateCount": 3, "piracyCities": [{"id": 1}]})

    results = asyncio.run(tui._start_with_same_config("autoPirate", MagicMock(), accounts))

    assert [ok for ok, _ in results.values()] == [False, True, True]
    started = [call.kwargs for call in client.start_task.await_args_list]
    assert [s["account_key"] for s in started] == accounts[1:]
    assert all(s["config"] == {"pirateCount": 3} for s in started)


@pytest.mark.parametrize("rows,cols", [(24, 80), (15, 60)])
def test_build_dashboard_app_overflow_indicator_and_pinned_help(rows, cols):
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output.vt100 import Vt100_Output

    ak = ["a@example.com", "Alice", "1", "en"]
    tui = IkabotTUI(client=MagicMock(), auto_start=False)
    tui.state.executor_pid = 999
    tui.state.apply_sessions(
        [
            {
                "account_key": ak,
                "email": "a@example.com",
                "username": "Alice",
                "mundo": "1",
                "servidor": "en",
                "word": "Alpha",
                "host": "s1-en.ikariam.gameforge.com",
                "state": "active",
                "proxy": {"set": False, "conf": {}},
                "task_count": 30,
            }
        ]
    )
    tui.state.apply_tasks(
        [
            {
                "task_id": i,
                "pid": i,
                "action": f"task_{i}",
                "account_key": ak,
                "state": "running",
                "status": "ok",
                "date": time.time(),
            }
            for i in range(1, 31)
        ]
    )

    async def _run():
        buf = io.StringIO()
        vt = Vt100_Output(buf, get_size=lambda: Size(rows=rows, columns=cols))
        with create_pipe_input() as pi:
            app = tui.build_dashboard_app(input=pi, output=vt)
            # Scroll to bottom item 32, then back to item 1, then quit
            pi.send_text("32")
            await asyncio.sleep(0.05)
            pi.send_text("\x1b1")
            await asyncio.sleep(0.05)
            pi.send_text("q")
            await asyncio.wait_for(app.run_async(), timeout=3.0)
        rendered = buf.getvalue()
        assert "more, press e to expand)" in rendered
        assert "Construction list: " in rendered
        # The help of the selected function keeps its line under the scrollable menu
        hsplit = app.layout.container
        assert hsplit.children[6].height == 1

    asyncio.run(_run())


def test_sync_configurator_runs_inside_suspend_tui_screen_and_credentials_suspends():
    from ikabot.helpers.tui import app as tui_app
    from ikabot.helpers.tui import get_tui_output, tui_screen_session

    ak = ("a@example.com", "Alice", "1", "en")
    fake_client = MagicMock()
    fake_client.connected = False
    fake_client.list_sessions = AsyncMock(return_value={"sessions": []})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})
    fake_client.login_with_token = AsyncMock(return_value={"email": "a@example.com", "accounts": []})
    tui = IkabotTUI(client=fake_client, auto_start=False)
    tui.state.apply_sessions(
        [
            {
                "account_key": list(ak),
                "email": "a@example.com",
                "username": "Alice",
                "mundo": "1",
                "servidor": "en",
                "word": "Alpha",
                "host": "s1-en.ikariam.gameforge.com",
                "state": "active",
                "proxy": {"set": False, "conf": {}},
                "task_count": 0,
            }
        ]
    )

    observed_during_sync = []
    observed_during_login = []

    @configurator
    def _sync_cfg(session, event, stdin_fd, pred):
        observed_during_sync.append(get_tui_output())
        return None

    async def _fake_login(**_kw):
        observed_during_login.append(get_tui_output())
        return {"gf_token": "tok", "email": "a@example.com"}

    fake_sync_client = MagicMock()
    fake_sync_proxy = SimpleNamespace(
        account_key=ak, servidor="en", mundo="1", username="Alice", word="Alpha"
    )
    spy_out = MagicMock()

    async def _run():
        with tui_screen_session(output=spy_out) as active_proxy:
            with (
                patch.object(tui_app, "is_interactive_tty", return_value=True),
                patch.object(tui_app, "clear"),
                patch.object(tui_app, "tui_message", new_callable=AsyncMock),
                patch.object(tui, "make_sync_proxy_session", return_value=(fake_sync_client, fake_sync_proxy)),
                patch.object(tui_app, "interactive_email_password_login", side_effect=_fake_login),
                patch.object(tui, "_ask_lobby_proxy", new_callable=AsyncMock, return_value={}),
                patch.object(tui_app, "tui_input", new_callable=AsyncMock, return_value="a@example.com"),
            ):
                await tui.run_configurator(_sync_cfg, ak)
                assert get_tui_output() is active_proxy
                await tui.add_account_with_credentials()
                assert get_tui_output() is active_proxy

    asyncio.run(_run())
    assert observed_during_sync == [None]
    assert observed_during_login == [None]


def test_run_configurator_submits_multiple_tasks_for_list_result():
    from ikabot.helpers.decorators import configurator

    ak = ("a@example.com", "Alice", "1", "en")
    fake_client = MagicMock()
    fake_client.connected = False
    fake_client.list_sessions = AsyncMock(return_value={"sessions": []})
    fake_client.list_tasks = AsyncMock(return_value={"tasks": []})
    fake_client.start_task = AsyncMock(
        side_effect=[
            {"task_id": 10, "task": "twoTasks"},
            {"task_id": 11, "task": "twoTasks"},
        ]
    )
    tui = IkabotTUI(client=fake_client, auto_start=False)
    tui.state.apply_sessions(
        [
            {
                "account_key": list(ak),
                "email": "a@example.com",
                "username": "Alice",
                "mundo": "1",
                "servidor": "en",
                "word": "Alpha",
                "host": "s1-en.ikariam.gameforge.com",
                "state": "active",
                "proxy": {"set": False, "conf": {}},
                "task_count": 0,
            }
        ]
    )

    @configurator
    async def twoTasks(session, event, stdin_fd, pred):
        return [
            {"session": session, "city_id": "100", "buildings": []},
            {"session": session, "city_id": "200", "buildings": []},
        ]

    res = asyncio.run(tui.run_configurator(twoTasks, ak))
    assert fake_client.start_task.await_count == 2
    assert fake_client.start_task.await_args_list[0].kwargs["config"] == {
        "city_id": "100",
        "buildings": [],
    }
    assert fake_client.start_task.await_args_list[1].kwargs["config"] == {
        "city_id": "200",
        "buildings": [],
    }
    assert res["task_id"] == 10
    assert len(res["tasks"]) == 2
    assert "Started 2 twoTasks tasks (#10, #11)" in tui.state.notice


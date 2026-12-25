#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import json
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from ikabot.executor.context import current_account_key, current_player, in_executor
from ikabot.executor.sessions import SessionManager
from ikabot.executor.tasks import EventBus, TaskManager
from ikabot.helpers.decorators import _TASK_REGISTRY, task
from ikabot.helpers.sessionStorage import get_user_file_path, init_storage, read_json_file
from ikabot.helpers.varios import wait
from ikabot.web.session import (
    AsyncSession,
    Session,
    SessionExpiredError,
    SyncSessionBridge,
    clean_gf_token,
    validate_lobby_token,
)


def _mock_response(body, status_code=200, url="https://s1-en.ikariam.gameforge.com/index.php?", location=None):
    headers = {}
    if location:
        headers["Location"] = location
    content = body.encode("utf-8") if isinstance(body, str) else body
    return httpx.Response(
        status_code,
        content=content,
        headers=headers,
        request=httpx.Request("GET", url),
    )


def test_clean_gf_token_variants():
    assert clean_gf_token("abc123") == "abc123"
    assert clean_gf_token("gf-token-production=abc123") == "abc123"
    assert clean_gf_token("  gf-token-production=abc123; Path=/; Secure  ") == "abc123"
    assert clean_gf_token('"abc123"') == "abc123"


def test_login_with_token_persists_and_lists_multiple_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    me_payload = {"id": 9001, "email": "Multi@Example.com"}
    accounts_payload = [
        {
            "id": 101,
            "name": "Caesar",
            "blocked": False,
            "accountGroup": "en_1",
            "lastLogin": "2026-01-01T12:00:00+00:00",
            "server": {"language": "en", "number": 1},
        },
        {
            "id": 102,
            "name": "Brutus",
            "blocked": False,
            "accountGroup": "de_5",
            "lastLogin": "2026-01-02T12:00:00+00:00",
            "server": {"language": "de", "number": 5},
        },
        {
            "id": 103,
            "name": "BannedOne",
            "blocked": True,
            "accountGroup": "en_1",
            "server": {"language": "en", "number": 1},
        },
    ]
    servers_payload = [
        {"accountGroup": "en_1", "name": "Alpha", "language": "en"},
        {"accountGroup": "de_5", "name": "Epsilon", "language": "de"},
    ]

    async def fake_get(self, url, **kwargs):
        url_str = str(url)
        if url_str.endswith("/api/users/me"):
            assert self.headers.get("Authorization") == "Bearer secret-gf-tok"
            return _mock_response(json.dumps(me_payload), 200, url=url_str)
        if url_str.endswith("/api/users/me/accounts"):
            return _mock_response(json.dumps(accounts_payload), 200, url=url_str)
        if url_str.endswith("/api/servers"):
            return _mock_response(json.dumps(servers_payload), 200, url=url_str)
        return _mock_response("not found", 404, url=url_str)

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)

        with patch.object(httpx.AsyncClient, "get", fake_get):
            res = await sm.login_with_token("gf-token-production=secret-gf-tok")

            assert res["email"] == "Multi@Example.com"
            assert res["lobby_user_id"] == 9001
            assert len(res["accounts"]) == 2
            names = [a["name"] for a in res["accounts"]]
            assert names == ["Caesar", "Brutus"]
            assert res["accounts"][0]["word"] == "Alpha"
            assert res["accounts"][1]["word"] == "Epsilon"
            assert res["accounts"][0]["attached"] is False

            # Verify persisted on disk under sanitized email
            user_path = get_user_file_path("Multi@Example.com")
            stored = read_json_file(user_path, {})
            assert stored["shared"]["lobby"]["gf-token-production"] == "secret-gf-tok"

            # Verify list_saved_accounts & list_lobby_accounts reuse persisted token
            saved = sm.list_saved_accounts()
            assert len(saved["lobbies"]) == 1
            assert saved["lobbies"][0]["email"] == "Multi@Example.com"
            assert saved["lobbies"][0]["has_lobby_token"] is True

            lobby = await sm.list_lobby_accounts("multi@example.com")
            assert len(lobby["accounts"]) == 2

    asyncio.run(_run())


def test_login_with_token_email_fallback_lobby_id(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def fake_validate(token, **_kwargs):
        return (
            {"id": 777},
            [
                {
                    "id": 55,
                    "name": "AnonPlayer",
                    "blocked": False,
                    "accountGroup": "es_10",
                    "server": {"language": "es", "number": 10},
                }
            ],
            [{"accountGroup": "es_10", "name": "Beta", "language": "es"}],
        )

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)
        with patch("ikabot.executor.sessions.validate_lobby_token", side_effect=fake_validate):
            res = await sm.login_with_token("tok-no-email")
            assert res["email"] == "lobby_777"
            stored = read_json_file(get_user_file_path("lobby_777"), {})
            assert stored["shared"]["lobby"]["gf-token-production"] == "tok-no-email"

    asyncio.run(_run())


def test_per_account_session_expiry_isolation(tmp_path, monkeypatch):
    """Gate 1 requirement: Account A expiry cancels ONLY Account A's tasks, emits
    session_expired once, does not kill the Executor, and leaves Account B running untouched.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)
        loop = asyncio.get_running_loop()
        bus.bind_loop(loop)
        tm.bind_loop(loop)
        sm.bind_loop(loop)
        q = bus.subscribe("monitor")

        sess_a = await Session.from_cookies(
            mail="a@example.com",
            username="PlayerA",
            mundo="1",
            servidor="en",
            cookies={"ikariam": "cookie-a", "PHPSESSID": "php-a"},
            word="Alpha",
        )
        sess_b = await Session.from_cookies(
            mail="b@example.com",
            username="PlayerB",
            mundo="2",
            servidor="de",
            cookies={"ikariam": "cookie-b", "PHPSESSID": "php-b"},
            word="Beta",
        )
        sm.register_session(sess_a)
        sm.register_session(sess_b)

        a_sleeping = asyncio.Event()
        b_sleeping = asyncio.Event()

        @task("_test_iso_sleeper")
        async def iso_sleeper(session, flag_name):
            if flag_name == "a":
                a_sleeping.set()
            else:
                b_sleeping.set()
            await wait(60)

        try:
            rec_a = await tm.start_task(sess_a, iso_sleeper, action="_test_iso_sleeper", config={"flag_name": "a"})
            rec_b = await tm.start_task(sess_b, iso_sleeper, action="_test_iso_sleeper", config={"flag_name": "b"})

            await asyncio.wait_for(a_sleeping.wait(), timeout=2.0)
            await asyncio.wait_for(b_sleeping.wait(), timeout=2.0)
            assert a_sleeping.is_set() and b_sleeping.is_set()

            # Simulate Account A receiving a lobby session-rotation reload payload on GET
            reload_payload = '[["custom",["reload",{"link":"https:\\/\\/lobby.ikariam.gameforge.com\\/en_GB","isDevHost":0}]]]'
            sess_a.s.get = AsyncMock(return_value=_mock_response(reload_payload, 200))
            sess_b.s.get = AsyncMock(return_value=_mock_response('<html>actionRequest: "tokB"</html>', 200))

            with patch("ikabot.helpers.botComm.sendToBot", new_callable=AsyncMock) as mock_bot:
                with pytest.raises(SessionExpiredError):
                    await sess_a.get()

                # Wait briefly for async expiry completion task
                deadline = time.monotonic() + 2.0
                while rec_a.state == "running" and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)

                # Account A expired and its task was cancelled
                assert rec_a.state == "cancelled"
                assert sm.get_session_state(rec_a.account_key) == "expired"

                # Account B is COMPLETELY UNTOUCHED and still works!
                assert rec_b.state == "running"
                assert sm.get_session_state(rec_b.account_key) == "active"
                html_b = await sess_b.get()
                assert "tokB" in html_b

                # Triggering expiry again on already-expired Account A is idempotent (no duplicate events/alerts)
                await sm.handle_session_expired(rec_a.account_key, "duplicate")
                await asyncio.sleep(0.05)
                assert mock_bot.call_count <= 1

            events = []
            while not q.empty():
                events.append(q.get_nowait())
            expired_events = [e for e in events if e["event"] == "session_expired"]
            assert len(expired_events) == 1
            assert expired_events[0]["data"]["account_key"] == list(rec_a.account_key)
            assert rec_a.task_id in expired_events[0]["data"]["cancelled_tasks"]
        finally:
            await tm.stop_all()
            await sm.aclose_all()
            _TASK_REGISTRY.pop("_test_iso_sleeper", None)

    asyncio.run(_run())


def test_raw_request_and_import_ikariam_cookie(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        sess = await Session.from_cookies(
            mail="c@example.com",
            username="CookieUser",
            mundo="3",
            servidor="en",
            cookies={"ikariam": "old-cookie", "PHPSESSID": "php-c"},
        )
        sess._in_executor = True

        try:
            # raw_request does NOT trigger SessionExpiredError even on lobby redirect
            sess.s.request = AsyncMock(
                return_value=_mock_response("nologin_umod", 302, location="https://lobby.ikariam.gameforge.com/")
            )
            raw_resp = await sess.raw_request(
                "POST", "", payload={"action": "ActivateVacationMode"}, allow_redirects=False
            )
            assert raw_resp.status_code == 302
            assert "nologin_umod" in raw_resp.text

            # import_ikariam_cookie: network error leaves existing cookie jar & disk untouched
            with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock, side_effect=httpx.ReadTimeout("boom")):
                net_err = await sess.import_ikariam_cookie("ikariam=untested-cookie")
            assert net_err["ok"] is False
            assert sess.s.cookies.get("ikariam") == "old-cookie"
            assert sess.getSessionData()["cookies"]["ikariam"] == "old-cookie"

            # import_ikariam_cookie: invalid cookie never pollutes self.s.cookies and checks previous
            with patch.object(
                httpx.AsyncClient,
                "get",
                new_callable=AsyncMock,
                side_effect=[
                    _mock_response('<a href="index.php?logout">logout</a>', 200),
                    _mock_response('<html>ok actionRequest: "123"</html>', 200),
                ],
            ):
                bad = await sess.import_ikariam_cookie("ikariam=bad-cookie")
            assert bad["ok"] is False
            assert bad["previous_alive"] is True
            assert sess.s.cookies.get("ikariam") == "old-cookie"

            # import_ikariam_cookie: valid cookie persists to jar & disk
            with patch.object(
                httpx.AsyncClient,
                "get",
                new_callable=AsyncMock,
                return_value=_mock_response('<html>valid game page</html>', 200),
            ):
                good = await sess.import_ikariam_cookie("ikariam=fresh-cookie")
            assert good["ok"] is True
            assert sess.s.cookies.get("ikariam") == "fresh-cookie"
            assert sess.getSessionData()["cookies"]["ikariam"] == "fresh-cookie"
        finally:
            await sess.aclose()

    asyncio.run(_run())


def test_from_cookies_without_phpsessid_never_triggers_login_or_sysexit(tmp_path, monkeypatch):
    """Regression #1: missing PHPSESSID in executor mode must not KeyError or SystemExit."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)

        sess = await Session.from_cookies(
            mail="nophp@example.com",
            username="NoPhpUser",
            mundo="4",
            servidor="en",
            cookies={"ikariam": "only-ikariam-cookie"},
        )
        sm.register_session(sess)
        sess.s.get = AsyncMock(return_value=_mock_response('<html>ok actionRequest: "tok4"</html>', 200))

        try:
            html = await sess.get()
            assert "tok4" in html

            # Session expiry inside executor raises SessionExpiredError, never SystemExit
            with pytest.raises(SessionExpiredError):
                await sess._session_expired()
        finally:
            await sm.aclose_all()

    asyncio.run(_run())


def test_task_hitting_session_expired_sends_no_duplicate_crash_alert(tmp_path, monkeypatch):
    """Regression #2: @task hitting SessionExpiredError must NOT call _send_error traceback alert."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)
        loop = asyncio.get_running_loop()
        bus.bind_loop(loop)
        tm.bind_loop(loop)
        sm.bind_loop(loop)

        sess = await Session.from_cookies(
            mail="exp@example.com",
            username="ExpPlayer",
            mundo="1",
            servidor="en",
            cookies={"ikariam": "ck", "PHPSESSID": "php"},
        )
        sm.register_session(sess)
        reload_payload = '[["custom",["reload",{"link":"https:\\/\\/lobby.ikariam.gameforge.com\\/en_GB","isDevHost":0}]]]'
        sess.s.get = AsyncMock(return_value=_mock_response(reload_payload, 200))

        @task("_test_expire_task_no_alert")
        async def rotating_task(session):
            await session.get()

        try:
            with patch("ikabot.helpers.decorators._send_error") as mock_send_error, \
                 patch("ikabot.helpers.botComm.sendToBot", new_callable=AsyncMock) as mock_bot:
                rec = await tm.start_task(sess, rotating_task, action="_test_expire_task_no_alert")
                await rec._asyncio_task
                await asyncio.sleep(0.05)

                assert rec.state == "cancelled"
                mock_send_error.assert_not_called()
                assert mock_bot.call_count <= 1
        finally:
            _TASK_REGISTRY.pop("_test_expire_task_no_alert", None)
            await tm.stop_all()
            await sm.aclose_all()

    asyncio.run(_run())


def test_concurrent_attach_and_get_or_create_deduplicate_from_saved(tmp_path, monkeypatch):
    """Regression #3a: concurrent attach_session / get_or_create_session must only call from_saved once."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    call_count = 0

    async def slow_from_saved(**kwargs):
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.1)
        return await Session.from_cookies(
            mail="race@example.com",
            username="Racer",
            mundo="7",
            servidor="en",
            cookies={"ikariam": "ck-r", "PHPSESSID": "php-r"},
            word="Zeta",
        )

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)
        sm2 = SessionManager(tm, bus)

        try:
            with patch.object(Session, "from_saved", side_effect=slow_from_saved):
                r1, r2 = await asyncio.gather(
                    sm.attach_session(email="race@example.com", world="s7-en", player="Racer"),
                    sm.attach_session(email="race@example.com", world="s7-en", player="Racer"),
                )
                assert call_count == 1
                assert r1["account_key"] == r2["account_key"]

                # Also verify concurrent get_or_create_session on a fresh manager
                call_count_before = call_count
                s1, s2 = await asyncio.gather(
                    sm2.get_or_create_session(email="race@example.com", world="s7-en", player="Racer"),
                    sm2.get_or_create_session(email="race@example.com", world="s7-en", player="Racer"),
                )
                assert call_count - call_count_before == 1
                assert s1 is s2
        finally:
            await sm.aclose_all()
            await sm2.aclose_all()

    asyncio.run(_run())


def test_concurrent_session_http_requests_and_sync_bridge(tmp_path, monkeypatch):
    """Verify AsyncSession handles concurrent coroutines + SyncSessionBridge threads cleanly."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        sess = await AsyncSession.from_cookies(
            mail="conc@example.com",
            username="ConcUser",
            mundo="8",
            servidor="en",
            cookies={"ikariam": "ck8", "PHPSESSID": "php8"},
        )
        sess._in_executor = True

        async def slow_get(url, **kwargs):
            await asyncio.sleep(0.02)
            return _mock_response(f"<html>ok {url}</html>", 200, url=str(url))

        sess.s.get = slow_get

        try:
            # 6 concurrent coroutines on AsyncSession
            async_results = await asyncio.gather(
                *(sess.get(f"view=city&n={i}") for i in range(6))
            )
            assert len(async_results) == 6
            for i, body in enumerate(async_results):
                assert f"n={i}" in body

            # 6 concurrent worker threads via SyncSessionBridge
            loop = asyncio.get_running_loop()
            bridge = SyncSessionBridge(sess, loop)
            thread_results = await asyncio.gather(
                *(asyncio.to_thread(bridge.get, f"view=island&t={i}") for i in range(6))
            )
            assert len(thread_results) == 6
            for i, body in enumerate(thread_results):
                assert f"t={i}" in body

            for entry in sess.requestHistory:
                assert entry["response"] is not None
                assert entry["response"]["status"] == 200
        finally:
            await sess.aclose()

    asyncio.run(_run())


def test_detach_session_leaves_other_accounts_intact(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)
        s1 = await Session.from_cookies(
            mail="1@ex.com", username="One", mundo="1", servidor="en", cookies={"ikariam": "c1", "PHPSESSID": "p1"}
        )
        s2 = await Session.from_cookies(
            mail="2@ex.com", username="Two", mundo="2", servidor="en", cookies={"ikariam": "c2", "PHPSESSID": "p2"}
        )
        try:
            info1 = sm.register_session(s1)
            info2 = sm.register_session(s2)

            assert len(sm.list_sessions()["sessions"]) == 2
            res = await sm.detach_session(info1["account_key"], stop_tasks=True)
            assert res["detached"] is True
            remaining = sm.list_sessions()["sessions"]
            assert len(remaining) == 1
            assert remaining[0]["account_key"] == info2["account_key"]
        finally:
            await sm.aclose_all()

    asyncio.run(_run())


def test_attach_session_force_refresh_metadata_and_contextvars(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    calls = []

    async def fake_from_saved(**kwargs):
        calls.append(
            {
                "kwargs": dict(kwargs),
                "player_ctx": current_player.get(),
                "ak_ctx": current_account_key.get(),
                "in_executor": in_executor(),
            }
        )
        return await Session.from_cookies(
            mail=kwargs.get("mail") or "meta@example.com",
            username=kwargs.get("player") or "MetaHero",
            mundo="3",
            servidor="de",
            cookies={"ikariam": f"ck-{len(calls)}", "PHPSESSID": f"php-{len(calls)}"},
            user_agent=kwargs.get("user_agent"),
            locale=kwargs.get("locale"),
            gf_lang=kwargs.get("gf_lang"),
            timezone_id=kwargs.get("timezone_id"),
            word="Gamma",
        )

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)
        try:
            with patch.object(Session, "from_saved", side_effect=fake_from_saved):
                # First attach calls from_saved with metadata & ContextVars bound
                s1 = await sm.attach_session(
                    email="meta@example.com",
                    world="s3-de",
                    player="MetaHero",
                    user_agent="Custom-UA/1.0",
                    locale="de-DE",
                    gf_lang="de",
                    timezone_id="Europe/Berlin",
                )
                assert len(calls) == 1
                assert calls[0]["kwargs"]["user_agent"] == "Custom-UA/1.0"
                assert calls[0]["kwargs"]["locale"] == "de-DE"
                assert calls[0]["kwargs"]["gf_lang"] == "de"
                assert calls[0]["kwargs"]["timezone_id"] == "Europe/Berlin"
                assert calls[0]["player_ctx"] == "MetaHero"
                assert calls[0]["ak_ctx"] == ("meta@example.com", "MetaHero", "3", "de")
                assert calls[0]["in_executor"] is True
                assert current_player.get() is None

                # Second attach without force_refresh reuses active session
                s2 = await sm.attach_session(
                    email="meta@example.com",
                    world="s3-de",
                    player="MetaHero",
                )
                assert len(calls) == 1
                assert s2["account_key"] == s1["account_key"]

                # Third attach WITH force_refresh=True forces a fresh from_saved call
                s3 = await sm.attach_session(
                    email="meta@example.com",
                    world="s3-de",
                    player="MetaHero",
                    force_refresh=True,
                    user_agent="Refreshed-UA/2.0",
                )
                assert len(calls) == 2
                assert calls[1]["kwargs"]["user_agent"] == "Refreshed-UA/2.0"
                assert s3["account_key"] == s1["account_key"]
        finally:
            await sm.aclose_all()

    asyncio.run(_run())


def test_register_and_detach_defer_aclose_while_tasks_running(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sm = SessionManager(tm, bus)
        loop = asyncio.get_running_loop()
        bus.bind_loop(loop)
        tm.bind_loop(loop)
        sm.bind_loop(loop)

        release_ev = asyncio.Event()
        started_ev = asyncio.Event()

        sess1 = await Session.from_cookies(
            mail="def@example.com",
            username="DefUser",
            mundo="1",
            servidor="en",
            cookies={"ikariam": "c1", "PHPSESSID": "p1"},
        )
        sess2 = await Session.from_cookies(
            mail="def@example.com",
            username="DefUser",
            mundo="1",
            servidor="en",
            cookies={"ikariam": "c2", "PHPSESSID": "p2"},
        )
        orig_aclose1 = sess1.aclose
        closed1 = False

        async def tracked_aclose1():
            nonlocal closed1
            closed1 = True
            await orig_aclose1()

        sess1.aclose = tracked_aclose1

        @task("_test_defer_close_task")
        async def hold_sess(session):
            started_ev.set()
            await release_ev.wait()

        try:
            sm.register_session(sess1)
            rec = await tm.start_task(sess1, hold_sess, action="_test_defer_close_task")
            await asyncio.wait_for(started_ev.wait(), timeout=2.0)

            # Replacing sess1 with sess2 while hold_sess is still running MUST defer aclose(sess1)
            sm.register_session(sess2)
            await asyncio.sleep(0.05)
            assert closed1 is False
            assert len(sm._bg_tasks) >= 1

            # Once hold_sess finishes, deferred aclose(sess1) runs automatically!
            release_ev.set()
            await rec._asyncio_task
            deadline = time.monotonic() + 2.0
            while not closed1 and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert closed1 is True
        finally:
            release_ev.set()
            await tm.stop_all()
            await sm.aclose_all()
            _TASK_REGISTRY.pop("_test_defer_close_task", None)

    asyncio.run(_run())

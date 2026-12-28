#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import logging
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock, patch

import psutil
import pytest

from ikabot.executor.context import (
    TaskCancelled,
    current_account_key,
    current_player,
    get_current_task_id,
    in_executor,
)
from ikabot.executor.tasks import EventBus, TaskManager
from ikabot.helpers.decorators import _TASK_REGISTRY, configurator, task
from ikabot.helpers.logging import ExecutorLogHandler, getLogger
from ikabot.helpers.process import set_child_mode, updateProcessList
from ikabot.helpers.signals import setInfoSignal
from ikabot.helpers.varios import async_wait, sync_wait, wait
from ikabot.web.session import AsyncSession, Session, SyncSessionBridge


class _DummySession:
    def __init__(self, mail="a@test.com", username="Alice", mundo="1", servidor="en"):
        self.mail = mail
        self.username = username
        self.mundo = mundo
        self.servidor = servidor
        self.word = f"s{mundo}-{servidor}"
        self.host = f"s{mundo}-{servidor}.ikariam.gameforge.com"
        self.urlBase = f"https://{self.host}/index.php?"
        self.padre = False
        self.logged = True
        self._in_executor = True
        self.on_expired = None
        self._task_manager = None
        self.logger = getLogger("test_tasks.session")
        self.logout_calls = 0

    _is_executor_managed = Session._is_executor_managed
    setStatus = Session.setStatus

    def logout(self):
        self.logout_calls += 1
        Session.logout(self)


def test_sync_sleeping_task_cancels_under_200ms_and_no_crash_alert():
    """Gate 1 requirement: <200ms cancellation of a sleeping sync task, surviving
    broad `except Exception:` blocks and NOT sending Telegram/Discord crash alerts.
    """
    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        q = bus.subscribe("test")
        sess = _DummySession()

        entered_sleep = threading.Event()
        swallowed_exception = False

        @task("_test_sync_sleep_cancel")
        def sync_sleeper(session):
            nonlocal swallowed_exception
            session.setStatus("sleeping now")
            setInfoSignal(session, "sync sleeper info")
            set_child_mode(session)
            entered_sleep.set()
            try:
                sync_wait(60)
            except Exception:
                # TaskCancelled inherits from BaseException so this must NOT catch it
                swallowed_exception = True
                time.sleep(5)

        try:
            with patch("ikabot.helpers.decorators._send_error") as mock_send_error:
                rec = await tm.start_task(sess, sync_sleeper, action="_test_sync_sleep_cancel")
                assert rec.task_id == 1
                assert rec.kind == "sync_thread"
                assert rec.to_dict()["pid"] == 1

                # Wait for thread to enter wait(60)
                await asyncio.to_thread(entered_sleep.wait, 2.0)
                assert entered_sleep.is_set()
                await asyncio.sleep(0.02)

                t0 = time.perf_counter()
                stopped = await tm.stop_task(rec.task_id, timeout=2.0)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0

                assert stopped is True
                assert elapsed_ms < 200.0, f"Sync cancellation took {elapsed_ms:.1f}ms (>= 200ms)"
                assert swallowed_exception is False
                assert rec.state == "cancelled"
                assert rec.finished_at is not None
                assert rec.info == "sync sleeper info"
                mock_send_error.assert_not_called()
                assert sess.logout_calls == 1

            events = []
            while not q.empty():
                events.append(q.get_nowait())
            ev_names = [e["event"] for e in events]
            assert "task_started" in ev_names
            assert "task_status_changed" in ev_names
            assert "task_info_changed" in ev_names
            assert "task_cancelled" in ev_names
            assert "task_failed" not in ev_names
        finally:
            _TASK_REGISTRY.pop("_test_sync_sleep_cancel", None)

    asyncio.run(_run())


def test_async_task_lifecycle_contextvars_and_cancellation():
    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sess = _DummySession(mail="b@test.com", username="Bob", mundo="2", servidor="de")
        observed = {}

        @task("_test_async_quick")
        async def async_quick(session, value):
            observed["task_id"] = get_current_task_id()
            observed["player"] = current_player.get()
            observed["account_key"] = current_account_key.get()
            observed["in_executor"] = in_executor()
            session.setStatus(f"working:{value}")
            setInfoSignal(session, f"info:{value}")
            await async_wait(0.01)

        @task("_test_async_cancel")
        async def async_sleeper(session):
            await async_wait(60)

        try:
            rec1 = await tm.start_task(sess, async_quick, action="_test_async_quick", config={"value": 7})
            assert rec1.kind == "async"
            await rec1._asyncio_task

            assert rec1.state == "finished"
            assert rec1.status == "working:7"
            assert rec1.info == "info:7"
            assert observed == {
                "task_id": rec1.task_id,
                "player": "Bob",
                "account_key": ("b@test.com", "Bob", "2", "de"),
                "in_executor": True,
            }
            d = rec1.to_dict()
            assert set(d.keys()) == {
                "task_id", "pid", "action", "account_key", "status", "state",
                "kind", "date", "finished_at", "config", "info", "error", "os_pid",
            }
            assert d["pid"] == d["task_id"]
            assert d["account_key"] == ["b@test.com", "Bob", "2", "de"]

            with patch("ikabot.helpers.decorators._send_error") as mock_send_error:
                rec2 = await tm.start_task(sess, async_sleeper, action="_test_async_cancel")
                assert rec2.task_id == rec1.task_id + 1
                await asyncio.sleep(0.02)
                t0 = time.perf_counter()
                stopped = await tm.stop_task(rec2.task_id)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                assert stopped is True
                assert elapsed_ms < 200.0
                assert rec2.state == "cancelled"
                mock_send_error.assert_not_called()
        finally:
            _TASK_REGISTRY.pop("_test_async_quick", None)
            _TASK_REGISTRY.pop("_test_async_cancel", None)

    asyncio.run(_run())


def test_task_failure_records_error_and_sends_alert():
    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        q = bus.subscribe("err_sub")
        sess = _DummySession()

        @task("_test_failing_task")
        async def failing(session):
            raise ValueError("kaboom")

        try:
            with patch("ikabot.helpers.decorators._send_error") as mock_send_error:
                rec = await tm.start_task(sess, failing, action="_test_failing_task")
                await rec._asyncio_task
                assert rec.state == "failed"
                assert "kaboom" in (rec.error or "")
                mock_send_error.assert_called_once()

            events = []
            while not q.empty():
                events.append(q.get_nowait())
            assert any(e["event"] == "task_failed" for e in events)
        finally:
            _TASK_REGISTRY.pop("_test_failing_task", None)

    asyncio.run(_run())


def test_update_process_list_scoped_by_account_key_and_logging_context():
    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sess_a = _DummySession(mail="a@test.com", username="Alice", mundo="1", servidor="en")
        sess_b = _DummySession(mail="b@test.com", username="Bob", mundo="2", servidor="fr")
        sess_a._task_manager = tm
        sess_b._task_manager = tm

        handler = ExecutorLogHandler(max_records=50)
        root_logger = logging.getLogger()
        prev_level = root_logger.level
        root_logger.setLevel(logging.INFO)
        root_logger.addHandler(handler)

        seen_a = []
        seen_b = []

        @task("_test_scope_a")
        def task_a(session):
            getLogger("test.scope").info("log from alice")
            seen_a.extend(updateProcessList(session))
            sync_wait(10)

        @task("_test_scope_b")
        async def task_b(session):
            getLogger("test.scope").info("log from bob")
            seen_b.extend(updateProcessList(session))
            await wait(10)

        try:
            rec_a = await tm.start_task(sess_a, task_a, action="_test_scope_a")
            rec_b = await tm.start_task(sess_b, task_b, action="_test_scope_b")
            await asyncio.sleep(0.1)

            assert [t["task_id"] for t in updateProcessList(sess_a)] == [rec_a.task_id]
            assert [t["task_id"] for t in updateProcessList(sess_b)] == [rec_b.task_id]

            recs = handler.get_records()
            alice_logs = [r for r in recs if r["raw_message"] == "log from alice"]
            bob_logs = [r for r in recs if r["raw_message"] == "log from bob"]
            assert alice_logs and alice_logs[-1]["player"] == "Alice"
            assert alice_logs[-1]["task_id"] == rec_a.task_id
            assert bob_logs and bob_logs[-1]["player"] == "Bob"
            assert bob_logs[-1]["task_id"] == rec_b.task_id

            await tm.stop_all()
        finally:
            root_logger.removeHandler(handler)
            root_logger.setLevel(prev_level)
            _TASK_REGISTRY.pop("_test_scope_a", None)
            _TASK_REGISTRY.pop("_test_scope_b", None)

    asyncio.run(_run())


def test_legacy_process_reaper_and_stop():
    async def _run():
        bus = EventBus()
        tm = TaskManager(bus, reaper_interval=0.05)
        q = bus.subscribe("legacy")
        tm.start_reaper()
        try:
            # 1) Short-lived subprocess reaped automatically
            short_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.1)"])
            rec1 = tm.register_legacy_task(
                action="lcm_short",
                account_key=["a@test.com", "Alice", "1", "en"],
                os_pid=short_proc.pid,
            )
            short_proc.wait(timeout=5)

            deadline = time.monotonic() + 2.0
            while rec1.state == "running" and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert rec1.state == "finished"

            # 2) Long-lived subprocess terminated by stop_task
            long_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                rec2 = tm.register_legacy_task(
                    action="lcm_long",
                    account_key=["a@test.com", "Alice", "1", "en"],
                    os_pid=long_proc.pid,
                )
                stopped = await tm.stop_task(rec2.task_id, timeout=3.0)
                assert stopped is True
                assert rec2.state == "cancelled"
                long_proc.wait(timeout=3.0)
            finally:
                if long_proc.poll() is None:
                    long_proc.kill()
                    long_proc.wait(timeout=2.0)

            ev_names = []
            while not q.empty():
                ev_names.append(q.get_nowait()["event"])
            assert "task_started" in ev_names
            assert "task_finished" in ev_names
            assert "task_cancelled" in ev_names
        finally:
            await tm.stop_all()

    asyncio.run(_run())


def test_configurator_direct_tui_invocation_returns_config_dict():
    ran_task = False

    @task("_test_direct_cfg")
    def my_task(session, minutes):
        nonlocal ran_task
        ran_task = True

    @configurator
    def _test_direct_cfg(session, event, stdin_fd, predetermined_input):
        # Verify existing configurators that call event.set() still work with event=None
        event.set()
        return {"session": session, "minutes": 15}

    try:
        sess = _DummySession()
        cfg = _test_direct_cfg(sess, None, None, [])
        assert cfg == {"session": sess, "minutes": 15}
        assert ran_task is False
    finally:
        _TASK_REGISTRY.pop("_test_direct_cfg", None)


def test_start_task_by_name_prepare_and_custom_path(tmp_path):
    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        sess = _DummySession()
        seen_cfg = {}

        def _prep(session, count=1):
            if count < 1:
                raise ValueError("count must be >= 1")
            return {"count": int(count) * 2}

        @task("_test_prep_task", prepare=_prep)
        async def prep_task(session, count=1):
            seen_cfg["count"] = count

        custom_file = tmp_path / "my_custom_mod.py"
        custom_file.write_text(
            "from ikabot.helpers.decorators import task\n"
            "@task('my_custom_mod')\n"
            "async def run_custom(session, tag='ok'):\n"
            "    session.setStatus('custom:' + tag)\n",
            encoding="utf-8",
        )

        try:
            with pytest.raises(ValueError, match="count must be >= 1"):
                await tm.start_task_by_name(sess, "_test_prep_task", {"count": 0})

            rec = await tm.start_task_by_name(sess, "_test_prep_task", {"count": 3})
            await rec._asyncio_task
            assert seen_cfg["count"] == 6
            assert rec.config == {"count": 6}
            assert rec.state == "finished"

            # the menu already prepared this config: it is not prepared twice
            rec = await tm.start_task_by_name(sess, "_test_prep_task", {"count": 6}, prepared=True)
            await rec._asyncio_task
            assert rec.config == {"count": 6}
            with pytest.raises(ValueError, match="Unknown config parameter"):
                await tm.start_task_by_name(sess, "_test_prep_task", {"nope": 1}, prepared=True)

            rec_c = await tm.start_task_by_name(
                sess,
                "my_custom_mod",
                {"tag": "v1"},
                custom_path=str(custom_file),
                action_label="lcm_my_custom_mod",
            )
            await rec_c._asyncio_task
            assert rec_c.action == "lcm_my_custom_mod"
            assert rec_c.status == "custom:v1"
            assert rec_c.state == "finished"
        finally:
            _TASK_REGISTRY.pop("_test_prep_task", None)
            _TASK_REGISTRY.pop("my_custom_mod", None)

    asyncio.run(_run())


def test_city_list_is_read_once_per_launch_but_always_by_running_tasks():
    from ikabot.helpers.taskConfig import requireOwnCity

    page = (
        r"relatedCityData: JSON.parse('{\"city_1\":{\"id\":1,\"name\":\"A\",\"relationship\":\"ownCity\"},"
        r"\"city_2\":{\"id\":2,\"name\":\"B\",\"relationship\":\"ownCity\"},\"additionalInfo\":1}')"
    )

    async def _run():
        tm = TaskManager(EventBus())
        sess = _DummySession()
        reads = []

        async def get(*args, **kwargs):
            reads.append(1)
            return page

        sess.get = get

        async def check(session, cities):
            return {"cities": [await requireOwnCity(session, city, "cities") for city in cities]}

        @task("_test_city_list_task", prepare=check)
        async def body(session, cities):
            reads.clear()
            await check(session, cities)

        try:
            for _ in range(2):  # the second launch does not reuse the list of the first one
                reads.clear()
                with pytest.raises(ValueError, match="not one of your cities"):
                    await tm.start_task_by_name(sess, "_test_city_list_task", {"cities": [1, 2, 3]})
                assert len(reads) == 1

            rec = await tm.start_task_by_name(sess, "_test_city_list_task", {"cities": [1, 2]})
            await rec._asyncio_task
            assert rec.state == "finished"
            assert len(reads) == 2
        finally:
            _TASK_REGISTRY.pop("_test_city_list_task", None)

    asyncio.run(_run())


def test_sync_task_receives_sync_session_bridge_for_async_session(tmp_path, monkeypatch):
    """Sync @task run by TaskManager against an AsyncSession receives a SyncSessionBridge."""
    from unittest.mock import AsyncMock
    import httpx
    from ikabot.helpers.sessionStorage import init_storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    init_storage()

    async def _run():
        bus = EventBus()
        tm = TaskManager(bus)
        tm.bind_loop(asyncio.get_running_loop())

        sess = await AsyncSession.from_cookies(
            mail="bridge@test.com",
            username="BridgeUser",
            mundo="1",
            servidor="en",
            cookies={"ikariam": "ck", "PHPSESSID": "php"},
        )
        sess._in_executor = True
        sess.s.get = AsyncMock(
            return_value=httpx.Response(
                200,
                text="<html>bridged-sync-ok</html>",
                request=httpx.Request("GET", sess.urlBase),
            )
        )

        observed = {}

        @task("_test_sync_bridge_task")
        def sync_bridge_task(session):
            observed["is_bridge"] = isinstance(session, SyncSessionBridge)
            observed["html"] = session.get("view=city")
            session.setStatus("bridge-done")

        try:
            rec = await tm.start_task(sess, sync_bridge_task, action="_test_sync_bridge_task")
            await rec._asyncio_task
            assert rec.state == "finished"
            assert observed["is_bridge"] is True
            assert "bridged-sync-ok" in observed["html"]
            assert rec.status == "bridge-done"
        finally:
            _TASK_REGISTRY.pop("_test_sync_bridge_task", None)
            await sess.aclose()

    asyncio.run(_run())


def test_task_manager_prepare_contextvars_finished_cap_and_friendly_word_filter():
    async def _run():
        bus = EventBus()
        tm = TaskManager(bus, max_finished_tasks=3)
        sess_a = _DummySession(mail="a@test.com", username="Alice", mundo="1", servidor="en")
        sess_a.word = "Alpha"
        sess_b = _DummySession(mail="b@test.com", username="Bob", mundo="2", servidor="de")
        sess_b.word = "Beta"

        prep_ctx = {}

        async def _prep(session, val=1):
            prep_ctx["player"] = current_player.get()
            prep_ctx["ak"] = current_account_key.get()
            prep_ctx["in_executor"] = in_executor()
            return {"val": val}

        @task("_test_ctx_prep", prepare=_prep)
        async def quick_t(session, val=1):
            return None

        @task("_test_keep_running")
        async def running_t(session):
            await async_wait(60)

        try:
            # 1. prepare() binds ContextVars and resets them afterwards
            r0 = await tm.start_task_by_name(sess_a, "_test_ctx_prep", {"val": 5})
            assert prep_ctx == {
                "player": "Alice",
                "ak": ("a@test.com", "Alice", "1", "en"),
                "in_executor": True,
            }
            assert current_player.get() is None
            assert current_account_key.get() is None
            await r0._asyncio_task

            # 2. Friendly world name filtering works for both native & legacy tasks
            #    while preserving exact 13-key TaskRecord.to_dict() schema!
            tm.set_word_lookup(lambda ak: "Beta" if ak[1] == "Bob" else "Alpha")
            r_run_a = await tm.start_task(sess_a, running_t, action="_test_keep_running")
            r_run_b = await tm.start_task(sess_b, running_t, action="_test_keep_running")
            assert set(r_run_a.to_dict().keys()) == {
                "task_id", "pid", "action", "account_key", "status", "state",
                "kind", "date", "finished_at", "config", "info", "error", "os_pid",
            }
            alpha_tasks = tm.list_tasks(world="Alpha")
            beta_tasks = tm.list_tasks(world="beta")
            assert [t["task_id"] for t in alpha_tasks] == [r_run_a.task_id]
            assert [t["task_id"] for t in beta_tasks] == [r_run_b.task_id]

            # 3. Finished task cap (max_finished_tasks=3) evicts oldest terminal tasks
            #    and never evicts running tasks
            finished_ids = [r0.task_id]
            for i in range(5):
                rec = await tm.start_task(sess_a, quick_t, action="_test_ctx_prep", config={"val": i})
                await rec._asyncio_task
                finished_ids.append(rec.task_id)

            all_recs = tm.list_tasks(include_finished=True)
            running_ids = {t["task_id"] for t in all_recs if t["state"] == "running"}
            retained_finished_ids = [t["task_id"] for t in all_recs if t["state"] != "running"]
            assert running_ids == {r_run_a.task_id, r_run_b.task_id}
            assert len(retained_finished_ids) == 3
            assert retained_finished_ids == finished_ids[-3:]
        finally:
            await tm.stop_all()
            _TASK_REGISTRY.pop("_test_ctx_prep", None)
            _TASK_REGISTRY.pop("_test_keep_running", None)

    asyncio.run(_run())


def test_reap_legacy_processes_access_denied_stays_alive_and_zombie_reaped():
    bus = EventBus()
    tm = TaskManager(bus)

    r_denied = tm.register_legacy_task(
        action="lcm_denied",
        account_key=("a@test.com", "Alice", "1", "en"),
        os_pid=60001,
    )
    r_zombie = tm.register_legacy_task(
        action="lcm_zombie",
        account_key=("a@test.com", "Alice", "1", "en"),
        os_pid=60002,
    )

    zombie_proc = MagicMock()
    zombie_proc.status.return_value = psutil.STATUS_ZOMBIE
    zombie_proc.is_running.return_value = True

    def _fake_process(pid):
        if pid == 60001:
            raise psutil.AccessDenied(pid)
        return zombie_proc

    with patch("ikabot.executor.protocol.psutil.Process", side_effect=_fake_process):
        reaped = tm.reap_legacy_processes()

    assert r_denied.state == "running"
    assert r_zombie.state == "finished"
    assert reaped == [r_zombie.task_id]

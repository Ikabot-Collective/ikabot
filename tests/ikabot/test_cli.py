#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Comprehensive unit and integration tests for :mod:`ikabot.cli`."""

import asyncio
from contextlib import contextmanager
import io
import json
import os
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import psutil
import pytest

from ikabot.cli import (
    is_cli_invocation,
    parse_batch_arg,
    parse_cli_args,
    parse_config_arg,
    run_cli,
    run_cli_task,
)
from ikabot.executor.daemon import is_executor_running, stop_executor
from ikabot.executor.protocol import IKABOT_EXECUTOR_DIR_ENV, read_executor_info
from ikabot.executor.server import ExecutorServer
from ikabot.helpers.decorators import _TASK_REGISTRY, task
from ikabot.helpers.logging import getLogger
from ikabot.helpers.sessionStorage import init_storage
from ikabot.helpers.varios import wait


@contextmanager
def _running_executor(tmp_path, monkeypatch):
    """Run a real ExecutorServer in a dedicated background asyncio thread."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv(IKABOT_EXECUTOR_DIR_ENV, str(tmp_path))
    init_storage()

    loop = asyncio.new_event_loop()
    server = ExecutorServer(data_dir=tmp_path)
    started = threading.Event()
    err_holder = []

    def _runner():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(server.start())
            started.set()
            loop.run_until_complete(server.serve_forever())
        except Exception as exc:
            err_holder.append(exc)
            started.set()
        finally:
            try:
                loop.run_until_complete(server.stop())
            except Exception:
                pass
            loop.close()

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    assert started.wait(timeout=5.0), "ExecutorServer failed to start in time"
    if err_holder:
        raise err_holder[0]

    try:
        yield server, tmp_path, loop
    finally:
        if not loop.is_closed():
            loop.call_soon_threadsafe(server.request_shutdown)
        t.join(timeout=5.0)


def _attach_fake_account(server, loop, *, email, world, player, word="Alpha", cookies=None):
    fut = asyncio.run_coroutine_threadsafe(
        server.session_manager.attach_session(
            email=email,
            world=world,
            player=player,
            word=word,
            cookies=cookies or {"ikariam": f"ck-{player}", "PHPSESSID": f"php-{player}"},
        ),
        loop,
    )
    return fut.result(timeout=5.0)


def _invoke_cli(argv):
    out = io.StringIO()
    err = io.StringIO()
    with patch("sys.stdout", out), patch("sys.stderr", err):
        code = run_cli(argv)
    return code, out.getvalue(), err.getvalue()


# ---------------------------------------------------------------------------
# Frozen contract: is_cli_invocation, run_cli, run_cli_task
# ---------------------------------------------------------------------------

def test_is_cli_invocation_frozen_contract():
    # Empty / bare binary
    assert not is_cli_invocation([])
    assert not is_cli_invocation(["ikabot"])

    # Legacy positional predetermined_input must NEVER trigger CLI mode
    assert not is_cli_invocation(["ikabot", "email@example.com", "1", "7", "1", "20", "0"])
    assert not is_cli_invocation(["ikabot", "email", "--pass", "1", "7"])
    assert not is_cli_invocation(["ikabot", "email@example.com", "--secret", "1", "0"])
    # Subcommand keywords in position >= 2 must NOT trigger CLI mode
    assert not is_cli_invocation(["ikabot", "email@example.com", "tasks", "1"])
    assert not is_cli_invocation(["ikabot", "email@example.com", "accounts", "0"])
    assert not is_cli_invocation(["ikabot", "email@example.com", "executor"])
    assert not is_cli_invocation(["ikabot", "email@example.com", "sessions"])
    # Non-exact flag prefixes must NOT trigger CLI mode
    assert not is_cli_invocation(["ikabot", "--task-custom", "foo"])

    # New subcommands at argv[1]
    assert is_cli_invocation(["ikabot", "executor", "status"])
    assert is_cli_invocation(["ikabot", "executor"])
    assert is_cli_invocation(["ikabot", "accounts", "list"])
    assert is_cli_invocation(["ikabot", "sessions", "list"])
    assert is_cli_invocation(["ikabot", "tasks", "list"])
    assert is_cli_invocation(["ikabot", "tasks", "stop", "1"])

    # Existing CLI flags (both --flag val and --flag=val)
    for flag in (
        "--task",
        "--config",
        "--batch",
        "--cities",
        "--email",
        "--world",
        "--server",
        "--player",
    ):
        assert is_cli_invocation(["ikabot", flag, "x"])
        assert is_cli_invocation(["ikabot", f"{flag}=x"])
    assert is_cli_invocation(["ikabot", "-h"])
    assert is_cli_invocation(["ikabot", "--help"])
    assert is_cli_invocation(["ikabot", "--world=s1-en", "--cities"])


def test_run_cli_help_and_run_cli_task_wrapper():
    with patch("os._exit") as mock_os_exit:
        code, out, err = _invoke_cli(["--help"])
    assert code == 0
    assert "executor" in out
    assert "accounts" in out
    assert "tasks" in out
    assert "--task" in out
    mock_os_exit.assert_not_called()

    for sub_help in (
        ["executor", "--help"],
        ["accounts", "--help"],
        ["sessions", "--help"],
        ["tasks", "--help"],
        ["tasks", "logs", "--help"],
    ):
        code, out, err = _invoke_cli(sub_help)
        assert code == 0
        assert "usage:" in out.lower()

    # run_cli_task wraps run_cli with sys.exit(...)
    with patch("ikabot.cli.run_cli", return_value=0) as mock_run:
        with pytest.raises(SystemExit) as exc:
            run_cli_task(["executor", "status"])
    assert exc.value.code == 0
    mock_run.assert_called_once_with(["executor", "status"])

    with patch("ikabot.cli.run_cli", return_value=1):
        with pytest.raises(SystemExit) as exc:
            run_cli_task(["--world", "s1"])
    assert exc.value.code == 1


# ---------------------------------------------------------------------------
# PowerShell JSON recovery, UTF-8 BOM files, and batch parsing
# ---------------------------------------------------------------------------

def test_powershell_recovery_and_utf8_bom_config(tmp_path):
    # PowerShell 5.1 strips quotes inside --config
    raw_cmd = (
        'ikabot --world=s301-en --task=alertAttacks '
        '--config "{"city_name": "My Polis", "minutes": 20}"'
    )
    args, cfg = parse_cli_args(
        ["--world", "s301-en", "--task", "alertAttacks", "--config", "{city_name: My", "Polis,", "minutes: 20}"],
        raw_cmdline=raw_cmd,
    )
    assert args.task == "alertAttacks"
    assert cfg == {"city_name": "My Polis", "minutes": 20}

    # UTF-8 with BOM file (PowerShell Set-Content -Encoding utf8)
    bom_file = tmp_path / "bom_cfg.json"
    bom_file.write_bytes(b'\xef\xbb\xbf{"minutes": 12}')
    assert parse_config_arg(f"@{bom_file}") == {"minutes": 12}

    bom_batch = tmp_path / "bom_batch.json"
    bom_batch.write_bytes(b'\xef\xbb\xbf[{"task": "alertAttacks", "config": {"minutes": 10}}]')
    reqs = parse_batch_arg(f"@{bom_batch}", overrides={"player": "Hero"})
    assert reqs == [
        {
            "action": "start_task",
            "task": "alertAttacks",
            "config": {"minutes": 10},
            "email": None,
            "world": None,
            "server": None,
            "player": "Hero",
        }
    ]


# ---------------------------------------------------------------------------
# Executor lifecycle subcommands (start / status / stop / run)
# ---------------------------------------------------------------------------

def test_executor_status_stop_run_never_autostart(tmp_path, monkeypatch):
    monkeypatch.setenv(IKABOT_EXECUTOR_DIR_ENV, str(tmp_path))

    with patch("ikabot.cli.ensure_executor_running") as mock_ensure:
        # status when stopped does NOT auto-start
        code, out, err = _invoke_cli(["executor", "status", "--data-dir", str(tmp_path), "--json"])
        assert code == 0
        assert json.loads(out) == {"status": "ok", "running": False}
        mock_ensure.assert_not_called()

        code, out, err = _invoke_cli(["executor", "status", "--data-dir", str(tmp_path)])
        assert code == 0
        assert "not running" in out.lower()
        mock_ensure.assert_not_called()

        # stop when stopped does NOT auto-start
        code, out, err = _invoke_cli(["executor", "stop", "--data-dir", str(tmp_path), "--json"])
        assert code == 0
        data = json.loads(out)
        assert data["status"] == "ok"
        assert data["stopped"] is False
        mock_ensure.assert_not_called()

        # run --foreground delegates to run_executor_foreground without spawning background daemon
        with patch("ikabot.cli.run_executor_foreground") as mock_fg:
            code, out, err = _invoke_cli(
                ["executor", "run", "--foreground", "--data-dir", str(tmp_path), "--host", "127.0.0.1", "--port", "0"]
            )
        assert code == 0
        mock_fg.assert_called_once_with(data_dir=str(tmp_path), host="127.0.0.1", port=0)
        mock_ensure.assert_not_called()


def test_executor_real_daemon_start_status_stop(tmp_path, monkeypatch):
    """Real detached daemon start, idempotent start, status, and stop via CLI."""
    monkeypatch.chdir(tmp_path)
    pid = None
    try:
        # Start daemon via CLI
        code, out, err = _invoke_cli(["executor", "start", "--data-dir", str(tmp_path), "--json"])
        assert code == 0, err
        start_data = json.loads(out)
        assert start_data["status"] == "ok"
        assert start_data["running"] is True
        assert start_data["already_running"] is False
        pid = int(start_data["executor_pid"])
        assert psutil.pid_exists(pid)

        # Second start is idempotent
        code, out, err = _invoke_cli(["executor", "start", "--data-dir", str(tmp_path), "--json"])
        assert code == 0
        start2 = json.loads(out)
        assert start2["already_running"] is True
        assert start2["executor_pid"] == pid

        # Status (human & JSON)
        code, out, err = _invoke_cli(["executor", "status", "--data-dir", str(tmp_path), "--json"])
        assert code == 0
        st = json.loads(out)
        assert st["running"] is True
        assert st["executor_pid"] == pid
        assert st["port"] > 0

        code, out, err = _invoke_cli(["executor", "status", "--data-dir", str(tmp_path)])
        assert code == 0
        assert str(pid) in out
        assert "Executor is running" in out

        # Stop via CLI
        code, out, err = _invoke_cli(["executor", "stop", "--data-dir", str(tmp_path), "--json"])
        assert code == 0
        stop_data = json.loads(out)
        assert stop_data["status"] == "ok"
        assert stop_data["stopped"] is True
        assert stop_data["executor_pid"] == pid
        assert not psutil.pid_exists(pid)
        assert read_executor_info(data_dir=tmp_path) is None
        pid = None

        # Status after stop
        code, out, err = _invoke_cli(["executor", "status", "--data-dir", str(tmp_path), "--json"])
        assert code == 0
        assert json.loads(out)["running"] is False
    finally:
        stop_executor(data_dir=tmp_path, force=True, timeout=3.0)
        if pid is not None and psutil.pid_exists(pid):
            try:
                psutil.Process(pid).kill()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Accounts / Sessions subcommands
# ---------------------------------------------------------------------------

def test_accounts_list_and_sessions_alias(tmp_path, monkeypatch):
    with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
        _attach_fake_account(server, loop, email="a@example.com", world="s1-en", player="Alice", word="Alpha")
        _attach_fake_account(server, loop, email="b@example.com", world="s2-de", player="Bob", word="Beta")

        # JSON output via `accounts list`
        code, out, err = _invoke_cli(["accounts", "list", "--data-dir", str(data_dir), "--json"])
        assert code == 0, err
        data = json.loads(out)
        assert data["status"] == "ok"
        players = {s["username"] for s in data["sessions"]}
        assert players == {"Alice", "Bob"}
        assert isinstance(data["lobbies"], list)

        # Human output via `sessions list` alias
        code, out, err = _invoke_cli(["sessions", "list", "--data-dir", str(data_dir)])
        assert code == 0, err
        assert "Active sessions:" in out
        assert "Alice" in out
        assert "Bob" in out
        assert "Saved accounts:" in out


def test_accounts_add_token_and_attach_and_detach(tmp_path, monkeypatch):
    @task("_test_cli_hold")
    async def hold_task(session):
        await wait(60)

    async def fake_validate(token, **_kwargs):
        return (
            {"id": 101, "email": "multi@example.com"},
            [
                {
                    "id": 1001,
                    "name": "HeroOne",
                    "blocked": False,
                    "accountGroup": "en_1",
                    "server": {"language": "en", "number": 1},
                },
                {
                    "id": 1002,
                    "name": "HeroTwo",
                    "blocked": False,
                    "accountGroup": "de_2",
                    "server": {"language": "de", "number": 2},
                },
            ],
            [
                {"accountGroup": "en_1", "name": "Alpha", "language": "en"},
                {"accountGroup": "de_2", "name": "Beta", "language": "de"},
            ],
        )

    async def fake_from_saved(mail=None, world=None, server=None, player=None, account_id=None):
        sess = MagicMock()
        sess.logged = True
        sess.mail = mail or "multi@example.com"
        if player == "HeroTwo" or str(account_id) == "1002" or (world and "2" in str(world)):
            sess.username = "HeroTwo"
            sess.mundo = "2"
            sess.servidor = "de"
            sess.login_servidor = "de"
            sess.word = "Beta"
            sess.host = "s2-de.ikariam.gameforge.com"
            sess.account = {"id": 1002, "name": "HeroTwo"}
        else:
            sess.username = "HeroOne"
            sess.mundo = "1"
            sess.servidor = "en"
            sess.login_servidor = "en"
            sess.word = "Alpha"
            sess.host = "s1-en.ikariam.gameforge.com"
            sess.account = {"id": 1001, "name": "HeroOne"}
        sess.getSessionData.return_value = {}
        sess.aclose = AsyncMock()
        sess.s = MagicMock()
        return sess

    try:
        with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
            with (
                patch("ikabot.executor.sessions.validate_lobby_token", side_effect=fake_validate),
                patch("ikabot.executor.sessions.Session.from_saved", side_effect=fake_from_saved),
            ):
                # 1. Token only -> saves lobby, lists accounts, attaches 0
                code, out, err = _invoke_cli(
                    ["accounts", "add", "--token=gf-token-production=tok123", "--data-dir", str(data_dir), "--json"]
                )
                assert code == 0, err
                res = json.loads(out)
                assert res["status"] == "ok"
                assert res["email"] == "multi@example.com"
                assert len(res["accounts"]) == 2
                assert res["attached"] == []

                # Verify saved lobby shows up in `accounts list`
                code, out, err = _invoke_cli(["accounts", "list", "--data-dir", str(data_dir), "--json"])
                assert code == 0
                listed = json.loads(out)
                assert any(
                    l["email"] == "multi@example.com" and l["has_lobby_token"]
                    for l in listed["lobbies"]
                )

                # 2. Token + --attach-all -> attaches BOTH accounts
                code, out, err = _invoke_cli(
                    [
                        "accounts",
                        "add",
                        "--token=tok123",
                        "--attach-all",
                        "--data-dir",
                        str(data_dir),
                        "--json",
                    ]
                )
                assert code == 0, err
                res_all = json.loads(out)
                assert res_all["status"] == "ok"
                assert {a["username"] for a in res_all["attached"]} == {"HeroOne", "HeroTwo"}

                # 3. `accounts attach` reuses active session cleanly
                code, out, err = _invoke_cli(
                    [
                        "accounts",
                        "attach",
                        "--email=multi@example.com",
                        "--world=s1-en",
                        "--player=HeroOne",
                        "--data-dir",
                        str(data_dir),
                        "--json",
                    ]
                )
                assert code == 0, err
                att = json.loads(out)
                assert att["status"] == "ok"
                assert att["username"] == "HeroOne"

                # Start one task on HeroOne and one task on HeroTwo
                c1, o1, _ = _invoke_cli(
                    ["--world=s1-en", "--player=HeroOne", "--task=_test_cli_hold", "--data-dir", str(data_dir)]
                )
                c2, o2, _ = _invoke_cli(
                    ["--world=s2-de", "--player=HeroTwo", "--task=_test_cli_hold", "--data-dir", str(data_dir)]
                )
                assert c1 == 0 and c2 == 0
                tid1 = json.loads(o1)["task_id"]
                tid2 = json.loads(o2)["task_id"]

                # 4. Detach HeroOne with --stop-tasks -> stops ONLY HeroOne's task, HeroTwo untouched!
                code, out, err = _invoke_cli(
                    [
                        "accounts",
                        "detach",
                        "--world=s1-en",
                        "--player=HeroOne",
                        "--stop-tasks",
                        "--data-dir",
                        str(data_dir),
                        "--json",
                    ]
                )
                assert code == 0, err
                det = json.loads(out)
                assert det["status"] == "ok"
                assert det["detached"] is True
                assert det["stopped_tasks"] == [tid1]

                # Verify HeroTwo session and task are still running
                code, out, err = _invoke_cli(["tasks", "list", "--data-dir", str(data_dir), "--json"])
                assert code == 0
                running = json.loads(out)["tasks"]
                assert [t["task_id"] for t in running] == [tid2]

                # Detaching nonexistent session returns exit code 1
                code, out, err = _invoke_cli(
                    [
                        "accounts",
                        "detach",
                        "--world=s1-en",
                        "--player=HeroOne",
                        "--data-dir",
                        str(data_dir),
                        "--json",
                    ]
                )
                assert code == 1
                assert json.loads(out)["status"] == "error"
    finally:
        _TASK_REGISTRY.pop("_test_cli_hold", None)


# ---------------------------------------------------------------------------
# Tasks subcommands: list, stop, info, logs (--tail & --follow)
# ---------------------------------------------------------------------------

def test_tasks_list_info_stop_multi_account(tmp_path, monkeypatch):
    @task("_test_cli_sleep")
    async def sleep_task(session, label="x"):
        session.setStatus(f"working-{label}")
        await wait(60)

    @task("_test_cli_quick")
    async def quick_task(session):
        session.setStatus("all-done")

    try:
        with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
            _attach_fake_account(server, loop, email="a@example.com", world="s1-en", player="Alice", word="Alpha")
            _attach_fake_account(server, loop, email="b@example.com", world="s2-de", player="Bob", word="Beta")

            # Launch tasks on both accounts via flag CLI
            c1, o1, _ = _invoke_cli(
                [
                    "--email=a@example.com",
                    "--world=s1-en",
                    "--player=Alice",
                    "--task=_test_cli_sleep",
                    '--config={"label": "A1"}',
                    "--data-dir",
                    str(data_dir),
                ]
            )
            c2, o2, _ = _invoke_cli(
                [
                    "--email=b@example.com",
                    "--world=s2-de",
                    "--player=Bob",
                    "--task=_test_cli_sleep",
                    '--config={"label": "B1"}',
                    "--data-dir",
                    str(data_dir),
                ]
            )
            c3, o3, _ = _invoke_cli(
                [
                    "--email=a@example.com",
                    "--world=s1-en",
                    "--player=Alice",
                    "--task=_test_cli_quick",
                    "--data-dir",
                    str(data_dir),
                ]
            )
            assert c1 == 0 and c2 == 0 and c3 == 0
            r1, r2, r3 = json.loads(o1), json.loads(o2), json.loads(o3)

            # Verify Task-start JSON frozen fields
            assert r1["status"] == "ok"
            assert r1["task_id"] == r1["pid"]
            assert r1["executor_pid"] == os.getpid()
            assert r1["host_pid"] == os.getpid()
            assert r1["task"] == "_test_cli_sleep"
            assert r1["email"] == "a@example.com"
            assert r1["world"] == "s1-en"
            assert r1["username"] == "Alice"
            assert r1["account_key"] == ["a@example.com", "Alice", "1", "en"]

            # Give quick_task a moment to finish
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                _, chk_out, _ = _invoke_cli(["tasks", "info", str(r3["task_id"]), "--data-dir", str(data_dir), "--json"])
                if json.loads(chk_out)["task"]["state"] == "finished":
                    break
                time.sleep(0.05)

            # `tasks list` lists across ALL accounts (running only by default)
            code, out, err = _invoke_cli(["tasks", "list", "--data-dir", str(data_dir), "--json"])
            assert code == 0, err
            running_ids = [t["task_id"] for t in json.loads(out)["tasks"]]
            assert running_ids == [r1["task_id"], r2["task_id"]]

            # `tasks list --all` includes finished task
            code, out, err = _invoke_cli(["tasks", "list", "--all", "--data-dir", str(data_dir), "--json"])
            assert code == 0
            all_ids = [t["task_id"] for t in json.loads(out)["tasks"]]
            assert all_ids == [r1["task_id"], r2["task_id"], r3["task_id"]]

            # `tasks list` filtered by --player / --world / --email
            code, out, err = _invoke_cli(["tasks", "list", "--player=Bob", "--data-dir", str(data_dir), "--json"])
            assert code == 0
            assert [t["task_id"] for t in json.loads(out)["tasks"]] == [r2["task_id"]]

            # Human table output
            code, out, err = _invoke_cli(["tasks", "list", "--data-dir", str(data_dir)])
            assert code == 0
            assert "Alice" in out and "Bob" in out and "_test_cli_sleep" in out

            # `tasks info <task_id>` (human & JSON)
            code, out, err = _invoke_cli(["tasks", "info", str(r1["task_id"]), "--data-dir", str(data_dir)])
            assert code == 0
            assert "_test_cli_sleep" in out
            assert "Alice" in out

            # `tasks info` nonexistent returns 1
            code, out, err = _invoke_cli(["tasks", "info", "999999", "--data-dir", str(data_dir), "--json"])
            assert code == 1
            assert json.loads(out)["status"] == "error"

            # `tasks stop --all --player=Alice` stops ONLY Alice's task
            code, out, err = _invoke_cli(
                ["tasks", "stop", "--all", "--player=Alice", "--data-dir", str(data_dir), "--json"]
            )
            assert code == 0, err
            assert json.loads(out)["stopped"] == [r1["task_id"]]

            # Bob's task is still running
            code, out, err = _invoke_cli(["tasks", "list", "--data-dir", str(data_dir), "--json"])
            assert [t["task_id"] for t in json.loads(out)["tasks"]] == [r2["task_id"]]

            # `tasks stop <task_id>` stops Bob's task
            code, out, err = _invoke_cli(["tasks", "stop", str(r2["task_id"]), "--data-dir", str(data_dir), "--json"])
            assert code == 0
            assert json.loads(out)["stopped"] == [r2["task_id"]]

            # Stopping nonexistent task returns exit code 1
            code, out, err = _invoke_cli(["tasks", "stop", "999999", "--data-dir", str(data_dir), "--json"])
            assert code == 1

            # Validation errors: missing target / both target and --all
            code, _, _ = _invoke_cli(["tasks", "stop", "--data-dir", str(data_dir), "--json"])
            assert code == 1
            code, _, _ = _invoke_cli(["tasks", "stop", "1", "--all", "--data-dir", str(data_dir), "--json"])
            assert code == 1
    finally:
        _TASK_REGISTRY.pop("_test_cli_sleep", None)
        _TASK_REGISTRY.pop("_test_cli_quick", None)


def test_tasks_logs_tail_and_follow(tmp_path, monkeypatch):
    with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
        log = getLogger("test.cli.logs")
        log.warning("cli-log-entry-1")
        log.warning("cli-log-entry-2")
        log.warning("cli-log-entry-3")

        # --tail 2 returns last 2 records
        code, out, err = _invoke_cli(["tasks", "logs", "--tail", "2", "--data-dir", str(data_dir), "--json"])
        assert code == 0, err
        recs = json.loads(out)["records"]
        assert len(recs) == 2
        assert [r["raw_message"] for r in recs] == ["cli-log-entry-2", "cli-log-entry-3"]

        # Human output
        code, out, err = _invoke_cli(["tasks", "logs", "--tail", "1", "--data-dir", str(data_dir)])
        assert code == 0
        assert "cli-log-entry-3" in out

        # --follow streams live records and exits cleanly on executor_stopping
        def _emit_and_stop():
            time.sleep(0.2)
            log.warning("cli-live-follow-msg")
            time.sleep(0.15)
            loop.call_soon_threadsafe(server.request_shutdown)

        bg = threading.Thread(target=_emit_and_stop, daemon=True)
        bg.start()
        code, out, err = _invoke_cli(["tasks", "logs", "--tail", "1", "--follow", "--data-dir", str(data_dir)])
        bg.join(timeout=3.0)
        assert code == 0, err
        assert "cli-log-entry-3" in out
        assert "cli-live-follow-msg" in out
        # Initial tail record must not be duplicated
        assert out.count("cli-log-entry-3") == 1


# ---------------------------------------------------------------------------
# Existing flag-mode CLI: --cities, --batch, error JSON
# ---------------------------------------------------------------------------

def test_legacy_flags_cities_and_batch(tmp_path, monkeypatch):
    @task("_test_cli_batch_t")
    async def batch_t(session, minutes):
        await wait(60)

    try:
        with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
            _attach_fake_account(server, loop, email="a@example.com", world="s1-en", player="Alice", word="Alpha")
            _attach_fake_account(server, loop, email="b@example.com", world="s2-de", player="Bob", word="Beta")

            # --cities exact JSON format
            with patch(
                "ikabot.helpers.pedirInfo.getIdsOfCities",
                new_callable=AsyncMock,
                return_value=(
                    ["111", "222"],
                    {
                        "111": {"name": "Athens", "coords": "[50:60] ", "tradegood": "1"},
                        "222": {"name": "Nu00e9stor", "coords": "[51:62] ", "tradegood": "4"},
                    },
                ),
            ):
                code, out, err = _invoke_cli(
                    ["--world=s1-en", "--player=Alice", "--cities", "--data-dir", str(data_dir)]
                )
            assert code == 0, err
            cities_data = json.loads(out)
            assert cities_data["status"] == "ok"
            assert cities_data["username"] == "Alice"
            assert cities_data["world"] == "s1-en"
            assert cities_data["cities"] == [
                {"id": "111", "name": "Athens", "coords": "50:60", "tradegood": "wine"},
                {"id": "222", "name": "Néstor", "coords": "51:62", "tradegood": "sulfur"},
            ]

            # --batch with one valid task and one invalid task (missing required param)
            batch_json = json.dumps(
                [
                    {"task": "_test_cli_batch_t", "world": "s1-en", "player": "Alice", "config": {"minutes": 15}},
                    {"task": "_test_cli_batch_t", "world": "s2-de", "player": "Bob", "config": {}},
                ]
            )
            code, out, err = _invoke_cli(["--batch", batch_json, "--data-dir", str(data_dir)])
            assert code == 1  # partial failure -> exit code 1
            results = json.loads(out)
            assert len(results) == 2
            assert results[0]["status"] == "ok"
            assert results[0]["task_id"] == results[0]["pid"]
            assert results[0]["executor_pid"] == os.getpid()
            assert results[0]["username"] == "Alice"
            assert results[1]["status"] == "error"
            assert results[1]["task"] == "_test_cli_batch_t"
    finally:
        _TASK_REGISTRY.pop("_test_cli_batch_t", None)


def test_accounts_add_targeted_filter_and_detach_disambiguation(tmp_path, monkeypatch):
    async def fake_validate(token, **_kwargs):
        return (
            {"id": 55},  # omit email to exercise --email fallback
            [
                {
                    "id": 2001,
                    "name": "SameName",
                    "blocked": False,
                    "accountGroup": "en_1",
                    "server": {"language": "en", "number": 1},
                },
                {
                    "id": 2002,
                    "name": "OtherHero",
                    "blocked": False,
                    "accountGroup": "en_1",
                    "server": {"language": "en", "number": 1},
                },
            ],
            [{"accountGroup": "en_1", "name": "Alpha", "language": "en"}],
        )

    async def fake_from_saved(mail=None, world=None, server=None, player=None, account_id=None):
        sess = MagicMock()
        sess.logged = True
        sess.mail = mail or "fallback@example.com"
        sess.username = player or "OtherHero"
        sess.mundo = "1"
        sess.servidor = "en"
        sess.login_servidor = "en"
        sess.word = "Alpha"
        sess.host = "s1-en.ikariam.gameforge.com"
        sess.account = {"id": account_id or 2002, "name": sess.username}
        sess.getSessionData.return_value = {}
        sess.aclose = AsyncMock()
        sess.s = MagicMock()
        return sess

    with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
        with (
            patch("ikabot.executor.sessions.validate_lobby_token", side_effect=fake_validate),
            patch("ikabot.executor.sessions.Session.from_saved", side_effect=fake_from_saved),
        ):
            # Ambiguous filter (--world=s1-en matches 2 players without --attach-all) -> error
            code, out, _ = _invoke_cli(
                [
                    "accounts",
                    "add",
                    "--token=tok",
                    "--email=fallback@example.com",
                    "--world=s1-en",
                    "--data-dir",
                    str(data_dir),
                    "--json",
                ]
            )
            assert code == 1
            assert "Multiple accounts" in json.loads(out)["error"]

            # Unmatched filter -> error listing available accounts
            code, out, _ = _invoke_cli(
                [
                    "accounts",
                    "add",
                    "--token=tok",
                    "--email=fallback@example.com",
                    "--world=s99-fr",
                    "--data-dir",
                    str(data_dir),
                    "--json",
                ]
            )
            assert code == 1
            assert "OtherHero" in json.loads(out)["error"]

            # Targeted single attach with --world + --player + --email fallback
            code, out, err = _invoke_cli(
                [
                    "accounts",
                    "add",
                    "--token=tok",
                    "--email=fallback@example.com",
                    "--world=s1-en",
                    "--player=OtherHero",
                    "--data-dir",
                    str(data_dir),
                    "--json",
                ]
            )
            assert code == 0, err
            res = json.loads(out)
            assert res["email"] == "fallback@example.com"
            assert [a["username"] for a in res["attached"]] == ["OtherHero"]

        # Attach two sessions with same world+player under different emails
        _attach_fake_account(server, loop, email="one@example.com", world="s5-en", player="Twin", word="Eps")
        _attach_fake_account(server, loop, email="two@example.com", world="s5-en", player="Twin", word="Eps")

        # Detach without --email is ambiguous -> exit 1
        code, out, _ = _invoke_cli(
            ["accounts", "detach", "--world=s5-en", "--player=Twin", "--data-dir", str(data_dir), "--json"]
        )
        assert code == 1
        assert "Multiple active sessions" in json.loads(out)["error"]

        # Disambiguate with --email (and without --stop-tasks)
        code, out, err = _invoke_cli(
            [
                "accounts",
                "detach",
                "--world=s5-en",
                "--player=Twin",
                "--email=one@example.com",
                "--data-dir",
                str(data_dir),
                "--json",
            ]
        )
        assert code == 0, err
        det = json.loads(out)
        assert det["detached"] is True
        assert det["account_key"][0] == "one@example.com"
        assert det["stopped_tasks"] == []


def test_tasks_stop_all_unfiltered_and_already_finished_and_logs_follow_json(tmp_path, monkeypatch):
    @task("_test_cli_hold2")
    async def hold2(session):
        await wait(60)

    @task("_test_cli_instant")
    async def instant(session):
        return None

    try:
        with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
            _attach_fake_account(server, loop, email="a@example.com", world="s1-en", player="Alice", word="Alpha")
            _attach_fake_account(server, loop, email="b@example.com", world="s2-de", player="Bob", word="Beta")

            _, o1, _ = _invoke_cli(["--player=Alice", "--task=_test_cli_hold2", "--data-dir", str(data_dir)])
            _, o2, _ = _invoke_cli(["--player=Bob", "--task=_test_cli_hold2", "--data-dir", str(data_dir)])
            _, o3, _ = _invoke_cli(["--player=Alice", "--task=_test_cli_instant", "--data-dir", str(data_dir)])
            t1, t2, t3 = json.loads(o1)["task_id"], json.loads(o2)["task_id"], json.loads(o3)["task_id"]

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                _, chk, _ = _invoke_cli(["tasks", "info", str(t3), "--data-dir", str(data_dir), "--json"])
                if json.loads(chk)["task"]["state"] == "finished":
                    break
                time.sleep(0.05)

            # Stopping already-finished task succeeds cleanly with stopped=[]
            code, out, err = _invoke_cli(["tasks", "stop", str(t3), "--data-dir", str(data_dir), "--json"])
            assert code == 0, err
            assert json.loads(out)["stopped"] == []

            # `tasks stop --all` (no filter) stops tasks across ALL accounts
            code, out, err = _invoke_cli(["tasks", "stop", "--all", "--data-dir", str(data_dir), "--json"])
            assert code == 0, err
            assert sorted(json.loads(out)["stopped"]) == sorted([t1, t2])

            # `tasks logs --follow --json` outputs NDJSON lines
            log = getLogger("test.cli.follow.json")

            def _emit_and_stop():
                time.sleep(0.2)
                log.warning("ndjson-live-entry")
                time.sleep(0.15)
                loop.call_soon_threadsafe(server.request_shutdown)

            bg = threading.Thread(target=_emit_and_stop, daemon=True)
            bg.start()
            code, out, err = _invoke_cli(
                ["tasks", "logs", "--tail", "0", "--follow", "--json", "--data-dir", str(data_dir)]
            )
            bg.join(timeout=3.0)
            assert code == 0, err
            lines = [json.loads(line) for line in out.splitlines() if line.strip()]
            assert any(rec.get("raw_message") == "ndjson-live-entry" for rec in lines)
    finally:
        _TASK_REGISTRY.pop("_test_cli_hold2", None)
        _TASK_REGISTRY.pop("_test_cli_instant", None)


def test_executor_stop_force_and_autostart_on_demand(tmp_path, monkeypatch):
    # Verify --force forwarding and timeout error path
    fake_info = {"pid": os.getpid(), "host": "127.0.0.1", "port": 12345, "authkey": "k"}
    with (
        patch("ikabot.cli.read_executor_info", return_value=fake_info),
        patch("ikabot.cli.is_executor_running", return_value=fake_info),
        patch("ikabot.cli.stop_executor", return_value=True) as mock_stop,
    ):
        code, out, err = _invoke_cli(["executor", "stop", "--force", "--data-dir", str(tmp_path), "--json"])
        assert code == 0, err
        mock_stop.assert_called_once_with(data_dir=str(tmp_path), force=True, timeout=5.0)

    with (
        patch("ikabot.cli.read_executor_info", return_value=fake_info),
        patch("ikabot.cli.is_executor_running", return_value=fake_info),
        patch("ikabot.cli.stop_executor", return_value=False),
    ):
        code, out, err = _invoke_cli(["executor", "stop", "--data-dir", str(tmp_path), "--json"])
        assert code == 1
        assert "--force" in json.loads(out)["error"]

    # Real auto-start on demand when running a client command (`tasks list`) with no Executor running
    monkeypatch.chdir(tmp_path)
    try:
        assert is_executor_running(data_dir=tmp_path) is None
        code, out, err = _invoke_cli(["tasks", "list", "--data-dir", str(tmp_path), "--json"])
        assert code == 0, err
        assert json.loads(out) == {"status": "ok", "tasks": []}
        assert is_executor_running(data_dir=tmp_path) is not None
    finally:
        stop_executor(data_dir=tmp_path, force=True, timeout=3.0)


def test_leading_common_flags_and_internal_legacy_child(tmp_path):
    # Leading --data-dir and --json before subcommands MUST pass is_cli_invocation & dispatch cleanly
    assert is_cli_invocation(["ikabot", "--data-dir", str(tmp_path), "executor", "status"])
    assert is_cli_invocation(["ikabot", f"--data-dir={tmp_path}", "executor", "status"])
    assert is_cli_invocation(["ikabot", "--json", "executor", "status"])
    assert is_cli_invocation(["ikabot", "--data-dir", str(tmp_path), "--json", "tasks", "list"])
    assert is_cli_invocation(["ikabot", "--json", f"--data-dir={tmp_path}", "accounts", "list"])

    code, out, err = _invoke_cli(["--data-dir", str(tmp_path), "--json", "executor", "status"])
    assert code == 0, err
    assert json.loads(out) == {"status": "ok", "running": False}

    code, out, err = _invoke_cli([f"--data-dir={tmp_path}", "executor", "status", "--json"])
    assert code == 0, err
    assert json.loads(out) == {"status": "ok", "running": False}

    # Internal _legacy-child subcommand for frozen PyInstaller binaries
    assert is_cli_invocation(["ikabot", "_legacy-child", "--bootstrap-port", "12345"])
    assert not is_cli_invocation(["ikabot", "email@example.com", "_legacy-child"])

    with patch("ikabot.executor.legacy_adapter._main_bootstrap", return_value=0) as mock_boot:
        code = run_cli(["_legacy-child", "--bootstrap-port", "43210"])
    assert code == 0
    mock_boot.assert_called_once_with(43210)


def test_tasks_logs_filters_email_player_task_id_and_friendly_world(tmp_path, monkeypatch):
    @task("_test_cli_log_filter")
    async def log_filter_task(session, marker):
        getLogger("test.cli.filter").warning(f"log-{marker}")
        await wait(60)

    try:
        with _running_executor(tmp_path, monkeypatch) as (server, data_dir, loop):
            _attach_fake_account(server, loop, email="a@example.com", world="s1-en", player="Alice", word="Alpha")
            _attach_fake_account(server, loop, email="b@example.com", world="s2-de", player="Bob", word="Beta")

            c1, o1, _ = _invoke_cli(
                [
                    "--email=a@example.com",
                    "--world=s1-en",
                    "--player=Alice",
                    "--task=_test_cli_log_filter",
                    '--config={"marker": "alice-1"}',
                    "--data-dir",
                    str(data_dir),
                ]
            )
            c2, o2, _ = _invoke_cli(
                [
                    "--email=b@example.com",
                    "--world=s2-de",
                    "--player=Bob",
                    "--task=_test_cli_log_filter",
                    '--config={"marker": "bob-2"}',
                    "--data-dir",
                    str(data_dir),
                ]
            )
            assert c1 == 0 and c2 == 0
            tid_a = json.loads(o1)["task_id"]
            tid_b = json.loads(o2)["task_id"]
            time.sleep(0.15)

            # 1. Filter logs by --player
            code, out, err = _invoke_cli(
                ["tasks", "logs", "--player=Alice", "--tail", "10", "--data-dir", str(data_dir), "--json"]
            )
            assert code == 0, err
            recs_a = json.loads(out)["records"]
            assert any(r["raw_message"] == "log-alice-1" for r in recs_a)
            assert not any(r["raw_message"] == "log-bob-2" for r in recs_a)

            # 2. Filter logs by --email
            code, out, err = _invoke_cli(
                ["tasks", "logs", "--email=b@example.com", "--tail", "10", "--data-dir", str(data_dir), "--json"]
            )
            assert code == 0, err
            recs_b = json.loads(out)["records"]
            assert any(r["raw_message"] == "log-bob-2" for r in recs_b)
            assert not any(r["raw_message"] == "log-alice-1" for r in recs_b)

            # 3. Filter logs by --task-id
            code, out, err = _invoke_cli(
                ["tasks", "logs", f"--task-id={tid_a}", "--tail", "10", "--data-dir", str(data_dir), "--json"]
            )
            assert code == 0, err
            recs_tid = json.loads(out)["records"]
            assert recs_tid and all(r["task_id"] == tid_a for r in recs_tid)
            assert any(r["raw_message"] == "log-alice-1" for r in recs_tid)

            # 4. Friendly world name filtering in `tasks list` and `tasks stop --all --world=Alpha`
            code, out, err = _invoke_cli(
                ["tasks", "list", "--world=Alpha", "--data-dir", str(data_dir), "--json"]
            )
            assert code == 0, err
            assert [t["task_id"] for t in json.loads(out)["tasks"]] == [tid_a]

            code, out, err = _invoke_cli(
                ["tasks", "stop", "--all", "--world=Alpha", "--data-dir", str(data_dir), "--json"]
            )
            assert code == 0, err
            assert json.loads(out)["stopped"] == [tid_a]

            # Bob's task on Beta is still running
            code, out, err = _invoke_cli(
                ["tasks", "list", "--world=Beta", "--data-dir", str(data_dir), "--json"]
            )
            assert code == 0, err
            assert [t["task_id"] for t in json.loads(out)["tasks"]] == [tid_b]

            # 5. Live --follow with --player filter only emits matching player records
            from ikabot.executor.context import current_account_key, current_player

            def _emit_filtered_and_stop():
                time.sleep(0.2)
                t_p = current_player.set("Bob")
                t_ak = current_account_key.set(("b@example.com", "Bob", "2", "de"))
                try:
                    getLogger("test.cli.follow.filt").warning("follow-bob-skip")
                finally:
                    current_account_key.reset(t_ak)
                    current_player.reset(t_p)

                t_p = current_player.set("Alice")
                t_ak = current_account_key.set(("a@example.com", "Alice", "1", "en"))
                try:
                    getLogger("test.cli.follow.filt").warning("follow-alice-keep")
                finally:
                    current_account_key.reset(t_ak)
                    current_player.reset(t_p)

                time.sleep(0.15)
                loop.call_soon_threadsafe(server.request_shutdown)

            bg = threading.Thread(target=_emit_filtered_and_stop, daemon=True)
            bg.start()
            code, out, err = _invoke_cli(
                [
                    "tasks",
                    "logs",
                    "--tail",
                    "0",
                    "--follow",
                    "--player=Alice",
                    "--json",
                    "--data-dir",
                    str(data_dir),
                ]
            )
            bg.join(timeout=3.0)
            assert code == 0, err
            live_recs = [json.loads(line) for line in out.splitlines() if line.strip()]
            assert any(r["raw_message"] == "follow-alice-keep" for r in live_recs)
            assert not any(r["raw_message"] == "follow-bob-skip" for r in live_recs)
    finally:
        _TASK_REGISTRY.pop("_test_cli_log_filter", None)


def test_executor_stop_force_recycled_unrelated_pid_reports_cleaned_stale(tmp_path, monkeypatch):
    """When stop_executor(force=True) refuses to kill a recycled unrelated PID and
    removes stale executor.json, CLI must exit 0 reporting stale cleanup rather than
    telling the user to 'Retry with --force.'"""
    from unittest.mock import MagicMock
    from ikabot.executor.protocol import PROTOCOL_VERSION, read_executor_info, write_executor_info

    data_dir = tmp_path / "stale_recycled"
    data_dir.mkdir()
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 88881,
            "host": "127.0.0.1",
            "port": 59993,
            "authkey": "c" * 64,
            "started_at": 1000.0,
        },
        data_dir=data_dir,
    )
    unrelated_proc = MagicMock()
    unrelated_proc.status.return_value = "running"
    unrelated_proc.is_running.return_value = True
    unrelated_proc.cmdline.return_value = ["/usr/bin/firefox", "--profile", "default"]
    unrelated_proc.create_time.return_value = 2000.0

    with (
        patch("ikabot.executor.protocol.psutil.Process", return_value=unrelated_proc),
        patch("ikabot.executor.daemon.psutil.Process", return_value=unrelated_proc),
        patch("ikabot.executor.daemon._send_oneshot", return_value=None),
    ):
        code, out, err = _invoke_cli(
            ["executor", "stop", "--force", "--timeout", "0.1", "--data-dir", str(data_dir), "--json"]
        )

    assert code == 0, err
    payload = json.loads(out)
    assert payload["status"] == "ok"
    assert payload["running"] is False
    assert payload["stopped"] is False
    assert "stale executor.json" in payload["message"]
    assert read_executor_info(data_dir=data_dir) is None
    unrelated_proc.terminate.assert_not_called()
    unrelated_proc.kill.assert_not_called()

    # If executor.json is still present when --force is passed, omit 'Retry with --force.'
    write_executor_info(
        {
            "version": PROTOCOL_VERSION,
            "pid": 88882,
            "host": "127.0.0.1",
            "port": 59994,
            "authkey": "d" * 64,
            "started_at": 1000.0,
        },
        data_dir=data_dir,
    )
    with (
        patch("ikabot.cli.is_executor_running", return_value={"pid": 88882}),
        patch("ikabot.cli.is_pid_alive", return_value=True),
        patch("ikabot.cli.stop_executor", return_value=False),
    ):
        code, out, err = _invoke_cli(
            ["executor", "stop", "--force", "--timeout", "0.1", "--data-dir", str(data_dir), "--json"]
        )

    assert code == 1
    assert "Retry with --force" not in (out + err)

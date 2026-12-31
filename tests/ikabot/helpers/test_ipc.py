#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
import io
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.killTasks import killTasks
from ikabot.helpers.decorators import _TASK_REGISTRY, task
from ikabot.helpers.ipc import (
    _resolve_task,
    _validate_task_config,
    build_batch_entry,
    build_task_command,
    ensure_ipc_server,
    is_cli_invocation,
    parse_batch_arg,
    parse_cli_args,
    parse_config_arg,
    ping_ipc_server,
    run_cli_task,
    save_batch_file,
    save_task_config,
    stop_ipc_server,
)
from ikabot.web.session import parse_world_spec


class TestIPCCompat(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.ika_dir = os.path.join(self.tmp_dir.name, ".ikabot")
        os.makedirs(self.ika_dir, exist_ok=True)
        self.patcher = patch(
            "ikabot.helpers.ipc.get_ikabot_dir", return_value=self.ika_dir
        )
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmp_dir.cleanup()

    def test_is_cli_invocation_preserves_predetermined_input(self):
        self.assertFalse(is_cli_invocation(["ikabot"]))
        self.assertFalse(
            is_cli_invocation(["ikabot", "myemail@gmail.com", "1", "7", "1", "20", "0"])
        )
        self.assertFalse(
            is_cli_invocation(["ikabot", "myemail@gmail.com", "--secretpass", "1", "0"])
        )
        self.assertTrue(
            is_cli_invocation(
                [
                    "ikabot",
                    "--email=myemail@gmail.com",
                    "--world=s301",
                    "--task=alertAttacks",
                    '--config={"minutes": 20}',
                ]
            )
        )
        self.assertTrue(is_cli_invocation(["ikabot", "--task", "alertAttacks"]))
        self.assertTrue(is_cli_invocation(["ikabot", "executor", "status"]))
        self.assertTrue(is_cli_invocation(["ikabot", "accounts", "list"]))
        self.assertTrue(is_cli_invocation(["ikabot", "sessions", "list"]))
        self.assertTrue(is_cli_invocation(["ikabot", "tasks", "list"]))
        self.assertFalse(
            is_cli_invocation(["ikabot", "myemail@gmail.com", "tasks", "1", "0"])
        )

    def test_parse_world_spec(self):
        self.assertEqual(parse_world_spec("s301"), ("301", None, "s301"))
        self.assertEqual(parse_world_spec("301"), ("301", None, "301"))
        self.assertEqual(parse_world_spec("s301-en"), ("301", "en", "s301-en"))
        self.assertEqual(parse_world_spec("en-s301"), ("301", "en", "en-s301"))
        self.assertEqual(parse_world_spec("s301", "de"), ("301", "de", "s301"))
        self.assertEqual(parse_world_spec("Alpha"), (None, None, "Alpha"))

    def test_parse_config_arg_variants(self):
        self.assertEqual(parse_config_arg(None), {})
        self.assertEqual(parse_config_arg(""), {})
        self.assertEqual(parse_config_arg('{"minutes": 20}'), {"minutes": 20})
        self.assertEqual(parse_config_arg("{'minutes': 20}"), {"minutes": 20})
        # Windows PowerShell quote-stripping recovery
        raw_cmd = (
            'ikabot --email=a@b.com --world=s301 --task=alertAttacks '
            '"--config={"city_id": "12345", "minutes": 20}"'
        )
        self.assertEqual(
            parse_config_arg("{city_id: 12345, minutes: 20}", raw_cmdline=raw_cmd),
            {"city_id": "12345", "minutes": 20},
        )
        cfg_file = os.path.join(self.tmp_dir.name, "cfg.json")
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump({"minutes": 15}, f)
        self.assertEqual(parse_config_arg(f"@{cfg_file}"), {"minutes": 15})
        args, cfg = parse_cli_args(
            [
                "--email",
                "a@b.com",
                "--world",
                "s301",
                "--task",
                "alertAttacks",
                "--config",
                "{city_name: My",
                "Polis,",
                "minutes: 20}",
            ],
            raw_cmdline=(
                'ikabot --email a@b.com --world s301 --task alertAttacks '
                '--config "{"city_name": "My Polis", "minutes": 20}"'
            ),
        )
        self.assertEqual(args.task, "alertAttacks")
        self.assertEqual(cfg, {"city_name": "My Polis", "minutes": 20})

    def test_validate_task_config(self):
        @task("ipc_dummy_task")
        async def dummy(session, minutes, optional_flag=True):
            pass

        try:
            name, fn = _resolve_task("ipc_dummy_task")
            self.assertEqual(name, "ipc_dummy_task")
            self.assertEqual(
                _validate_task_config(name, fn, {"minutes": 10, "session": "ignored"}),
                {"minutes": 10},
            )
            with self.assertRaises(ValueError):
                _validate_task_config(name, fn, {})
            with self.assertRaises(ValueError):
                _validate_task_config(name, fn, {"minutes": 10, "bogus": 1})
        finally:
            _TASK_REGISTRY.pop("ipc_dummy_task", None)

    def _player_session(self):
        session = MagicMock()
        session.mail = ""
        session.username = "PlayerOne"
        session.mundo = "74"
        session.servidor = "es"
        session._executor_client = None
        session._task_manager = None
        return session

    @patch("ikabot.function.killTasks.updateProcessList")
    def test_kill_tasks_save_one_and_all(self, mock_update_plist):
        mock_update_plist.return_value = [
            {"pid": 1, "action": "alertAttacks", "date": 1700000000, "status": "running", "config": {"minutes": 20}},
            {"pid": 2, "action": "webServer", "date": 1700000000, "status": "running",
             "config": {"port": "43280", "local_network_ip": "10.0.0.2"}},
            {"pid": 3, "action": "oldTask", "date": 1700000000, "status": "running"},
        ]
        session = self._player_session()
        tasks_dir = os.path.join(self.ika_dir, "tasks")
        one_path = os.path.join(tasks_dir, "PlayerOne_s74-es_webServer.json")
        all_path = os.path.join(tasks_dir, "PlayerOne_s74-es_all.json")
        with patch("sys.stdout", io.StringIO()):
            # New flow:
            # Menu items: 1-3 tasks (open config/actions), 4 = (a) save all, 0 = exit
            # Pick 2 (webServer) -> action 2 (Save config) -> action 1 (Back) -> 4 (save all) -> "" (all the tasks) -> 0 (exit)
            asyncio.run(killTasks(session, threading.Event(), None, [2, 2, 1, 4, "", 0]))

        # a single task is saved as a plain --config file
        self.assertEqual(
            parse_config_arg("@" + one_path),
            {"port": "43280", "local_network_ip": "10.0.0.2"},
        )
        # all tasks are saved as a --batch file
        with open(all_path, encoding="utf-8") as f:
            saved_all = json.load(f)
        self.assertEqual([e["task"] for e in saved_all], ["alertAttacks", "webServer"])
        # the saved file is a valid --batch file
        requests = parse_batch_arg("@" + all_path)
        self.assertEqual(requests[0]["player"], "PlayerOne")
        self.assertEqual(requests[0]["world"], "s74-es")
        self.assertEqual(requests[0]["config"], {"minutes": 20})

    @patch("ikabot.function.killTasks._stop_running_task", new_callable=AsyncMock)
    @patch("ikabot.function.killTasks.updateProcessList")
    def test_kill_tasks_detail_immediate_kill_and_no_config_omits_save(self, mock_update_plist, mock_stop):
        tasks = [
            {"pid": 1, "action": "alertAttacks", "date": 1700000000, "status": "running", "config": {"minutes": 20}},
            {"pid": 2, "action": "legacyTask", "date": 1700000000, "status": "running"},
        ]
        mock_update_plist.side_effect = [list(tasks), [tasks[0]], [tasks[0]]]
        session = self._player_session()
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            # Pick 2 (legacyTask, no config -> actions: 1=Back, 2=Kill task), choose 2 (Kill task immediately), then 0 (Exit)
            asyncio.run(killTasks(session, threading.Event(), None, [2, 2, 0]))

        mock_stop.assert_awaited_once()
        self.assertEqual(mock_stop.await_args.args[1]["pid"], 2)
        out = buf.getvalue()
        self.assertNotIn("Stop:", out)
        self.assertNotIn("(c) View", out)
        self.assertIn("(a) Save task configs", out)
        self.assertIn("(1) Back", out)
        self.assertIn("(2) Kill task", out)
        self.assertNotIn("Save config", out)

    def test_build_batch_entry_and_save_helpers(self):
        session = self._player_session()
        session.mail = "a@b.com"
        proc = {"action": "alertAttacks", "config": {"minutes": 5}}
        entry = build_batch_entry(session, proc)
        self.assertEqual(entry["email"], "a@b.com")
        self.assertEqual(entry["task"], "alertAttacks")

        saved_path = save_task_config(session, proc)
        self.assertTrue(os.path.isfile(saved_path))
        cmd = build_task_command(session, proc, saved_path)
        self.assertIn('--email="a@b.com"', cmd)
        self.assertIn("--task=alertAttacks", cmd)
        self.assertIn(f'--config="@{saved_path}"', cmd)

        batch_path, count, skipped = save_batch_file(
            session, [proc, {"action": "noCfg"}], "custom"
        )
        self.assertEqual(count, 1)
        self.assertEqual(skipped, ["noCfg"])
        self.assertTrue(os.path.isfile(batch_path))

    def test_batch_of_several_accounts_relaunches_each_task_in_its_own(self):
        """The accounts have the same task: only the account of the entry tells them apart."""
        session = self._player_session()
        accounts = [["a@b.com", "PlayerOne", "74", "es"], ["c@d.com", "PlayerTwo", "301", "en"]]
        processes = [
            {"action": "alertAttacks", "account_key": ak, "config": {"minutes": minutes}}
            for ak, minutes in zip(accounts, (20, 30))
        ]
        path, count, _ = save_batch_file(session, processes, "all")
        self.assertEqual(count, 2)
        requests = parse_batch_arg("@" + path)
        self.assertEqual(
            [(r["email"], r["player"], r["world"], r["config"]) for r in requests],
            [
                ("a@b.com", "PlayerOne", "s74-es", {"minutes": 20}),
                ("c@d.com", "PlayerTwo", "s301-en", {"minutes": 30}),
            ],
        )
        # it does not overwrite the file of only one of them
        self.assertNotEqual(path, save_batch_file(session, processes[:1], "all")[0])

    def test_parse_batch_arg(self):
        batch = (
            '[{"task": "alertAttacks", "config": {"minutes": 20}},'
            ' {"task": "webServer", "world": "s74-es", "player": "PlayerTwo"}]'
        )
        requests = parse_batch_arg(batch)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["action"], "start_task")
        self.assertIsNone(requests[0]["player"])
        self.assertEqual(requests[1]["player"], "PlayerTwo")
        self.assertEqual(requests[1]["world"], "s74-es")
        self.assertEqual(requests[1]["config"], {})
        # flags given on the command line win over the file, the rest is kept
        overrides = {"email": None, "world": None, "server": None, "player": "PlayerOne"}
        requests = parse_batch_arg(batch, overrides=overrides)
        self.assertEqual([r["player"] for r in requests], ["PlayerOne", "PlayerOne"])
        self.assertEqual(requests[1]["world"], "s74-es")
        # a single entry object is accepted too
        self.assertEqual(len(parse_batch_arg('{"task": "alertAttacks"}')), 1)
        for bad in ("[]", '[{"config": {}}]', '[{"task": "x", "bogus": 1}]',
                    '[{"task": "x", "config": [1]}]', "not json"):
            with self.assertRaises(ValueError):
                parse_batch_arg(bad)

    def test_parse_cli_args_task_or_batch(self):
        args, cfg = parse_cli_args(["--batch", "[]", "--player", "PlayerOne"])
        self.assertEqual(args.batch, "[]")
        self.assertEqual(args.player, "PlayerOne")
        self.assertEqual(cfg, {})
        with self.assertRaises(ValueError):
            parse_cli_args(["--world", "s74"])
        with self.assertRaises(ValueError):
            parse_cli_args(["--batch", "[]", "--task", "alertAttacks"])
        self.assertTrue(is_cli_invocation(["ikabot", "--batch=@tasks.json"]))

    def test_parse_cli_args_cities(self):
        args, cfg = parse_cli_args(["--world", "s301-en", "--player", "PlayerOne", "--cities"])
        self.assertTrue(args.cities)
        self.assertEqual(cfg, {})
        self.assertTrue(is_cli_invocation(["ikabot", "--world=s301-en", "--cities"]))
        with self.assertRaisesRegex(ValueError, "--cities cannot be combined"):
            parse_cli_args(["--cities", "--task", "alertAttacks"])
        with self.assertRaisesRegex(ValueError, "--task, --batch or --cities is required"):
            parse_cli_args(["--world", "s301"])

    def test_cli_returns_right_after_launching(self):
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = None
        fake_client.start_task.return_value = {
            "task_id": 7,
            "pid": 7,
            "executor_pid": 4321,
            "task": "alertAttacks",
            "email": "a@b.com",
            "world": "s301-en",
            "username": "PlayerOne",
            "account_key": ["a@b.com", "PlayerOne", "301", "en"],
        }
        with patch("ikabot.cli.ExecutorClient", return_value=fake_client):
            with patch("os._exit") as mock_os_exit:
                with patch("sys.stdout", io.StringIO()) as out:
                    with self.assertRaises(SystemExit) as cm:
                        run_cli_task(["--task", "alertAttacks", "--config", '{"minutes": 20}'])
        # Normal sys.exit(0), never os._exit
        self.assertEqual(cm.exception.code, 0)
        mock_os_exit.assert_not_called()
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["task_id"], 7)
        self.assertEqual(payload["pid"], 7)
        self.assertEqual(payload["executor_pid"], 4321)

    def test_ensure_ping_and_stop_ipc_server_compat(self):
        with patch("ikabot.helpers.ipc.ensure_executor_running", return_value={"pid": 999}) as mock_ensure:
            info = ensure_ipc_server(data_dir=self.ika_dir)
        self.assertEqual(info, {"pid": 999})
        mock_ensure.assert_called_once_with(data_dir=self.ika_dir)

        with patch("ikabot.helpers.ipc.is_executor_running", return_value={"pid": 999}):
            self.assertTrue(ping_ipc_server(data_dir=self.ika_dir))
        with patch("ikabot.helpers.ipc.is_executor_running", return_value=None):
            self.assertFalse(ping_ipc_server(data_dir=self.ika_dir))

        self.assertIsNone(stop_ipc_server())

    def test_cli_answers_in_utf8(self):
        stdout = MagicMock()
        with patch("sys.stdout", stdout):
            with self.assertRaises(SystemExit):
                run_cli_task(["--world", "s301"])  # no --task: answers with an error
        stdout.reconfigure.assert_called_once_with(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()

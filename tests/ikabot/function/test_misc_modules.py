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
from ikabot.function import decaptchaConf as dec_mod
from ikabot.function import developer as dev_mod
from ikabot.function import getStatus as gs_mod
from ikabot.function import loadCustomModule as lcm_mod
from ikabot.function import logs as logs_mod
from ikabot.function import proxyConf as proxy_mod
from ikabot.function import shipMovements as sm_mod
from ikabot.function import testDiscordBot as td_mod
from ikabot.function import testTelegramBot as tt_mod
from ikabot.function import update as upd_mod
from ikabot.function import vacationMode as vm_mod


# ---------------------------------------------------------------------------
# getStatus.getCacheFile & TUI configurator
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

    assert len({p1, p2, p3, pt_a, pt_b}) == 5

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


def test_getStatus_tui_views_and_cancel():
    cached = {
        "own_ids": ["101"],
        "city_info": {
            "101": {
                "cityName": "Athens",
                "availableResources": [100, 200, 300, 400, 500],
                "storageCapacity": 1000,
                "freeCitizens": 50,
                "wineConsumptionPerHour": 0,
                "position": [
                    {"building": "townHall", "name": "Town Hall", "level": 10, "isBusy": False, "isMaxLevel": False, "canUpgrade": True, "position": 0}
                ],
            }
        },
        "city_headers": {
            "101": {
                "producedTradegood": "1",
                "currentResources": {"population": 120},
                "resourceProduction": "0.1",
                "tradegoodProduction": "0.05",
            }
        },
        "city_names": {"101": "Athens"},
        "city_tradegoods": {"101": "1"},
        "city_productions": {"101": (360, 180)},
        "city_buildings": {"101": [("Town Hall", 10, False, 0)]},
        "total_resources": [100, 200, 300, 400, 500],
        "total_production": [360, 180, 0, 0, 0],
        "total_wine_consumption": 0,
        "total_housing_space": 120,
        "total_citizens": 50,
        "available_ships": 5,
        "total_ships": 10,
        "total_gold": 5000,
        "total_gold_production": 100,
        "pirate_points": None,
        "saved_at": 1700000000.0,
    }
    sess = SimpleNamespace(mail="a@b.com", username="Hero", mundo="1", servidor="en")
    picks = iter(["summary", "buildings_table", "buildings_list", "city_detail", "101", None, None])
    viewed = []

    async def _fake_view(title, content, **_kw):
        viewed.append((title, content))

    with (
        patch.object(gs_mod, "loadCache", return_value=cached),
        patch.object(gs_mod, "tui_select", new_callable=AsyncMock, side_effect=lambda *a, **k: next(picks)),
        patch.object(gs_mod, "tui_view", side_effect=_fake_view),
    ):
        res = asyncio.run(gs_mod.getStatus(sess, None, None, []))

    assert res is None
    assert [t for t, _ in viewed] == [
        "Empire Status",
        "Building Levels (Table)",
        "Building Levels (List)",
        "City Details — Athens",
    ]
    assert "Ships 5/10" in viewed[0][1]
    assert "Town Hall" in viewed[1][1]
    assert "Athens" in viewed[3][1]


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
# logs.py — displays Executor log_level in TUI subtitle instead of local root logger
# ---------------------------------------------------------------------------

def test_logs_displays_executor_log_level_from_ping_and_get_logs():
    root_logger = logging.getLogger()
    prev_level = root_logger.level
    root_logger.setLevel(logging.ERROR)  # Local client is ERROR; Executor is DEBUG!
    try:
        async_client = MagicMock()
        async_client.ping = AsyncMock(return_value={"ok": True, "log_level": "DEBUG"})
        async_client.get_logs = AsyncMock(return_value={"records": [], "log_level": "DEBUG"})
        async_client.set_log_level = AsyncMock(return_value={"level": "INFO"})
        proxy_session = SimpleNamespace(_executor_client=async_client)

        picks = iter(["level", 1, None])
        seen_subtitles = []

        async def _fake_select(title, choices, **kw):
            seen_subtitles.append(kw.get("subtitle", ""))
            return next(picks)

        ev = MagicMock()
        with (
            patch.object(logs_mod, "tui_select", side_effect=_fake_select),
            patch.object(logs_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            asyncio.run(logs_mod.logs(proxy_session, ev, None, []))

        assert any("DEBUG" in s for s in seen_subtitles)
        assert not any("ERROR" in s for s in seen_subtitles)
        async_client.set_log_level.assert_awaited_once_with("INFO")
        mock_msg.assert_awaited_once()

        # Fallback to get_logs when ping lacks log_level
        sync_client = MagicMock()
        sync_client.ping = MagicMock(return_value={"ok": True})
        sync_client.get_logs = MagicMock(return_value={"records": [], "log_level": "INFO"})
        sync_client.set_log_level = MagicMock(return_value={"level": "WARNING"})
        sync_proxy = SimpleNamespace(_executor_client=sync_client)
        picks2 = iter(["level", 2, None])
        seen_subtitles2 = []

        async def _fake_select2(title, choices, **kw):
            seen_subtitles2.append(kw.get("subtitle", ""))
            return next(picks2)

        with (
            patch.object(logs_mod, "tui_select", side_effect=_fake_select2),
            patch.object(logs_mod, "tui_message", new_callable=AsyncMock),
        ):
            asyncio.run(logs_mod.logs(sync_proxy, ev, None, []))
        assert any("INFO" in s for s in seen_subtitles2)
    finally:
        root_logger.setLevel(prev_level)


# ---------------------------------------------------------------------------
# developer.py — uses tui_view instead of raw input() / enter()
# ---------------------------------------------------------------------------

def test_developer_uses_tui_view_instead_of_raw_input():
    session = SimpleNamespace(
        host="s1-en.ikariam.gameforge.com",
        urlBase="https://s1-en.ikariam.gameforge.com/index.php?",
        getSessionData=AsyncMock(return_value={"cookies": {"ikariam": "ck", "gf-token-production": "tok"}}),
    )
    with (
        patch.object(dev_mod, "getAddress", return_value="https://api.example"),
        patch.object(dev_mod, "tui_view", new_callable=AsyncMock) as mock_view,
        patch("builtins.input", side_effect=AssertionError("developer.py must not call raw input()")),
    ):
        res = asyncio.run(dev_mod.developer(session, None, None, []))
    assert res is None
    mock_view.assert_awaited_once()
    title, body = mock_view.await_args.args
    assert title == "Developer Data"
    assert "s1-en.ikariam.gameforge.com" in body
    assert "https://api.example" in body


# ---------------------------------------------------------------------------
# loadCustomModule.py — importlib.util, SyncProxySession async path, tui_message, CancelledError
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
    with patch.object(
        lcm_mod, "tui_select", new_callable=AsyncMock, return_value=("run", str(mod_file))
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
            patch.object(
                lcm_mod, "tui_select", new_callable=AsyncMock, return_value=("run", str(mod_file))
            ),
            patch.object(lcm_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            res = asyncio.run(lcm_mod.loadCustomModule(proxy_session, None, None, []))
    finally:
        _TASK_REGISTRY.pop("async_custom_sync_proxy", None)

    assert res is None
    sync_client.start_task.assert_called_once()
    assert sync_client.start_task.call_args.kwargs["config"] == {"val": 42}
    mock_msg.assert_awaited_once()
    assert "task_id=77" in mock_msg.await_args.args[1]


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
        patch.object(
            lcm_mod, "tui_select", new_callable=AsyncMock, return_value=("run", str(mod_file))
        ),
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


# ---------------------------------------------------------------------------
# Remaining Shard B5 TUI configurators (shipMovements, proxyConf, decaptchaConf,
# vacationMode, testTelegramBot, testDiscordBot, update)
# ---------------------------------------------------------------------------

def test_shipMovements_renders_via_tui_view_and_empty_message():
    sess = MagicMock()
    empty_resp = '[[0, {"time": 1000}], [0, [0, 0, {"viewScriptParams": {"militaryAndFleetMovements": []}}]]]'
    sess.post = AsyncMock(return_value=empty_resp)
    with (
        patch.object(sm_mod, "getAvailableShips", new_callable=AsyncMock, return_value=8),
        patch.object(sm_mod, "getTotalShips", new_callable=AsyncMock, return_value=10),
        patch.object(sm_mod, "getCurrentCityId", new_callable=AsyncMock, return_value="101"),
        patch.object(sm_mod, "tui_message", new_callable=AsyncMock) as mock_msg,
    ):
        assert asyncio.run(sm_mod.shipMovements(sess, None, None, [])) is None
    mock_msg.assert_awaited_once()
    assert "no movements" in mock_msg.await_args.args[1].lower()

    active_resp = (
        '[[0, {"time": 1000}], [0, [0, 0, {"viewScriptParams": {"militaryAndFleetMovements": ['
        '{"isHostile": true, "isOwnArmyOrFleet": false, "isSameAlliance": false, '
        '"origin": {"name": "Troy", "avatarName": "Rival"}, '
        '"target": {"name": "Athens", "avatarName": "Hero"}, '
        '"event": {"isFleetReturning": false, "missionText": "Pillage"}, '
        '"eventTime": 1600, "army": {"amount": 50}, "fleet": {"amount": 3, "ships": []}}'
        ']}}]]]'
    )
    sess.post = AsyncMock(return_value=active_resp)
    with (
        patch.object(sm_mod, "getAvailableShips", new_callable=AsyncMock, return_value=8),
        patch.object(sm_mod, "getTotalShips", new_callable=AsyncMock, return_value=10),
        patch.object(sm_mod, "getCurrentCityId", new_callable=AsyncMock, return_value="101"),
        patch.object(sm_mod, "tui_view", new_callable=AsyncMock) as mock_view,
    ):
        assert asyncio.run(sm_mod.shipMovements(sess, None, None, [])) is None
    mock_view.assert_awaited_once()
    assert "Troy" in mock_view.await_args.args[1]
    assert "Pillage" in mock_view.await_args.args[1]


def test_proxyConf_decaptchaConf_vacationMode_bots_and_update_tui_and_cancel():
    # proxyConf cancel & remove
    saved = {}
    sess = SimpleNamespace(
        urlBase="https://s1-en.ikariam.gameforge.com/",
        getSessionData=AsyncMock(return_value={"proxy": {"set": True, "conf": {"https": "http://1.2.3.4:8080"}}}),
        setSessionData=AsyncMock(side_effect=lambda d: saved.update(d)),
    )
    with patch.object(proxy_mod, "tui_select", new_callable=AsyncMock, return_value=None):
        assert asyncio.run(proxy_mod.proxyConf(sess, None, None, [])) is None
        assert saved == {}

    with (
        patch.object(proxy_mod, "tui_select", new_callable=AsyncMock, return_value="remove"),
        patch.object(proxy_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(proxy_mod.proxyConf(sess, None, None, [])) is None
        assert saved["proxy"]["set"] is False

    # decaptchaConf default & cancel
    dec_saved = {}
    dec_sess = SimpleNamespace(
        getSessionData=AsyncMock(return_value={"decaptcha": {"name": "custom", "endpoint": "http://x", "relevant_data": {}}}),
        setSessionData=AsyncMock(side_effect=lambda d: dec_saved.update(d)),
    )
    with patch.object(dec_mod, "tui_select", new_callable=AsyncMock, return_value=None):
        assert asyncio.run(dec_mod.decaptchaConf(dec_sess, None, None, [])) is None
        assert dec_saved == {}

    with (
        patch.object(dec_mod, "tui_select", new_callable=AsyncMock, return_value="default"),
        patch.object(dec_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(dec_mod.decaptchaConf(dec_sess, None, None, [])) is None
        assert dec_saved["decaptcha"]["name"] == "default"

    # vacationMode cancel vs confirm
    with (
        patch.object(vm_mod, "tui_confirm", new_callable=AsyncMock, return_value=None),
        patch.object(vm_mod, "activateVacationMode", new_callable=AsyncMock) as mock_act,
    ):
        assert asyncio.run(vm_mod.vacationMode(sess, None, None, [])) is None
        mock_act.assert_not_awaited()

    with (
        patch.object(vm_mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
        patch.object(vm_mod, "activateVacationMode", new_callable=AsyncMock, return_value=True),
        patch.object(vm_mod, "tui_message", new_callable=AsyncMock) as mock_vm_msg,
    ):
        assert asyncio.run(vm_mod.vacationMode(sess, None, None, [])) is None
        assert mock_vm_msg.await_args.kwargs["level"] == "success"

    # testTelegramBot & testDiscordBot & update
    with (
        patch.object(tt_mod, "tui_input", new_callable=AsyncMock, return_value=None),
        patch.object(tt_mod, "sendToBot", new_callable=AsyncMock) as mock_tg_send,
    ):
        assert asyncio.run(tt_mod.testTelegramBot(sess, None, None, [])) is None
        mock_tg_send.assert_not_awaited()

    with (
        patch.object(tt_mod, "tui_input", new_callable=AsyncMock, return_value="ping"),
        patch.object(tt_mod, "sendToBot", new_callable=AsyncMock) as mock_tg_send,
        patch.object(tt_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(tt_mod.testTelegramBot(sess, None, None, [])) is None
        mock_tg_send.assert_awaited_once_with(sess, "Test message: ping")

    disc_sess = SimpleNamespace(
        getSessionData=AsyncMock(return_value={"shared": {"discord": {"webhookUrl": "https://d/hook"}}})
    )
    with (
        patch.object(td_mod, "tui_input", new_callable=AsyncMock, return_value="hello"),
        patch.object(td_mod, "sendToBot", new_callable=AsyncMock) as mock_dc_send,
        patch.object(td_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(td_mod.testDiscordBot(disc_sess, None, None, [])) is None
        mock_dc_send.assert_awaited_once_with(disc_sess, "Test message: hello")

    with patch.object(upd_mod, "tui_message", new_callable=AsyncMock) as mock_upd:
        assert asyncio.run(upd_mod.update(sess, None, None, [])) is None
        assert "pip install --user --upgrade ikabot" in mock_upd.await_args.args[1]

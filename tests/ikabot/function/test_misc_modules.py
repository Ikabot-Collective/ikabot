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
    # proxyConf: single dynamic tui_form (cancel, set, remove) + sync show_proxy intact
    saved = {}
    sess = SimpleNamespace(
        urlBase="https://s1-en.ikariam.gameforge.com/",
        getSessionData=AsyncMock(return_value={"proxy": {"set": True, "conf": {"http": "http://1.2.3.4:8080", "https": "http://1.2.3.4:8080"}}}),
        setSessionData=AsyncMock(side_effect=lambda d: saved.update(d)),
    )
    captured_proxy = {}

    async def _cap_proxy_form(title, fields, **kwargs):
        captured_proxy["fields"] = list(fields)
        captured_proxy["kwargs"] = kwargs
        return None

    with patch.object(proxy_mod, "tui_form", new_callable=AsyncMock, side_effect=_cap_proxy_form):
        assert asyncio.run(proxy_mod.proxyConf(sess, None, None, [])) is None
        assert saved == {}
    p_by_key = {f.key: f for f in captured_proxy["fields"]}
    assert "http://1.2.3.4:8080" in captured_proxy["kwargs"]["info"]
    assert p_by_key["http_proxy"].indent == 2
    assert p_by_key["https_proxy"].indent == 2
    assert p_by_key["http_proxy"].visible_when({"action": "set"}) is True
    assert p_by_key["http_proxy"].visible_when({"action": "remove"}) is False
    assert p_by_key["https_proxy"].visible_when({"action": "set"}) is True
    assert p_by_key["https_proxy"].visible_when({"action": "remove"}) is False

    # proxyConf set action tests and saves both http & https
    with (
        patch.object(
            proxy_mod,
            "tui_form",
            new_callable=AsyncMock,
            return_value={"action": "set", "http_proxy": "http://5.6.7.8:8080", "https_proxy": "socks5://127.0.0.1:9050"},
        ),
        patch.object(proxy_mod, "test_proxy", new_callable=AsyncMock, return_value=True),
        patch.object(proxy_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(proxy_mod.proxyConf(sess, None, None, [])) is None
        assert saved["proxy"] == {
            "conf": {"http": "http://5.6.7.8:8080", "https": "socks5://127.0.0.1:9050"},
            "set": True,
        }

    # proxyConf remove action disables proxy
    with (
        patch.object(proxy_mod, "tui_form", new_callable=AsyncMock, return_value={"action": "remove", "http_proxy": "", "https_proxy": ""}),
        patch.object(proxy_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(proxy_mod.proxyConf(sess, None, None, [])) is None
        assert saved["proxy"]["set"] is False

    # sync show_proxy(session) stays intact
    prev_upd_msg = config.update_msg
    try:
        config.update_msg = ""
        sync_sess = SimpleNamespace(
            urlBase="https://s1-en.ikariam.gameforge.com/",
            getSessionData=lambda: {"proxy": {"set": True, "conf": {"https": "http://9.9.9.9:8080"}}},
            setSessionData=MagicMock(),
        )
        with patch.object(proxy_mod, "_test_proxy_sync", return_value=True):
            proxy_mod.show_proxy(sync_sess)
        assert "using proxy: http://9.9.9.9:8080" in config.update_msg
    finally:
        config.update_msg = prev_upd_msg

    # decaptchaConf: single dynamic tui_form (cancel, default, custom, 9kw redaction)
    dec_saved = {}
    dec_sess = SimpleNamespace(
        getSessionData=AsyncMock(return_value={"decaptcha": {"name": "custom", "endpoint": "http://x", "relevant_data": {}}}),
        setSessionData=AsyncMock(side_effect=lambda d: dec_saved.update(d)),
    )
    captured_dec = {}

    async def _cap_dec_form(title, fields, **kwargs):
        captured_dec["fields"] = list(fields)
        captured_dec["kwargs"] = kwargs
        return None

    with patch.object(dec_mod, "tui_form", new_callable=AsyncMock, side_effect=_cap_dec_form):
        assert asyncio.run(dec_mod.decaptchaConf(dec_sess, None, None, [])) is None
        assert dec_saved == {}
    d_by_key = {f.key: f for f in captured_dec["fields"]}
    assert "Current service: Custom" in captured_dec["kwargs"]["info"]
    assert callable(captured_dec["kwargs"]["info_fn"])
    assert "9kw" in captured_dec["kwargs"]["info_fn"]({"resolver": "9kw"})
    assert d_by_key["custom_url"].visible_when({"resolver": "custom"}) is True
    assert d_by_key["custom_url"].visible_when({"resolver": "default"}) is False
    assert d_by_key["send_plaintext"].visible_when({"resolver": "custom"}) is True
    assert d_by_key["send_plaintext"].visible_when({"resolver": "9kw"}) is False
    assert d_by_key["api_key"].visible_when({"resolver": "9kw"}) is True
    assert d_by_key["api_key"].visible_when({"resolver": "custom"}) is False

    with (
        patch.object(dec_mod, "tui_form", new_callable=AsyncMock, return_value={"resolver": "default"}),
        patch.object(dec_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(dec_mod.decaptchaConf(dec_sess, None, None, [])) is None
        assert dec_saved["decaptcha"]["name"] == "default"

    with (
        patch.object(
            dec_mod,
            "tui_form",
            new_callable=AsyncMock,
            return_value={
                "resolver": "custom",
                "custom_url": "https://solver.example/api",
                "send_plaintext": True,
                "test_custom": False,
            },
        ),
        patch.object(dec_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(dec_mod.decaptchaConf(dec_sess, None, None, [])) is None
        assert dec_saved["decaptcha"]["endpoint"] == "https://solver.example/api"
        assert dec_saved["decaptcha"]["relevant_data"]["send_plaintext"] is True

    # Verify 9kw API-key redaction in error messages
    failing_client = MagicMock()
    failing_client.get = AsyncMock(side_effect=RuntimeError("Connect error for apikey=SECRET9KWKEY"))
    failing_cm = AsyncMock()
    failing_cm.__aenter__.return_value = failing_client
    with (
        patch.object(dec_mod, "tui_form", new_callable=AsyncMock, return_value={"resolver": "9kw", "api_key": "SECRET9KWKEY"}),
        patch.object(dec_mod.httpx, "AsyncClient", return_value=failing_cm),
        patch.object(dec_mod, "tui_message", new_callable=AsyncMock) as mock_dec_err,
    ):
        assert asyncio.run(dec_mod.decaptchaConf(dec_sess, None, None, [])) is None
        err_body = mock_dec_err.await_args.args[1]
        assert "SECRET9KWKEY" not in err_body
        assert "<apiKey>" in err_body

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
        patch.object(tt_mod, "checkTelegramData", new_callable=AsyncMock, return_value=False),
        patch.object(tt_mod, "tui_input", new_callable=AsyncMock) as mock_tg_in,
        patch.object(tt_mod, "sendToBot", new_callable=AsyncMock) as mock_tg_send,
        patch.object(tt_mod, "tui_message", new_callable=AsyncMock) as mock_tg_msg,
    ):
        assert asyncio.run(tt_mod.testTelegramBot(sess, None, None, [])) is None
        mock_tg_in.assert_not_awaited()
        mock_tg_send.assert_not_awaited()
        mock_tg_msg.assert_not_awaited()

    with (
        patch.object(tt_mod, "checkTelegramData", new_callable=AsyncMock, return_value=True),
        patch.object(tt_mod, "tui_input", new_callable=AsyncMock, return_value=None),
        patch.object(tt_mod, "sendToBot", new_callable=AsyncMock) as mock_tg_send,
    ):
        assert asyncio.run(tt_mod.testTelegramBot(sess, None, None, [])) is None
        mock_tg_send.assert_not_awaited()

    with (
        patch.object(tt_mod, "checkTelegramData", new_callable=AsyncMock, return_value=True),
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


# ---------------------------------------------------------------------------
# viewArmy.py & stationArmy.py dynamic single-screen TUI forms
# ---------------------------------------------------------------------------

def test_viewArmy_dynamic_single_form_and_tui_view():
    from ikabot.function import viewArmy as va_mod

    own = (
        ["101", "102"],
        {
            "101": {"id": "101", "name": "Athens", "tradegood": "1", "coords": "[10:10]"},
            "102": {"id": "102", "name": "Sparta", "tradegood": "4", "coords": "[10:11]"},
        },
    )
    sess = MagicMock()
    captured = {}

    async def _cap_form(title, fields, **kwargs):
        captured["fields"] = list(fields)
        return None

    # Cancel returns None + inspect field definitions
    with (
        patch.object(va_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
        patch.object(va_mod, "tui_form", new_callable=AsyncMock, side_effect=_cap_form),
    ):
        assert asyncio.run(va_mod.viewArmy(sess, None, None, [])) is None

    by_key = {f.key: f for f in captured["fields"]}
    assert list(by_key.keys()) == ["scope", "city", "unit_type", "view_format"]
    assert by_key["city"].indent == 2
    assert by_key["city"].visible_when({"scope": "all"}) is False
    assert by_key["city"].visible_when({"scope": "single"}) is True
    assert [v for v, _ in by_key["unit_type"].choices] == ["troops", "fleet", "both"]
    assert [v for v, _ in by_key["view_format"].choices] == ["table", "sections"]

    # Single city + Both + Sections renders ANSI-colored tui_view
    viewed = []

    async def _fake_view(title, content, **kwargs):
        viewed.append((title, content, kwargs))

    with (
        patch.object(va_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
        patch.object(
            va_mod,
            "tui_form",
            new_callable=AsyncMock,
            return_value={"scope": "single", "city": "102", "unit_type": "both", "view_format": "sections"},
        ),
        patch.object(va_mod, "tui_message", new_callable=AsyncMock),
        patch.object(
            va_mod,
            "_load_military_data",
            new_callable=AsyncMock,
            return_value=({"102": "Sparta"}, {"102": {"Hoplite": 40}}, {"102": {"Ram-Ship": 12}}),
        ) as mock_load,
        patch.object(va_mod, "tui_view", new_callable=AsyncMock, side_effect=_fake_view),
    ):
        assert asyncio.run(va_mod.viewArmy(sess, None, None, [])) is None
        mock_load.assert_awaited_once()
        assert mock_load.await_args.args[1] == ["102"]
        assert len(viewed) == 1
        title, content, kw = viewed[0]
        assert "Sparta" in title
        assert "Hoplite" in content
        assert "Ram-Ship" in content
        assert "\x1b[" in content
        assert kw["subtitle"] == "Format: Sections"


def test_stationArmy_dynamic_stage1_choices_fn_and_stage2_breadcrumb():
    from ikabot.function import stationArmy as sa_mod

    own = (
        ["101", "102", "103"],
        {
            "101": {"id": "101", "name": "Athens", "tradegood": "1", "coords": "[10:10]"},
            "102": {"id": "102", "name": "Sparta", "tradegood": "4", "coords": "[10:11]"},
            "103": {"id": "103", "name": "Corinth", "tradegood": "2", "coords": "[10:12]"},
        },
    )
    sess = MagicMock()
    sess.get = AsyncMock(return_value="<html></html>")
    captured_forms = []

    async def _stage_forms(title, fields, **kwargs):
        captured_forms.append((title, list(fields), kwargs))
        if len(captured_forms) == 1:
            return {"mode": "overview"}
        if len(captured_forms) == 2:
            return {"mode": "move", "unit_type": "troops", "origin": "101", "destination": "102"}
        return {"unit_303": 25}

    entries = [
        {
            "code": "303",
            "name": "Hoplite",
            "upkeep_key": "cargo_army_303_upkeep",
            "upkeep": "3",
            "qty_key": "cargo_army_303",
            "available": 50,
            "weight": 5,
        }
    ]
    cities_fetched = [
        {"id": "101", "name": "Athens", "islandId": "1"},
        {"id": "102", "name": "Sparta", "islandId": "2"},
    ]

    with (
        patch.object(sa_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
        patch.object(sa_mod, "getCityMilitaryData", new_callable=AsyncMock, return_value=""),
        patch.object(sa_mod, "getCity", side_effect=cities_fetched),
        patch.object(sa_mod, "_fetch_deployment_units", new_callable=AsyncMock, return_value=(entries, 1000)),
        patch.object(sa_mod, "tui_form", new_callable=AsyncMock, side_effect=_stage_forms),
        patch.object(sa_mod, "tui_view", new_callable=AsyncMock) as mock_view,
        patch.object(sa_mod, "tui_confirm", new_callable=AsyncMock, return_value=True),
        patch.object(sa_mod, "sendArmy", new_callable=AsyncMock) as mock_send,
        patch.object(sa_mod, "tui_message", new_callable=AsyncMock),
    ):
        assert asyncio.run(sa_mod.stationArmy(sess, None, None, [])) is None

    mock_view.assert_awaited_once()
    mock_send.assert_awaited_once()
    assert mock_send.await_args.args[4]["cargo_army_303"] == "25"

    # Stage 1 destination choices_fn excludes origin in move mode, keeps all in mass mode
    s1_fields = {f.key: f for f in captured_forms[0][1]}
    dest_move = [cid for cid, _ in s1_fields["destination"].choices_fn({"mode": "move", "origin": "101"})]
    assert dest_move == ["102", "103"]
    dest_mass = [cid for cid, _ in s1_fields["destination"].choices_fn({"mode": "mass", "origin": "101"})]
    assert dest_mass == ["101", "102", "103"]
    assert s1_fields["origin"].visible_when({"mode": "move"}) is True
    assert s1_fields["origin"].visible_when({"mode": "mass"}) is False
    assert s1_fields["origin"].visible_when({"mode": "overview"}) is False

    # Stage 2 breadcrumb shows From -> To | Type
    s2_info = captured_forms[2][2]["info"]
    assert s2_info == "From: Athens -> To: Sparta | Type: Troops"

    # Cancel at Stage 1 returns None
    with (
        patch.object(sa_mod, "getIdsOfCities", new_callable=AsyncMock, return_value=own),
        patch.object(sa_mod, "getCityMilitaryData", new_callable=AsyncMock, return_value=""),
        patch.object(sa_mod, "tui_form", new_callable=AsyncMock, return_value=None),
    ):
        assert asyncio.run(sa_mod.stationArmy(sess, None, None, [])) is None

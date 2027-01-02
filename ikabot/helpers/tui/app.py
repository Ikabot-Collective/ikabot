#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Multi-account prompt_toolkit TUI for Ikabot connected to the single Executor.

All prompt_toolkit imports are lazy so importing this module in non-TTY / CI
environments never initializes terminal drivers.
"""

import asyncio
import datetime
import importlib
import inspect
import json
import os
import re
import shutil
import signal
import textwrap
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from ikabot import config
from ikabot.client import (
    AsyncExecutorClient,
    AsyncProxySession,
    ExecutorClient,
    SyncProxySession,
)
from ikabot.executor.context import AccountKey
from ikabot.executor.legacy_adapter import run_custom_module_async
from ikabot.executor.protocol import (
    RPCError,
    account_key_to_list,
    is_pid_alive,
    normalize_account_key,
)
from ikabot.executor.tasks import validate_task_config
from ikabot.function.checkForUpdate import checkForUpdate
from ikabot.helpers import gui
from ikabot.helpers.decorators import _TASK_REGISTRY
from ikabot.helpers.gui import bcolors, clear
from ikabot.helpers.logging import getLogger
from ikabot.helpers.pedirInfo import clear_city_cache
from ikabot.helpers.tui.components import (
    Field,
    TUI_STYLE,
    _format_header_bar,
    get_tui_output,
    render_tui_loading,
    suspend_tui_screen,
    tui_confirm,
    tui_form,
    tui_input,
    tui_message,
    tui_multi_select,
    tui_screen_session,
    tui_select,
)
from ikabot.helpers.tui.prompts import (
    enter_async,
    is_interactive_tty,
    prompt_choice_async,
    prompt_confirm_async,
    prompt_multi_choice_async,
    prompt_text_async,
    read_async,
)

logger = getLogger(__name__)

DEVTOOLS_GF_TOKEN_SNIPPET = (
    "document.cookie.split(';').forEach(x => "
    "{if (x.includes('production')) console.log(x)})"
)

TERMINAL_TASK_STATES = frozenset({"finished", "failed", "cancelled"})


# ---------------------------------------------------------------------------
# Menu definition
# ---------------------------------------------------------------------------

def _load_callable(module_path: str, attr_name: str) -> Callable[..., Any]:
    mod = importlib.import_module(module_path)
    return getattr(mod, attr_name)


# Main menu, by topic. The numbers are what the user types: a new function takes the next
# free one, so the others do not change. Labels must fit in MENU_COLUMN_WIDTH.
MENU_GROUPS: List[Tuple[str, List[Dict[str, Any]]]] = [
    (
        "Cities",
        [
            {"id": 1, "label": "Construction list", "help": "Upgrade buildings and build new ones, in order", "target": ("ikabot.function.constructionList", "constructionList")},
            {"id": 24, "label": "Reorganize buildings", "help": "Change the places of the buildings of a city", "target": ("ikabot.function.reorganizeCityBuildings", "reorganizeCityBuildings")},
            {
                "id": 23,
                "label": "Set Workers",
                "help": "Set the workers of the production, academy, tavern and temple",
                "submenu": [
                    {"label": "Production", "target": ("ikabot.function.modifyProduction", "modifyProduction")},
                    {"label": "Academy", "target": ("ikabot.function.modifyProduction", "modifyAcademyWorkers")},
                    {"label": "Tavern", "target": ("ikabot.function.tavernManager", "tavernManager")},
                    {"label": "Temple", "target": ("ikabot.function.modifyProduction", "modifyTempleWorkers")},
                ],
            },
            {"id": 18, "label": "Research", "help": "Start an available research", "target": ("ikabot.function.research", "research")},
        ],
    ),
    (
        "Resources",
        [
            {"id": 2, "label": "Send resources", "help": "Send resources from one city to another", "target": ("ikabot.function.sendResources", "sendResources")},
            {"id": 3, "label": "Distribute resources", "help": "Balance the resources between cities", "target": ("ikabot.function.distributeResources", "distributeResources")},
            {"id": 22, "label": "Consolidate resources", "help": "Gather the resources of several cities in one", "target": ("ikabot.function.consolidateResources", "consolidateResources")},
            {
                "id": 8,
                "label": "Marketplace",
                "help": "Buy or sell resources",
                "submenu": [
                    {"label": "Buy resources", "target": ("ikabot.function.buyResources", "buyResources")},
                    {"label": "Sell resources", "target": ("ikabot.function.sellResources", "sellResources")},
                ],
            },
            {
                "id": 9,
                "label": "Donate",
                "help": "Donate to the forest and the mines, once or automatically",
                "submenu": [
                    {"label": "Donate once", "target": ("ikabot.function.donate", "donate")},
                    {"label": "Donate automatically", "target": ("ikabot.function.donationBot", "donationBot")},
                ],
            },
        ],
    ),
    (
        "Military",
        [
            {
                "id": 12,
                "label": "Military actions",
                "help": "Train, send, upgrade and view the army, train spies",
                "submenu": [
                    {"label": "Train Army", "target": ("ikabot.function.trainArmy", "trainArmy")},
                    {"label": "Send Troops/Ships", "target": ("ikabot.function.stationArmy", "stationArmy")},
                    {"label": "Upgrade Army", "target": ("ikabot.function.UpgradeUnits", "UpgradeUnits")},
                    {"label": "View Army", "target": ("ikabot.function.viewArmy", "viewArmy")},
                    {"label": "Train Spies", "target": ("ikabot.function.trainSpies", "trainSpies")},
                ],
            },
            {
                "id": 19,
                "label": "Attack barbarians",
                "help": "Send one attack or keep attacking barbarian villages",
                "submenu": [
                    {"label": "Simple Attack", "target": ("ikabot.function.attackBarbarians", "attackBarbarians")},
                    {"label": "Auto Grind", "target": ("ikabot.function.autoBarbarians", "autoBarbarians")},
                ],
            },
            {"id": 17, "label": "Auto-Pirate", "help": "Run pirate missions automatically", "target": ("ikabot.function.autoPirate", "autoPirate")},
            {"id": 13, "label": "See movements", "help": "Show the fleets and troops on the move", "target": ("ikabot.function.shipMovements", "shipMovements")},
        ],
    ),
    (
        "Account",
        [
            {"id": 4, "label": "Account status", "help": "Show the cities, buildings, resources and wine", "target": ("ikabot.function.getStatus", "getStatus")},
            {"id": 6, "label": "Login daily", "help": "Collect the daily bonuses", "target": ("ikabot.function.loginDaily", "loginDaily")},
            {"id": 5, "label": "Activate Shrine", "help": "Activate the gods of the shrine", "target": ("ikabot.function.activateShrine", "activateShrine")},
            {"id": 11, "label": "Activate miracle", "help": "Activate the miracle of an island", "target": ("ikabot.function.activateMiracle", "activateMiracle")},
            {"id": 10, "label": "Activate vacation mode", "help": "Put the account in vacation mode", "target": ("ikabot.function.vacationMode", "vacationMode")},
        ],
    ),
    (
        "Tools",
        [
            {
                "id": 7,
                "label": "Alerts",
                "help": "Warn about attacks or wine running out",
                "submenu": [
                    {"label": "Alert attacks", "target": ("ikabot.function.alertAttacks", "alertAttacks")},
                    {"label": "Alert wine running out", "target": ("ikabot.function.alertLowWine", "alertLowWine")},
                ],
            },
            {
                "id": 20,
                "label": "Dump / Monitor world",
                "help": "Save and search the world, or watch islands for changes",
                "submenu": [
                    {"label": "Monitor islands", "target": ("ikabot.function.searchForIslandSpaces", "searchForIslandSpaces")},
                    {"label": "Dump & Search world", "target": ("ikabot.function.dumpWorld", "dumpWorld")},
                ],
            },
            {"id": 16, "label": "Ikabot Web Server", "help": "Play Ikariam in the browser without logging ikabot out", "target": ("ikabot.function.webServer", "webServer")},
            {"id": 15, "label": "Update Ikabot", "help": "Show how to update", "target": ("ikabot.function.update", "update")},
        ],
    ),
    (
        "Options",
        [
            {"id": 21, "label": "Proxies", "help": "Choose the proxy of each lobby and account", "command": "proxies"},
            {
                "id": 25,
                "label": "Notifications",
                "help": "Set up and test the Telegram or Discord messages",
                "submenu": [
                    {
                        "label": "Telegram",
                        "submenu": [
                            {"label": "Configure Telegram data", "target": ("ikabot.helpers.botComm", "updateTelegramData")},
                            {"label": "Test Telegram Bot", "target": ("ikabot.function.testTelegramBot", "testTelegramBot")},
                        ],
                    },
                    {
                        "label": "Discord",
                        "submenu": [
                            {"label": "Configure Discord webhook", "target": ("ikabot.helpers.botComm", "updateDiscordData")},
                            {"label": "Test Discord Bot", "target": ("ikabot.function.testDiscordBot", "testDiscordBot")},
                        ],
                    },
                ],
            },
            {"id": 26, "label": "Manage running tasks", "help": "Stop tasks, view or save their config", "target": ("ikabot.function.killTasks", "killTasks")},
            {"id": 27, "label": "Captcha resolver", "help": "Choose how the captchas are solved", "target": ("ikabot.function.decaptchaConf", "decaptchaConf")},
            {"id": 28, "label": "Logs", "help": "Read the logs", "target": ("ikabot.function.logs", "logs")},
            {"id": 29, "label": "Import / Export cookie", "help": "Share the session with the browser or another ikabot", "target": ("ikabot.function.importExportCookie", "importExportCookie")},
            {"id": 30, "label": "Load custom module", "help": "Add, remove and run your own modules", "target": ("ikabot.function.loadCustomModule", "loadCustomModule")},
            {"id": 31, "label": "Developer data", "help": "Show information for troubleshooting", "target": ("ikabot.function.developer", "developer")},
            {"id": 32, "label": "Close Ikabot completely", "help": "Stop all accounts and tasks. To leave them running, exit with q", "command": "close_ikabot"},
        ],
    ),
]
MENU_ITEMS: Dict[int, Dict[str, Any]] = {
    item["id"]: item for _, items in MENU_GROUPS for item in items
}
MENU_COLUMN_WIDTH = 33
COLLAPSED_TASKS = 8  # tasks in sight before pressing e

# Tasks that can run with the same config in several accounts, with the settings that are
# left out because each account has its own. None: there is nothing to ask.
SAME_CONFIG_TASKS: Dict[str, Optional[Tuple[str, ...]]] = {
    "webServer": None,  # each account gets its own port
    "alertAttacks": (),
    "alertLowWine": (),
    "autoPirate": ("piracyCities",),
    "activateShrine": (),
}
CUSTOM_MODULE = "custom_module"  # in the list of Multi-Account Run


def background_functions() -> List[Tuple[str, str, Callable[..., Any]]]:
    """(label, task name, function) of the menu functions that start a background task."""
    found: List[Tuple[str, str, Callable[..., Any]]] = []

    def add(item: Dict[str, Any], prefix: str = "") -> None:
        for sub in item.get("submenu", []):
            add(sub, f"{prefix}{item['label']} > ")
        if "target" in item:
            fn = _load_callable(*item["target"])
            task_name = getattr(fn, "_task_name", None) or fn.__name__
            if task_name in _TASK_REGISTRY:
                found.append((prefix + item["label"], task_name, fn))

    for item in MENU_ITEMS.values():
        add(item)
    return found


def menu_columns(width: int) -> List[List[Union[str, Dict[str, Any]]]]:
    """Columns of the main menu for a terminal ``width``: group names, items and "" as gap."""
    n_columns = max(1, min(3, width // MENU_COLUMN_WIDTH))
    per_column = -(-len(MENU_GROUPS) // n_columns)
    columns: List[List[Union[str, Dict[str, Any]]]] = []
    for start in range(0, len(MENU_GROUPS), per_column):
        column: List[Union[str, Dict[str, Any]]] = []
        for name, items in MENU_GROUPS[start : start + per_column]:
            if column:
                column.append("")
            column += [name, *items]
        columns.append(column)
    return columns


def format_account_label(sess: Dict[str, Any]) -> str:
    """Format a compact human-readable label for a session summary dict."""
    username = sess.get("username") or "?"
    mundo = sess.get("mundo") or "?"
    servidor = sess.get("servidor") or "?"
    word = sess.get("word") or ""
    world_tag = f"s{mundo}-{servidor}"
    if word and word.lower() != world_tag.lower():
        return f"{username} @ {world_tag} ({word})"
    return f"{username} @ {world_tag}"


def proxy_url(proxy: Optional[Dict[str, Any]]) -> str:
    """URL of a saved proxy dict, or "" if the account has none."""
    conf = (proxy or {}).get("conf") or {}
    return str(conf.get("https") or conf.get("http") or "") if (proxy or {}).get("set") else ""


def format_proxy_label(proxy: Optional[Dict[str, Any]]) -> str:
    """Extract a short proxy display label from a session's proxy dict."""
    # hide the password
    return re.sub(r"(://[^:/@]*):.*@", r"\1:***@", proxy_url(proxy)) or "None"


# ---------------------------------------------------------------------------
# Live Multi-Account Dashboard State
# ---------------------------------------------------------------------------

class TUIDashboardState:
    """Reactive state model for the multi-account TUI, updated live by push events."""

    def __init__(self) -> None:
        self.executor_pid: Optional[int] = None
        self.executor_version: str = config.IKABOT_VERSION
        self.sessions: Dict[AccountKey, Dict[str, Any]] = {}
        self.expired_reasons: Dict[AccountKey, str] = {}
        self.tasks: Dict[int, Dict[str, Any]] = {}
        self.active_account_key: Optional[AccountKey] = None
        self.view_mode: str = "all"  # "current" | "all"
        self.notice: str = ""
        self.executor_stopping: bool = False
        self.tasks_expanded: bool = False

    def apply_ping(self, ping_info: Dict[str, Any]) -> None:
        if ping_info.get("executor_pid") is not None:
            self.executor_pid = int(ping_info["executor_pid"])
        if ping_info.get("version"):
            self.executor_version = str(ping_info["version"])

    def apply_sessions(self, sessions_list: Sequence[Dict[str, Any]]) -> None:
        new_sessions: Dict[AccountKey, Dict[str, Any]] = {}
        for item in sessions_list:
            ak = normalize_account_key(item["account_key"])
            entry = dict(item)
            entry["account_key"] = list(ak)
            new_sessions[ak] = entry
            if entry.get("state") == "active":
                self.expired_reasons.pop(ak, None)
            elif entry.get("state") == "expired":
                self.expired_reasons.setdefault(ak, "session_expired")
        self.sessions = new_sessions
        for ak in list(self.expired_reasons.keys()):
            if ak not in self.sessions:
                self.expired_reasons.pop(ak, None)
        if self.active_account_key not in self.sessions:
            self.active_account_key = self._first_preferred_account()

    def apply_tasks(self, tasks_list: Sequence[Dict[str, Any]]) -> None:
        new_tasks: Dict[int, Dict[str, Any]] = {}
        for item in tasks_list:
            tid = int(item["task_id"])
            rec = dict(item)
            if "account_key" in rec and rec["account_key"] is not None:
                rec["account_key"] = account_key_to_list(rec["account_key"])
            new_tasks[tid] = rec
        self.tasks = new_tasks
        self._recompute_session_task_counts()

    def _first_preferred_account(self) -> Optional[AccountKey]:
        for ak, s in self.sessions.items():
            if s.get("state") == "active":
                return ak
        for ak in self.sessions:
            return ak
        return None

    def _recompute_session_task_counts(self) -> None:
        counts: Dict[AccountKey, int] = {}
        for rec in self.tasks.values():
            if rec.get("state") != "running":
                continue
            raw_ak = rec.get("account_key")
            if raw_ak is None:
                continue
            try:
                ak = normalize_account_key(raw_ak)
                counts[ak] = counts.get(ak, 0) + 1
            except ValueError:
                pass
        for ak, sess in self.sessions.items():
            sess["task_count"] = counts.get(ak, 0)

    def apply_event(self, envelope: Dict[str, Any]) -> Optional[str]:
        """Update dashboard state from an Executor NDJSON push event envelope."""
        event_name = envelope.get("event")
        data = envelope.get("data") or {}
        if not isinstance(data, dict):
            return None

        if event_name == "task_started":
            tid = int(data["task_id"])
            rec = dict(data)
            if "account_key" in rec and rec["account_key"] is not None:
                rec["account_key"] = account_key_to_list(rec["account_key"])
            rec.setdefault("state", "running")
            self.tasks[tid] = rec
            self._recompute_session_task_counts()
            return event_name

        if event_name == "task_status_changed":
            tid = int(data["task_id"])
            rec = self.tasks.get(tid)
            if rec is None:
                rec = {
                    "task_id": tid,
                    "pid": tid,
                    "action": data.get("action", ""),
                    "account_key": account_key_to_list(data["account_key"])
                    if data.get("account_key")
                    else ["", "", "", ""],
                    "status": data.get("status", ""),
                    "state": "running",
                    "date": envelope.get("ts", time.time()),
                }
                self.tasks[tid] = rec
            else:
                rec["status"] = str(data.get("status", rec.get("status", "")))
            return event_name

        if event_name == "task_info_changed":
            tid = int(data["task_id"])
            rec = self.tasks.get(tid)
            if rec is not None:
                rec["info"] = str(data.get("info", ""))
            return event_name

        if event_name in ("task_finished", "task_failed", "task_cancelled"):
            tid = int(data["task_id"])
            state_map = {
                "task_finished": "finished",
                "task_failed": "failed",
                "task_cancelled": "cancelled",
            }
            rec = self.tasks.get(tid)
            updated = dict(rec or {})
            updated.update(data)
            updated["task_id"] = tid
            updated["pid"] = tid
            updated["state"] = state_map[event_name]
            if "account_key" in updated and updated["account_key"] is not None:
                updated["account_key"] = account_key_to_list(updated["account_key"])
            self.tasks[tid] = updated
            self._recompute_session_task_counts()
            return event_name

        if event_name == "session_attached":
            raw_ak = data.get("account_key")
            if raw_ak is not None:
                ak = normalize_account_key(raw_ak)
                entry = dict(data)
                entry["account_key"] = list(ak)
                entry["state"] = entry.get("state", "active")
                self.sessions[ak] = entry
                self.expired_reasons.pop(ak, None)
                if self.active_account_key is None:
                    self.active_account_key = ak
                self._recompute_session_task_counts()
            return event_name

        if event_name == "session_detached":
            raw_ak = data.get("account_key")
            if raw_ak is not None:
                ak = normalize_account_key(raw_ak)
                self.sessions.pop(ak, None)
                self.expired_reasons.pop(ak, None)
                if self.active_account_key == ak:
                    self.active_account_key = self._first_preferred_account()
                self._recompute_session_task_counts()
            return event_name

        if event_name == "session_expired":
            raw_ak = data.get("account_key")
            if raw_ak is not None:
                ak = normalize_account_key(raw_ak)
                reason = str(data.get("reason") or "session_expired")
                self.expired_reasons[ak] = reason
                sess = self.sessions.get(ak)
                if sess is not None:
                    sess["state"] = "expired"
                else:
                    self.sessions[ak] = {
                        "account_key": list(ak),
                        "email": ak[0],
                        "username": ak[1],
                        "mundo": ak[2],
                        "servidor": ak[3],
                        "word": f"s{ak[2]}-{ak[3]}",
                        "host": f"s{ak[2]}-{ak[3]}.ikariam.gameforge.com",
                        "state": "expired",
                        "proxy": {"set": False, "conf": {}},
                        "task_count": 0,
                    }
                self._recompute_session_task_counts()
            return event_name

        if event_name == "executor_stopping":
            self.executor_stopping = True
            self.notice = "Executor daemon is stopping."
            return event_name

        return None

    def set_active_account(self, account_key: Any) -> bool:
        ak = normalize_account_key(account_key)
        if ak not in self.sessions:
            return False
        self.active_account_key = ak
        return True

    def toggle_view_mode(self) -> str:
        self.view_mode = "all" if self.view_mode == "current" else "current"
        return self.view_mode

    def active_session(self) -> Optional[Dict[str, Any]]:
        if self.active_account_key is None:
            return None
        return self.sessions.get(self.active_account_key)

    def running_task_count(self, account_key: Optional[Any] = None) -> int:
        ak = normalize_account_key(account_key) if account_key is not None else None
        total = 0
        for rec in self.tasks.values():
            if rec.get("state") != "running":
                continue
            if ak is not None:
                raw_ak = rec.get("account_key")
                if raw_ak is None or normalize_account_key(raw_ak) != ak:
                    continue
            total += 1
        return total

    def visible_tasks(self, include_finished: bool = False) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for tid in sorted(self.tasks.keys()):
            rec = self.tasks[tid]
            if not include_finished and rec.get("state") != "running":
                continue
            if self.view_mode == "current" and self.active_account_key is not None:
                raw_ak = rec.get("account_key")
                if raw_ak is None:
                    continue
                try:
                    if normalize_account_key(raw_ak) != self.active_account_key:
                        continue
                except ValueError:
                    continue
            rows.append(rec)
        return rows

    def expired_accounts(self) -> List[Tuple[AccountKey, Dict[str, Any], str]]:
        out: List[Tuple[AccountKey, Dict[str, Any], str]] = []
        for ak, sess in self.sessions.items():
            if sess.get("state") == "expired" or ak in self.expired_reasons:
                out.append((ak, sess, self.expired_reasons.get(ak, "session_expired")))
        return out

    def format_status_bar(self) -> str:
        pid_str = str(self.executor_pid) if self.executor_pid is not None else "?"
        active = self.active_session()
        if active is not None:
            acct_str = format_account_label(active)
            if active.get("state") == "expired":
                acct_str += " [EXPIRED]"
            proxy_str = format_proxy_label(active.get("proxy"))
            acct_tasks = self.running_task_count(self.active_account_key)
        else:
            acct_str = "(no account attached)"
            proxy_str = "None"
            acct_tasks = 0
        all_tasks = self.running_task_count()
        n_sessions = len(self.sessions)
        return (
            f" Ikabot v{self.executor_version} | Executor PID: {pid_str} | "
            f"Active: {acct_str} | Proxy: {proxy_str} | "
            f"Tasks: {acct_tasks} (All: {all_tasks}) | Accounts: {n_sessions} "
        )

    def format_expired_banner(self) -> Optional[str]:
        expired = self.expired_accounts()
        if not expired:
            return None
        if self.active_account_key is not None:
            for ak, sess, reason in expired:
                if ak == self.active_account_key:
                    return (
                        f" [!] SESSION EXPIRED for {format_account_label(sess)} ({reason}) "
                        f"— Press [R] to re-auth (cookie / token / password). "
                        f"Other accounts keep running unaffected. "
                    )
        ak, sess, reason = expired[0]
        extra = f" (+{len(expired) - 1} more)" if len(expired) > 1 else ""
        return (
            f" [!] Session expired for {format_account_label(sess)}{extra} ({reason}) "
            f"— Press [R] to re-auth or [a] for Accounts. "
        )

    def format_tasks_table(self, max_rows: Optional[int] = None) -> str:
        rows = self.visible_tasks(include_finished=False)
        if not rows:
            return "   (no running tasks)"

        show_acct = self.view_mode == "all"
        rendered_rows: List[Tuple[str, ...]] = []
        for rec in rows:
            tid_s = str(rec.get("task_id", rec.get("pid", "?")))
            act_s = str(rec.get("action", ""))
            date_val = rec.get("date")
            try:
                dt_s = datetime.datetime.fromtimestamp(float(date_val)).strftime(
                    "%b %d %H:%M:%S"
                )
            except Exception:
                dt_s = "-"
            status_s = str(rec.get("status", ""))
            if show_acct:
                ak = rec.get("account_key") or ["", "", "", ""]
                acct_s = f"{ak[1]}@s{ak[2]}-{ak[3]}" if len(ak) == 4 else "?"
                rendered_rows.append((tid_s, acct_s, act_s, dt_s, status_s))
            else:
                rendered_rows.append((tid_s, act_s, dt_s, status_s))

        if show_acct:
            headers = ("ID", "Account", "Task", "Started", "Status")
        else:
            headers = ("ID", "Task", "Started", "Status")

        hidden_count = 0
        display_rows = rendered_rows
        if max_rows is not None:
            data_budget = max(0, int(max_rows) - 2)
            if len(rendered_rows) > data_budget:
                if data_budget >= 2:
                    show_n = data_budget - 1
                    display_rows = rendered_rows[:show_n]
                    hidden_count = len(rendered_rows) - show_n
                else:
                    display_rows = []
                    hidden_count = len(rendered_rows)

        size_basis = display_rows or rendered_rows[:1]
        widths = [
            max(len(headers[i]), *(len(r[i]) for r in size_basis))
            for i in range(len(headers))
        ]
        sep = " | "
        hdr = "   " + sep.join(headers[i].ljust(widths[i]) for i in range(len(headers)))
        rule = "   " + "-+-".join("-" * w for w in widths)
        lines = [hdr, rule]
        for r in display_rows:
            lines.append("   " + sep.join(r[i].ljust(widths[i]) for i in range(len(headers))))
        if hidden_count > 0:
            hint = "" if self.tasks_expanded else ", press e to expand"
            lines.append(f"   (+{hidden_count} more{hint})")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Client-side Email & Password Lobby Login (delegates to AsyncSession)
# ---------------------------------------------------------------------------

async def interactive_email_password_login(
    *,
    email: Optional[str] = None,
    password: Optional[str] = None,
    proxy: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """Run interactive Gameforge lobby login (email + password, 2FA OTP,
    interactive captcha, blackbox / manual blackbox / gf-token fallback)
    via ``AsyncSession.interactive_login(..., lobby_only=True)``.

    Returns a dict ``{"gf_token", "email", "user_agent", "locale", "gf_lang", "timezone_id"}``
    or ``None`` if cancelled.
    """
    from ikabot.web.session import AsyncSession

    return await AsyncSession.interactive_login(
        mail=email,
        password=password,
        lobby_only=True,
        prompt_fn=prompt_text_async,
        proxy=proxy,
    )


# ---------------------------------------------------------------------------
# Multi-Account TUI Controller & prompt_toolkit Application
# ---------------------------------------------------------------------------

class IkabotTUI:
    """Thin prompt_toolkit multi-account TUI talking to the background Executor."""

    def __init__(
        self,
        *,
        client: Optional[AsyncExecutorClient] = None,
        data_dir: Optional[Union[str, os.PathLike]] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        authkey: Optional[str] = None,
        auto_start: bool = True,
    ) -> None:
        self._owns_client = client is None
        self.client = client or AsyncExecutorClient(
            data_dir=data_dir,
            host=host,
            port=port,
            authkey=authkey,
            client_name="tui",
            auto_start=auto_start,
        )
        self.state = TUIDashboardState()
        self._event_task: Optional[asyncio.Task] = None
        self._update_task: Optional[asyncio.Task] = None
        self._bg_tasks: set = set()
        self._active_app: Any = None
        self._task_waiters: Dict[int, List[asyncio.Event]] = {}
        self._connected = False

    async def _run_update_check(self) -> None:
        try:
            await checkForUpdate()
        except asyncio.CancelledError:
            return
        except Exception:
            return
        msg = (getattr(config, "update_msg", "") or "").strip()
        if msg and not self.state.executor_stopping:
            self.state.notice = msg
            self._notify_ui()

    async def _safe_refresh(self) -> None:
        try:
            await self.refresh()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.debug("Manual TUI refresh failed", exc_info=True)
            self.state.notice = f"Refresh failed: {exc}"
            self._notify_ui()

    async def connect(self) -> None:
        if self._connected:
            return
        if not self.client.connected:
            await self.client.connect()
        ping_info = await self.client.ping()
        self.state.apply_ping(ping_info)
        await self.client.subscribe(include_logs=False)
        self._event_task = asyncio.create_task(
            self._consume_events(), name="ikabot-tui-events"
        )
        self._update_task = asyncio.create_task(
            self._run_update_check(), name="ikabot-tui-update-check"
        )
        await self.refresh()
        self._connected = True

    async def close(self) -> None:
        """Disconnect TUI cleanly without stopping the Executor or logging out accounts."""
        self._connected = False
        bg_tasks = [t for t in (self._event_task, self._update_task, *list(self._bg_tasks)) if t is not None]
        self._event_task = None
        self._update_task = None
        self._bg_tasks.clear()
        for t in bg_tasks:
            if not t.done():
                t.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        if self._owns_client:
            await self.client.close()

    async def refresh(self) -> None:
        sessions_res, tasks_res = await asyncio.gather(
            self.client.list_sessions(),
            self.client.list_tasks(include_finished=False),
        )
        self.state.apply_sessions(sessions_res.get("sessions", []))
        self.state.apply_tasks(tasks_res.get("tasks", []))
        self._notify_ui()

    def _notify_ui(self) -> None:
        app = self._active_app
        if app is not None:
            try:
                app.invalidate()
            except Exception:
                pass

    def handle_event(self, envelope: Dict[str, Any]) -> None:
        event_name = self.state.apply_event(envelope)
        if event_name and event_name.startswith("task_"):
            tid = (envelope.get("data") or {}).get("task_id")
            if tid is not None:
                for waiter in list(self._task_waiters.get(int(tid), [])):
                    waiter.set()
        self._notify_ui()

    async def _consume_events(self) -> None:
        try:
            async for envelope in self.client.events():
                self.handle_event(envelope)
            if not self.client.connected:
                await self._leave_if_executor_is_gone()
        except asyncio.CancelledError:
            return
        except Exception:
            logger.debug("TUI event consumer ended", exc_info=True)

    async def _leave_if_executor_is_gone(self) -> None:
        """Connection lost: left open, this menu would start a new empty Executor."""
        deadline = time.monotonic() + 15
        while is_pid_alive(self.state.executor_pid):
            if time.monotonic() > deadline:
                return
            await asyncio.sleep(0.1)
        self.state.executor_stopping = True
        app = self._active_app
        if app is not None and app.is_running and not app.future.done():
            app.exit(result=None)

    # --- Account actions ---

    def select_account(self, account_key: Any) -> bool:
        ok = self.state.set_active_account(account_key)
        if ok:
            sess = self.state.active_session()
            if sess is not None:
                self.state.notice = f"Switched active account to {format_account_label(sess)}"
            self._notify_ui()
        return ok

    def toggle_view_mode(self) -> str:
        mode = self.state.toggle_view_mode()
        self._notify_ui()
        return mode

    async def detach_account(
        self, account_key: Any, *, stop_tasks: bool = False
    ) -> Dict[str, Any]:
        res = await self.client.detach_session(account_key, stop_tasks=stop_tasks)
        await self.refresh()
        self.state.notice = f"Detached account {account_key_to_list(account_key)[1]}"
        return res

    async def _attach_selected_worlds(
        self,
        email: str,
        worlds: Sequence[Dict[str, Any]],
        *,
        gf_token: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        allow_cookie_fallback: bool = True,
        ask_proxy: bool = False,
    ) -> List[Dict[str, Any]]:
        if ask_proxy and not await self._ask_proxies(worlds):
            return []
        attached: List[Dict[str, Any]] = []
        meta = metadata or {}
        for acc in worlds:
            mundo = str(acc.get("mundo", ""))
            servidor = str(acc.get("servidor", ""))
            player = str(acc.get("name") or acc.get("username") or "")
            world_spec = f"s{mundo}-{servidor}" if mundo and servidor else None
            try:
                summary = await self.client.attach_session(
                    email=email or None,
                    world=world_spec,
                    server=servidor or None,
                    player=player or None,
                    account_id=acc.get("account_id"),
                    user_agent=meta.get("user_agent"),
                    locale=meta.get("locale"),
                    gf_lang=meta.get("gf_lang"),
                    timezone_id=meta.get("timezone_id"),
                )
                attached.append(summary)
            except RPCError as exc:
                err_msg = f"Could not attach {player} ({world_spec}): {exc}"
                if not allow_cookie_fallback:
                    if is_interactive_tty():
                        await tui_message("Attach Failed", err_msg, level="error")
                    else:
                        print(f"{bcolors.RED}[ERROR]{bcolors.ENDC} {err_msg}")
                    continue
                if is_interactive_tty():
                    want_cookie = await tui_confirm(
                        "Attach Failed",
                        f"{err_msg}\n\nProvide browser 'ikariam' cookie manually for this world?",
                        default=False,
                    )
                else:
                    print(f"{bcolors.RED}[ERROR]{bcolors.ENDC} {err_msg}")
                    want_cookie = await prompt_confirm_async(
                        "Provide browser 'ikariam' cookie manually for this world?",
                        default=False,
                    )
                if want_cookie:
                    if is_interactive_tty():
                        cookie_val = await tui_input(
                            "Manual Cookie",
                            f"Enter 'ikariam' cookie for {world_spec}",
                            allow_empty=True,
                        )
                    else:
                        cookie_val = await prompt_text_async(
                            f"Enter 'ikariam' cookie for {world_spec}: ", allow_empty=True
                        )
                    if cookie_val and cookie_val.strip():
                        ck = cookie_val.strip().split("=")[-1]
                        cookies = {"ikariam": ck}
                        if gf_token:
                            cookies["gf-token-production"] = gf_token
                        try:
                            summary = await self.client.attach_session(
                                email=email or "",
                                world=world_spec,
                                server=servidor,
                                player=player,
                                cookies=cookies,
                                user_agent=meta.get("user_agent"),
                                locale=meta.get("locale"),
                                gf_lang=meta.get("gf_lang"),
                                timezone_id=meta.get("timezone_id"),
                                login_servidor=acc.get("login_servidor"),
                                account_group=acc.get("account_group"),
                                word=acc.get("word"),
                                verify=True,
                            )
                            attached.append(summary)
                        except RPCError as exc2:
                            if is_interactive_tty():
                                await tui_message(
                                    "Cookie Attach Failed",
                                    f"Cookie attach failed: {exc2}",
                                    level="error",
                                )
                            else:
                                print(f"{bcolors.RED}[ERROR]{bcolors.ENDC} Cookie attach failed: {exc2}")

        if attached:
            await self.refresh()
            self.select_account(attached[0]["account_key"])
            self.state.notice = f"Attached {len(attached)} account(s)."
        return attached

    async def _run_cancellable_subtask(
        self,
        coro: Any,
        *,
        cancel_notice: str = "Action cancelled.",
    ) -> Tuple[bool, Any]:
        """Run ``coro`` as a child task with isolated ``SIGINT`` handling.

        Returns ``(cancelled, value)``. Temporarily overrides ``asyncio.run()``'s
        ``Runner._on_sigint`` handler on the main thread so Ctrl+C cancels only the
        child subtask (raising ``KeyboardInterrupt`` immediately if inside sync
        ``input()``/``read()``) instead of cancelling ``tui.run()``'s outer task.
        """
        loop = asyncio.get_running_loop()
        outer_task = asyncio.current_task(loop)
        _cancelled_sentinel = object()

        async def _guarded():
            try:
                return await coro
            except KeyboardInterrupt:
                return _cancelled_sentinel

        subtask = asyncio.create_task(_guarded())
        sigint_triggered = False
        prev_handler = None
        installed = False

        if threading.current_thread() is threading.main_thread():
            try:
                prev_handler = signal.getsignal(signal.SIGINT)

                def _on_subtask_sigint(signum, frame):
                    nonlocal sigint_triggered
                    sigint_triggered = True
                    try:
                        cur = asyncio.current_task(loop)
                    except RuntimeError:
                        cur = None
                    if cur is subtask:
                        raise KeyboardInterrupt
                    loop.call_soon_threadsafe(subtask.cancel)

                signal.signal(signal.SIGINT, _on_subtask_sigint)
                installed = True
            except (ValueError, OSError):
                installed = False

        try:
            value = await subtask
            if sigint_triggered or value is _cancelled_sentinel:
                self.state.notice = cancel_notice
                return True, None
            return False, value
        except KeyboardInterrupt:
            if not subtask.done():
                subtask.cancel()
            await asyncio.gather(subtask, return_exceptions=True)
            self.state.notice = cancel_notice
            return True, None
        except asyncio.CancelledError:
            if outer_task is not None and outer_task.cancelling():
                raise
            self.state.notice = cancel_notice
            return True, None
        finally:
            if installed:
                try:
                    signal.signal(signal.SIGINT, prev_handler)
                except (ValueError, OSError):
                    pass

    async def add_account_with_token(
        self,
        gf_token: Optional[str] = None,
        *,
        email: Optional[str] = None,
        selected_indices: Optional[Sequence[int]] = None,
        allow_cookie_fallback: bool = True,
    ) -> List[Dict[str, Any]]:
        """Flow 2: Add account(s) via ``gf-token-production`` token only."""
        if gf_token is None:
            if is_interactive_tty():
                info_txt = (
                    "1. Log into the Ikariam lobby in your browser.\n"
                    "2. Open DevTools Console (F12 or Ctrl+Shift+J) and run:\n"
                    f"   {DEVTOOLS_GF_TOKEN_SNIPPET}\n"
                    "3. Paste the token value below."
                )
                cancelled, gf_token = await self._run_cancellable_subtask(
                    tui_input(
                        "Add Account via gf-token-production",
                        "gf-token-production (blank to cancel)",
                        info=info_txt,
                        allow_empty=True,
                    ),
                    cancel_notice="Cancelled adding account.",
                )
            else:
                print("\n=== Add Account via gf-token-production ===")
                print("1. Log into the Ikariam lobby in your browser.")
                print("2. Open DevTools Console (F12 or Ctrl+Shift+J) and run:")
                print(f"   {DEVTOOLS_GF_TOKEN_SNIPPET}")
                print("3. Paste the token value below.\n")
                cancelled, gf_token = await self._run_cancellable_subtask(
                    prompt_text_async("gf-token-production (blank to cancel): ", allow_empty=True),
                    cancel_notice="Cancelled adding account.",
                )
            if cancelled or not gf_token or not gf_token.strip():
                return []

        login_kwargs: Dict[str, Any] = {}
        if selected_indices is None:
            proxy = await self._ask_lobby_proxy(email)
            if proxy is None:
                return []
            if proxy or email:  # without the email, blank must not remove the proxy it has
                login_kwargs["proxy"] = proxy

        cancelled, res = await self._run_cancellable_subtask(
            self.client.login_with_token(gf_token, email=email, **login_kwargs),
            cancel_notice="Cancelled adding account.",
        )
        if cancelled or res is None:
            return []
        resolved_email = res.get("email") or ""
        accounts = res.get("accounts") or []
        if not accounts:
            msg = f"No unblocked Ikariam accounts found on lobby '{resolved_email}'."
            if is_interactive_tty():
                await tui_message("No Accounts Found", msg, level="warning")
            else:
                print(msg)
            return []

        if selected_indices is not None:
            picked = [accounts[i] for i in selected_indices if 0 <= i < len(accounts)]
        elif len(accounts) == 1:
            picked = list(accounts)
        else:
            choices = []
            for acc in accounts:
                tag = " [attached]" if acc.get("attached") else ""
                label = (
                    f"{acc['name']} — s{acc['mundo']}-{acc['servidor']} "
                    f"({acc.get('word', '')}){tag}"
                )
                choices.append((acc, label, False))
            picked = await prompt_multi_choice_async(
                f"Select world(s) to attach for {resolved_email}:",
                choices,
                allow_cancel=True,
            )
            if not picked:
                return []

        return await self._attach_selected_worlds(
            resolved_email,
            picked,
            gf_token=gf_token,
            allow_cookie_fallback=allow_cookie_fallback,
            ask_proxy=selected_indices is None,
        )

    async def add_account_from_saved(
        self,
        *,
        email: Optional[str] = None,
        selected_indices: Optional[Sequence[int]] = None,
        allow_cookie_fallback: bool = True,
    ) -> List[Dict[str, Any]]:
        """Flow 3: Attach saved account(s) from disk (~/.ikabot/users/*.json)."""
        saved = await self.client.list_saved_accounts()
        lobbies = saved.get("lobbies") or []
        if not lobbies:
            if is_interactive_tty():
                await tui_message("Saved Accounts", "No saved accounts found on disk.", level="info")
            else:
                print("No saved accounts found on disk.")
            return []

        chosen_lobby: Optional[Dict[str, Any]] = None
        if email is not None:
            target_low = email.strip().lower()
            for lob in lobbies:
                if (lob.get("email") or "").strip().lower() == target_low:
                    chosen_lobby = lob
                    break
            if chosen_lobby is None:
                return []
        elif len(lobbies) == 1:
            chosen_lobby = lobbies[0]
        else:
            lobby_choices = []
            for lob in lobbies:
                em = lob.get("email") or "default_user"
                tok_tag = "lobby token saved" if lob.get("has_lobby_token") else "world cookies only"
                n_saved = len(lob.get("accounts") or [])
                lobby_choices.append((lob, f"{em} ({n_saved} saved world(s), {tok_tag})"))
            chosen_lobby = await prompt_choice_async(
                "Select a saved lobby account:", lobby_choices, allow_cancel=True
            )
            if chosen_lobby is None:
                return []

        lob_email = chosen_lobby.get("email") or ""
        if selected_indices is None and chosen_lobby.get("has_lobby_token"):
            proxy = await self._ask_lobby_proxy(lob_email)
            if proxy is None:
                return []
            await self.client.set_lobby_proxy(lob_email, proxy or None)
        world_entries: List[Dict[str, Any]] = []
        if chosen_lobby.get("has_lobby_token"):
            try:
                live = await self.client.list_lobby_accounts(lob_email or "default_user")
                world_entries = live.get("accounts") or []
            except RPCError as exc:
                msg = f"Could not query live lobby accounts ({exc}); falling back to saved disk entries."
                if is_interactive_tty():
                    await tui_message("Lobby Lookup Failed", msg, level="warning")
                else:
                    print(msg)

        if not world_entries:
            for item in chosen_lobby.get("accounts") or []:
                world_entries.append(
                    {
                        "name": item.get("username", ""),
                        "mundo": str(item.get("mundo", "")),
                        "servidor": str(item.get("servidor", "")),
                        "word": f"s{item.get('mundo', '')}-{item.get('servidor', '')}",
                        "attached": bool(item.get("attached")),
                        "account_key": item["account_key"],
                    }
                )

        if not world_entries:
            msg = f"No worlds found for '{lob_email or 'default_user'}'."
            if is_interactive_tty():
                await tui_message("No Worlds Found", msg, level="warning")
            else:
                print(msg)
            return []

        if selected_indices is not None:
            picked = [world_entries[i] for i in selected_indices if 0 <= i < len(world_entries)]
        elif len(world_entries) == 1:
            picked = list(world_entries)
        else:
            choices = []
            for acc in world_entries:
                tag = " [attached]" if acc.get("attached") else ""
                label = f"{acc['name']} — s{acc['mundo']}-{acc['servidor']} ({acc.get('word', '')}){tag}"
                choices.append((acc, label, False))
            picked = await prompt_multi_choice_async(
                f"Select world(s) to attach for {lob_email or 'default_user'}:",
                choices,
                allow_cancel=True,
            )
            if not picked:
                return []

        return await self._attach_selected_worlds(
            lob_email,
            picked,
            allow_cookie_fallback=allow_cookie_fallback,
            ask_proxy=selected_indices is None,
        )

    async def add_account_with_credentials(
        self,
        *,
        email: Optional[str] = None,
        password: Optional[str] = None,
        selected_indices: Optional[Sequence[int]] = None,
        allow_cookie_fallback: bool = True,
    ) -> List[Dict[str, Any]]:
        """Flow 1: Interactive Email & Password login -> save token -> attach world(s)."""
        cancelled, pair = await self._run_cancellable_subtask(
            self._login_with_password(email, password, ask_proxy=selected_indices is None),
            cancel_notice="Cancelled adding account.",
        )
        if cancelled or not pair:
            return []

        login_result, res = pair
        gf_token = login_result["gf_token"]
        resolved_email = res.get("email") or login_result["email"]
        accounts = res.get("accounts") or []
        if not accounts:
            msg = f"No unblocked Ikariam accounts found on lobby '{resolved_email}'."
            if is_interactive_tty():
                await tui_message("No Accounts Found", msg, level="warning")
            else:
                print(msg)
            return []

        if selected_indices is not None:
            picked = [accounts[i] for i in selected_indices if 0 <= i < len(accounts)]
        elif len(accounts) == 1:
            picked = list(accounts)
        else:
            choices = []
            for acc in accounts:
                tag = " [attached]" if acc.get("attached") else ""
                label = (
                    f"{acc['name']} — s{acc['mundo']}-{acc['servidor']} "
                    f"({acc.get('word', '')}){tag}"
                )
                choices.append((acc, label, False))
            picked = await prompt_multi_choice_async(
                f"Select world(s) to attach for {resolved_email}:",
                choices,
                allow_cancel=True,
            )
            if not picked:
                return []

        return await self._attach_selected_worlds(
            resolved_email,
            picked,
            gf_token=gf_token,
            metadata=login_result,
            allow_cookie_fallback=allow_cookie_fallback,
            ask_proxy=selected_indices is None,
        )

    async def _saved_accounts(self) -> List[Tuple[AccountKey, str, Dict[str, Any]]]:
        """(account key, label, saved entry) of every account saved on disk, attached or not."""
        lobbies = (await self.client.list_saved_accounts()).get("lobbies") or []
        n_lobbies = sum(1 for lobby in lobbies if lobby.get("accounts"))
        found = []
        for lobby in lobbies:
            for acc in lobby.get("accounts") or []:
                label = format_account_label(acc)
                if n_lobbies > 1:  # the same player can be saved with two emails
                    label += f" ({lobby.get('email') or 'default_user'})"
                found.append((normalize_account_key(acc["account_key"]), label, acc))
        return found

    async def _save_proxy(self, target: Union[AccountKey, str], value: str) -> Optional[str]:
        """Test and save the proxy of an account, or of an email (blank: no proxy).

        Returns the error, if any: an address that does not work is not saved, the one that
        it had stays.
        """
        from ikabot.function.proxyConf import LOBBY_URL, proxy_conf, proxy_error

        is_email = isinstance(target, str)
        conf = proxy_conf(value)
        if conf:
            if is_email:
                name, url = target or "default_user", LOBBY_URL
            else:
                name = f"{target[1]} @ s{target[2]}-{target[3]}"
                url = f"https://s{target[2]}-{target[3]}.ikariam.gameforge.com/"
            render_tui_loading("Proxies", f"Testing the proxy of {name}...")
            error = await proxy_error(url, conf["https"])
            if error:
                return error
        if is_email:
            await self.client.set_lobby_proxy(target, conf)
        else:
            await self.client.set_account_proxy(target, conf)
        return None

    async def _ask_proxies(self, worlds: Sequence[Dict[str, Any]]) -> bool:
        """Ask for the proxy of the accounts that are about to be attached.

        It is saved before attaching, so that not even their first request to the game goes
        without it. Returns False if the user cancelled.
        """
        from ikabot.function.proxyConf import PROXY_HELP, invalid_proxy_url

        saved = {ak: acc["proxy"] for ak, _, acc in await self._saved_accounts()}
        accounts = {
            normalize_account_key(w["account_key"]): f"{w['name']} @ s{w['mundo']}-{w['servidor']}"
            for w in worlds
        }
        values = {ak: proxy_url(saved.get(ak)) for ak in accounts}
        info = PROXY_HELP
        while True:
            form = await tui_form(
                "Proxy of each account",
                [
                    Field(str(i), label, default=values[ak], allow_empty=True, validator=invalid_proxy_url)
                    for i, (ak, label) in enumerate(accounts.items())
                ],
                info=info,
                submit_label="Attach",
            )
            if form is None:
                return False
            values = {ak: str(form[str(i)] or "").strip() for i, ak in enumerate(accounts)}
            errors = []
            for ak, label in accounts.items():
                if values[ak] == proxy_url(saved.get(ak)) == "":
                    continue
                error = await self._save_proxy(ak, values[ak])
                if error:
                    errors.append(f"{label}: the proxy does not work ({error})")
            if not errors:
                return True
            info = "\n".join([*errors, "", PROXY_HELP])

    async def proxies_flow(self) -> None:
        """List the saved emails and accounts with their proxies and change them, attached or not."""
        from ikabot.function.proxyConf import LOBBY_PROXY_HELP, PROXY_HELP, invalid_proxy_url

        title = "Proxies"
        result = ""
        chosen: Any = self.state.active_account_key
        while True:
            accounts: List[Tuple[Any, str, Dict[str, Any]]] = []
            for lobby in (await self.client.list_saved_accounts()).get("lobbies") or []:
                email = lobby.get("email") or ""
                accounts.append((email, f"{email or 'default_user'} (lobby)", lobby))
                for acc in lobby.get("accounts") or []:
                    ak = normalize_account_key(acc["account_key"])
                    accounts.append((ak, "  " + format_account_label(acc), acc))
            if not accounts:
                await tui_message(title, "There are no saved accounts yet. Add one first.", level="info")
                return
            width = max(len(label) for _, label, _ in accounts)
            keys = [key for key, _, _ in accounts]
            lobby_proxy = {}
            shown = []
            for key, _, acc in accounts:
                if isinstance(key, str):
                    lobby_proxy = acc["proxy"]
                own = bool(proxy_url(acc["proxy"]))
                inherited = not own and bool(proxy_url(lobby_proxy))
                shown.append("the one of the lobby" if inherited else format_proxy_label(acc["proxy"]))
            chosen = await tui_select(
                title,
                [
                    (key, f"{label:<{width}}  {proxy}")
                    for (key, label, _), proxy in zip(accounts, shown)
                ],
                subtitle="Choose a lobby or an account to set, change or remove its proxy",
                info=result or None,
                default_index=keys.index(chosen) if chosen in keys else 0,
            )
            if chosen is None:
                return
            label, acc = next((lbl.strip(), a) for key, lbl, a in accounts if key == chosen)
            help_text = LOBBY_PROXY_HELP if isinstance(chosen, str) else PROXY_HELP
            value, info = proxy_url(acc["proxy"]), help_text
            while True:
                value = await tui_input(
                    f"Proxy of {label}",
                    "Proxy",
                    info=info,
                    default=value,
                    allow_empty=True,
                    validator=invalid_proxy_url,
                )
                if value is None:
                    result = ""
                    break
                error = await self._save_proxy(chosen, value)
                if error is None:
                    result = f"{label}: " + (
                        "the proxy works and was saved." if value.strip() else "no proxy of its own."
                    )
                    await self.refresh()
                    break
                info = f"The proxy does not work and was not saved: {error}\n\n{help_text}"

    async def add_account_wizard(self) -> List[Dict[str, Any]]:
        """Interactive 3-flow Add Account wizard."""
        try:
            while True:
                flow = await prompt_choice_async(
                    "Add Account — Choose authentication method:",
                    [
                        ("credentials", "Email & Password (supports 2FA / captcha / blackbox)"),
                        ("token", "gf-token-production token only (no password / lobby blackbox needed)"),
                        ("saved", "Saved account on disk (~/.ikabot/users/)"),
                        ("proxies", "Proxies of the saved lobbies and accounts"),
                    ],
                    allow_cancel=True,
                    cancel_label="Cancel",
                )
                if flow != "proxies":
                    break
                await self.proxies_flow()
            if flow is None:
                return []
            if flow == "credentials":
                return await self.add_account_with_credentials()
            if flow == "token":
                return await self.add_account_with_token()
            if flow == "saved":
                return await self.add_account_from_saved()
        except KeyboardInterrupt:
            self.state.notice = "Cancelled adding account."
            return []
        except RPCError as exc:
            if is_interactive_tty():
                await tui_message("Error", str(exc), level="error")
            else:
                print(f"\n{bcolors.RED}[ERROR]{bcolors.ENDC} {exc}")
                await enter_async()
        except Exception as exc:
            if is_interactive_tty():
                await tui_message("Error", str(exc), level="error")
            else:
                print(f"\n{bcolors.RED}[ERROR]{bcolors.ENDC} {exc}")
                await enter_async()
        return []

    async def _login_with_password(
        self, email: Optional[str], password: Optional[str] = None, *, ask_proxy: bool = True
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
        """Email & password login, and save its token. Returns both results, or None."""
        kwargs: Dict[str, Any] = {}
        if ask_proxy:
            if not email:
                email = await tui_input("Email & Password", "Email")
                if not email:
                    return None
            proxy = await self._ask_lobby_proxy(email)
            if proxy is None:
                return None
            kwargs["proxy"] = proxy
        with suspend_tui_screen():
            login_res = await interactive_email_password_login(
                email=email, password=password, **kwargs
            )
        if not login_res:
            return None
        tok_res = await self.client.login_with_token(
            login_res["gf_token"], email=login_res["email"], **kwargs
        )
        return login_res, tok_res

    async def _ask_lobby_proxy(self, email: Optional[str]) -> Optional[Dict[str, str]]:
        """Ask for the proxy of an email before logging in.

        Returns it once it works, ``{}`` for no proxy, or None if the user cancelled.
        """
        from ikabot.function.proxyConf import (
            LOBBY_PROXY_HELP,
            LOBBY_URL,
            invalid_proxy_url,
            proxy_conf,
            proxy_error,
        )

        value = ""
        if email is not None:
            for lobby in (await self.client.list_saved_accounts()).get("lobbies") or []:
                if (lobby.get("email") or "").lower() == email.strip().lower():
                    value = proxy_url(lobby.get("proxy"))
        title = f"Proxy of {email or 'default_user'}" if email is not None else "Proxy of the email"
        info = LOBBY_PROXY_HELP
        while True:
            value = await tui_input(
                title,
                "Proxy",
                info=info,
                default=value,
                allow_empty=True,
                validator=invalid_proxy_url,
            )
            if value is None:
                return None
            conf = proxy_conf(value)
            if conf is None:
                return {}
            render_tui_loading(title, "Testing the proxy...")
            error = await proxy_error(LOBBY_URL, conf["https"])
            if error is None:
                return conf
            info = f"The proxy does not work: {error}\n\n{LOBBY_PROXY_HELP}"

    async def reauth_account(
        self,
        account_key: Any,
        *,
        mode: Optional[str] = None,
        cookie: Optional[str] = None,
        gf_token: Optional[str] = None,
    ) -> bool:
        """Re-authenticate an expired (or active) account without touching other accounts."""
        ak = normalize_account_key(account_key)
        email, username, mundo, servidor = ak
        world_spec = f"s{mundo}-{servidor}"

        try:
            if mode is None:
                mode = await prompt_choice_async(
                    f"Re-authenticate {username} @ {world_spec}:",
                    [
                        ("cookie", "Import browser 'ikariam' cookie"),
                        ("token", "Provide fresh 'gf-token-production' token"),
                        ("credentials", "Re-login with Email & Password"),
                        ("retry", "Retry attach using saved lobby token"),
                    ],
                    allow_cancel=True,
                    cancel_label="Cancel",
                )
                if mode is None:
                    return False

            if mode == "cookie":
                if cookie is None:
                    if is_interactive_tty():
                        cookie_coro = tui_input(
                            f"Re-authenticate {username} @ {world_spec}",
                            f"'ikariam' cookie for {world_spec}",
                            allow_empty=True,
                        )
                    else:
                        cookie_coro = prompt_text_async(
                            f"Paste 'ikariam' cookie for {world_spec}: ", allow_empty=True
                        )
                    cancelled, cookie = await self._run_cancellable_subtask(
                        cookie_coro,
                        cancel_notice="Re-authentication cancelled.",
                    )
                    if cancelled:
                        return False
                if not cookie or not cookie.strip():
                    return False
                cancelled, res = await self._run_cancellable_subtask(
                    self.client.session_import_cookie(ak, cookie.strip()),
                    cancel_notice="Re-authentication cancelled.",
                )
                if cancelled or res is None:
                    return False
                if res.get("ok"):
                    await self.refresh()
                    self.state.notice = f"Re-authenticated {username} @ {world_spec} via cookie."
                    return True
                err_msg = res.get("message", "Cookie rejected.")
                if is_interactive_tty():
                    await tui_message("Re-authentication Failed", err_msg, level="error")
                else:
                    print(f"{bcolors.RED}[ERROR]{bcolors.ENDC} {err_msg}")
                return False

            if mode == "token":
                if gf_token is None:
                    if is_interactive_tty():
                        tok_coro = tui_input(
                            f"Re-authenticate {username} @ {world_spec}",
                            "gf-token-production",
                            info=f"DevTools Console snippet:\n  {DEVTOOLS_GF_TOKEN_SNIPPET}",
                            allow_empty=True,
                        )
                    else:
                        print(f"\nDevTools Console snippet:\n  {DEVTOOLS_GF_TOKEN_SNIPPET}\n")
                        tok_coro = prompt_text_async(
                            "Enter gf-token-production: ", allow_empty=True
                        )
                    cancelled, gf_token = await self._run_cancellable_subtask(
                        tok_coro,
                        cancel_notice="Re-authentication cancelled.",
                    )
                    if cancelled:
                        return False
                if not gf_token or not gf_token.strip():
                    return False

                async def _reauth_tok():
                    login_kwargs: Dict[str, Any] = {}
                    if not email:
                        # the token can be saved under its email: keep the proxy of this one
                        for lobby in (await self.client.list_saved_accounts())["lobbies"]:
                            if not lobby["email"] and lobby["proxy"]["set"]:
                                login_kwargs["proxy"] = lobby["proxy"]["conf"]
                    tok_res = await self.client.login_with_token(
                        gf_token, email=email or None, **login_kwargs
                    )
                    resolved_email = tok_res.get("email") or email
                    await self.client.attach_session(
                        email=resolved_email or None,
                        world=world_spec,
                        server=servidor,
                        player=username,
                        force_refresh=True,
                    )
                    return True

                cancelled, ok = await self._run_cancellable_subtask(
                    _reauth_tok(),
                    cancel_notice="Re-authentication cancelled.",
                )
                if cancelled or not ok:
                    return False
                await self.refresh()
                self.state.notice = f"Re-authenticated {username} @ {world_spec} via token."
                return True

            if mode == "credentials":
                async def _reauth_creds():
                    logged = await self._login_with_password(email or None)
                    if not logged:
                        return False
                    login_res = logged[0]
                    await self.client.attach_session(
                        email=login_res["email"],
                        world=world_spec,
                        server=servidor,
                        player=username,
                        user_agent=login_res.get("user_agent"),
                        locale=login_res.get("locale"),
                        gf_lang=login_res.get("gf_lang"),
                        timezone_id=login_res.get("timezone_id"),
                        force_refresh=True,
                    )
                    return True

                cancelled, ok = await self._run_cancellable_subtask(
                    _reauth_creds(),
                    cancel_notice="Re-authentication cancelled.",
                )
                if cancelled or not ok:
                    return False
                await self.refresh()
                self.state.notice = f"Re-authenticated {username} @ {world_spec}."
                return True

            if mode == "retry":
                cancelled, _ = await self._run_cancellable_subtask(
                    self.client.attach_session(
                        email=email or None,
                        world=world_spec,
                        server=servidor,
                        player=username,
                        force_refresh=True,
                    ),
                    cancel_notice="Re-authentication cancelled.",
                )
                if cancelled:
                    return False
                await self.refresh()
                self.state.notice = f"Re-attached {username} @ {world_spec}."
                return True
        except KeyboardInterrupt:
            self.state.notice = "Re-authentication cancelled."
            return False
        except RPCError as exc:
            if is_interactive_tty():
                await tui_message(
                    "Re-authentication Failed",
                    f"Re-authentication failed: {exc}",
                    level="error",
                )
            else:
                print(f"{bcolors.RED}[ERROR]{bcolors.ENDC} Re-authentication failed: {exc}")
            return False
        return False

    async def account_manager_flow(self, *, startup: bool = False) -> bool:
        """Interactive Account Manager: switch, add, detach, or re-auth accounts.

        Returns True if an account is active (or user stays in TUI), False if user
        cancels out of startup with no accounts attached.
        """
        prev_banner_sess = gui.get_active_session()
        try:
            while True:
                await self.refresh()
                self._sync_active_banner_session()
                sessions = list(self.state.sessions.items())
                if startup and not sessions:
                    attached = await self.add_account_wizard()
                    if attached:
                        return True
                    if is_interactive_tty():
                        retry = await tui_confirm(
                            "No Account Attached",
                            "No account attached. Try adding an account again?",
                            default=True,
                        )
                    else:
                        retry = await prompt_confirm_async(
                            "No account attached. Try adding an account again?",
                            default=True,
                        )
                    if not retry:
                        return False
                    continue

                choices: List[Tuple[Any, str]] = []
                for ak, sess in sessions:
                    marker = " [ACTIVE]" if ak == self.state.active_account_key else ""
                    state_tag = " [EXPIRED]" if sess.get("state") == "expired" else ""
                    tcount = sess.get("task_count", 0)
                    proxy_tag = f" | proxy: {format_proxy_label(sess.get('proxy'))}" if (sess.get("proxy") or {}).get("set") else ""
                    choices.append(
                        (
                            ("select", ak),
                            f"{format_account_label(sess)}{marker}{state_tag} — {tcount} task(s){proxy_tag}",
                        )
                    )
                choices.append((("add", None), "+ Add Account (Email/Password, gf-token, or Saved)"))
                if sessions:
                    choices.append((("detach", None), "- Detach an Account"))
                choices.append((("proxies", None), "Proxies of each account"))
                if self.state.expired_accounts():
                    choices.append((("reauth", None), "! Re-authenticate Expired Account"))

                title = (
                    "Select an attached account (zero re-login) or add a new account:"
                    if startup
                    else "Multi-Account Manager:"
                )
                picked = await prompt_choice_async(
                    title,
                    choices,
                    allow_cancel=True,
                    cancel_label="Exit TUI" if startup else "Back to Dashboard",
                )
                if picked is None:
                    return not startup

                kind, payload = picked
                if kind == "select":
                    self.select_account(payload)
                    return True
                if kind == "add":
                    attached = await self.add_account_wizard()
                    if attached and startup:
                        return True
                elif kind == "proxies":
                    await self.proxies_flow()
                elif kind == "detach":
                    det_choices = [
                        (ak, f"{format_account_label(sess)} ({sess.get('task_count', 0)} task(s))")
                        for ak, sess in sessions
                    ]
                    target_ak = await prompt_choice_async(
                        "Select account to detach:", det_choices, allow_cancel=True
                    )
                    if target_ak is not None:
                        running_n = self.state.running_task_count(target_ak)
                        stop_tasks = False
                        if running_n > 0:
                            if is_interactive_tty():
                                stop_ans = await tui_confirm(
                                    "Detach Account",
                                    f"Stop {running_n} running task(s) for this account too?",
                                    default=False,
                                )
                                stop_tasks = bool(stop_ans)
                            else:
                                stop_tasks = await prompt_confirm_async(
                                    f"Stop {running_n} running task(s) for this account too?",
                                    default=False,
                                )
                        try:
                            await self.detach_account(target_ak, stop_tasks=stop_tasks)
                        except RPCError as exc:
                            if is_interactive_tty():
                                await tui_message("Detach Failed", str(exc), level="error")
                            else:
                                print(f"{bcolors.RED}[ERROR]{bcolors.ENDC} {exc}")
                                await enter_async()
                elif kind == "reauth":
                    expired = self.state.expired_accounts()
                    if len(expired) == 1:
                        await self.reauth_account(expired[0][0])
                    elif expired:
                        ex_choices = [
                            (ak, f"{format_account_label(sess)} ({reason})")
                            for ak, sess, reason in expired
                        ]
                        target_ak = await prompt_choice_async(
                            "Select expired account to re-authenticate:", ex_choices, allow_cancel=True
                        )
                        if target_ak is not None:
                            await self.reauth_account(target_ak)
        except KeyboardInterrupt:
            self.state.notice = "Cancelled."
            return not startup
        finally:
            gui.set_active_session(prev_banner_sess)

    # --- ProxySession & Configurator Host ---

    def make_async_proxy_session(
        self, account_key: Optional[Any] = None
    ) -> AsyncProxySession:
        """Create an AsyncProxySession bound to this TUI's AsyncExecutorClient."""
        ak = (
            normalize_account_key(account_key)
            if account_key is not None
            else self.state.active_account_key
        )
        if ak is None:
            raise RuntimeError("No active account selected.")
        sess_info = self.state.sessions.get(ak) or {"account_key": list(ak)}
        proxy = self.client.proxy_session(
            sess_info,
            word=sess_info.get("word"),
            host=sess_info.get("host"),
        )
        proxy._proxy_info = sess_info.get("proxy")
        return proxy

    def make_sync_proxy_session(
        self, account_key: Optional[Any] = None
    ) -> Tuple[ExecutorClient, SyncProxySession]:
        """Create a sync ExecutorClient + SyncProxySession bound to the same Executor."""
        ak = (
            normalize_account_key(account_key)
            if account_key is not None
            else self.state.active_account_key
        )
        if ak is None:
            raise RuntimeError("No active account selected.")
        sess_info = self.state.sessions.get(ak) or {"account_key": list(ak)}
        sync_client = ExecutorClient(
            data_dir=self.client._data_dir,
            host=self.client._host,
            port=self.client._port,
            authkey=self.client._authkey,
            client_name="tui-configurator",
            auto_start=False,
        )
        sync_client.connect()
        proxy = sync_client.proxy_session(
            sess_info,
            word=sess_info.get("word"),
            host=sess_info.get("host"),
        )
        proxy._proxy_info = sess_info.get("proxy")
        return sync_client, proxy

    async def run_configurator(
        self,
        fn: Callable[..., Any],
        account_key: Optional[Any] = None,
        *,
        predetermined_input: Optional[List[Any]] = None,
        on_blocking: Optional[Callable[[Dict[str, Any]], Any]] = None,
        configure_only: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Run a @configurator (or plain config function) directly with ``event=None``.

        Passes an ``AsyncProxySession`` to native ``async def`` configurators and a
        ``SyncProxySession`` to sync configurators, strips ``"session"``, submits via
        ``start_task``, and watches live progress when ``blocking=True``.
        ``configure_only`` returns the config without starting the task.
        """
        ak = (
            normalize_account_key(account_key)
            if account_key is not None
            else self.state.active_account_key
        )
        if ak is None:
            self.state.notice = "Select or add an account first."
            return None

        sess_info = self.state.sessions.get(ak)
        if sess_info is not None and sess_info.get("state") == "expired":
            self.state.notice = "Active account is expired — press [R] to re-authenticate."
            return None

        is_async_fn = inspect.iscoroutinefunction(fn)
        sync_client: Optional[ExecutorClient] = None
        task_name = getattr(fn, "_task_name", None) or getattr(fn, "__name__", "")
        task_func = _TASK_REGISTRY.get(task_name)
        prepare_in_menu = is_async_fn and getattr(task_func, "prepare_in_menu", False)
        if is_async_fn:
            proxy: Any = self.make_async_proxy_session(ak)
            if prepare_in_menu:
                proxy.rememberPages()
                clear_city_cache(ak)  # the menu may have been open since before a city changed
        else:
            sync_client, proxy = await asyncio.to_thread(self.make_sync_proxy_session, ak)

        prev_banner_sess = gui.get_active_session()
        gui.set_active_session(proxy)
        pred = list(predetermined_input) if predetermined_input is not None else []
        paused_events = False
        if (
            self._connected
            and getattr(self.client, "connected", False)
            and hasattr(self.client, "unsubscribe")
        ):
            try:
                await self.client.unsubscribe()
                paused_events = True
            except Exception:
                paused_events = False
        try:
            is_cfg = bool(getattr(fn, "_is_configurator", False))
            is_native_tui = bool(getattr(fn, "_tui_native", False)) or (
                is_async_fn and is_cfg
            )
            if is_native_tui and get_tui_output() is not None:
                render_tui_loading(getattr(fn, "__name__", "Loading"), "Loading...")

            async def _run_sync_in_thread_suspended():
                # Suspend the persistent alt-screen so legacy CLI configurators
                # write to the primary buffer. If cancelled while the worker thread
                # is still running, wait briefly for a clean unwind before restoring
                # raw-mode Dashboard so both do not fight over stdin simultaneously.
                with suspend_tui_screen():
                    if is_interactive_tty():
                        clear()
                    thread_task = asyncio.create_task(
                        asyncio.to_thread(fn, proxy, None, None, pred)
                    )
                    try:
                        return await thread_task
                    except (asyncio.CancelledError, KeyboardInterrupt):
                        try:
                            await asyncio.wait_for(asyncio.shield(thread_task), timeout=1.0)
                        except asyncio.TimeoutError:
                            logger.warning(
                                "Sync configurator %s still running after cancel; "
                                "restoring TUI screen.",
                                getattr(fn, "__name__", fn),
                            )
                            self.state.notice = (
                                "Action cancelled (background prompt still closing)."
                            )
                        except Exception:
                            pass
                        raise

            async def _invoke_cfg():
                if is_cfg:
                    if is_async_fn:
                        return await fn(proxy, None, None, pred)
                    return await _run_sync_in_thread_suspended()
                if is_async_fn:
                    if is_native_tui:
                        await fn(proxy, None, None, pred)
                    else:
                        with suspend_tui_screen():
                            if is_interactive_tty():
                                clear()
                            await fn(proxy, None, None, pred)
                else:
                    await _run_sync_in_thread_suspended()
                return None

            cancelled, result = await self._run_cancellable_subtask(
                _invoke_cfg(),
                cancel_notice="Action cancelled.",
            )
            if cancelled:
                return None
        except KeyboardInterrupt:
            self.state.notice = "Action cancelled."
            return None
        except RPCError as exc:
            self.state.notice = f"Executor error: {exc}"
            if is_interactive_tty():
                await tui_message("Executor Error", str(exc), level="error")
            else:
                print(f"\n{bcolors.RED}[ERROR]{bcolors.ENDC} {exc}")
                await enter_async()
            return None
        except Exception as exc:
            logger.error(
                "Configurator %s raised an unexpected error",
                getattr(fn, "__name__", fn),
                exc_info=True,
            )
            self.state.notice = f"Error in {getattr(fn, '__name__', 'action')}: {exc}"
            if is_interactive_tty():
                await tui_message(
                    f"Error in {getattr(fn, '__name__', 'action')}",
                    str(exc),
                    level="error",
                )
            else:
                print(f"\n{bcolors.RED}[ERROR]{bcolors.ENDC} {exc}")
                await enter_async()
            return None
        finally:
            gui.set_active_session(prev_banner_sess)
            if sync_client is not None:
                await asyncio.to_thread(sync_client.close)
            if paused_events:
                try:
                    if getattr(self.client, "connected", False) and hasattr(self.client, "subscribe"):
                        await self.client.subscribe(include_logs=False)
                except Exception:
                    logger.debug("Failed to re-subscribe push events after configurator", exc_info=True)
                try:
                    if getattr(self.client, "connected", False):
                        await self.refresh()
                except Exception:
                    logger.debug("Failed to refresh state after configurator", exc_info=True)

        if self.state.executor_stopping:
            return None

        if isinstance(result, list):
            configs = [c for c in result if isinstance(c, dict)]
        elif isinstance(result, dict):
            configs = [result]
        else:
            configs = []

        if not configs:
            if not paused_events:
                await self.refresh()
            return None

        if configure_only:
            return {k: v for k, v in configs[0].items() if k != "session"}

        if get_tui_output() is not None:
            loading_msg = (
                f"Starting {len(configs)} {task_name} tasks..."
                if len(configs) > 1
                else f"Starting {task_name}..."
            )
            render_tui_loading(task_name, loading_msg)

        started_list: List[Dict[str, Any]] = []
        errors: List[str] = []
        for cfg in configs:
            clean_config = {k: v for k, v in cfg.items() if k != "session"}
            start_options: Dict[str, Any] = {}
            try:
                if prepare_in_menu:
                    clean_config = validate_task_config(task_name, task_func, clean_config)
                    new_config = await task_func.prepare(proxy, **clean_config)
                    if new_config is not None:
                        clean_config = new_config
                    start_options["prepared"] = True
                started_item = await self.client.start_task(
                    task=task_name,
                    config=clean_config,
                    account_key=ak,
                    **start_options,
                )
                started_list.append(started_item)
            except (RPCError, ValueError) as exc:
                errors.append(str(exc))
            except Exception as exc:
                logger.error("Failed to prepare %s", task_name, exc_info=True)
                errors.append("{}: {}".format(type(exc).__name__, exc))

        if not started_list:
            err_text = "; ".join(errors)
            self.state.notice = f"Failed to start {task_name}: {err_text}"
            if is_interactive_tty():
                await tui_message(
                    f"Failed to start {task_name}", err_text, level="error"
                )
            else:
                print(f"\n{bcolors.RED}[ERROR]{bcolors.ENDC} Failed to start {task_name}: {err_text}")
                await enter_async()
            return None

        if errors:
            err_text = "; ".join(errors)
            if is_interactive_tty():
                await tui_message(
                    f"Some {task_name} tasks failed to start",
                    f"Started {len(started_list)} of {len(configs)} task(s).\nErrors: {err_text}",
                    level="warning",
                )
            else:
                print(f"\n{bcolors.WARNING}[WARNING]{bcolors.ENDC} Started {len(started_list)} of {len(configs)} {task_name} task(s). Errors: {err_text}")
                await enter_async()

        if len(started_list) == 1:
            started = started_list[0]
            self.state.notice = (
                f"Started task #{started['task_id']} ({started['task']})"
                + (f" ({len(errors)} failed)" if errors else "")
            )

            if getattr(fn, "_blocking", False):
                if on_blocking is not None:
                    res_cb = on_blocking(started)
                    if inspect.isawaitable(res_cb):
                        await res_cb
                else:
                    outcome = await self.watch_blocking_task(
                        int(started["task_id"]), started["task"]
                    )
                    if outcome == "detached":
                        self.state.notice = (
                            f"Detached from task #{started['task_id']} ({started['task']}); "
                            "still running in Executor."
                        )
                    elif outcome == "cancelled":
                        self.state.notice = f"Cancelled task #{started['task_id']} ({started['task']})."
                    elif outcome == "failed":
                        self.state.notice = f"Task #{started['task_id']} ({started['task']}) failed."
                    else:
                        self.state.notice = f"Task #{started['task_id']} ({started['task']}) finished."

            await self.refresh()
            return started

        ids_str = ", ".join(f"#{s['task_id']}" for s in started_list)
        self.state.notice = (
            f"Started {len(started_list)} {task_name} tasks ({ids_str})"
            + (f" ({len(errors)} failed)" if errors else "")
        )
        await self.refresh()
        return dict(started_list[0], tasks=started_list)

    async def watch_blocking_task(
        self,
        task_id: int,
        action: str = "",
        *,
        detach_event: Optional[asyncio.Event] = None,
        cancel_event: Optional[asyncio.Event] = None,
        input: Any = None,
        output: Any = None,
    ) -> str:
        """Watch live progress events for a ``blocking=True`` task.

        Allows detaching (``[d]`` or ``detach_event``) leaving the task running in
        the Executor, or cancelling (``[Ctrl+C]`` or ``cancel_event``) via ``stop_task``.
        """
        tid = int(task_id)
        updated_ev = asyncio.Event()
        self._task_waiters.setdefault(tid, []).append(updated_ev)
        started_at = time.monotonic()

        try:
            use_ptk = (
                (is_interactive_tty() or (input is not None and output is not None))
                and detach_event is None
                and cancel_event is None
            )

            # Fetch initial snapshot in case the task already reached a terminal state
            try:
                snap = (await self.client.get_task(tid)).get("task")
                if isinstance(snap, dict):
                    self.state.tasks[tid] = snap
                    if snap.get("state") in TERMINAL_TASK_STATES:
                        state = str(snap["state"])
                        task_label = action or snap.get("action", "")
                        status_txt = str(snap.get("status", ""))
                        err_txt = snap.get("error")
                        if use_ptk:
                            body = status_txt
                            if err_txt:
                                body = f"{body}\nError: {err_txt}" if body else f"Error: {err_txt}"
                            lvl = "error" if state == "failed" else ("warning" if state == "cancelled" else "success")
                            await tui_message(
                                f"Task #{tid} ({task_label}) {state}",
                                body,
                                level=lvl,
                                wait_enter=(input is None and output is None),
                                input=input,
                                output=output,
                            )
                        else:
                            print(f"\nTask #{tid} ({task_label}) {state}: {status_txt}")
                            if err_txt:
                                print(f"{bcolors.RED}Error:{bcolors.ENDC} {err_txt}")
                        return state
            except RPCError:
                pass

            # Programmatic / non-TTY watcher mode
            if not use_ptk:
                while True:
                    rec = self.state.tasks.get(tid) or {}
                    cur_state = rec.get("state")
                    if cur_state in TERMINAL_TASK_STATES:
                        return str(cur_state)
                    if detach_event is not None and detach_event.is_set():
                        return "detached"
                    if cancel_event is not None and cancel_event.is_set():
                        try:
                            await self.client.stop_task(task_id=tid)
                        except RPCError as exc:
                            self.state.notice = f"Failed to cancel task #{tid}: {exc}"
                        return "cancelled"

                    updated_ev.clear()
                    wait_tasks = [asyncio.create_task(updated_ev.wait())]
                    if detach_event is not None:
                        wait_tasks.append(asyncio.create_task(detach_event.wait()))
                    if cancel_event is not None:
                        wait_tasks.append(asyncio.create_task(cancel_event.wait()))
                    try:
                        await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_COMPLETED, timeout=1.0)
                    finally:
                        for wt in wait_tasks:
                            if not wt.done():
                                wt.cancel()
                        await asyncio.gather(*wait_tasks, return_exceptions=True)

            # Interactive prompt_toolkit live progress watcher
            from prompt_toolkit.application import Application
            from prompt_toolkit.key_binding import KeyBindings
            from prompt_toolkit.layout import HSplit, Layout, Window
            from prompt_toolkit.layout.controls import FormattedTextControl
            from prompt_toolkit.styles import Style

            outcome_holder = {"result": None}

            def _render_header():
                rec = self.state.tasks.get(tid) or {}
                task_label = action or rec.get("action", "")
                return [("class:status", _format_header_bar(f"Task #{tid}: {task_label}"))]

            def _render():
                rec = self.state.tasks.get(tid) or {}
                elapsed = int(time.monotonic() - started_at)
                status = rec.get("status", "running...")
                state = rec.get("state", "running")
                err = rec.get("error")
                lines = [
                    ("", "\n"),
                    ("class:title", f" Running blocking task #{tid}: {action or rec.get('action', '')}\n\n"),
                    ("", f"   State:   {state}\n"),
                    ("", f"   Status:  {status}\n"),
                    ("", f"   Elapsed: {elapsed}s\n"),
                ]
                if err:
                    lines.append(("class:error", f"   Error:   {err}\n"))
                return lines

            def _render_footer():
                return [
                    (
                        "class:footer",
                        " [d] Detach (keep running in Executor) | [Ctrl+C] Cancel task ",
                    )
                ]

            kb = KeyBindings()

            @kb.add("d")
            def _detach(event):
                outcome_holder["result"] = "detached"
                event.app.exit(result="detached")

            @kb.add("c-c")
            def _cancel(event):
                outcome_holder["result"] = "cancel_requested"
                event.app.exit(result="cancel_requested")

            progress_app = Application(
                layout=Layout(
                    HSplit(
                        [
                            Window(FormattedTextControl(_render_header), height=1, style="class:status"),
                            Window(height=1, char="-", style="class:divider"),
                            Window(FormattedTextControl(_render), always_hide_cursor=True),
                            Window(FormattedTextControl(_render_footer), height=1, style="class:footer"),
                        ]
                    )
                ),
                key_bindings=kb,
                style=Style.from_dict(TUI_STYLE),
                full_screen=True,
                input=input,
                output=get_tui_output(output),
            )

            monitor_holder: Dict[str, Optional[asyncio.Task]] = {"task": None}

            async def _auto_finish_monitor():
                try:
                    while True:
                        rec = self.state.tasks.get(tid) or {}
                        cur_state = rec.get("state")
                        if cur_state in TERMINAL_TASK_STATES:
                            outcome_holder["result"] = cur_state
                            if not progress_app.is_running:
                                await asyncio.sleep(0.02)
                                continue
                            try:
                                progress_app.exit(result=cur_state)
                                return
                            except Exception:
                                await asyncio.sleep(0.02)
                                continue
                        if progress_app.is_running:
                            try:
                                progress_app.invalidate()
                            except Exception:
                                pass
                        updated_ev.clear()
                        try:
                            await asyncio.wait_for(updated_ev.wait(), timeout=0.5)
                        except asyncio.TimeoutError:
                            pass
                except asyncio.CancelledError:
                    return

            def _start_monitor():
                if monitor_holder["task"] is None:
                    monitor_holder["task"] = asyncio.create_task(_auto_finish_monitor())

            progress_app.pre_run_callables.append(_start_monitor)

            prev_app = self._active_app
            self._active_app = progress_app
            try:
                res = await progress_app.run_async()
            finally:
                self._active_app = prev_app
                monitor = monitor_holder["task"]
                if monitor is not None and not monitor.done():
                    monitor.cancel()
                    try:
                        await monitor
                    except asyncio.CancelledError:
                        pass

            if res == "cancel_requested":
                try:
                    await self.client.stop_task(task_id=tid)
                except RPCError as exc:
                    self.state.notice = f"Failed to cancel task #{tid}: {exc}"
                return "cancelled"
            if res in TERMINAL_TASK_STATES:
                rec = self.state.tasks.get(tid) or {}
                status_txt = str(rec.get("status", ""))
                err_txt = rec.get("error")
                body = status_txt
                if err_txt:
                    body = f"{body}\nError: {err_txt}" if body else f"Error: {err_txt}"
                lvl = "error" if res == "failed" else ("warning" if res == "cancelled" else "success")
                await tui_message(
                    f"Task #{tid} ({action}) {res}",
                    body,
                    level=lvl,
                    wait_enter=(input is None and output is None),
                    input=input,
                    output=output,
                )
                return str(res)
            return str(res or "detached")
        finally:
            waiters = self._task_waiters.get(tid)
            if waiters and updated_ev in waiters:
                waiters.remove(updated_ev)
                if not waiters:
                    self._task_waiters.pop(tid, None)

    # --- Dashboard Application (prompt_toolkit) ---

    def build_dashboard_app(self, *, input=None, output=None):
        """Construct the interactive prompt_toolkit full-screen dashboard Application."""
        from prompt_toolkit.application import Application
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, Window
        from prompt_toolkit.layout.containers import ScrollOffsets
        from prompt_toolkit.layout.controls import FormattedTextControl
        from prompt_toolkit.layout.dimension import Dimension
        from prompt_toolkit.styles import Style

        selected_id = 1
        number_buf = ""
        app_ref: List[Any] = [None]

        def _render_status():
            return [("class:status", self.state.format_status_bar())]

        def _render_expired():
            msg = self.state.format_expired_banner()
            return [("class:expired", msg)] if msg else []

        def _terminal_size() -> Tuple[int, int]:
            try:
                size = app_ref[0].output.get_size()
                return int(size.rows), int(size.columns)
            except Exception:
                return 24, 80

        def _tasks_table():
            chrome = (
                1  # status
                + (1 if self.state.format_expired_banner() else 0)
                + 1  # divider
                + 1  # divider
                + 1  # help of the selected function
                + 1  # footer
            )
            rows, columns = _terminal_size()
            free = rows - chrome
            # Leave at least 4 rows for menu when terminal is short (e.g. 15x60)
            max_task_rows = max(4, free - 4)
            if not self.state.tasks_expanded:
                # the tasks, 2 rows of header and "(+N more)"; fewer if they would hide the menu
                menu_rows = max(len(c) for c in menu_columns(columns))
                collapsed = min(COLLAPSED_TASKS + 3, max(6, free - menu_rows))
                max_task_rows = min(collapsed, max_task_rows)
            return self.state.format_tasks_table(max_rows=max_task_rows)

        def _render_tasks():
            return [("class:tasks", _tasks_table())]

        def _tasks_height():
            return Dimension.exact(_tasks_table().count("\n") + 1)

        def _render_menu():
            columns = menu_columns(_terminal_size()[1])
            frags: List[Tuple[str, str]] = []
            for row in range(max(len(c) for c in columns)):
                for column in columns:
                    cell = column[row] if row < len(column) else ""
                    if isinstance(cell, str):
                        frags.append(("class:section", f" {cell}".ljust(MENU_COLUMN_WIDTH)))
                        continue
                    selected = cell["id"] == selected_id
                    if selected:
                        frags.append(("[SetCursorPosition]", ""))
                    text = f"{' > ' if selected else '   '}({cell['id']:>2}) {cell['label']}"
                    if "submenu" in cell:
                        text += " ..."
                    frags.append(
                        ("class:selected" if selected else "", text.ljust(MENU_COLUMN_WIDTH))
                    )
                frags.append(("", "\n"))
            frags.pop()
            return frags

        def _render_help():
            item = MENU_ITEMS[selected_id]
            return [("class:section", f" {item['label']}: "), ("", item["help"])]

        def _render_footer():
            jump = f" Jump: {number_buf} |" if number_buf else ""
            expand = "Collapse" if self.state.tasks_expanded else "Expand"
            return [
                (
                    "class:footer",
                    f"{jump} [q] Exit TUI | [Arrows + Enter or #] Run | [e] {expand} Tasks | "
                    "[m] Multi-Account Run | [v] Current/All Tasks | [x] Stop Tasks | [a] Accounts | [s] Switch | "
                    "[R] Re-auth | [r] Refresh ",
                )
            ]

        def _move(step: int = 0, side: int = 0) -> None:
            nonlocal selected_id, number_buf
            number_buf = ""
            columns = menu_columns(_terminal_size()[1])
            # (column, row, id) in reading order
            cells = [
                (c, r, cell["id"])
                for c, column in enumerate(columns)
                for r, cell in enumerate(column)
                if not isinstance(cell, str)
            ]
            pos = next(i for i, cell in enumerate(cells) if cell[2] == selected_id)
            if side:
                target = (cells[pos][0] + side) % len(columns)
                row = cells[pos][1]
                selected_id = min(
                    (c for c in cells if c[0] == target), key=lambda c: abs(c[1] - row)
                )[2]
            else:
                selected_id = cells[(pos + step) % len(cells)][2]

        kb = KeyBindings()

        @kb.add("up")
        @kb.add("k")
        def _up(event):
            _move(step=-1)

        @kb.add("down")
        @kb.add("j")
        def _down(event):
            _move(step=1)

        @kb.add("left")
        @kb.add("h")
        def _left(event):
            _move(side=-1)

        @kb.add("right")
        @kb.add("l")
        def _right(event):
            _move(side=1)

        @kb.add("backspace")
        def _bs(event):
            nonlocal number_buf
            number_buf = number_buf[:-1]

        @kb.add("escape")
        def _esc(event):
            nonlocal number_buf
            number_buf = ""

        for ch in "0123456789":
            @kb.add(ch)
            def _digit(event, d=ch):
                nonlocal selected_id, number_buf
                number_buf = (number_buf + d)[-2:]
                if int(number_buf) in MENU_ITEMS:
                    selected_id = int(number_buf)
                elif len(number_buf) == 2 and int(d) in MENU_ITEMS:
                    number_buf = d
                    selected_id = int(d)

        @kb.add("enter")
        def _enter(event):
            nonlocal number_buf
            number_buf = ""
            event.app.exit(result=("menu", MENU_ITEMS[selected_id]))

        @kb.add("v")
        def _toggle_view(event):
            self.toggle_view_mode()
            event.app.invalidate()

        @kb.add("e")
        def _toggle_expanded(event):
            self.state.tasks_expanded = not self.state.tasks_expanded

        @kb.add("r")
        def _refresh(event):
            task_ref = asyncio.create_task(
                self._safe_refresh(), name="ikabot-tui-manual-refresh"
            )
            self._bg_tasks.add(task_ref)
            task_ref.add_done_callback(self._bg_tasks.discard)

        @kb.add("a")
        def _accounts(event):
            event.app.exit(result=("accounts", None))

        @kb.add("s")
        def _switch(event):
            event.app.exit(result=("switch", None))

        @kb.add("m")
        def _multi_account(event):
            event.app.exit(result=("multi_account", None))

        @kb.add("x")
        def _stop_task(event):
            event.app.exit(result=("stop_task", None))

        @kb.add("R")
        def _reauth(event):
            event.app.exit(result=("reauth", None))

        @kb.add("q")
        @kb.add("Q")
        @kb.add("c-c")
        def _quit(event):
            event.app.exit(result=("quit", None))

        layout = Layout(
            HSplit(
                [
                    Window(FormattedTextControl(_render_status), height=1, style="class:status"),
                    ConditionalContainer(
                        Window(FormattedTextControl(_render_expired), height=1, style="class:expired"),
                        filter=Condition(lambda: bool(self.state.format_expired_banner())),
                    ),
                    Window(
                        FormattedTextControl(_render_tasks),
                        height=_tasks_height,
                        dont_extend_height=True,
                    ),
                    Window(height=1, char="-", style="class:divider"),
                    Window(
                        FormattedTextControl(_render_menu),
                        always_hide_cursor=True,
                        # keeps the name of the group in sight when the menu scrolls
                        scroll_offsets=ScrollOffsets(top=1, bottom=1),
                    ),
                    Window(height=1, char="-", style="class:divider"),
                    Window(FormattedTextControl(_render_help), height=1),
                    Window(FormattedTextControl(_render_footer), height=1, style="class:footer"),
                ]
            )
        )

        style = Style.from_dict(TUI_STYLE)

        app = Application(
            layout=layout,
            key_bindings=kb,
            style=style,
            full_screen=True,
            input=input,
            output=get_tui_output(output),
        )
        app_ref[0] = app
        return app

    async def _resolve_menu_selection(self, item: Dict[str, Any]) -> Optional[Callable[..., Any]]:
        current = item
        try:
            while "submenu" in current:
                sub_choices = [(sub, sub["label"]) for sub in current["submenu"]]
                picked = await prompt_choice_async(
                    current["label"],
                    sub_choices,
                    allow_cancel=True,
                    cancel_label="Back",
                )
                if picked is None:
                    return None
                current = picked
        except KeyboardInterrupt:
            self.state.notice = "Action cancelled."
            return None
        target = current.get("target")
        if not target:
            return None
        mod_path, attr_name = target
        return _load_callable(mod_path, attr_name)

    async def _quick_switch_flow(self) -> None:
        sessions = list(self.state.sessions.items())
        if len(sessions) <= 1:
            await self.account_manager_flow(startup=False)
            return
        choices = [
            (
                ak,
                f"{format_account_label(sess)}"
                + (" [ACTIVE]" if ak == self.state.active_account_key else "")
                + (" [EXPIRED]" if sess.get("state") == "expired" else ""),
            )
            for ak, sess in sessions
        ]
        try:
            picked = await prompt_choice_async(
                "Switch Active Account (zero re-login):", choices, allow_cancel=True
            )
        except KeyboardInterrupt:
            return
        if picked is not None:
            self.select_account(picked)

    async def _quick_stop_task_flow(self) -> None:
        """Stop the marked tasks, or the highlighted one. The screen stays open until the user leaves it."""
        title = "Stop Tasks"
        outcome = None
        while not self.state.executor_stopping:
            await self.refresh()
            tasks = self.state.visible_tasks(include_finished=False)
            if not tasks:
                if outcome is None:
                    self.state.notice = "No running tasks to stop."
                else:
                    await tui_message(title, f"{outcome}\n\nThere are no tasks left in this list.")
                return
            choices: List[Tuple[int, str]] = []
            for t in tasks:
                ak = t.get("account_key") or ["", "", "", ""]
                acct_tag = f" [{ak[1]}@s{ak[2]}-{ak[3]}]" if len(ak) == 4 else ""
                choices.append(
                    (int(t["task_id"]), f"#{t['task_id']} {t['action']}{acct_tag} — {t.get('status', '')}")
                )
            picked = await tui_multi_select(
                title,
                choices,
                subtitle="Press [Enter] to stop the highlighted task, or mark several with [Space] first",
                info=outcome,
                require_one=True,
                confirm_label="Stop",
            )
            if picked is None or self.state.executor_stopping:
                return
            render_tui_loading(title, f"Stopping {len(picked)} task(s)...")
            results = await asyncio.gather(
                *(self.client.stop_task(task_id=tid) for tid in picked), return_exceptions=True
            )
            stopped, lines = [], []
            for tid, res in zip(picked, results):
                if isinstance(res, RPCError):
                    lines.append(f"Failed to stop task #{tid}: {res}")
                elif isinstance(res, BaseException):
                    raise res
                elif res.get("stopped"):
                    stopped.append(f"#{tid}")
                else:
                    lines.append(f"Task #{tid} was already finished.")
            if stopped:
                lines.insert(0, f"Stopped {len(stopped)} task(s): {', '.join(stopped)}")
            outcome = "\n".join(lines)

    async def _multi_account_flow(self) -> None:
        """Pick some accounts and a function, and start its task in all of them."""
        title = "Multi-Account Run"
        expired = {ak for ak, _, _ in self.state.expired_accounts()}
        labels = {
            ak: format_account_label(sess)
            for ak, sess in self.state.sessions.items()
            if ak not in expired
        }
        if len(labels) < 2:
            await tui_message(
                title,
                "This needs at least two active accounts. Press [a] in the main menu to add another one.",
                level="warning",
            )
            return

        functions = {name: (label, fn) for label, name, fn in background_functions()}
        # first the ones that are set up only once
        names = [n for n in SAME_CONFIG_TASKS if n in functions]
        names += [n for n in functions if n not in SAME_CONFIG_TASKS]
        choices = [
            (n, functions[n][0] + ("  [set up once for all]" if n in SAME_CONFIG_TASKS else ""))
            for n in names
        ]
        choices.append((CUSTOM_MODULE, "Custom module ..."))

        accounts: List[AccountKey] = []
        name = module = None
        while name is None:
            picked = await prompt_multi_choice_async(
                title,
                [(ak, label, ak in accounts) for ak, label in labels.items()],
                subtitle="Choose the accounts with [Space], then press [Enter]",
            )
            if not picked:
                return
            accounts = picked
            name = await prompt_choice_async(
                title,
                choices,
                subtitle=f"Choose what to run in the {len(accounts)} account(s). "
                "The ones without a mark are set up in each account, one after another.",
            )
            if name == CUSTOM_MODULE:
                module = await self._choose_custom_module(accounts[0])
                if module is None:
                    name = None

        if module is not None:
            label = os.path.splitext(os.path.basename(module))[0]
            results = await self._start_custom_module(module, label, accounts, labels)
        else:
            label, fn = functions[name]
            if name in SAME_CONFIG_TASKS:
                results = await self._start_with_same_config(name, fn, accounts)
            else:
                results = await self._start_one_by_one(fn, accounts, labels)
        if not results or self.state.executor_stopping:
            return
        started = sum(1 for ok, _ in results.values() if ok)
        await tui_message(
            label,
            f"Started in {started} of {len(accounts)} account(s):\n\n"
            + "\n".join(f"  {labels[ak]}: {text}" for ak, (_, text) in results.items()),
            level="success" if started == len(accounts) else "warning",
        )

    async def _start_with_same_config(
        self, name: str, fn: Callable[..., Any], accounts: List[AccountKey]
    ) -> Dict[AccountKey, Tuple[bool, str]]:
        """Ask for the config once and start the task in every account that does not run it yet."""
        await self.refresh()
        running = {
            normalize_account_key(rec["account_key"]): tid
            for tid, rec in self.state.tasks.items()
            if rec.get("state") == "running" and rec.get("action") == name and rec.get("account_key")
        }
        results: Dict[AccountKey, Tuple[bool, str]] = {
            ak: (False, f"already running (task #{running[ak]})") for ak in accounts if ak in running
        }
        pending = [ak for ak in accounts if ak not in running]
        own_settings = SAME_CONFIG_TASKS[name]
        task_config: Optional[Dict[str, Any]] = {}
        if pending and own_settings is not None:
            task_config = await self.run_configurator(fn, pending[0], configure_only=True)
            if task_config is None:
                return {}
            task_config = {k: v for k, v in task_config.items() if k not in own_settings}

        for i, ak in enumerate(pending, start=1):
            render_tui_loading(name, f"Starting {name} ({i} of {len(pending)})...")
            try:
                # without "prepared": the Executor checks the config with each account
                task = await self.client.start_task(task=name, config=task_config, account_key=ak)
                results[ak] = (True, f"task #{task['task_id']}")
            except (RPCError, ValueError) as exc:
                results[ak] = (False, f"not started: {exc}")
        await self.refresh()
        return {ak: results[ak] for ak in accounts}

    async def _start_one_by_one(
        self,
        fn: Callable[..., Any],
        accounts: List[AccountKey],
        labels: Dict[AccountKey, str],
    ) -> Dict[AccountKey, Tuple[bool, str]]:
        """Open the function in each account, one after another."""
        results = {ak: (False, "not started") for ak in accounts}
        for i, ak in enumerate(accounts):
            # do not wait here for the tasks that the menu normally follows until they end
            task = await self.run_configurator(fn, ak, on_blocking=lambda _started: None)
            if self.state.executor_stopping:
                break
            if task is not None:
                ids = [t["task_id"] for t in task.get("tasks", [task])]
                results[ak] = (True, ", ".join(f"task #{tid}" for tid in ids))
            elif i + 1 < len(accounts) and not await self._continue_with_next(
                labels[ak], labels[accounts[i + 1]]
            ):
                break
        return results

    async def _continue_with_next(self, label: str, next_label: str) -> bool:
        return bool(
            await tui_confirm(
                "Multi-Account Run",
                f"Nothing was started in {label}.\nContinue with {next_label}?",
                yes_label="Continue",
                no_label="Stop here",
            )
        )

    async def _choose_custom_module(self, account_key: AccountKey) -> Optional[str]:
        """Path of one of the modules saved in "Load custom module"."""
        data = await self.make_async_proxy_session(account_key).getSessionData()
        saved = (data.get("shared") or {}).get("customModules") or []
        modules = [path for path in saved if os.path.exists(path)]
        if not modules:
            await tui_message(
                "Multi-Account Run",
                "There are no custom modules. Add them first in Options > Load custom module.",
                level="warning",
            )
            return None
        return await prompt_choice_async(
            "Multi-Account Run",
            [(path, f"{os.path.basename(path)} ({path})") for path in modules],
            subtitle="Choose the custom module",
        )

    async def _start_custom_module(
        self,
        path: str,
        name: str,
        accounts: List[AccountKey],
        labels: Dict[AccountKey, str],
    ) -> Dict[AccountKey, Tuple[bool, str]]:
        """Open the module in the first account and offer to start it with the same options in
        the others. The modules without a ``@task`` can only be opened in each account."""
        started: Dict[str, Any] = {}

        async def run_module(session, _event, _stdin_fd, _predetermined_input):
            started.update(await run_custom_module_async(session, path, name=name))

        run_module.__name__ = name
        run_module._tui_native = True  # it hides the menu itself when the module needs it

        results = {ak: (False, "not started") for ak in accounts}
        request = None
        asked = False
        for i, ak in enumerate(accounts):
            rest = accounts[i + 1 :]
            if request is not None:
                render_tui_loading(name, f"Starting {name} ({i + 1} of {len(accounts)})...")
                try:
                    task = await self.client.start_task(account_key=ak, **request)
                    results[ak] = (True, f"task #{task['task_id']}")
                except (RPCError, ValueError) as exc:
                    results[ak] = (False, f"not started: {exc}")
                continue

            started.clear()
            await self.run_configurator(run_module, ak)
            if self.state.executor_stopping:
                break
            if started.get("task_id") is None:
                if rest and not await self._continue_with_next(labels[ak], labels[rest[0]]):
                    break
                continue
            results[ak] = (True, f"task #{started['task_id']}")
            if rest and not asked and started.get("request"):
                asked = True
                same = await self._ask_same_options(name, started["request"]["config"], ak, rest, labels)
                if same is None:
                    break
                if same:
                    request = started["request"]
        await self.refresh()
        return results

    async def _ask_same_options(
        self,
        name: str,
        options: Dict[str, Any],
        first: AccountKey,
        others: List[AccountKey],
        labels: Dict[AccountKey, str],
    ) -> Optional[bool]:
        """Use the options of the first account in the others? None: do not start it in them."""
        await self.refresh()
        running = {
            normalize_account_key(rec["account_key"])
            for rec in self.state.tasks.values()
            if rec.get("state") == "running" and rec.get("action") in (name, f"lcm_{name}") and rec.get("account_key")
        }
        lines = [f"Started in {labels[first]}. Accounts left: {len(others)}"]
        repeated = [labels[ak] for ak in others if ak in running]
        if repeated:
            lines.append(f"Already running it: {', '.join(repeated)}")
        lines.append("Do not repeat the options if they have cities: each account has its own.")
        width = max(40, shutil.get_terminal_size().columns - 4)
        lines += textwrap.wrap(f"Options: {json.dumps(options, ensure_ascii=False)}", width)[:5]
        return await tui_select(
            name,
            [
                (False, "Set it up in each account"),
                (True, "Start it with the same options in all of them"),
            ],
            subtitle="How to start it in the other accounts",
            info="\n".join(lines),
            cancel_label="Do not start it in the others",
        )

    async def _close_ikabot_flow(self) -> bool:
        """Ask, then stop the Executor with every account and task. True if it was stopped."""
        await self.refresh()
        n_tasks = self.state.running_task_count()
        lines = [
            "This stops the background Executor, not only this menu.",
            "",
            f"Running tasks that will be stopped: {n_tasks}",
            f"Accounts that will be closed: {len(self.state.sessions)}",
        ]
        for ak, sess in self.state.sessions.items():
            lines.append(
                f"  - {format_account_label(sess)}: {self.state.running_task_count(ak)} task(s)"
            )
        lines += [
            "",
            "Other open Ikabot menus are closed too. The tasks do not start again on their own",
            "the next time you open Ikabot. To close only this menu, go back and press [q].",
        ]
        sure = await tui_confirm(
            "Close Ikabot completely",
            "\n".join(lines),
            default=False,
            yes_label="Close everything",
            no_label="Go back",
        )
        if not sure:
            return False

        render_tui_loading("Close Ikabot completely", "Stopping all tasks and accounts...")
        await self.client.shutdown()
        self.state.executor_stopping = True
        return True

    def _sync_active_banner_session(self) -> None:
        """Bind a lightweight summary of the active account onto ``gui`` so
        submenus and Account Manager dialogs display the active account in their
        shared top header bar.
        """
        active = self.state.active_session()
        if active is None:
            gui.set_active_session(None)
            return
        gui.set_active_session(
            SimpleNamespace(
                username=active.get("username") or "",
                mundo=active.get("mundo"),
                servidor=active.get("servidor") or "",
                word=active.get("word") or "",
                _proxy_info=active.get("proxy"),
            )
        )

    async def run(self) -> None:
        """Run the interactive multi-account TUI loop."""
        prev_banner_sess = gui.get_active_session()
        try:
            with tui_screen_session():
                render_tui_loading("Connecting", "Connecting to Ikabot Executor...")
                await self.connect()
                # Startup: if >1 active accounts or 0 active accounts, show Account Manager;
                # if exactly 1 active account is already attached, attach immediately with zero re-login!
                if len(self.state.sessions) != 1:
                    self._sync_active_banner_session()
                    ok = await self.account_manager_flow(startup=True)
                    if not ok:
                        return
                else:
                    only_ak = next(iter(self.state.sessions))
                    self.select_account(only_ak)

                while True:
                    if self.state.executor_stopping:
                        break
                    if self.state.active_account_key is None and not self.state.sessions:
                        self._sync_active_banner_session()
                        ok = await self.account_manager_flow(startup=True)
                        if not ok:
                            break

                    self._sync_active_banner_session()
                    app = self.build_dashboard_app()
                    self._active_app = app
                    try:
                        result = await app.run_async()
                    finally:
                        self._active_app = None

                    if not result:
                        break
                    cmd, payload = result

                    if cmd == "quit":
                        break
                    try:
                        if cmd == "accounts":
                            await self.account_manager_flow(startup=False)
                        elif cmd == "switch":
                            await self._quick_switch_flow()
                        elif cmd == "multi_account":
                            await self._multi_account_flow()
                        elif cmd == "stop_task":
                            await self._quick_stop_task_flow()
                        elif cmd == "reauth":
                            expired = self.state.expired_accounts()
                            target_ak = None
                            if self.state.active_account_key in {ak for ak, _, _ in expired}:
                                target_ak = self.state.active_account_key
                            elif expired:
                                target_ak = expired[0][0]
                            elif self.state.active_account_key is not None:
                                target_ak = self.state.active_account_key
                            if target_ak is not None:
                                await self.reauth_account(target_ak)
                        elif cmd == "menu" and payload.get("command") == "close_ikabot":
                            if await self._close_ikabot_flow():
                                break
                        elif cmd == "menu" and payload.get("command") == "proxies":
                            await self.proxies_flow()
                        elif cmd == "menu":
                            fn = await self._resolve_menu_selection(payload)
                            if fn is not None:
                                await self.run_configurator(fn)
                    except KeyboardInterrupt:
                        self.state.notice = "Action cancelled."
                    except RPCError as exc:
                        self.state.notice = f"Executor error: {exc}"
        finally:
            gui.set_active_session(prev_banner_sess)
            running_count = self.state.running_task_count()
            exec_pid = self.state.executor_pid
            await self.close()
            if self.state.executor_stopping:
                deadline = time.monotonic() + 15
                while is_pid_alive(exec_pid) and time.monotonic() < deadline:
                    await asyncio.sleep(0.1)
            if not self.state.executor_stopping:
                print(
                    f"Exited Ikabot TUI. Background Executor (PID {exec_pid or '?'}) "
                    f"and {running_count} running task(s) remain active."
                )
            elif is_pid_alive(exec_pid):
                print(
                    f"The Ikabot Executor (PID {exec_pid}) is still stopping. "
                    "Check it with: ikabot executor status"
                )
            else:
                print("Ikabot was closed completely: no accounts or tasks remain active.")


def run_tui(
    *,
    data_dir: Optional[Union[str, os.PathLike]] = None,
    host: Optional[str] = None,
    port: Optional[int] = None,
    authkey: Optional[str] = None,
) -> None:
    """Synchronous entrypoint launching the multi-account prompt_toolkit TUI."""
    tui = IkabotTUI(data_dir=data_dir, host=host, port=port, authkey=authkey)
    try:
        asyncio.run(tui.run())
    except KeyboardInterrupt:
        pass

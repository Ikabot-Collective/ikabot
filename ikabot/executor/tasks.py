#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""TaskManager, TaskRecord, EventBus, and cancellable async/sync task execution."""

import asyncio
from dataclasses import dataclass, field
import importlib
import importlib.util
import inspect
import json
import os
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import psutil

from ikabot.executor.context import (
    AccountKey,
    TaskCancelled,
    current_account_key,
    current_cancel_event,
    current_player,
    current_task_id,
    current_task_manager,
    preparing_config,
)
from ikabot.executor.protocol import (
    is_pid_alive,
    make_event,
    normalize_account_key,
    reap_child_pid,
    session_account_key,
)
from ikabot.helpers.decorators import _TASK_REGISTRY
from ikabot.helpers.logging import getLogger
from ikabot.helpers.sessionStorage import get_global_config_path, read_json_file
from ikabot.web.session import AsyncSession, SyncSessionBridge, parse_world_spec

logger = getLogger(__name__)


@dataclass
class _Subscriber:
    sub_id: str
    queue: asyncio.Queue
    events: Optional[Set[str]] = None
    account_key: Optional[AccountKey] = None
    include_logs: bool = False


class EventBus:
    """In-process pub/sub event bus delivering frozen NDJSON push events to clients."""

    def __init__(self, loop: Optional[asyncio.AbstractEventLoop] = None, max_queue_size: int = 1000):
        self._loop = loop
        self._max_queue_size = max_queue_size
        self._subscribers: Dict[str, _Subscriber] = {}

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(
        self,
        sub_id: str,
        *,
        events: Optional[Iterable[str]] = None,
        account_key: Optional[Any] = None,
        include_logs: bool = False,
    ) -> asyncio.Queue:
        ev_set = set(events) if events is not None else None
        ak = normalize_account_key(account_key) if account_key is not None else None
        existing = self._subscribers.get(sub_id)
        if existing is not None:
            existing.events = ev_set
            existing.account_key = ak
            existing.include_logs = bool(include_logs)
            return existing.queue
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers[sub_id] = _Subscriber(
            sub_id=sub_id,
            queue=q,
            events=ev_set,
            account_key=ak,
            include_logs=bool(include_logs),
        )
        return q

    def unsubscribe(self, sub_id: str) -> None:
        self._subscribers.pop(sub_id, None)

    def _matches(self, sub: _Subscriber, event_name: str, data: Dict[str, Any]) -> bool:
        if event_name == "log_record":
            if not sub.include_logs and not (sub.events is not None and "log_record" in sub.events):
                return False
        elif sub.events is not None and event_name not in sub.events:
            return False

        if sub.account_key is not None:
            ev_ak = data.get("account_key")
            if ev_ak is not None:
                try:
                    if normalize_account_key(ev_ak) != sub.account_key:
                        return False
                except ValueError:
                    return False
        return True

    def emit(self, event_name: str, data: Optional[Dict[str, Any]] = None) -> None:
        payload_data = data if data is not None else {}
        envelope = make_event(event_name, payload_data)
        for sub in list(self._subscribers.values()):
            if not self._matches(sub, event_name, payload_data):
                continue
            try:
                sub.queue.put_nowait(envelope)
            except asyncio.QueueFull:
                try:
                    sub.queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    sub.queue.put_nowait(envelope)
                except asyncio.QueueFull:
                    pass

    def emit_threadsafe(self, event_name: str, data: Optional[Dict[str, Any]] = None) -> None:
        loop = self._loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
                self._loop = loop
            except RuntimeError:
                self.emit(event_name, data)
                return
        if loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
            if running is loop:
                self.emit(event_name, data)
                return
        except RuntimeError:
            pass
        try:
            loop.call_soon_threadsafe(self.emit, event_name, data)
        except RuntimeError:
            pass


@dataclass
class TaskRecord:
    """Canonical task record matching frozen Section 2.4 schema."""

    task_id: int
    action: str
    account_key: AccountKey
    status: str = "started"
    state: str = "running"  # "running" | "finished" | "failed" | "cancelled"
    kind: str = "async"  # "async" | "sync_thread" | "legacy_process"
    date: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    config: Optional[Dict[str, Any]] = None
    info: str = ""
    error: Optional[str] = None
    os_pid: Optional[int] = None
    _asyncio_task: Optional[asyncio.Task] = field(default=None, repr=False, compare=False)
    _cancel_event: Optional[threading.Event] = field(default=None, repr=False, compare=False)
    _cancel_requested: bool = field(default=False, repr=False, compare=False)
    _terminal_emitted: bool = field(default=False, repr=False, compare=False)
    _word: Optional[str] = field(default=None, repr=False, compare=False)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "pid": self.task_id,
            "action": self.action,
            "account_key": list(self.account_key),
            "status": self.status,
            "state": self.state,
            "kind": self.kind,
            "date": self.date,
            "finished_at": self.finished_at,
            "config": self.config,
            "info": self.info,
            "error": self.error,
            "os_pid": self.os_pid,
        }


# ---------------------------------------------------------------------------
# Task resolution & config validation
# ---------------------------------------------------------------------------

def _lookup_registry(task_name: str):
    if task_name in _TASK_REGISTRY:
        return task_name, _TASK_REGISTRY[task_name]
    low = task_name.lower()
    for reg_name, func in _TASK_REGISTRY.items():
        if reg_name.lower() == low:
            return reg_name, func
    return None, None


def _load_module_from_path(filepath: str, module_name: Optional[str] = None):
    if not os.path.isfile(filepath):
        raise ValueError(f"Custom module file not found: {filepath}")
    stem = module_name or os.path.splitext(os.path.basename(filepath))[0]
    spec = importlib.util.spec_from_file_location(stem, filepath)
    if not spec or not spec.loader:
        raise ValueError(f"Unable to load custom module from: {filepath}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def resolve_task(task_name: str, custom_path: Optional[str] = None) -> Tuple[str, Any]:
    """Locate ``(canonical_name, task_func)`` for a ``@task``-decorated module."""
    if not task_name or not str(task_name).strip():
        raise ValueError("Task name cannot be empty.")
    name = str(task_name).strip()
    custom_name = name[4:] if name.lower().startswith("lcm_") else name

    if custom_path:
        before_keys = set(_TASK_REGISTRY.keys())
        _load_module_from_path(custom_path)
        found_name, found_func = _lookup_registry(name)
        if found_func is None and custom_name != name:
            found_name, found_func = _lookup_registry(custom_name)
        if found_func is None:
            new_keys = [k for k in _TASK_REGISTRY if k not in before_keys]
            if len(new_keys) == 1:
                found_name = new_keys[0]
                found_func = _TASK_REGISTRY[found_name]
        if found_func is not None:
            return found_name, found_func
        raise ValueError(
            f"No @task named '{name}' registered when loading custom module '{custom_path}'."
        )

    found_name, found_func = _lookup_registry(name)
    if found_func is not None:
        return found_name, found_func

    func_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "function")
    if os.path.isdir(func_dir):
        for fname in os.listdir(func_dir):
            if not fname.endswith(".py") or fname.startswith("__"):
                continue
            mod_stem = fname[:-3]
            if mod_stem.lower() == name.lower():
                importlib.import_module(f"ikabot.function.{mod_stem}")
                found_name, found_func = _lookup_registry(name)
                if found_func is not None:
                    return found_name, found_func

    global_cfg = read_json_file(get_global_config_path(), {})
    custom_paths: List[str] = []
    if isinstance(global_cfg.get("customModules"), list):
        custom_paths.extend(p for p in global_cfg["customModules"] if isinstance(p, str))
    if isinstance(global_cfg.get("custom_modules"), dict):
        for val in global_cfg["custom_modules"].values():
            if isinstance(val, str):
                custom_paths.append(val)
            elif isinstance(val, dict) and isinstance(val.get("path"), str):
                custom_paths.append(val["path"])

    for cpath in custom_paths:
        if not os.path.isfile(cpath):
            continue
        cstem = os.path.splitext(os.path.basename(cpath))[0]
        if cstem.lower() in (name.lower(), custom_name.lower()):
            _load_module_from_path(cpath, cstem)
            found_name, found_func = _lookup_registry(name)
            if found_func is None and custom_name != name:
                found_name, found_func = _lookup_registry(custom_name)
            if found_func is not None:
                return found_name, found_func

    if os.path.isdir(func_dir):
        for fname in sorted(os.listdir(func_dir)):
            if not fname.endswith(".py") or fname.startswith("__"):
                continue
            try:
                importlib.import_module(f"ikabot.function.{fname[:-3]}")
            except Exception:
                pass

    found_name, found_func = _lookup_registry(name)
    if found_func is not None:
        return found_name, found_func

    available = ", ".join(sorted(_TASK_REGISTRY.keys()))
    raise ValueError(f"Unknown background task '{name}'. Available tasks: {available}")


def validate_task_config(task_name: str, task_func: Any, config_dict: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Validate config_dict against the @task function's parameter signature."""
    if config_dict is None:
        config_dict = {}
    if not isinstance(config_dict, dict):
        raise ValueError("Task config must be a dictionary.")
    raw = {k: v for k, v in config_dict.items() if k != "session"}
    clean = json.loads(json.dumps(raw, default=list))

    target = getattr(task_func, "__wrapped__", task_func)
    sig = inspect.signature(target)
    accepts_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )

    required = [
        pname
        for pname, p in sig.parameters.items()
        if pname != "session"
        and p.default is inspect.Parameter.empty
        and p.kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    ]
    missing = [pname for pname in required if pname not in clean]
    if missing:
        raise ValueError(
            f"Missing required config parameter(s) for task '{task_name}': {missing}"
        )

    if not accepts_var_kw:
        allowed = {pname for pname in sig.parameters if pname != "session"}
        unknown = [k for k in clean if k not in allowed]
        if unknown:
            raise ValueError(
                f"Unknown config parameter(s) for task '{task_name}': {unknown}. Expected: {sorted(allowed)}"
            )

    return clean


# ---------------------------------------------------------------------------
# TaskManager
# ---------------------------------------------------------------------------

class TaskManager:
    """Manages all Executor-hosted tasks: native asyncio tasks, Stage 1 cancellable
    sync threads, and supervised legacy subprocess PIDs.
    """

    def __init__(
        self,
        event_bus: EventBus,
        reaper_interval: float = 5.0,
        max_finished_tasks: int = 500,
    ):
        self._event_bus = event_bus
        self._reaper_interval = reaper_interval
        self._max_finished_tasks = max_finished_tasks
        self._lock = threading.RLock()
        self._next_id = 1
        self._tasks: Dict[int, TaskRecord] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._reaper_task: Optional[asyncio.Task] = None
        self._word_lookup: Optional[Callable[[AccountKey], Optional[str]]] = None

    def set_word_lookup(
        self, lookup: Optional[Callable[[AccountKey], Optional[str]]]
    ) -> None:
        """Register a callback mapping ``account_key -> friendly world name``."""
        self._word_lookup = lookup

    def get_running_asyncio_tasks(self, account_key: Any) -> List[asyncio.Task]:
        """Return currently running asyncio.Task handles belonging to ``account_key``."""
        ak = normalize_account_key(account_key)
        with self._lock:
            return [
                rec._asyncio_task
                for rec in self._tasks.values()
                if rec.account_key == ak
                and rec.state == "running"
                and rec._asyncio_task is not None
                and not rec._asyncio_task.done()
            ]

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._event_bus.bind_loop(loop)

    def _allocate_id(self) -> int:
        with self._lock:
            tid = self._next_id
            self._next_id += 1
            return tid

    def start_reaper(self) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            return
        loop = asyncio.get_running_loop()
        self.bind_loop(loop)
        self._reaper_task = loop.create_task(self._reaper_loop(), name="legacy-pid-reaper")

    async def stop_reaper(self) -> None:
        task = self._reaper_task
        self._reaper_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _reaper_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._reaper_interval)
                self.reap_legacy_processes()
        except asyncio.CancelledError:
            return

    def reap_legacy_processes(self) -> List[int]:
        """Check running legacy_process tasks and mark exited PIDs as finished/cancelled."""
        reaped: List[int] = []
        with self._lock:
            legacy_running = [
                rec
                for rec in self._tasks.values()
                if rec.kind == "legacy_process" and rec.state == "running" and rec.os_pid is not None
            ]

        for rec in legacy_running:
            alive = is_pid_alive(int(rec.os_pid))

            if not alive:
                event_name = "task_cancelled" if rec._cancel_requested else "task_finished"
                final_state = "cancelled" if rec._cancel_requested else "finished"
                self._finalize_record(rec, final_state, event_name)
                reaped.append(rec.task_id)
        return reaped

    def _evict_finished_locked(self) -> None:
        """Keep at most ``_max_finished_tasks`` terminal records (evict oldest first)."""
        limit = self._max_finished_tasks
        if limit is None or limit < 0:
            return
        finished = [rec for rec in self._tasks.values() if rec.state != "running"]
        excess = len(finished) - limit
        if excess <= 0:
            return
        finished.sort(key=lambda r: (r.finished_at or r.date, r.task_id))
        for rec in finished[:excess]:
            self._tasks.pop(rec.task_id, None)

    def _finalize_record(
        self,
        record: TaskRecord,
        state: str,
        event_name: str,
        error: Optional[str] = None,
    ) -> None:
        with self._lock:
            if record._terminal_emitted:
                return
            record.state = state
            record.finished_at = time.time()
            if error is not None:
                record.error = error
            if state == "cancelled":
                record.status = "cancelled"
            elif state == "failed":
                record.status = f"failed: {error}" if error else "failed"
            elif state == "finished" and record.status == "started":
                record.status = "finished"
            record._terminal_emitted = True
            snapshot = record.to_dict()
            self._evict_finished_locked()
        self._event_bus.emit_threadsafe(event_name, snapshot)

    async def start_task(
        self,
        session: Any,
        task_func: Any,
        *,
        action: str,
        config: Optional[Dict[str, Any]] = None,
    ) -> TaskRecord:
        """Start an async or sync task function inside the Executor."""
        loop = asyncio.get_running_loop()
        self.bind_loop(loop)

        ak = session_account_key(session)
        is_async = inspect.iscoroutinefunction(task_func)
        kind = "async" if is_async else "sync_thread"
        cancel_event = threading.Event()
        tid = self._allocate_id()

        clean_config = dict(config) if isinstance(config, dict) else {}
        word_val = getattr(session, "word", None)
        if not word_val and self._word_lookup is not None:
            try:
                word_val = self._word_lookup(ak)
            except Exception:
                word_val = None
        record = TaskRecord(
            task_id=tid,
            action=str(action),
            account_key=ak,
            status="started",
            state="running",
            kind=kind,
            date=time.time(),
            config=clean_config,
            _cancel_event=cancel_event,
            _word=str(word_val) if word_val else None,
        )
        with self._lock:
            self._tasks[tid] = record

        self._event_bus.emit("task_started", record.to_dict())

        runner = loop.create_task(
            self._run_task(record, session, task_func, clean_config, is_async, cancel_event),
            name=f"ikabot-task-{tid}-{action}",
        )
        record._asyncio_task = runner
        return record

    async def start_task_by_name(
        self,
        session: Any,
        task_name: str,
        config: Optional[Dict[str, Any]] = None,
        *,
        custom_path: Optional[str] = None,
        action_label: Optional[str] = None,
        prepared: bool = False,
    ) -> TaskRecord:
        """Resolve, validate, optionally prepare, and start a registered @task.

        ``prepared``: the menu already ran the task's ``prepare`` on this config."""
        canonical_name, task_func = resolve_task(task_name, custom_path=custom_path)
        clean_config = validate_task_config(canonical_name, task_func, config or {})

        prepare = getattr(task_func, "prepare", None)
        if prepare is not None and not prepared:
            ak = session_account_key(session)
            tok_player = current_player.set(getattr(session, "username", None))
            tok_ak = current_account_key.set(ak)
            tok_tm = current_task_manager.set(self)
            tok_preparing = preparing_config.set(True)
            try:
                try:
                    # the city list is read once per launch
                    from ikabot.helpers import pedirInfo

                    pedirInfo.clear_city_cache(session)
                except Exception:
                    pass
                if inspect.iscoroutinefunction(prepare):
                    new_config = await prepare(session, **clean_config)
                else:
                    loop = asyncio.get_running_loop()
                    sync_session = self._wrap_sync_session(session, loop)
                    new_config = await asyncio.to_thread(prepare, sync_session, **clean_config)
            finally:
                preparing_config.reset(tok_preparing)
                current_task_manager.reset(tok_tm)
                current_account_key.reset(tok_ak)
                current_player.reset(tok_player)
            if new_config is not None:
                clean_config = validate_task_config(canonical_name, task_func, new_config)

        return await self.start_task(
            session,
            task_func,
            action=action_label or canonical_name,
            config=clean_config,
        )

    @staticmethod
    def _wrap_sync_session(session: Any, loop: asyncio.AbstractEventLoop) -> Any:
        if isinstance(session, SyncSessionBridge):
            return session
        if isinstance(session, AsyncSession) or inspect.iscoroutinefunction(
            getattr(session, "get", None)
        ):
            return SyncSessionBridge(session, loop)
        return session

    async def _run_task(
        self,
        record: TaskRecord,
        session: Any,
        task_func: Any,
        task_config: Dict[str, Any],
        is_async: bool,
        cancel_event: threading.Event,
    ) -> None:
        tok_tid = current_task_id.set(record.task_id)
        tok_player = current_player.set(getattr(session, "username", None))
        tok_ak = current_account_key.set(record.account_key)
        tok_cancel = current_cancel_event.set(cancel_event)
        tok_tm = current_task_manager.set(self)

        try:
            try:
                if is_async:
                    await task_func(session=session, **task_config)
                else:
                    loop = asyncio.get_running_loop()
                    sync_session = self._wrap_sync_session(session, loop)
                    await asyncio.to_thread(task_func, session=sync_session, **task_config)
            except (asyncio.CancelledError, TaskCancelled):
                self._finalize_record(record, "cancelled", "task_cancelled")
                return
            except BaseException as exc:
                if isinstance(exc, KeyboardInterrupt):
                    self._finalize_record(record, "cancelled", "task_cancelled")
                    return
                if record._cancel_requested or cancel_event.is_set():
                    self._finalize_record(record, "cancelled", "task_cancelled")
                    return
                logger.error(
                    "Task %d (%s) failed: %s",
                    record.task_id,
                    record.action,
                    exc,
                    exc_info=True,
                )
                self._finalize_record(record, "failed", "task_failed", error=str(exc))
                return

            if record._cancel_requested or cancel_event.is_set():
                self._finalize_record(record, "cancelled", "task_cancelled")
            else:
                self._finalize_record(record, "finished", "task_finished")
        finally:
            current_task_manager.reset(tok_tm)
            current_cancel_event.reset(tok_cancel)
            current_account_key.reset(tok_ak)
            current_player.reset(tok_player)
            current_task_id.reset(tok_tid)

    def register_legacy_task(
        self,
        *,
        action: str,
        account_key: Any,
        os_pid: int,
        config: Optional[Dict[str, Any]] = None,
        status: str = "started",
        info: str = "",
    ) -> TaskRecord:
        ak = normalize_account_key(account_key)
        tid = self._allocate_id()
        word_val = None
        if self._word_lookup is not None:
            try:
                word_val = self._word_lookup(ak)
            except Exception:
                word_val = None
        record = TaskRecord(
            task_id=tid,
            action=str(action),
            account_key=ak,
            status=str(status),
            state="running",
            kind="legacy_process",
            date=time.time(),
            config=config,
            info=str(info or ""),
            os_pid=int(os_pid),
            _word=str(word_val) if word_val else None,
        )
        with self._lock:
            self._tasks[tid] = record
        self._event_bus.emit_threadsafe("task_started", record.to_dict())
        return record

    def update_legacy_task(
        self,
        task_id: int,
        *,
        status: Optional[str] = None,
        info: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
    ) -> TaskRecord:
        with self._lock:
            record = self._tasks.get(int(task_id))
            if record is None:
                raise KeyError(f"Task {task_id} not found.")

        if status is not None:
            self.update_status(record.task_id, status)
        if info is not None:
            self.update_info(record.task_id, info)
        if state is not None:
            if state == "finished":
                self._finalize_record(record, "finished", "task_finished")
            elif state == "failed":
                self._finalize_record(record, "failed", "task_failed", error=error)
            elif state == "cancelled":
                self._finalize_record(record, "cancelled", "task_cancelled")
            else:
                raise ValueError(f"Invalid task state: {state!r}")
        return record

    def update_status(self, task_id: int, status: str) -> None:
        with self._lock:
            record = self._tasks.get(int(task_id))
            if record is None:
                return
            record.status = str(status)
            payload = {
                "task_id": record.task_id,
                "pid": record.task_id,
                "account_key": list(record.account_key),
                "action": record.action,
                "status": record.status,
            }
        self._event_bus.emit_threadsafe("task_status_changed", payload)

    def update_info(self, task_id: int, info: str) -> None:
        with self._lock:
            record = self._tasks.get(int(task_id))
            if record is None:
                return
            record.info = str(info)
            payload = {
                "task_id": record.task_id,
                "pid": record.task_id,
                "account_key": list(record.account_key),
                "action": record.action,
                "info": record.info,
            }
        self._event_bus.emit_threadsafe("task_info_changed", payload)

    def signal_cancel_account(self, account_key: Any) -> List[int]:
        """Synchronously set cancel_event on all running tasks for ``account_key``."""
        ak = normalize_account_key(account_key)
        flagged: List[int] = []
        with self._lock:
            for rec in self._tasks.values():
                if rec.account_key == ak and rec.state == "running":
                    rec._cancel_requested = True
                    if rec._cancel_event is not None:
                        rec._cancel_event.set()
                    flagged.append(rec.task_id)
        return flagged

    def get_task(self, task_id: int) -> Optional[TaskRecord]:
        with self._lock:
            return self._tasks.get(int(task_id))

    def count_running(self, account_key: Optional[Any] = None) -> int:
        ak = normalize_account_key(account_key) if account_key is not None else None
        with self._lock:
            return sum(
                1
                for rec in self._tasks.values()
                if rec.state == "running" and (ak is None or rec.account_key == ak)
            )

    def list_tasks(
        self,
        *,
        account_key: Optional[Any] = None,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
        include_finished: bool = False,
    ) -> List[Dict[str, Any]]:
        want_ak = normalize_account_key(account_key) if account_key is not None else None
        want_email = str(email).strip().lower() if email and str(email).strip() else None
        want_player = str(player).strip().lower() if player and str(player).strip() else None
        want_mundo, want_servidor, raw_world = parse_world_spec(world, server)

        with self._lock:
            records = sorted(self._tasks.values(), key=lambda r: r.task_id)

        result: List[Dict[str, Any]] = []
        for rec in records:
            if not include_finished and rec.state != "running":
                continue
            if want_ak is not None and rec.account_key != want_ak:
                continue
            ak_mail, ak_user, ak_mundo, ak_srv = rec.account_key
            if want_email is not None:
                if want_email == "default_user":
                    if ak_mail != "":
                        continue
                elif ak_mail != want_email:
                    continue
            if want_player is not None and ak_user.strip().lower() != want_player:
                continue
            if want_servidor is not None and ak_srv.lower() != want_servidor:
                continue
            if want_mundo is not None and ak_mundo != want_mundo:
                continue
            elif raw_world and want_mundo is None:
                # Friendly world name filter (e.g. "Alpha") or s<mundo>-<srv>
                candidates = {ak_mundo.lower(), f"s{ak_mundo}-{ak_srv}".lower()}
                rec_word = rec._word
                if not rec_word and self._word_lookup is not None:
                    try:
                        rec_word = self._word_lookup(rec.account_key)
                    except Exception:
                        rec_word = None
                if rec_word:
                    candidates.add(str(rec_word).strip().lower())
                if raw_world.strip().lower() not in candidates:
                    continue
            result.append(rec.to_dict())
        return result

    async def stop_task(self, task_id: int, timeout: float = 5.0) -> bool:
        with self._lock:
            record = self._tasks.get(int(task_id))
            if record is None or record.state != "running":
                return False
            record._cancel_requested = True

        if record.kind == "legacy_process":
            if record.os_pid is not None:
                await asyncio.to_thread(_terminate_os_pid, int(record.os_pid), min(timeout, 3.0))
            self._finalize_record(record, "cancelled", "task_cancelled")
            return True

        if record._cancel_event is not None:
            record._cancel_event.set()

        task = record._asyncio_task
        if task is not None and not task.done():
            if record.kind == "async":
                task.cancel()
            done, pending = await asyncio.wait({task}, timeout=timeout)
            if pending:
                task.cancel()
                await asyncio.wait(pending, timeout=0.5)

        self._finalize_record(record, "cancelled", "task_cancelled")
        return True

    async def stop_tasks(
        self,
        *,
        task_id: Optional[int] = None,
        account_key: Optional[Any] = None,
        stop_all: bool = False,
        timeout: float = 5.0,
    ) -> List[int]:
        if task_id is not None:
            stopped = await self.stop_task(int(task_id), timeout=timeout)
            return [int(task_id)] if stopped else []

        ak = normalize_account_key(account_key) if account_key is not None else None
        with self._lock:
            if stop_all:
                target_ids = [
                    rec.task_id
                    for rec in self._tasks.values()
                    if rec.state == "running" and (ak is None or rec.account_key == ak)
                ]
            elif ak is not None:
                target_ids = [
                    rec.task_id
                    for rec in self._tasks.values()
                    if rec.state == "running" and rec.account_key == ak
                ]
            else:
                target_ids = []

        if not target_ids:
            return []

        results = await asyncio.gather(
            *(self.stop_task(tid, timeout=timeout) for tid in target_ids),
            return_exceptions=True,
        )
        return [tid for tid, ok in zip(target_ids, results) if ok is True]

    async def stop_all(self, timeout: float = 5.0) -> List[int]:
        await self.stop_reaper()
        return await self.stop_tasks(stop_all=True, timeout=timeout)


def _terminate_os_pid(pid: int, timeout: float = 3.0) -> None:
    if int(pid) == os.getpid():
        return
    if not is_pid_alive(pid):
        reap_child_pid(pid)
        return
    try:
        proc = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        reap_child_pid(pid)
        return
    try:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1.0)
    except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied):
        pass
    finally:
        reap_child_pid(pid)

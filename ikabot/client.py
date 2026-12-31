#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Public client library for communicating with the Ikabot asyncio Executor.

Provides:
- ``AsyncExecutorClient``: multiplexed persistent async RPC + push event stream
  (for the prompt_toolkit TUI and future Web UI).
- ``ExecutorClient``: synchronous facade (for one-shot CLI commands and legacy
  custom-module subprocesses).
- ``AsyncProxySession`` / ``SyncProxySession``: Session-compatible proxies
  forwarding HTTP, session data, and cookie import calls to the Executor.
"""

import asyncio
import base64
from collections import deque
import json
import os
import re
import socket
import threading
import time
from typing import Any, AsyncIterator, Deque, Dict, Iterable, List, Optional, Set, Tuple, Union

import httpx

from ikabot import config
from ikabot.executor.daemon import ensure_executor_running
from ikabot.executor.protocol import (
    ERR_INTERNAL,
    STREAM_READER_LIMIT,
    ProtocolError,
    RPCError,
    account_key_to_list,
    async_read_message,
    async_write_message,
    make_request,
    normalize_account_key,
    read_executor_info,
    sync_read_message,
    sync_write_message,
)
from ikabot.helpers.logging import getLogger

logger = getLogger(__name__)


def _resolve_endpoint(
    *,
    data_dir: Optional[Union[str, os.PathLike]] = None,
    host: Optional[str] = None,
    port: Optional[int] = None,
    authkey: Optional[str] = None,
    auto_start: bool = False,
) -> Tuple[str, int, str]:
    if host and port and authkey:
        return str(host), int(port), str(authkey)
    if auto_start:
        info = ensure_executor_running(data_dir=data_dir)
    else:
        info = read_executor_info(data_dir=data_dir)
    if info is None:
        raise ConnectionError("Ikabot Executor is not running (executor.json not found).")
    return (
        str(host or info["host"]),
        int(port or info["port"]),
        str(authkey or info["authkey"]),
    )


def _extract_allow_redirects(kwargs: Dict[str, Any], default: bool = True) -> bool:
    if "allow_redirects" in kwargs and kwargs["allow_redirects"] is not None:
        return bool(kwargs["allow_redirects"])
    if "follow_redirects" in kwargs and kwargs["follow_redirects"] is not None:
        return bool(kwargs["follow_redirects"])
    return default


def _extract_proxy_meta(
    account_key_or_info: Union[Dict[str, Any], Tuple[Any, ...], List[Any]],
    word: Optional[str] = None,
    host: Optional[str] = None,
) -> Dict[str, Any]:
    info: Dict[str, Any] = {}
    if isinstance(account_key_or_info, dict):
        info = account_key_or_info
        if "account_key" in info:
            ak = normalize_account_key(info["account_key"])
        else:
            ak = normalize_account_key(
                (
                    info.get("email", info.get("mail", "")),
                    info.get("username", ""),
                    info.get("mundo", ""),
                    info.get("servidor", ""),
                )
            )
        resolved_word = word or info.get("word") or f"s{ak[2]}-{ak[3]}"
        resolved_host = host or info.get("host") or f"s{ak[2]}-{ak[3]}.ikariam.gameforge.com"
    else:
        ak = normalize_account_key(account_key_or_info)
        resolved_word = word or f"s{ak[2]}-{ak[3]}"
        resolved_host = host or f"s{ak[2]}-{ak[3]}.ikariam.gameforge.com"

    raw_proxy = info.get("proxy")
    proxy_info = (
        dict(raw_proxy)
        if isinstance(raw_proxy, dict)
        else {"set": False, "conf": {}}
    )
    default_ua = config.user_agents[0] if config.user_agents else "Mozilla/5.0"
    user_agent = str(info.get("user_agent") or default_ua)
    api_user_agent = str(info.get("api_user_agent") or user_agent)

    return {
        "account_key": ak,
        "mail": ak[0],
        "username": ak[1],
        "mundo": ak[2],
        "servidor": ak[3],
        "word": resolved_word,
        "host": resolved_host,
        "urlBase": f"https://{resolved_host}/index.php?",
        "proxy": proxy_info,
        "user_agent": user_agent,
        "api_user_agent": api_user_agent,
        "locale": str(info.get("locale") or config.IKABOT_LOCALE),
        "gf_lang": str(info.get("gf_lang") or config.IKABOT_GF_LANG),
        "timezone_id": str(info.get("timezone_id") or config.IKABOT_TIMEZONE_ID),
        "login_servidor": str(info.get("login_servidor") or ak[3]),
        "account_group": str(info.get("account_group") or f"{ak[3]}_{ak[2]}"),
    }


class ProxyResponse:
    """Lightweight httpx/requests-compatible response object returned by ProxySession."""

    def __init__(self, payload: Dict[str, Any]):
        self.text: str = str(payload.get("text", ""))
        self.status_code: int = int(payload.get("status_code", 200))
        self.headers: httpx.Headers = httpx.Headers(payload.get("headers") or {})
        self.url: str = str(payload.get("url", ""))
        self.history: List[Any] = []
        body_b64 = payload.get("body_b64")
        if isinstance(body_b64, str):
            self.content: bytes = base64.b64decode(body_b64.encode("ascii"))
        else:
            self.content = self.text.encode("utf-8")

    def json(self) -> Any:
        return json.loads(self.text, strict=False)


# ---------------------------------------------------------------------------
# AsyncExecutorClient
# ---------------------------------------------------------------------------

class AsyncExecutorClient:
    """Persistent multiplexed asyncio client for the Ikabot Executor."""

    def __init__(
        self,
        *,
        data_dir: Optional[Union[str, os.PathLike]] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        authkey: Optional[str] = None,
        client_name: str = "client",
        auto_start: bool = False,
        event_queue_size: int = 1000,
    ):
        self._data_dir = data_dir
        self._host = host
        self._port = port
        self._authkey = authkey
        self.client_name = client_name
        self.auto_start = auto_start
        self._event_queue_size = event_queue_size

        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._connect_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._reader_task: Optional[asyncio.Task] = None
        self._pending: Dict[int, asyncio.Future] = {}
        self._event_queue: asyncio.Queue = asyncio.Queue(maxsize=event_queue_size)
        self._next_id = 0
        self._connected = False
        self._closed = False
        self.auth_info: Optional[Dict[str, Any]] = None

    @property
    def connected(self) -> bool:
        return self._connected and not self._closed

    async def __aenter__(self) -> "AsyncExecutorClient":
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()

    async def connect(self, timeout: float = 5.0) -> Dict[str, Any]:
        if self._connected:
            return self.auth_info or {}

        async with self._connect_lock:
            if self._connected:
                return self.auth_info or {}

            if self.auto_start and not (self._host and self._port and self._authkey):
                info = await asyncio.to_thread(ensure_executor_running, data_dir=self._data_dir)
                host, port, authkey = str(info["host"]), int(info["port"]), str(info["authkey"])
            else:
                host, port, authkey = _resolve_endpoint(
                    data_dir=self._data_dir,
                    host=self._host,
                    port=self._port,
                    authkey=self._authkey,
                    auto_start=False,
                )

            self._closed = False
            self._event_queue = asyncio.Queue(maxsize=self._event_queue_size)
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, limit=STREAM_READER_LIMIT),
                timeout=timeout,
            )
            self._reader = reader
            self._writer = writer
            self._connected = True
            self._reader_task = asyncio.create_task(
                self._reader_loop(), name=f"ikabot-client-{self.client_name}"
            )

            try:
                self.auth_info = await self._send_rpc(
                    "auth",
                    {"authkey": authkey, "client_name": self.client_name},
                    top_authkey=authkey,
                    timeout=timeout,
                )
                return self.auth_info
            except Exception:
                await self.close()
                raise

    async def close(self) -> None:
        if self._closed and not self._connected:
            return
        self._closed = True
        self._connected = False

        reader_task = self._reader_task
        self._reader_task = None
        if reader_task is not None and not reader_task.done():
            reader_task.cancel()
            try:
                await reader_task
            except asyncio.CancelledError:
                pass

        writer = self._writer
        self._writer = None
        self._reader = None
        if writer is not None:
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except Exception:
                pass

        self._fail_pending(ConnectionError("Executor client closed."))
        self._push_event_sentinel()

    def _fail_pending(self, exc: Exception) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(exc)

    def _push_event_sentinel(self) -> None:
        try:
            self._event_queue.put_nowait(None)
        except asyncio.QueueFull:
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._event_queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    async def _reader_loop(self) -> None:
        assert self._reader is not None
        try:
            while not self._closed:
                msg = await async_read_message(self._reader)
                if msg is None:
                    break
                msg_type = msg.get("type")
                if msg_type == "event":
                    try:
                        self._event_queue.put_nowait(msg)
                    except asyncio.QueueFull:
                        try:
                            self._event_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                        try:
                            self._event_queue.put_nowait(msg)
                        except asyncio.QueueFull:
                            pass
                elif msg_type == "response" or "id" in msg:
                    req_id = msg.get("id")
                    fut = self._pending.pop(req_id, None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            self._fail_pending(ConnectionError(f"Connection lost: {exc}"))
        finally:
            self._connected = False
            writer = self._writer
            self._writer = None
            self._reader = None
            if writer is not None:
                try:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
                except Exception:
                    pass
            self._fail_pending(ConnectionError("Disconnected from Executor."))
            self._push_event_sentinel()

    async def _send_rpc(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        top_authkey: Optional[str] = None,
        timeout: float = 120.0,
    ) -> Dict[str, Any]:
        if not self._connected or self._writer is None:
            raise ConnectionError("Not connected to Executor.")

        self._next_id += 1
        req_id = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut

        req = make_request(req_id, action, params or {}, authkey=top_authkey)
        if action == "auth" and "client_name" in (params or {}):
            req["client_name"] = params["client_name"]

        try:
            async with self._write_lock:
                writer = self._writer
                if not self._connected or writer is None or writer.is_closing():
                    raise ConnectionError("Not connected to Executor.")
                await async_write_message(writer, req)
            resp = await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self._pending.pop(req_id, None)
            raise

        if resp.get("status") != "ok":
            raise RPCError(
                resp.get("error", "Unknown RPC error"),
                code=resp.get("code", ERR_INTERNAL),
            )
        return resp.get("result") or {}

    async def call(
        self, action: str, params: Optional[Dict[str, Any]] = None, *, timeout: float = 120.0
    ) -> Dict[str, Any]:
        if not self._connected:
            await self.connect()
        return await self._send_rpc(action, params or {}, timeout=timeout)

    async def events(self) -> AsyncIterator[Dict[str, Any]]:
        """Yield pushed event envelopes until the client disconnects or closes."""
        while True:
            item = await self._event_queue.get()
            if item is None:
                break
            yield item

    # --- Lifecycle ---
    async def ping(self) -> Dict[str, Any]:
        return await self.call("ping")

    async def shutdown(self, force: bool = False) -> Dict[str, Any]:
        return await self.call("shutdown", {"force": bool(force)})

    # --- Multi-Account & Sessions ---
    async def list_sessions(self) -> Dict[str, Any]:
        return await self.call("list_sessions")

    async def list_saved_accounts(self) -> Dict[str, Any]:
        return await self.call("list_saved_accounts")

    async def login_with_token(
        self,
        gf_token: str,
        email: Optional[str] = None,
        proxy: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"gf_token": gf_token}
        if email is not None:
            params["email"] = email
        if proxy is not None:
            params["proxy"] = proxy
        return await self.call("login_with_token", params)

    async def list_lobby_accounts(self, email: str) -> Dict[str, Any]:
        return await self.call("list_lobby_accounts", {"email": email})

    async def attach_session(
        self, *, force_refresh: bool = False, **kwargs: Any
    ) -> Dict[str, Any]:
        params = {k: v for k, v in kwargs.items() if v is not None}
        if force_refresh:
            params["force_refresh"] = True
        return await self.call("attach_session", params)

    async def detach_session(
        self, account_key: Any, *, stop_tasks: bool = False
    ) -> Dict[str, Any]:
        return await self.call(
            "detach_session",
            {
                "account_key": account_key_to_list(account_key),
                "stop_tasks": bool(stop_tasks),
            },
        )

    async def session_http(
        self,
        account_key: Any,
        method: str,
        url: str = "",
        *,
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        ignore_expire: bool = False,
        no_index: bool = False,
        full_response: bool = False,
        no_query: bool = False,
        raw: bool = False,
        allow_redirects: bool = True,
    ) -> Dict[str, Any]:
        return await self.call(
            "session_http",
            {
                "account_key": account_key_to_list(account_key),
                "method": method.upper(),
                "url": url,
                "params": params or {},
                "payload": payload or {},
                "ignore_expire": bool(ignore_expire),
                "no_index": bool(no_index),
                "full_response": bool(full_response),
                "no_query": bool(no_query),
                "raw": bool(raw),
                "allow_redirects": bool(allow_redirects),
            },
        )

    async def set_account_proxy(
        self, account_key: Any, conf: Optional[Dict[str, str]]
    ) -> Dict[str, Any]:
        """Set the proxy of an account (``None``: no proxy), attached or not."""
        return await self.call(
            "set_account_proxy",
            {"account_key": account_key_to_list(account_key), "conf": conf},
        )

    async def set_lobby_proxy(
        self, email: str, conf: Optional[Dict[str, str]]
    ) -> Dict[str, Any]:
        """Set the proxy of an email (``None``: no proxy)."""
        return await self.call("set_lobby_proxy", {"email": email, "conf": conf})

    async def session_data_get(self, account_key: Any) -> Dict[str, Any]:
        return await self.call(
            "session_data_get", {"account_key": account_key_to_list(account_key)}
        )

    async def session_data_set(
        self,
        account_key: Any,
        data: Dict[str, Any],
        *,
        shared: bool = False,
        keep_process_list: bool = True,
    ) -> Dict[str, Any]:
        return await self.call(
            "session_data_set",
            {
                "account_key": account_key_to_list(account_key),
                "data": data,
                "shared": bool(shared),
                "keep_process_list": bool(keep_process_list),
            },
        )

    async def session_import_cookie(
        self, account_key: Any, cookie: str
    ) -> Dict[str, Any]:
        return await self.call(
            "session_import_cookie",
            {"account_key": account_key_to_list(account_key), "cookie": cookie},
        )

    async def list_cities(
        self,
        *,
        account_key: Optional[Any] = None,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        if email is not None:
            params["email"] = email
        if world is not None:
            params["world"] = world
        if server is not None:
            params["server"] = server
        if player is not None:
            params["player"] = player
        return await self.call("list_cities", params)

    # --- Tasks ---
    async def list_tasks(
        self,
        *,
        account_key: Optional[Any] = None,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
        include_finished: bool = False,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"include_finished": bool(include_finished)}
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        if email is not None:
            params["email"] = email
        if world is not None:
            params["world"] = world
        if server is not None:
            params["server"] = server
        if player is not None:
            params["player"] = player
        return await self.call("list_tasks", params)

    async def get_task(self, task_id: int) -> Dict[str, Any]:
        return await self.call("get_task", {"task_id": int(task_id)})

    async def start_task(
        self,
        task: str,
        config: Optional[Dict[str, Any]] = None,
        *,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
        account_key: Optional[Any] = None,
        custom_path: Optional[str] = None,
        action_label: Optional[str] = None,
        prepared: bool = False,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"task": task, "config": config or {}}
        if prepared:
            params["prepared"] = True
        if email is not None:
            params["email"] = email
        if world is not None:
            params["world"] = world
        if server is not None:
            params["server"] = server
        if player is not None:
            params["player"] = player
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        if custom_path is not None:
            params["custom_path"] = custom_path
        if action_label is not None:
            params["action_label"] = action_label
        return await self.call("start_task", params)

    async def stop_task(
        self,
        task_id: Optional[int] = None,
        *,
        all: bool = False,
        account_key: Optional[Any] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if task_id is not None:
            params["task_id"] = int(task_id)
        if all:
            params["all"] = True
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        return await self.call("stop_task", params)

    async def register_legacy_task(
        self,
        action: str,
        account_key: Any,
        os_pid: int,
        *,
        config: Optional[Dict[str, Any]] = None,
        status: str = "started",
        info: str = "",
    ) -> Dict[str, Any]:
        return await self.call(
            "register_legacy_task",
            {
                "action": action,
                "account_key": account_key_to_list(account_key),
                "os_pid": int(os_pid),
                "config": config,
                "status": status,
                "info": info,
            },
        )

    async def update_legacy_task(
        self,
        task_id: int,
        *,
        status: Optional[str] = None,
        info: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"task_id": int(task_id)}
        if status is not None:
            params["status"] = status
        if info is not None:
            params["info"] = info
        if state is not None:
            params["state"] = state
        if error is not None:
            params["error"] = error
        return await self.call("update_legacy_task", params)

    # --- Logging & Events ---
    async def set_log_level(self, level: Union[str, int]) -> Dict[str, Any]:
        return await self.call("set_log_level", {"level": level})

    async def get_logs(
        self, *, tail_bytes: Optional[int] = None, limit: Optional[int] = None
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if tail_bytes is not None:
            params["tail_bytes"] = int(tail_bytes)
        if limit is not None:
            params["limit"] = int(limit)
        return await self.call("get_logs", params)

    async def subscribe(
        self,
        *,
        events: Optional[Iterable[str]] = None,
        account_key: Optional[Any] = None,
        include_logs: bool = False,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"include_logs": bool(include_logs)}
        if events is not None:
            params["events"] = list(events)
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        return await self.call("subscribe", params)

    async def unsubscribe(self) -> Dict[str, Any]:
        return await self.call("unsubscribe")

    def proxy_session(
        self,
        account_key_or_info: Union[Dict[str, Any], Tuple[Any, ...], List[Any]],
        *,
        word: Optional[str] = None,
        host: Optional[str] = None,
        task_id: Optional[int] = None,
    ) -> "AsyncProxySession":
        return AsyncProxySession(
            self, account_key_or_info, word=word, host=host, task_id=task_id
        )


# ---------------------------------------------------------------------------
# ExecutorClient (sync facade)
# ---------------------------------------------------------------------------

class ExecutorClient:
    """Synchronous client facade for CLI commands and legacy subprocesses."""

    def __init__(
        self,
        *,
        data_dir: Optional[Union[str, os.PathLike]] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        authkey: Optional[str] = None,
        client_name: str = "cli",
        auto_start: bool = False,
        timeout: float = 120.0,
    ):
        self._data_dir = data_dir
        self._host = host
        self._port = port
        self._authkey = authkey
        self.client_name = client_name
        self.auto_start = auto_start
        self.timeout = timeout

        self._sock: Optional[socket.socket] = None
        self._rfile: Optional[Any] = None
        self._lock = threading.RLock()
        self._next_id = 0
        self._buffered_events: Deque[Dict[str, Any]] = deque()
        self.auth_info: Optional[Dict[str, Any]] = None

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def __enter__(self) -> "ExecutorClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def connect(self, timeout: float = 5.0) -> Dict[str, Any]:
        with self._lock:
            if self._sock is not None:
                return self.auth_info or {}
            host, port, authkey = _resolve_endpoint(
                data_dir=self._data_dir,
                host=self._host,
                port=self._port,
                authkey=self._authkey,
                auto_start=self.auto_start,
            )
            sock = socket.create_connection((host, port), timeout=timeout)
            sock.settimeout(self.timeout)
            self._sock = sock
            self._rfile = sock.makefile("rb")
            try:
                self.auth_info = self._send_rpc_locked(
                    "auth",
                    {"authkey": authkey, "client_name": self.client_name},
                    top_authkey=authkey,
                )
                return self.auth_info
            except Exception:
                self.close()
                raise

    def close(self) -> None:
        with self._lock:
            if self._rfile is not None:
                try:
                    self._rfile.close()
                except Exception:
                    pass
                self._rfile = None
            if self._sock is not None:
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None

    def _send_rpc_locked(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        top_authkey: Optional[str] = None,
    ) -> Dict[str, Any]:
        if self._sock is None or self._rfile is None:
            raise ConnectionError("Not connected to Executor.")
        self._next_id += 1
        req_id = self._next_id
        req = make_request(req_id, action, params or {}, authkey=top_authkey)
        if action == "auth" and "client_name" in (params or {}):
            req["client_name"] = params["client_name"]

        try:
            sync_write_message(self._sock, req)

            while True:
                msg = sync_read_message(self._rfile)
                if msg is None:
                    self.close()
                    raise ConnectionError("Executor closed the connection.")
                if msg.get("type") == "event":
                    self._buffered_events.append(msg)
                    continue
                if msg.get("id") == req_id:
                    if msg.get("status") != "ok":
                        raise RPCError(
                            msg.get("error", "Unknown RPC error"),
                            code=msg.get("code", ERR_INTERNAL),
                        )
                    return msg.get("result") or {}
                # Unmatched / out-of-order response frame: close to prevent stream desync
                self.close()
                if msg.get("id") is None and msg.get("status") == "error":
                    raise RPCError(
                        msg.get("error", "Unknown RPC error"),
                        code=msg.get("code", ERR_INTERNAL),
                    )
                raise ProtocolError(
                    f"Unexpected RPC response id {msg.get('id')!r} (expected {req_id!r})."
                )
        except (OSError, TimeoutError, ProtocolError):
            self.close()
            raise

    def call(
        self, action: str, params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        with self._lock:
            if self._sock is None:
                self.connect()
            return self._send_rpc_locked(action, params or {})

    def next_event(self, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """Read the next pushed event (returns None on timeout or EOF)."""
        with self._lock:
            while self._buffered_events:
                ev = self._buffered_events.popleft()
                if isinstance(ev, dict) and ev.get("type") == "event":
                    return ev
            if self._sock is None or self._rfile is None:
                return None
            old_timeout = self._sock.gettimeout()
            deadline = (time.monotonic() + timeout) if timeout is not None else None
            try:
                while True:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return None
                        self._sock.settimeout(remaining)
                    msg = sync_read_message(self._rfile)
                    if msg is None:
                        self.close()
                        return None
                    if msg.get("type") == "event":
                        return msg
            except (socket.timeout, TimeoutError):
                return None
            except (OSError, ProtocolError):
                self.close()
                return None
            finally:
                if self._sock is not None:
                    try:
                        self._sock.settimeout(old_timeout)
                    except OSError:
                        pass

    @classmethod
    def one_shot(
        cls,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        data_dir: Optional[Union[str, os.PathLike]] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        authkey: Optional[str] = None,
        auto_start: bool = False,
        timeout: float = 120.0,
    ) -> Dict[str, Any]:
        """Execute a single RPC request over a short-lived connection with inline authkey."""
        r_host, r_port, r_authkey = _resolve_endpoint(
            data_dir=data_dir,
            host=host,
            port=port,
            authkey=authkey,
            auto_start=auto_start,
        )
        with socket.create_connection((r_host, r_port), timeout=min(timeout, 5.0)) as sock:
            sock.settimeout(timeout)
            sync_write_message(sock, make_request(1, action, params or {}, authkey=r_authkey))
            with sock.makefile("rb") as rfile:
                resp = sync_read_message(rfile)
        if resp is None:
            raise ConnectionError("Empty response from Executor.")
        if resp.get("status") != "ok":
            raise RPCError(
                resp.get("error", "Unknown RPC error"),
                code=resp.get("code", ERR_INTERNAL),
            )
        return resp.get("result") or {}

    # --- Lifecycle ---
    def ping(self) -> Dict[str, Any]:
        return self.call("ping")

    def shutdown(self, force: bool = False) -> Dict[str, Any]:
        return self.call("shutdown", {"force": bool(force)})

    # --- Multi-Account & Sessions ---
    def list_sessions(self) -> Dict[str, Any]:
        return self.call("list_sessions")

    def list_saved_accounts(self) -> Dict[str, Any]:
        return self.call("list_saved_accounts")

    def login_with_token(
        self,
        gf_token: str,
        email: Optional[str] = None,
        proxy: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"gf_token": gf_token}
        if email is not None:
            params["email"] = email
        if proxy is not None:
            params["proxy"] = proxy
        return self.call("login_with_token", params)

    def list_lobby_accounts(self, email: str) -> Dict[str, Any]:
        return self.call("list_lobby_accounts", {"email": email})

    def attach_session(
        self, *, force_refresh: bool = False, **kwargs: Any
    ) -> Dict[str, Any]:
        params = {k: v for k, v in kwargs.items() if v is not None}
        if force_refresh:
            params["force_refresh"] = True
        return self.call("attach_session", params)

    def detach_session(
        self, account_key: Any, *, stop_tasks: bool = False
    ) -> Dict[str, Any]:
        return self.call(
            "detach_session",
            {
                "account_key": account_key_to_list(account_key),
                "stop_tasks": bool(stop_tasks),
            },
        )

    def session_http(
        self,
        account_key: Any,
        method: str,
        url: str = "",
        *,
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        ignore_expire: bool = False,
        no_index: bool = False,
        full_response: bool = False,
        no_query: bool = False,
        raw: bool = False,
        allow_redirects: bool = True,
    ) -> Dict[str, Any]:
        return self.call(
            "session_http",
            {
                "account_key": account_key_to_list(account_key),
                "method": method.upper(),
                "url": url,
                "params": params or {},
                "payload": payload or {},
                "ignore_expire": bool(ignore_expire),
                "no_index": bool(no_index),
                "full_response": bool(full_response),
                "no_query": bool(no_query),
                "raw": bool(raw),
                "allow_redirects": bool(allow_redirects),
            },
        )

    def set_account_proxy(
        self, account_key: Any, conf: Optional[Dict[str, str]]
    ) -> Dict[str, Any]:
        """Set the proxy of an account (``None``: no proxy), attached or not."""
        return self.call(
            "set_account_proxy",
            {"account_key": account_key_to_list(account_key), "conf": conf},
        )

    def set_lobby_proxy(
        self, email: str, conf: Optional[Dict[str, str]]
    ) -> Dict[str, Any]:
        """Set the proxy of an email (``None``: no proxy)."""
        return self.call("set_lobby_proxy", {"email": email, "conf": conf})

    def session_data_get(self, account_key: Any) -> Dict[str, Any]:
        return self.call(
            "session_data_get", {"account_key": account_key_to_list(account_key)}
        )

    def session_data_set(
        self,
        account_key: Any,
        data: Dict[str, Any],
        *,
        shared: bool = False,
        keep_process_list: bool = True,
    ) -> Dict[str, Any]:
        return self.call(
            "session_data_set",
            {
                "account_key": account_key_to_list(account_key),
                "data": data,
                "shared": bool(shared),
                "keep_process_list": bool(keep_process_list),
            },
        )

    def session_import_cookie(
        self, account_key: Any, cookie: str
    ) -> Dict[str, Any]:
        return self.call(
            "session_import_cookie",
            {"account_key": account_key_to_list(account_key), "cookie": cookie},
        )

    def list_cities(
        self,
        *,
        account_key: Optional[Any] = None,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        if email is not None:
            params["email"] = email
        if world is not None:
            params["world"] = world
        if server is not None:
            params["server"] = server
        if player is not None:
            params["player"] = player
        return self.call("list_cities", params)

    # --- Tasks ---
    def list_tasks(
        self,
        *,
        account_key: Optional[Any] = None,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
        include_finished: bool = False,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"include_finished": bool(include_finished)}
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        if email is not None:
            params["email"] = email
        if world is not None:
            params["world"] = world
        if server is not None:
            params["server"] = server
        if player is not None:
            params["player"] = player
        return self.call("list_tasks", params)

    def get_task(self, task_id: int) -> Dict[str, Any]:
        return self.call("get_task", {"task_id": int(task_id)})

    def start_task(
        self,
        task: str,
        config: Optional[Dict[str, Any]] = None,
        *,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
        account_key: Optional[Any] = None,
        custom_path: Optional[str] = None,
        action_label: Optional[str] = None,
        prepared: bool = False,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"task": task, "config": config or {}}
        if prepared:
            params["prepared"] = True
        if email is not None:
            params["email"] = email
        if world is not None:
            params["world"] = world
        if server is not None:
            params["server"] = server
        if player is not None:
            params["player"] = player
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        if custom_path is not None:
            params["custom_path"] = custom_path
        if action_label is not None:
            params["action_label"] = action_label
        return self.call("start_task", params)

    def stop_task(
        self,
        task_id: Optional[int] = None,
        *,
        all: bool = False,
        account_key: Optional[Any] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if task_id is not None:
            params["task_id"] = int(task_id)
        if all:
            params["all"] = True
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        return self.call("stop_task", params)

    def register_legacy_task(
        self,
        action: str,
        account_key: Any,
        os_pid: int,
        *,
        config: Optional[Dict[str, Any]] = None,
        status: str = "started",
        info: str = "",
    ) -> Dict[str, Any]:
        return self.call(
            "register_legacy_task",
            {
                "action": action,
                "account_key": account_key_to_list(account_key),
                "os_pid": int(os_pid),
                "config": config,
                "status": status,
                "info": info,
            },
        )

    def update_legacy_task(
        self,
        task_id: int,
        *,
        status: Optional[str] = None,
        info: Optional[str] = None,
        state: Optional[str] = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"task_id": int(task_id)}
        if status is not None:
            params["status"] = status
        if info is not None:
            params["info"] = info
        if state is not None:
            params["state"] = state
        if error is not None:
            params["error"] = error
        return self.call("update_legacy_task", params)

    # --- Logging & Events ---
    def set_log_level(self, level: Union[str, int]) -> Dict[str, Any]:
        return self.call("set_log_level", {"level": level})

    def get_logs(
        self, *, tail_bytes: Optional[int] = None, limit: Optional[int] = None
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if tail_bytes is not None:
            params["tail_bytes"] = int(tail_bytes)
        if limit is not None:
            params["limit"] = int(limit)
        return self.call("get_logs", params)

    def subscribe(
        self,
        *,
        events: Optional[Iterable[str]] = None,
        account_key: Optional[Any] = None,
        include_logs: bool = False,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"include_logs": bool(include_logs)}
        if events is not None:
            params["events"] = list(events)
        if account_key is not None:
            params["account_key"] = account_key_to_list(account_key)
        return self.call("subscribe", params)

    def unsubscribe(self) -> Dict[str, Any]:
        return self.call("unsubscribe")

    def proxy_session(
        self,
        account_key_or_info: Union[Dict[str, Any], Tuple[Any, ...], List[Any]],
        *,
        word: Optional[str] = None,
        host: Optional[str] = None,
        task_id: Optional[int] = None,
    ) -> "SyncProxySession":
        return SyncProxySession(
            self, account_key_or_info, word=word, host=host, task_id=task_id
        )


# ---------------------------------------------------------------------------
# AsyncProxySession & SyncProxySession
# ---------------------------------------------------------------------------

def _is_action(url: str, *params: Optional[Dict[str, Any]]) -> bool:
    return re.search(r"(^|[?&])action=", url) is not None or any(
        "action" in p for p in params if p
    )


def _is_building_page(url: str, params: Optional[Dict[str, Any]]) -> bool:
    """The costs of a building, or what can be built in a free place"""
    match = re.search(r"(?:^|[?&])view=(\w+)", url)
    view = match.group(1) if match else (params or {}).get("view")
    return view in ("buildingDetail", "buildingGround") and not _is_action(url, params)


class AsyncProxySession:
    """Async Session-compatible proxy delegating operations over AsyncExecutorClient."""

    def __init__(
        self,
        client: AsyncExecutorClient,
        account_key_or_info: Union[Dict[str, Any], Tuple[Any, ...], List[Any]],
        *,
        word: Optional[str] = None,
        host: Optional[str] = None,
        task_id: Optional[int] = None,
    ):
        meta = _extract_proxy_meta(account_key_or_info, word=word, host=host)
        self._executor_client = client
        self.account_key = meta["account_key"]
        self.mail = meta["mail"]
        self.username = meta["username"]
        self.mundo = meta["mundo"]
        self.servidor = meta["servidor"]
        self.word = meta["word"]
        self.host = meta["host"]
        self.urlBase = meta["urlBase"]
        self._proxy_info: Dict[str, Any] = meta["proxy"]
        self.user_agent: str = meta["user_agent"]
        self.api_user_agent: str = meta["api_user_agent"]
        self.locale: str = meta["locale"]
        self.gf_lang: str = meta["gf_lang"]
        self.timezone_id: str = meta["timezone_id"]
        self.login_servidor: str = meta["login_servidor"]
        self.account_group: str = meta["account_group"]
        self.padre = True
        self.logged = True
        self._task_id = task_id
        self._last_status: str = ""
        self._bg_tasks: Set[asyncio.Task] = set()
        self._pages: Optional[Dict[Any, str]] = None
        self._city_to_open: Optional[str] = None
        self.logger = getLogger(__name__)

    def rememberPages(self) -> None:
        """Keep the pages of the cities and of their buildings read from now on and return
        them again instead of asking the game for them, until this session does an action in
        the game. For a session that lasts one launch of a function."""
        self._pages = {}
        self._city_to_open = None

    def _forget_pages(self) -> None:
        if self._pages is not None:
            self._pages = {}

    async def _open_pending_city(self) -> None:
        """Reading a city also selects it in the game, and other pages show the selected
        city: when its page was not asked for again, select it before the next request."""
        url, self._city_to_open = self._city_to_open, None
        if url is not None:
            await self._executor_client.session_http(self.account_key, "GET", url)

    def _schedule_async_task_update(
        self,
        task_id: int,
        *,
        status: Optional[str] = None,
        info: Optional[str] = None,
    ) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if loop.is_closed():
            return

        async def _send() -> None:
            try:
                await self._executor_client.update_legacy_task(
                    task_id, status=status, info=info
                )
            except Exception:
                pass

        task = loop.create_task(_send())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def get(
        self,
        url: str = "",
        params: Optional[Dict[str, Any]] = None,
        ignoreExpire: bool = False,
        noIndex: bool = False,
        fullResponse: bool = False,
        noQuery: bool = False,
        **_kwargs: Any,
    ) -> Union[str, ProxyResponse]:
        remember = (
            self._pages is not None
            and re.fullmatch(re.escape(config.city_url) + r"\d+", url) is not None
            and not (params or ignoreExpire or noIndex or fullResponse or noQuery or _kwargs)
        )
        if remember:
            if url in self._pages:
                self._city_to_open = url
                return self._pages[url]
            self._city_to_open = None
        else:
            await self._open_pending_city()
        res = await self._executor_client.session_http(
            self.account_key,
            "GET",
            url,
            params=params,
            ignore_expire=ignoreExpire,
            no_index=noIndex,
            full_response=fullResponse,
            no_query=noQuery,
            allow_redirects=_extract_allow_redirects(_kwargs, default=True),
        )
        if remember:
            self._pages[url] = res.get("text", "")
        elif _is_action(url, params):
            self._forget_pages()
        return ProxyResponse(res) if fullResponse else res.get("text", "")

    async def post(
        self,
        url: str = "",
        payloadPost: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        ignoreExpire: bool = False,
        noIndex: bool = False,
        fullResponse: bool = False,
        noQuery: bool = False,
        **_kwargs: Any,
    ) -> Union[str, ProxyResponse]:
        page_key = None
        if (
            self._pages is not None
            and _is_building_page(url, params)
            and not (payloadPost or ignoreExpire or fullResponse or noQuery or _kwargs)
        ):
            page_key = (url, noIndex, tuple(sorted((k, str(v)) for k, v in (params or {}).items())))
            if page_key in self._pages:
                return self._pages[page_key]
        await self._open_pending_city()
        res = await self._executor_client.session_http(
            self.account_key,
            "POST",
            url,
            params=params,
            payload=payloadPost,
            ignore_expire=ignoreExpire,
            no_index=noIndex,
            full_response=fullResponse,
            no_query=noQuery,
            allow_redirects=_extract_allow_redirects(_kwargs, default=True),
        )
        if page_key is not None:
            self._pages[page_key] = res.get("text", "")
        elif _is_action(url, params, payloadPost):
            self._forget_pages()
        return ProxyResponse(res) if fullResponse else res.get("text", "")

    async def raw_request(
        self,
        method: str,
        url: str = "",
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        allow_redirects: bool = True,
        noIndex: bool = False,
        noQuery: bool = False,
        **_kwargs: Any,
    ) -> ProxyResponse:
        redirects = (
            bool(_kwargs["follow_redirects"])
            if "follow_redirects" in _kwargs and _kwargs["follow_redirects"] is not None
            else bool(allow_redirects)
        )
        await self._open_pending_city()
        self._forget_pages()
        res = await self._executor_client.session_http(
            self.account_key,
            method,
            url,
            params=params,
            payload=payload,
            no_index=noIndex,
            full_response=True,
            no_query=noQuery,
            raw=True,
            allow_redirects=redirects,
        )
        return ProxyResponse(res)

    async def getSessionData(self) -> Dict[str, Any]:
        res = await self._executor_client.session_data_get(self.account_key)
        data = res.get("data") or {}
        if isinstance(data, dict) and isinstance(data.get("proxy"), dict):
            self._proxy_info = dict(data["proxy"])
        return data

    async def setSessionData(
        self,
        sessionData: Dict[str, Any],
        shared: bool = False,
        keep_process_list: bool = True,
    ) -> None:
        if isinstance(sessionData, dict) and isinstance(sessionData.get("proxy"), dict):
            self._proxy_info = dict(sessionData["proxy"])
        await self._executor_client.session_data_set(
            self.account_key,
            sessionData,
            shared=shared,
            keep_process_list=keep_process_list,
        )

    async def setProxy(self, conf: Optional[Dict[str, str]]) -> None:
        self._proxy_info = {"set": bool(conf), "conf": conf or {}}
        await self._executor_client.set_account_proxy(self.account_key, conf)

    async def deleteSessionData(self) -> None:
        await self.setSessionData({}, keep_process_list=False)

    async def import_ikariam_cookie(self, cookie: str) -> Dict[str, Any]:
        return await self._executor_client.session_import_cookie(self.account_key, cookie)

    def setStatus(self, message: str) -> None:
        """Synchronously update task status (matches ``AsyncSession.setStatus``)."""
        self._last_status = str(message)
        if self._task_id is not None:
            self._schedule_async_task_update(self._task_id, status=self._last_status)

    def updateProcessEntry(self, pid: int, **fields: Any) -> None:
        tid = self._task_id if self._task_id is not None else pid
        status = fields.get("status")
        info = fields.get("info")
        if status is not None or info is not None:
            self._schedule_async_task_update(tid, status=status, info=info)

    def warmConnections(self, count: int = 6) -> None:
        """No-op retained for ``AsyncSession`` API parity."""
        return None

    def isExpired(self, html: str) -> bool:
        return "index.php?logout" in html or '<a class="logout"' in html

    def logout(self) -> None:
        return None


class SyncProxySession:
    """Sync Session-compatible proxy delegating operations over ExecutorClient."""

    def __init__(
        self,
        client: ExecutorClient,
        account_key_or_info: Union[Dict[str, Any], Tuple[Any, ...], List[Any]],
        *,
        word: Optional[str] = None,
        host: Optional[str] = None,
        task_id: Optional[int] = None,
    ):
        meta = _extract_proxy_meta(account_key_or_info, word=word, host=host)
        self._executor_client = client
        self.account_key = meta["account_key"]
        self.mail = meta["mail"]
        self.username = meta["username"]
        self.mundo = meta["mundo"]
        self.servidor = meta["servidor"]
        self.word = meta["word"]
        self.host = meta["host"]
        self.urlBase = meta["urlBase"]
        self._proxy_info: Dict[str, Any] = meta["proxy"]
        self.user_agent: str = meta["user_agent"]
        self.api_user_agent: str = meta["api_user_agent"]
        self.locale: str = meta["locale"]
        self.gf_lang: str = meta["gf_lang"]
        self.timezone_id: str = meta["timezone_id"]
        self.login_servidor: str = meta["login_servidor"]
        self.account_group: str = meta["account_group"]
        self.padre = True
        self.logged = True
        self._task_id = task_id
        self._last_status: str = ""
        self.logger = getLogger(__name__)

    def get(
        self,
        url: str = "",
        params: Optional[Dict[str, Any]] = None,
        ignoreExpire: bool = False,
        noIndex: bool = False,
        fullResponse: bool = False,
        noQuery: bool = False,
        **_kwargs: Any,
    ) -> Union[str, ProxyResponse]:
        res = self._executor_client.session_http(
            self.account_key,
            "GET",
            url,
            params=params,
            ignore_expire=ignoreExpire,
            no_index=noIndex,
            full_response=fullResponse,
            no_query=noQuery,
            allow_redirects=_extract_allow_redirects(_kwargs, default=True),
        )
        return ProxyResponse(res) if fullResponse else res.get("text", "")

    def post(
        self,
        url: str = "",
        payloadPost: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        ignoreExpire: bool = False,
        noIndex: bool = False,
        fullResponse: bool = False,
        noQuery: bool = False,
        **_kwargs: Any,
    ) -> Union[str, ProxyResponse]:
        res = self._executor_client.session_http(
            self.account_key,
            "POST",
            url,
            params=params,
            payload=payloadPost,
            ignore_expire=ignoreExpire,
            no_index=noIndex,
            full_response=fullResponse,
            no_query=noQuery,
            allow_redirects=_extract_allow_redirects(_kwargs, default=True),
        )
        return ProxyResponse(res) if fullResponse else res.get("text", "")

    def raw_request(
        self,
        method: str,
        url: str = "",
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        allow_redirects: bool = True,
        noIndex: bool = False,
        noQuery: bool = False,
        **_kwargs: Any,
    ) -> ProxyResponse:
        redirects = (
            bool(_kwargs["follow_redirects"])
            if "follow_redirects" in _kwargs and _kwargs["follow_redirects"] is not None
            else bool(allow_redirects)
        )
        res = self._executor_client.session_http(
            self.account_key,
            method,
            url,
            params=params,
            payload=payload,
            no_index=noIndex,
            full_response=True,
            no_query=noQuery,
            raw=True,
            allow_redirects=redirects,
        )
        return ProxyResponse(res)

    def getSessionData(self) -> Dict[str, Any]:
        res = self._executor_client.session_data_get(self.account_key)
        data = res.get("data") or {}
        if isinstance(data, dict) and isinstance(data.get("proxy"), dict):
            self._proxy_info = dict(data["proxy"])
        return data

    def setSessionData(
        self,
        sessionData: Dict[str, Any],
        shared: bool = False,
        keep_process_list: bool = True,
    ) -> None:
        if isinstance(sessionData, dict) and isinstance(sessionData.get("proxy"), dict):
            self._proxy_info = dict(sessionData["proxy"])
        self._executor_client.session_data_set(
            self.account_key,
            sessionData,
            shared=shared,
            keep_process_list=keep_process_list,
        )

    def setProxy(self, conf: Optional[Dict[str, str]]) -> None:
        self._proxy_info = {"set": bool(conf), "conf": conf or {}}
        self._executor_client.set_account_proxy(self.account_key, conf)

    def deleteSessionData(self) -> None:
        self.setSessionData({}, keep_process_list=False)

    def import_ikariam_cookie(self, cookie: str) -> Dict[str, Any]:
        return self._executor_client.session_import_cookie(self.account_key, cookie)

    def setStatus(self, message: str) -> None:
        self._last_status = str(message)
        if self._task_id is not None:
            self._executor_client.update_legacy_task(self._task_id, status=self._last_status)

    def updateProcessEntry(self, pid: int, **fields: Any) -> None:
        tid = self._task_id if self._task_id is not None else pid
        status = fields.get("status")
        info = fields.get("info")
        if status is not None or info is not None:
            try:
                self._executor_client.update_legacy_task(tid, status=status, info=info)
            except Exception:
                pass

    def warmConnections(self, count: int = 6) -> None:
        """No-op retained for ``AsyncSession`` API parity."""
        return None

    def isExpired(self, html: str) -> bool:
        return "index.php?logout" in html or '<a class="logout"' in html

    def logout(self) -> None:
        return None

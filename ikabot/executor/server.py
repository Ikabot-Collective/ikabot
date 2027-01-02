#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Asyncio NDJSON IPC ExecutorServer hosting SessionManager, TaskManager, EventBus, and LogRingBuffer."""

import asyncio
import base64
from dataclasses import dataclass, field
import inspect
import logging
import os
import secrets
import time
from typing import Any, Dict, Optional, Set
import uuid

from ikabot import config
from ikabot.executor.context import (
    current_account_key,
    current_player,
    current_task_manager,
)
from ikabot.executor.protocol import (
    ERR_BAD_REQUEST,
    ERR_INTERNAL,
    ERR_INVALID_CONFIG,
    ERR_NOT_FOUND,
    ERR_SESSION_ERROR,
    ERR_SESSION_EXPIRED,
    ERR_TASK_ERROR,
    ERR_UNAUTHORIZED,
    ERR_UNKNOWN_ACTION,
    PROTOCOL_VERSION,
    STREAM_READER_LIMIT,
    ProtocolError,
    async_read_message,
    async_write_message,
    make_error_response,
    make_ok_response,
    normalize_account_key,
    remove_executor_info,
    session_account_key,
    write_executor_info,
)
from ikabot.executor.sessions import SessionManager
from ikabot.executor.tasks import EventBus, TaskManager
from ikabot.helpers.logging import ExecutorLogHandler, getLogger, set_root_log_level
from ikabot.helpers.sessionStorage import set_lobby_proxy
from ikabot.web.session import SessionExpiredError

logger = getLogger(__name__)

_TRADEGOODS = ("wood", "wine", "marble", "crystal", "sulfur")


def _current_log_level_name() -> str:
    """Return the Executor root logger's current effective level name (e.g. 'INFO')."""
    return str(logging.getLevelName(logging.getLogger().getEffectiveLevel()))


@dataclass
class _ClientConnection:
    conn_id: str
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    authenticated: bool = False
    client_name: str = "client"
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    event_task: Optional[asyncio.Task] = None
    in_flight: Set[asyncio.Task] = field(default_factory=set)
    closed: bool = False

    async def send(self, payload: Dict[str, Any]) -> None:
        if self.closed:
            return
        async with self.write_lock:
            if self.closed or self.writer.is_closing():
                return
            try:
                await async_write_message(self.writer, payload)
            except (ConnectionError, OSError, RuntimeError):
                self.closed = True


class ExecutorServer:
    """Single-process multi-account asyncio Executor server on 127.0.0.1:<port>."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        authkey: Optional[str] = None,
        data_dir: Optional[Any] = None,
        write_info: bool = True,
        reaper_interval: float = 5.0,
        log_buffer_size: int = 500,
    ):
        self.host = host
        self.port = int(port)
        self.authkey = authkey or secrets.token_hex(32)
        self.data_dir = data_dir
        self.write_info = write_info
        self.started_at: float = 0.0

        self.event_bus = EventBus()
        self.task_manager = TaskManager(self.event_bus, reaper_interval=reaper_interval)
        self.session_manager = SessionManager(self.task_manager, self.event_bus)
        self.task_manager.set_word_lookup(self.session_manager.get_word_for_account)

        self._log_handler = ExecutorLogHandler(
            max_records=log_buffer_size,
            on_record=lambda entry: self.event_bus.emit_threadsafe("log_record", entry),
        )
        self._log_handler_installed = False

        self._server: Optional[asyncio.AbstractServer] = None
        self._clients: Dict[str, _ClientConnection] = {}
        self._shutdown_event = asyncio.Event()
        self._force_shutdown = False
        self._stopped = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def is_running(self) -> bool:
        return self._server is not None and not self._stopped

    @property
    def shutdown_event(self) -> asyncio.Event:
        return self._shutdown_event

    def request_shutdown(self, force: bool = False) -> None:
        if force:
            self._force_shutdown = True
        self._shutdown_event.set()

    async def start(self) -> "ExecutorServer":
        loop = asyncio.get_running_loop()
        self._loop = loop
        self.event_bus.bind_loop(loop)
        self.task_manager.bind_loop(loop)
        self.session_manager.bind_loop(loop)

        self._server = await asyncio.start_server(
            self._handle_client,
            self.host,
            self.port,
            limit=STREAM_READER_LIMIT,
        )
        sockets = self._server.sockets
        if sockets:
            self.port = sockets[0].getsockname()[1]

        self.started_at = time.time()
        self._stopped = False
        self._force_shutdown = False
        self._shutdown_event.clear()

        if not self._log_handler_installed:
            logging.getLogger().addHandler(self._log_handler)
            self._log_handler_installed = True

        self.task_manager.start_reaper()

        if self.write_info:
            write_executor_info(
                {
                    "version": PROTOCOL_VERSION,
                    "pid": os.getpid(),
                    "host": self.host,
                    "port": self.port,
                    "authkey": self.authkey,
                    "started_at": self.started_at,
                    "ikabot_version": config.IKABOT_VERSION,
                },
                data_dir=self.data_dir,
            )

        logger.info("ExecutorServer listening on %s:%d (pid=%d)", self.host, self.port, os.getpid())
        return self

    async def serve_forever(self) -> None:
        """Wait until shutdown is requested, then gracefully stop the server."""
        await self._shutdown_event.wait()
        await self.stop(timeout=0.5 if self._force_shutdown else 5.0)

    async def stop(self, timeout: float = 5.0) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._shutdown_event.set()

        # Notify connected subscribers before closing sockets
        self.event_bus.emit("executor_stopping", {"executor_pid": os.getpid()})
        await asyncio.sleep(0.05)

        server = self._server
        self._server = None
        if server is not None:
            server.close()

        await self.task_manager.stop_all(timeout=timeout)
        await self.session_manager.aclose_all()

        # Close all client connections BEFORE awaiting server.wait_closed()
        # (Python 3.12+ wait_closed() blocks until active client transports close).
        for conn in list(self._clients.values()):
            await self._cleanup_connection(conn)
        self._clients.clear()

        if server is not None:
            close_clients = getattr(server, "close_clients", None)
            if callable(close_clients):
                try:
                    close_clients()
                except Exception:
                    pass
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=2.0)
            except Exception:
                pass

        if self._log_handler_installed:
            try:
                logging.getLogger().removeHandler(self._log_handler)
            except Exception:
                pass
            self._log_handler_installed = False

        if self.write_info:
            remove_executor_info(
                expected_pid=os.getpid(),
                expected_port=self.port,
                data_dir=self.data_dir,
            )

    async def _cleanup_connection(self, conn: _ClientConnection) -> None:
        conn.closed = True
        self.event_bus.unsubscribe(conn.conn_id)
        if conn.event_task is not None and not conn.event_task.done():
            conn.event_task.cancel()
            try:
                await conn.event_task
            except asyncio.CancelledError:
                pass
        conn.event_task = None
        for t in list(conn.in_flight):
            if not t.done():
                t.cancel()
        if conn.in_flight:
            await asyncio.gather(*conn.in_flight, return_exceptions=True)
        conn.in_flight.clear()
        try:
            conn.writer.close()
            await asyncio.wait_for(conn.writer.wait_closed(), timeout=1.0)
        except Exception:
            pass

    async def _event_forwarder(self, conn: _ClientConnection, queue: asyncio.Queue) -> None:
        try:
            while not conn.closed:
                event_msg = await queue.get()
                await conn.send(event_msg)
        except asyncio.CancelledError:
            return
        except Exception:
            return

    def _verify_authkey(self, provided: Any) -> bool:
        if not isinstance(provided, str) or not provided:
            return False
        return secrets.compare_digest(provided, self.authkey)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        conn = _ClientConnection(
            conn_id=uuid.uuid4().hex,
            reader=reader,
            writer=writer,
        )
        self._clients[conn.conn_id] = conn
        try:
            while not conn.closed:
                try:
                    msg = await async_read_message(reader)
                except ProtocolError as exc:
                    await conn.send(make_error_response(None, str(exc), exc.code))
                    break
                except (ConnectionError, OSError):
                    break

                if msg is None:
                    break

                req_id = msg.get("id")
                action = msg.get("action")
                raw_params = msg.get("params")
                if raw_params is not None and not isinstance(raw_params, dict):
                    await conn.send(
                        make_error_response(req_id, "'params' must be a JSON object.", ERR_BAD_REQUEST)
                    )
                    continue
                params = dict(raw_params) if isinstance(raw_params, dict) else {}

                if not isinstance(action, str) or not action:
                    await conn.send(
                        make_error_response(req_id, "Missing or invalid 'action'.", ERR_BAD_REQUEST)
                    )
                    continue

                if not conn.authenticated:
                    provided_key = msg.get("authkey")
                    if provided_key is None:
                        provided_key = params.get("authkey")
                    if not self._verify_authkey(provided_key):
                        await conn.send(
                            make_error_response(req_id, "Unauthorized RPC request.", ERR_UNAUTHORIZED)
                        )
                        break

                    if action == "auth":
                        conn.authenticated = True
                        conn.client_name = str(
                            msg.get("client_name") or params.get("client_name") or "client"
                        )
                        await conn.send(
                            make_ok_response(
                                req_id,
                                {
                                    "authenticated": True,
                                    "executor_pid": os.getpid(),
                                    "version": PROTOCOL_VERSION,
                                    "ikabot_version": config.IKABOT_VERSION,
                                },
                            )
                        )
                        continue
                    # One-shot request carrying valid authkey: execute inline and continue (client closes after reading)
                    resp = await self._execute_rpc(conn, action, params, req_id)
                    await self._send_reply_and_post_hooks(conn, action, params, resp)
                    continue

                # Authenticated persistent connection
                if action == "auth":
                    conn.client_name = str(
                        msg.get("client_name") or params.get("client_name") or conn.client_name
                    )
                    await conn.send(
                        make_ok_response(
                            req_id,
                            {
                                "authenticated": True,
                                "executor_pid": os.getpid(),
                                "version": PROTOCOL_VERSION,
                                "ikabot_version": config.IKABOT_VERSION,
                            },
                        )
                    )
                    continue

                if action in ("subscribe", "unsubscribe"):
                    # Apply subscription inline so events emitted immediately after the
                    # response are guaranteed to be queued for this connection.
                    resp = await self._execute_rpc(conn, action, params, req_id)
                    await conn.send(resp)
                    continue

                # Multiplex all other RPCs concurrently on this connection
                rpc_task = asyncio.create_task(
                    self._dispatch_and_reply(conn, action, params, req_id)
                )
                conn.in_flight.add(rpc_task)
                rpc_task.add_done_callback(conn.in_flight.discard)
        finally:
            self._clients.pop(conn.conn_id, None)
            await self._cleanup_connection(conn)

    async def _send_reply_and_post_hooks(
        self,
        conn: _ClientConnection,
        action: str,
        params: Dict[str, Any],
        resp: Dict[str, Any],
    ) -> None:
        await conn.send(resp)
        if action == "shutdown" and resp.get("status") == "ok":
            self.request_shutdown(bool(params.get("force", False)))

    async def _dispatch_and_reply(
        self,
        conn: _ClientConnection,
        action: str,
        params: Dict[str, Any],
        req_id: Any,
    ) -> None:
        resp = await self._execute_rpc(conn, action, params, req_id)
        await self._send_reply_and_post_hooks(conn, action, params, resp)

    async def _execute_rpc(
        self,
        conn: _ClientConnection,
        action: str,
        params: Dict[str, Any],
        req_id: Any,
    ) -> Dict[str, Any]:
        try:
            result = await self.handle_action(conn, action, params)
            return make_ok_response(req_id, result)
        except ProtocolError as exc:
            return make_error_response(req_id, str(exc), exc.code)
        except SessionExpiredError as exc:
            return make_error_response(req_id, str(exc), ERR_SESSION_EXPIRED)
        except KeyError as exc:
            return make_error_response(req_id, str(exc).strip("'"), ERR_NOT_FOUND)
        except ValueError as exc:
            code = ERR_INVALID_CONFIG if action == "start_task" else ERR_BAD_REQUEST
            return make_error_response(req_id, str(exc), code)
        except RuntimeError as exc:
            code = (
                ERR_SESSION_ERROR
                if action in ("attach_session", "login_with_token", "list_lobby_accounts", "session_http", "list_cities")
                else ERR_TASK_ERROR
            )
            return make_error_response(req_id, str(exc), code)
        except Exception as exc:
            logger.error("RPC action %r failed", action, exc_info=True)
            return make_error_response(req_id, str(exc), ERR_INTERNAL)

    async def handle_action(
        self,
        conn: _ClientConnection,
        action: str,
        params: Dict[str, Any],
    ) -> Dict[str, Any]:
        # --- Lifecycle ---
        if action == "ping":
            return {
                "executor_pid": os.getpid(),
                "version": config.IKABOT_VERSION,
                "protocol_version": PROTOCOL_VERSION,
                "uptime": max(0.0, time.time() - self.started_at),
                "task_count": self.task_manager.count_running(),
                "session_count": len(self.session_manager.active_sessions()),
                "client_count": len(self._clients),
                "log_level": _current_log_level_name(),
            }

        if action == "shutdown":
            force = bool(params.get("force", False))
            # request_shutdown(force) is triggered in _send_reply_and_post_hooks
            # only AFTER conn.send(resp) finishes draining the shutdown ACK.
            return {"stopping": True, "executor_pid": os.getpid(), "force": force}

        # --- Multi-Account & Sessions ---
        if action == "list_sessions":
            return self.session_manager.list_sessions()

        if action == "list_saved_accounts":
            return await asyncio.to_thread(self.session_manager.list_saved_accounts)

        if action == "login_with_token":
            gf_token = params.get("gf_token")
            if not gf_token:
                raise ValueError("'gf_token' is required.")
            return await self.session_manager.login_with_token(
                gf_token, email=params.get("email"), proxy=params.get("proxy")
            )

        if action == "list_lobby_accounts":
            email = params.get("email")
            if email is None:
                raise ValueError("'email' is required.")
            return await self.session_manager.list_lobby_accounts(email)

        if action == "attach_session":
            return await self.session_manager.attach_session(
                email=params.get("email"),
                world=params.get("world"),
                server=params.get("server"),
                player=params.get("player"),
                account_id=params.get("account_id"),
                cookies=params.get("cookies"),
                user_agent=params.get("user_agent"),
                locale=params.get("locale"),
                gf_lang=params.get("gf_lang"),
                timezone_id=params.get("timezone_id"),
                account=params.get("account"),
                login_servidor=params.get("login_servidor"),
                account_group=params.get("account_group"),
                word=params.get("word"),
                verify=bool(params.get("verify", False)),
                force_refresh=bool(params.get("force_refresh", False)),
            )

        if action == "detach_session":
            ak = params.get("account_key")
            if ak is None:
                raise ValueError("'account_key' is required.")
            return await self.session_manager.detach_session(
                ak, stop_tasks=bool(params.get("stop_tasks", False))
            )

        if action == "session_http":
            return await self._rpc_session_http(params)

        if action == "session_data_get":
            ak = params.get("account_key")
            if ak is None:
                raise ValueError("'account_key' is required.")
            sess = self.session_manager.get_session(ak, allow_expired=True)
            data = await asyncio.to_thread(sess.getSessionData)
            return {"data": data}

        if action == "session_data_set":
            ak = params.get("account_key")
            if ak is None:
                raise ValueError("'account_key' is required.")
            data = params.get("data")
            if not isinstance(data, dict):
                raise ValueError("'data' must be a dict.")
            sess = self.session_manager.get_session(ak, allow_expired=True)
            await asyncio.to_thread(
                sess.setSessionData,
                data,
                shared=bool(params.get("shared", False)),
                keep_process_list=bool(params.get("keep_process_list", True)),
            )
            return {"ok": True}

        if action == "set_account_proxy":
            ak = params.get("account_key")
            if ak is None:
                raise ValueError("'account_key' is required.")
            await asyncio.to_thread(
                self.session_manager.set_account_proxy, ak, params.get("conf")
            )
            return {"ok": True}

        if action == "set_lobby_proxy":
            await asyncio.to_thread(
                set_lobby_proxy, params.get("email") or "", params.get("conf")
            )
            return {"ok": True}

        if action == "session_import_cookie":
            ak = params.get("account_key")
            cookie = params.get("cookie")
            if ak is None or not cookie:
                raise ValueError("'account_key' and 'cookie' are required.")
            sess = self.session_manager.get_session(ak, allow_expired=True)
            res = sess.import_ikariam_cookie(cookie)
            if inspect.isawaitable(res):
                res = await res
            if res.get("ok"):
                # Mark session active again if it had expired
                self.session_manager.register_session(sess, emit_event=True)
            return res

        if action == "list_cities":
            return await self._rpc_list_cities(params)

        # --- Tasks ---
        if action == "list_tasks":
            tasks = self.task_manager.list_tasks(
                account_key=params.get("account_key"),
                email=params.get("email"),
                world=params.get("world"),
                server=params.get("server"),
                player=params.get("player"),
                include_finished=bool(params.get("include_finished", False)),
            )
            return {"tasks": tasks}

        if action == "get_task":
            tid = params.get("task_id")
            if tid is None:
                raise ValueError("'task_id' is required.")
            rec = self.task_manager.get_task(int(tid))
            if rec is None:
                raise KeyError(f"Task {tid} not found.")
            return {"task": rec.to_dict()}

        if action == "start_task":
            task_name = params.get("task")
            if not task_name:
                raise ValueError("'task' is required.")
            sess = await self.session_manager.get_or_create_session(
                email=params.get("email"),
                world=params.get("world"),
                server=params.get("server"),
                player=params.get("player"),
                account_key=params.get("account_key"),
            )
            rec = await self.task_manager.start_task_by_name(
                sess,
                task_name,
                config=params.get("config") or {},
                custom_path=params.get("custom_path"),
                action_label=params.get("action_label"),
                prepared=bool(params.get("prepared", False)),
            )
            return {
                "task_id": rec.task_id,
                "pid": rec.task_id,
                "executor_pid": os.getpid(),
                "task": rec.action,
                "email": getattr(sess, "mail", "") or "",
                "world": f"s{sess.mundo}-{sess.servidor}",
                "username": getattr(sess, "username", ""),
                "account_key": list(rec.account_key),
            }

        if action == "stop_task":
            task_id = params.get("task_id")
            stop_all = bool(params.get("all", False))
            account_key = params.get("account_key")
            if task_id is None and not stop_all and account_key is None:
                raise ValueError("Specify 'task_id', 'account_key', or 'all': true.")
            stopped = await self.task_manager.stop_tasks(
                task_id=int(task_id) if task_id is not None else None,
                account_key=account_key,
                stop_all=stop_all,
            )
            return {"stopped": stopped}

        if action == "register_legacy_task":
            action_name = params.get("action")
            ak = params.get("account_key")
            os_pid = params.get("os_pid")
            if not action_name or ak is None or os_pid is None:
                raise ValueError("'action', 'account_key', and 'os_pid' are required.")
            rec = self.task_manager.register_legacy_task(
                action=action_name,
                account_key=ak,
                os_pid=int(os_pid),
                config=params.get("config"),
                status=params.get("status", "started"),
                info=params.get("info", ""),
            )
            return {"task_id": rec.task_id, "pid": rec.task_id, "task": rec.to_dict()}

        if action == "update_legacy_task":
            tid = params.get("task_id")
            if tid is None:
                raise ValueError("'task_id' is required.")
            rec = self.task_manager.update_legacy_task(
                int(tid),
                status=params.get("status"),
                info=params.get("info"),
                state=params.get("state"),
                error=params.get("error"),
            )
            return {"task": rec.to_dict()}

        # --- Logging & Events ---
        if action == "set_log_level":
            level = params.get("level")
            if level is None:
                raise ValueError("'level' is required.")
            numeric = set_root_log_level(level)
            return {"level": logging.getLevelName(numeric), "levelno": numeric}

        if action == "get_logs":
            limit = params.get("limit")
            tail_bytes = params.get("tail_bytes")
            records = self._log_handler.get_records(
                limit=int(limit) if limit is not None else None
            )
            tail_text = ""
            if tail_bytes is not None and int(tail_bytes) > 0:
                tail_text = await asyncio.to_thread(_read_log_tail, int(tail_bytes))
            return {
                "records": records,
                "tail": tail_text,
                "log_file": config.LOGS_DIRECTORY_FILE,
                "log_level": _current_log_level_name(),
            }

        if action == "subscribe":
            events = params.get("events")
            ak = params.get("account_key")
            include_logs = bool(params.get("include_logs", False))
            queue = self.event_bus.subscribe(
                conn.conn_id,
                events=events,
                account_key=ak,
                include_logs=include_logs,
            )
            if conn.event_task is None or conn.event_task.done():
                conn.event_task = asyncio.create_task(self._event_forwarder(conn, queue))
            return {
                "subscribed": True,
                "events": list(events) if events is not None else None,
                "account_key": list(normalize_account_key(ak)) if ak is not None else None,
                "include_logs": include_logs,
            }

        if action == "unsubscribe":
            self.event_bus.unsubscribe(conn.conn_id)
            if conn.event_task is not None and not conn.event_task.done():
                conn.event_task.cancel()
            conn.event_task = None
            return {"subscribed": False}

        raise ProtocolError(f"Unknown RPC action: {action!r}", ERR_UNKNOWN_ACTION)

    async def _rpc_session_http(self, params: Dict[str, Any]) -> Dict[str, Any]:
        ak = params.get("account_key")
        if ak is None:
            raise ValueError("'account_key' is required.")
        norm_ak = normalize_account_key(ak)
        sess = self.session_manager.get_session(norm_ak)
        method = str(params.get("method") or "GET").upper()
        url = str(params.get("url") or "")
        q_params = params.get("params") or {}
        payload = params.get("payload") or {}
        ignore_expire = bool(params.get("ignore_expire", False))
        no_index = bool(params.get("no_index", False))
        full_response = bool(params.get("full_response", False))
        no_query = bool(params.get("no_query", False))
        raw = bool(params.get("raw", False))
        has_allow_redirects = "allow_redirects" in params and params["allow_redirects"] is not None
        allow_redirects = bool(params.get("allow_redirects", True))
        extra_kwargs: Dict[str, Any] = {}
        if has_allow_redirects:
            extra_kwargs["allow_redirects"] = allow_redirects

        tok_player = current_player.set(getattr(sess, "username", None))
        tok_ak = current_account_key.set(norm_ak)
        tok_tm = current_task_manager.set(self.task_manager)
        try:
            if raw:
                resp = sess.raw_request(
                    method,
                    url,
                    params=q_params if q_params else None,
                    payload=payload if payload else None,
                    allow_redirects=allow_redirects,
                    noIndex=no_index,
                    noQuery=no_query,
                )
            elif method == "GET":
                resp = sess.get(
                    url=url,
                    params=q_params,
                    ignoreExpire=ignore_expire,
                    noIndex=no_index,
                    fullResponse=True,
                    noQuery=no_query,
                    **extra_kwargs,
                )
            elif method == "POST":
                resp = sess.post(
                    url=url,
                    payloadPost=payload,
                    params=q_params,
                    ignoreExpire=ignore_expire,
                    noIndex=no_index,
                    fullResponse=True,
                    noQuery=no_query,
                    **extra_kwargs,
                )
            else:
                raise ValueError(f"Unsupported HTTP method: {method!r}")

            if inspect.isawaitable(resp):
                resp = await resp
        finally:
            current_task_manager.reset(tok_tm)
            current_account_key.reset(tok_ak)
            current_player.reset(tok_player)
        headers_dict = dict(getattr(resp, "headers", {}) or {})
        content_type = str(headers_dict.get("Content-Type") or headers_dict.get("content-type") or "").lower()
        include_b64 = (
            full_response
            or raw
            or content_type.startswith(("image/", "application/octet-stream"))
        )
        result: Dict[str, Any] = {
            "text": getattr(resp, "text", ""),
            "status_code": int(getattr(resp, "status_code", 200)),
            "headers": headers_dict,
            "url": str(getattr(resp, "url", "")),
        }
        if include_b64:
            content = getattr(resp, "content", b"")
            if isinstance(content, str):
                content = content.encode("utf-8")
            result["body_b64"] = base64.b64encode(content).decode("ascii")
        return result

    async def _rpc_list_cities(self, params: Dict[str, Any]) -> Dict[str, Any]:
        sess = await self.session_manager.get_or_create_session(
            email=params.get("email"),
            world=params.get("world"),
            server=params.get("server"),
            player=params.get("player"),
            account_key=params.get("account_key"),
        )
        from ikabot.helpers import pedirInfo
        from ikabot.helpers.varios import decodeUnicodeEscape

        ak = session_account_key(sess)
        tok_player = current_player.set(getattr(sess, "username", None))
        tok_ak = current_account_key.set(ak)
        tok_tm = current_task_manager.set(self.task_manager)
        try:
            pedirInfo.clear_city_cache(sess)
            res = pedirInfo.getIdsOfCities(sess)
            ids, cities = await res if inspect.isawaitable(res) else res
        finally:
            current_task_manager.reset(tok_tm)
            current_account_key.reset(tok_ak)
            current_player.reset(tok_player)
        city_list = [
            {
                "id": city_id,
                "name": decodeUnicodeEscape(cities[city_id]["name"]),
                "coords": cities[city_id]["coords"].strip().strip("[]"),
                "tradegood": _TRADEGOODS[int(cities[city_id]["tradegood"])],
            }
            for city_id in ids
        ]
        return {
            "email": getattr(sess, "mail", "") or "",
            "world": f"s{sess.mundo}-{sess.servidor}",
            "username": getattr(sess, "username", ""),
            "account_key": list(ak),
            "cities": city_list,
        }


def _read_log_tail(tail_bytes: int) -> str:
    log_path = config.LOGS_DIRECTORY_FILE
    if not os.path.isfile(log_path):
        return ""
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""

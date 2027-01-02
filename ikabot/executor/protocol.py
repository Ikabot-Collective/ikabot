#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""NDJSON wire protocol, discovery paths, startup lock, and frozen contract constants."""

import asyncio
import json
import os
import socket
import threading
import time
from typing import Any, BinaryIO, Dict, Iterable, List, Optional, Tuple, Union

import psutil

from ikabot.helpers.sessionStorage import (
    get_ikabot_dir,
    read_json_file,
    write_json_file,
)

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 16 * 1024 * 1024  # 16 MiB
STREAM_READER_LIMIT = 1024 * 1024  # 1 MiB chunk limit for StreamReader
IKABOT_EXECUTOR_DIR_ENV = "IKABOT_EXECUTOR_DIR"

# Error codes
ERR_UNAUTHORIZED = "UNAUTHORIZED"
ERR_BAD_REQUEST = "BAD_REQUEST"
ERR_UNKNOWN_ACTION = "UNKNOWN_ACTION"
ERR_NOT_FOUND = "NOT_FOUND"
ERR_INVALID_CONFIG = "INVALID_CONFIG"
ERR_SESSION_ERROR = "SESSION_ERROR"
ERR_SESSION_EXPIRED = "SESSION_EXPIRED"
ERR_TASK_ERROR = "TASK_ERROR"
ERR_INTERNAL = "INTERNAL_ERROR"
ERR_MESSAGE_TOO_LARGE = "MESSAGE_TOO_LARGE"

# Frozen RPC action names (Section 2.3)
FROZEN_ACTIONS = frozenset(
    {
        "auth",
        "ping",
        "shutdown",
        "list_sessions",
        "list_saved_accounts",
        "login_with_token",
        "list_lobby_accounts",
        "attach_session",
        "detach_session",
        "session_http",
        "session_data_get",
        "session_data_set",
        "set_account_proxy",
        "set_lobby_proxy",
        "session_import_cookie",
        "list_cities",
        "list_tasks",
        "get_task",
        "start_task",
        "stop_task",
        "register_legacy_task",
        "update_legacy_task",
        "set_log_level",
        "get_logs",
        "subscribe",
        "unsubscribe",
    }
)

# Frozen push event names (Section 2.3)
FROZEN_EVENTS = frozenset(
    {
        "task_started",
        "task_status_changed",
        "task_info_changed",
        "task_finished",
        "task_failed",
        "task_cancelled",
        "session_attached",
        "session_detached",
        "session_expired",
        "log_record",
        "executor_stopping",
    }
)


class ProtocolError(Exception):
    """Error decoding, encoding, or validating an NDJSON protocol message."""

    def __init__(self, message: str, code: str = ERR_BAD_REQUEST):
        super().__init__(message)
        self.code = code


class RPCError(Exception):
    """Error returned by the Executor server for an RPC call."""

    def __init__(self, message: str, code: str = ERR_INTERNAL):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Canonical account_key helpers (Section 2.4)
# ---------------------------------------------------------------------------

def make_account_key(
    mail: Optional[str],
    username: Optional[str],
    mundo: Any,
    servidor: Optional[str],
) -> Tuple[str, str, str, str]:
    """Return canonical account_key tuple: (mail_lower, username, mundo, servidor)."""
    return (
        (mail or "").strip().lower(),
        str(username or ""),
        str(mundo if mundo is not None else ""),
        str(servidor or ""),
    )


def normalize_account_key(
    account_key: Union[Tuple[Any, ...], List[Any]]
) -> Tuple[str, str, str, str]:
    """Validate and normalize a 4-element account_key sequence."""
    if not isinstance(account_key, (tuple, list)) or len(account_key) != 4:
        raise ValueError(
            f"account_key must be a 4-element list/tuple [email, username, mundo, servidor], got {account_key!r}"
        )
    return make_account_key(
        account_key[0], account_key[1], account_key[2], account_key[3]
    )


def account_key_to_list(
    account_key: Union[Tuple[Any, ...], List[Any]]
) -> List[str]:
    """Return JSON-serializable 4-element list for an account_key."""
    return list(normalize_account_key(account_key))


def session_account_key(session: Any) -> Tuple[str, str, str, str]:
    """Extract canonical account_key from a Session or ProxySession."""
    return make_account_key(
        getattr(session, "mail", None),
        getattr(session, "username", None),
        getattr(session, "mundo", None),
        getattr(session, "servidor", None),
    )


# ---------------------------------------------------------------------------
# Discovery & Lock paths (Section 2.2)
# ---------------------------------------------------------------------------

def get_executor_dir(data_dir: Optional[Union[str, os.PathLike]] = None) -> str:
    """Return directory storing executor.json and executor.lock.

    Resolution order: explicit ``data_dir`` -> ``IKABOT_EXECUTOR_DIR`` env var -> ``~/.ikabot``.
    """
    if data_dir is not None:
        return os.fspath(data_dir)
    env_dir = os.environ.get(IKABOT_EXECUTOR_DIR_ENV)
    if env_dir:
        return env_dir
    return get_ikabot_dir()


def get_executor_info_path(
    data_dir: Optional[Union[str, os.PathLike]] = None
) -> str:
    """Return path to executor.json."""
    return os.path.join(get_executor_dir(data_dir), "executor.json")


def get_executor_lock_path(
    data_dir: Optional[Union[str, os.PathLike]] = None
) -> str:
    """Return path to executor.lock."""
    return os.path.join(get_executor_dir(data_dir), "executor.lock")


def write_executor_info(
    info: Dict[str, Any], data_dir: Optional[Union[str, os.PathLike]] = None
) -> str:
    """Atomically write executor.json and apply 0600 permissions where supported."""
    path = get_executor_info_path(data_dir)
    write_json_file(path, info)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def read_executor_info(
    data_dir: Optional[Union[str, os.PathLike]] = None
) -> Optional[Dict[str, Any]]:
    """Read and validate executor.json, returning None if missing or incomplete."""
    path = get_executor_info_path(data_dir)
    info = read_json_file(path, None)
    if not isinstance(info, dict):
        return None
    if not (
        info.get("pid")
        and info.get("host")
        and info.get("port")
        and info.get("authkey")
    ):
        return None
    return info


def remove_executor_info(
    expected_pid: Optional[int] = None,
    expected_port: Optional[int] = None,
    data_dir: Optional[Union[str, os.PathLike]] = None,
) -> bool:
    """Remove executor.json if it matches expected_pid/expected_port (when given)."""
    path = get_executor_info_path(data_dir)
    if not os.path.exists(path):
        return False
    try:
        if expected_pid is not None or expected_port is not None:
            info = read_json_file(path, {})
            if expected_pid is not None and info.get("pid") != expected_pid:
                return False
            if expected_port is not None and info.get("port") != expected_port:
                return False
        os.remove(path)
        return True
    except OSError:
        return False


_TRACKED_CHILDREN_LOCK = threading.Lock()
_TRACKED_CHILDREN: Dict[int, Any] = {}


def track_child_process(proc: Any) -> None:
    """Register a spawned ``subprocess.Popen`` handle so :func:`reap_child_pid`
    can reap it via ``proc.poll()`` without leaving POSIX zombies or emitting
    ``ResourceWarning``.
    """
    pid = getattr(proc, "pid", None)
    if not pid:
        return
    with _TRACKED_CHILDREN_LOCK:
        for old_pid in list(_TRACKED_CHILDREN.keys()):
            old_proc = _TRACKED_CHILDREN.get(old_pid)
            if old_proc is None:
                _TRACKED_CHILDREN.pop(old_pid, None)
                continue
            try:
                if old_proc.poll() is not None:
                    _TRACKED_CHILDREN.pop(old_pid, None)
            except Exception:
                _TRACKED_CHILDREN.pop(old_pid, None)
        _TRACKED_CHILDREN[int(pid)] = proc


def reap_child_pid(pid: int) -> None:
    """Best-effort non-blocking reap of an exited direct child process.

    Prevents Linux/POSIX ``<defunct>`` zombie processes from lingering in the
    process table after a daemon or legacy child exits.
    """
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return
    if pid_int <= 0:
        return

    with _TRACKED_CHILDREN_LOCK:
        tracked = _TRACKED_CHILDREN.get(pid_int)
    if tracked is not None:
        try:
            rc = tracked.poll()
        except Exception:
            rc = None
        if rc is not None:
            with _TRACKED_CHILDREN_LOCK:
                if _TRACKED_CHILDREN.get(pid_int) is tracked:
                    _TRACKED_CHILDREN.pop(pid_int, None)
        return

    if os.name == "nt":
        return
    waitpid = getattr(os, "waitpid", None)
    wnohang = getattr(os, "WNOHANG", None)
    if waitpid is None or wnohang is None:
        return
    try:
        waitpid(pid_int, wnohang)
    except (ChildProcessError, OSError):
        pass


def is_pid_alive(pid: int) -> bool:
    """Return True iff ``pid`` refers to a live, non-zombie OS process.

    Reaps direct exited children on POSIX first so zombies do not masquerade as
    running processes. Returns False for ``NoSuchProcess`` / ``STATUS_ZOMBIE``
    and True for ``AccessDenied`` (process exists under another privilege level).
    """
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False

    reap_child_pid(pid_int)
    try:
        proc = psutil.Process(pid_int)
        if proc.status() == psutil.STATUS_ZOMBIE:
            reap_child_pid(pid_int)
            return False
        return proc.is_running()
    except psutil.ZombieProcess:
        reap_child_pid(pid_int)
        return False
    except psutil.NoSuchProcess:
        return False
    except psutil.AccessDenied:
        return True
    except Exception:
        return psutil.pid_exists(pid_int)


class ExecutorStartupLock:
    """Cross-process exclusive lock file (executor.lock) using O_CREAT | O_EXCL
    with zombie-safe stale-PID detection via :func:`is_pid_alive`.
    """

    def __init__(
        self,
        data_dir: Optional[Union[str, os.PathLike]] = None,
        timeout: float = 10.0,
        stale_seconds: float = 15.0,
    ):
        self.data_dir = data_dir
        self.timeout = timeout
        self.stale_seconds = stale_seconds
        self.path = get_executor_lock_path(data_dir)
        self.acquired = False

    def __enter__(self) -> "ExecutorStartupLock":
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        deadline = time.monotonic() + self.timeout
        stale_retries_after_deadline = 0
        corrupt_min_age = min(1.0, max(0.0, float(self.stale_seconds)))
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, str(os.getpid()).encode("utf-8"))
                finally:
                    os.close(fd)
                self.acquired = True
                return self
            except FileExistsError:
                removed_stale = False
                try:
                    age = time.time() - os.path.getmtime(self.path)
                    stale_age = age > self.stale_seconds
                    with open(self.path, "r", encoding="utf-8") as f:
                        raw_pid = f.read().strip()
                    if raw_pid:
                        holder_pid = int(raw_pid)
                        if not is_pid_alive(holder_pid) or stale_age:
                            os.remove(self.path)
                            removed_stale = True
                    elif age > corrupt_min_age or stale_age:
                        # Empty lock file: only treat as corrupt once aged > 1s
                        # so we never steal a newly-created lock before os.write completes.
                        os.remove(self.path)
                        removed_stale = True
                except ValueError:
                    try:
                        age = time.time() - os.path.getmtime(self.path)
                        if age > corrupt_min_age or age > self.stale_seconds:
                            os.remove(self.path)
                            removed_stale = True
                    except OSError:
                        pass
                except FileNotFoundError:
                    if time.monotonic() < deadline:
                        continue
                except OSError:
                    pass

                if removed_stale:
                    if time.monotonic() < deadline:
                        continue
                    if stale_retries_after_deadline < 2:
                        stale_retries_after_deadline += 1
                        continue

                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out after {self.timeout}s waiting to acquire Executor startup lock {self.path!r}."
                    )
                time.sleep(0.05)

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.acquired:
            try:
                os.remove(self.path)
            except OSError:
                pass
            self.acquired = False


# ---------------------------------------------------------------------------
# Envelope builders (Section 2.3)
# ---------------------------------------------------------------------------

def make_request(
    req_id: Optional[Union[int, str]],
    action: str,
    params: Optional[Dict[str, Any]] = None,
    authkey: Optional[str] = None,
) -> Dict[str, Any]:
    msg: Dict[str, Any] = {"id": req_id, "action": action, "params": params or {}}
    if authkey is not None:
        msg["authkey"] = authkey
    return msg


def make_ok_response(
    req_id: Optional[Union[int, str]], result: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    return {
        "id": req_id,
        "type": "response",
        "status": "ok",
        "result": result if result is not None else {},
    }


def make_error_response(
    req_id: Optional[Union[int, str]],
    error: str,
    code: str = ERR_INTERNAL,
) -> Dict[str, Any]:
    return {
        "id": req_id,
        "type": "response",
        "status": "error",
        "error": str(error),
        "code": code,
    }


def make_event(
    event_name: str,
    data: Optional[Dict[str, Any]] = None,
    ts: Optional[float] = None,
) -> Dict[str, Any]:
    return {
        "type": "event",
        "event": event_name,
        "ts": ts if ts is not None else time.time(),
        "data": data if data is not None else {},
    }


# ---------------------------------------------------------------------------
# NDJSON framing: encode / decode / async / sync
# ---------------------------------------------------------------------------

def encode_message(
    payload: Dict[str, Any], max_bytes: int = MAX_MESSAGE_BYTES
) -> bytes:
    """Serialize a dict as a single UTF-8 NDJSON line terminated by '\\n'."""
    if not isinstance(payload, dict):
        raise ProtocolError("NDJSON message must be a JSON object.", ERR_BAD_REQUEST)
    try:
        raw = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"Failed to serialize NDJSON message: {exc}", ERR_BAD_REQUEST)
    if len(raw) > max_bytes:
        raise ProtocolError(
            f"NDJSON message size ({len(raw)} bytes) exceeds limit ({max_bytes} bytes).",
            ERR_MESSAGE_TOO_LARGE,
        )
    return raw


def decode_message(
    raw: bytes, max_bytes: int = MAX_MESSAGE_BYTES
) -> Dict[str, Any]:
    """Decode a single UTF-8 NDJSON line into a dict."""
    if len(raw) > max_bytes:
        raise ProtocolError(
            f"NDJSON message size ({len(raw)} bytes) exceeds limit ({max_bytes} bytes).",
            ERR_MESSAGE_TOO_LARGE,
        )
    line = raw.rstrip(b"\r\n")
    if not line:
        raise ProtocolError("Empty NDJSON message.", ERR_BAD_REQUEST)
    try:
        obj = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"Invalid NDJSON message: {exc}", ERR_BAD_REQUEST)
    if not isinstance(obj, dict):
        raise ProtocolError("NDJSON message must decode to a JSON object.", ERR_BAD_REQUEST)
    return obj


async def async_write_message(
    writer: asyncio.StreamWriter,
    payload: Dict[str, Any],
    max_bytes: int = MAX_MESSAGE_BYTES,
) -> None:
    """Write and drain a single NDJSON message to an asyncio StreamWriter."""
    data = encode_message(payload, max_bytes=max_bytes)
    writer.write(data)
    await writer.drain()


async def async_read_message(
    reader: asyncio.StreamReader, max_bytes: int = MAX_MESSAGE_BYTES
) -> Optional[Dict[str, Any]]:
    """Read a single NDJSON message from an asyncio StreamReader.

    Returns ``None`` on clean EOF. Raises ``ProtocolError`` on malformed JSON
    or messages exceeding ``max_bytes`` (regardless of StreamReader._limit).
    """
    buf = bytearray()
    while True:
        try:
            chunk = await reader.readuntil(b"\n")
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ProtocolError(
                    f"NDJSON message exceeded limit ({max_bytes} bytes).",
                    ERR_MESSAGE_TOO_LARGE,
                )
            break
        except asyncio.LimitOverrunError as exc:
            chunk = await reader.readexactly(exc.consumed)
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ProtocolError(
                    f"NDJSON message exceeded limit ({max_bytes} bytes).",
                    ERR_MESSAGE_TOO_LARGE,
                )
        except asyncio.IncompleteReadError as exc:
            if not buf and not exc.partial:
                return None
            buf.extend(exc.partial)
            if len(buf) > max_bytes:
                raise ProtocolError(
                    f"NDJSON message exceeded limit ({max_bytes} bytes).",
                    ERR_MESSAGE_TOO_LARGE,
                )
            break
    return decode_message(bytes(buf), max_bytes=max_bytes)


def sync_write_message(
    sock: socket.socket,
    payload: Dict[str, Any],
    max_bytes: int = MAX_MESSAGE_BYTES,
) -> None:
    """Write a single NDJSON message to a blocking socket."""
    sock.sendall(encode_message(payload, max_bytes=max_bytes))


def sync_read_message(
    source: Union[socket.socket, BinaryIO],
    max_bytes: int = MAX_MESSAGE_BYTES,
) -> Optional[Dict[str, Any]]:
    """Read a single NDJSON message from a binary file-like object (e.g. ``sock.makefile('rb')``)
    or a blocking socket (one-shot reads). Returns ``None`` on clean EOF.
    """
    if isinstance(source, socket.socket):
        buf = bytearray()
        while True:
            chunk = source.recv(1)
            if not chunk:
                if not buf:
                    return None
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ProtocolError(
                    f"NDJSON message exceeded limit ({max_bytes} bytes).",
                    ERR_MESSAGE_TOO_LARGE,
                )
            if chunk == b"\n":
                break
        return decode_message(bytes(buf), max_bytes=max_bytes)

    line = source.readline(max_bytes + 1)
    if not line:
        return None
    if len(line) > max_bytes:
        raise ProtocolError(
            f"NDJSON message exceeded limit ({max_bytes} bytes).",
            ERR_MESSAGE_TOO_LARGE,
        )
    return decode_message(line, max_bytes=max_bytes)

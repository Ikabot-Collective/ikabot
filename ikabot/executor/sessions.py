#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Multi-account SessionManager with isolated per-account sessions and expiry handling."""

import asyncio
from dataclasses import dataclass, field
import inspect
import os
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from ikabot.executor.context import (
    AccountKey,
    current_account_key,
    current_player,
    current_task_manager,
)
from ikabot.executor.protocol import (
    make_account_key,
    normalize_account_key,
    session_account_key,
)
from ikabot.executor.tasks import EventBus, TaskManager
from ikabot.helpers.logging import getLogger
from ikabot.helpers.sessionStorage import (
    find_user_file_for_email,
    get_lobby_proxy,
    get_user_file_path,
    get_users_dir,
    init_storage,
    read_json_file,
    session_data_lock,
    set_account_proxy,
    set_lobby_proxy,
    write_json_file,
)
from ikabot.web.session import (
    _extract_proxy_conf,
    Session,
    SessionExpiredError,
    clean_gf_token,
    parse_world_spec,
    validate_lobby_token,
)

logger = getLogger(__name__)


def _proxy_summary(data: Any) -> Dict[str, Any]:
    """Return a clean, JSON-serializable proxy summary of the saved data of an account."""
    proxy = data.get("proxy") if isinstance(data, dict) else None
    if isinstance(proxy, dict) and proxy.get("set"):
        return {"set": True, "conf": proxy.get("conf", {})}
    return {"set": False, "conf": {}}


def _extract_proxy_info(session: Any) -> Dict[str, Any]:
    """Return the proxy summary of a session."""
    try:
        return _proxy_summary(session.getSessionData())
    except Exception:
        return _proxy_summary(None)


def _format_lobby_accounts(
    email: str,
    accounts: List[Dict[str, Any]],
    servers: List[Dict[str, Any]],
    active_keys: set,
) -> List[Dict[str, Any]]:
    srv_by_group = {
        srv["accountGroup"]: (srv.get("name", ""), srv.get("language", ""))
        for srv in servers
        if isinstance(srv, dict) and "accountGroup" in srv
    }
    formatted: List[Dict[str, Any]] = []
    for acc in accounts:
        if not isinstance(acc, dict) or acc.get("blocked") is not False:
            continue
        server_info = acc.get("server") or {}
        mundo = str(server_info.get("number", ""))
        login_servidor = str(server_info.get("language", ""))
        account_group = acc.get("accountGroup", "")
        word, servidor = srv_by_group.get(account_group, (f"s{mundo}", login_servidor))
        name = str(acc.get("name", ""))
        ak = make_account_key(email, name, mundo, servidor)
        formatted.append(
            {
                "account_id": acc.get("id"),
                "name": name,
                "mundo": mundo,
                "servidor": servidor,
                "login_servidor": login_servidor,
                "word": word,
                "account_group": account_group,
                "last_login": acc.get("lastLogin"),
                "attached": ak in active_keys,
                "account_key": list(ak),
            }
        )
    return formatted


def _persist_lobby_token(email: str, gf_token: str) -> str:
    """Persist shared.lobby['gf-token-production'] to ~/.ikabot/users/<sanitized_email>.json."""
    init_storage()
    with session_data_lock():
        user_path = None
        if email:
            user_path, _ = find_user_file_for_email(email)
        if not user_path:
            user_path = get_user_file_path(email)
        user_data = read_json_file(user_path, {})
        if not isinstance(user_data, dict):
            user_data = {}
        user_data.setdefault("email", email)
        if not isinstance(user_data.get("shared"), dict):
            user_data["shared"] = {}
        if not isinstance(user_data["shared"].get("lobby"), dict):
            user_data["shared"]["lobby"] = {}
        user_data["shared"]["lobby"]["gf-token-production"] = gf_token
        if not isinstance(user_data.get("players"), dict):
            user_data["players"] = {}
        write_json_file(user_path, user_data)
    return user_path


def _session_matches(
    sess: Any,
    email: Optional[str],
    world: Optional[str],
    server: Optional[str],
    player: Optional[str] = None,
    account_id: Optional[Any] = None,
) -> bool:
    if sess is None or not getattr(sess, "logged", False):
        return False
    if account_id is not None and str(account_id).strip():
        sess_acc = getattr(sess, "account", None)
        if not isinstance(sess_acc, dict) or str(sess_acc.get("id", "")) != str(account_id).strip():
            return False
    if player and str(player).strip():
        sess_player = (getattr(sess, "username", None) or "").strip().lower()
        if sess_player != str(player).strip().lower():
            return False
    sess_mail = (getattr(sess, "mail", None) or "").strip().lower()
    if email and str(email).strip() and str(email).strip() != "default_user":
        if sess_mail != str(email).strip().lower():
            return False
    elif email == "default_user":
        if sess_mail != "":
            return False

    want_mundo, want_servidor, raw_world = parse_world_spec(world, server)
    if not raw_world and want_servidor is None:
        return True
    if want_servidor is not None:
        s_srv = (getattr(sess, "servidor", "") or "").lower()
        l_srv = (getattr(sess, "login_servidor", "") or "").lower()
        if want_servidor not in (s_srv, l_srv):
            return False
    if want_mundo is not None:
        return str(getattr(sess, "mundo", "")) == want_mundo
    if raw_world:
        return (getattr(sess, "word", "") or "").strip().lower() == raw_world.lower()
    return True


@dataclass
class _SessionEntry:
    account_key: AccountKey
    session: Any
    state: str = "active"  # "active" | "expired"
    attached_at: float = field(default_factory=time.time)
    expired_reason: Optional[str] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class SessionManager:
    """Manages N isolated Ikariam account sessions inside the single Executor."""

    def __init__(self, task_manager: TaskManager, event_bus: EventBus):
        self._task_manager = task_manager
        self._event_bus = event_bus
        self._sessions: Dict[AccountKey, _SessionEntry] = {}
        self._lock = threading.RLock()
        self._attach_lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._bg_tasks: Set[asyncio.Task] = set()
        self._deferred_sessions: List[Any] = []

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def get_word_for_account(self, account_key: Any) -> Optional[str]:
        """Return friendly world name (``word``) for an attached account, if known."""
        try:
            ak = normalize_account_key(account_key)
        except ValueError:
            return None
        with self._lock:
            entry = self._sessions.get(ak)
            if entry is None:
                return None
            word = getattr(entry.session, "word", None)
            return str(word) if word else None

    def _spawn_bg_task(self, coro: Any, *, name: Optional[str] = None) -> None:
        """Schedule a background coroutine with a strong reference until completion."""
        loop = self._loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
                self._loop = loop
            except RuntimeError:
                loop = None
        if loop is None or loop.is_closed():
            if inspect.iscoroutine(coro):
                coro.close()
            return

        def _create() -> None:
            if loop.is_closed():
                if inspect.iscoroutine(coro):
                    coro.close()
                return
            task = loop.create_task(coro, name=name)
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

        try:
            running = asyncio.get_running_loop()
            if running is loop:
                _create()
                return
        except RuntimeError:
            pass
        try:
            loop.call_soon_threadsafe(_create)
        except RuntimeError:
            if inspect.iscoroutine(coro):
                coro.close()

    def _summary(self, entry: _SessionEntry) -> Dict[str, Any]:
        sess = entry.session
        ak = entry.account_key
        mundo = str(getattr(sess, "mundo", ak[2]))
        servidor = str(getattr(sess, "servidor", ak[3]))
        return {
            "account_key": list(ak),
            "email": ak[0],
            "username": str(getattr(sess, "username", ak[1])),
            "mundo": mundo,
            "servidor": servidor,
            "word": str(getattr(sess, "word", f"s{mundo}-{servidor}")),
            "host": str(getattr(sess, "host", f"s{mundo}-{servidor}.ikariam.gameforge.com")),
            "state": entry.state,
            "proxy": _extract_proxy_info(sess),
            "task_count": self._task_manager.count_running(account_key=ak),
        }

    def _active_keys(self) -> set:
        with self._lock:
            return {ak for ak, entry in self._sessions.items() if entry.state == "active"}

    def active_sessions(self) -> List[_SessionEntry]:
        with self._lock:
            return [entry for entry in self._sessions.values() if entry.state == "active"]

    def register_session(self, session: Any, *, emit_event: bool = True) -> Dict[str, Any]:
        """Attach an already-constructed Session instance to this SessionManager."""
        ak = session_account_key(session)
        session._in_executor = True
        session._task_manager = self._task_manager
        session.on_expired = lambda _sess, reason, key=ak: self.handle_session_expired_threadsafe(
            key, reason
        )
        old_session = None
        with self._lock:
            old = self._sessions.get(ak)
            if old is not None and old.session is not session:
                old_session = old.session
            entry = _SessionEntry(account_key=ak, session=session, state="active")
            self._sessions[ak] = entry
            summary = self._summary(entry)
        if old_session is not None:
            self._close_or_defer_session(ak, old_session)
        if emit_event:
            self._event_bus.emit_threadsafe("session_attached", summary)
        return summary

    def _close_or_defer_session(self, ak: AccountKey, session: Any) -> None:
        """Close ``session`` immediately unless running tasks still reference it;
        otherwise defer ``aclose()`` until those tasks complete.
        """
        running_tasks = self._task_manager.get_running_asyncio_tasks(ak)
        if running_tasks:
            with self._lock:
                self._deferred_sessions.append(session)
            self._spawn_bg_task(
                self._wait_and_close_session(session, running_tasks),
                name="defer-close-session",
            )
            return
        self._schedule_close_session(session)

    async def _wait_and_close_session(
        self, session: Any, tasks: List[asyncio.Task]
    ) -> None:
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        finally:
            with self._lock:
                try:
                    self._deferred_sessions.remove(session)
                except ValueError:
                    pass
            await self._aclose_session(session)

    def _schedule_close_session(self, session: Any) -> None:
        if hasattr(session, "aclose") and inspect.iscoroutinefunction(session.aclose):
            loop = self._loop
            if loop is None:
                try:
                    loop = asyncio.get_running_loop()
                    self._loop = loop
                except RuntimeError:
                    loop = None
            if loop is not None and not loop.is_closed():
                self._spawn_bg_task(self._aclose_session(session), name="close-session")
                return
        self._close_http_session(session)

    async def _aclose_session(self, session: Any) -> None:
        if hasattr(session, "aclose"):
            try:
                res = session.aclose()
                if inspect.isawaitable(res):
                    await res
                return
            except Exception:
                pass
        self._close_http_session(session)

    def _close_http_session(self, session: Any) -> None:
        http_s = getattr(session, "s", None)
        if http_s is not None and hasattr(http_s, "close"):
            try:
                http_s.close()
            except Exception:
                pass

    def get_session(self, account_key: Any, *, allow_expired: bool = False) -> Any:
        ak = normalize_account_key(account_key)
        with self._lock:
            entry = self._sessions.get(ak)
        if entry is None:
            raise KeyError(f"No attached session for account_key={list(ak)}")
        if not allow_expired and entry.state != "active":
            raise SessionExpiredError(
                f"Session for {list(ak)} is {entry.state} ({entry.expired_reason or 'expired'}); please re-attach."
            )
        return entry.session

    def get_session_state(self, account_key: Any) -> Optional[str]:
        ak = normalize_account_key(account_key)
        with self._lock:
            entry = self._sessions.get(ak)
            return entry.state if entry is not None else None

    def list_sessions(self) -> Dict[str, Any]:
        with self._lock:
            entries = list(self._sessions.values())
        return {"sessions": [self._summary(e) for e in entries]}

    def list_saved_accounts(self) -> Dict[str, Any]:
        users_dir = get_users_dir()
        active_keys = self._active_keys()
        lobbies: List[Dict[str, Any]] = []
        if not os.path.isdir(users_dir):
            return {"lobbies": lobbies}

        for filename in sorted(os.listdir(users_dir)):
            if not filename.endswith(".json"):
                continue
            filepath = os.path.join(users_dir, filename)
            user_data = read_json_file(filepath, {})
            if not isinstance(user_data, dict):
                continue
            email = user_data.get("email")
            if email is None:
                email = "" if filename == "default_user.json" else filename[:-5]
            has_token = bool(
                (user_data.get("shared") or {})
                .get("lobby", {})
                .get("gf-token-production")
            )
            accounts_list: List[Dict[str, Any]] = []
            players = user_data.get("players", {})
            if isinstance(players, dict):
                for username, mundos in sorted(players.items()):
                    if not isinstance(mundos, dict):
                        continue
                    for mundo, srvs in sorted(mundos.items()):
                        if not isinstance(srvs, dict):
                            continue
                        for servidor, data in sorted(srvs.items()):
                            ak = make_account_key(email, username, mundo, servidor)
                            accounts_list.append(
                                {
                                    "account_key": list(ak),
                                    "username": str(username),
                                    "mundo": str(mundo),
                                    "servidor": str(servidor),
                                    "attached": ak in active_keys,
                                    "proxy": _proxy_summary(data),
                                }
                            )
            lobbies.append(
                {
                    "email": str(email),
                    "has_lobby_token": has_token,
                    "proxy": _proxy_summary(user_data),
                    "accounts": accounts_list,
                }
            )
        return {"lobbies": lobbies}

    def set_account_proxy(self, account_key: Any, conf: Optional[Dict[str, str]]) -> None:
        """Set the proxy of an account (``None``: no proxy), attached or not."""
        ak = normalize_account_key(account_key)
        with self._lock:
            entry = self._sessions.get(ak)
        if entry is not None:
            entry.session.setProxy(conf)
        else:
            set_account_proxy(*ak, conf)

    async def _validate_lobby_token(self, gf_token: str, proxy: Dict[str, Any]) -> Any:
        proxy_conf = _extract_proxy_conf({"proxy": proxy})
        res = validate_lobby_token(gf_token, **({"proxy_conf": proxy_conf} if proxy_conf else {}))
        return await res if inspect.isawaitable(res) else res

    async def login_with_token(
        self,
        gf_token: str,
        email: Optional[str] = None,
        proxy: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Save a lobby token.

        ``proxy`` is saved for its email and used from the first request (``{}``: no proxy).
        By default it is the one that ``email`` already has.
        """
        cleaned = clean_gf_token(gf_token)
        if not cleaned:
            raise ValueError("gf-token-production token cannot be empty.")

        me_json, accounts, servers = await self._validate_lobby_token(
            cleaned,
            {"set": True, "conf": proxy}
            if proxy is not None
            else await asyncio.to_thread(get_lobby_proxy, email) if email else {},
        )

        lobby_user_id = me_json.get("id")
        resolved_email = (
            (me_json.get("email") or "").strip()
            or (email or "").strip()
            or (f"lobby_{lobby_user_id}" if lobby_user_id is not None else "lobby_unknown")
        )

        if proxy is not None:
            await asyncio.to_thread(set_lobby_proxy, resolved_email, proxy)
        await asyncio.to_thread(_persist_lobby_token, resolved_email, cleaned)

        formatted = _format_lobby_accounts(
            resolved_email, accounts, servers, self._active_keys()
        )
        return {
            "email": resolved_email,
            "lobby_user_id": lobby_user_id,
            "accounts": formatted,
        }

    async def list_lobby_accounts(self, email: str) -> Dict[str, Any]:
        email_str = (email or "").strip()
        if email_str and email_str != "default_user":
            user_path, _ = find_user_file_for_email(email_str)
            if not user_path:
                raise ValueError(f"No saved lobby account found for '{email_str}'.")
        else:
            user_path = get_user_file_path("")
            if not os.path.exists(user_path):
                raise ValueError("No saved default_user lobby account found.")

        user_data = read_json_file(user_path, {})
        resolved_email = user_data.get("email") or ("" if email_str == "default_user" else email_str)
        gf_token = (
            (user_data.get("shared") or {})
            .get("lobby", {})
            .get("gf-token-production")
        )
        if not gf_token:
            raise ValueError(f"No saved gf-token-production found for '{resolved_email or 'default_user'}'.")

        me_json, accounts, servers = await self._validate_lobby_token(
            gf_token, user_data.get("proxy") or {}
        )
        formatted = _format_lobby_accounts(
            resolved_email, accounts, servers, self._active_keys()
        )
        return {
            "email": resolved_email,
            "lobby_user_id": me_json.get("id"),
            "accounts": formatted,
        }

    async def _call_from_saved_with_context(
        self,
        *,
        mail: Optional[str],
        world: Optional[str],
        server: Optional[str],
        player: Optional[str],
        account_id: Optional[Any] = None,
        user_agent: Optional[str] = None,
        locale: Optional[str] = None,
        gf_lang: Optional[str] = None,
        timezone_id: Optional[str] = None,
        account_key: Optional[AccountKey] = None,
    ) -> Any:
        want_mundo, want_servidor, _ = parse_world_spec(world, server)
        ctx_ak = account_key
        if ctx_ak is None and player and want_mundo and want_servidor:
            ctx_ak = make_account_key(mail, player, want_mundo, want_servidor)
        ctx_player = player or (ctx_ak[1] if ctx_ak and ctx_ak[1] else None)

        from_saved_kwargs: Dict[str, Any] = {
            "mail": mail,
            "world": world,
            "server": server,
            "player": player,
        }
        if account_id is not None:
            from_saved_kwargs["account_id"] = account_id
        if user_agent is not None:
            from_saved_kwargs["user_agent"] = user_agent
        if locale is not None:
            from_saved_kwargs["locale"] = locale
        if gf_lang is not None:
            from_saved_kwargs["gf_lang"] = gf_lang
        if timezone_id is not None:
            from_saved_kwargs["timezone_id"] = timezone_id

        tok_player = current_player.set(ctx_player)
        tok_ak = current_account_key.set(ctx_ak)
        tok_tm = current_task_manager.set(self._task_manager)
        try:
            sess_res = Session.from_saved(**from_saved_kwargs)
            return await sess_res if inspect.isawaitable(sess_res) else sess_res
        finally:
            current_task_manager.reset(tok_tm)
            current_account_key.reset(tok_ak)
            current_player.reset(tok_player)

    async def attach_session(
        self,
        *,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
        account_id: Optional[Any] = None,
        cookies: Optional[Dict[str, str]] = None,
        user_agent: Optional[str] = None,
        locale: Optional[str] = None,
        gf_lang: Optional[str] = None,
        timezone_id: Optional[str] = None,
        account: Optional[Dict[str, Any]] = None,
        login_servidor: Optional[str] = None,
        account_group: Optional[str] = None,
        word: Optional[str] = None,
        verify: bool = False,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """Attach or refresh one game account in SessionManager."""
        if cookies is not None:
            want_mundo, want_servidor, _ = parse_world_spec(world, server)
            if account and isinstance(account, dict):
                srv_obj = account.get("server") or {}
                if want_mundo is None and srv_obj.get("number") is not None:
                    want_mundo = str(srv_obj["number"])
                if want_servidor is None and srv_obj.get("language"):
                    want_servidor = str(srv_obj["language"])
                if not player and account.get("name"):
                    player = account["name"]
                if not account_group and account.get("accountGroup"):
                    account_group = account["accountGroup"]
                if not login_servidor and srv_obj.get("language"):
                    login_servidor = str(srv_obj["language"])

            if not player or not want_mundo or not want_servidor:
                raise ValueError(
                    "attach_session with cookies requires player, world (mundo), and server (servidor)."
                )
            async with self._attach_lock:
                ctx_ak = make_account_key(email or "", player, want_mundo, want_servidor)
                tok_player = current_player.set(player)
                tok_ak = current_account_key.set(ctx_ak)
                tok_tm = current_task_manager.set(self._task_manager)
                try:
                    sess_res = Session.from_cookies(
                        mail=email or "",
                        username=player,
                        mundo=want_mundo,
                        servidor=want_servidor,
                        cookies=cookies,
                        user_agent=user_agent,
                        locale=locale,
                        gf_lang=gf_lang,
                        timezone_id=timezone_id,
                        account=account,
                        login_servidor=login_servidor,
                        account_group=account_group,
                        word=word,
                        verify=verify,
                    )
                    sess = await sess_res if inspect.isawaitable(sess_res) else sess_res
                finally:
                    current_task_manager.reset(tok_tm)
                    current_account_key.reset(tok_ak)
                    current_player.reset(tok_player)
                return self.register_session(sess, emit_event=True)

        # Fast path: reuse active attached session if uniquely matched (unless force_refresh)
        if not force_refresh:
            with self._lock:
                active_matches = [
                    entry
                    for entry in self._sessions.values()
                    if entry.state == "active"
                    and _session_matches(entry.session, email, world, server, player, account_id)
                ]
            if len(active_matches) == 1:
                return self._summary(active_matches[0])
            if len(active_matches) > 1:
                raise ValueError(
                    "Multiple active sessions match; please specify email, world, server, player, or account_id."
                )

        # Serialize from_saved() check-and-login to avoid concurrent duplicate loginLink calls
        async with self._attach_lock:
            if not force_refresh:
                with self._lock:
                    active_matches = [
                        entry
                        for entry in self._sessions.values()
                        if entry.state == "active"
                        and _session_matches(entry.session, email, world, server, player, account_id)
                    ]
                if len(active_matches) == 1:
                    return self._summary(active_matches[0])
                if len(active_matches) > 1:
                    raise ValueError(
                        "Multiple active sessions match; please specify email, world, server, player, or account_id."
                    )

            sess = await self._call_from_saved_with_context(
                mail=email,
                world=world,
                server=server,
                player=player,
                account_id=account_id,
                user_agent=user_agent,
                locale=locale,
                gf_lang=gf_lang,
                timezone_id=timezone_id,
            )
            return self.register_session(sess, emit_event=True)

    async def get_or_create_session(
        self,
        email: Optional[str] = None,
        world: Optional[str] = None,
        server: Optional[str] = None,
        player: Optional[str] = None,
        account_key: Optional[Any] = None,
    ) -> Any:
        """Return an active Session matching the selector, loading via Session.from_saved if needed."""
        if account_key is not None:
            ak = normalize_account_key(account_key)
            with self._lock:
                entry = self._sessions.get(ak)
            if entry is not None:
                if entry.state != "active":
                    raise SessionExpiredError(
                        f"Session for {list(ak)} is expired ({entry.expired_reason or 'expired'}); please re-attach."
                    )
                return entry.session
            async with self._attach_lock:
                with self._lock:
                    entry = self._sessions.get(ak)
                if entry is not None:
                    if entry.state != "active":
                        raise SessionExpiredError(
                            f"Session for {list(ak)} is expired ({entry.expired_reason or 'expired'}); please re-attach."
                        )
                    return entry.session
                ak_mail, ak_user, ak_mundo, ak_srv = ak
                sess = await self._call_from_saved_with_context(
                    mail=ak_mail or None,
                    world=f"s{ak_mundo}-{ak_srv}" if ak_mundo and ak_srv else None,
                    server=ak_srv or None,
                    player=ak_user or None,
                    account_key=ak,
                )
                self.register_session(sess, emit_event=True)
                return sess

        with self._lock:
            matches = [
                entry
                for entry in self._sessions.values()
                if entry.state == "active"
                and _session_matches(entry.session, email, world, server, player)
            ]
        if len(matches) == 1:
            return matches[0].session
        if len(matches) > 1:
            raise ValueError(
                "Multiple active sessions match; please specify --email, --world and/or --player."
            )

        async with self._attach_lock:
            with self._lock:
                matches = [
                    entry
                    for entry in self._sessions.values()
                    if entry.state == "active"
                    and _session_matches(entry.session, email, world, server, player)
                ]
            if len(matches) == 1:
                return matches[0].session
            if len(matches) > 1:
                raise ValueError(
                    "Multiple active sessions match; please specify --email, --world and/or --player."
                )

            sess = await self._call_from_saved_with_context(
                mail=email,
                world=world,
                server=server,
                player=player,
            )
            self.register_session(sess, emit_event=True)
            return sess

    async def detach_session(
        self, account_key: Any, *, stop_tasks: bool = False
    ) -> Dict[str, Any]:
        ak = normalize_account_key(account_key)
        with self._lock:
            entry = self._sessions.get(ak)
            if entry is None:
                raise KeyError(f"Session not found: {list(ak)}")

        stopped: List[int] = []
        if stop_tasks:
            stopped = await self._task_manager.stop_tasks(account_key=ak)

        with self._lock:
            removed = self._sessions.pop(ak, None)
        if removed is not None:
            running_tasks = self._task_manager.get_running_asyncio_tasks(ak)
            if running_tasks:
                self._close_or_defer_session(ak, removed.session)
            else:
                await self._aclose_session(removed.session)

        payload = {
            "detached": True,
            "account_key": list(ak),
            "stopped_tasks": stopped,
        }
        self._event_bus.emit_threadsafe("session_detached", payload)
        return payload

    def handle_session_expired_threadsafe(
        self, account_key: Any, reason: str = "session_expired"
    ) -> None:
        """Called from sync HTTP threads or async code when an account expires."""
        ak = normalize_account_key(account_key)
        with self._lock:
            entry = self._sessions.get(ak)
            if entry is None or entry.state == "expired":
                return
            entry.state = "expired"
            entry.expired_reason = reason

        # Immediately wake any sleeping sync tasks belonging ONLY to this account
        pre_cancelled = self._task_manager.signal_cancel_account(ak)

        self._spawn_bg_task(
            self._complete_session_expired(ak, reason, pre_cancelled=pre_cancelled),
            name=f"session-expired-{ak[1]}",
        )

    async def handle_session_expired(
        self, account_key: Any, reason: str = "session_expired"
    ) -> Dict[str, Any]:
        """Cancel ONLY ``account_key``'s tasks, mark that session expired, send one bot alert,
        and emit ``session_expired``. All other accounts remain completely unaffected.
        """
        ak = normalize_account_key(account_key)
        with self._lock:
            entry = self._sessions.get(ak)
            if entry is None:
                return {"account_key": list(ak), "reason": reason, "cancelled_tasks": []}
            if entry.state == "expired":
                return {"account_key": list(ak), "reason": entry.expired_reason or reason, "cancelled_tasks": []}
            entry.state = "expired"
            entry.expired_reason = reason

        pre_cancelled = self._task_manager.signal_cancel_account(ak)
        return await self._complete_session_expired(ak, reason, pre_cancelled=pre_cancelled)

    async def _complete_session_expired(
        self,
        ak: AccountKey,
        reason: str,
        *,
        pre_cancelled: Optional[List[int]] = None,
    ) -> Dict[str, Any]:
        stopped_ids = await self._task_manager.stop_tasks(account_key=ak)
        cancelled_ids = sorted(set(pre_cancelled or []) | set(stopped_ids))

        with self._lock:
            entry = self._sessions.get(ak)
            sess = entry.session if entry is not None else None

        if sess is not None:
            await self._send_expiry_alert(sess, ak, reason)

        payload = {
            "account_key": list(ak),
            "email": ak[0],
            "username": ak[1],
            "mundo": ak[2],
            "servidor": ak[3],
            "reason": reason,
            "cancelled_tasks": cancelled_ids,
        }
        self._event_bus.emit_threadsafe("session_expired", payload)
        return payload

    async def _send_expiry_alert(self, session: Any, ak: AccountKey, reason: str) -> None:
        try:
            from ikabot.helpers.botComm import sendToBot

            msg = (
                f"Session expired for {ak[1]} (s{ak[2]}-{ak[3]}): {reason}. "
                "Tasks for this account were stopped. Please re-authenticate in Ikabot."
            )
            res = sendToBot(session, msg)
            if inspect.isawaitable(res):
                await res
        except Exception:
            logger.debug("Skipping bot alert for expired session %s", ak, exc_info=True)

    async def aclose_all(self) -> None:
        with self._lock:
            entries = list(self._sessions.values())
            self._sessions.clear()
            deferred = list(self._deferred_sessions)
            self._deferred_sessions.clear()

        bg = [t for t in list(self._bg_tasks) if not t.done()]
        for t in bg:
            t.cancel()
        if bg:
            await asyncio.gather(*bg, return_exceptions=True)
        self._bg_tasks.clear()

        for entry in entries:
            await self._aclose_session(entry.session)
        for sess in deferred:
            await self._aclose_session(sess)

    def close_all(self) -> None:
        with self._lock:
            entries = list(self._sessions.values())
            self._sessions.clear()
            deferred = list(self._deferred_sessions)
            self._deferred_sessions.clear()
        for entry in entries:
            self._schedule_close_session(entry.session)
        for sess in deferred:
            self._schedule_close_session(sess)

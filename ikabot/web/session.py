#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import asyncio
from collections import deque
import concurrent.futures
import getpass
import inspect
import json
import os
import random
import re
import ssl
import sys
import time
import urllib.parse

import httpx

from ikabot import config
from ikabot.config import *
from ikabot.executor.context import (
    TaskCancelled,
    current_cancel_event,
    current_task_id,
    current_task_manager,
    in_executor,
)
from ikabot.helpers.aesCipher import AESCipher
from ikabot.helpers.apiComm import getNewBlackBoxToken, solveLobbyPowCaptcha
from ikabot.helpers.botComm import (
    getUserResponse,
    sendToBot,
    telegramDataIsValid,
)
from ikabot.helpers.getJson import getCity
from ikabot.helpers.gui import banner, bcolors, enter
from ikabot.helpers.lobbyDecaptcha import break_interactive_captcha
from ikabot.helpers.logging import PLAYER_ENV_VAR, getLogger, setLoggedInPlayer
from ikabot.helpers.pedirInfo import read
from ikabot.helpers.sessionStorage import (
    delete_session_data,
    find_user_file_for_email,
    get_ikabot_dir,
    get_saved_users,
    get_session_data,
    get_task_pids_by_account,
    get_user_file_path,
    get_users_dir,
    get_lobby_proxy,
    migrate_legacy_account,
    read_json_file,
    session_data_lock,
    set_account_proxy,
    set_lobby_proxy,
    set_session_data,
)
from ikabot.helpers.varios import lastloginTimetoString

# ponytail: warmPool retired in favor of httpx.AsyncClient(limits=...)

# Cookies of the lobby login, which sets gf-token-production on .gameforge.com itself
GAMEFORGE_COOKIES = ("gf-token-production", "gf_pz_token")

DEFAULT_HTTPX_LIMITS = httpx.Limits(
    max_connections=20,
    max_keepalive_connections=10,
    keepalive_expiry=12.0,
)
DEFAULT_HTTPX_TIMEOUT = httpx.Timeout(300.0, connect=30.0)
MAX_WRONG_REQUEST_ID_RETRIES = 5
CAPTCHA_TELEGRAM_TIMEOUT = 180.0
LOBBY_CHALLENGE_URL = "https://challenge.gameforge.com/challenge/{}"
IMAGE_DROP_URL = "https://image-drop-challenge.gameforge.com"
MAX_LOBBY_CHALLENGE_ROUNDS = 3


class IkariamErrorPage(Exception):
    """Ikariam returned an error page, but the session is not known to be expired."""


class LobbyChallengeError(Exception):
    """A Gameforge lobby challenge could not be read or solved."""


class WrongCaptchaAnswer(LobbyChallengeError):
    """Gameforge rejected the image-drop answer, a new challenge can be requested."""


class SessionExpiredError(Exception):
    """Raised inside the Executor when an account's session expires, rotates,
    or enters vacation mode (instead of terminating the process).
    """


def _default_accept_encoding():
    """Advertise ``br`` only when httpx actually has a Brotli decoder installed."""
    try:
        supported = getattr(getattr(httpx, "_decoders", None), "SUPPORTED_DECODERS", {})
        if "br" in supported:
            return "gzip, deflate, br"
    except Exception:
        pass
    return "gzip, deflate"


def _merge_url_params(url, params):
    """Merge ``params`` onto ``url`` without wiping existing query parameters.

    ``httpx`` executes ``URL.copy_with(params=params)`` whenever ``params`` is
    not ``None`` (even ``params={}``), stripping any query string already in
    ``url``. This helper matches ``requests`` semantics by leaving ``url``
    untouched when ``params`` is empty/``None`` and merging non-``None`` values
    via ``httpx.URL.copy_merge_params``.
    """
    if not params:
        return url
    if isinstance(params, dict):
        filtered = {}
        for k, v in params.items():
            if v is None:
                continue
            if isinstance(v, (list, tuple)):
                kept = [item for item in v if item is not None]
                if kept:
                    filtered[k] = kept
            else:
                filtered[k] = v
        if not filtered:
            return url
        return str(httpx.URL(url).copy_merge_params(filtered))
    if isinstance(params, (list, tuple)):
        filtered_list = [
            (k, v)
            for item in params
            if isinstance(item, (list, tuple)) and len(item) == 2
            for k, v in (item,)
            if v is not None
        ]
        if not filtered_list:
            return url
        return str(httpx.URL(url).copy_merge_params(filtered_list))
    return str(httpx.URL(url).copy_merge_params(params))


def _prepare_post_body_kwargs(payload):
    """Convert a requests-style POST payload into httpx ``data`` or ``content`` kwargs."""
    if payload is None:
        return {"data": {}}
    if isinstance(payload, (str, bytes, bytearray)):
        return {"content": payload}
    if isinstance(payload, dict):
        return {"data": payload}
    if isinstance(payload, (list, tuple)):
        grouped = {}
        for item in payload:
            if not (isinstance(item, (list, tuple)) and len(item) == 2):
                return {"content": payload}
            k, v = item
            if k in grouped:
                if isinstance(grouped[k], list):
                    grouped[k].append(v)
                else:
                    grouped[k] = [grouped[k], v]
            else:
                grouped[k] = v
        return {"data": grouped}
    return {"data": payload}


def _has_action_field(obj):
    """Return True if ``obj`` (dict, tuple list, str, or bytes) specifies an ``action`` parameter."""
    if not obj:
        return False
    if isinstance(obj, dict):
        return "action" in obj
    if isinstance(obj, (list, tuple)):
        return any(
            isinstance(item, (list, tuple)) and len(item) >= 1 and item[0] == "action"
            for item in obj
        )
    if isinstance(obj, str):
        return "action" in urllib.parse.parse_qs(obj)
    if isinstance(obj, (bytes, bytearray)):
        try:
            return "action" in urllib.parse.parse_qs(
                bytes(obj).decode("utf-8", errors="ignore")
            )
        except Exception:
            return False
    return False


def _normalize_proxy_url(url):
    """Normalize a legacy requests-style proxy URL for httpx."""
    if not url:
        return None
    raw = str(url).strip()
    if not raw:
        return None
    lower = raw.lower()
    if lower.startswith(("socks4://", "socks4a://")):
        raise ValueError(
            f"Unsupported proxy scheme in '{raw}': httpx only supports "
            "http://, https://, socks5://, and socks5h:// proxies (not socks4://)."
        )
    if "://" not in raw:
        raw = "http://" + raw
    return raw


def _make_httpx_proxy(url, verify):
    """Construct an ``httpx.Proxy`` propagating ``verify=False`` to HTTPS proxies."""
    normalized = _normalize_proxy_url(url)
    if not normalized:
        return None
    if verify is False and normalized.lower().startswith("https://"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return httpx.Proxy(normalized, ssl_context=ctx)
    return httpx.Proxy(normalized)


def _extract_proxy_conf(sessionData):
    """Extract normalized ``(http_proxy, https_proxy)`` tuple or ``None``."""
    if not isinstance(sessionData, dict):
        return None
    proxy_data = sessionData.get("proxy")
    if (
        isinstance(proxy_data, dict)
        and proxy_data.get("set") is True
        and isinstance(proxy_data.get("conf"), dict)
    ):
        conf = proxy_data["conf"]
        http_p = (conf.get("http") or "").strip() or None
        https_p = (conf.get("https") or "").strip() or None
        if http_p or https_p:
            return (http_p, https_p)
    return None


def _build_async_client(
    *,
    proxy_conf=None,
    headers=None,
    cookies=None,
    verify=None,
    timeout=DEFAULT_HTTPX_TIMEOUT,
    limits=DEFAULT_HTTPX_LIMITS,
    follow_redirects=True,
    transport=None,
):
    """Construct a configured ``httpx.AsyncClient`` with optional HTTP/SOCKS proxy."""
    if verify is None:
        verify = config.do_ssl_verify

    kwargs = {
        "headers": headers,
        "cookies": cookies,
        "verify": verify,
        "timeout": timeout,
        "follow_redirects": follow_redirects,
    }
    if transport is not None:
        kwargs["transport"] = transport
    else:
        kwargs["limits"] = limits
        if proxy_conf is not None:
            http_p, https_p = proxy_conf
            http_p = _normalize_proxy_url(http_p)
            https_p = _normalize_proxy_url(https_p)
            try:
                if http_p and https_p:
                    if http_p == https_p:
                        kwargs["proxy"] = _make_httpx_proxy(https_p, verify)
                    else:
                        kwargs["mounts"] = {
                            "http://": httpx.AsyncHTTPTransport(
                                proxy=_make_httpx_proxy(http_p, verify),
                                verify=verify,
                                limits=limits,
                            ),
                            "https://": httpx.AsyncHTTPTransport(
                                proxy=_make_httpx_proxy(https_p, verify),
                                verify=verify,
                                limits=limits,
                            ),
                        }
                elif http_p:
                    kwargs["mounts"] = {
                        "http://": httpx.AsyncHTTPTransport(
                            proxy=_make_httpx_proxy(http_p, verify),
                            verify=verify,
                            limits=limits,
                        ),
                    }
                elif https_p:
                    kwargs["mounts"] = {
                        "https://": httpx.AsyncHTTPTransport(
                            proxy=_make_httpx_proxy(https_p, verify),
                            verify=verify,
                            limits=limits,
                        ),
                    }
            except ImportError as exc:
                raise ImportError(
                    "SOCKS proxy requested, but the 'socksio' package is not installed. "
                    "Install it with: pip install \"httpx[socks]\""
                ) from exc

    try:
        return httpx.AsyncClient(**kwargs)
    except ImportError as exc:
        raise ImportError(
            "SOCKS proxy requested, but the 'socksio' package is not installed. "
            "Install it with: pip install \"httpx[socks]\""
        ) from exc


def _cookie_sort_key(cookie, preferred_domain=None):
    domain = getattr(cookie, "domain", "") or ""
    path = getattr(cookie, "path", "") or ""
    return (
        1 if (preferred_domain and domain == preferred_domain) else 0,
        len(domain.lstrip(".")),
        0 if domain.startswith(".") else 1,
        len(path),
    )


def _cookie_dict(cookies, preferred_domain=None):
    if cookies is None:
        return {}
    jar = getattr(cookies, "jar", None)
    if jar is not None:
        ordered = sorted(
            list(jar), key=lambda c: _cookie_sort_key(c, preferred_domain)
        )
        return {c.name: c.value for c in ordered}
    return dict(cookies.items())


def _get_cookie_value(cookies, name, preferred_domain=None):
    if cookies is None:
        return None
    return _cookie_dict(cookies, preferred_domain=preferred_domain).get(name)


def _response_elapsed(response):
    try:
        return response.elapsed.total_seconds()
    except Exception:
        return 0.0


def _world_headers_for(host, user_agent, accept_language):
    return {
        "Host": host,
        "User-Agent": user_agent,
        "Accept": "*/*",
        "Accept-Language": accept_language,
        "Accept-Encoding": _default_accept_encoding(),
        "Referer": f"https://{host}",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": f"https://{host}",
        "DNT": "1",
        "Connection": "keep-alive",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
    }


def _gen_rand():
    return hex(random.randint(0, 65535))[2:]


def _fp_eval_id():
    return (
        _gen_rand()
        + _gen_rand()
        + "-"
        + _gen_rand()
        + "-"
        + _gen_rand()
        + "-"
        + _gen_rand()
        + "-"
        + _gen_rand()
        + _gen_rand()
        + _gen_rand()
    )


class AsyncSession:
    """Native asyncio Ikariam session backed by a per-account ``httpx.AsyncClient``."""

    on_expired = None
    _in_executor = False
    _task_manager = None
    _proxy_signature = None
    _custom_transport = None

    def __init__(self, *, transport=None):
        self.padre = True
        self.logged = False
        self.on_expired = None
        self._in_executor = False
        self._task_manager = None
        self._auth_lock = asyncio.Lock()
        self._token_lock = asyncio.Lock()
        self._proxy_signature = None
        self._custom_transport = transport
        self.blackbox = None
        self.api_user_agent = None
        self.user_agent = user_agents[0]
        self.mail = ""
        self.password = ""
        self.username = None
        self.mundo = ""
        self.servidor = None
        self.login_servidor = None
        self.account_group = None
        self.word = ""
        self.account = None
        self.host = ""
        self.urlBase = ""
        self.headers = {}
        self.locale = config.IKABOT_LOCALE
        self.gf_lang = config.IKABOT_GF_LANG
        self.accept_language = config.build_accept_language(self.locale, self.gf_lang)
        self.timezone_id = config.IKABOT_TIMEZONE_ID
        self.logger = getLogger(__name__)
        self.requestHistory = deque(maxlen=5)
        self.s = None
        self.cipher = None
        self._stored_ikariam = None
        self._stored_php = None
        self._inflight = {}
        self._retired_clients = set()

    def _get_auth_lock(self):
        lock = getattr(self, "_auth_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._auth_lock = lock
        return lock

    def _get_token_lock(self):
        lock = getattr(self, "_token_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._token_lock = lock
        return lock

    def _get_inflight(self):
        inflight = getattr(self, "_inflight", None)
        if inflight is None:
            inflight = {}
            self._inflight = inflight
        return inflight

    def _get_retired_clients(self):
        retired = getattr(self, "_retired_clients", None)
        if retired is None:
            retired = set()
            self._retired_clients = retired
        return retired

    def _mark_inflight(self, client):
        if client is None:
            return
        inflight = self._get_inflight()
        inflight[client] = inflight.get(client, 0) + 1

    async def _release_client(self, client):
        if client is None:
            return
        inflight = self._get_inflight()
        remaining = inflight.get(client, 1) - 1
        if remaining <= 0:
            inflight.pop(client, None)
            retired = self._get_retired_clients()
            if client in retired:
                retired.discard(client)
                if hasattr(client, "aclose"):
                    try:
                        await client.aclose()
                    except Exception:
                        pass
        else:
            inflight[client] = remaining

    def _retire_client(self, old_client):
        """Return ``old_client`` if safe to close now, else defer until in-flight requests finish."""
        if old_client is None or not hasattr(old_client, "aclose"):
            return None
        if self._get_inflight().get(old_client, 0) > 0:
            self._get_retired_clients().add(old_client)
            return None
        return old_client

    def _is_executor_managed(self):
        return bool(self._in_executor or self.on_expired is not None or in_executor())

    def _notify_expired(self, reason):
        cb = self.on_expired
        if cb is not None:
            try:
                cb(self, reason)
            except Exception:
                self.logger.error("Error in session on_expired callback", exc_info=True)

    def warmConnections(self, count=6):
        """No-op retained for compatibility; httpx.AsyncClient manages connection pooling."""
        return None

    async def aclose(self):
        """Close the underlying httpx.AsyncClient and release pooled connections."""
        client = getattr(self, "s", None)
        self.s = None
        to_close = []
        if client is not None and hasattr(client, "aclose"):
            to_close.append(client)
        retired = self._get_retired_clients()
        if retired:
            to_close.extend(list(retired))
            retired.clear()
        for c in to_close:
            try:
                await c.aclose()
            except Exception:
                pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.aclose()

    def setStatus(self, message):
        """Modify the current task's status message."""
        self.logger.info(f"Changing status to {message}")
        tm = current_task_manager.get()
        tid = current_task_id.get()
        if tm is not None and tid is not None:
            tm.update_status(tid, message)
            return
        self.updateProcessEntry(os.getpid(), status=message)

    def updateProcessEntry(self, pid, **fields):
        """Updates fields (status, action, ...) of one row of the legacy process list."""
        with session_data_lock():
            sessionData = self.getSessionData()
            fileList = sessionData.get("processList", [])
            [p.update(fields) for p in fileList if p["pid"] == pid]
            sessionData["processList"] = fileList
            self.setSessionData(sessionData, keep_process_list=False)

    def _is_in_vacation(self, html):
        return isinstance(html, str) and "nologin_umod" in html

    def _is_expired(self, html):
        return isinstance(html, str) and ("index.php?logout" in html or '<a class="logout"' in html)

    def isExpired(self, html):
        return self._is_expired(html)

    def _is_session_rotated(self, html, response=None):
        """Detects a session takeover by another device/browser via redirect/host."""
        if not isinstance(html, str):
            return False
        if re.search(
            r'"reload"\s*,\s*\{\s*"link"\s*:\s*"https:\\?/\\?/lobby\.ikariam\.gameforge\.com',
            html,
        ):
            return True
        if response is not None:
            try:
                candidate_urls = [str(getattr(response, "url", "") or "")] + [
                    h.headers.get("Location", "")
                    for h in (getattr(response, "history", None) or [])
                ]
                for candidate in candidate_urls:
                    if (
                        urllib.parse.urlsplit(str(candidate)).hostname or ""
                    ) == "lobby.ikariam.gameforge.com":
                        return True
            except Exception:
                pass
        return False

    def _print_session_rotated(self, reason="Session expired or rotated"):
        if self._is_executor_managed():
            self.logger.error(f"Session expired inside executor ({reason})")
            self._notify_expired(reason)
            raise SessionExpiredError(reason)
        if getattr(self, "_session_rotated_printed", False):
            return
        self._session_rotated_printed = True
        msg = (
            "\n"
            "[ERROR] The bot's session has expired.\n"
            "\n"
            "If you logged into Ikariam from another browser or device, the bot's "
            "session is closed automatically: it's not possible to keep both "
            "sessions active at the same time.\n"
            "\n"
            "Alternatives:\n"
            "  1) Use the Web Server module, which emulates the Ikariam web server "
            "and lets you control the bot from a local URL.\n"
            "  2) Export the browser cookies (or the other way around) from the "
            "Settings > Import/Export cookies menu.\n"
            "\n"
            "At this point ikabot cannot log in again, so it will close once you "
            "press [Enter].\n"
        )
        self.logger.error("Session expired: closing ikabot")
        print(msg)
        try:
            enter()
        except Exception:
            pass
        self._close_ikabot()

    def _close_ikabot(self):
        """Legacy standalone shutdown path (never called inside Executor)."""
        if self._is_executor_managed():
            self._notify_expired("session_closed")
            raise SessionExpiredError("Session closed inside executor")
        try:
            import psutil

            parent = psutil.Process(os.getppid())
            parent_name = parent.name().lower()
            is_python_like = parent_name.startswith("python") or "ikabot" in parent_name
            if is_python_like:
                parent_cmd = " ".join(parent.cmdline()).lower()
                if "command_line" in parent_cmd or "ikabot" in parent_cmd:
                    my_pid = os.getpid()
                    siblings = [
                        proc
                        for proc in parent.children(recursive=True)
                        if proc.pid != my_pid
                    ]
                    own_pids, other_pids = self._account_task_pids()
                    shared_parent = not self.padre and (
                        any(proc.pid in other_pids for proc in siblings)
                        or self._parent_owned_by_other_account(parent.pid)
                    )
                    for proc in siblings:
                        if shared_parent and proc.pid not in own_pids:
                            continue
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                    if not shared_parent:
                        parent.terminate()
                        parent.wait(timeout=5)
        except Exception:
            pass
        os._exit(1)

    def _account_key(self):
        return (
            (getattr(self, "mail", None) or "").lower(),
            getattr(self, "username", None),
            str(getattr(self, "mundo", "")),
            getattr(self, "servidor", None),
        )

    def _parent_owned_by_other_account(self, parent_pid):
        try:
            ipc_path = os.path.join(get_ikabot_dir(), "ipc.json")
            info = read_json_file(ipc_path, {})
            owner = info.get("owner")
            if info.get("pid") == parent_pid and isinstance(owner, list) and len(owner) == 4:
                return tuple(owner) != self._account_key()
        except Exception:
            pass
        return False

    def _account_task_pids(self):
        own_key = self._account_key()
        own_pids, other_pids = set(), set()
        for key, pids in get_task_pids_by_account().items():
            if key == own_key:
                own_pids |= pids
            else:
                other_pids |= pids
        return own_pids, other_pids

    def _save_new_cookies(self):
        with session_data_lock():
            sessionData = self.getSessionData()
            sessionData.pop("shared", None)
            cookies = _cookie_dict(self.s.cookies)
            sessionData["cookies"] = cookies
            self.setSessionData(sessionData)
        self._stored_ikariam = cookies.get("ikariam")
        self._stored_php = cookies.get("PHPSESSID")

    def _restore_cookies(self, cookies_obj, cookie_dict):
        """Puts stored cookies into ``cookies_obj``, each bound to the host that set it.

        Prevents duplicate cookie conflicts between ``.gameforge.com`` and the world host.
        """
        for name, value in cookie_dict.items():
            if isinstance(cookies_obj, httpx.Cookies):
                cookies_obj.delete(name)
                domain = ".gameforge.com" if name in GAMEFORGE_COOKIES else self.host
                cookies_obj.set(name, value, domain=domain, path="/")
            else:
                for cookie in [c for c in cookies_obj if c.name == name]:
                    cookies_obj.clear(cookie.domain, cookie.path, cookie.name)
                domain = ".gameforge.com" if name in GAMEFORGE_COOKIES else self.host
                cookies_obj.set(name, value, domain=domain, path="/")

    async def _ensure_client_locked(self, sessionData=None):
        """Ensure ``self.s`` exists and matches proxy config (caller must hold ``_auth_lock``)."""
        if sessionData is None:
            sessionData = self.getSessionData()
        proxy_conf = _extract_proxy_conf(sessionData)
        if self.s is None:
            self.s = _build_async_client(
                proxy_conf=proxy_conf,
                headers=self.headers or None,
                transport=self._custom_transport,
            )
            self._proxy_signature = proxy_conf
            return self.s

        if proxy_conf != self._proxy_signature and self._custom_transport is None:
            # Proxy setting changed on disk: rebuild client cleanly while preserving cookies/headers,
            # deferring old_client.aclose() if any concurrent requests are still awaiting it.
            old_client = self.s
            preserved_cookies = _cookie_dict(old_client.cookies)
            preserved_headers = dict(old_client.headers)
            new_client = _build_async_client(
                proxy_conf=proxy_conf,
                headers=preserved_headers or self.headers or None,
            )
            if preserved_cookies:
                self._restore_cookies(new_client.cookies, preserved_cookies)
            self.s = new_client
            self._proxy_signature = proxy_conf
            closable = self._retire_client(old_client)
            if closable is not None:
                try:
                    await closable.aclose()
                except Exception:
                    pass
        return self.s

    async def _ensure_client(self, sessionData=None):
        """Ensure ``self.s`` exists and matches the current account proxy config."""
        async with self._get_auth_lock():
            return await self._ensure_client_locked(sessionData=sessionData)

    async def _get_cookie(self, sessionData=None):
        if sessionData is None:
            sessionData = self.getSessionData()
        if not isinstance(sessionData, dict) or "cookies" not in sessionData:
            if self._is_executor_managed():
                self._notify_expired("cookies_missing")
                raise SessionExpiredError("No stored cookies available for session.")
            raise SessionExpiredError("No stored cookies available for session.")

        cookie_dict = sessionData["cookies"]
        proxy_conf = _extract_proxy_conf(sessionData)
        old_client = self.s
        proxy_changed = (
            self._custom_transport is None
            and isinstance(old_client, httpx.AsyncClient)
            and proxy_conf != self._proxy_signature
        )
        if proxy_changed:
            new_client = _build_async_client(
                proxy_conf=proxy_conf,
                headers=self.headers or None,
            )
            self._restore_cookies(new_client.cookies, cookie_dict)
            self.s = new_client
            self._proxy_signature = proxy_conf
            closable = self._retire_client(old_client)
            if closable is not None:
                try:
                    await closable.aclose()
                except Exception:
                    pass
        else:
            if self.s is None:
                await self._ensure_client_locked(sessionData=sessionData)
            elif hasattr(self.s, "headers") and self.headers:
                self.s.headers.clear()
                self.s.headers.update(self.headers)
            self._restore_cookies(self.s.cookies, cookie_dict)
        if isinstance(cookie_dict, dict):
            if "ikariam" in cookie_dict:
                self._stored_ikariam = cookie_dict.get("ikariam")
            if "PHPSESSID" in cookie_dict:
                self._stored_php = cookie_dict.get("PHPSESSID")

    async def _persist_rotated_cookies(self, client, new_php=None, new_ikariam=None):
        """Persist server-rotated PHPSESSID/ikariam cookies so _check_cookie never reverts them."""
        async with self._get_auth_lock():
            if self.s is not client:
                return
            with session_data_lock():
                sessionData = self.getSessionData()
                sessionData.pop("shared", None)
                disk_cookies = dict(sessionData.get("cookies") or {})
                disk_cookies.update(_cookie_dict(client.cookies))
                sessionData["cookies"] = disk_cookies
                self.setSessionData(sessionData)
            if new_php:
                self._stored_php = new_php
            if new_ikariam:
                self._stored_ikariam = new_ikariam

    def _test_server_maintenance(self, html):
        if not isinstance(html, str):
            return False
        match = re.search(
            r'\[\["provideFeedback",\[{"location":1,"type":11,"text":([\S\s]*)}\]\]\]',
            html,
        )
        if (
            match
            and '[["provideFeedback",[{"location":1,"type":11,"text":'
            + match.group(1)
            + "}]]]"
            == html
        ):
            return True
        if "backupLockTimer" in html:
            return True
        return False

    def _set_manual_blackbox_token(self, manual_value):
        manual_value = manual_value.strip()
        token = manual_value
        try:
            payload = json.loads(manual_value)
            if not isinstance(payload, dict):
                raise ValueError("Manual blackbox payload must be an object")

            token = payload.get("blackbox") or payload.get("token")
            if not token:
                raise ValueError("Manual blackbox payload is missing blackbox")

            user_agent = payload.get("user_agent") or payload.get("userAgent")
            if isinstance(user_agent, str) and user_agent:
                self.user_agent = user_agent

            locale = payload.get("locale")
            if not os.environ.get("IKABOT_LOCALE") and isinstance(locale, str) and locale.strip():
                self.locale = locale.strip()
                if not os.environ.get("IKABOT_GF_LANG"):
                    self.gf_lang = self.locale.split("-")[0]
                self.accept_language = config.build_accept_language(
                    self.locale, self.gf_lang
                )

            timezone_id = payload.get("timezone_id") or payload.get("timezoneId")
            if (
                not os.environ.get("IKABOT_TIMEZONE_ID")
                and isinstance(timezone_id, str)
                and timezone_id.strip()
            ):
                self.timezone_id = timezone_id.strip()
        except json.JSONDecodeError:
            pass

        token = token.strip()
        self.blackbox = token if token.startswith("tra:") else "tra:" + token

    async def _test_lobby_cookie(self, client=None):
        c = client or self.s
        gf_token = _get_cookie_value(c.cookies, "gf-token-production")
        if not gf_token:
            return False
        headers = {
            "Host": "lobby.ikariam.gameforge.com",
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Language": self.accept_language,
            "Accept-Encoding": "gzip, deflate",
            "DNT": "1",
            "Connection": "close",
            "Referer": "https://lobby.ikariam.gameforge.com/",
            "Authorization": "Bearer " + gf_token,
        }
        c.headers.clear()
        c.headers.update(headers)
        resp = await c.get("https://lobby.ikariam.gameforge.com/api/users/me")
        if resp.status_code == 200:
            return True
        c.cookies.clear()
        return False

    async def _is_session_alive(self):
        """Checks with a light request whether the session is still valid."""
        client = self.s
        if client is None:
            return None
        self._mark_inflight(client)
        try:
            response = await client.get(
                self.urlBase + "view=updateGlobalData&ajax=1",
                timeout=60.0,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            return None
        finally:
            await self._release_client(client)
        location = response.headers.get("Location", "")
        if (urllib.parse.urlsplit(location).hostname or "") == "lobby.ikariam.gameforge.com":
            return False
        if self._is_session_rotated(response.text, response=response):
            return False
        try:
            alive = (
                response.status_code == 200
                and json.loads(response.text)[0][0] == "updateGlobalData"
            )
        except (ValueError, IndexError, KeyError, TypeError):
            alive = False
        return True if alive else None

    def _disk_cookies_updated(self, stored_cookies):
        if not isinstance(stored_cookies, dict) or not stored_cookies:
            return False
        cur_php = _get_cookie_value(self.s.cookies, "PHPSESSID") if self.s else None
        cur_ikariam = _get_cookie_value(self.s.cookies, "ikariam") if self.s else None
        stored_php = stored_cookies.get("PHPSESSID")
        stored_ikariam = stored_cookies.get("ikariam")
        php_changed = bool(stored_php and cur_php != stored_php)
        ikariam_changed = bool(stored_ikariam and cur_ikariam != stored_ikariam)
        return php_changed or ikariam_changed

    async def _session_expired(self):
        self.logger.info("_session_expired()")
        async with self._get_auth_lock():
            sessionData = self.getSessionData()
            stored_cookies = (
                sessionData.get("cookies") if isinstance(sessionData, dict) else None
            )
            if self._disk_cookies_updated(stored_cookies):
                await self._get_cookie(sessionData)
                return

            if self._is_executor_managed():
                self._notify_expired("session_expired")
                raise SessionExpiredError("Session expired")

            # Standalone non-executor fallback: try refreshing from saved session
            await asyncio.sleep(5 * random.randint(0, 10))
            sessionData = self.getSessionData()
            stored_cookies = (
                sessionData.get("cookies") if isinstance(sessionData, dict) else None
            )
            if self._disk_cookies_updated(stored_cookies):
                await self._get_cookie(sessionData)
                return
            self._print_session_rotated("Session expired")
            raise SessionExpiredError("Session expired")

    async def _check_cookie(self):
        self.logger.info("_check_cookie()")
        async with self._get_auth_lock():
            sessionData = self.getSessionData()
            await self._ensure_client_locked(sessionData=sessionData)
            stored_cookies = (
                sessionData.get("cookies") if isinstance(sessionData, dict) else None
            )
            if isinstance(stored_cookies, dict) and stored_cookies:
                stored_ikariam = stored_cookies.get("ikariam")
                stored_php = stored_cookies.get("PHPSESSID")
                cur_ikariam = _get_cookie_value(self.s.cookies, "ikariam")
                cur_php = _get_cookie_value(self.s.cookies, "PHPSESSID")
                prev_ikariam = getattr(self, "_stored_ikariam", None)
                prev_php = getattr(self, "_stored_php", None)

                ikariam_changed = stored_ikariam is not None and (
                    (prev_ikariam is not None and prev_ikariam != stored_ikariam)
                    or (prev_ikariam is None and cur_ikariam != stored_ikariam)
                )
                php_changed = stored_php is not None and (
                    (prev_php is not None and prev_php != stored_php)
                    or (prev_php is None and cur_php != stored_php)
                )

                if stored_ikariam is not None:
                    self._stored_ikariam = stored_ikariam
                if stored_php is not None:
                    self._stored_php = stored_php

                if ikariam_changed or php_changed:
                    await self._get_cookie(sessionData)

    async def _token(self):
        """Return a valid actionRequest token, serializing refreshes with ``_token_lock``."""
        sessionData = self.getSessionData()
        token = sessionData.get("actionRequestToken")
        if token:
            return token

        async with self._get_token_lock():
            sessionData = self.getSessionData()
            token = sessionData.get("actionRequestToken")
            if token:
                return token

            html = await self.get()
            if self._is_session_rotated(html):
                self._print_session_rotated()
                sys.exit(1)
            match = re.search(r'actionRequest"?:\s*"(.*?)"', html)
            if match is None:
                self._print_session_rotated()
                sys.exit(1)
            token = match.group(1)
            with session_data_lock():
                sessionData = self.getSessionData()
                sessionData.pop("shared", None)
                sessionData["actionRequestToken"] = token
                self.setSessionData(sessionData)
            return token

    async def get(
        self,
        url="",
        params=None,
        ignoreExpire=False,
        noIndex=False,
        fullResponse=False,
        noQuery=False,
        **kwargs,
    ):
        """Send an async GET request to Ikariam."""
        params_arg = dict(params) if isinstance(params, dict) else (list(params) if isinstance(params, (list, tuple)) else params)
        req_kwargs = dict(kwargs)
        if "allow_redirects" in req_kwargs:
            req_kwargs["follow_redirects"] = bool(req_kwargs.pop("allow_redirects"))
        req_kwargs.pop("verify", None)

        if noIndex:
            target_url = self.urlBase.replace("index.php", "") + url
        else:
            target_url = self.urlBase + url
        if noQuery:
            target_url = target_url.replace("?", "")
        merged_url = _merge_url_params(target_url, params_arg)

        error_page_retried = False
        while True:
            await self._check_cookie()
            client = self.s
            try:
                req_entry = {
                    "method": "GET",
                    "url": merged_url,
                    "params": params_arg or {},
                    "payload": None,
                    "proxies": self._proxy_signature,
                    "headers": dict(client.headers),
                    "response": None,
                }
                self.requestHistory.append(req_entry)
                self.logger.debug(f"About to send: {str(req_entry)}")

                before_php = _get_cookie_value(client.cookies, "PHPSESSID")
                before_ikariam = _get_cookie_value(client.cookies, "ikariam")
                self._mark_inflight(client)
                try:
                    response = await client.get(merged_url, params=None, **req_kwargs)
                finally:
                    await self._release_client(client)

                after_php = _get_cookie_value(client.cookies, "PHPSESSID")
                after_ikariam = _get_cookie_value(client.cookies, "ikariam")
                if (after_php and after_php != before_php) or (
                    after_ikariam and after_ikariam != before_ikariam
                ):
                    await self._persist_rotated_cookies(client, after_php, after_ikariam)

                req_entry["response"] = {
                    "status": response.status_code,
                    "elapsed": _response_elapsed(response),
                    "headers": dict(response.headers),
                    "text": response.text,
                }
                html = response.text

                # Direct 302 redirect to lobby
                if response.status_code == 302:
                    location = response.headers.get("Location", "")
                    if "lobby.ikariam.gameforge.com" in location:
                        self.logger.error(f"Redirected to lobby: {location}")
                        self._print_session_rotated()
                        sys.exit(1)

                # Followed redirect history to lobby
                for resp in getattr(response, "history", None) or []:
                    if resp is not None and resp.status_code == 302:
                        location = resp.headers.get("Location", "")
                        if "lobby.ikariam.gameforge.com" in location:
                            self.logger.error(f"Redirected to lobby: {location}")
                            self._print_session_rotated()
                            sys.exit(1)

                # Handle 404
                if response.status_code == 404:
                    if self.host in target_url:
                        self.logger.error(f"404 Not Found received from Ikariam: {target_url}")
                        if "index.php" in target_url:
                            self._print_session_rotated()
                            sys.exit(1)
                    else:
                        self.logger.warning(f"Local/External 404 detected at: {target_url}. Ignoring.")
                        return response if fullResponse else html

                if self._test_server_maintenance(html):
                    self.logger.warning("Ikariam world backup is in progress, waiting 10 mins.")
                    await asyncio.sleep(10 * 60)
                    continue

                if (
                    self._is_executor_managed()
                    and ignoreExpire is False
                    and self._is_in_vacation(html)
                ):
                    self._notify_expired("vacation_mode")
                    raise SessionExpiredError("The account went into vacation mode")

                if (
                    ignoreExpire is False
                    and self._is_expired(html)
                    and await self._is_session_alive() is not False
                ):
                    if error_page_retried:
                        raise IkariamErrorPage(target_url)
                    self.logger.warning(f"Ikariam returned an error page, retrying: {target_url}")
                    error_page_retried = True
                    await asyncio.sleep(5)
                    continue

                if ignoreExpire is False:
                    assert self._is_expired(html) is False

                if self._is_session_rotated(html, response=response):
                    self._print_session_rotated()
                    sys.exit(1)

                try:
                    self.dev_api_host = self.host
                    self.dev_url_base = self.urlBase
                    cookies = _cookie_dict(client.cookies)
                    self.dev_ikariam_cookie = cookies.get("ikariam")
                    self.dev_gf_token = cookies.get("gf-token-production")
                except Exception:
                    pass

                return response if fullResponse else html
            except AssertionError:
                await self._session_expired()
            except httpx.UnsupportedProtocol:
                raise
            except httpx.TimeoutException:
                self.logger.warning(
                    f"Timeout occurred on request, retrying in {ConnectionError_wait}s\n{str(params_arg) + ' --> ' + merged_url}"
                )
                await asyncio.sleep(ConnectionError_wait)
            except httpx.TransportError:
                self.logger.warning(
                    f"Connection error occurred, retrying in {ConnectionError_wait}s\n{str(params_arg) + ' --> ' + merged_url}"
                )
                await asyncio.sleep(ConnectionError_wait)

    async def post(
        self,
        url="",
        payloadPost=None,
        params=None,
        ignoreExpire=False,
        noIndex=False,
        fullResponse=False,
        noQuery=False,
        **kwargs,
    ):
        """Send an async POST request to Ikariam."""
        url_original = url
        if payloadPost is None:
            payload_original = {}
        elif isinstance(payloadPost, dict):
            payload_original = dict(payloadPost)
        elif isinstance(payloadPost, (list, tuple)):
            payload_original = list(payloadPost)
        else:
            payload_original = payloadPost

        if params is None:
            params_original = None
        elif isinstance(params, dict):
            params_original = dict(params)
        elif isinstance(params, (list, tuple)):
            params_original = list(params)
        else:
            params_original = params

        req_kwargs = dict(kwargs)
        if "allow_redirects" in req_kwargs:
            req_kwargs["follow_redirects"] = bool(req_kwargs.pop("allow_redirects"))
        req_kwargs.pop("verify", None)

        wrong_request_id_retries = 0
        while True:
            await self._check_cookie()
            token = await self._token()

            if isinstance(payload_original, dict):
                payload_send = dict(payload_original)
                if "actionRequest" in payload_send:
                    payload_send["actionRequest"] = token
            elif isinstance(payload_original, list):
                payload_send = [
                    (item[0], token if item[0] == "actionRequest" else item[1])
                    if isinstance(item, (list, tuple)) and len(item) == 2
                    else item
                    for item in payload_original
                ]
            elif isinstance(payload_original, str):
                payload_send = payload_original.replace(actionRequest, token)
            elif isinstance(payload_original, bytes):
                payload_send = payload_original.replace(
                    actionRequest.encode("utf-8"), token.encode("utf-8")
                )
            else:
                payload_send = payload_original

            if params_original is None:
                params_send = None
            elif isinstance(params_original, dict):
                params_send = dict(params_original)
                if "actionRequest" in params_send:
                    params_send["actionRequest"] = token
            elif isinstance(params_original, list):
                params_send = [
                    (item[0], token if item[0] == "actionRequest" else item[1])
                    if isinstance(item, (list, tuple)) and len(item) == 2
                    else item
                    for item in params_original
                ]
            else:
                params_send = params_original

            target_url = url_original.replace(actionRequest, token)
            if noIndex:
                target_url = self.urlBase.replace("index.php", "") + target_url
            else:
                target_url = self.urlBase + target_url
            if noQuery:
                target_url = target_url.replace("?", "")
            merged_url = _merge_url_params(target_url, params_send)

            client = self.s
            try:
                req_entry = {
                    "method": "POST",
                    "url": merged_url,
                    "params": params_send or {},
                    "payload": payload_send,
                    "proxies": self._proxy_signature,
                    "headers": dict(client.headers),
                    "response": None,
                }
                self.requestHistory.append(req_entry)
                self.logger.debug(f"About to send: {str(req_entry)}")

                body_kwargs = _prepare_post_body_kwargs(payload_send)
                before_php = _get_cookie_value(client.cookies, "PHPSESSID")
                before_ikariam = _get_cookie_value(client.cookies, "ikariam")
                self._mark_inflight(client)
                try:
                    response = await client.post(
                        merged_url, params=None, **body_kwargs, **req_kwargs
                    )
                finally:
                    await self._release_client(client)

                after_php = _get_cookie_value(client.cookies, "PHPSESSID")
                after_ikariam = _get_cookie_value(client.cookies, "ikariam")
                if (after_php and after_php != before_php) or (
                    after_ikariam and after_ikariam != before_ikariam
                ):
                    await self._persist_rotated_cookies(client, after_php, after_ikariam)

                req_entry["response"] = {
                    "status": response.status_code,
                    "elapsed": _response_elapsed(response),
                    "headers": dict(response.headers),
                    "text": response.text,
                }
                resp = response.text

                if response.status_code == 302:
                    location = response.headers.get("Location", "")
                    if "lobby.ikariam.gameforge.com" in location:
                        self.logger.error(f"Redirected to lobby: {location}")
                        self._print_session_rotated()
                        sys.exit(1)

                for resp_hist in getattr(response, "history", None) or []:
                    if resp_hist is not None and resp_hist.status_code == 302:
                        location = resp_hist.headers.get("Location", "")
                        if "lobby.ikariam.gameforge.com" in location:
                            self.logger.error(f"Redirected to lobby: {location}")
                            self._print_session_rotated()
                            sys.exit(1)

                if response.status_code == 404:
                    if self.host in target_url:
                        self.logger.error(f"404 Not Found received from Ikariam POST: {target_url}")
                        self._print_session_rotated()
                        sys.exit(1)
                    else:
                        self.logger.warning(f"Local 404 detected on POST: {target_url}. Ignoring.")
                        return response if fullResponse else resp

                if self._test_server_maintenance(resp):
                    self.logger.warning("Ikariam world backup is in progress, waiting 10 mins.")
                    await asyncio.sleep(10 * 60)
                    continue

                if (
                    self._is_executor_managed()
                    and ignoreExpire is False
                    and self._is_in_vacation(resp)
                ):
                    self._notify_expired("vacation_mode")
                    raise SessionExpiredError("The account went into vacation mode")

                if (
                    ignoreExpire is False
                    and self._is_expired(resp)
                    and await self._is_session_alive() is not False
                ):
                    async with self._get_token_lock():
                        with session_data_lock():
                            sessionData = self.getSessionData()
                            if sessionData.pop("actionRequestToken", None) is not None:
                                sessionData.pop("shared", None)
                                self.setSessionData(sessionData)
                    raise IkariamErrorPage(target_url)

                if ignoreExpire is False:
                    assert self._is_expired(resp) is False

                if self._is_session_rotated(resp, response=response):
                    self._print_session_rotated()
                    sys.exit(1)

                if "TXT_ERROR_WRONG_REQUEST_ID" in resp:
                    self.logger.info("got TXT_ERROR_WRONG_REQUEST_ID, bad actionRequest")
                    async with self._get_token_lock():
                        with session_data_lock():
                            sessionData = self.getSessionData()
                            if sessionData.get("actionRequestToken") == token:
                                sessionData.pop("actionRequestToken", None)
                                sessionData.pop("shared", None)
                                self.setSessionData(sessionData)
                    wrong_request_id_retries += 1
                    if wrong_request_id_retries >= MAX_WRONG_REQUEST_ID_RETRIES:
                        raise IkariamErrorPage(
                            f"Exceeded {MAX_WRONG_REQUEST_ID_RETRIES} retries on TXT_ERROR_WRONG_REQUEST_ID: {target_url}"
                        )
                    continue

                try:
                    self.dev_api_host = self.host
                    self.dev_url_base = self.urlBase
                    cookies = _cookie_dict(client.cookies)
                    self.dev_ikariam_cookie = cookies.get("ikariam")
                    self.dev_gf_token = cookies.get("gf-token-production")
                except Exception:
                    pass

                url_query = urllib.parse.parse_qs(url_original.split("?", 1)[-1])
                if (
                    _has_action_field(payload_send)
                    or _has_action_field(params_send)
                    or "action" in url_query
                ):
                    new_token = re.search(r'actionRequest"?:\s*"(.*?)"', resp)
                    async with self._get_token_lock():
                        with session_data_lock():
                            sessionData = self.getSessionData()
                            if new_token:
                                sessionData.pop("shared", None)
                                sessionData["actionRequestToken"] = new_token.group(1)
                                self.setSessionData(sessionData)
                            elif sessionData.pop("actionRequestToken", None) is not None:
                                sessionData.pop("shared", None)
                                self.setSessionData(sessionData)

                return resp if not fullResponse else response
            except AssertionError:
                await self._session_expired()
            except httpx.UnsupportedProtocol:
                raise
            except httpx.TimeoutException:
                self.logger.warning(
                    f"Timeout occurred on POST request, retrying in {ConnectionError_wait}s\n{str(params_send) + ' --> ' + merged_url}"
                )
                await asyncio.sleep(ConnectionError_wait)
            except httpx.TransportError:
                self.logger.warning(
                    f"Connection error occurred on POST, retrying in {ConnectionError_wait}s\n{str(params_send) + ' --> ' + merged_url}"
                )
                await asyncio.sleep(ConnectionError_wait)

    async def raw_request(
        self,
        method,
        url="",
        params=None,
        payload=None,
        allow_redirects=True,
        noIndex=False,
        noQuery=False,
        **kwargs,
    ):
        """Send an async HTTP request without triggering session-expiry rotation."""
        client = await self._ensure_client()
        target = str(url or "")
        if not target.startswith(("http://", "https://")):
            if noIndex:
                target = self.urlBase.replace("index.php", "") + target
            else:
                target = self.urlBase + target
            if noQuery:
                target = target.replace("?", "")
        merged_url = _merge_url_params(target, params)
        req_kwargs = dict(kwargs)
        req_kwargs.pop("verify", None)
        if payload is not None:
            req_kwargs.update(_prepare_post_body_kwargs(payload))
        self._mark_inflight(client)
        try:
            return await client.request(
                method.upper(),
                merged_url,
                params=None,
                follow_redirects=allow_redirects,
                **req_kwargs,
            )
        finally:
            await self._release_client(client)

    async def import_ikariam_cookie(self, new_cookie):
        """Validate and import a new ``ikariam`` cookie on an isolated temporary
        ``httpx.AsyncClient`` before mutating the live cookie jar or disk storage.
        """
        cleaned = str(new_cookie or "").strip()
        if cleaned.startswith("ikariam="):
            cleaned = cleaned[len("ikariam="):].strip()
        if ";" in cleaned:
            cleaned = cleaned.split(";", 1)[0].strip()
        if not cleaned:
            return {
                "ok": False,
                "previous_alive": True,
                "message": "Provided ikariam cookie is empty.",
            }

        client = await self._ensure_client()
        base_headers = dict(client.headers)
        base_cookies = _cookie_dict(client.cookies)
        session_data_snapshot = self.getSessionData()
        proxy_conf = _extract_proxy_conf(session_data_snapshot)

        candidate_cookies = dict(base_cookies)
        candidate_cookies["ikariam"] = cleaned
        test_cookies = httpx.Cookies()
        self._restore_cookies(test_cookies, candidate_cookies)

        async with _build_async_client(
            proxy_conf=proxy_conf,
            headers=base_headers,
            cookies=test_cookies,
            timeout=httpx.Timeout(60.0, connect=30.0),
            transport=self._custom_transport,
        ) as test_client:
            try:
                response = await test_client.get(self.urlBase)
            except httpx.HTTPError as exc:
                return {
                    "ok": False,
                    "previous_alive": True,
                    "message": f"Network error validating cookie: {exc}. Previous session kept intact.",
                }

            html = response.text
            invalid = (
                self._is_expired(html)
                or response.status_code == 404
                or self._is_session_rotated(html, response=response)
                or self._is_in_vacation(html)
            )
            if invalid:
                previous_alive = False
                if base_cookies.get("ikariam"):
                    self._mark_inflight(client)
                    try:
                        check = await client.get(self.urlBase, timeout=60.0)
                        previous_alive = not (
                            self._is_expired(check.text)
                            or check.status_code == 404
                            or self._is_session_rotated(check.text, response=check)
                            or self._is_in_vacation(check.text)
                        )
                    except httpx.HTTPError:
                        previous_alive = False
                    finally:
                        await self._release_client(client)
                msg = (
                    "The provided cookie is invalid. This session keeps using the previous cookie."
                    if previous_alive
                    else "The provided cookie is invalid and the previous session is no longer valid either."
                )
                return {"ok": False, "previous_alive": previous_alive, "message": msg}

            verified_cookies = _cookie_dict(test_client.cookies)
            verified_cookies["ikariam"] = cleaned

        new_tok = re.search(r'actionRequest"?:\s*"(.*?)"', html)
        async with self._get_auth_lock():
            if self.s is None:
                await self._ensure_client_locked()
            self._restore_cookies(self.s.cookies, verified_cookies)
            async with self._get_token_lock():
                with session_data_lock():
                    sessionData = self.getSessionData()
                    sessionData.pop("shared", None)
                    cookies = dict(sessionData.get("cookies") or {})
                    cookies.update(verified_cookies)
                    cookies["ikariam"] = cleaned
                    sessionData["cookies"] = cookies
                    if new_tok:
                        sessionData["actionRequestToken"] = new_tok.group(1)
                    else:
                        sessionData.pop("actionRequestToken", None)
                    self.setSessionData(sessionData)
            self._stored_ikariam = cleaned
            self._stored_php = cookies.get("PHPSESSID")
            self.dev_ikariam_cookie = cleaned

        return {
            "ok": True,
            "previous_alive": True,
            "message": "Cookie imported successfully.",
        }

    def logout(self):
        """No-op inside the Executor; legacy standalone child process exit otherwise."""
        self.logger.info("logout()")
        if self._is_executor_managed():
            return
        if self.padre is False:
            os._exit(0)

    def setSessionData(self, sessionData, shared=False, keep_process_list=True):
        set_session_data(
            self, sessionData, shared=shared, keep_process_list=keep_process_list
        )

    def setProxy(self, conf):
        """Sets the proxy of this account (``None``: no proxy). The next request already uses it."""
        set_account_proxy(self.mail, self.username, self.mundo, self.servidor, conf)

    def getSessionData(self):
        return get_session_data(self)

    def deleteSessionData(self):
        delete_session_data(self)

    @classmethod
    async def from_cookies(
        cls,
        *,
        mail="",
        username,
        mundo,
        servidor,
        cookies,
        user_agent=None,
        locale=None,
        gf_lang=None,
        timezone_id=None,
        account=None,
        login_servidor=None,
        account_group=None,
        word=None,
        verify=False,
        save=True,
        transport=None,
    ):
        """Create an authenticated AsyncSession directly from verified cookies."""
        if not isinstance(cookies, dict) or not cookies:
            raise ValueError("cookies must be a non-empty dictionary.")
        if not username or not str(mundo or "") or not servidor:
            raise ValueError(
                "username, mundo, and servidor are required for AsyncSession.from_cookies()."
            )

        self = cls(transport=transport)
        self.padre = False
        self.logged = True
        self.mail = (mail or "").strip()
        self.password = ""
        self.username = str(username)
        self.mundo = str(mundo)
        self.servidor = str(servidor)
        self.login_servidor = str(login_servidor or self.servidor)
        self.account_group = account_group or f"{self.servidor}_{self.mundo}"
        self.word = word or f"s{self.mundo}-{self.servidor}"
        self.account = account
        self.host = f"s{self.mundo}-{self.servidor}.ikariam.gameforge.com"
        self.urlBase = f"https://{self.host}/index.php?"
        self.locale = locale or config.IKABOT_LOCALE
        self.gf_lang = gf_lang or self.locale.split("-")[0]
        self.accept_language = config.build_accept_language(self.locale, self.gf_lang)
        self.timezone_id = timezone_id or config.IKABOT_TIMEZONE_ID

        selected_ua = (
            user_agent
            or user_agents[sum(ord(c) for c in self.mail) % len(user_agents)]
        )
        self.api_user_agent = selected_ua
        self.user_agent = selected_ua
        self.cipher = AESCipher(self.mail, self.password)
        self.headers = _world_headers_for(
            self.host, self.user_agent, self.accept_language
        )

        session_data = self.getSessionData()
        proxy_conf = _extract_proxy_conf(session_data)
        cookie_jar = httpx.Cookies()
        self._restore_cookies(cookie_jar, cookies)
        self.s = _build_async_client(
            proxy_conf=proxy_conf,
            headers=self.headers,
            cookies=cookie_jar,
            transport=transport,
        )
        self._proxy_signature = proxy_conf

        try:
            if verify:
                resp = await self.s.get(self.urlBase, timeout=60.0)
                html = resp.text
                if self._is_in_vacation(html):
                    raise RuntimeError("The account is in vacation mode.")
                if (
                    self._is_expired(html)
                    or self._is_session_rotated(html, response=resp)
                    or resp.status_code == 404
                ):
                    raise RuntimeError(
                        "Provided session cookies are invalid or expired."
                    )

            if save:
                self._save_new_cookies()
                gf_token = cookies.get("gf-token-production")
                if gf_token:
                    self.setSessionData(
                        {"lobby": {"gf-token-production": gf_token}}, shared=True
                    )
        except BaseException:
            await self.aclose()
            raise

        self.dev_api_host = self.host
        self.dev_url_base = self.urlBase
        cookie_dict = _cookie_dict(self.s.cookies)
        self.dev_ikariam_cookie = cookie_dict.get("ikariam")
        self.dev_gf_token = cookie_dict.get("gf-token-production")
        self._stored_ikariam = self.dev_ikariam_cookie
        self._stored_php = cookie_dict.get("PHPSESSID")
        return self

    @classmethod
    async def from_saved(
        cls,
        mail=None,
        world=None,
        server=None,
        player=None,
        account_id=None,
        user_agent=None,
        locale=None,
        gf_lang=None,
        timezone_id=None,
        *,
        transport=None,
    ):
        """Create an authenticated AsyncSession non-interactively using saved credentials/cookies."""
        want_player = str(player).strip().lower() if player else None
        want_account_id = (
            str(account_id).strip()
            if account_id is not None and str(account_id).strip()
            else None
        )
        if mail and str(mail).strip() and str(mail).strip() != "default_user":
            matching_path, _ = find_user_file_for_email(mail)
            if not matching_path:
                raise ValueError(
                    f"No saved session found for '{mail}'. Please log in interactively first."
                )
            user_data = read_json_file(matching_path, {})
            resolved_mail = user_data.get("email") or str(mail).strip()
        else:
            default_path = get_user_file_path("")
            if os.path.exists(default_path):
                user_data = read_json_file(default_path, {})
                resolved_mail = ""
            else:
                saved_users = get_saved_users()
                if len(saved_users) == 1:
                    resolved_mail = saved_users[0]
                    matching_path, _ = find_user_file_for_email(resolved_mail)
                    user_data = read_json_file(
                        matching_path or get_user_file_path(resolved_mail), {}
                    )
                elif not saved_users:
                    raise ValueError(
                        "No saved accounts found. Please log in interactively first."
                    )
                else:
                    raise ValueError(
                        f"Multiple saved accounts found ({', '.join(saved_users)}); please specify --email."
                    )

        self = cls(transport=transport)
        self.padre = False
        self.logged = False
        self.mail = resolved_mail
        self.password = ""
        if locale:
            self.locale = str(locale).strip() or config.IKABOT_LOCALE
        if gf_lang:
            self.gf_lang = str(gf_lang).strip() or self.locale.split("-")[0]
        elif locale:
            self.gf_lang = self.locale.split("-")[0]
        self.accept_language = config.build_accept_language(self.locale, self.gf_lang)
        if timezone_id:
            self.timezone_id = str(timezone_id).strip() or config.IKABOT_TIMEZONE_ID
        selected_ua = (
            user_agent
            or user_agents[sum(ord(c) for c in self.mail) % len(user_agents)]
        )
        self.api_user_agent = selected_ua
        self.user_agent = selected_ua
        self.cipher = AESCipher(self.mail, self.password)

        want_mundo, want_servidor, raw_world = parse_world_spec(world, server)

        async def _try_world_cookies(cookie_dict, session_data):
            proxy_conf = _extract_proxy_conf(session_data)
            test_jar = httpx.Cookies()
            self._restore_cookies(test_jar, cookie_dict)
            async with _build_async_client(
                proxy_conf=proxy_conf,
                headers=self.headers,
                cookies=test_jar,
                transport=transport,
            ) as old_client:
                try:
                    old_resp = await old_client.get(self.urlBase)
                    html = old_resp.text
                except Exception as exc:
                    raise RuntimeError(
                        f"Network/proxy error connecting to {self.host}: {exc}"
                    )
                if self._is_in_vacation(html):
                    raise RuntimeError("The account is in vacation mode.")
                if (
                    not self._is_expired(html)
                    and not self._is_session_rotated(html, response=old_resp)
                    and old_resp.status_code != 404
                ):
                    old_client_ck = _cookie_dict(old_client.cookies)
                    final_cookies = dict(cookie_dict)
                    final_cookies.update(old_client_ck)
                    new_jar = httpx.Cookies()
                    self._restore_cookies(new_jar, final_cookies)
                    if self.s is not None:
                        await self.aclose()
                    self.s = _build_async_client(
                        proxy_conf=proxy_conf,
                        headers=self.headers,
                        cookies=new_jar,
                        transport=transport,
                    )
                    self._proxy_signature = proxy_conf
                    if (
                        old_client_ck.get("PHPSESSID") != cookie_dict.get("PHPSESSID")
                        or old_client_ck.get("ikariam") != cookie_dict.get("ikariam")
                    ):
                        self._save_new_cookies()
                    return True
                return False

        completed = False

        def _finalize():
            nonlocal completed
            self.logged = True
            self.dev_api_host = self.host
            self.dev_url_base = self.urlBase
            cookies = _cookie_dict(self.s.cookies)
            self.dev_ikariam_cookie = cookies.get("ikariam")
            self.dev_gf_token = cookies.get("gf-token-production")
            self._stored_ikariam = self.dev_ikariam_cookie
            self._stored_php = cookies.get("PHPSESSID")
            completed = True
            return self

        gf_token = (
            user_data.get("shared", {}).get("lobby", {}).get("gf-token-production")
        )
        lobby_proxy = _extract_proxy_conf(user_data)
        if lobby_proxy is None:
            # better the proxy of the account than the address of the user
            for name, worlds in (user_data.get("players") or {}).items():
                if want_player == name.strip().lower():
                    saved = (worlds.get(want_mundo) or {}).get(want_servidor)
                    lobby_proxy = _extract_proxy_conf(saved)
        lobby_client = _build_async_client(proxy_conf=lobby_proxy, transport=transport)
        try:
            lobby_ok = False
            if gf_token:
                lobby_client.cookies.set(
                    "gf-token-production", gf_token, domain=".gameforge.com", path="/"
                )
                try:
                    lobby_ok = await self._test_lobby_cookie(lobby_client)
                except Exception:
                    lobby_ok = False

            if lobby_ok:
                lobby_headers = {
                    "Host": "lobby.ikariam.gameforge.com",
                    "User-Agent": self.user_agent,
                    "Accept": "application/json",
                    "Accept-Language": self.accept_language,
                    "Accept-Encoding": "gzip, deflate",
                    "Referer": "https://lobby.ikariam.gameforge.com/{}/hub".format(
                        self.locale.replace("-", "_")
                    ),
                    "Authorization": f"Bearer {gf_token}",
                    "DNT": "1",
                    "Connection": "close",
                }
                lobby_client.headers.clear()
                lobby_client.headers.update(lobby_headers)
                accounts = json.loads(
                    (
                        await lobby_client.get(
                            "https://lobby.ikariam.gameforge.com/api/users/me/accounts"
                        )
                    ).text,
                    strict=False,
                )
                servers = json.loads(
                    (
                        await lobby_client.get(
                            "https://lobby.ikariam.gameforge.com/api/servers"
                        )
                    ).text,
                    strict=False,
                )
                srv_by_group = {
                    srv["accountGroup"]: (srv["name"], srv["language"])
                    for srv in servers
                    if isinstance(srv, dict) and "accountGroup" in srv
                }
                candidates = []
                for acc in accounts:
                    if not isinstance(acc, dict) or acc.get("blocked") is not False:
                        continue
                    num = str(acc["server"]["number"])
                    login_lang = acc["server"]["language"]
                    wname, slang = srv_by_group.get(
                        acc.get("accountGroup"), (f"s{num}", login_lang)
                    )
                    candidates.append((acc, num, slang, login_lang, wname))

                if not candidates:
                    raise ValueError(
                        f"No unblocked game accounts found for '{self.mail or 'default_user'}'."
                    )

                avail_str = ", ".join(
                    f"s{num}-{slang} ({wname}) - {acc.get('name', '?')}"
                    for acc, num, slang, _, wname in candidates
                )
                if want_account_id:
                    candidates = [
                        c
                        for c in candidates
                        if str(c[0].get("id", "")) == want_account_id
                    ]
                    if not candidates:
                        raise ValueError(
                            f"Account id '{account_id}' not found on '{self.mail or 'default_user'}'. Available: {avail_str}"
                        )
                if want_player:
                    candidates = [
                        c
                        for c in candidates
                        if str(c[0].get("name", "")).lower() == want_player
                    ]
                    if not candidates:
                        raise ValueError(
                            f"Player '{player}' not found on '{self.mail or 'default_user'}'. Available: {avail_str}"
                        )
                if not raw_world:
                    matches = [
                        c
                        for c in candidates
                        if want_servidor is None
                        or c[2].lower() == want_servidor
                        or c[3].lower() == want_servidor
                    ]
                    if len(matches) != 1:
                        raise ValueError(
                            f"Please specify --world and/or --player (available: {avail_str})."
                        )
                else:
                    matches = []
                    for c in candidates:
                        _, num, slang, login_lang, wname = c
                        if want_mundo is not None:
                            if num == want_mundo and (
                                want_servidor is None
                                or slang.lower() == want_servidor
                                or login_lang.lower() == want_servidor
                            ):
                                matches.append(c)
                        elif wname.strip().lower() == raw_world.strip().lower() and (
                            want_servidor is None
                            or slang.lower() == want_servidor
                            or login_lang.lower() == want_servidor
                        ):
                            matches.append(c)
                    if not matches:
                        raise ValueError(
                            f"World '{world}' not found on '{self.mail or 'default_user'}'. Available: {avail_str}"
                        )
                    if len(matches) > 1:
                        matched_str = ", ".join(
                            f"s{num}-{slang} - {acc.get('name', '?')}"
                            for acc, num, slang, _, _ in matches
                        )
                        if (
                            len({(num, slang.lower()) for _, num, slang, _, _ in matches})
                            == 1
                        ):
                            hint = "specify --player"
                        else:
                            hint = f"specify e.g. --world=s{want_mundo or '<number>'}-<lang>"
                        raise ValueError(
                            f"World '{world}' matches multiple accounts ({matched_str}); {hint}."
                        )

                acc, num, slang, login_lang, wname = matches[0]
                self.account = acc
                self.username = acc["name"]
                if not in_executor() and not os.environ.get(PLAYER_ENV_VAR):
                    setLoggedInPlayer(self.username)
                self.login_servidor = login_lang
                self.account_group = acc["accountGroup"]
                self.mundo = num
                self.word = wname
                self.servidor = slang
                self.host = f"s{self.mundo}-{self.servidor}.ikariam.gameforge.com"
                self.urlBase = f"https://{self.host}/index.php?"
                self.headers = _world_headers_for(
                    self.host, self.user_agent, self.accept_language
                )

                session_data = self.getSessionData()
                if "cookies" in session_data and await _try_world_cookies(
                    session_data["cookies"], session_data
                ):
                    return _finalize()

                bb_res = getNewBlackBoxToken(self)
                blackbox_token = await bb_res if inspect.isawaitable(bb_res) else bb_res
                if self.api_user_agent:
                    self.user_agent = self.api_user_agent
                if not (
                    any(c.isupper() for c in blackbox_token)
                    and any(c.islower() for c in blackbox_token)
                    and any(c.isdigit() for c in blackbox_token)
                ):
                    raise RuntimeError("Invalid blackbox token returned from API.")
                self.blackbox = blackbox_token

                link_headers = {
                    "authority": "lobby.ikariam.gameforge.com",
                    "method": "POST",
                    "path": "/api/users/me/loginLink",
                    "scheme": "https",
                    "accept": "application/json",
                    "accept-encoding": _default_accept_encoding(),
                    "accept-language": self.accept_language,
                    "authorization": "Bearer " + gf_token,
                    "content-type": "application/json",
                    "origin": "https://lobby.ikariam.gameforge.com",
                    "referer": "https://lobby.ikariam.gameforge.com/{}/accounts".format(
                        self.locale.replace("-", "_")
                    ),
                    "user-agent": self.user_agent,
                }
                lobby_client.headers.clear()
                lobby_client.headers.update(link_headers)
                data = {
                    "server": {"language": self.login_servidor, "number": self.mundo},
                    "clickedButton": "account_list",
                    "id": self.account["id"],
                    "blackbox": self.blackbox,
                }
                resp = await lobby_client.post(
                    "https://lobby.ikariam.gameforge.com/api/users/me/loginLink",
                    json=data,
                )
                resp_json = json.loads(resp.text, strict=False)
                if "url" not in resp_json:
                    raise RuntimeError(
                        f"Lobby loginLink failed ({resp.status_code}): {resp.text}"
                    )
                url = resp_json["url"]
                if not re.search(
                    r"https://s\d+-\w{2,4}\.ikariam\.gameforge\.com/index\.php\?", url
                ):
                    raise RuntimeError(f"Unexpected loginLink URL: {url}")

                self.headers = _world_headers_for(
                    self.host, self.user_agent, self.accept_language
                )
                proxy_conf = _extract_proxy_conf(session_data)
                game_jar = httpx.Cookies()
                self._restore_cookies(game_jar, _cookie_dict(lobby_client.cookies))
                self.s = _build_async_client(
                    proxy_conf=proxy_conf,
                    headers=self.headers,
                    cookies=game_jar,
                    transport=transport,
                )
                self._proxy_signature = proxy_conf
                html = (await self.s.get(url)).text
                if self._is_in_vacation(html):
                    raise RuntimeError("The account is in vacation mode.")
                if self._is_expired(html):
                    raise RuntimeError("Game login failed (session immediately expired).")
                self._save_new_cookies()
                return _finalize()

            # Fallback: lobby token missing/expired — try stored per-world cookies directly
            players = user_data.get("players", {})
            stored_candidates = []
            if isinstance(players, dict):
                for uname, mundos in players.items():
                    if not isinstance(mundos, dict):
                        continue
                    for mundo_k, srvs in mundos.items():
                        if not isinstance(srvs, dict):
                            continue
                        for srv_k, pdata in srvs.items():
                            if isinstance(pdata, dict) and "cookies" in pdata:
                                stored_candidates.append(
                                    (uname, str(mundo_k), str(srv_k), pdata)
                                )

            matched_stored = []
            for item in stored_candidates:
                uname, mundo_k, srv_k, _ = item
                if want_player and str(uname).lower() != want_player:
                    continue
                if not raw_world:
                    if want_servidor is None or srv_k.lower() == want_servidor:
                        matched_stored.append(item)
                elif want_mundo is not None and mundo_k == want_mundo and (
                    want_servidor is None or srv_k.lower() == want_servidor
                ):
                    matched_stored.append(item)

            if len(matched_stored) == 1:
                uname, mundo_k, srv_k, pdata = matched_stored[0]
                self.username = uname
                self.mundo = mundo_k
                self.servidor = srv_k
                self.login_servidor = srv_k
                self.account_group = f"{srv_k}_{mundo_k}"
                self.word = f"s{mundo_k}-{srv_k}"
                self.host = f"s{mundo_k}-{srv_k}.ikariam.gameforge.com"
                self.urlBase = f"https://{self.host}/index.php?"
                self.headers = _world_headers_for(
                    self.host, self.user_agent, self.accept_language
                )
                session_data = self.getSessionData()
                if await _try_world_cookies(pdata["cookies"], session_data):
                    return _finalize()

            raise RuntimeError(
                f"Saved session for '{self.mail or 'default_user'}' has expired or has no valid saved cookies for world '{world or ''}'. Please log in interactively first."
            )
        finally:
            try:
                await lobby_client.aclose()
            except Exception:
                pass
            if not completed:
                await self.aclose()

    async def _get_lobby_challenge(self, challenge_id):
        """Return the type and the script URL (or None) of a lobby challenge."""
        self.s.headers.clear()
        self.s.headers.update(
            {
                "accept": "*/*",
                "accept-encoding": _default_accept_encoding(),
                "accept-language": self.accept_language,
                "dnt": "1",
                "origin": "https://lobby.ikariam.gameforge.com",
                "referer": "https://lobby.ikariam.gameforge.com/",
                "user-agent": self.user_agent,
            }
        )
        try:
            response = await self.s.get(LOBBY_CHALLENGE_URL.format(challenge_id))
        except httpx.HTTPError:
            raise LobbyChallengeError(
                "Could not contact Gameforge's challenge service"
            ) from None
        if response.status_code != 200:
            raise LobbyChallengeError(
                f"Gameforge returned an unexpected challenge response (HTTP {response.status_code})"
            )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        challenge_type = payload.get("type") if isinstance(payload, dict) else None
        if not isinstance(challenge_type, str) or not challenge_type:
            raise LobbyChallengeError(
                "Gameforge's challenge response did not include a type"
            )
        script = payload.get("script")
        return challenge_type, script if isinstance(script, str) else None

    async def _ask_image_drop_answer_via_telegram(self, text_img, drag_img):
        """Return the answer the user sends on Telegram, or None on timeout."""
        await sendToBot(self, "", Photo=text_img)
        await sendToBot(
            self,
            "Please send the number of the correct image (1, 2, 3 or 4)",
            Photo=drag_img,
        )
        print("Check your Telegram and do it fast. The captcha expires quickly")
        captcha_start = time.time()
        deadline = time.monotonic() + CAPTCHA_TELEGRAM_TIMEOUT
        while time.monotonic() < deadline:
            responses = await getUserResponse(self, fullResponse=True)
            if responses and responses[-1]["date"] >= captcha_start:
                try:
                    return int(responses[-1]["text"]) - 1
                except ValueError:
                    pass
            await asyncio.sleep(5)
        print("Timed out waiting for Telegram captcha reply.")
        return None

    async def _solve_image_drop_challenge(self, challenge_id, ask_yes_no, lobby_only):
        url = f"{IMAGE_DROP_URL}/challenge/{challenge_id}/en-GB"
        try:
            await self.s.get(f"{IMAGE_DROP_URL}/index.js")
            ts = (await self.s.get(url)).json()["lastUpdated"]
            text_img = (await self.s.get(f"{url}/text?{ts}")).content
            drag_img = (await self.s.get(f"{url}/drag-icons?{ts}")).content
            await self.s.get(f"{url}/drop-target?{ts}")
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise LobbyChallengeError(
                "Gameforge returned an unexpected image-drop challenge response"
            ) from None

        try:
            answer = await asyncio.to_thread(
                break_interactive_captcha, text_img, drag_img
            )
        except Exception as exc:
            print(
                "The interactive captcha has been presented. "
                f"Automatic captcha resolution failed because: {exc}"
            )
            if lobby_only:
                return False
            if not telegramDataIsValid(self):
                print(
                    "Telegram is not configured, cannot solve interactive captcha via Telegram."
                )
                return False
            use_tg = await ask_yes_no(
                "Do you want to solve it via Telegram? (Y/n): ", default="y"
            )
            if use_tg == "n":
                return False
            answer = await self._ask_image_drop_answer_via_telegram(text_img, drag_img)
            if answer is None:
                return False

        try:
            captcha_sent = (await self.s.post(url, json={"answer": answer})).json()
        except (httpx.HTTPError, ValueError):
            raise LobbyChallengeError(
                "Gameforge returned an unexpected image-drop answer response"
            ) from None
        if not isinstance(captcha_sent, dict) or captcha_sent.get("status") != "solved":
            raise WrongCaptchaAnswer("Gameforge rejected the captcha answer")
        return True

    async def _solve_lobby_challenge(self, challenge_id, ask_yes_no, lobby_only):
        """Solve a lobby challenge. False means the login has to use a manual fallback."""
        try:
            challenge_type, script = await self._get_lobby_challenge(challenge_id)
            if challenge_type == "gf-pow-captcha":
                if not script:
                    raise LobbyChallengeError(
                        "Gameforge's browser verification did not provide a script URL"
                    )
                print(
                    "Solving Gameforge browser verification (gf-pow-captcha), please wait..."
                )
                await solveLobbyPowCaptcha(self, challenge_id, script)
                return True
            if challenge_type == "gf-image-drop-captcha":
                return await self._solve_image_drop_challenge(
                    challenge_id, ask_yes_no, lobby_only
                )
            raise LobbyChallengeError(
                f"Unsupported Gameforge verification type: {challenge_type}"
            )
        except WrongCaptchaAnswer:
            raise
        except Exception as exc:
            self.logger.error(
                "Could not solve the Gameforge lobby challenge: %s", type(exc).__name__
            )
            print(f"Could not complete the Gameforge verification: {exc}")
            return False

    @classmethod
    async def interactive_login(
        cls,
        *,
        mail=None,
        password=None,
        lobby_only=False,
        prompt_fn=None,
        proxy=None,
        transport=None,
    ):
        """Client-side async interactive login (Email & Password, 2FA OTP,
        interactive captcha, blackbox / manual blackbox / gf-token fallback).

        When ``lobby_only=True``, stops after acquiring ``gf-token-production``
        and returns ``{"gf_token", "email", "user_agent", "locale", "gf_lang", "timezone_id"}``
        (or ``None`` if cancelled). Otherwise completes world selection and returns
        an authenticated ``AsyncSession``.

        ``proxy`` is the ``{"http": url, "https": url}`` to use in the lobby, ``{}`` for none.
        By default it is the one saved for the email.
        """
        self = cls(transport=transport)
        self.padre = True

        async def _ask_text(msg, *, is_password=False, allow_empty=True):
            if prompt_fn is not None:
                res = prompt_fn(msg, password=is_password, allow_empty=allow_empty)
                return await res if inspect.isawaitable(res) else res
            if is_password:
                if len(config.predetermined_input) != 0:
                    return str(config.predetermined_input.pop(0))
                return getpass.getpass(msg)
            val = read(msg=msg, empty=allow_empty)
            return "" if val is None else str(val)

        if lobby_only:
            if mail is None:
                mail = await _ask_text("Email: ", allow_empty=False)
                if not mail:
                    return None
            self.mail = mail.strip()
            if password is None:
                password = await _ask_text("Password: ", is_password=True, allow_empty=False)
                if not password:
                    return None
            self.password = password
        else:
            banner()
            if mail is None:
                entered_mail = read(msg="Mail:")
                entered_mail = "" if entered_mail is None else str(entered_mail)
            else:
                entered_mail = str(mail)
            self.mail = entered_mail

            if not entered_mail:
                default_user_file = get_user_file_path("")
                saved_users = get_saved_users()
                if saved_users and not os.path.exists(default_user_file):
                    if len(saved_users) == 1:
                        selected = saved_users[0]
                        print("\nNo default account found, using saved account: {}".format(selected))
                    else:
                        print("\nNo default account found. Select a saved account:")
                        for i, user in enumerate(saved_users, start=1):
                            print("  {}. {}".format(i, user))
                        num = read(min=1, max=len(saved_users), digit=True)
                        if num is None:
                            raise KeyboardInterrupt("Account selection cancelled.")
                        selected = saved_users[int(num) - 1]
                    self.mail = selected
                if password:
                    self.password = password
                else:
                    self.password = ""
            else:
                matching_path, has_duplicates = find_user_file_for_email(entered_mail)
                if matching_path and not password:
                    if has_duplicates:
                        print(
                            "\n[Warning] '{}' is present in multiple session files. Using the most recently modified one.".format(
                                entered_mail
                            )
                        )
                    self.password = ""
                elif password is not None:
                    self.password = password
                else:
                    print("\nNo saved session found for '{}'.".format(entered_mail))
                    print("Check the files in: {}".format(get_users_dir()))
                    print("If they are outdated or corrupted, delete them and log in manually.")
                    self.password = await _ask_text("Password:", is_password=True)
            banner()

        selected_ua = user_agents[sum(ord(c) for c in self.mail) % len(user_agents)]
        self.api_user_agent = selected_ua
        self.user_agent = selected_ua
        self.cipher = AESCipher(self.mail, self.password)
        if not lobby_only:
            migrate_legacy_account(self.mail, self.password, self.logger)

        lobby_proxy = (
            get_lobby_proxy(self.mail) if proxy is None else {"set": True, "conf": proxy}
        )
        http = _build_async_client(
            proxy_conf=_extract_proxy_conf({"proxy": lobby_proxy}), transport=transport
        )
        self.s = http
        completed = False

        async def _ask_yes_no(msg, default="y"):
            if prompt_fn is not None:
                ans = await _ask_text(msg, allow_empty=True)
                return (ans or default).strip().lower()
            ans = read(msg=msg, values=["y", "Y", "n", "N", ""], default=default)
            return (ans or default).strip().lower()

        async def _obtain_blackbox_interactive():
            """Fetch blackbox from API (restoring api_user_agent) with manual payload fallback."""
            print("Obtaining new blackbox token, please wait...")
            try:
                bb_res = getNewBlackBoxToken(self)
                blackbox_token = await bb_res if inspect.isawaitable(bb_res) else bb_res
                if self.api_user_agent:
                    self.user_agent = self.api_user_agent
                assert any(c.isupper() for c in blackbox_token), "The token must contain uppercase letters."
                assert any(c.islower() for c in blackbox_token), "The token must contain lowercase letters."
                assert any(c.isdigit() for c in blackbox_token), "The token must contain digits."
                self.blackbox = blackbox_token
                return True
            except Exception as exc:
                self.logger.error("Failed to obtain new blackbox token from API: ", exc_info=True)
                print(f"{bcolors.RED}[ERROR]{bcolors.ENDC} Failed to obtain new blackbox token from API: {exc}")
                print("You can obtain a manual blackbox payload here:")
                print("https://ikabot-collective.github.io/IkabotAPI/")
                manual_val = await _ask_text(
                    "Paste the manual blackbox payload or raw blackbox token, or press Enter to skip:",
                    allow_empty=True,
                )
                if manual_val and manual_val.strip():
                    self._set_manual_blackbox_token(manual_val)
                    return True
                return False

        async def _handle_proxy_error(session_data, exc):
            proxy_data = (
                session_data.get("proxy") if isinstance(session_data, dict) else None
            )
            if not isinstance(proxy_data, dict) or proxy_data.get("set") is not True:
                raise RuntimeError(
                    f"Network error connecting to {self.host}: {exc}"
                ) from exc
            print("There seems to be a problem connecting to ikariam.")
            ans = await _ask_yes_no("Do you want to disable the proxy? [Y/n] ", default="y")
            if ans == "n":
                sys.exit("Proxy connection failed.")
            if proxy_data.get("lobby"):
                set_lobby_proxy(self.mail, None)
            else:
                self.setProxy(None)
            print("Proxy disabled, try again.")
            if prompt_fn is None:
                enter()
            sys.exit("Proxy disabled, try again.")

        try:
            auth_token = None

            if not lobby_only:
                sessionData = self.getSessionData()
                saved_gf = (
                    sessionData.get("shared", {})
                    .get("lobby", {})
                    .get("gf-token-production")
                )
                if saved_gf:
                    http.cookies.set(
                        "gf-token-production", saved_gf, domain=".gameforge.com", path="/"
                    )
                    if await self._test_lobby_cookie(http):
                        auth_token = saved_gf

            if auth_token is None:
                if not lobby_only and not self.password and self.padre:
                    if not self.mail:
                        print(
                            "\nThe stored session has expired and no account mail was provided."
                        )
                        self.mail = await _ask_text("Mail: ", allow_empty=True)
                    print(
                        "\nThe stored session has expired. Enter the password for '{}':".format(
                            self.mail
                        )
                    )
                    self.password = await _ask_text("Password: ", is_password=True)

                # Obtain blackbox token (preserves exact CI smoke-test stdout message)
                blackbox_loaded = await _obtain_blackbox_interactive()

                if not blackbox_loaded:
                    print("Falling back to gf-token-production. This is the most reliable login fallback.")
                    print(
                        "document.cookie.split(';').forEach(x => {if (x.includes('production')) console.log(x)})"
                    )
                    tok = await _ask_text("\nEnter gf-token-production manually:", allow_empty=True)
                    cleaned = clean_gf_token(tok or "")
                    if not cleaned:
                        if lobby_only:
                            return None
                        sys.exit("The provided gf-token-production cookie is invalid or expired\n")
                    http.cookies.set(
                        "gf-token-production", cleaned, domain=".gameforge.com", path="/"
                    )
                    if not await self._test_lobby_cookie(http):
                        if lobby_only:
                            raise ValueError(
                                "The provided gf-token-production cookie is invalid or expired."
                            )
                        sys.exit("The provided gf-token-production cookie is invalid or expired\n")
                    if lobby_only:
                        return {
                            "gf_token": cleaned,
                            "email": self.mail,
                            "user_agent": self.user_agent,
                            "locale": self.locale,
                            "gf_lang": self.gf_lang,
                            "timezone_id": self.timezone_id,
                        }
                    auth_token = cleaned
                else:
                    # Gameforge lobby handshake + mauth login
                    http.headers.clear()
                    http.headers.update(
                        {
                            "Host": "lobby.ikariam.gameforge.com",
                            "User-Agent": self.user_agent,
                            "Accept": "*/*",
                            "Accept-Language": self.accept_language,
                            "Accept-Encoding": "gzip, deflate",
                            "DNT": "1",
                            "Connection": "close",
                            "Referer": "https://lobby.ikariam.gameforge.com/",
                        }
                    )
                    r_cfg = await http.get(
                        "https://lobby.ikariam.gameforge.com/config/configuration.js"
                    )
                    ge_match = re.search(r'"gameEnvironmentId":"(.*?)"', r_cfg.text)
                    pg_match = re.search(r'"platformGameId":"(.*?)"', r_cfg.text)
                    if not ge_match or not pg_match:
                        raise RuntimeError("gameEnvironmentId / platformGameId not found")
                    game_env_id = ge_match.group(1)
                    platform_game_id = pg_match.group(1)

                    http.headers.clear()
                    http.headers.update(
                        {
                            "User-Agent": self.user_agent,
                            "Accept": "*/*",
                            "Accept-Language": self.accept_language,
                            "Accept-Encoding": "gzip, deflate",
                            "DNT": "1",
                            "Connection": "close",
                            "Referer": "https://lobby.ikariam.gameforge.com/",
                        }
                    )
                    r_conn = await http.get("https://gameforge.com/js/connect.js")
                    if re.search(r"Attention Required", r_conn.text):
                        raise RuntimeError("Captcha error!")

                    http.headers["Origin"] = "https://lobby.ikariam.gameforge.com"
                    await http.get("https://gameforge.com/config")

                    try:
                        http.headers.clear()
                        http.headers.update(
                            {
                                "Host": "pixelzirkus.gameforge.com",
                                "User-Agent": self.user_agent,
                                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                "Accept-Language": self.accept_language,
                                "Content-Type": "application/x-www-form-urlencoded",
                                "Origin": "https://lobby.ikariam.gameforge.com",
                                "Referer": "https://lobby.ikariam.gameforge.com/",
                            }
                        )
                        await http.post(
                            "https://pixelzirkus.gameforge.com/do/simple",
                            data={
                                "product": "ikariam",
                                "server_id": "1",
                                "language": self.gf_lang,
                                "location": "VISIT",
                                "replacement_kid": "",
                                "fp_eval_id": _fp_eval_id(),
                                "page": "https%3A%2F%2Flobby.ikariam.gameforge.com%2F",
                                "referrer": "",
                                "fingerprint": "2175408712",
                                "fp_exec_time": "1.00",
                            },
                        )
                    except Exception:
                        pass

                    async def _post_mauth(payload_data, challenge_id=None):
                        hdrs = {
                            "Accept": "*/*",
                            "Accept-Language": self.accept_language,
                            "Accept-Encoding": _default_accept_encoding(),
                            "Access-Control-Request-Headers": "content-type,tnt-installation-id",
                            "Access-Control-Request-Method": "POST",
                            "Origin": "https://lobby.ikariam.gameforge.com",
                            "Referer": "https://lobby.ikariam.gameforge.com/",
                            "Sec-Fetch-Dest": "empty",
                            "Sec-Fetch-Mode": "no-cors",
                            "Sec-Fetch-Site": "same-site",
                            "TE": "trailers",
                            "TNT-Installation-Id": "",
                            "User-Agent": self.user_agent,
                        }
                        if challenge_id:
                            hdrs["Gf-Challenge-Id"] = challenge_id
                        http.headers.clear()
                        http.headers.update(hdrs)
                        return await http.post(
                            "https://spark-web.gameforge.com/api/v2/authProviders/mauth/sessions",
                            json=payload_data,
                        )

                    async def _resolve_lobby_challenges(response):
                        def pending_challenge():
                            if "token" in response.text:
                                return ""
                            return response.headers.get("gf-challenge-id", "").split(";")[0].strip()

                        sent_id = None
                        for _ in range(MAX_LOBBY_CHALLENGE_ROUNDS):
                            challenge_id = pending_challenge()
                            if challenge_id and challenge_id == sent_id:
                                # the solved challenge was not accepted, ask for a new one
                                response = await _post_mauth(login_data)
                                challenge_id = pending_challenge()
                            if not challenge_id:
                                return response
                            try:
                                if not await self._solve_lobby_challenge(
                                    challenge_id, _ask_yes_no, lobby_only
                                ):
                                    return response
                            except WrongCaptchaAnswer:
                                print("Failed to solve interactive captcha, trying again!")
                                # logging in without the challenge id makes Gameforge send a new one
                                challenge_id = None
                            sent_id = challenge_id
                            response = await _post_mauth(login_data, challenge_id=challenge_id)
                        return response

                    login_data = {
                        "identity": self.mail,
                        "password": self.password,
                        "locale": self.locale,
                        "gfLang": self.gf_lang,
                        "gameId": platform_game_id,
                        "gameEnvironmentId": game_env_id,
                        "blackbox": self.blackbox,
                    }
                    r = await _post_mauth(login_data)

                    # 2FA / OTP challenge
                    if r.status_code == 409 and "OTP_REQUIRED" in r.text:
                        print("Two-factor authentication (2FA) is required.")
                        otp_code = await _ask_text("Enter your 2FA code: ", allow_empty=False)
                        if not otp_code:
                            if lobby_only:
                                return None
                            sys.exit("2FA code not provided.")
                        login_data["otpCode"] = otp_code.strip()
                        r = await _post_mauth(login_data)

                    r = await _resolve_lobby_challenges(r)

                    if "token" not in r.text:
                        if "gf-challenge-id" in r.headers:
                            print(
                                "Gameforge requested a verification challenge that could "
                                f"not be completed (HTTP {r.status_code})."
                            )
                        else:
                            print(f"Lobby login failed (HTTP {r.status_code}): {r.text[:200]}")
                        manual_retry = await _ask_text(
                            "Paste manual blackbox payload to retry, or press Enter to use gf-token-production: ",
                            allow_empty=True,
                        )
                        if manual_retry and manual_retry.strip():
                            self._set_manual_blackbox_token(manual_retry)
                            login_data.update(
                                {
                                    "locale": self.locale,
                                    "gfLang": self.gf_lang,
                                    "blackbox": self.blackbox,
                                }
                            )
                            r = await _post_mauth(login_data)
                            r = await _resolve_lobby_challenges(r)

                    if "token" not in r.text:
                        print("Falling back to gf-token-production.")
                        tok = await _ask_text(
                            "Enter gf-token-production (blank to cancel): ",
                            allow_empty=True,
                        )
                        cleaned = clean_gf_token(tok or "")
                        if not cleaned:
                            if lobby_only:
                                return None
                            sys.exit("Login failed.")
                        http.cookies.set(
                            "gf-token-production", cleaned, domain=".gameforge.com", path="/"
                        )
                        if not await self._test_lobby_cookie(http):
                            if lobby_only:
                                raise ValueError(
                                    "The provided gf-token-production cookie is invalid or expired."
                                )
                            sys.exit(
                                "The provided gf-token-production cookie is invalid or expired\n"
                            )
                        auth_token = cleaned
                    else:
                        auth_token = json.loads(r.text, strict=False)["token"]

                    if lobby_only:
                        return {
                            "gf_token": auth_token,
                            "email": self.mail,
                            "user_agent": self.user_agent,
                            "locale": self.locale,
                            "gf_lang": self.gf_lang,
                            "timezone_id": self.timezone_id,
                        }

                    http.cookies.set(
                        "gf-token-production", auth_token, domain=".gameforge.com", path="/"
                    )

                self.setSessionData(
                    {"lobby": {"gf-token-production": auth_token}}, shared=True
                )

            # Fetch accounts & servers for world selection
            lobby_headers = {
                "Host": "lobby.ikariam.gameforge.com",
                "User-Agent": self.user_agent,
                "Accept": "application/json",
                "Accept-Language": self.accept_language,
                "Accept-Encoding": "gzip, deflate",
                "Referer": "https://lobby.ikariam.gameforge.com/{}/hub".format(
                    self.locale.replace("-", "_")
                ),
                "Authorization": f"Bearer {auth_token}",
                "DNT": "1",
                "Connection": "close",
            }
            http.headers.clear()
            http.headers.update(lobby_headers)
            accounts = json.loads(
                (
                    await http.get(
                        "https://lobby.ikariam.gameforge.com/api/users/me/accounts"
                    )
                ).text,
                strict=False,
            )
            servers = json.loads(
                (await http.get("https://lobby.ikariam.gameforge.com/api/servers")).text,
                strict=False,
            )
            unblocked = [a for a in accounts if a.get("blocked") is False]
            if len(unblocked) == 1:
                self.account = unblocked[0]
            else:
                print("With which account do you want to log in?\n")
                max_name = max(len(a["name"]) for a in unblocked)
                for idx, acc in enumerate(unblocked, start=1):
                    ag = acc["accountGroup"]
                    wname, slang = [
                        (srv["name"], srv["language"])
                        for srv in servers
                        if srv["accountGroup"] == ag
                    ][0]
                    try:
                        lastlogin = lastloginTimetoString(acc["lastLogin"])
                    except Exception:
                        lastlogin = "Unknown"
                    pad = " " * (max_name - len(acc["name"]))
                    print(f"({idx:d}) {acc['name']}{pad} [{lastlogin} - {slang} - {wname}]")
                num = read(min=1, max=len(unblocked))
                if num is None:
                    raise KeyboardInterrupt("Account selection cancelled.")
                self.account = unblocked[int(num) - 1]

            self.username = self.account["name"]
            self.login_servidor = self.account["server"]["language"]
            self.account_group = self.account["accountGroup"]
            self.mundo = str(self.account["server"]["number"])
            self.word, self.servidor = [
                (srv["name"], srv["language"])
                for srv in servers
                if srv["accountGroup"] == self.account_group
            ][0]
            config.infoUser = (
                f"Server:{self.servidor}, World:{self.word}, Player:{self.username}"
            )
            setLoggedInPlayer(self.username)
            banner()

            self.host = f"s{self.mundo}-{self.servidor}.ikariam.gameforge.com"
            self.urlBase = f"https://{self.host}/index.php?"
            self.headers = _world_headers_for(
                self.host, self.user_agent, self.accept_language
            )

            sessionData = self.getSessionData()
            proxy_conf = _extract_proxy_conf(sessionData)
            used_old = False
            if "cookies" in sessionData:
                test_jar = httpx.Cookies()
                self._restore_cookies(test_jar, sessionData["cookies"])
                async with _build_async_client(
                    proxy_conf=proxy_conf,
                    headers=self.headers,
                    cookies=test_jar,
                    transport=transport,
                ) as old_client:
                    try:
                        old_resp = await old_client.get(self.urlBase)
                        html = old_resp.text
                    except Exception as exc:
                        await _handle_proxy_error(sessionData, exc)
                    if self._is_in_vacation(html):
                        sys.exit("The account went into vacation mode")
                    if (
                        not self._is_expired(html)
                        and not self._is_session_rotated(html, response=old_resp)
                        and old_resp.status_code != 404
                    ):
                        used_old = True
                        old_client_ck = _cookie_dict(old_client.cookies)
                        final_ck = dict(sessionData["cookies"])
                        final_ck.update(old_client_ck)
                        await http.aclose()
                        game_jar = httpx.Cookies()
                        self._restore_cookies(game_jar, final_ck)
                        self.s = _build_async_client(
                            proxy_conf=proxy_conf,
                            headers=self.headers,
                            cookies=game_jar,
                            transport=transport,
                        )
                        self._proxy_signature = proxy_conf
                        if (
                            old_client_ck.get("PHPSESSID")
                            != sessionData["cookies"].get("PHPSESSID")
                            or old_client_ck.get("ikariam")
                            != sessionData["cookies"].get("ikariam")
                        ):
                            self._save_new_cookies()

            if not used_old:
                bb_ok = await _obtain_blackbox_interactive()
                self.headers = _world_headers_for(
                    self.host, self.user_agent, self.accept_language
                )
                resp = None
                resp_json = {}
                if bb_ok:
                    link_headers = {
                        "authority": "lobby.ikariam.gameforge.com",
                        "method": "POST",
                        "path": "/api/users/me/loginLink",
                        "scheme": "https",
                        "accept": "application/json",
                        "accept-encoding": _default_accept_encoding(),
                        "accept-language": self.accept_language,
                        "authorization": "Bearer " + auth_token,
                        "content-type": "application/json",
                        "origin": "https://lobby.ikariam.gameforge.com",
                        "referer": "https://lobby.ikariam.gameforge.com/{}/accounts".format(
                            self.locale.replace("-", "_")
                        ),
                        "user-agent": self.user_agent,
                    }
                    http.headers.clear()
                    http.headers.update(link_headers)
                    resp = await http.post(
                        "https://lobby.ikariam.gameforge.com/api/users/me/loginLink",
                        json={
                            "server": {
                                "language": self.login_servidor,
                                "number": self.mundo,
                            },
                            "clickedButton": "account_list",
                            "id": self.account["id"],
                            "blackbox": self.blackbox,
                        },
                    )
                    try:
                        resp_json = json.loads(resp.text, strict=False)
                        if not isinstance(resp_json, dict):
                            resp_json = {}
                    except json.JSONDecodeError:
                        resp_json = {}

                lobby_ck = _cookie_dict(http.cookies)
                await http.aclose()

                if "url" not in resp_json:
                    if resp is not None:
                        msg = f"Lobby loginLink failed ({resp.status_code}): {resp.text}"
                    else:
                        msg = "Failed to obtain blackbox token for world login."
                    self.logger.error(msg)
                    print(msg)
                    choice = await _ask_yes_no(
                        "Failed to log in... Do you want to provide the cookie manually? (Y|N): ",
                        default="y",
                    )
                    if choice == "n":
                        sys.exit(msg)

                    while True:
                        raw_ikariam = await _ask_text(
                            "\nEnter ikariam cookie manually: ",
                            allow_empty=True,
                        )
                        cleaned_ik = str(raw_ikariam or "").strip()
                        if "ikariam=" in cleaned_ik:
                            cleaned_ik = cleaned_ik.split("ikariam=", 1)[1]
                        if ";" in cleaned_ik:
                            cleaned_ik = cleaned_ik.split(";", 1)[0]
                        cleaned_ik = cleaned_ik.strip()

                        if self.s is not None and self.s is not http:
                            await self.aclose()
                        game_jar = httpx.Cookies()
                        manual_ck = dict(lobby_ck)
                        if cleaned_ik:
                            manual_ck["ikariam"] = cleaned_ik
                        self._restore_cookies(game_jar, manual_ck)
                        self.s = _build_async_client(
                            proxy_conf=proxy_conf,
                            headers=self.headers,
                            cookies=game_jar,
                            transport=transport,
                        )
                        self._proxy_signature = proxy_conf
                        try:
                            manual_resp = await self.s.get(self.urlBase)
                            html = manual_resp.text
                        except Exception as exc:
                            await _handle_proxy_error(sessionData, exc)
                        if self._is_in_vacation(html):
                            sys.exit("The account went into vacation mode")
                        if (
                            cleaned_ik
                            and not self._is_expired(html)
                            and not self._is_session_rotated(html, response=manual_resp)
                            and manual_resp.status_code != 404
                        ):
                            break
                        retry_choice = await _ask_yes_no(
                            "This cookie is expired. Do you want to try again? (Y|N): ",
                            default="y",
                        )
                        if retry_choice == "n":
                            sys.exit(msg)
                    self._save_new_cookies()
                else:
                    url = resp_json["url"]
                    if not re.search(
                        r"https://s\d+-\w{2,4}\.ikariam\.gameforge\.com/index\.php\?",
                        url,
                    ):
                        raise RuntimeError(f"Unexpected loginLink URL: {url}")
                    game_jar = httpx.Cookies()
                    self._restore_cookies(game_jar, lobby_ck)
                    self.s = _build_async_client(
                        proxy_conf=proxy_conf,
                        headers=self.headers,
                        cookies=game_jar,
                        transport=transport,
                    )
                    self._proxy_signature = proxy_conf
                    try:
                        html = (await self.s.get(url)).text
                    except Exception as exc:
                        await _handle_proxy_error(sessionData, exc)
                    if self._is_in_vacation(html):
                        sys.exit("The account went into vacation mode")
                    if self._is_expired(html):
                        sys.exit("Login error.")
                    self._save_new_cookies()

            self.logged = True
            self.dev_api_host = self.host
            self.dev_url_base = self.urlBase
            ck = _cookie_dict(self.s.cookies)
            self.dev_ikariam_cookie = ck.get("ikariam")
            self.dev_gf_token = ck.get("gf-token-production")
            self._stored_ikariam = self.dev_ikariam_cookie
            self._stored_php = ck.get("PHPSESSID")
            completed = True
            return self
        finally:
            if lobby_only or not completed:
                if self.s is not http:
                    try:
                        await http.aclose()
                    except Exception:
                        pass
                await self.aclose()
            elif self.s is not http:
                try:
                    await http.aclose()
                except Exception:
                    pass


# Alias for import compatibility across Ikabot modules & tests
Session = AsyncSession


class SyncSessionBridge:
    """Thread-safe synchronous bridge wrapping an ``AsyncSession`` and its
    running event loop via ``asyncio.run_coroutine_threadsafe``.

    Used by Flask route handlers in ``webServer.py`` and sync custom ``@task``s
    running inside worker threads.
    """

    def __init__(self, async_session, loop):
        object.__setattr__(self, "_async_session", async_session)
        object.__setattr__(self, "_loop", loop)

    def _run(self, coro):
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            if inspect.iscoroutine(coro):
                coro.close()
            raise RuntimeError(
                "SyncSessionBridge cannot be called from its own event loop thread "
                "(this would deadlock); await the underlying AsyncSession directly."
            )
        try:
            fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        except Exception:
            if inspect.iscoroutine(coro):
                coro.close()
            raise
        cancel_event = current_cancel_event.get()
        if cancel_event is None:
            return fut.result()
        while True:
            if cancel_event.is_set():
                fut.cancel()
                raise TaskCancelled()
            try:
                return fut.result(timeout=0.05)
            except concurrent.futures.TimeoutError:
                continue

    def get(self, *args, **kwargs):
        return self._run(self._async_session.get(*args, **kwargs))

    def post(self, *args, **kwargs):
        return self._run(self._async_session.post(*args, **kwargs))

    def raw_request(self, *args, **kwargs):
        return self._run(self._async_session.raw_request(*args, **kwargs))

    def import_ikariam_cookie(self, *args, **kwargs):
        return self._run(self._async_session.import_ikariam_cookie(*args, **kwargs))

    def setStatus(self, message):
        return self._async_session.setStatus(message)

    def updateProcessEntry(self, pid, **fields):
        return self._async_session.updateProcessEntry(pid, **fields)

    def getSessionData(self):
        return self._async_session.getSessionData()

    def setSessionData(self, sessionData, shared=False, keep_process_list=True):
        return self._async_session.setSessionData(
            sessionData, shared=shared, keep_process_list=keep_process_list
        )

    def deleteSessionData(self):
        return self._async_session.deleteSessionData()

    def isExpired(self, html):
        return self._async_session.isExpired(html)

    def logout(self):
        return self._async_session.logout()

    def warmConnections(self, count=6):
        return self._async_session.warmConnections(count=count)

    def __getattr__(self, name):
        return getattr(self._async_session, name)

    def __setattr__(self, name, value):
        if name in ("_async_session", "_loop"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._async_session, name, value)


def clean_gf_token(token):
    """Strip whitespace and optional ``gf-token-production=`` prefix from a lobby token."""
    raw = str(token or "").strip()
    if "gf-token-production=" in raw:
        raw = raw.split("gf-token-production=", 1)[1]
    if ";" in raw:
        raw = raw.split(";", 1)[0]
    return raw.strip().strip('"').strip("'")


async def validate_lobby_token(
    token,
    *,
    user_agent=None,
    locale=None,
    gf_lang=None,
    timeout=30.0,
    proxy_conf=None,
    transport=None,
):
    """Validate a ``gf-token-production`` token against the Gameforge lobby API.

    Returns ``(me_json, accounts, servers)``.
    """
    cleaned = clean_gf_token(token)
    if not cleaned:
        raise ValueError("gf-token-production token cannot be empty.")

    loc = (locale or config.IKABOT_LOCALE).strip() or config.IKABOT_LOCALE
    gl = (gf_lang or loc.split("-")[0]).strip() or "en"
    accept_lang = config.build_accept_language(loc, gl)
    ua = user_agent or user_agents[0]

    cookies = httpx.Cookies()
    cookies.set("gf-token-production", cleaned, domain=".gameforge.com", path="/")
    headers = {
        "Host": "lobby.ikariam.gameforge.com",
        "User-Agent": ua,
        "Accept": "application/json",
        "Accept-Language": accept_lang,
        "Accept-Encoding": "gzip, deflate",
        "DNT": "1",
        "Connection": "close",
        "Referer": "https://lobby.ikariam.gameforge.com/",
        "Authorization": f"Bearer {cleaned}",
    }

    async with _build_async_client(
        headers=headers,
        cookies=cookies,
        timeout=httpx.Timeout(float(timeout), connect=min(float(timeout), 30.0)),
        proxy_conf=proxy_conf,
        transport=transport,
    ) as client:
        me_resp = await client.get("https://lobby.ikariam.gameforge.com/api/users/me")
        if me_resp.status_code != 200:
            raise ValueError(
                f"Invalid or expired gf-token-production token (HTTP {me_resp.status_code})."
            )
        me_json = json.loads(me_resp.text, strict=False)
        if not isinstance(me_json, dict):
            raise ValueError("Unexpected response format from Gameforge /api/users/me.")

        hub_headers = dict(headers)
        hub_headers["Referer"] = "https://lobby.ikariam.gameforge.com/{}/hub".format(
            loc.replace("-", "_")
        )
        client.headers.clear()
        client.headers.update(hub_headers)

        acc_resp = await client.get(
            "https://lobby.ikariam.gameforge.com/api/users/me/accounts"
        )
        if acc_resp.status_code != 200:
            raise RuntimeError(
                f"Failed to fetch lobby accounts (HTTP {acc_resp.status_code})."
            )
        accounts = json.loads(acc_resp.text, strict=False)
        if not isinstance(accounts, list):
            raise RuntimeError("Unexpected response format from /api/users/me/accounts.")

        srv_resp = await client.get("https://lobby.ikariam.gameforge.com/api/servers")
        if srv_resp.status_code != 200:
            raise RuntimeError(
                f"Failed to fetch lobby servers (HTTP {srv_resp.status_code})."
            )
        servers = json.loads(srv_resp.text, strict=False)
        if not isinstance(servers, list):
            raise RuntimeError("Unexpected response format from /api/servers.")

        return me_json, accounts, servers


def parse_world_spec(world_str, server_str=None):
    """Parse world selector like 's301', '301', 's301-en', 'en-s301', or 'Alpha'.
    Returns (mundo: str | None, servidor: str | None, raw_world: str).
    """
    explicit_srv = str(server_str).strip().lower() if server_str else None
    if world_str is None or str(world_str).strip() == "":
        return None, explicit_srv, ""
    raw = str(world_str).strip()
    low = raw.lower()
    m = re.match(r"^s?(\d+)[-_.](\w{2,4})(?:\.ikariam\.gameforge\.com)?$", low)
    if m:
        return m.group(1), explicit_srv or m.group(2), raw
    m = re.match(r"^([a-z]{2,4})[-_.]?s?(\d+)$", low)
    if m and m.group(1) != "s":
        return m.group(2), explicit_srv or m.group(1), raw
    m = re.match(r"^s?(\d+)$", low)
    if m:
        return m.group(1), explicit_srv, raw
    return None, explicit_srv, raw


async def normal_get(url, params=None):
    """Send an async GET request to an arbitrary URL."""
    merged_url = _merge_url_params(url, params)
    try:
        async with httpx.AsyncClient(
            verify=config.do_ssl_verify,
            timeout=httpx.Timeout(60.0, connect=30.0),
            follow_redirects=True,
        ) as client:
            return await client.get(merged_url, params=None)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Internet connection failed: {exc}") from exc

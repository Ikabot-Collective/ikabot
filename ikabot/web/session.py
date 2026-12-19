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
from ikabot.helpers.apiComm import getNewBlackBoxToken
from ikabot.helpers.botComm import getUserResponse, sendToBot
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
    migrate_legacy_account,
    read_json_file,
    session_data_lock,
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


class IkariamErrorPage(Exception):
    """Ikariam returned an error page, but the session is not known to be expired."""


class SessionExpiredError(Exception):
    """Raised inside the Executor when an account's session expires, rotates,
    or enters vacation mode (instead of terminating the process).
    """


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
            try:
                if http_p and https_p and http_p != https_p:
                    kwargs["mounts"] = {
                        "http://": httpx.AsyncHTTPTransport(
                            proxy=http_p, verify=verify, limits=limits
                        ),
                        "https://": httpx.AsyncHTTPTransport(
                            proxy=https_p, verify=verify, limits=limits
                        ),
                    }
                else:
                    kwargs["proxy"] = https_p or http_p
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


def _cookie_dict(cookies):
    if cookies is None:
        return {}
    jar = getattr(cookies, "jar", None)
    if jar is not None:
        return {c.name: c.value for c in jar}
    return dict(cookies.items())


def _get_cookie_value(cookies, name):
    if cookies is None:
        return None
    jar = getattr(cookies, "jar", None)
    if jar is not None:
        for c in jar:
            if c.name == name:
                return c.value
        return None
    try:
        return cookies.get(name)
    except Exception:
        return None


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
        "Accept-Encoding": "gzip, deflate, br",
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
        if client is not None and hasattr(client, "aclose"):
            try:
                await client.aclose()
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
        sessionData = self.getSessionData()
        sessionData.pop("shared", None)
        sessionData["cookies"] = _cookie_dict(self.s.cookies)
        self.setSessionData(sessionData)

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

    async def _ensure_client(self, sessionData=None):
        """Ensure ``self.s`` exists and matches the current account proxy config."""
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
            # Proxy setting changed on disk: rebuild client cleanly while preserving cookies/headers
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
            if hasattr(old_client, "aclose"):
                try:
                    await old_client.aclose()
                except Exception:
                    pass
        return self.s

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
        if self._custom_transport is None and isinstance(old_client, httpx.AsyncClient):
            new_client = _build_async_client(
                proxy_conf=proxy_conf,
                headers=self.headers or None,
            )
            self._restore_cookies(new_client.cookies, cookie_dict)
            self.s = new_client
            self._proxy_signature = proxy_conf
            try:
                await old_client.aclose()
            except Exception:
                pass
        else:
            if self.s is None:
                await self._ensure_client(sessionData=sessionData)
            else:
                if hasattr(self.s, "headers"):
                    self.s.headers.clear()
                    self.s.headers.update(self.headers)
            self._restore_cookies(self.s.cookies, cookie_dict)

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
        try:
            response = await self.s.get(
                self.urlBase + "view=updateGlobalData&ajax=1",
                timeout=60.0,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            return None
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

    async def _session_expired(self):
        self.logger.info("_session_expired()")
        async with self._get_auth_lock():
            sessionData = self.getSessionData()
            stored_cookies = (
                sessionData.get("cookies") if isinstance(sessionData, dict) else None
            )
            cur_php = _get_cookie_value(self.s.cookies, "PHPSESSID") if self.s else None
            if (
                isinstance(stored_cookies, dict)
                and stored_cookies.get("PHPSESSID")
                and cur_php != stored_cookies.get("PHPSESSID")
            ):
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
            if (
                isinstance(stored_cookies, dict)
                and stored_cookies.get("PHPSESSID")
                and cur_php != stored_cookies.get("PHPSESSID")
            ):
                await self._get_cookie(sessionData)
                return
            self._print_session_rotated("Session expired")
            raise SessionExpiredError("Session expired")

    async def _check_cookie(self):
        self.logger.info("_check_cookie()")
        async with self._get_auth_lock():
            sessionData = self.getSessionData()
            await self._ensure_client(sessionData=sessionData)
            stored_cookies = (
                sessionData.get("cookies") if isinstance(sessionData, dict) else None
            )
            if isinstance(stored_cookies, dict) and stored_cookies:
                stored_ikariam = stored_cookies.get("ikariam")
                stored_php = stored_cookies.get("PHPSESSID")
                cur_php = _get_cookie_value(self.s.cookies, "PHPSESSID")
                imported = (
                    stored_ikariam is not None
                    and getattr(self, "_stored_ikariam", None) != stored_ikariam
                )
                if stored_ikariam is not None:
                    self._stored_ikariam = stored_ikariam
                if imported or (stored_php and cur_php != stored_php):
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
        params = dict(params) if params else {}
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

        error_page_retried = False
        while True:
            await self._check_cookie()
            try:
                req_entry = {
                    "method": "GET",
                    "url": target_url,
                    "params": params,
                    "payload": None,
                    "proxies": self._proxy_signature,
                    "headers": dict(self.s.headers),
                    "response": None,
                }
                self.requestHistory.append(req_entry)
                self.logger.debug(f"About to send: {str(req_entry)}")

                response = await self.s.get(target_url, params=params, **req_kwargs)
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
                    cookies = _cookie_dict(self.s.cookies)
                    self.dev_ikariam_cookie = cookies.get("ikariam")
                    self.dev_gf_token = cookies.get("gf-token-production")
                except Exception:
                    pass

                return response if fullResponse else html
            except AssertionError:
                await self._session_expired()
            except httpx.TimeoutException:
                self.logger.warning(
                    f"Timeout occurred on request, retrying in {ConnectionError_wait}s\n{str(params) + ' --> ' + target_url}"
                )
                await asyncio.sleep(ConnectionError_wait)
            except httpx.HTTPError:
                self.logger.warning(
                    f"Connection error occurred, retrying in {ConnectionError_wait}s\n{str(params) + ' --> ' + target_url}"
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
        payload_original = dict(payloadPost) if payloadPost else {}
        params_original = dict(params) if params else {}
        req_kwargs = dict(kwargs)
        if "allow_redirects" in req_kwargs:
            req_kwargs["follow_redirects"] = bool(req_kwargs.pop("allow_redirects"))
        req_kwargs.pop("verify", None)

        while True:
            await self._check_cookie()
            token = await self._token()

            payload_send = dict(payload_original)
            params_send = dict(params_original)
            target_url = url_original.replace(actionRequest, token)
            if "actionRequest" in payload_send:
                payload_send["actionRequest"] = token
            if "actionRequest" in params_send:
                params_send["actionRequest"] = token

            if noIndex:
                target_url = self.urlBase.replace("index.php", "") + target_url
            else:
                target_url = self.urlBase + target_url
            if noQuery:
                target_url = target_url.replace("?", "")

            try:
                req_entry = {
                    "method": "POST",
                    "url": target_url,
                    "params": params_send,
                    "payload": payload_send,
                    "proxies": self._proxy_signature,
                    "headers": dict(self.s.headers),
                    "response": None,
                }
                self.requestHistory.append(req_entry)
                self.logger.debug(f"About to send: {str(req_entry)}")

                response = await self.s.post(
                    target_url, data=payload_send, params=params_send, **req_kwargs
                )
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
                        sessionData = self.getSessionData()
                        if sessionData.get("actionRequestToken") == token:
                            sessionData.pop("actionRequestToken", None)
                            sessionData.pop("shared", None)
                            self.setSessionData(sessionData)
                    continue

                try:
                    self.dev_api_host = self.host
                    self.dev_url_base = self.urlBase
                    cookies = _cookie_dict(self.s.cookies)
                    self.dev_ikariam_cookie = cookies.get("ikariam")
                    self.dev_gf_token = cookies.get("gf-token-production")
                except Exception:
                    pass

                url_query = urllib.parse.parse_qs(url_original.split("?", 1)[-1])
                if "action" in payload_send or "action" in params_send or "action" in url_query:
                    new_token = re.search(r'actionRequest"?:\s*"(.*?)"', resp)
                    async with self._get_token_lock():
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
            except httpx.TimeoutException:
                self.logger.warning(
                    f"Timeout occurred on POST request, retrying in {ConnectionError_wait}s\n{str(params_send) + ' --> ' + target_url}"
                )
                await asyncio.sleep(ConnectionError_wait)
            except httpx.HTTPError:
                self.logger.warning(
                    f"Connection error occurred on POST, retrying in {ConnectionError_wait}s\n{str(params_send) + ' --> ' + target_url}"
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
        await self._ensure_client()
        target = str(url or "")
        if not target.startswith(("http://", "https://")):
            if noIndex:
                target = self.urlBase.replace("index.php", "") + target
            else:
                target = self.urlBase + target
            if noQuery:
                target = target.replace("?", "")
        req_kwargs = dict(kwargs)
        req_kwargs.pop("verify", None)
        return await self.s.request(
            method.upper(),
            target,
            params=params,
            data=payload,
            follow_redirects=allow_redirects,
            **req_kwargs,
        )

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

        await self._ensure_client()
        base_headers = dict(self.s.headers)
        base_cookies = _cookie_dict(self.s.cookies)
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
                    try:
                        check = await self.s.get(self.urlBase, timeout=60.0)
                        previous_alive = not (
                            self._is_expired(check.text)
                            or check.status_code == 404
                            or self._is_session_rotated(check.text, response=check)
                            or self._is_in_vacation(check.text)
                        )
                    except httpx.HTTPError:
                        previous_alive = False
                msg = (
                    "The provided cookie is invalid. This session keeps using the previous cookie."
                    if previous_alive
                    else "The provided cookie is invalid and the previous session is no longer valid either."
                )
                return {"ok": False, "previous_alive": previous_alive, "message": msg}

            verified_cookies = _cookie_dict(test_client.cookies)
            verified_cookies["ikariam"] = cleaned

        async with self._get_auth_lock():
            self._restore_cookies(self.s.cookies, verified_cookies)
            sessionData = self.getSessionData()
            sessionData.pop("shared", None)
            cookies = dict(sessionData.get("cookies") or {})
            cookies.update(verified_cookies)
            cookies["ikariam"] = cleaned
            sessionData["cookies"] = cookies
            self.setSessionData(sessionData)
            self._stored_ikariam = cleaned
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

        if verify:
            try:
                resp = await self.s.get(self.urlBase, timeout=60.0)
            except Exception:
                await self.aclose()
                raise
            html = resp.text
            if self._is_in_vacation(html):
                await self.aclose()
                raise RuntimeError("The account is in vacation mode.")
            if (
                self._is_expired(html)
                or self._is_session_rotated(html, response=resp)
                or resp.status_code == 404
            ):
                await self.aclose()
                raise RuntimeError("Provided session cookies are invalid or expired.")

        if save:
            self._save_new_cookies()
            gf_token = cookies.get("gf-token-production")
            if gf_token:
                self.setSessionData(
                    {"lobby": {"gf-token-production": gf_token}}, shared=True
                )

        self.dev_api_host = self.host
        self.dev_url_base = self.urlBase
        cookie_dict = _cookie_dict(self.s.cookies)
        self.dev_ikariam_cookie = cookie_dict.get("ikariam")
        self.dev_gf_token = cookie_dict.get("gf-token-production")
        self._stored_ikariam = self.dev_ikariam_cookie
        return self

    @classmethod
    async def from_saved(
        cls,
        mail=None,
        world=None,
        server=None,
        player=None,
        account_id=None,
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
        selected_ua = user_agents[sum(ord(c) for c in self.mail) % len(user_agents)]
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
                    final_cookies = dict(cookie_dict)
                    final_cookies.update(_cookie_dict(old_client.cookies))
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
                    return True
                return False

        def _finalize():
            self.logged = True
            self.dev_api_host = self.host
            self.dev_url_base = self.urlBase
            cookies = _cookie_dict(self.s.cookies)
            self.dev_ikariam_cookie = cookies.get("ikariam")
            self.dev_gf_token = cookies.get("gf-token-production")
            self._stored_ikariam = self.dev_ikariam_cookie
            return self

        gf_token = (
            user_data.get("shared", {}).get("lobby", {}).get("gf-token-production")
        )
        lobby_client = _build_async_client(transport=transport)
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
                if not os.environ.get(PLAYER_ENV_VAR):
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
                    "accept-encoding": "gzip, deflate, br",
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
                    r"https://s\d+-\w{2}\.ikariam\.gameforge\.com/index\.php\?", url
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
                    await self.aclose()
                    raise RuntimeError("The account is in vacation mode.")
                if self._is_expired(html):
                    await self.aclose()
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

    @classmethod
    async def interactive_login(
        cls,
        *,
        mail=None,
        password=None,
        lobby_only=False,
        prompt_fn=None,
        transport=None,
    ):
        """Client-side async interactive login (Email & Password, 2FA OTP,
        interactive captcha, blackbox / manual blackbox / gf-token fallback).

        When ``lobby_only=True``, stops after acquiring ``gf-token-production``
        and returns ``{"gf_token", "email", "user_agent", "locale", "gf_lang", "timezone_id"}``
        (or ``None`` if cancelled). Otherwise completes world selection and returns
        an authenticated ``AsyncSession``.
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
                        selected = saved_users[read(min=1, max=len(saved_users), digit=True) - 1]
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

        http = _build_async_client(transport=transport)
        self.s = http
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
                print("Obtaining new blackbox token, please wait...")
                blackbox_loaded = False
                try:
                    bb_res = getNewBlackBoxToken(self)
                    blackbox_token = await bb_res if inspect.isawaitable(bb_res) else bb_res
                    if self.api_user_agent:
                        self.user_agent = self.api_user_agent
                    assert any(c.isupper() for c in blackbox_token), "The token must contain uppercase letters."
                    assert any(c.islower() for c in blackbox_token), "The token must contain lowercase letters."
                    assert any(c.isdigit() for c in blackbox_token), "The token must contain digits."
                    self.blackbox = blackbox_token
                    blackbox_loaded = True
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
                        blackbox_loaded = True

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
                    if lobby_only:
                        return {
                            "gf_token": cleaned,
                            "email": self.mail,
                            "user_agent": self.user_agent,
                            "locale": self.locale,
                            "gf_lang": self.gf_lang,
                            "timezone_id": self.timezone_id,
                        }
                    http.cookies.set(
                        "gf-token-production", cleaned, domain=".gameforge.com", path="/"
                    )
                    if not await self._test_lobby_cookie(http):
                        sys.exit("The provided gf-token-production cookie is invalid or expired\n")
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
                            "Accept-Encoding": "gzip, deflate, br",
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

                    # Interactive image-drop captcha challenge
                    attempts = 0
                    while (
                        "gf-challenge-id" in r.headers
                        and "token" not in r.text
                        and attempts < 3
                    ):
                        attempts += 1
                        challenge_id = r.headers["gf-challenge-id"].split(";")[0]
                        http.headers.clear()
                        http.headers.update(
                            {
                                "accept": "*/*",
                                "accept-encoding": "gzip, deflate, br",
                                "accept-language": self.accept_language,
                                "dnt": "1",
                                "origin": "https://lobby.ikariam.gameforge.com",
                                "referer": "https://lobby.ikariam.gameforge.com/",
                                "user-agent": self.user_agent,
                            }
                        )
                        await http.get(f"https://challenge.gameforge.com/challenge/{challenge_id}")
                        await http.get("https://image-drop-challenge.gameforge.com/index.js")
                        meta = (
                            await http.get(
                                f"https://image-drop-challenge.gameforge.com/challenge/{challenge_id}/en-GB"
                            )
                        ).json()
                        ts = meta["lastUpdated"]
                        text_img = (
                            await http.get(
                                f"https://image-drop-challenge.gameforge.com/challenge/{challenge_id}/en-GB/text?{ts}"
                            )
                        ).content
                        drag_img = (
                            await http.get(
                                f"https://image-drop-challenge.gameforge.com/challenge/{challenge_id}/en-GB/drag-icons?{ts}"
                            )
                        ).content
                        await http.get(
                            f"https://image-drop-challenge.gameforge.com/challenge/{challenge_id}/en-GB/drop-target?{ts}"
                        )
                        try:
                            ans = await asyncio.to_thread(
                                break_interactive_captcha, text_img, drag_img
                            )
                            captcha_sent = (
                                await http.post(
                                    f"https://image-drop-challenge.gameforge.com/challenge/{challenge_id}/en-GB",
                                    json={"answer": ans},
                                )
                            ).json()
                            if captcha_sent.get("status") == "solved":
                                r = await _post_mauth(login_data, challenge_id=challenge_id)
                            else:
                                break
                        except Exception as exc:
                            print(f"Automatic interactive captcha failed: {exc}")
                            if not lobby_only:
                                await sendToBot(self, "", Photo=text_img)
                                await sendToBot(
                                    self,
                                    "Please send the number of the correct image (1, 2, 3 or 4)",
                                    Photo=drag_img,
                                )
                                captcha_start = time.time()
                                while True:
                                    responses = await getUserResponse(self, fullResponse=True)
                                    if responses and responses[-1]["date"] >= captcha_start:
                                        try:
                                            ans = int(responses[-1]["text"]) - 1
                                            captcha_sent = (
                                                await http.post(
                                                    f"https://image-drop-challenge.gameforge.com/challenge/{challenge_id}/en-GB",
                                                    json={"answer": ans},
                                                )
                                            ).json()
                                            if captcha_sent.get("status") == "solved":
                                                r = await _post_mauth(login_data, challenge_id=challenge_id)
                                            break
                                        except ValueError:
                                            pass
                                    await asyncio.sleep(5)
                            else:
                                break

                    if "token" not in r.text:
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
                self.account = unblocked[num - 1]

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
                    old_resp = await old_client.get(self.urlBase)
                    html = old_resp.text
                    if (
                        not self._is_expired(html)
                        and not self._is_session_rotated(html, response=old_resp)
                        and old_resp.status_code != 404
                    ):
                        used_old = True
                        final_ck = dict(sessionData["cookies"])
                        final_ck.update(_cookie_dict(old_client.cookies))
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

            if not used_old:
                print("Obtaining new blackbox token, please wait...")
                bb_res = getNewBlackBoxToken(self)
                self.blackbox = await bb_res if inspect.isawaitable(bb_res) else bb_res
                link_headers = {
                    "authority": "lobby.ikariam.gameforge.com",
                    "method": "POST",
                    "path": "/api/users/me/loginLink",
                    "scheme": "https",
                    "accept": "application/json",
                    "accept-encoding": "gzip, deflate, br",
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
                resp_json = json.loads(resp.text, strict=False)
                if "url" not in resp_json:
                    raise RuntimeError(
                        f"Lobby loginLink failed ({resp.status_code}): {resp.text}"
                    )
                url = resp_json["url"]
                lobby_ck = _cookie_dict(http.cookies)
                await http.aclose()
                game_jar = httpx.Cookies()
                self._restore_cookies(game_jar, lobby_ck)
                self.s = _build_async_client(
                    proxy_conf=proxy_conf,
                    headers=self.headers,
                    cookies=game_jar,
                    transport=transport,
                )
                self._proxy_signature = proxy_conf
                html = (await self.s.get(url)).text
                if self._is_in_vacation(html):
                    await self.aclose()
                    sys.exit("The account went into vacation mode")
                if self._is_expired(html):
                    await self.aclose()
                    sys.exit("Login error.")
                self._save_new_cookies()

            self.logged = True
            self.dev_api_host = self.host
            self.dev_url_base = self.urlBase
            ck = _cookie_dict(self.s.cookies)
            self.dev_ikariam_cookie = ck.get("ikariam")
            self.dev_gf_token = ck.get("gf-token-production")
            self._stored_ikariam = self.dev_ikariam_cookie
            return self
        finally:
            if lobby_only:
                await self.aclose()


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
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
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
    try:
        async with httpx.AsyncClient(
            verify=config.do_ssl_verify,
            timeout=httpx.Timeout(60.0, connect=30.0),
            follow_redirects=True,
        ) as client:
            return await client.get(url, params=params)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Internet connection failed: {exc}") from exc

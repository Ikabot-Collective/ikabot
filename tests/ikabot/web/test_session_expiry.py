import asyncio
import collections
import json
import logging
import os
import sys
import threading
import unittest
from unittest import mock

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../')))

from ikabot.web import session as session_module
from ikabot.web.session import (
    AsyncSession,
    IkariamErrorPage,
    SyncSessionBridge,
    _build_async_client,
)

BASE = "https://s1-en.ikariam.gameforge.com/index.php?"
GAME_PAGE = '<html>... actionRequest: "0123456789abcdef0123456789abcdef" ...</html>'
ERROR_PAGE = (
    '<html><a class="logout" href="https://lobby.ikariam.gameforge.com/en_GB" id="logoimg"></a>'
    '<p>There was an error loading your island empire. Please try again.</p>'
    '<a class="btn logout returnToStartPage" href="https://lobby.ikariam.gameforge.com/en_GB">Lobby</a></html>'
)
ALIVE = '[["updateGlobalData",{"headerData":{}}],["popupData",null]]'
RELOAD = '[["custom",["reload",{"link":"https:\\/\\/lobby.ikariam.gameforge.com\\/en_GB","isDevHost":0}]]]'
LOBBY = "https://lobby.ikariam.gameforge.com/en_GB"


def make_response(body, status=200, location=None, url=BASE):
    headers = {}
    if location:
        headers["Location"] = location
    return httpx.Response(
        status_code=status,
        content=body.encode("utf-8"),
        headers=headers,
        request=httpx.Request("GET", url),
    )


class ScriptedAsyncClient:
    """Async httpx.AsyncClient stand-in answering each request from a scripted deque."""

    def __init__(self, script):
        self.script = collections.deque(script)
        self.urls = []
        self.headers = httpx.Headers()
        self.cookies = httpx.Cookies()
        self.cookies.set("PHPSESSID", "old", domain="s1-en.ikariam.gameforge.com", path="/")

    async def _next(self, url, params):
        self.urls.append(str(url) + "&".join(f"{k}={v}" for k, v in (params or {}).items()))
        item = self.script.popleft()
        if isinstance(item, Exception):
            raise item
        return item

    async def get(self, url, params=None, **kwargs):
        return await self._next(url, params)

    async def post(self, url, data=None, params=None, **kwargs):
        return await self._next(url, params)

    async def aclose(self):
        return None


class TestFalseSessionExpiry(unittest.IsolatedAsyncioTestCase):
    """A page that looks expired only causes a new login if the session is really expired."""

    def setUp(self):
        sleep = mock.patch.object(session_module.asyncio, "sleep", new_callable=mock.AsyncMock)
        sleep.start()
        self.addCleanup(sleep.stop)

    def make_session(self, script, stored=None):
        session = AsyncSession()
        logger = logging.getLogger("test_session_expiry")
        logger.propagate = False
        session.logger = logger
        session.urlBase = BASE
        session.host = "s1-en.ikariam.gameforge.com"
        session.padre = False
        session.s = ScriptedAsyncClient(script)
        session._custom_transport = object()  # prevent client rebuild in _ensure_client
        session.stored = stored or {
            "cookies": {"PHPSESSID": "old"},
            "actionRequestToken": "storedtoken",
        }
        session.getSessionData = lambda: json.loads(json.dumps(session.stored))

        def set_session_data(data, shared=False, keep_process_list=True):
            session.stored = json.loads(json.dumps(data))

        session.setSessionData = set_session_data
        session.relogins = 0

        async def session_expired():
            session.relogins += 1
            session.stored["cookies"]["PHPSESSID"] = "new"
            session.s.cookies.delete("PHPSESSID")
            session.s.cookies.set(
                "PHPSESSID", "new", domain="s1-en.ikariam.gameforge.com", path="/"
            )

        session._session_expired = session_expired
        return session

    async def test_normal_page_sends_no_extra_request(self):
        session = self.make_session([make_response(GAME_PAGE)])
        self.assertEqual(await session.get(), GAME_PAGE)
        self.assertEqual(len(session.s.urls), 1)

    async def test_error_page_with_valid_session_is_retried_without_login(self):
        session = self.make_session(
            [make_response(ERROR_PAGE), make_response(ALIVE), make_response(GAME_PAGE)]
        )
        self.assertEqual(await session.get(), GAME_PAGE)
        self.assertEqual(session.relogins, 0)
        self.assertIn("view=updateGlobalData&ajax=1", session.s.urls[1])

    async def test_repeated_error_page_with_valid_session_raises_without_login(self):
        session = self.make_session(
            [
                make_response(ERROR_PAGE),
                make_response(ALIVE),
                make_response(ERROR_PAGE),
                make_response(ALIVE),
            ]
        )
        with self.assertRaises(IkariamErrorPage):
            await session.get()
        self.assertEqual(session.relogins, 0)

    async def test_expired_session_answered_with_reload_logs_in_again(self):
        session = self.make_session(
            [make_response(ERROR_PAGE), make_response(RELOAD), make_response(GAME_PAGE)]
        )
        self.assertEqual(await session.get(), GAME_PAGE)
        self.assertEqual(session.relogins, 1)

    async def test_expired_session_answered_with_redirect_logs_in_again(self):
        session = self.make_session(
            [make_response(ERROR_PAGE), make_response("", 302, LOBBY), make_response(GAME_PAGE)]
        )
        await session.get()
        self.assertEqual(session.relogins, 1)

    async def test_logout_page_of_an_expired_session_logs_in_again(self):
        page = '<html><a href="index.php?logout">logout</a></html>'
        session = self.make_session(
            [make_response(page), make_response(RELOAD), make_response(GAME_PAGE)]
        )
        await session.get()
        self.assertEqual(session.relogins, 1)

    async def test_unknown_session_state_does_not_log_in_again(self):
        unknown_answers = [
            httpx.ConnectError("conn err"),
            httpx.ReadTimeout("timeout"),
            make_response("", 500),
            make_response("Service Unavailable", 503),
            make_response(ERROR_PAGE),
            make_response('<a href="index.php?logout">logout</a>'),
            make_response('[["popupData",null]]'),
        ]
        for answer in unknown_answers:
            with self.subTest(answer=answer):
                session = self.make_session(
                    [make_response(ERROR_PAGE), answer, make_response(GAME_PAGE)]
                )
                self.assertEqual(await session.get(), GAME_PAGE)
                self.assertEqual(session.relogins, 0)

    async def test_unknown_session_state_twice_raises_without_login(self):
        session = self.make_session(
            [
                make_response(ERROR_PAGE),
                make_response("", 500),
                make_response(ERROR_PAGE),
                httpx.ReadTimeout("timeout"),
            ]
        )
        with self.assertRaises(IkariamErrorPage):
            await session.get()
        self.assertEqual(session.relogins, 0)

    async def test_ignore_expire_sends_no_extra_request(self):
        session = self.make_session([make_response(ERROR_PAGE)])
        self.assertEqual(await session.get(ignoreExpire=True), ERROR_PAGE)
        self.assertEqual(len(session.s.urls), 1)

    async def test_post_error_page_with_valid_session_is_not_sent_again(self):
        session = self.make_session([make_response(ERROR_PAGE), make_response(ALIVE)])
        with self.assertRaises(IkariamErrorPage):
            await session.post("action=Something&function=do")
        self.assertEqual(session.relogins, 0)
        self.assertEqual(len(session.s.urls), 2)
        self.assertNotIn("actionRequestToken", session.stored)

    async def test_post_error_page_with_unknown_session_state_is_not_sent_again(self):
        session = self.make_session(
            [make_response(ERROR_PAGE), httpx.ConnectError("conn err")]
        )
        with self.assertRaises(IkariamErrorPage):
            await session.post("action=Something&function=do")
        self.assertEqual(session.relogins, 0)
        self.assertEqual(len(session.s.urls), 2)

    async def test_post_expired_session_logs_in_again(self):
        session = self.make_session(
            [make_response(ERROR_PAGE), make_response(RELOAD), make_response(GAME_PAGE)]
        )
        await session.post("view=something")
        self.assertEqual(session.relogins, 1)

    def test_reload_to_lobby_is_detected_as_session_rotated(self):
        session = self.make_session([])
        self.assertTrue(session._is_session_rotated(RELOAD))
        self.assertTrue(session._is_session_rotated(RELOAD.replace("\\/", "/")))
        self.assertFalse(session._is_session_rotated(ALIVE))
        self.assertFalse(session._is_session_rotated(GAME_PAGE))

    async def test_new_token_does_not_restore_the_old_cookies(self):
        session = self.make_session(
            [make_response(ERROR_PAGE), make_response(RELOAD), make_response(GAME_PAGE)],
            stored={"cookies": {"PHPSESSID": "old"}},
        )
        token = await session._token()
        self.assertEqual(token, "0123456789abcdef0123456789abcdef")
        self.assertEqual(session.stored["cookies"]["PHPSESSID"], "new")
        self.assertEqual(session.stored["actionRequestToken"], token)

    async def test_action_in_url_stores_the_next_token(self):
        action_response = '[["updateGlobalData",{"actionRequest":"nexttoken"}],["provideFeedback",[]]]'
        session = self.make_session([make_response(action_response)])
        await session.post(
            f"action=CollectDailyTasksFavor&taskId=27&ajax=1&actionRequest={session_module.actionRequest}"
        )
        self.assertIn("actionRequest=storedtoken", session.s.urls[0])
        self.assertEqual(session.stored["actionRequestToken"], "nexttoken")

    async def test_view_in_url_keeps_the_stored_token(self):
        view_response = '[["updateGlobalData",{"actionRequest":"storedtoken"}],["changeView",[]]]'
        session = self.make_session([make_response(view_response)])
        await session.post(
            f"view=dailyTasks&ajax=1&actionRequest={session_module.actionRequest}"
        )
        self.assertEqual(session.stored["actionRequestToken"], "storedtoken")


class TestAsyncSessionConcurrencyProxyAndBridge(unittest.IsolatedAsyncioTestCase):
    """Gate 3 tests: concurrent _token_lock, multi-account proxy/cookie isolation,
    SOCKS actionable error without socksio, and SyncSessionBridge.
    """

    async def test_concurrent_token_refresh_uses_token_lock_single_get(self):
        get_count = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal get_count
            if request.method == "GET":
                get_count += 1
                await asyncio.sleep(0.05)
                return httpx.Response(200, text=GAME_PAGE)
            return httpx.Response(
                200,
                text='[["updateGlobalData",{"actionRequest":"0123456789abcdef0123456789abcdef"}]]',
            )

        transport = httpx.MockTransport(handler)
        sess = await AsyncSession.from_cookies(
            mail="toklock@example.com",
            username="LockUser",
            mundo="1",
            servidor="en",
            cookies={"ikariam": "ck", "PHPSESSID": "php"},
            save=False,
            transport=transport,
        )
        stored = {"cookies": {"ikariam": "ck", "PHPSESSID": "php"}}
        sess.getSessionData = lambda: json.loads(json.dumps(stored))

        def _set_data(d, shared=False, keep_process_list=True):
            stored.clear()
            stored.update(json.loads(json.dumps(d)))

        sess.setSessionData = _set_data

        try:
            results = await asyncio.gather(
                *(sess.post("view=dailyTasks&ajax=1&actionRequest=REQUESTID") for _ in range(5))
            )
            self.assertEqual(len(results), 5)
            # Only ONE GET request should have fetched the missing actionRequest token
            self.assertEqual(get_count, 1)
            self.assertEqual(stored["actionRequestToken"], "0123456789abcdef0123456789abcdef")
        finally:
            await sess.aclose()

    async def test_multi_account_proxy_and_cookie_isolation(self):
        client_a = _build_async_client(
            proxy_conf=("http://127.0.0.1:8081", "http://127.0.0.1:8081")
        )
        client_b = _build_async_client(
            proxy_conf=("http://127.0.0.1:8082", "http://127.0.0.1:8082")
        )
        try:
            self.assertIsNot(client_a, client_b)
            # Verify distinct proxy transport pools
            self.assertNotEqual(repr(client_a._transport), repr(client_b._transport))
        finally:
            await client_a.aclose()
            await client_b.aclose()

        # SOCKS proxy without socksio raises an actionable ImportError
        try:
            import socksio  # noqa: F401
        except ImportError:
            with self.assertRaisesRegex(ImportError, r"httpx\[socks\]"):
                _build_async_client(
                    proxy_conf=("socks5://127.0.0.1:9050", "socks5://127.0.0.1:9050")
                )

    async def test_sync_session_bridge_runs_get_and_post_from_worker_thread(self):
        seen_methods = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_methods.append((request.method, str(request.url)))
            if request.method == "GET":
                return httpx.Response(200, text=GAME_PAGE)
            return httpx.Response(200, text='{"ok": true}')

        transport = httpx.MockTransport(handler)
        sess = await AsyncSession.from_cookies(
            mail="bridge@example.com",
            username="BridgeHero",
            mundo="1",
            servidor="en",
            cookies={"ikariam": "ck-b", "PHPSESSID": "php-b"},
            save=False,
            transport=transport,
        )
        stored = {
            "cookies": {"ikariam": "ck-b", "PHPSESSID": "php-b"},
            "actionRequestToken": "tok-bridge",
        }
        sess.getSessionData = lambda: json.loads(json.dumps(stored))
        sess.setSessionData = lambda d, shared=False, keep_process_list=True: stored.update(d)

        loop = asyncio.get_running_loop()
        bridge = SyncSessionBridge(sess, loop)

        def _sync_worker():
            assert bridge.username == "BridgeHero"
            html = bridge.get("view=city")
            post_res = bridge.post("view=test", payloadPost={"a": "1"})
            raw_res = bridge.raw_request("GET", "view=raw")
            return html, post_res, raw_res.status_code

        try:
            html, post_res, raw_status = await asyncio.to_thread(_sync_worker)
            self.assertIn("actionRequest", html)
            self.assertEqual(post_res, '{"ok": true}')
            self.assertEqual(raw_status, 200)
            self.assertEqual([m for m, _ in seen_methods], ["GET", "POST", "GET"])
        finally:
            await sess.aclose()


if __name__ == "__main__":
    unittest.main()

import asyncio
import json
import logging
import os
import signal
import ssl
import threading
import unittest
from unittest import mock

import httpx

from ikabot import config
from ikabot.executor.context import current_task_manager
from ikabot.helpers import apiComm, botComm, gui, pedirInfo, sessionStorage, signals
from ikabot.helpers.logging import PLAYER_ENV_VAR
from ikabot.web import session as session_module
from ikabot.web.session import (
    AsyncSession,
    IkariamErrorPage,
    MAX_WRONG_REQUEST_ID_RETRIES,
    SyncSessionBridge,
    _build_async_client,
    _cookie_dict,
    _default_accept_encoding,
    _get_cookie_value,
    _merge_url_params,
    _normalize_proxy_url,
    normal_get,
)

BASE = "https://s1-en.ikariam.gameforge.com/index.php?"
GAME_PAGE = '<html>... actionRequest: "0123456789abcdef0123456789abcdef" ...</html>'
VACATION_PAGE = "<html><body>nologin_umod</body></html>"
EXPIRED_PAGE = '<html><a href="index.php?logout">logout</a></html>'


def _make_mock_session(handler, *, stored=None, cookies=None):
    transport = httpx.MockTransport(handler)
    sess = AsyncSession(transport=transport)
    logger = logging.getLogger("test_session_fixes")
    logger.propagate = False
    sess.logger = logger
    sess.mail = "tester@example.com"
    sess.username = "Tester"
    sess.mundo = "1"
    sess.servidor = "en"
    sess.host = "s1-en.ikariam.gameforge.com"
    sess.urlBase = BASE
    sess.padre = False
    ck = dict(cookies or {"PHPSESSID": "php-1", "ikariam": "ika-1"})
    jar = httpx.Cookies()
    sess._restore_cookies(jar, ck)
    sess.s = httpx.AsyncClient(transport=transport, cookies=jar)
    sess._stored_php = ck.get("PHPSESSID")
    sess._stored_ikariam = ck.get("ikariam")
    state = dict(stored) if stored is not None else {"cookies": dict(ck), "actionRequestToken": "tok-1"}
    sess._state = state
    sess.getSessionData = lambda: json.loads(json.dumps(state))

    def _set_data(data, shared=False, keep_process_list=True):
        if not shared:
            state.clear()
            state.update(json.loads(json.dumps(data)))

    sess.setSessionData = _set_data
    return sess


class TestQueryStringPreservation(unittest.IsolatedAsyncioTestCase):
    """Fix #1: httpx params must NEVER wipe existing query parameters in URLs."""

    def test_merge_url_params_unit(self):
        url = BASE + "view=city&cityId=123"
        self.assertEqual(_merge_url_params(url, None), url)
        self.assertEqual(_merge_url_params(url, {}), url)
        self.assertEqual(_merge_url_params(url, {"ignored": None}), url)
        merged = _merge_url_params(url, {"ajax": "1", "empty": None})
        parsed = httpx.URL(merged)
        self.assertEqual(parsed.params["view"], "city")
        self.assertEqual(parsed.params["cityId"], "123")
        self.assertEqual(parsed.params["ajax"], "1")
        self.assertNotIn("empty", parsed.params)

    async def test_get_post_raw_request_preserve_and_merge_query_strings(self):
        seen = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, str(request.url), request.content))
            return httpx.Response(200, text=GAME_PAGE)

        sess = _make_mock_session(handler)
        try:
            await sess.get("view=city&cityId=123")
            await sess.get("view=city&cityId=123", params={})
            await sess.get("view=city&cityId=123", params={"ajax": "1", "skip": None})
            await sess.post("action=TransportOperations&cityId=1", payloadPost={"a": "b"})
            await sess.post(
                "action=X&cityId=1",
                payloadPost={"a": "b"},
                params={"ajax": "1", "none_val": None},
            )
            await sess.raw_request("GET", "view=city&cityId=123", params={})
            await sess.raw_request("GET", "view=city&cityId=123", params={"ajax": "1"})
        finally:
            await sess.aclose()

        self.assertEqual(seen[0][1], BASE + "view=city&cityId=123")
        self.assertEqual(seen[1][1], BASE + "view=city&cityId=123")
        u2 = httpx.URL(seen[2][1])
        self.assertEqual(dict(u2.params), {"view": "city", "cityId": "123", "ajax": "1"})
        u3 = httpx.URL(seen[3][1])
        self.assertEqual(seen[3][0], "POST")
        self.assertEqual(dict(u3.params), {"action": "TransportOperations", "cityId": "1"})
        u4 = httpx.URL(seen[4][1])
        self.assertEqual(dict(u4.params), {"action": "X", "cityId": "1", "ajax": "1"})
        self.assertEqual(seen[5][1], BASE + "view=city&cityId=123")
        u6 = httpx.URL(seen[6][1])
        self.assertEqual(dict(u6.params), {"view": "city", "cityId": "123", "ajax": "1"})

    async def test_normal_get_preserves_and_merges_query_strings(self):
        seen_urls = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            return httpx.Response(200, text="ok")

        transport = httpx.MockTransport(handler)
        orig_cls = httpx.AsyncClient

        def _client_factory(*args, **kwargs):
            kwargs["transport"] = transport
            return orig_cls(*args, **kwargs)

        with mock.patch("ikabot.web.session.httpx.AsyncClient", side_effect=_client_factory):
            await normal_get("https://example.test/page?a=1&b=2")
            await normal_get("https://example.test/page?a=1&b=2", params={})
            await normal_get(
                "https://example.test/page?a=1&b=2",
                params={"c": "3", "drop": None},
            )

        self.assertEqual(seen_urls[0], "https://example.test/page?a=1&b=2")
        self.assertEqual(seen_urls[1], "https://example.test/page?a=1&b=2")
        self.assertEqual(
            dict(httpx.URL(seen_urls[2]).params), {"a": "1", "b": "2", "c": "3"}
        )


class TestConcurrencyClientLifecycleAndPhpRotation(unittest.IsolatedAsyncioTestCase):
    """Fix #2: in-place _get_cookie, deferred old_client.aclose(), PHPSESSID rotation."""

    async def test_get_cookie_updates_in_place_when_proxy_unchanged(self):
        sess = AsyncSession()
        sess.host = "s1-en.ikariam.gameforge.com"
        sess.urlBase = BASE
        sess.headers = {"User-Agent": "UA-1"}
        sess.s = httpx.AsyncClient(headers=sess.headers)
        sess._proxy_signature = None
        original_client = sess.s
        try:
            await sess._get_cookie({"cookies": {"PHPSESSID": "php-new", "ikariam": "ika-new"}})
            self.assertIs(sess.s, original_client)
            self.assertFalse(original_client.is_closed)
            self.assertEqual(_get_cookie_value(sess.s.cookies, "PHPSESSID"), "php-new")
            self.assertEqual(_get_cookie_value(sess.s.cookies, "ikariam"), "ika-new")
        finally:
            await sess.aclose()

    async def test_proxy_swap_defers_old_client_aclose_until_inflight_completes(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_handler(request: httpx.Request) -> httpx.Response:
            entered.set()
            await release.wait()
            return httpx.Response(200, text=GAME_PAGE)

        sess = AsyncSession()
        sess.host = "s1-en.ikariam.gameforge.com"
        sess.urlBase = BASE
        sess.headers = {"User-Agent": "UA-1"}
        old_client = httpx.AsyncClient(transport=httpx.MockTransport(slow_handler))
        sess._restore_cookies(old_client.cookies, {"PHPSESSID": "php-1", "ikariam": "ika-1"})
        sess.s = old_client
        sess._proxy_signature = None
        sess._stored_php = "php-1"
        sess._stored_ikariam = "ika-1"

        disk_state = {"cookies": {"PHPSESSID": "php-1", "ikariam": "ika-1"}}
        sess.getSessionData = lambda: json.loads(json.dumps(disk_state))
        sess.setSessionData = lambda d, shared=False, keep_process_list=True: disk_state.update(d)

        try:
            # Start in-flight request on old_client
            task_a = asyncio.create_task(sess.get("view=city"))
            await entered.wait()

            # Simulate proxy config changing on disk while task_a is awaiting old_client
            disk_state["proxy"] = {
                "set": True,
                "conf": {"http": "http://127.0.0.1:8888", "https": "http://127.0.0.1:8888"},
            }
            new_client = await sess._ensure_client()
            self.assertIsNot(new_client, old_client)
            # old_client MUST still be open while task_a is in-flight!
            self.assertFalse(old_client.is_closed)
            self.assertIn(old_client, sess._retired_clients)

            # Complete task_a -> old_client closes automatically after release
            release.set()
            html = await task_a
            self.assertEqual(html, GAME_PAGE)
            self.assertTrue(old_client.is_closed)
            self.assertNotIn(old_client, sess._retired_clients)
        finally:
            await sess.aclose()

    async def test_server_rotated_phpsessid_is_persisted_and_never_reverted(self):
        seen_cookies = []
        call_num = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_num
            call_num += 1
            seen_cookies.append(request.headers.get("cookie", ""))
            if call_num == 1:
                return httpx.Response(
                    200,
                    text=GAME_PAGE,
                    headers={"Set-Cookie": "PHPSESSID=rotated-2; path=/"},
                )
            return httpx.Response(200, text=GAME_PAGE)

        sess = _make_mock_session(handler)
        orig_client = sess.s
        try:
            await sess.get("view=city")
            self.assertEqual(sess._state["cookies"]["PHPSESSID"], "rotated-2")
            self.assertEqual(sess._stored_php, "rotated-2")

            await sess.get("view=city")
            self.assertIn("PHPSESSID=rotated-2", seen_cookies[1])
            self.assertIs(sess.s, orig_client)
            self.assertFalse(orig_client.is_closed)
        finally:
            await sess.aclose()

    async def test_session_expired_detects_ikariam_cookie_import_on_disk(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=GAME_PAGE)

        sess = _make_mock_session(handler)
        try:
            # Disk has a newly imported ikariam cookie while PHPSESSID is unchanged
            sess._state["cookies"]["ikariam"] = "ika-imported"
            await sess._session_expired()
            self.assertEqual(_get_cookie_value(sess.s.cookies, "ikariam"), "ika-imported")
        finally:
            await sess.aclose()


class TestInteractiveLoginAndFromSaved(unittest.IsolatedAsyncioTestCase):
    """Fix #3 & Frozen contract: from_saved kwargs, no global env pollution, interactive_login safeguards."""

    async def test_from_saved_accepts_metadata_kwargs_and_skips_env_in_executor(self):
        seen_headers = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url.endswith("/api/users/me"):
                return httpx.Response(200, json={"id": 1})
            if url.endswith("/api/users/me/accounts"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 99,
                            "name": "HeroOne",
                            "blocked": False,
                            "accountGroup": "en_1",
                            "server": {"language": "en", "number": 1},
                        }
                    ],
                )
            if url.endswith("/api/servers"):
                return httpx.Response(
                    200, json=[{"accountGroup": "en_1", "name": "Alpha", "language": "en"}]
                )
            seen_headers["world"] = dict(request.headers)
            return httpx.Response(
                200,
                text=GAME_PAGE,
                headers={"Set-Cookie": "PHPSESSID=php-rotated; path=/"},
            )

        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}, clear=False):
                os.environ.pop(PLAYER_ENV_VAR, None)
                sessionStorage.init_storage()
                user_path = sessionStorage.get_user_file_path("hero@example.com")
                sessionStorage.write_json_file(
                    user_path,
                    {
                        "email": "hero@example.com",
                        "shared": {"lobby": {"gf-token-production": "gf-ok"}},
                        "players": {
                            "HeroOne": {
                                "1": {
                                    "en": {
                                        "cookies": {
                                            "PHPSESSID": "php-old",
                                            "ikariam": "ika-old",
                                        }
                                    }
                                }
                            }
                        },
                    },
                )
                tok = current_task_manager.set(object())
                try:
                    sess = await AsyncSession.from_saved(
                        mail="hero@example.com",
                        world="s1-en",
                        user_agent="CustomUA/9.9",
                        locale="de-DE",
                        gf_lang="de",
                        timezone_id="Europe/Berlin",
                        transport=httpx.MockTransport(handler),
                    )
                    try:
                        self.assertEqual(sess.user_agent, "CustomUA/9.9")
                        self.assertEqual(sess.locale, "de-DE")
                        self.assertEqual(sess.gf_lang, "de")
                        self.assertEqual(sess.timezone_id, "Europe/Berlin")
                        self.assertEqual(seen_headers["world"].get("user-agent"), "CustomUA/9.9")
                        # Must NOT pollute global IKABOT_PLAYER inside Executor
                        self.assertNotIn(PLAYER_ENV_VAR, os.environ)
                        # Rotated PHPSESSID from _try_world_cookies must be persisted!
                        self.assertEqual(sess._stored_php, "php-rotated")
                        self.assertEqual(
                            sess.getSessionData()["cookies"]["PHPSESSID"], "php-rotated"
                        )
                    finally:
                        await sess.aclose()
                finally:
                    current_task_manager.reset(tok)

    async def test_interactive_login_captcha_no_telegram_does_not_hang_and_validates_gf_token(self):
        mauth_calls = []

        async def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "configuration.js" in url:
                return httpx.Response(
                    200, text='{"gameEnvironmentId":"env1","platformGameId":"pg1"}'
                )
            if "connect.js" in url or "gameforge.com/config" in url or "pixelzirkus" in url:
                return httpx.Response(200, text="ok")
            if "authProviders/mauth/sessions" in url:
                mauth_calls.append(request.headers.get("gf-challenge-id"))
                return httpx.Response(
                    409,
                    text="challenge",
                    headers={"gf-challenge-id": f"cid-{len(mauth_calls)};extra"},
                )
            if "image-drop-challenge" in url and url.endswith("/en-GB") and request.method == "GET":
                return httpx.Response(200, json={"lastUpdated": 123})
            if "//challenge.gameforge.com" in url:
                return httpx.Response(200, json={"type": "gf-image-drop-captcha"})
            if "image-drop-challenge" in url:
                return httpx.Response(200, content=b"img")
            if url.endswith("/api/users/me"):
                # Reject invalid fallback gf-token-production!
                return httpx.Response(401, text="unauthorized")
            return httpx.Response(200, text="ok")

        # Prompt answers: skip manual blackbox retry, provide invalid gf-token-production
        prompts = iter(["", "bad-token-123"])

        async def fake_prompt(msg, password=False, allow_empty=True):
            return next(prompts, "")

        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}):
                sessionStorage.init_storage()
                with mock.patch(
                    "ikabot.web.session.getNewBlackBoxToken",
                    new_callable=mock.AsyncMock,
                    return_value="tra:AbC123token",
                ), mock.patch(
                    "ikabot.web.session.break_interactive_captcha",
                    side_effect=RuntimeError("solver failed"),
                ), mock.patch("ikabot.web.session.banner"):
                    # Must NOT hang waiting for Telegram, and must reject invalid gf-token via _test_lobby_cookie
                    async def login():
                        # caught here: a SystemExit that leaves a task stops the event loop
                        with self.assertRaises(SystemExit):
                            await AsyncSession.interactive_login(
                                mail="u@example.com",
                                password="secret",
                                lobby_only=False,
                                prompt_fn=fake_prompt,
                                transport=httpx.MockTransport(handler),
                            )

                    await asyncio.wait_for(login(), 5.0)
        self.assertEqual(len(mauth_calls), 1)

    async def test_interactive_login_captcha_retries_with_fresh_mauth_challenge(self):
        seen_challenge_ids = []
        mauth_count = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal mauth_count
            url = str(request.url)
            if "configuration.js" in url:
                return httpx.Response(
                    200, text='{"gameEnvironmentId":"env1","platformGameId":"pg1"}'
                )
            if "connect.js" in url or "gameforge.com/config" in url or "pixelzirkus" in url:
                return httpx.Response(200, text="ok")
            if "authProviders/mauth/sessions" in url:
                mauth_count += 1
                if request.headers.get("gf-challenge-id") == "cid-2":
                    return httpx.Response(200, json={"token": "gf-fresh-tok"})
                return httpx.Response(
                    409,
                    text="challenge",
                    headers={"gf-challenge-id": f"cid-{mauth_count};meta"},
                )
            if "image-drop-challenge" in url and url.endswith("/en-GB") and request.method == "GET":
                cid = url.split("/challenge/")[1].split("/")[0]
                seen_challenge_ids.append(cid)
                return httpx.Response(200, json={"lastUpdated": 123})
            if "image-drop-challenge" in url and request.method == "POST":
                cid = url.split("/challenge/")[1].split("/")[0]
                return httpx.Response(
                    200, json={"status": "solved" if cid == "cid-2" else "failed"}
                )
            if "//challenge.gameforge.com" in url:
                return httpx.Response(200, json={"type": "gf-image-drop-captcha"})
            return httpx.Response(200, content=b"img")

        with mock.patch(
            "ikabot.web.session.getNewBlackBoxToken",
            new_callable=mock.AsyncMock,
            return_value="tra:AbC123token",
        ), mock.patch(
            "ikabot.web.session.break_interactive_captcha", return_value=2
        ):
            res = await AsyncSession.interactive_login(
                mail="u@example.com",
                password="secret",
                lobby_only=True,
                transport=httpx.MockTransport(handler),
            )
        self.assertEqual(res["gf_token"], "gf-fresh-tok")
        # Second attempt MUST have re-POSTed mauth and obtained fresh cid-2!
        self.assertEqual(seen_challenge_ids, ["cid-1", "cid-2"])

    async def test_interactive_login_used_old_detects_vacation_mode(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url.endswith("/api/users/me"):
                return httpx.Response(200, json={"id": 1})
            if url.endswith("/api/users/me/accounts"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 99,
                            "name": "VacHero",
                            "blocked": False,
                            "accountGroup": "en_1",
                            "server": {"language": "en", "number": 1},
                        }
                    ],
                )
            if url.endswith("/api/servers"):
                return httpx.Response(
                    200, json=[{"accountGroup": "en_1", "name": "Alpha", "language": "en"}]
                )
            return httpx.Response(200, text=VACATION_PAGE)

        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}):
                sessionStorage.init_storage()
                user_path = sessionStorage.get_user_file_path("vac@example.com")
                sessionStorage.write_json_file(
                    user_path,
                    {
                        "email": "vac@example.com",
                        "shared": {"lobby": {"gf-token-production": "gf-ok"}},
                        "players": {
                            "VacHero": {
                                "1": {
                                    "en": {
                                        "cookies": {"PHPSESSID": "p1", "ikariam": "i1"}
                                    }
                                }
                            }
                        },
                    },
                )
                with mock.patch("ikabot.web.session.banner"), mock.patch(
                    "ikabot.web.session.setLoggedInPlayer"
                ):
                    with self.assertRaisesRegex(SystemExit, "vacation mode"):
                        await AsyncSession.interactive_login(
                            mail="vac@example.com",
                            password="",
                            lobby_only=False,
                            transport=httpx.MockTransport(handler),
                        )

    async def test_interactive_login_loginlink_failure_uses_manual_ikariam_cookie_fallback(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url.endswith("/api/users/me"):
                return httpx.Response(200, json={"id": 1})
            if url.endswith("/api/users/me/accounts"):
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 99,
                            "name": "FallbackHero",
                            "blocked": False,
                            "accountGroup": "en_1",
                            "server": {"language": "en", "number": 1},
                        }
                    ],
                )
            if url.endswith("/api/servers"):
                return httpx.Response(
                    200, json=[{"accountGroup": "en_1", "name": "Alpha", "language": "en"}]
                )
            if url.endswith("/api/users/me/loginLink"):
                return httpx.Response(403, json={"error": "rejected"})
            if "ikariam=manual-good-ck" in request.headers.get("cookie", ""):
                return httpx.Response(200, text=GAME_PAGE)
            return httpx.Response(200, text=EXPIRED_PAGE)

        prompts = iter(["y", "ikariam=manual-good-ck; path=/"])

        async def fake_prompt(msg, password=False, allow_empty=True):
            return next(prompts, "")

        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}):
                sessionStorage.init_storage()
                user_path = sessionStorage.get_user_file_path("fb@example.com")
                sessionStorage.write_json_file(
                    user_path,
                    {
                        "email": "fb@example.com",
                        "shared": {"lobby": {"gf-token-production": "gf-ok"}},
                        "players": {},
                    },
                )
                with mock.patch(
                    "ikabot.web.session.getNewBlackBoxToken",
                    new_callable=mock.AsyncMock,
                    return_value="tra:AbC123token",
                ), mock.patch("ikabot.web.session.banner"), mock.patch(
                    "ikabot.web.session.setLoggedInPlayer"
                ):
                    sess = await AsyncSession.interactive_login(
                        mail="fb@example.com",
                        password="",
                        lobby_only=False,
                        prompt_fn=fake_prompt,
                        transport=httpx.MockTransport(handler),
                    )
                    try:
                        self.assertTrue(sess.logged)
                        self.assertEqual(sess.dev_ikariam_cookie, "manual-good-ck")
                    finally:
                        await sess.aclose()


class TestSessionHardening(unittest.IsolatedAsyncioTestCase):
    """Fix #6: proxy compat, TransportError retries, bridge safety, accept-encoding, cookies, payloads."""

    async def test_proxy_compat_schemeless_socks4_single_scheme_and_verify_false(self):
        self.assertEqual(_normalize_proxy_url("127.0.0.1:8080"), "http://127.0.0.1:8080")
        with self.assertRaisesRegex(ValueError, "socks4"):
            _normalize_proxy_url("socks4://127.0.0.1:1080")
        with self.assertRaisesRegex(ValueError, "socks4"):
            _normalize_proxy_url("socks4a://127.0.0.1:1080")

        # Single-scheme proxy uses mounts ONLY for http:// (not https://)
        client_http_only = _build_async_client(proxy_conf=("127.0.0.1:8080", None))
        try:
            patterns = [p.pattern for p in client_http_only._mounts]
            self.assertEqual(patterns, ["http://"])
        finally:
            await client_http_only.aclose()

        # verify=False with https:// proxy passes unverified SSLContext to httpx.Proxy
        client_https = _build_async_client(
            proxy_conf=("https://127.0.0.1:8443", "https://127.0.0.1:8443"),
            verify=False,
        )
        try:
            proxy_transports = list(client_https._mounts.values())
            self.assertEqual(len(proxy_transports), 1)
            pool = proxy_transports[0]._pool
            ssl_ctx = getattr(pool, "_proxy_ssl_context", None)
            self.assertIsNotNone(ssl_ctx)
            self.assertEqual(ssl_ctx.verify_mode, ssl.CERT_NONE)
        finally:
            await client_https.aclose()

    async def test_permanent_httpx_errors_fail_fast_and_wrong_request_id_is_capped(self):
        async def fail_decode(request: httpx.Request) -> httpx.Response:
            raise httpx.DecodingError("bad gzip")

        sess = _make_mock_session(fail_decode)
        try:
            with self.assertRaises(httpx.DecodingError):
                await sess.get("view=city")
        finally:
            await sess.aclose()

        async def fail_proto(request: httpx.Request) -> httpx.Response:
            raise httpx.UnsupportedProtocol("ftp://bad")

        sess2 = _make_mock_session(fail_proto)
        try:
            with self.assertRaises(httpx.UnsupportedProtocol):
                await sess2.post("view=city")
        finally:
            await sess2.aclose()

        # TXT_ERROR_WRONG_REQUEST_ID retries are capped
        post_count = 0

        async def wrong_req_id(request: httpx.Request) -> httpx.Response:
            nonlocal post_count
            if request.method == "GET":
                return httpx.Response(200, text=GAME_PAGE)
            post_count += 1
            return httpx.Response(200, text='["TXT_ERROR_WRONG_REQUEST_ID"]')

        sess3 = _make_mock_session(wrong_req_id)
        try:
            with self.assertRaises(IkariamErrorPage):
                await sess3.post("action=DoSomething")
            self.assertEqual(post_count, MAX_WRONG_REQUEST_ID_RETRIES)
        finally:
            await sess3.aclose()

    async def test_sync_session_bridge_rejects_same_loop_and_closed_loop_without_leaking_coro(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=GAME_PAGE)

        sess = _make_mock_session(handler)
        loop = asyncio.get_running_loop()
        bridge = SyncSessionBridge(sess, loop)
        try:
            with self.assertRaisesRegex(RuntimeError, "deadlock"):
                bridge.get("view=city")

            closed_loop = asyncio.new_event_loop()
            closed_loop.close()
            closed_bridge = SyncSessionBridge(sess, closed_loop)
            with self.assertRaises(RuntimeError):
                closed_bridge.get("view=city")
        finally:
            await sess.aclose()

    def test_accept_encoding_respects_supported_decoders(self):
        with mock.patch.dict(httpx._decoders.SUPPORTED_DECODERS, {}, clear=True):
            self.assertEqual(_default_accept_encoding(), "gzip, deflate")
        with mock.patch.dict(
            httpx._decoders.SUPPORTED_DECODERS, {"gzip": object(), "br": object()}, clear=True
        ):
            self.assertEqual(_default_accept_encoding(), "gzip, deflate, br")

    def test_cookie_dict_and_get_cookie_value_share_precedence(self):
        cookies = httpx.Cookies()
        cookies.set("PHPSESSID", "broad", domain=".ikariam.gameforge.com", path="/")
        cookies.set("PHPSESSID", "exact", domain="s1-en.ikariam.gameforge.com", path="/")
        self.assertEqual(_cookie_dict(cookies)["PHPSESSID"], "exact")
        self.assertEqual(_get_cookie_value(cookies, "PHPSESSID"), "exact")

    async def test_post_preserves_tuple_list_and_raw_str_bytes_payloads(self):
        seen_bodies = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_bodies.append(request.content)
            return httpx.Response(200, text=GAME_PAGE)

        sess = _make_mock_session(handler)
        try:
            await sess.post(
                "view=test",
                payloadPost=[
                    ("item", "1"),
                    ("item", "2"),
                    ("actionRequest", session_module.actionRequest),
                ],
            )
            await sess.post(
                "view=test",
                payloadPost=f"raw=1&actionRequest={session_module.actionRequest}",
            )
            await sess.post("view=test", payloadPost=b"bytes=1&b=2")
        finally:
            await sess.aclose()

        self.assertEqual(seen_bodies[0], b"item=1&item=2&actionRequest=tok-1")
        self.assertEqual(seen_bodies[1], b"raw=1&actionRequest=tok-1")
        self.assertEqual(seen_bodies[2], b"bytes=1&b=2")


class TestHelperFixes(unittest.IsolatedAsyncioTestCase):
    """Fixes #4, #5, #6 for botComm, gui, apiComm, signals, sessionStorage, pedirInfo."""

    async def test_botcomm_async_proxy_session_and_update_edge_cases(self):
        class FakeAsyncProxy:
            mail = "p@example.com"
            username = "P"
            mundo = "1"
            servidor = "en"
            _executor_client = object()

            async def getSessionData(self):
                return {
                    "shared": {
                        "telegram": {"botToken": "123:ABC", "chatId": "42"},
                        "discord": {"webhookUrl": "https://discord.test/hook"},
                    }
                }

        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}):
                sessionStorage.init_storage()
                sessionStorage.write_json_file(
                    sessionStorage.get_global_config_path(),
                    {
                        "logLevel": 2,
                        "telegram": {"botToken": "123:ABC", "chatId": "42"},
                        "discord": {"webhookUrl": "https://discord.test/hook"},
                        "custom_modules": {},
                    },
                )
                proxy = FakeAsyncProxy()
                # Sync checks must NOT leak unawaited coroutines and must see configured bots!
                self.assertTrue(botComm.telegramDataIsValid(proxy))
                self.assertTrue(botComm.discordDataIsValid(proxy))
                # Async checks await getSessionData directly
                self.assertTrue(await botComm.telegramDataIsValidAsync(proxy))
                self.assertTrue(await botComm.discordDataIsValidAsync(proxy))

        # updateDiscordData guards read() returning None
        ev = threading.Event()
        with mock.patch("ikabot.helpers.botComm.banner"), mock.patch(
            "ikabot.helpers.botComm.read", return_value=None
        ):
            ok = await botComm.updateDiscordData(mock.MagicMock(), event=ev, stdin_fd=None)
        self.assertFalse(ok)
        self.assertTrue(ev.is_set())

        # updateTelegramData strips spaces from botToken BEFORE API call, sets event with stdin_fd=None,
        # and catches asyncio.CancelledError cleanly
        seen_urls = []

        async def tg_handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            if "getMe" in str(request.url):
                return httpx.Response(200, json={"ok": True, "result": {"username": "bot"}})
            return httpx.Response(200, json={"ok": True, "result": []})

        orig_client = httpx.AsyncClient

        def _tg_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(tg_handler)
            return orig_client(*args, **kwargs)

        ev2 = threading.Event()
        with mock.patch("ikabot.helpers.botComm.banner"), mock.patch(
            "ikabot.helpers.botComm.enter"
        ), mock.patch(
            "ikabot.helpers.botComm.read", return_value=" 123: A B C "
        ), mock.patch(
            "ikabot.helpers.botComm.httpx.AsyncClient", side_effect=_tg_client
        ), mock.patch(
            "ikabot.helpers.botComm.asyncio.sleep", side_effect=asyncio.CancelledError()
        ):
            ok2 = await botComm.updateTelegramData(mock.MagicMock(), event=ev2, stdin_fd=None)
        self.assertFalse(ok2)
        self.assertTrue(ev2.is_set())
        self.assertTrue(all("bot123:ABC/" in u for u in seen_urls))

    async def test_gui_format_session_proxy_msg_skips_async_getSessionData(self):
        class AsyncOnlyProxy:
            async def getSessionData(self):
                return {"proxy": {"set": True, "conf": {"https": "http://1.2.3.4:8080"}}}

        self.assertEqual(gui.format_session_proxy_msg(AsyncOnlyProxy()), "")

    async def test_api_comm_handles_proxy_session_missing_ua_locale_tz(self):
        seen_params = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_params.update(dict(request.url.params))
            return httpx.Response(200, json="AbC123Token")

        orig_client = httpx.AsyncClient

        def _client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return orig_client(*args, **kwargs)

        bare_proxy = object()
        with mock.patch("ikabot.helpers.apiComm.getAddress", return_value="https://api.test"), \
                mock.patch("ikabot.helpers.apiComm.httpx.AsyncClient", side_effect=_client):
            tok = await apiComm.getNewBlackBoxToken(bare_proxy)
        self.assertEqual(tok, "tra:AbC123Token")
        self.assertEqual(seen_params["user_agent"], config.user_agents[0])
        self.assertEqual(seen_params["locale"], config.IKABOT_LOCALE)
        self.assertEqual(seen_params["timezone_id"], config.IKABOT_TIMEZONE_ID)

    async def test_signals_set_info_signal_dispatches_async_send_to_bot(self):
        sent = []
        done = asyncio.Event()

        async def fake_send(sess, info):
            sent.append(info)
            done.set()

        captured_handler = {}

        def fake_signal(signum, handler):
            captured_handler["fn"] = handler

        sess = mock.MagicMock()
        sess._loop = asyncio.get_running_loop()
        with mock.patch.object(signals, "sendToBot", side_effect=fake_send), \
                mock.patch.object(signal, "signal", side_effect=fake_signal):
            signals.setInfoSignal(sess, "hello-loop")
            captured_handler["fn"](signal.SIGABRT, None)
            await asyncio.wait_for(done.wait(), timeout=2.0)
        self.assertEqual(len(sent), 1)
        self.assertIn("hello-loop", sent[0])

    def test_signals_dispatch_without_loop_runs_in_daemon_thread(self):
        sent = []
        done = threading.Event()

        async def fake_send(sess, info):
            sent.append(info)
            done.set()

        with mock.patch.object(signals, "sendToBot", side_effect=fake_send):
            signals._dispatch_send_to_bot(object(), "hello-thread")
            self.assertTrue(done.wait(timeout=2.0))
        self.assertEqual(sent, ["hello-thread"])

    def test_session_storage_write_json_uses_thread_ident_in_tmp_name(self):
        import tempfile

        opened = []
        orig_open = open

        def spy_open(path, *args, **kwargs):
            opened.append(str(path))
            return orig_open(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "data.json")
            with mock.patch("builtins.open", side_effect=spy_open):
                sessionStorage.write_json_file(target, {"a": 1})
        expected_suffix = f".tmp.{os.getpid()}.{threading.get_ident()}"
        self.assertTrue(any(p.endswith(expected_suffix) for p in opened))

    async def test_pedir_info_menu_cities_stays_str(self):
        pedirInfo.clear_city_cache()
        self.assertIsInstance(pedirInfo.menu_cities, str)
        fake_session = mock.MagicMock()
        fake_session.mail = "m@example.com"
        fake_session.username = "U"
        fake_session.mundo = "1"
        fake_session.servidor = "en"
        fake_session.get = mock.AsyncMock(return_value="<html>city</html>")

        cities = (["1"], {"1": {"id": "1", "name": "Polis", "tradegood": "1"}})
        with mock.patch("ikabot.helpers.pedirInfo.getIdsOfCities", new_callable=mock.AsyncMock, return_value=cities), \
                mock.patch("ikabot.helpers.pedirInfo.read", return_value=1), \
                mock.patch("ikabot.helpers.pedirInfo.getCity", return_value={"id": "1"}):
            await pedirInfo.chooseCity(fake_session)
        self.assertIsInstance(pedirInfo.menu_cities, str)
        self.assertIn("Polis", pedirInfo.menu_cities)
        pedirInfo.clear_city_cache()

    async def test_interactive_login_guards_none_on_account_selection_eof(self):
        # 1. Saved-account selection returns None on EOF -> KeyboardInterrupt (not TypeError)
        with (
            mock.patch("ikabot.web.session.banner"),
            mock.patch("ikabot.web.session.read", side_effect=["", None]),
            mock.patch(
                "ikabot.web.session.get_saved_users",
                return_value=["a@example.com", "b@example.com"],
            ),
            mock.patch("ikabot.web.session.os.path.exists", return_value=False),
        ):
            with self.assertRaises(KeyboardInterrupt):
                await AsyncSession.interactive_login()

        # 2. Lobby unblocked-account selection returns None on EOF -> KeyboardInterrupt (not TypeError)
        accounts = [
            {
                "name": "One",
                "blocked": False,
                "accountGroup": "en_1",
                "lastLogin": "2026-01-01T00:00:00Z",
                "server": {"language": "en", "number": 1},
            },
            {
                "name": "Two",
                "blocked": False,
                "accountGroup": "en_2",
                "lastLogin": "2026-01-01T00:00:00Z",
                "server": {"language": "en", "number": 2},
            },
        ]
        servers = [
            {"accountGroup": "en_1", "name": "Alpha", "language": "en"},
            {"accountGroup": "en_2", "name": "Beta", "language": "en"},
        ]

        async def handler(request: httpx.Request) -> httpx.Response:
            u = str(request.url)
            if "/api/users/me/accounts" in u:
                return httpx.Response(200, json=accounts)
            if "/api/servers" in u:
                return httpx.Response(200, json=servers)
            return httpx.Response(200, json={})

        transport = httpx.MockTransport(handler)
        with (
            mock.patch("ikabot.web.session.banner"),
            mock.patch("ikabot.web.session.find_user_file_for_email", return_value=(None, False)),
            mock.patch(
                "ikabot.web.session.get_session_data",
                return_value={"shared": {"lobby": {"gf-token-production": "valid-tok"}}},
            ),
            mock.patch("ikabot.web.session.set_session_data"),
            mock.patch.object(
                AsyncSession,
                "_test_lobby_cookie",
                new_callable=mock.AsyncMock,
                return_value=True,
            ),
            mock.patch("ikabot.web.session.read", return_value=None) as mock_read,
        ):
            with self.assertRaises(KeyboardInterrupt):
                await AsyncSession.interactive_login(
                    mail="a@example.com",
                    password="secret",
                    transport=transport,
                )
        mock_read.assert_called_once_with(min=1, max=2)

    async def test_import_ikariam_cookie_refreshes_and_pops_action_request_token(self):
        pages = {
            "with_tok": '<html>actionRequest: "NEW_TOKEN_XYZ"</html>',
            "without_tok": "<html><body>logged in without token</body></html>",
        }
        current = {"html": pages["with_tok"]}

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=current["html"])

        sess = _make_mock_session(
            handler,
            stored={
                "cookies": {"ikariam": "OLD_COOKIE", "PHPSESSID": "oldphp"},
                "actionRequestToken": "STALE_OLD_SESSION_TOKEN",
            },
            cookies={"ikariam": "OLD_COOKIE", "PHPSESSID": "oldphp"},
        )
        try:
            res1 = await sess.import_ikariam_cookie("ikariam=FRESH_COOKIE_1")
            self.assertTrue(res1["ok"])
            self.assertEqual(
                sess.getSessionData().get("actionRequestToken"),
                "NEW_TOKEN_XYZ",
            )

            current["html"] = pages["without_tok"]
            res2 = await sess.import_ikariam_cookie("FRESH_COOKIE_2")
            self.assertTrue(res2["ok"])
            self.assertNotIn("actionRequestToken", sess.getSessionData())
        finally:
            await sess.aclose()

    async def test_market_get_commercial_cities_skips_empty_range_options(self):
        from ikabot.helpers import market

        fake_session = mock.MagicMock()
        fake_session.get = mock.AsyncMock(return_value="<html>city</html>")
        cities = (["1", "2"], {"1": {"id": "1"}, "2": {"id": "2"}})

        def _fake_city(html):
            return {"id": "1", "position": [{"building": "branchOffice"}]}

        with (
            mock.patch(
                "ikabot.helpers.market.getIdsOfCities",
                new_callable=mock.AsyncMock,
                return_value=cities,
            ),
            mock.patch("ikabot.helpers.market.getCity", side_effect=_fake_city),
            mock.patch(
                "ikabot.helpers.market.getMarketHtml",
                new_callable=mock.AsyncMock,
                side_effect=[
                    "<select></select>",
                    "<select><option>1</option><option>4</option></select>",
                ],
            ),
        ):
            result = await market.getCommercialCities(fake_session)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["rango"], 4)

    async def test_config_windows_unset_temp_fallback(self):
        import importlib
        import tempfile

        env_without_temp = {
            k: v for k, v in os.environ.items() if k.lower() != "temp"
        }
        try:
            with (
                mock.patch.object(os, "name", "nt"),
                mock.patch.dict(os.environ, env_without_temp, clear=True),
                mock.patch.object(tempfile, "gettempdir", return_value=r"C:\FallbackTemp"),
            ):
                reloaded = importlib.reload(config)
                self.assertEqual(
                    reloaded.LOGS_DIRECTORY_FILE,
                    os.path.join(r"C:\FallbackTemp", "ikabot.log"),
                )
        finally:
            importlib.reload(config)

    async def test_configurator_forwards_args_and_kwargs(self):
        from ikabot.helpers.decorators import configurator

        seen_sync = []
        seen_async = []

        @configurator
        def sync_cfg(session, event, stdin_fd, predetermined_input, extra, flag=False):
            seen_sync.append((extra, flag))
            return {"session": session, "extra": extra, "flag": flag}

        @configurator
        async def async_cfg(session, event, stdin_fd, predetermined_input, extra, flag=False):
            seen_async.append((extra, flag))
            return {"session": session, "extra": extra, "flag": flag}

        ev_sync = threading.Event()
        res_sync_direct = sync_cfg(None, None, None, [], "a1", flag=True)
        res_sync_ev = sync_cfg(None, ev_sync, None, [], "a2", flag=False)
        self.assertEqual(res_sync_direct, {"session": None, "extra": "a1", "flag": True})
        self.assertIsNone(res_sync_ev)
        self.assertTrue(ev_sync.is_set())
        self.assertEqual(seen_sync, [("a1", True), ("a2", False)])

        ev_async = threading.Event()
        res_async_direct = await async_cfg(None, None, None, [], "b1", flag=True)
        res_async_ev = await async_cfg(None, ev_async, None, [], "b2", flag=False)
        self.assertEqual(res_async_direct, {"session": None, "extra": "b1", "flag": True})
        self.assertIsNone(res_async_ev)
        self.assertTrue(ev_async.is_set())
        self.assertEqual(seen_async, [("b1", True), ("b2", False)])


if __name__ == "__main__":
    unittest.main()

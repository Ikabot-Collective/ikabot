import importlib.util
import inspect
import socket
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.webServer import do_webServer, prepare_webServer, resolve_task_port, webServer

needs_flask = unittest.skipIf(importlib.util.find_spec("flask") is None, "flask not installed")


class TestResolveTaskPort(unittest.TestCase):
    def setUp(self):
        self.session = MagicMock()

    @patch("ikabot.config.IKABOT_WEB_PORT", "")
    @patch("ikabot.function.webServer.derived_port", return_value="43123")
    def test_no_port_uses_the_derived_port(self, _mock_derived):
        self.assertEqual(resolve_task_port(self.session, None), "43123")

    @patch("ikabot.config.IKABOT_WEB_PORT", "1995")
    @patch("ikabot.function.webServer.get_env_port", return_value="1995")
    def test_no_port_uses_ikabot_web_port(self, _mock_env):
        self.assertEqual(resolve_task_port(self.session, None), "1995")

    @patch("ikabot.config.IKABOT_WEB_PORT", "1995")
    @patch("ikabot.function.webServer.derived_port", return_value="43123")
    @patch("ikabot.function.webServer.get_env_port", return_value=None)
    def test_a_busy_ikabot_web_port_falls_back_to_the_derived_port(self, _mock_env, _mock_derived):
        self.assertEqual(resolve_task_port(self.session, None), "43123")

    @patch("ikabot.config.IKABOT_WEB_PORT", "ask")
    @patch("ikabot.function.webServer.derived_port", return_value="43123")
    def test_ask_cannot_prompt_in_a_task(self, _mock_derived):
        self.assertEqual(resolve_task_port(self.session, ""), "43123")

    def test_a_given_port_is_normalized(self):
        self.assertEqual(resolve_task_port(self.session, 8080), "8080")
        self.assertEqual(resolve_task_port(self.session, " 08080 "), "8080")

    def test_an_invalid_port_is_rejected(self):
        for port in ("abc", 0, "70000", -5):
            self.assertIsNone(resolve_task_port(self.session, port))


@needs_flask
class TestPrepareWebServer(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()

    def test_async_signatures(self):
        self.assertTrue(inspect.iscoroutinefunction(prepare_webServer))
        self.assertTrue(inspect.iscoroutinefunction(do_webServer))
        self.assertTrue(inspect.iscoroutinefunction(do_webServer.__wrapped__))
        self.assertTrue(inspect.iscoroutinefunction(webServer))

    @patch("ikabot.function.webServer.get_local_network_ip", return_value="10.0.0.5")
    @patch("ikabot.function.webServer.is_port_in_use", return_value=False)
    @patch("ikabot.function.webServer.derived_port", return_value="43123")
    @patch("ikabot.config.IKABOT_WEB_PORT", "")
    async def test_fills_in_the_port_and_the_ip(self, _mock_derived, _mock_in_use, _mock_ip):
        self.assertEqual(
            await prepare_webServer(self.session),
            {"port": "43123", "local_network_ip": "10.0.0.5"},
        )

    @patch("ikabot.function.webServer.is_port_in_use", return_value=False)
    async def test_keeps_a_given_ip(self, _mock_in_use):
        self.assertEqual(
            await prepare_webServer(self.session, port=8090, local_network_ip="192.168.0.2"),
            {"port": "8090", "local_network_ip": "192.168.0.2"},
        )

    async def test_rejects_an_invalid_port(self):
        with self.assertRaisesRegex(ValueError, "'abc' is not a valid port"):
            await prepare_webServer(self.session, port="abc")

    @patch("ikabot.function.webServer.is_port_in_use", return_value=True)
    async def test_rejects_a_busy_port(self, _mock_in_use):
        with self.assertRaisesRegex(ValueError, "port 8080 is already in use"):
            await prepare_webServer(self.session, port=8080)

    @patch("ikabot.function.webServer.importlib.util.find_spec", return_value=None)
    async def test_rejects_a_missing_flask(self, _mock_spec):
        with self.assertRaisesRegex(ValueError, "flask is not installed"):
            await prepare_webServer(self.session, port=8080)


@needs_flask
@patch("ikabot.function.webServer.sendToBot", new_callable=AsyncMock)
class TestWebServerTask(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # a listening socket stands in for a web server already running on the port
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.session = MagicMock()

    def tearDown(self):
        self.listener.close()

    async def run_task(self, **config):
        with patch("flask.Flask") as mock_flask, self.assertLogs("ikabot.function.webServer", "ERROR") as logs:
            await do_webServer.__wrapped__(self.session, **config)
        mock_flask.assert_not_called()
        return logs.output[0]

    async def test_a_busy_port_is_refused(self, mock_send):
        self.assertIn("already in use", await self.run_task(port=str(self.port)))
        self.assertIn("already in use", mock_send.call_args.args[1])

    async def test_no_utcnow_deprecation_and_offloads_cache_save_to_thread(self, _mock_send):
        import asyncio
        import threading
        import urllib.request
        import warnings
        from ikabot.function import webServer as ws_mod

        # Find a free ephemeral port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        free_port = sock.getsockname()[1]
        sock.close()

        main_tid = threading.get_ident()
        save_tids = []

        def fake_save_cache(cache):
            save_tids.append(threading.get_ident())

        session = MagicMock()
        session.mail = "test@example.com"
        session.username = "Tester"
        session.mundo = "1"
        session.servidor = "en"
        session.get = AsyncMock(return_value="<html>ok</html>")

        with (
            warnings.catch_warnings(record=True) as caught,
            patch.object(ws_mod, "_load_web_cache", return_value={}),
            patch.object(ws_mod, "_save_web_cache", side_effect=fake_save_cache),
        ):
            warnings.simplefilter("always", DeprecationWarning)
            task = asyncio.create_task(
                do_webServer.__wrapped__(session, port=str(free_port), local_network_ip=None)
            )
            try:
                # Wait briefly for Flask server to bind and hit the mayor image route
                url = f"http://127.0.0.1:{free_port}/cdn/all/both/layout/advisors/mayor.png"
                resp_status = None
                for _ in range(40):
                    try:
                        resp_status = await asyncio.to_thread(
                            lambda: urllib.request.urlopen(url, timeout=1.0).status
                        )
                        break
                    except Exception:
                        await asyncio.sleep(0.05)
                self.assertEqual(resp_status, 200)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        utcnow_warnings = [w for w in caught if "utcnow" in str(w.message)]
        self.assertEqual(utcnow_warnings, [])
        self.assertTrue(save_tids, "_save_web_cache should be called on shutdown")
        self.assertTrue(
            any(tid != main_tid for tid in save_tids),
            f"Expected _save_web_cache to run in worker thread, saw tids={save_tids} vs main={main_tid}",
        )

    async def test_the_browser_never_asks_gameforge_for_the_files_of_the_game(self, _mock_send):
        import asyncio
        import urllib.error
        import urllib.request

        import httpx

        from ikabot.function import webServer as ws_mod

        proxy = {"set": True, "conf": {"http": "http://one:1", "https": "http://one:1"}}
        page = (
            '<script id="pixelzirkus" src="https://pixelzirkus.gameforge.com/static/js/pz.js"></script>'
            '<img src="//gf1.geo.gfsrv.net/cdn1/a.png"><img src="https://gf12.geo.gfsrv.net/cdn1/b.png">'
            r'<script>x = "\/\/gf3.geo.gfsrv.net\/cdn1\/c.png"</script>'
        )
        seen = []

        class Transport(httpx.AsyncBaseTransport):
            def __init__(self, proxy=None, **_kwargs):
                self.proxy = proxy and str(proxy.url)

            async def handle_async_request(self, request):
                seen.append((str(request.url), self.proxy, request.headers["Referer"]))
                if "dead" in str(self.proxy):
                    raise httpx.ConnectError("refused")
                return httpx.Response(200, content=b"a{background:url(//gf2.geo.gfsrv.net/cdn1/d.png)}\xff")

        session = MagicMock()
        session.host = "s1-en.ikariam.gameforge.com"
        session.headers = {"User-Agent": "UA", "Accept-Language": "en", "Host": session.host}
        session.getSessionData = lambda: {"proxy": proxy}
        session.get = AsyncMock(return_value=httpx.Response(200, text=page))
        self.listener.close()

        def fetch(path):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/{path}", timeout=5) as r:
                    return r.status, r.read(), r.headers
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, b"", e.headers

        with (
            patch.object(ws_mod, "_load_web_cache", return_value={}),
            patch.object(ws_mod, "_save_web_cache"),
            patch("httpx._client.AsyncHTTPTransport", Transport),
        ):
            task = asyncio.create_task(
                do_webServer.__wrapped__(session, port=self.port, local_network_ip="")
            )
            try:
                for _ in range(100):
                    if session.setStatus.called:
                        break
                    await asyncio.sleep(0.05)
                _, body, headers = await asyncio.to_thread(fetch, "?view=city")
                self.assertNotIn(b"pixelzirkus", body)
                self.assertNotIn(b"gfsrv.net", body)
                for path in (b'"/gfsrv/gf1/cdn1/a.png"', b'"/gfsrv/gf12/cdn1/b.png"', rb'"\/gfsrv\/gf3\/cdn1\/c.png"'):
                    self.assertIn(path, body)
                self.assertEqual(headers["Referrer-Policy"], "same-origin")

                for _ in range(2):  # the second one is in the cache
                    _, body, headers = await asyncio.to_thread(fetch, "gfsrv/gf1/cdn1/s.css")
                    self.assertEqual(body, b"a{background:url(/gfsrv/gf2/cdn1/d.png)}\xff")
                    self.assertEqual(headers["Content-Type"], "text/css")
                referer = "https://s1-en.ikariam.gameforge.com/"
                self.assertEqual(
                    seen, [("https://gf1.geo.gfsrv.net/cdn1/s.css", "http://one:1", referer)]
                )

                # a change of proxy is used at once, and a dead one never means going without it
                proxy["conf"] = {"http": "http://dead:1", "https": "http://dead:1"}
                status, _, _ = await asyncio.to_thread(fetch, "gfsrv/gf1/cdn1/e.png")
                self.assertEqual((status, seen[-1][1]), (502, "http://dead:1"))
                self.assertEqual(len(seen), 2)

                status, _, _ = await asyncio.to_thread(fetch, "gfsrv/evil.com/x.png")
                self.assertEqual((status, len(seen)), (404, 2))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()

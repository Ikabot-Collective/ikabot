"""Each account must use its own proxy: a request that skips it shows the user's address."""

import asyncio
import base64
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from ikabot.executor.sessions import SessionManager
from ikabot.executor.tasks import EventBus, TaskManager
from ikabot.function import constructionList
from ikabot.helpers import sessionStorage
from ikabot.web.session import AsyncSession


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


def _conf(url):
    return {"http": url, "https": url}


def _saved(mail, player, mundo="1"):
    return sessionStorage.get_session_data(
        SimpleNamespace(mail=mail, username=player, mundo=mundo, servidor="en")
    )


def test_a_stale_copy_of_the_session_data_does_not_undo_a_change_of_proxy():
    account = SimpleNamespace(mail="a@b.com", username="Ann", mundo="1", servidor="en")
    sessionStorage.set_session_data(account, {"cookies": {"ikariam": "1"}})
    before = sessionStorage.get_session_data(account)
    sessionStorage.set_account_proxy("a@b.com", "Ann", "1", "en", _conf("http://p:1"))
    with_proxy = sessionStorage.get_session_data(account)

    sessionStorage.set_session_data(account, dict(before, captcha="x"))
    data = sessionStorage.get_session_data(account)
    assert data["proxy"] == {"set": True, "conf": _conf("http://p:1")}
    assert (data["captcha"], data["cookies"]) == ("x", {"ikariam": "1"})

    sessionStorage.set_account_proxy("a@b.com", "Ann", "1", "en", None)
    sessionStorage.set_session_data(account, with_proxy)
    assert sessionStorage.get_session_data(account)["proxy"]["set"] is False


def test_the_proxy_is_saved_only_in_that_account_without_logging_in():
    # the account keys have the email in lower case, the file keeps it as it was typed
    ann = SimpleNamespace(mail="Ann@B.com", username="Ann", mundo="1", servidor="en")
    sessionStorage.set_session_data(ann, {"cookies": {"ikariam": "1"}})
    bus = EventBus()
    manager = SessionManager(TaskManager(bus), bus)

    manager.set_account_proxy(["ann@b.com", "Ann", "1", "en"], _conf("http://p:1"))
    manager.set_account_proxy(["ann@b.com", "New", "2", "en"], _conf("http://p:2"))
    manager.set_account_proxy(["ann@b.com", "Bob", "1", "en"], None)

    assert _saved("Ann@B.com", "Ann")["proxy"]["conf"] == _conf("http://p:1")
    assert _saved("Ann@B.com", "Ann")["cookies"] == {"ikariam": "1"}
    assert _saved("Ann@B.com", "New", "2")["proxy"]["conf"] == _conf("http://p:2")
    (lobby,) = manager.list_saved_accounts()["lobbies"]
    assert {a["username"]: a["proxy"]["set"] for a in lobby["accounts"]} == {"Ann": True, "New": True}


def test_the_accounts_without_a_proxy_use_the_one_of_their_email():
    ann = SimpleNamespace(mail="Ann@B.com", username="Ann", mundo="1", servidor="en")
    sessionStorage.set_session_data(ann, {"cookies": {"ikariam": "1"}})
    sessionStorage.set_lobby_proxy("ann@b.com", _conf("http://lobby:1"))
    sessionStorage.set_lobby_proxy("other@b.com", _conf("http://other:1"))
    assert _saved("Ann@B.com", "Ann")["proxy"]["conf"] == _conf("http://lobby:1")

    # a task saves back everything it read: the proxy must not end up saved in the account
    sessionStorage.set_session_data(ann, sessionStorage.get_session_data(ann))
    sessionStorage.set_lobby_proxy("ann@b.com", _conf("http://lobby:2"))
    assert _saved("Ann@B.com", "Ann")["proxy"]["conf"] == _conf("http://lobby:2")

    sessionStorage.set_account_proxy("ann@b.com", "Ann", "1", "en", _conf("http://own:1"))
    assert _saved("Ann@B.com", "Ann")["proxy"]["conf"] == _conf("http://own:1")

    sessionStorage.set_account_proxy("ann@b.com", "Ann", "1", "en", None)
    sessionStorage.set_lobby_proxy("ann@b.com", None)
    assert not _saved("Ann@B.com", "Ann")["proxy"]["set"]


LOBBY = "lobby.ikariam.gameforge.com"
WORLD = "s1-en.ikariam.gameforge.com"


@pytest.fixture
def gameforge(monkeypatch):
    """Fake Gameforge servers. Returns the list of (host + path, proxy) of every request."""
    seen = []
    answers = {
        f"{LOBBY}/config/configuration.js": '"gameEnvironmentId":"g","platformGameId":"p"',
        "spark-web.gameforge.com/api/v2/authProviders/mauth/sessions": {"token": "tok"},
        f"{LOBBY}/api/users/me": {"id": 1, "email": "ann@b.com"},
        f"{LOBBY}/api/users/me/accounts": [
            {
                "id": 1,
                "name": "Ann",
                "blocked": False,
                "accountGroup": "a",
                "server": {"number": 1, "language": "en"},
            }
        ],
        f"{LOBBY}/api/servers": [{"accountGroup": "a", "name": "Alpha", "language": "en"}],
        f"{LOBBY}/api/users/me/loginLink": {"url": f"https://{WORLD}/index.php?login=1"},
    }

    class Transport(httpx.AsyncBaseTransport):
        def __init__(self, proxy=None, **_kwargs):
            self.proxy = proxy and str(httpx.Proxy(proxy).url if isinstance(proxy, str) else proxy.url)

        async def handle_async_request(self, request):
            url = request.url.host + request.url.path
            seen.append((url, self.proxy))
            answer = answers.get(url, "ok")
            return httpx.Response(200, text=answer if isinstance(answer, str) else json.dumps(answer))

    monkeypatch.setattr("httpx._client.AsyncHTTPTransport", Transport)
    monkeypatch.setattr("httpx.AsyncHTTPTransport", Transport)
    monkeypatch.setattr("ikabot.web.session.getNewBlackBoxToken", AsyncMock(return_value="tra:Aa1"))
    return seen


def test_no_request_to_gameforge_skips_the_proxy_of_the_email(gameforge, monkeypatch):
    proxy = "http://lobby:1"
    bus = EventBus()
    manager = SessionManager(TaskManager(bus), bus)

    async def run():
        # what was typed before logging in, with an email that is not saved yet
        login = await AsyncSession.interactive_login(
            mail="ann@b.com", password="x", lobby_only=True, proxy=_conf(proxy)
        )
        await manager.login_with_token(login["gf_token"], email="ann@b.com", proxy=_conf(proxy))
        # from here on, the saved one
        await AsyncSession.interactive_login(mail="ann@b.com", password="x", lobby_only=True)
        await manager.login_with_token("tok2", email="ann@b.com")
        await manager.list_lobby_accounts("ann@b.com")
        session = await AsyncSession.from_saved(mail="ann@b.com", world="s1-en", player="Ann")
        await session.get("view=city")
        monkeypatch.setattr(constructionList, "_hash_cache", {})
        with pytest.raises(ValueError):  # the image is a fake one
            await constructionList.checkhash("https://gf1.geo.gfsrv.net/cdn/a.png", session)
        await session.aclose()

    asyncio.run(run())
    hosts = {url.split("/")[0] for url, _ in gameforge}
    assert {LOBBY, WORLD, "gameforge.com", "spark-web.gameforge.com", "gf1.geo.gfsrv.net"} <= hosts
    assert f"{LOBBY}/api/users/me/loginLink" in {url for url, _ in gameforge}
    assert {used for _, used in gameforge} == {proxy}


def test_the_lobby_uses_the_proxy_of_the_account_if_the_email_has_none(gameforge):
    sessionStorage.set_session_data(
        SimpleNamespace(mail="ann@b.com"), {"lobby": {"gf-token-production": "tok"}}, shared=True
    )
    sessionStorage.set_account_proxy("ann@b.com", "Ann", "1", "en", _conf("http://own:1"))
    sessionStorage.set_account_proxy("ann@b.com", "Bob", "1", "en", _conf("http://bob:1"))

    async def run():
        session = await AsyncSession.from_saved(mail="ann@b.com", world="s1-en", player="Ann")
        await session.aclose()

    asyncio.run(run())
    assert f"{LOBBY}/api/users/me/loginLink" in {url for url, _ in gameforge}
    assert {used for _, used in gameforge} == {"http://own:1"}


def test_concurrent_requests_never_use_the_proxy_of_another_account():
    """Local game + local proxy, with the proxies changing while the accounts send requests."""
    seen = []  # (account that sent the request, user of the proxy it came through)

    async def serve(reader, writer):
        # the proxy and the game are the same server: a proxied request has the full address
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                sender = re.search(r"who=(\w+)", head)[1]
                auth = re.search(r"(?i)proxy-authorization: basic (\S+)", head)
                user = base64.b64decode(auth[1]).decode().split(":")[0] if auth else None
                assert (user is not None) == head.startswith("GET http://")
                seen.append((sender, user))
                await asyncio.sleep(0.002)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()

    async def run():
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        def conf(user):
            return _conf(f"http://{user}:x@127.0.0.1:{port}") if user else None

        def session(player):
            sess = AsyncSession()
            sess.mail, sess.username, sess.mundo, sess.servidor = "a@b.com", player, "1", "en"
            sess.host, sess.headers = "127.0.0.1", {}
            sess.urlBase = f"http://127.0.0.1:{port}/index.php?"
            sess.setSessionData({"cookies": {"PHPSESSID": player, "ikariam": player}})
            return sess

        sessions = {p: session(p) for p in ("Ann", "Bob", "Cid")}
        try:
            for proxies in (
                {"Ann": "annproxy", "Bob": "bobproxy", "Cid": None},
                {"Ann": None, "Bob": "annproxy", "Cid": "cidproxy"},
                {"Ann": "annproxy", "Bob": None, "Cid": "cidproxy"},
            ):
                for player, user in proxies.items():
                    sessions[player].setProxy(conf(user))
                seen.clear()
                await asyncio.gather(
                    *(s.get(f"who={p}") for _ in range(15) for p, s in sessions.items())
                )
                assert sorted(set(seen), key=str) == sorted(proxies.items(), key=str)
                assert len(seen) == 45
        finally:
            for sess in sessions.values():
                await sess.aclose()
            server.close()

    asyncio.run(run())

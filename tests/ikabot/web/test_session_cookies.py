import logging
import os
import sys
import unittest

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../')))

from ikabot.web.session import AsyncSession

HOST = "s1-en.ikariam.gameforge.com"
GAME = "https://" + HOST + "/index.php"
LOBBY = "https://lobby.ikariam.gameforge.com/api/users/me"
STORED = {
    "PHPSESSID": "phpsess",
    "ikariam": "ikariam-value",
    "GTPINGRESSCOOKIE": "ingress",
    "gf-token-production": "gf-token",
    "gf_pz_token": "pz-token",
}


def make_session():
    session = AsyncSession()
    session.logger = logging.getLogger("test_session_cookies")
    session.host = HOST
    session.s = httpx.AsyncClient()
    return session


def sent_names(cookies, url):
    request = httpx.Request("GET", url)
    cookies.set_cookie_header(request)
    header = request.headers.get("cookie", "")
    return sorted(part.split("=", 1)[0].strip() for part in header.split(";") if part.strip())


def answer_with_set_cookie(cookies, url, set_cookie):
    """Simulate httpx extracting a Set-Cookie header from a response to url."""
    req = httpx.Request("GET", url)
    resp = httpx.Response(200, headers={"Set-Cookie": set_cookie}, request=req)
    cookies.extract_cookies(resp)


class TestRestoreCookies(unittest.IsolatedAsyncioTestCase):
    """Stored cookies go back to the host that set them, once per name."""

    def restore(self, session, stored=STORED):
        session._restore_cookies(session.s.cookies, stored)

    async def test_each_cookie_is_sent_once_to_the_game_host(self):
        session = make_session()
        try:
            self.restore(session)
            self.assertEqual(sent_names(session.s.cookies, GAME), sorted(STORED))
        finally:
            await session.aclose()

    async def test_the_lobby_gets_only_the_gameforge_cookies(self):
        session = make_session()
        try:
            self.restore(session)
            self.assertEqual(
                sent_names(session.s.cookies, LOBBY),
                ["gf-token-production", "gf_pz_token"],
            )
        finally:
            await session.aclose()

    async def test_a_set_cookie_of_the_game_host_replaces_the_restored_copy(self):
        session = make_session()
        try:
            self.restore(session)
            answer_with_set_cookie(
                session.s.cookies, GAME, "PHPSESSID=fresh; path=/; secure; HttpOnly"
            )
            self.assertEqual(sent_names(session.s.cookies, GAME).count("PHPSESSID"), 1)
            self.assertEqual(session.s.cookies["PHPSESSID"], "fresh")
        finally:
            await session.aclose()

    async def test_a_restore_replaces_every_older_copy_of_a_name(self):
        session = make_session()
        try:
            session.s.cookies.set("PHPSESSID", "without-domain")
            session.s.cookies.set("PHPSESSID", "game-host", domain=HOST, path="/")
            self.restore(session, {"PHPSESSID": "stored"})
            self.assertEqual(sent_names(session.s.cookies, GAME), ["PHPSESSID"])
            self.assertEqual(session.s.cookies["PHPSESSID"], "stored")
        finally:
            await session.aclose()

    async def test_the_lobby_token_set_at_login_is_replaced_not_doubled(self):
        session = make_session()
        try:
            session.s.cookies.set(
                "gf-token-production", "login", domain=".gameforge.com", path="/"
            )
            self.restore(session)
            self.assertEqual(
                sent_names(session.s.cookies, LOBBY).count("gf-token-production"), 1
            )
            self.assertEqual(session.s.cookies["gf-token-production"], "gf-token")
        finally:
            await session.aclose()


if __name__ == "__main__":
    unittest.main()

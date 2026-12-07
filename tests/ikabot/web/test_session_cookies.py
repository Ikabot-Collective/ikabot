import logging
import os
import sys
import unittest
from http.client import HTTPMessage

import requests
from requests.cookies import MockRequest, MockResponse

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../')))

from ikabot.web.session import Session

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
    session = object.__new__(Session)
    session.logger = logging.getLogger("test_session_cookies")
    session.host = HOST
    session.s = requests.Session()
    return session


def sent_names(jar, url):
    request = requests.Request("GET", url, cookies=jar).prepare()
    header = request.headers.get("Cookie", "")
    return sorted(part.split("=", 1)[0].strip() for part in header.split(";") if part.strip())


def answer_with_set_cookie(jar, url, set_cookie):
    """What requests does with a Set-Cookie header of a response to url"""
    headers = HTTPMessage()
    headers["Set-Cookie"] = set_cookie
    jar.extract_cookies(MockResponse(headers), MockRequest(requests.Request("GET", url).prepare()))


class TestRestoreCookies(unittest.TestCase):
    """Stored cookies go back to the host that set them, once per name"""

    def restore(self, session, stored=STORED):
        session._Session__restore_cookies(session.s.cookies, stored)

    def test_each_cookie_is_sent_once_to_the_game_host(self):
        session = make_session()
        self.restore(session)
        self.assertEqual(sent_names(session.s.cookies, GAME), sorted(STORED))

    def test_the_lobby_gets_only_the_gameforge_cookies(self):
        session = make_session()
        self.restore(session)
        self.assertEqual(sent_names(session.s.cookies, LOBBY), ["gf-token-production", "gf_pz_token"])

    def test_a_set_cookie_of_the_game_host_replaces_the_restored_copy(self):
        session = make_session()
        self.restore(session)
        answer_with_set_cookie(session.s.cookies, GAME, "PHPSESSID=fresh; path=/; secure; HttpOnly")
        self.assertEqual(sent_names(session.s.cookies, GAME).count("PHPSESSID"), 1)
        # this lookup raised CookieConflictError when the restored copy had no domain
        self.assertEqual(session.s.cookies["PHPSESSID"], "fresh")

    def test_a_restore_replaces_every_older_copy_of_a_name(self):
        session = make_session()
        session.s.cookies.set("PHPSESSID", "without-domain")
        session.s.cookies.set("PHPSESSID", "game-host", domain=HOST, path="/")
        self.restore(session, {"PHPSESSID": "stored"})
        self.assertEqual(sent_names(session.s.cookies, GAME), ["PHPSESSID"])
        self.assertEqual(session.s.cookies["PHPSESSID"], "stored")

    def test_the_lobby_token_set_at_login_is_replaced_not_doubled(self):
        session = make_session()
        session.s.cookies.set_cookie(
            requests.cookies.create_cookie(domain=".gameforge.com", name="gf-token-production", value="login")
        )
        self.restore(session)
        self.assertEqual(sent_names(session.s.cookies, LOBBY).count("gf-token-production"), 1)
        self.assertEqual(session.s.cookies["gf-token-production"], "gf-token")


if __name__ == "__main__":
    unittest.main()

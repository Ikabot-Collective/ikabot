import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

import httpx

from ikabot.web.session import MAX_LOBBY_CHALLENGE_ROUNDS, AsyncSession

SCRIPT_URL = "https://pow-captcha.gameforge.com/js/index.js"
POW = {"type": "gf-pow-captcha", "script": SCRIPT_URL}


class FakeLobby:
    """Gameforge's lobby: login() answers each login request, given its challenge id"""

    def __init__(self, login, challenge):
        self.login = login
        self.challenge = challenge
        self.logins = []

    def __call__(self, request):
        url = str(request.url)
        if "configuration.js" in url:
            return httpx.Response(
                200, text='{"gameEnvironmentId":"env1","platformGameId":"pg1"}'
            )
        if "authProviders/mauth/sessions" in url:
            challenge_id = request.headers.get("gf-challenge-id")
            self.logins.append((challenge_id, json.loads(request.content)))
            return self.login(challenge_id)
        if "//challenge.gameforge.com" in url:
            return httpx.Response(200, json=self.challenge)
        return httpx.Response(200, json={})

    @property
    def sent_ids(self):
        return [challenge_id for challenge_id, _ in self.logins]


def challenge_required(challenge_id):
    return httpx.Response(
        409,
        json={"errorTypes": ["CHALLENGE_REQUIRED"]},
        headers={"gf-challenge-id": challenge_id + ";"},
    )


def accept(solved_id):
    def login(challenge_id):
        if challenge_id == solved_id:
            return httpx.Response(200, json={"token": "lobby-token"})
        return challenge_required(solved_id)

    return login


class TestLobbyChallenge(unittest.IsolatedAsyncioTestCase):
    async def log_in(self, lobby, solver, answers=()):
        """Log in, giving answers to the manual fallback prompts (default: cancel)"""
        answers = iter(answers)

        async def prompt(msg, password=False, allow_empty=True):
            return next(answers, "")

        self.output = io.StringIO()
        with mock.patch(
            "ikabot.web.session.getNewBlackBoxToken",
            new=mock.AsyncMock(return_value="tra:AbC123token"),
        ), mock.patch(
            "ikabot.web.session.solveLobbyPowCaptcha", new=solver
        ), redirect_stdout(self.output):
            return await AsyncSession.interactive_login(
                mail="user@example.com",
                password="secret",
                lobby_only=True,
                prompt_fn=prompt,
                transport=httpx.MockTransport(lobby),
            )

    async def test_solved_pow_challenge_repeats_the_login_with_its_id(self):
        lobby = FakeLobby(accept("cid-1"), POW)
        solver = mock.AsyncMock(return_value=True)

        result = await self.log_in(lobby, solver)

        self.assertEqual(result["gf_token"], "lobby-token")
        solver.assert_awaited_once_with(mock.ANY, "cid-1", SCRIPT_URL)
        self.assertEqual(lobby.sent_ids, [None, "cid-1"])
        self.assertEqual(lobby.logins[0][1], lobby.logins[1][1])

    async def test_challenge_that_cannot_be_solved_reaches_the_manual_fallback(self):
        cases = {
            "solver error": POW,
            "no script": {"type": "gf-pow-captcha"},
            "unknown type": {"type": "gf-unknown-captcha"},
            "no type": {},
            "image-drop without lastUpdated": {"type": "gf-image-drop-captcha"},
        }
        for name, challenge in cases.items():
            with self.subTest(name):
                lobby = FakeLobby(accept("cid-1"), challenge)
                solver = mock.AsyncMock(side_effect=Exception("solver unavailable"))

                self.assertIsNone(await self.log_in(lobby, solver))

                self.assertEqual(lobby.sent_ids, [None])
                self.assertNotIn("cid-1", self.output.getvalue())

    async def test_challenge_after_a_manual_blackbox_payload_is_solved_too(self):
        lobby = FakeLobby(accept("cid-1"), POW)
        solver = mock.AsyncMock(side_effect=[Exception("solver unavailable"), True])

        result = await self.log_in(lobby, solver, answers=["tra:Manual1"])

        self.assertEqual(result["gf_token"], "lobby-token")
        self.assertEqual(lobby.sent_ids, [None, None, "cid-1"])
        self.assertEqual(lobby.logins[-1][1]["blackbox"], "tra:Manual1")

    async def test_solved_challenge_that_is_not_accepted_is_replaced(self):
        lobby = FakeLobby(None, POW)

        def login(challenge_id):
            if challenge_id == "cid-2":
                return httpx.Response(200, json={"token": "lobby-token"})
            return challenge_required("cid-1" if len(lobby.logins) < 3 else "cid-2")

        lobby.login = login

        result = await self.log_in(lobby, mock.AsyncMock(return_value=True))

        self.assertEqual(result["gf_token"], "lobby-token")
        self.assertEqual(lobby.sent_ids, [None, "cid-1", None, "cid-2"])

    async def test_challenge_rounds_are_capped(self):
        lobby = FakeLobby(None, POW)
        lobby.login = lambda _: challenge_required(f"cid-{len(lobby.logins)}")
        solver = mock.AsyncMock(return_value=True)

        self.assertIsNone(await self.log_in(lobby, solver))

        self.assertEqual(solver.await_count, MAX_LOBBY_CHALLENGE_ROUNDS)


if __name__ == "__main__":
    unittest.main()

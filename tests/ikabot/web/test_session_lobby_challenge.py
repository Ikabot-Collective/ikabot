import io
import json
import logging
import os
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from requests.structures import CaseInsensitiveDict

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../')))

from ikabot.web.session import (
    LOBBY_CHALLENGE_URL,
    MAX_LOBBY_CHALLENGE_ROUNDS,
    Session,
)

CHALLENGE_ID = "12345678-1234-1234-1234-123456789abc"
SCRIPT_URL = "https://pow-captcha.gameforge.com/js/index.js"


class FakeResponse:
    def __init__(self, status_code=200, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.content = text.encode()
        self.headers = CaseInsensitiveDict(headers or {})

    def json(self):
        return json.loads(self.text)


class FakeHTTPSession:
    def __init__(self, get_responses=None, post_responses=None):
        self.headers = CaseInsensitiveDict()
        self.get_responses = list(get_responses or [])
        self.post_responses = list(post_responses or [])
        self.get_calls = []
        self.post_calls = []

    def get(self, url, **kwargs):
        self.get_calls.append((url, dict(self.headers)))
        if not self.get_responses:
            raise AssertionError("Unexpected GET {}".format(url))
        return self.get_responses.pop(0)

    def post(self, url, **kwargs):
        self.post_calls.append((url, dict(kwargs), dict(self.headers)))
        if not self.post_responses:
            raise AssertionError("Unexpected POST {}".format(url))
        return self.post_responses.pop(0)


def make_session(http_session, padre=True):
    session = object.__new__(Session)
    session.logger = logging.getLogger("test_session_lobby_challenge")
    session.padre = padre
    session.mail = "user@example.com"
    session.password = "secret"
    session.locale = "es-ES"
    session.gf_lang = "es"
    session.accept_language = "es-ES,es;q=0.9,en;q=0.8"
    session.timezone_id = "America/Argentina/Buenos_Aires"
    session.user_agent = "test-agent"
    session.blackbox = "tra:test"
    session.s = http_session
    return session


class TestLobbyChallengeResolution(unittest.TestCase):
    def test_pow_challenge_is_solved_and_retried_with_header(self):
        initial = FakeResponse(
            409,
            '{"errorTypes":["CHALLENGE_REQUIRED"]}',
            {"gf-challenge-id": CHALLENGE_ID + ";"},
        )
        challenge = FakeResponse(
            200,
            json.dumps({"type": "gf-pow-captcha", "script": SCRIPT_URL}),
        )
        token = FakeResponse(200, '{"token":"lobby-token"}')
        http = FakeHTTPSession(
            get_responses=[challenge],
            post_responses=[token],
        )
        session = make_session(http)
        data = {"identity": "user@example.com", "blackbox": "tra:test"}

        output = io.StringIO()
        with patch(
            "ikabot.web.session.solveLobbyPowCaptcha", return_value=True
        ) as solve_mock, redirect_stdout(output):
            result = session._Session__resolve_lobby_challenges(initial, data)

        self.assertIs(result, token)
        solve_mock.assert_called_once_with(session, CHALLENGE_ID, SCRIPT_URL)
        self.assertEqual(
            http.get_calls[0][0], LOBBY_CHALLENGE_URL.format(CHALLENGE_ID)
        )
        self.assertEqual(len(http.post_calls), 1)
        post_url, post_kwargs, post_headers = http.post_calls[0]
        self.assertIn("spark-web.gameforge.com", post_url)
        self.assertEqual(post_kwargs["json"], data)
        self.assertEqual(post_headers.get("Gf-Challenge-Id"), CHALLENGE_ID)
        self.assertNotIn(CHALLENGE_ID, output.getvalue())

    def test_pow_solver_failure_falls_through_without_retry(self):
        initial = FakeResponse(
            409,
            '{"errorTypes":["CHALLENGE_REQUIRED"]}',
            {"gf-challenge-id": CHALLENGE_ID},
        )
        challenge = FakeResponse(
            200,
            json.dumps({"type": "gf-pow-captcha", "script": SCRIPT_URL}),
        )
        http = FakeHTTPSession(get_responses=[challenge])
        session = make_session(http)
        data = {"identity": "user@example.com"}

        output = io.StringIO()
        with patch(
            "ikabot.web.session.solveLobbyPowCaptcha",
            side_effect=Exception("solver unavailable"),
        ), redirect_stdout(output):
            result = session._Session__resolve_lobby_challenges(initial, data)

        self.assertIs(result, initial)
        self.assertEqual(http.post_calls, [])
        self.assertIn("solver unavailable", output.getvalue())
        self.assertNotIn(CHALLENGE_ID, output.getvalue())

    def test_unexpected_image_drop_response_does_not_crash(self):
        initial = FakeResponse(
            409,
            '{"errorTypes":["CHALLENGE_REQUIRED"]}',
            {"gf-challenge-id": CHALLENGE_ID},
        )
        challenge = FakeResponse(
            200,
            json.dumps({"type": "gf-image-drop-captcha"}),
        )
        broken_image_drop = FakeResponse(200, "{}")
        http = FakeHTTPSession(
            get_responses=[
                challenge,
                FakeResponse(200, "// index"),
                broken_image_drop,
            ],
            post_responses=[FakeResponse(200, "")],
        )
        session = make_session(http)
        data = {"identity": "user@example.com"}

        output = io.StringIO()
        with redirect_stdout(output):
            result = session._Session__resolve_lobby_challenges(initial, data)

        self.assertIs(result, initial)
        self.assertFalse(
            any("spark-web.gameforge.com" in call[0] for call in http.post_calls)
        )
        self.assertNotIn(CHALLENGE_ID, output.getvalue())

    def test_wrong_image_drop_answer_requests_a_new_challenge(self):
        second_id = "second-challenge"
        challenge = FakeResponse(200, json.dumps({"type": "gf-image-drop-captcha"}))
        images = [FakeResponse(), FakeResponse(200, '{"lastUpdated": 1}')] + [
            FakeResponse()
        ] * 3
        token = FakeResponse(200, '{"token":"lobby-token"}')
        http = FakeHTTPSession(
            get_responses=[challenge, *images] * 2,
            post_responses=[
                FakeResponse(),
                FakeResponse(200, '{"status": "presented"}'),
                FakeResponse(409, "{}", {"gf-challenge-id": second_id}),
                FakeResponse(),
                FakeResponse(200, '{"status": "solved"}'),
                token,
            ],
        )
        session = make_session(http)
        initial = FakeResponse(409, "{}", {"gf-challenge-id": CHALLENGE_ID})

        with patch(
            "ikabot.web.session.break_interactive_captcha", return_value=0
        ), redirect_stdout(io.StringIO()):
            result = session._Session__resolve_lobby_challenges(initial, {})

        self.assertIs(result, token)
        logins = [
            headers.get("Gf-Challenge-Id")
            for url, _, headers in http.post_calls
            if "spark-web.gameforge.com" in url
        ]
        self.assertEqual(logins, [None, second_id])

    def test_unsupported_challenge_type_falls_through_without_details(self):
        initial = FakeResponse(
            409,
            '{"errorTypes":["CHALLENGE_REQUIRED"]}',
            {"gf-challenge-id": CHALLENGE_ID},
        )
        challenge = FakeResponse(200, json.dumps({"type": "gf-unknown-captcha"}))
        http = FakeHTTPSession(get_responses=[challenge])
        session = make_session(http)
        data = {"identity": "user@example.com"}

        output = io.StringIO()
        with redirect_stdout(output):
            result = session._Session__resolve_lobby_challenges(initial, data)

        self.assertIs(result, initial)
        self.assertEqual(http.post_calls, [])
        self.assertIn("gf-unknown-captcha", output.getvalue())
        self.assertNotIn(CHALLENGE_ID, output.getvalue())

    def test_challenge_rounds_are_capped(self):
        challenge_headers = {"gf-challenge-id": CHALLENGE_ID}
        initial = FakeResponse(
            409, '{"errorTypes":["CHALLENGE_REQUIRED"]}', challenge_headers
        )
        challenge = FakeResponse(
            200, json.dumps({"type": "gf-pow-captcha", "script": SCRIPT_URL})
        )
        http = FakeHTTPSession(
            get_responses=[challenge] * (MAX_LOBBY_CHALLENGE_ROUNDS + 1),
            post_responses=[
                FakeResponse(409, "{}", challenge_headers)
                for _ in range(MAX_LOBBY_CHALLENGE_ROUNDS + 1)
            ],
        )
        session = make_session(http)
        data = {"identity": "user@example.com"}

        with patch(
            "ikabot.web.session.solveLobbyPowCaptcha", return_value=True
        ) as solve_mock, redirect_stdout(io.StringIO()):
            session._Session__resolve_lobby_challenges(initial, data)

        self.assertEqual(solve_mock.call_count, MAX_LOBBY_CHALLENGE_ROUNDS)
        self.assertEqual(len(http.post_calls), MAX_LOBBY_CHALLENGE_ROUNDS)


if __name__ == "__main__":
    unittest.main()

import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from requests.exceptions import ConnectTimeout, ReadTimeout

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../../')))

from ikabot.helpers import apiComm

CHALLENGE_ID = "12345678-1234-1234-1234-123456789abc"
SCRIPT_URL = "https://pow-captcha.gameforge.com/js/index.js"


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {})

    def json(self):
        if self._payload is None and self.text == "not-json":
            raise ValueError("not json")
        return self._payload


def make_session():
    return SimpleNamespace(
        locale="es-ES",
        timezone_id="America/Argentina/Buenos_Aires",
    )


class TestSolveLobbyPowCaptcha(unittest.TestCase):
    def test_posts_challenge_and_regional_context_to_api(self):
        response = FakeResponse(200, {"status": "solved"})
        with patch.object(
            apiComm, "getAddress", return_value="https://api.example"
        ), patch.object(apiComm, "post", return_value=response) as post_mock:
            result = apiComm.solveLobbyPowCaptcha(
                make_session(), CHALLENGE_ID, SCRIPT_URL
            )

        self.assertTrue(result)
        post_mock.assert_called_once()
        args, kwargs = post_mock.call_args
        self.assertEqual(args[0], "https://api.example/v1/challenge/pow")
        self.assertEqual(
            kwargs["json"],
            {
                "challenge_id": CHALLENGE_ID,
                "script": SCRIPT_URL,
                "locale": "es-ES",
                "timezone_id": "America/Argentina/Buenos_Aires",
            },
        )
        self.assertEqual(kwargs["timeout"], apiComm.lobbyChallengeTimeout)

    def test_old_api_404_explains_update_is_needed(self):
        response = FakeResponse(404, {"detail": "Not Found"})
        with patch.object(
            apiComm, "getAddress", return_value="https://api.example"
        ), patch.object(apiComm, "post", return_value=response):
            with self.assertRaises(Exception) as raised:
                apiComm.solveLobbyPowCaptcha(make_session(), CHALLENGE_ID, SCRIPT_URL)

        message = str(raised.exception)
        self.assertIn("does not support gf-pow-captcha", message)
        self.assertNotIn(CHALLENGE_ID, message)

    def test_error_detail_does_not_echo_challenge_id(self):
        response = FakeResponse(
            502,
            {"detail": "challenge {} was rejected".format(CHALLENGE_ID)},
        )
        with patch.object(
            apiComm, "getAddress", return_value="https://api.example"
        ), patch.object(apiComm, "post", return_value=response):
            with self.assertRaises(Exception) as raised:
                apiComm.solveLobbyPowCaptcha(make_session(), CHALLENGE_ID, SCRIPT_URL)

        message = str(raised.exception)
        self.assertIn("HTTP 502", message)
        self.assertNotIn(CHALLENGE_ID, message)

    def test_unexpected_body_and_timeouts_use_safe_messages(self):
        with patch.object(
            apiComm, "getAddress", return_value="https://api.example"
        ), patch.object(
            apiComm, "post", return_value=FakeResponse(200, None, text="not-json")
        ):
            with self.assertRaises(Exception) as raised:
                apiComm.solveLobbyPowCaptcha(make_session(), CHALLENGE_ID, SCRIPT_URL)
        self.assertIn("Unexpected response", str(raised.exception))
        self.assertNotIn(CHALLENGE_ID, str(raised.exception))

        with patch.object(
            apiComm, "getAddress", return_value="https://api.example"
        ), patch.object(
            apiComm, "post", side_effect=ConnectTimeout("boom")
        ):
            with self.assertRaises(Exception) as raised:
                apiComm.solveLobbyPowCaptcha(make_session(), CHALLENGE_ID, SCRIPT_URL)
        self.assertIn("timed out", str(raised.exception))

        with patch.object(
            apiComm, "getAddress", return_value="https://api.example"
        ), patch.object(
            apiComm, "post", side_effect=ReadTimeout("boom")
        ):
            with self.assertRaises(Exception) as raised:
                apiComm.solveLobbyPowCaptcha(make_session(), CHALLENGE_ID, SCRIPT_URL)
        self.assertIn("did not respond", str(raised.exception))


if __name__ == "__main__":
    unittest.main()

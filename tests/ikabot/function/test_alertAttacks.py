import unittest
from unittest.mock import MagicMock, patch

from ikabot.function.alertAttacks import prepare_alertAttacks


@patch("ikabot.function.alertAttacks.requireNotifications")
class TestPrepareAlertAttacks(unittest.TestCase):
    def test_defaults_to_twenty_minutes(self, _mock_bot):
        self.assertEqual(prepare_alertAttacks(MagicMock()), {"minutes": 20})

    def test_rejects_less_than_three_minutes(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "minutes must be at least 3, got 2"):
            prepare_alertAttacks(MagicMock(), minutes=2)

    def test_needs_a_bot(self, mock_bot):
        mock_bot.side_effect = ValueError("this task sends its results to Telegram or Discord")
        with self.assertRaisesRegex(ValueError, "Telegram or Discord"):
            prepare_alertAttacks(MagicMock(), minutes=20)


if __name__ == "__main__":
    unittest.main()

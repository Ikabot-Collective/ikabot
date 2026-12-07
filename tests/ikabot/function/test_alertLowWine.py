import unittest
from unittest.mock import MagicMock, patch

from ikabot.function.alertLowWine import prepare_alertLowWine


@patch("ikabot.function.alertLowWine.requireNotifications")
class TestPrepareAlertLowWine(unittest.TestCase):
    def test_alert_only(self, _mock_bot):
        self.assertEqual(
            prepare_alertLowWine(MagicMock(), hours="6"),
            {"hours": 6, "auto_transfer": False, "transfer_amount": 0},
        )

    def test_auto_transfer(self, _mock_bot):
        self.assertEqual(
            prepare_alertLowWine(MagicMock(), hours=6, auto_transfer="y", transfer_amount=5000.0),
            {"hours": 6, "auto_transfer": True, "transfer_amount": 5000},
        )

    def test_auto_transfer_needs_an_amount(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "transfer_amount must be at least 1, got 0"):
            prepare_alertLowWine(MagicMock(), hours=6, auto_transfer=True)

    def test_rejects_zero_hours(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "hours must be at least 1, got 0"):
            prepare_alertLowWine(MagicMock(), hours=0)

    def test_needs_a_bot(self, mock_bot):
        mock_bot.side_effect = ValueError("Telegram or Discord")
        with self.assertRaisesRegex(ValueError, "Telegram or Discord"):
            prepare_alertLowWine(MagicMock(), hours=6)


if __name__ == "__main__":
    unittest.main()

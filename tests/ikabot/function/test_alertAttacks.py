import asyncio
import inspect
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.executor.context import current_task_id
from ikabot.function.alertAttacks import (
    alertAttacks,
    check_status,
    do_it,
    prepare_alertAttacks,
    respondToAttack,
)


@patch("ikabot.function.alertAttacks.requireNotificationsAsync", new_callable=AsyncMock)
class TestPrepareAlertAttacks(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_to_twenty_minutes(self, _mock_bot):
        self.assertEqual(await prepare_alertAttacks(MagicMock()), {"minutes": 20})

    async def test_rejects_less_than_three_minutes(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "minutes must be at least 3, got 2"):
            await prepare_alertAttacks(MagicMock(), minutes=2)

    async def test_needs_a_bot(self, mock_bot):
        mock_bot.side_effect = ValueError("this task sends its results to Telegram or Discord")
        with self.assertRaisesRegex(ValueError, "Telegram or Discord"):
            await prepare_alertAttacks(MagicMock(), minutes=20)


class TestAlertAttacksAsync(unittest.IsolatedAsyncioTestCase):
    def test_async_signatures(self):
        self.assertTrue(inspect.iscoroutinefunction(prepare_alertAttacks))
        self.assertTrue(inspect.iscoroutinefunction(do_it))
        self.assertTrue(inspect.iscoroutinefunction(do_it.__wrapped__))
        self.assertTrue(inspect.iscoroutinefunction(alertAttacks))
        self.assertTrue(inspect.iscoroutinefunction(respondToAttack))
        self.assertFalse(inspect.iscoroutinefunction(check_status))

    async def test_do_it_alerts_with_task_id_and_cancels_responder_in_finally(self):
        session = MagicMock()
        session.get = AsyncMock(return_value="currentCityId: 12345,")
        payload = [
            [None, {"time": 1000}],
            [
                None,
                [
                    None,
                    None,
                    {
                        "viewScriptParams": {
                            "militaryAndFleetMovements": [
                                {
                                    "isHostile": True,
                                    "event": {"id": 99, "missionText": "Pillage"},
                                    "origin": {"name": "Raider", "avatarName": "Enemy"},
                                    "target": {"name": "Home"},
                                    "army": {"amount": 50},
                                    "fleet": {"amount": 10},
                                    "eventTime": 1600,
                                }
                            ]
                        }
                    },
                ],
            ],
        ]
        session.post = AsyncMock(return_value=json.dumps(payload))

        responder_started = asyncio.Event()
        responder_cancelled = asyncio.Event()

        async def fake_responder(_session):
            responder_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                responder_cancelled.set()
                raise

        async def stop_after_first_sleep(_delay):
            await responder_started.wait()
            raise asyncio.CancelledError()

        token = current_task_id.set(42)
        try:
            with (
                patch("ikabot.function.alertAttacks.setInfoSignal"),
                patch("ikabot.function.alertAttacks.respondToAttack", side_effect=fake_responder),
                patch("ikabot.function.alertAttacks.sendToBot", new_callable=AsyncMock) as mock_bot,
                patch("ikabot.function.alertAttacks.asyncio.sleep", side_effect=stop_after_first_sleep),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await do_it.__wrapped__(session, minutes=5)
        finally:
            current_task_id.reset(token)

        self.assertTrue(responder_started.is_set())
        self.assertTrue(responder_cancelled.is_set())
        mock_bot.assert_awaited_once()
        alert_msg = mock_bot.await_args.args[1]
        self.assertIn("42:1", alert_msg)
        self.assertIn("Pillage", alert_msg)
        session.setStatus.assert_called_once()

    async def test_configurator_checks_telegram_and_returns_config(self):
        session = MagicMock()
        with (
            patch(
                "ikabot.function.alertAttacks.discordDataIsValidAsync",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "ikabot.function.alertAttacks.checkTelegramData",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            self.assertIsNone(await alertAttacks(session, None, None, []))

        with (
            patch(
                "ikabot.function.alertAttacks.discordDataIsValidAsync",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "ikabot.function.alertAttacks.checkTelegramData",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch(
                "ikabot.function.alertAttacks.tui_input",
                new_callable=AsyncMock,
                return_value=15,
            ) as mock_input,
            patch(
                "ikabot.function.alertAttacks.tui_message",
                new_callable=AsyncMock,
            ) as mock_msg,
        ):
            cfg = await alertAttacks(session, None, None, [])
        self.assertEqual(cfg, {"session": session, "minutes": 15})
        mock_input.assert_awaited_once()
        mock_msg.assert_awaited_once()
        self.assertEqual(mock_msg.await_args.kwargs.get("level"), "success")

        with patch("ikabot.function.alertAttacks.requireNotificationsAsync", new_callable=AsyncMock):
            prepared = await prepare_alertAttacks(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"minutes": 15})

    async def test_configurator_cancel_returns_none(self):
        session = MagicMock()
        with (
            patch(
                "ikabot.function.alertAttacks.discordDataIsValidAsync",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "ikabot.function.alertAttacks.checkTelegramData",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch(
                "ikabot.function.alertAttacks.tui_input",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "ikabot.function.alertAttacks.tui_message",
                new_callable=AsyncMock,
            ) as mock_msg,
        ):
            self.assertIsNone(await alertAttacks(session, None, None, []))
        mock_msg.assert_not_awaited()

    async def test_respond_to_attack_matches_task_id_and_activates_vacation_mode(self):
        session = MagicMock()
        token = current_task_id.set(77)
        try:
            with (
                patch(
                    "ikabot.function.alertAttacks.getUserResponse",
                    new_callable=AsyncMock,
                    return_value=["99:1", "77:1", "77:9", "ignored"],
                ),
                patch(
                    "ikabot.function.alertAttacks.activateVacationMode",
                    new_callable=AsyncMock,
                    return_value=True,
                ) as mock_vac,
                patch("ikabot.function.alertAttacks.sendToBot", new_callable=AsyncMock) as mock_bot,
                patch(
                    "ikabot.function.alertAttacks.asyncio.sleep",
                    side_effect=asyncio.CancelledError(),
                ),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await respondToAttack(session)
        finally:
            current_task_id.reset(token)

        mock_vac.assert_awaited_once_with(session)
        mock_bot.assert_awaited_once_with(session, "Invalid command: 9")


if __name__ == "__main__":
    unittest.main()

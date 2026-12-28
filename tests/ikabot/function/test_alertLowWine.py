import asyncio
import inspect
import json
import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.alertLowWine import (
    alertLowWine,
    check_status,
    do_it,
    getMovementsFromHtml,
    isWineTransportInProgress,
    prepare_alertLowWine,
)


@patch("ikabot.function.alertLowWine.requireNotificationsAsync", new_callable=AsyncMock)
class TestPrepareAlertLowWine(unittest.IsolatedAsyncioTestCase):
    async def test_alert_only(self, _mock_bot):
        self.assertEqual(
            await prepare_alertLowWine(MagicMock(), hours="6"),
            {"hours": 6, "auto_transfer": False, "transfer_amount": 0},
        )

    async def test_auto_transfer(self, _mock_bot):
        self.assertEqual(
            await prepare_alertLowWine(MagicMock(), hours=6, auto_transfer="y", transfer_amount=5000.0),
            {"hours": 6, "auto_transfer": True, "transfer_amount": 5000},
        )

    async def test_auto_transfer_needs_an_amount(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "transfer_amount must be at least 1, got 0"):
            await prepare_alertLowWine(MagicMock(), hours=6, auto_transfer=True)

    async def test_rejects_zero_hours(self, _mock_bot):
        with self.assertRaisesRegex(ValueError, "hours must be at least 1, got 0"):
            await prepare_alertLowWine(MagicMock(), hours=0)

    async def test_needs_a_bot(self, mock_bot):
        mock_bot.side_effect = ValueError("Telegram or Discord")
        with self.assertRaisesRegex(ValueError, "Telegram or Discord"):
            await prepare_alertLowWine(MagicMock(), hours=6)


class TestAlertLowWineAsync(unittest.IsolatedAsyncioTestCase):
    def test_async_signatures(self):
        self.assertTrue(inspect.iscoroutinefunction(prepare_alertLowWine))
        self.assertTrue(inspect.iscoroutinefunction(do_it))
        self.assertTrue(inspect.iscoroutinefunction(do_it.__wrapped__))
        self.assertTrue(inspect.iscoroutinefunction(alertLowWine))
        self.assertTrue(inspect.iscoroutinefunction(getMovementsFromHtml))
        self.assertTrue(inspect.iscoroutinefunction(isWineTransportInProgress))
        self.assertFalse(inspect.iscoroutinefunction(check_status))

    async def test_is_wine_transport_in_progress(self):
        session = MagicMock()
        session.get = AsyncMock(return_value="currentCityId: 111,")
        movements_payload = [
            None,
            [
                None,
                [
                    None,
                    None,
                    {
                        "viewScriptParams": {
                            "militaryAndFleetMovements": [
                                {
                                    "origin": {"name": "WineCity"},
                                    "target": {"cityId": 222, "name": "DryCity"},
                                    "resources": [{"cssClass": "resource_icon wine", "amount": "3000"}],
                                }
                            ]
                        }
                    },
                ],
            ],
        ]
        session.post = AsyncMock(return_value=json.dumps(movements_payload))

        status = await isWineTransportInProgress(session, "222")
        self.assertIn("3000 wine from WineCity to DryCity", status)
        self.assertIsNone(await isWineTransportInProgress(session, "999"))

    async def test_do_it_alerts_and_schedules_auto_transfer(self):
        session = MagicMock()
        cities = {
            "111": {"id": "111", "name": "DryCity"},
            "222": {"id": "222", "name": "WineCity"},
        }
        session.get = AsyncMock(side_effect=["html_dry", "html_donor", "html_wine"])

        def fake_get_city(html):
            if html == "html_dry":
                return {
                    "id": "111",
                    "name": "DryCity",
                    "islandId": "55",
                    "availableResources": [0, 100, 0, 0, 0],
                    "position": [{"building": "tavern", "level": 10}],
                }
            return {
                "id": "222",
                "name": "WineCity",
                "islandId": "56",
                "availableResources": [0, 5000, 0, 0, 0],
                "position": [],
            }

        async def fake_prod(_sess, cid):
            return (Decimal(100), Decimal(200), 1 if cid == "222" else 2)

        with (
            patch("ikabot.function.alertLowWine.setInfoSignal"),
            patch(
                "ikabot.function.alertLowWine.getIdsOfCities",
                new_callable=AsyncMock,
                return_value=(["111", "222"], cities),
            ),
            patch("ikabot.function.alertLowWine.getCity", side_effect=fake_get_city),
            patch("ikabot.function.alertLowWine.getWineConsumptionPerHour", return_value=100),
            patch(
                "ikabot.function.alertLowWine.isWineTransportInProgress",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch("ikabot.function.alertLowWine.getProductionPerHour", side_effect=fake_prod),
            patch("ikabot.function.alertLowWine.sendToBot", new_callable=AsyncMock) as mock_bot,
            patch("ikabot.function.alertLowWine.executeRoutes", new_callable=AsyncMock) as mock_exec,
            patch("ikabot.function.alertLowWine.asyncio.sleep", side_effect=asyncio.CancelledError()),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await do_it.__wrapped__(session, hours=5, auto_transfer=True, transfer_amount=1000)

        mock_bot.assert_awaited_once()
        self.assertIn("DryCity", mock_bot.await_args.args[1])
        self.assertIn("Will transfer 1,000 from WineCity", mock_bot.await_args.args[1])
        mock_exec.assert_awaited_once()
        session.setStatus.assert_called_once()


class TestAlertLowWineConfigurator(unittest.IsolatedAsyncioTestCase):
    async def test_configurator_checks_telegram(self):
        session = MagicMock()
        with (
            patch(
                "ikabot.function.alertLowWine.discordDataIsValidAsync",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "ikabot.function.alertLowWine.checkTelegramData",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            self.assertIsNone(await alertLowWine(session, None, None, []))

    async def test_configurator_cancel_and_dynamic_schema(self):
        session = MagicMock()
        seen_fields = {}

        async def _capture(_title, fields, **_kw):
            seen_fields.update({f.key: f for f in fields})
            return None

        with (
            patch(
                "ikabot.function.alertLowWine.discordDataIsValidAsync",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "ikabot.function.alertLowWine.checkTelegramData",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch("ikabot.function.alertLowWine.tui_form", side_effect=_capture),
            patch("ikabot.function.alertLowWine.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            self.assertIsNone(await alertLowWine(session, None, None, []))
            mock_msg.assert_not_awaited()

        self.assertEqual(list(seen_fields.keys()), ["hours", "auto_transfer", "amount"])
        self.assertEqual(seen_fields["hours"].min_val, 1)
        self.assertEqual(seen_fields["amount"].min_val, 1)
        self.assertEqual(seen_fields["amount"].indent, 2)
        self.assertFalse(seen_fields["amount"].visible_when({"auto_transfer": False}))
        self.assertTrue(seen_fields["amount"].visible_when({"auto_transfer": True}))

    async def test_configurator_alert_only_and_prepare_round_trip(self):
        session = MagicMock()
        with (
            patch("ikabot.function.alertLowWine.discordDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch("ikabot.function.alertLowWine.checkTelegramData", new_callable=AsyncMock, return_value=True),
            patch(
                "ikabot.function.alertLowWine.tui_form",
                new_callable=AsyncMock,
                return_value={"hours": 6, "auto_transfer": False, "amount": None},
            ) as mock_form,
            patch("ikabot.function.alertLowWine.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await alertLowWine(session, None, None, [])
        mock_form.assert_awaited_once()
        self.assertEqual(
            cfg,
            {"session": session, "hours": 6, "auto_transfer": False, "transfer_amount": 0},
        )
        mock_msg.assert_awaited_once()
        with patch("ikabot.function.alertLowWine.requireNotificationsAsync", new_callable=AsyncMock):
            prepared = await prepare_alertLowWine(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"hours": 6, "auto_transfer": False, "transfer_amount": 0})

    async def test_configurator_auto_transfer_and_prepare_round_trip(self):
        session = MagicMock()
        with (
            patch("ikabot.function.alertLowWine.discordDataIsValidAsync", new_callable=AsyncMock, return_value=False),
            patch("ikabot.function.alertLowWine.checkTelegramData", new_callable=AsyncMock, return_value=True),
            patch(
                "ikabot.function.alertLowWine.tui_form",
                new_callable=AsyncMock,
                return_value={"hours": 8, "auto_transfer": True, "amount": 2500},
            ) as mock_form,
            patch("ikabot.function.alertLowWine.tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await alertLowWine(session, None, None, [])
        mock_form.assert_awaited_once()
        self.assertEqual(
            cfg,
            {"session": session, "hours": 8, "auto_transfer": True, "transfer_amount": 2500},
        )
        mock_msg.assert_awaited_once()
        with patch("ikabot.function.alertLowWine.requireNotificationsAsync", new_callable=AsyncMock):
            prepared = await prepare_alertLowWine(
                session, **{k: v for k, v in cfg.items() if k != "session"}
            )
        self.assertEqual(prepared, {"hours": 8, "auto_transfer": True, "transfer_amount": 2500})


if __name__ == "__main__":
    unittest.main()

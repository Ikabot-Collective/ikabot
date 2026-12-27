import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from ikabot.function.activateShrine import WAIT_TIME, do_it, prepare_activateShrine


@patch("ikabot.function.activateShrine.findShrine", new_callable=AsyncMock, return_value=("111", 7))
class TestPrepareActivateShrine(unittest.IsolatedAsyncioTestCase):
    async def test_fills_in_the_god_names_and_the_wait_time(self, _mock_shrine):
        self.assertEqual(
            await prepare_activateShrine(MagicMock(), godids=[2, "4"], mode=3, times=2),
            {
                "godids": [2, 4],
                "mode": 3,
                "times": 2,
                "selected_gods": "Dionysus, Plutus",
                "wait_time": WAIT_TIME,
            },
        )

    async def test_mode_two_ignores_times(self, _mock_shrine):
        self.assertEqual((await prepare_activateShrine(MagicMock(), godids=[1], mode=2))["times"], 0)

    async def test_modes_one_and_three_need_times(self, _mock_shrine):
        with self.assertRaisesRegex(ValueError, "times must be at least 1, got 0"):
            await prepare_activateShrine(MagicMock(), godids=[1], mode=1)

    async def test_rejects_unknown_gods(self, _mock_shrine):
        with self.assertRaisesRegex(ValueError, "godids must be at most 6, got 7"):
            await prepare_activateShrine(MagicMock(), godids=[7], mode=2)
        with self.assertRaisesRegex(ValueError, "godids must be a list of gods"):
            await prepare_activateShrine(MagicMock(), godids=[], mode=2)

    async def test_rejects_an_unknown_mode(self, _mock_shrine):
        with self.assertRaisesRegex(ValueError, "mode must be at most 3, got 4"):
            await prepare_activateShrine(MagicMock(), godids=[1], mode=4)

    async def test_needs_the_shrine(self, mock_shrine):
        mock_shrine.return_value = (None, None)
        with self.assertRaisesRegex(ValueError, "Shrine of Olympus"):
            await prepare_activateShrine(MagicMock(), godids=[1], mode=2)


class TestActivateShrineTask(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.activateShrine.asyncio.sleep", new_callable=AsyncMock)
    @patch("ikabot.function.activateShrine.donateShrine", new_callable=AsyncMock, return_value=(100, "now", "ok"))
    @patch("ikabot.function.activateShrine.getFavor", new_callable=AsyncMock, return_value=200)
    @patch("ikabot.function.activateShrine.findShrine", new_callable=AsyncMock, return_value=("111", 7))
    async def test_mode_one_donates_and_uses_asyncio_sleep(self, _shrine, _favor, mock_donate, mock_sleep):
        session = MagicMock()
        await do_it.__wrapped__(session, godids=[1, 2], mode=1, times=1)
        self.assertEqual(mock_donate.await_count, 2)
        self.assertEqual(mock_sleep.await_count, 2)


class TestActivateShrineConfigurator(unittest.IsolatedAsyncioTestCase):
    @patch("ikabot.function.activateShrine.findShrine", new_callable=AsyncMock, return_value=("111", 7))
    async def test_cancel_at_dynamic_form_returns_none(self, _mock_shrine):
        from ikabot.function import activateShrine as mod

        session = MagicMock()
        with patch.object(mod, "tui_form", new_callable=AsyncMock, return_value=None):
            self.assertIsNone(await mod.activateShrine(session, None, None, []))

    @patch("ikabot.function.activateShrine.findShrine", new_callable=AsyncMock, return_value=("111", 7))
    async def test_valid_configs_and_dynamic_form_round_trip_through_prepare(self, _mock_shrine):
        from ikabot.function import activateShrine as mod

        session = MagicMock()
        captured = {}

        async def fake_form(title, fields, **kwargs):
            captured["fields"] = {f.key: f for f in fields}
            captured["kwargs"] = kwargs
            return {"gods": [2, 4], "mode": 2, "times": 1}

        # Mode 2 (every 70h): single tui_form call, times hidden and forced to 0
        with (
            patch.object(mod, "tui_form", new_callable=AsyncMock, side_effect=fake_form) as mock_form,
            patch.object(mod, "tui_message", new_callable=AsyncMock) as mock_msg,
        ):
            cfg = await mod.activateShrine(session, None, None, [])
        mock_form.assert_awaited_once()
        mock_msg.assert_awaited_once()

        fields = captured["fields"]
        self.assertEqual(fields["gods"].kind, "multi_select")
        self.assertTrue(fields["gods"].require_one)
        self.assertEqual(len(fields["gods"].choices), 6)
        self.assertEqual(fields["mode"].default, 2)
        self.assertEqual(fields["times"].indent, 2)
        self.assertEqual((fields["times"].min_val, fields["times"].max_val), (1, 10))
        self.assertTrue(fields["times"].visible_when({"mode": 1}))
        self.assertFalse(fields["times"].visible_when({"mode": 2}))
        self.assertTrue(fields["times"].visible_when({"mode": 3}))
        info_fn = captured["kwargs"]["info_fn"]
        self.assertIn("200 favor", info_fn({"gods": [2, 4], "mode": 2, "times": 1}))

        clean_cfg = {k: v for k, v in cfg.items() if k != "session"}
        self.assertEqual(
            clean_cfg,
            {
                "godids": (2, 4),
                "mode": 2,
                "times": 0,
                "selected_gods": "Dionysus, Plutus",
                "wait_time": WAIT_TIME,
            },
        )
        prepared = await prepare_activateShrine(session, **clean_cfg)
        self.assertEqual(prepared["godids"], [2, 4])
        self.assertEqual(prepared["mode"], 2)
        self.assertEqual(prepared["times"], 0)
        self.assertEqual(prepared["selected_gods"], "Dionysus, Plutus")

        # Mode 3 (both): preserves times from single form
        with (
            patch.object(
                mod,
                "tui_form",
                new_callable=AsyncMock,
                return_value={"gods": [1, 6], "mode": 3, "times": 5},
            ),
            patch.object(mod, "tui_message", new_callable=AsyncMock),
        ):
            cfg3 = await mod.activateShrine(session, None, None, [])
        clean_cfg3 = {k: v for k, v in cfg3.items() if k != "session"}
        prepared3 = await prepare_activateShrine(session, **clean_cfg3)
        self.assertEqual(
            prepared3,
            {
                "godids": [1, 6],
                "mode": 3,
                "times": 5,
                "selected_gods": "Pan, Hephaestus",
                "wait_time": WAIT_TIME,
            },
        )

    @patch("ikabot.function.activateShrine.findShrine", new_callable=AsyncMock, return_value=("111", 7))
    async def test_interactive_tty_dynamic_form_hides_times_in_mode_two(self, _mock_shrine):
        from prompt_toolkit.input.defaults import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        from ikabot.function import activateShrine as mod
        from ikabot.helpers.tui import tui_form as real_tui_form

        session = MagicMock()
        with create_pipe_input() as pipe:
            # Select Pan (Space); mode already defaults to 2 (autonomous, times hidden); Ctrl+S -> submit!
            pipe.send_text(" \x13")

            async def tty_form(*args, **kwargs):
                return await real_tui_form(*args, input=pipe, output=DummyOutput(), **kwargs)

            with (
                patch.object(mod, "tui_form", side_effect=tty_form),
                patch.object(mod, "tui_message", new_callable=AsyncMock),
            ):
                cfg = await mod.activateShrine(session, None, None, [])

        self.assertEqual(
            {k: v for k, v in cfg.items() if k != "session"},
            {
                "godids": (1,),
                "mode": 2,
                "times": 0,
                "selected_gods": "Pan",
                "wait_time": WAIT_TIME,
            },
        )


if __name__ == "__main__":
    unittest.main()

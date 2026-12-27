#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Thorough tests for the unified prompt_toolkit TUI Component Kit, upgraded
pedirInfo city pickers, and upgraded botComm configurators.

Tests every component in BOTH:
  1. Real interactive ``prompt_toolkit`` mode via ``create_pipe_input()`` + ``DummyOutput()``
  2. Non-TTY / ``config.predetermined_input`` fallback with ``prompt_toolkit`` blocked
"""

import asyncio
import io
import json
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from ikabot import config
from ikabot.helpers import botComm, gui, pedirInfo
from ikabot.helpers.gui import bcolors
from ikabot.helpers.tui import (
    Field,
    TUI_STYLE,
    tui_active,
    tui_confirm,
    tui_enter,
    tui_form,
    tui_input,
    tui_message,
    tui_multi_select,
    tui_select,
    tui_view,
)
from ikabot.helpers.tui.components import _format_header_bar


class _FakeStream(io.StringIO):
    def __init__(self, tty: bool):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


def _set_non_tty(monkeypatch, pred=None):
    monkeypatch.setattr(config, "has_params", False)
    monkeypatch.setattr(config, "predetermined_input", list(pred or []))
    monkeypatch.setattr(sys, "stdin", _FakeStream(False))
    monkeypatch.setattr(sys, "stdout", _FakeStream(False))


def _make_city_html(cities_json_inner):
    return f"relatedCityData: JSON.parse('{cities_json_inner},\\\"additionalInfo\":{{}}')"


# ---------------------------------------------------------------------------
# 1. Lazy prompt_toolkit import invariant & Header Chrome / Theme
# ---------------------------------------------------------------------------

def test_lazy_imports_never_load_prompt_toolkit_on_non_tty():
    script = (
        "import sys\n"
        "import ikabot.helpers.tui\n"
        "import ikabot.helpers.tui.components\n"
        "import ikabot.helpers.tui.prompts\n"
        "import ikabot.helpers.tui.app\n"
        "import ikabot.helpers.pedirInfo\n"
        "import ikabot.helpers.botComm\n"
        "assert 'prompt_toolkit' not in sys.modules, f'Loaded: {[m for m in sys.modules if m.startswith(\"prompt_toolkit\")]}'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode == 0, (proc.stdout or "") + "\n" + (proc.stderr or "")

def test_tui_active_and_field_validation_and_header_chrome(monkeypatch):
    from prompt_toolkit.styles import Style

    # TUI_STYLE compiles cleanly with prompt_toolkit Style
    compiled = Style.from_dict(TUI_STYLE)
    assert compiled is not None
    for key in ("status", "footer", "error", "selected", "subtitle", "divider"):
        assert key in TUI_STYLE

    # Field validates kind
    with pytest.raises(ValueError):
        Field(key="bad", label="Bad", kind="unknown_kind")

    # tui_active reflects TTY status
    _set_non_tty(monkeypatch)
    assert tui_active() is False
    monkeypatch.setattr(sys, "stdin", _FakeStream(True))
    monkeypatch.setattr(sys, "stdout", _FakeStream(True))
    assert tui_active() is True

    # Header bar formatting with and without active session & proxy
    prev = gui.get_active_session()
    try:
        gui.set_active_session(None)
        assert _format_header_bar("My Title") == " Ikabot | My Title "

        sess = SimpleNamespace(
            username="Hero",
            mundo="1",
            servidor="en",
            word="Alpha",
            _proxy_info={"set": False, "conf": {}},
        )
        gui.set_active_session(sess)
        hdr = _format_header_bar("Distribute Resources")
        assert "Ikabot" in hdr
        assert "Hero @ s1-en (Alpha)" in hdr
        assert "Distribute Resources" in hdr
        assert "proxy" not in hdr

        sess_proxy = SimpleNamespace(
            username="Hero",
            mundo="2",
            servidor="de",
            word="Beta",
            _proxy_info={"set": True, "conf": {"https": "socks5://127.0.0.1:9050"}},
        )
        gui.set_active_session(sess_proxy)
        hdr_p = _format_header_bar("Settings")
        assert "Hero @ s2-de (Beta)" in hdr_p
        assert "proxy: socks5://127.0.0.1:9050" in hdr_p
        assert "Settings" in hdr_p
    finally:
        gui.set_active_session(prev)


# ---------------------------------------------------------------------------
# 2. tui_select (Interactive TTY + Non-TTY / predetermined_input)
# ---------------------------------------------------------------------------

def test_tui_select_interactive_navigation_digits_cancel_and_fullscreen():
    import prompt_toolkit.application as pt_app_mod
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    full_screens = []
    real_app = pt_app_mod.Application

    def _spy(*args, **kwargs):
        full_screens.append(kwargs.get("full_screen"))
        return real_app(*args, **kwargs)

    async def _run():
        assert await tui_select("Empty", []) is None

        with patch.object(pt_app_mod, "Application", side_effect=_spy):
            # 1) Down arrow + Enter selects falsy value 0 faithfully
            with create_pipe_input() as pi:
                pi.send_text("j\r")
                res = await asyncio.wait_for(
                    tui_select(
                        "Pick Mode",
                        [("first", "First"), (0, f"{bcolors.GREEN}Zero Value{bcolors.ENDC}")],
                        subtitle="Sub",
                        info=f"{bcolors.BLUE}Info line{bcolors.ENDC}",
                        input=pi,
                        output=DummyOutput(),
                    ),
                    timeout=3.0,
                )
                assert res == 0

            # 2) default_index + Enter
            with create_pipe_input() as pi:
                pi.send_text("\r")
                res = await asyncio.wait_for(
                    tui_select(
                        "Pick",
                        [("a", "A"), ("b", "B"), ("c", "C")],
                        default_index=2,
                        input=pi,
                        output=DummyOutput(),
                    ),
                    timeout=3.0,
                )
                assert res == "c"

            # 3) Multi-digit jump ("12" + Enter) on 15 choices
            many = [(i, f"Item {i}") for i in range(1, 16)]
            with create_pipe_input() as pi:
                pi.send_text("12\r")
                res = await asyncio.wait_for(
                    tui_select("Many", many, input=pi, output=DummyOutput()),
                    timeout=3.0,
                )
                assert res == 12

            # 4) Escape cancels -> None
            with create_pipe_input() as pi:
                pi.send_text("\x1b")
                res = await asyncio.wait_for(
                    tui_select("Cancelable", [("a", "A")], allow_cancel=True, input=pi, output=DummyOutput()),
                    timeout=3.0,
                )
                assert res is None

            # 5) Pressing '0' + Enter cancels -> None
            with create_pipe_input() as pi:
                pi.send_text("0\r")
                res = await asyncio.wait_for(
                    tui_select("Cancelable 0", [("a", "A"), ("b", "B")], allow_cancel=True, input=pi, output=DummyOutput()),
                    timeout=3.0,
                )
                assert res is None

            # 5b) Out-of-range digit ('9') followed by '0' + Enter still jumps to Cancel
            with create_pipe_input() as pi:
                pi.send_text("90\r")
                res = await asyncio.wait_for(
                    tui_select(
                        "Cancelable 90",
                        [("a", "A"), ("b", "B"), ("c", "C")],
                        allow_cancel=True,
                        input=pi,
                        output=DummyOutput(),
                    ),
                    timeout=3.0,
                )
                assert res is None

            # 6) allow_cancel=False ignores 'q' and 'Esc', selects on Enter
            with create_pipe_input() as pi:
                pi.send_text("q\x1b\r")
                res = await asyncio.wait_for(
                    tui_select("Required", [("only", "Only")], allow_cancel=False, input=pi, output=DummyOutput()),
                    timeout=3.0,
                )
                assert res == "only"

    asyncio.run(_run())
    assert full_screens == [True] * 7


def test_tui_select_non_tty_and_predetermined_input(monkeypatch):
    _set_non_tty(monkeypatch, pred=["2", 0])
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK on non-TTY")):
        async def _run():
            choices = [("alpha", "Alpha"), ("beta", "Beta")]
            assert await tui_select("Select", choices) == "beta"
            assert await tui_select("Select", choices, allow_cancel=True) is None

            monkeypatch.setattr("builtins.input", lambda _m="": "1")
            assert await tui_select("Select", choices, allow_cancel=False) == "alpha"

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. tui_multi_select (Interactive TTY + Non-TTY / predetermined_input)
# ---------------------------------------------------------------------------

def test_tui_multi_select_interactive_all_modes():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    async def _run():
        assert await tui_multi_select("Empty", []) == []

        # 1) require_one=False + immediate Enter -> []
        with create_pipe_input() as pi:
            pi.send_text("\r")
            res = await asyncio.wait_for(
                tui_multi_select(
                    "Ignore Cities",
                    [("c1", "Athens"), ("c2", "Sparta")],
                    require_one=False,
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert res == []

        # 2) require_one=True + immediate Enter -> selects cursor item
        with create_pipe_input() as pi:
            pi.send_text("j\r")
            res = await asyncio.wait_for(
                tui_multi_select(
                    "Pick World",
                    [("w1", "World 1"), ("w2", "World 2")],
                    require_one=True,
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert res == ["w2"]

        # 3) Space toggles items + pre-checked respected
        with create_pipe_input() as pi:
            # Item 0 starts pre-checked; untoggle it, move down to item 1, toggle it, move down to item 2, toggle it, Enter
            pi.send_text(" j j \r")
            res = await asyncio.wait_for(
                tui_multi_select(
                    "Toggle",
                    [("a", "A", True), ("b", "B", False), ("c", "C")],
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert res == ["b", "c"]

        # 4) 'a' toggles all on, 'a' again toggles all off
        with create_pipe_input() as pi:
            pi.send_text("a\r")
            res = await asyncio.wait_for(
                tui_multi_select(
                    "All",
                    [("a", "A"), ("b", "B"), ("c", "C")],
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert res == ["a", "b", "c"]

        with create_pipe_input() as pi:
            pi.send_text("aa\r")
            res = await asyncio.wait_for(
                tui_multi_select(
                    "None",
                    [("a", "A"), ("b", "B")],
                    require_one=False,
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert res == []

        # 5) Escape cancels -> None
        with create_pipe_input() as pi:
            pi.send_text("\x1b")
            res = await asyncio.wait_for(
                tui_multi_select("Cancel", [("a", "A")], input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res is None

    asyncio.run(_run())


def test_tui_multi_select_non_tty_fallback(monkeypatch):
    _set_non_tty(monkeypatch)
    answers = iter(["1, 3, 1", "all", "", "0", "none", ""])
    monkeypatch.setattr("builtins.input", lambda _m="": next(answers))

    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        async def _run():
            opts = [("a", "A"), ("b", "B"), ("c", "C")]
            assert await tui_multi_select("M", opts) == ["a", "c"]
            assert await tui_multi_select("M", opts) == ["a", "b", "c"]
            assert await tui_multi_select("M", opts, require_one=False) == []
            assert await tui_multi_select("M", opts, allow_cancel=True) is None
            assert await tui_multi_select("M", opts, require_one=False) == []
            # Empty with pre-checked returns pre-checked
            assert await tui_multi_select("M", [("x", "X", True), ("y", "Y", False)], require_one=False) == ["x"]

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. tui_confirm (Interactive TTY + Non-TTY)
# ---------------------------------------------------------------------------

def test_tui_confirm_interactive_and_non_tty(monkeypatch):
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    async def _run_tty():
        with create_pipe_input() as pi:
            pi.send_text("\r")
            assert await asyncio.wait_for(
                tui_confirm("Confirm", "Proceed?", default=True, input=pi, output=DummyOutput()),
                timeout=3.0,
            ) is True

        with create_pipe_input() as pi:
            pi.send_text("\r")
            assert await asyncio.wait_for(
                tui_confirm("Confirm", "Proceed?", default=False, input=pi, output=DummyOutput()),
                timeout=3.0,
            ) is False

        # Quick keys y / n
        with create_pipe_input() as pi:
            pi.send_text("n")
            assert await asyncio.wait_for(
                tui_confirm("Confirm", "Proceed?", default=True, input=pi, output=DummyOutput()),
                timeout=3.0,
            ) is False

        with create_pipe_input() as pi:
            pi.send_text("y")
            assert await asyncio.wait_for(
                tui_confirm("Confirm", "Proceed?", default=False, input=pi, output=DummyOutput()),
                timeout=3.0,
            ) is True

        # Switch with right arrow + Enter flips default True -> False
        with create_pipe_input() as pi:
            pi.send_text("\x1b[C\r")
            assert await asyncio.wait_for(
                tui_confirm("Confirm", "Switch me", default=True, input=pi, output=DummyOutput()),
                timeout=3.0,
            ) is False

        # Escape cancels -> None
        with create_pipe_input() as pi:
            pi.send_text("\x1b")
            assert await asyncio.wait_for(
                tui_confirm("Confirm", "Cancel me", allow_cancel=True, input=pi, output=DummyOutput()),
                timeout=3.0,
            ) is None

    asyncio.run(_run_tty())

    # Non-TTY fallback with predetermined_input & builtins.input
    _set_non_tty(monkeypatch, pred=["y", "n"])
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        async def _run_non_tty():
            assert await tui_confirm("T", "M", default=False) is True
            assert await tui_confirm("T", "M", default=True) is False
            monkeypatch.setattr("builtins.input", lambda _m="": "")
            assert await tui_confirm("T", "M", default=True) is True

        asyncio.run(_run_non_tty())


# ---------------------------------------------------------------------------
# 5. tui_input (Interactive TTY + Inline Validation + Non-TTY)
# ---------------------------------------------------------------------------

def test_tui_input_interactive_validation_password_and_cancel():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    async def _run():
        # 1) Default pre-filled value submitted directly
        with create_pipe_input() as pi:
            pi.send_text("\r")
            res = await asyncio.wait_for(
                tui_input("Interval", "Minutes", default=20, digit=True, min_val=3, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res == 20 and isinstance(res, int)

        # 2) Inline validation rejects non-digit & out-of-range without exiting, then accepts valid int!
        with create_pipe_input() as pi:
            # Type "abc" + Enter (rejected) -> 3 backspaces -> "2" + Enter (below min=5, rejected) -> backspace -> "15" + Enter (accepted!)
            pi.send_text("abc\r\x7f\x7f\x7f2\r\x7f15\r")
            res = await asyncio.wait_for(
                tui_input("Number", "Count", digit=True, min_val=5, max_val=50, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res == 15

        # 3) Negative min_val=-1 accepts -1
        with create_pipe_input() as pi:
            pi.send_text("-1\r")
            res = await asyncio.wait_for(
                tui_input("Limit", "Keep amount", digit=True, min_val=-1, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res == -1

        # 4) additional_values bypasses digit check
        with create_pipe_input() as pi:
            pi.send_text("all\r")
            res = await asyncio.wait_for(
                tui_input(
                    "Amount",
                    "Troops",
                    digit=True,
                    min_val=0,
                    max_val=100,
                    additional_values=["all", "half"],
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert res == "all"

        # 5) Password input + custom validator
        with create_pipe_input() as pi:
            # "123" fails len>=5 validator -> append "45" + Enter -> accepted
            pi.send_text("123\r45\r")
            res = await asyncio.wait_for(
                tui_input(
                    "Auth",
                    "Secret",
                    password=True,
                    validator=lambda v: None if len(v) >= 5 else "Too short",
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )
            assert res == "12345"

        # 6) Esc cancels -> None
        with create_pipe_input() as pi:
            pi.send_text("partial\x1b")
            res = await asyncio.wait_for(
                tui_input("Title", "Prompt", input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res is None

    asyncio.run(_run())


def test_tui_input_non_tty_and_predetermined_input(monkeypatch):
    _set_non_tty(monkeypatch, pred=["42", "all"])
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        async def _run():
            assert await tui_input("N", "Num", digit=True, min_val=1) == 42
            assert await tui_input("A", "Amt", digit=True, additional_values=["all"]) == "all"

            answers = iter(["nope", "100", "25"])
            monkeypatch.setattr("builtins.input", lambda _m="": next(answers))
            assert await tui_input("Bounded", "Val", digit=True, min_val=10, max_val=50) == 25

            monkeypatch.setattr("builtins.input", lambda _m="": "")
            assert await tui_input("Def", "Val", default=7, digit=True) == 7

            # Empty string in predetermined_input must apply non-empty default without falling through to input()
            monkeypatch.setattr(config, "predetermined_input", ["", ""])
            monkeypatch.setattr(
                "builtins.input",
                lambda _m="": (_ for _ in ()).throw(AssertionError("Must not fall through to builtins.input()")),
            )
            assert await tui_input("DefPred", "Minutes", default=20, digit=True, min_val=3) == 20
            assert await tui_input("DefPredZero", "Zero", default=0, digit=True, min_val=0) == 0

        asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. tui_form (All 5 Field Kinds + Inline Validation + Non-TTY)
# ---------------------------------------------------------------------------

def test_tui_form_interactive_all_field_kinds_validation_and_cancel():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    fields = [
        Field("name", "Name", kind="text", required=True, help_text="Enter a label"),
        Field("interval", "Interval", kind="int", default=10, min_val=5, max_val=60),
        Field("enabled", "Enabled", kind="bool", default=False),
        Field("mode", "Mode", kind="select", default="fast", choices=[("fast", "Fast"), ("safe", "Safe"), ("stealth", "Stealth")]),
        Field("secret", "Password", kind="password", allow_empty=True),
    ]

    async def _run():
        assert await tui_form("Empty", []) == {}

        # 1) Full happy path across all 5 fields using Enter/Space/Right/Ctrl+S
        with create_pipe_input() as pi:
            # Field 0 (text): type "Raid" + Enter -> moves to Field 1 (int, default "10")
            # Field 1 (int): append "5" -> wait, 105 > max_val=60! Instead backspace twice & type "25" + Enter -> moves to Field 2 (bool)
            # Field 2 (bool): Space toggles False->True + Enter -> moves to Field 3 (select, default "fast")
            # Field 3 (select): Right arrow cycles "fast"->"safe" + Enter -> moves to Field 4 (password)
            # Field 4 (password, last field): type "pw99" + Enter -> submits!
            pi.send_text("Raid\r\x7f\x7f25\r \r\x1b[C\rpw99\r")
            res = await asyncio.wait_for(
                tui_form("Configure Task", fields, subtitle="Sub", info="Info", input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res == {
                "name": "Raid",
                "interval": 25,
                "enabled": True,
                "mode": "safe",
                "secret": "pw99",
            }

        # 2) Inline validation failure preserves entered values in ALL fields and focuses invalid field!
        with create_pipe_input() as pi:
            # Leave Field 0 empty, Tab to Field 1, clear "10" and type "30", Tab to Field 2, press 'y', press Ctrl+S ->
            # Validation fails on Field 0 ("Name" required) and jumps focus back to Field 0 without losing interval=30 / enabled=True!
            # Type "Fixed" and press Ctrl+S -> succeeds with preserved values!
            pi.send_text("\t\x7f\x7f30\ty\x13Fixed\x13")
            res = await asyncio.wait_for(
                tui_form("Validate Form", fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res is not None
            assert res["name"] == "Fixed"
            assert res["interval"] == 30
            assert res["enabled"] is True
            assert res["mode"] == "fast"
            assert res["secret"] == ""

        # 3) Optional int field with allow_empty=True returns None when blank
        opt_fields = [
            Field("opt_num", "Optional Limit", kind="int", allow_empty=True),
        ]
        with create_pipe_input() as pi:
            pi.send_text("\r")
            res = await asyncio.wait_for(
                tui_form("Optional", opt_fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res == {"opt_num": None}

        # 4) Escape cancels -> None
        with create_pipe_input() as pi:
            pi.send_text("hello\x1b")
            res = await asyncio.wait_for(
                tui_form("Cancel", fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res is None

    asyncio.run(_run())


def test_tui_form_non_tty_fallback(monkeypatch):
    fields = [
        Field("x", "Coordinate X", kind="int", min_val=0, max_val=100, required=True),
        Field("y", "Coordinate Y", kind="int", min_val=0, max_val=100, required=True),
        Field("notify", "Notify", kind="bool", default=False),
        Field("ship", "Ship Type", kind="select", choices=[("trade", "Trade"), ("freight", "Freight")]),
        Field("note", "Note", kind="text", allow_empty=True),
    ]
    _set_non_tty(monkeypatch, pred=["45", "62", "y", "2", "hello"])
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        res = asyncio.run(tui_form("Coords Form", fields))
        assert res == {
            "x": 45,
            "y": 62,
            "notify": True,
            "ship": "freight",
            "note": "hello",
        }

        # Empty string in predetermined_input applies Field.default without blocking on builtins.input()
        default_fields = [
            Field("x", "X", kind="int", default=15, min_val=1),
            Field("label", "Label", kind="text", default="alpha"),
        ]
        _set_non_tty(monkeypatch, pred=["", ""])
        monkeypatch.setattr(
            "builtins.input",
            lambda _m="": (_ for _ in ()).throw(AssertionError("Must not fall through to builtins.input()")),
        )
        res_def = asyncio.run(tui_form("Defaults Form", default_fields))
        assert res_def == {"x": 15, "label": "alpha"}


# ---------------------------------------------------------------------------
# 7. tui_view, tui_message, tui_enter (Interactive TTY + Non-TTY)
# ---------------------------------------------------------------------------

def test_tui_view_and_message_interactive_and_non_tty(monkeypatch, capsys):
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    ansi_text = "\n".join(
        f"{bcolors.GREEN}Row {i}{bcolors.ENDC}: {bcolors.BLUE}info{bcolors.ENDC} {bcolors.RED}alert{bcolors.ENDC}"
        for i in range(1, 40)
    )

    async def _run_tty():
        # Scroll down, page down, end, home, close with q
        with create_pipe_input() as pi:
            pi.send_text("jj Ggq")
            await asyncio.wait_for(
                tui_view("Status View", ansi_text, subtitle="39 rows", input=pi, output=DummyOutput()),
                timeout=3.0,
            )

        # tui_message across all 4 levels with wait_enter=True
        for lvl in ("info", "success", "warning", "error"):
            with create_pipe_input() as pi:
                pi.send_text("\r")
                await asyncio.wait_for(
                    tui_message(
                        f"Title {lvl}",
                        f"{bcolors.STONE}Body for {lvl}{bcolors.ENDC}",
                        level=lvl,
                        wait_enter=True,
                        input=pi,
                        output=DummyOutput(),
                    ),
                    timeout=3.0,
                )

        # tui_message with wait_enter=False exits automatically without hanging or error
        with create_pipe_input() as pi:
            await asyncio.wait_for(
                tui_message(
                    "Loading",
                    "Fetching data...",
                    level="info",
                    wait_enter=False,
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )

    asyncio.run(_run_tty())

    # Non-TTY fallback
    fake_out = _FakeStream(False)
    monkeypatch.setattr(config, "has_params", False)
    monkeypatch.setattr(config, "predetermined_input", [])
    monkeypatch.setattr(sys, "stdin", _FakeStream(False))
    monkeypatch.setattr(sys, "stdout", fake_out)
    enter_calls = []
    monkeypatch.setattr("builtins.input", lambda _m="": enter_calls.append(_m) or "")
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        async def _run_non_tty():
            await tui_view("Report", "Line 1\nLine 2")
            await tui_message("Done", "All set", level="success", wait_enter=True)
            await tui_message("NoPause", "Transient", wait_enter=False)
            await tui_enter()

        asyncio.run(_run_non_tty())

    out = fake_out.getvalue()
    assert "Line 1" in out
    assert "All set" in out
    assert "Transient" in out
    assert len(enter_calls) == 3  # tui_view + tui_message(wait_enter=True) + tui_enter


def test_all_seven_components_enforce_full_screen_true():
    """Every interactive prompt_toolkit component must pass full_screen=True."""
    import prompt_toolkit.application as pt_app_mod
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    seen_flags = []
    real_app = pt_app_mod.Application

    def _spy(*args, **kwargs):
        seen_flags.append(kwargs.get("full_screen"))
        return real_app(*args, **kwargs)

    async def _run():
        with patch.object(pt_app_mod, "Application", side_effect=_spy):
            with create_pipe_input() as pi:
                pi.send_text("\r")
                await tui_select("S", [("a", "A")], input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("\r")
                await tui_multi_select("MS", [("a", "A")], input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("y")
                await tui_confirm("C", "Sure?", input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("hi\r")
                await tui_input("I", "Val", input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("ok\r")
                await tui_form("F", [Field("k", "K")], input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("q")
                await tui_view("V", "Body", input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("\r")
                await tui_message("M", "Body", input=pi, output=DummyOutput())

    asyncio.run(_run())
    assert seen_flags == [True] * 7


def test_tui_form_cancel_button_and_backward_navigation():
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    fields = [
        Field("a", "A", kind="text", default="init"),
        Field("b", "B", kind="select", default="two", choices=[("one", "One"), ("two", "Two"), ("three", "Three")]),
    ]

    async def _run():
        # Tab -> Field 1 (select), Left arrow cycles "two" -> "one", Tab -> Submit, Enter -> submits
        with create_pipe_input() as pi:
            pi.send_text("\t\x1b[D\t\r")
            res = await asyncio.wait_for(
                tui_form("Form", fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res == {"a": "init", "b": "one"}

        # Tab -> Field 1, Tab -> Submit, Right -> Cancel, Enter -> None
        with create_pipe_input() as pi:
            pi.send_text("\t\t\x1b[C\r")
            res = await asyncio.wait_for(
                tui_form("Form Cancel Btn", fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res is None

        # Ctrl+C cancels -> None
        with create_pipe_input() as pi:
            pi.send_text("\x03")
            res = await asyncio.wait_for(
                tui_form("Form Ctrl+C", fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 8. pedirInfo.py upgraded city pickers (TTY + Non-TTY + untouched read())
# ---------------------------------------------------------------------------

def test_pedirinfo_choose_city_tty_and_cancel_semantics():
    pedirInfo.clear_city_cache()
    html_cities = _make_city_html(
        '{\\"city_101\\":{\\"id\\":\\"101\\",\\"name\\":\\"Athens\\",\\"coords\\":\\"[10:10]\\",\\"tradegood\\":\\"1\\",\\"relationship\\":\\"ownCity\\"},'
        '\\"city_102\\":{\\"id\\":\\"102\\",\\"name\\":\\"Sparta\\",\\"coords\\":\\"[10:11]\\",\\"tradegood\\":\\"2\\",\\"relationship\\":\\"ownCity\\"}'
    )
    sess = MagicMock(mail="u@e.com", username="Hero", mundo="1", servidor="en", padre=True)
    sess.get = AsyncMock(side_effect=lambda url="": html_cities if url == "" else f"CITY:{url}")

    async def _run():
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_select", new_callable=AsyncMock) as mock_sel,
            patch.object(pedirInfo, "getCity", side_effect=lambda h: {"city_html": h}),
        ):
            # Pick city 102
            mock_sel.return_value = "102"
            city = await pedirInfo.chooseCity(sess, title="Pick Source")
            assert city == {"city_html": "CITY:view=city&cityId=102"}
            args, kwargs = mock_sel.await_args
            assert args[0] == "Pick Source"
            labels = [lbl for _v, lbl in args[1]]
            assert any("Athens" in l and "(W)" in l and "[10:10]" in l for l in labels)
            assert any("Sparta" in l and "(M)" in l and "[10:11]" in l for l in labels)

            # Cancel with allow_none=False -> KeyboardInterrupt (backwards-compat!)
            mock_sel.return_value = None
            with pytest.raises(KeyboardInterrupt):
                await pedirInfo.chooseCity(sess)

            # Cancel with allow_none=True -> None
            assert await pedirInfo.chooseCity(sess, allow_none=True) is None

            # foreign=True delegates to chooseForeignCity when "__foreign__" picked
            mock_sel.return_value = "__foreign__"
            with patch.object(
                pedirInfo, "chooseForeignCity", new_callable=AsyncMock, return_value={"cityName": "Troy"}
            ) as mock_fc:
                f_city = await pedirInfo.chooseCity(sess, foreign=True, title="Dest", allow_none=True)
                assert f_city == {"cityName": "Troy"}
                mock_fc.assert_awaited_once_with(sess, title="Dest", allow_none=True)

    try:
        asyncio.run(_run())
    finally:
        pedirInfo.clear_city_cache()


def test_pedirinfo_read_remains_untouched_and_compatible(monkeypatch):
    monkeypatch.setattr(config, "predetermined_input", [5])
    assert pedirInfo.read(min=1, max=10, digit=True) == 5

    answers = iter(["bad", "7"])
    monkeypatch.setattr("builtins.input", lambda _m="": next(answers))
    assert pedirInfo.read(min=1, max=10, digit=True) == 7


def test_pedirinfo_choose_foreign_city_tty():
    world_html = "var x; jsonData = '{\"data\":{\"42\":{\"55\":[\"999\"]}}}';"
    island_obj = {
        "id": "999",
        "cities": [
            {"type": "city", "state": "", "Name": "Hero", "name": "MyOwn"},
            {"type": "city", "state": "", "Name": "Rival", "name": "Troy"},
        ],
    }
    sess = MagicMock(mail="u@e.com", username="Hero", mundo="1", servidor="en", padre=True)
    sess.get = AsyncMock(side_effect=lambda url="": world_html if "worldmap_iso" in url else "ISLAND_HTML")

    async def _run():
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_form", new_callable=AsyncMock, return_value={"x": 42, "y": 55}),
            patch("ikabot.helpers.tui.components.tui_select", new_callable=AsyncMock, side_effect=lambda _t, ch, **_k: ch[0][0]),
            patch.object(pedirInfo, "getIsland", return_value=island_obj),
        ):
            picked = await pedirInfo.chooseForeignCity(sess)
            assert picked["cityName"] == "Troy"
            assert picked["islandId"] == "999"
            assert picked["isOwnCity"] is False

        # Cancel on form
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_form", new_callable=AsyncMock, return_value=None),
        ):
            with pytest.raises(KeyboardInterrupt):
                await pedirInfo.chooseForeignCity(sess)
            assert await pedirInfo.chooseForeignCity(sess, allow_none=True) is None

    asyncio.run(_run())


def test_pedirinfo_ignore_cities_tty_and_non_tty(monkeypatch):
    pedirInfo.clear_city_cache()
    html_cities = _make_city_html(
        '{\\"city_101\\":{\\"id\\":\\"101\\",\\"name\\":\\"Athens\\",\\"coords\\":\\"[10:10]\\",\\"tradegood\\":1,\\"relationship\\":\\"ownCity\\"},'
        '\\"city_102\\":{\\"id\\":\\"102\\",\\"name\\":\\"Sparta\\",\\"coords\\":\\"[10:11]\\",\\"tradegood\\":2,\\"relationship\\":\\"ownCity\\"},'
        '\\"city_103\\":{\\"id\\":\\"103\\",\\"name\\":\\"Corinth\\",\\"coords\\":\\"[10:12]\\",\\"tradegood\\":3,\\"relationship\\":\\"ownCity\\"}'
    )
    sess = MagicMock(mail="u@e.com", username="Hero", mundo="1", servidor="en", padre=True)
    sess.get = AsyncMock(return_value=html_cities)

    async def _run():
        # TTY: ignoring Sparta ("102") returns Athens & Corinth (exact existing semantics!)
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_multi_select", new_callable=AsyncMock) as mock_ms,
        ):
            mock_ms.return_value = ["102"]
            rem_ids, rem_cities = await pedirInfo.ignoreCities(sess, msg="Pick sources")
            assert rem_ids == ["101", "103"]
            assert set(rem_cities.keys()) == {"101", "103"}
            assert mock_ms.await_args.kwargs["require_one"] is False

            # Ignoring 0 cities keeps ALL cities
            mock_ms.return_value = []
            rem_ids2, rem_cities2 = await pedirInfo.ignoreCities(sess)
            assert rem_ids2 == ["101", "102", "103"]
            assert set(rem_cities2.keys()) == {"101", "102", "103"}

            # Cancel respects allow_none
            mock_ms.return_value = None
            with pytest.raises(KeyboardInterrupt):
                await pedirInfo.ignoreCities(sess)
            assert await pedirInfo.ignoreCities(sess, allow_none=True) is None

        # Non-TTY fallback preserves exact legacy loop (select 2 -> ignores Sparta, then 0 -> continue)
        _set_non_tty(monkeypatch, pred=[2, 0])
        with patch.object(pedirInfo, "banner", lambda *_a, **_k: None):
            rem_ids_nt, rem_cities_nt = await pedirInfo.ignoreCities(sess)
            assert rem_ids_nt == ["101", "103"]
            assert set(rem_cities_nt.keys()) == {"101", "103"}

    try:
        asyncio.run(_run())
    finally:
        pedirInfo.clear_city_cache()


# ---------------------------------------------------------------------------
# 9. botComm.py upgraded updateDiscordData / updateTelegramData / checkTelegramData
# ---------------------------------------------------------------------------

def test_botcomm_discord_and_telegram_tty_and_non_tty(monkeypatch):
    stored = {}
    sess = MagicMock(servidor="en", word="Alpha", username="Hero", padre=True)
    sess.getSessionData = AsyncMock(side_effect=lambda: {"shared": dict(stored)})

    async def _set_data(data, shared=False):
        stored.update(data)

    sess.setSessionData = AsyncMock(side_effect=_set_data)

    async def _run():
        # 1) updateDiscordData TTY happy path
        ev = threading.Event()
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_input", new_callable=AsyncMock, return_value="https://discord.example/hook"),
            patch("ikabot.helpers.tui.components.tui_message", new_callable=AsyncMock) as mock_msg,
            patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, return_value=MagicMock()),
        ):
            ok = await botComm.updateDiscordData(sess, event=ev)
            assert ok is True
            assert ev.is_set()
            assert stored["discord"]["webhookUrl"] == "https://discord.example/hook"
            assert mock_msg.await_args.kwargs["level"] == "success"

        # 2) updateDiscordData TTY cancel -> False, and post error -> warning
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_input", new_callable=AsyncMock, return_value=None),
        ):
            assert await botComm.updateDiscordData(sess) is False

        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_input", new_callable=AsyncMock, return_value="https://discord.example/bad"),
            patch("ikabot.helpers.tui.components.tui_message", new_callable=AsyncMock) as mock_warn,
            patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, side_effect=RuntimeError("boom")),
        ):
            assert await botComm.updateDiscordData(sess) is True
            assert mock_warn.await_args.kwargs["level"] == "warning"

        # 2b) updateTelegramData TTY invalid token & cancel
        async def _fake_bad_tg_get(self, url, **_kw):
            resp = MagicMock()
            resp.json.return_value = {"ok": False}
            return resp

        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_input", new_callable=AsyncMock, return_value=None),
        ):
            assert await botComm.updateTelegramData(sess) is False

        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_input", new_callable=AsyncMock, return_value="bad:tok"),
            patch("ikabot.helpers.tui.components.tui_message", new_callable=AsyncMock) as mock_err,
            patch.object(httpx.AsyncClient, "get", _fake_bad_tg_get),
        ):
            assert await botComm.updateTelegramData(sess) is False
            assert mock_err.await_args.kwargs["level"] == "error"

        # 2c) updateTelegramData redacts botToken from httpx exception messages
        secret_token = "99999:SUPER_SECRET_TOKEN"
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_input", new_callable=AsyncMock, return_value=secret_token),
            patch("ikabot.helpers.tui.components.tui_message", new_callable=AsyncMock) as mock_err,
            patch.object(
                httpx.AsyncClient,
                "get",
                new_callable=AsyncMock,
                side_effect=httpx.ConnectError(
                    f"Connect failed for https://api.telegram.org/bot{secret_token}/getUpdates"
                ),
            ),
        ):
            assert await botComm.updateTelegramData(sess) is False
            err_body = mock_err.await_args.args[1]
            assert secret_token not in err_body
            assert "<botToken>" in err_body

        # 3) updateTelegramData TTY happy path (with one retry before command arrives)
        stored.clear()
        poll_count = {"n": 0}

        async def _fake_tg_get(self, url, **_kw):
            resp = MagicMock()
            if "getMe" in str(url):
                resp.json.return_value = {"ok": True, "result": {"username": "MyIkaBot"}}
                return resp
            if "getUpdates" in str(url):
                poll_count["n"] += 1
                if poll_count["n"] <= 2:
                    resp.json.return_value = {"ok": True, "result": []}
                else:
                    resp.json.return_value = {
                        "ok": True,
                        "result": [{"message": {"text": "/ikabot 0042", "chat": {"id": 777888}}}],
                    }
                return resp
            resp.json.return_value = {"ok": True}
            return resp

        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_input", new_callable=AsyncMock, return_value="12345:SECRET"),
            patch("ikabot.helpers.tui.components.tui_confirm", new_callable=AsyncMock, side_effect=[True, True]) as mock_conf,
            patch("ikabot.helpers.tui.components.tui_message", new_callable=AsyncMock) as mock_msg,
            patch.object(botComm.random, "randint", return_value=42),
            patch.object(httpx.AsyncClient, "get", _fake_tg_get),
        ):
            ok = await botComm.updateTelegramData(sess)
            assert ok is True
            assert mock_conf.await_count == 2
            assert stored["telegram"] == {"botToken": "12345:SECRET", "chatId": "777888"}
            assert mock_msg.await_args.kwargs["level"] == "success"

        # 4) checkTelegramData TTY declines setup
        stored.clear()
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_confirm", new_callable=AsyncMock, return_value=False),
        ):
            assert await botComm.checkTelegramData(sess) is False

        # 5) Non-TTY predetermined_input fallback for updateDiscordData
        stored.clear()
        _set_non_tty(monkeypatch)
        with (
            patch.object(botComm, "banner", lambda *_a, **_k: None),
            patch.object(botComm, "enter", lambda *_a, **_k: None),
            patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock, return_value=MagicMock()),
            patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")),
        ):
            ok = await botComm.updateDiscordData(
                sess, predetermined_input=["https://discord.example/non-tty"]
            )
            assert ok is True
            assert stored["discord"]["webhookUrl"] == "https://discord.example/non-tty"

    asyncio.run(_run())


def test_selection_highlight_style_soft_grey_everywhere():
    """Selection and focused toggle styles must use a dark grey highlight with
    noreverse so colored ANSI text never flips into neon backgrounds, and the
    status bar must be unbold white text on a darker blue background."""
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from prompt_toolkit.styles import Style, default_ui_style, merge_styles
    import prompt_toolkit.application as pt_app_mod

    assert TUI_STYLE["selected"] == "bg:#222222 fg:#d0d0d0 noreverse"
    assert TUI_STYLE["toggle.focused"] == TUI_STYLE["selected"]
    assert "noreverse" in TUI_STYLE["selected"]
    assert "noreverse" in TUI_STYLE["toggle.focused"]

    merged = merge_styles([default_ui_style(), Style.from_dict(TUI_STYLE)])
    for cls in ("class:selected", "class:selected ansibrightgreen", "class:selected ansibrightred"):
        attrs = merged.get_attrs_for_style_str(cls)
        assert attrs.reverse is False
        assert attrs.bgcolor == "222222"
    assert merged.get_attrs_for_style_str("class:selected ansibrightgreen").color == "ansibrightgreen"
    assert merged.get_attrs_for_style_str("class:selected ansibrightred").color == "ansibrightred"

    status_attrs = merged.get_attrs_for_style_str("class:status")
    assert status_attrs.bold is False
    assert status_attrs.bgcolor == "002b44"
    assert status_attrs.color == "ffffff"

    # Verify tui_input and tui_form bound input box widths (never full-terminal stretch)
    captured_apps = []
    real_app = pt_app_mod.Application

    def _spy(*args, **kwargs):
        app = real_app(*args, **kwargs)
        captured_apps.append(app)
        return app

    async def _check_widths():
        with patch.object(pt_app_mod, "Application", side_effect=_spy):
            with create_pipe_input() as pi:
                pi.send_text("1\r")
                await tui_input("Num", "Count", digit=True, input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("hi\r")
                await tui_input("Txt", "Name", input=pi, output=DummyOutput())
            with create_pipe_input() as pi:
                pi.send_text("\x13")
                await tui_form(
                    "Form",
                    [
                        Field("n", "Count", kind="int", default=5),
                        Field("t", "Name", kind="text", default="abc"),
                    ],
                    input=pi,
                    output=DummyOutput(),
                )

    asyncio.run(_check_widths())

    def _walk_windows(container):
        out = []
        if hasattr(container, "content") and hasattr(container, "width"):
            out.append(container)
        for attr in ("children", "content"):
            sub = getattr(container, attr, None)
            if isinstance(sub, list):
                for item in sub:
                    out.extend(_walk_windows(item))
            elif sub is not None and not hasattr(sub, "document"):
                out.extend(_walk_windows(sub))
        return out

    from prompt_toolkit.layout.controls import BufferControl

    def _buf_widths(app):
        res = []
        for w in _walk_windows(app.layout.container):
            if isinstance(getattr(w, "content", None), BufferControl):
                res.append(w.width)
        return res

    num_w = _buf_widths(captured_apps[0])
    assert len(num_w) == 1 and num_w[0].max is not None and num_w[0].max <= 20
    txt_w = _buf_widths(captured_apps[1])
    assert len(txt_w) == 1 and txt_w[0].max is not None and txt_w[0].max <= 56
    form_w = _buf_widths(captured_apps[2])
    assert len(form_w) == 2
    assert form_w[0].max is not None and form_w[0].max <= 20
    assert form_w[1].max is not None and form_w[1].max <= 56


def test_tui_screen_session_keeps_single_alternate_screen_across_screens():
    """Consecutive full-screen components inside tui_screen_session() must enter
    alternate screen once, never quit it between screens or loading renders, and
    quit it once when leaving the session."""
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from ikabot.helpers.tui import get_tui_output, render_tui_loading, tui_screen_session

    calls = []

    class _SpyOutput(DummyOutput):
        def enter_alternate_screen(self):
            calls.append("enter_alt")

        def quit_alternate_screen(self):
            calls.append("quit_alt")

        def write(self, data):
            calls.append(("write", data))

        def write_raw(self, data):
            calls.append(("write_raw", data))

    spy = _SpyOutput()

    async def _run():
        assert get_tui_output() is None
        with tui_screen_session(output=spy) as active:
            assert active is not None
            assert get_tui_output() is active
            assert calls.count("enter_alt") == 1
            assert calls.count("quit_alt") == 0

            with create_pipe_input() as pi:
                pi.send_text("\r")
                picked = await tui_select("First", [("a", "Alpha")], input=pi)
                assert picked == "a"

            render_tui_loading("autoPirate", "Starting autoPirate...")
            assert calls.count("enter_alt") == 1
            assert calls.count("quit_alt") == 0

            with create_pipe_input() as pi:
                pi.send_text("\r")
                await tui_message("Auto Pirate", "YARR!", level="success", input=pi)

            assert calls.count("enter_alt") == 1
            assert calls.count("quit_alt") == 0

        assert get_tui_output() is None
        assert calls.count("enter_alt") == 1
        assert calls.count("quit_alt") == 1

    asyncio.run(_run())


def test_tui_screen_session_and_loading_are_lazy_on_non_tty():
    """Calling tui_screen_session() + render_tui_loading() on non-TTY must be a
    no-op and must never import prompt_toolkit."""
    code = (
        "import sys; "
        "from ikabot.helpers.tui import tui_screen_session, render_tui_loading; "
        "exec('with tui_screen_session() as out:\\n assert out is None\\n render_tui_loading(\"T\", \"M\")'); "
        "assert 'prompt_toolkit' not in sys.modules, [k for k in sys.modules if 'prompt_toolkit' in k]"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr + res.stdout


# ---------------------------------------------------------------------------
# 10. Upgraded Dynamic tui_form (visible_when, multi_select, choices_fn,
#     indent, section, info_fn, scrolling) & pedirInfo.format_city_choices
# ---------------------------------------------------------------------------

class _Vt100ScreenCapture:
    """Captures exact 2D rendered frames (text + cell styles) on a real Vt100_Output."""

    def __init__(self, rows: int = 24, columns: int = 80):
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.output.vt100 import Vt100_Output

        self.rows = rows
        self.columns = columns
        self.raw_buf = io.StringIO()
        self.output = Vt100_Output(
            self.raw_buf, get_size=lambda: Size(rows=rows, columns=columns)
        )
        self.last_screen = None

    def attach(self):
        import prompt_toolkit.application as pt_app_mod

        real_app = pt_app_mod.Application
        cap = self

        def _spy(*args, **kwargs):
            app = real_app(*args, **kwargs)

            def _on_render(a):
                cap.last_screen = a.renderer.last_rendered_screen

            app.after_render += _on_render
            return app

        return patch.object(pt_app_mod, "Application", side_effect=_spy)

    def lines(self):
        screen = self.last_screen
        if screen is None:
            return []
        return [
            "".join(screen.data_buffer[y][x].char for x in range(self.columns)).rstrip()
            for y in range(self.rows)
        ]

    def text(self):
        return "\n".join(self.lines())

    def style_of(self, needle: str):
        screen = self.last_screen
        if screen is None:
            return None
        for y in range(self.rows):
            row = screen.data_buffer[y]
            line = "".join(row[x].char for x in range(self.columns))
            pos = line.find(needle)
            if pos != -1:
                return row[pos].style
        return None


async def _wait_for_screen(cap: _Vt100ScreenCapture, predicate, timeout: float = 1.5):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if cap.last_screen is not None and predicate(cap):
            return True
        await asyncio.sleep(0.015)
    return bool(cap.last_screen is not None and predicate(cap))


def test_tui_form_visible_when_dynamic_tty_and_non_tty(monkeypatch):
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    fields = [
        Field("enable", "Enable Extra", kind="bool", default=False),
        Field(
            "secret_code",
            "Secret Code",
            kind="text",
            default="def_code",
            required=True,
            indent=2,
            visible_when=lambda v: v["enable"],
        ),
        Field(
            "limit",
            "Limit",
            kind="int",
            default=50,
            min_val=10,
            indent=2,
            visible_when=lambda v: v["enable"],
        ),
        Field(
            "opt_empty_int",
            "Empty Int",
            kind="int",
            default="",
            indent=2,
            visible_when=lambda v: v["enable"],
        ),
        Field(
            "hidden_multi",
            "Hidden Multi",
            kind="multi_select",
            default=["a"],
            choices=[("a", "Alpha"), ("b", "Beta")],
            require_one=True,
            indent=2,
            visible_when=lambda v: v["enable"],
        ),
        Field(
            "hidden_bool",
            "Hidden Bool",
            kind="bool",
            default=True,
            indent=2,
            visible_when=lambda v: v["enable"],
        ),
        Field("note", "Note", kind="text", default="ok"),
    ]

    expected_hidden_result = {
        "enable": False,
        "secret_code": "def_code",
        "limit": 50,
        "opt_empty_int": None,
        "hidden_multi": ["a"],
        "hidden_bool": True,
        "note": "ok",
    }

    async def _run_tty():
        # 1) Hidden fields are omitted from rendered UI, skipped by Down arrow,
        #    do not fail required/require_one validation, and return normalized defaults.
        cap = _Vt100ScreenCapture(24, 80)
        with cap.attach(), create_pipe_input() as pi:
            async def _drive_hidden():
                try:
                    assert await _wait_for_screen(cap, lambda c: "Enable Extra" in c.text())
                    screen_txt = cap.text()
                    assert "Note" in screen_txt
                    assert "Secret Code" not in screen_txt
                    assert "Hidden Multi" not in screen_txt
                    # Down skips all 5 hidden fields straight to Note; append "!" and Enter submits!
                    pi.send_text("\x1b[B!\r")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver = asyncio.create_task(_drive_hidden())
            res = await asyncio.wait_for(
                tui_form("Conditional Form", fields, input=pi, output=cap.output),
                timeout=3.0,
            )
            await driver
            assert res == {**expected_hidden_result, "note": "ok!"}

        # 2) Toggling bool with Space immediately reveals conditional fields on the same screen!
        cap2 = _Vt100ScreenCapture(24, 80)
        with cap2.attach(), create_pipe_input() as pi:
            async def _drive_reveal():
                try:
                    assert await _wait_for_screen(cap2, lambda c: "Enable Extra" in c.text())
                    assert "Secret Code" not in cap2.text()
                    # Toggle enable -> True
                    pi.send_text(" ")
                    assert await _wait_for_screen(cap2, lambda c: "Secret Code" in c.text())
                    revealed = cap2.text()
                    assert "Limit" in revealed
                    assert "Hidden Multi" in revealed
                    assert "   Secret Code*:" in revealed
                    # Down -> Secret Code (replace "def_code" with "XYZ")
                    # Enter -> Limit (replace "50" with "25")
                    # Enter -> Empty Int (type "7")
                    # Enter -> Hidden Multi (Space untoggles "a", Down toggles "b", Enter -> Hidden Bool)
                    # Space toggles Hidden Bool True->False, Enter -> Note, Enter -> submits!
                    pi.send_text(
                        "\x1b[B"
                        + "\x7f" * 8
                        + "XYZ\r"
                        + "\x7f\x7f25\r"
                        + "7\r"
                        + " \x1b[B \r"
                        + " \r"
                        + "\r"
                    )
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver2 = asyncio.create_task(_drive_reveal())
            res2 = await asyncio.wait_for(
                tui_form("Reveal Form", fields, input=pi, output=cap2.output),
                timeout=3.0,
            )
            await driver2
            assert res2 == {
                "enable": True,
                "secret_code": "XYZ",
                "limit": 25,
                "opt_empty_int": 7,
                "hidden_multi": ["b"],
                "hidden_bool": False,
                "note": "ok",
            }

        # 3) Reveal -> clear required field -> hide again -> hidden required field does NOT block submit
        with create_pipe_input() as pi:
            # Space (enable=True) -> Down (Secret Code) -> clear default -> Up (enable) -> Space (enable=False) -> Ctrl+S
            pi.send_text(" \x1b[B" + "\x7f" * 8 + "\x1b[A \x13")
            res3 = await asyncio.wait_for(
                tui_form("Rehide Form", fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res3 == expected_hidden_result

        # 4) First field initially hidden -> focus starts on first visible field
        first_hidden = [
            Field("h0", "Hidden First", kind="text", default="d0", required=True, visible_when=lambda _v: False),
            Field("v1", "Visible Second", kind="text", default="init"),
        ]
        with create_pipe_input() as pi:
            pi.send_text("_ok\r")
            res4 = await asyncio.wait_for(
                tui_form("First Hidden", first_hidden, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res4 == {"h0": "d0", "v1": "init_ok"}

        # 5) All fields hidden -> starts focused on Submit button, Enter submits normalized defaults
        all_hidden = [
            Field("a", "A", kind="int", default=5, visible_when=lambda _v: False),
            Field("b", "B", kind="multi_select", visible_when=lambda _v: False),
        ]
        with create_pipe_input() as pi:
            pi.send_text("\r")
            res5 = await asyncio.wait_for(
                tui_form("All Hidden", all_hidden, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res5 == {"a": 5, "b": []}

        # 6) Focused field becoming hidden dynamically auto-moves focus to nearest visible field
        self_hide = [
            Field("vanish", "Vanish", kind="bool", default=False, visible_when=lambda v: not v["vanish"]),
            Field("stay", "Stay", kind="text", default="here"),
        ]
        with create_pipe_input() as pi:
            # Space sets vanish=True -> vanish hides itself -> focus moves to Stay -> type "!" + Enter submits
            pi.send_text(" !\r")
            res6 = await asyncio.wait_for(
                tui_form("Self Hide", self_hide, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res6 == {"vanish": False, "stay": "here!"}

    asyncio.run(_run_tty())

    # 7) Non-TTY fallback: skips hidden fields and returns IDENTICAL keys & defaults
    _set_non_tty(monkeypatch, pred=["n", "ok"])
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        res_nt_hidden = asyncio.run(tui_form("Non-TTY Hidden", fields))
        assert res_nt_hidden == expected_hidden_result
        assert config.predetermined_input == []

        # Non-TTY with enable=True prompts revealed fields cleanly
        _set_non_tty(monkeypatch, pred=["y", "XYZ", "25", "7", "2", "n", "done"])
        res_nt_shown = asyncio.run(tui_form("Non-TTY Shown", fields))
        assert res_nt_shown == {
            "enable": True,
            "secret_code": "XYZ",
            "limit": 25,
            "opt_empty_int": 7,
            "hidden_multi": ["b"],
            "hidden_bool": False,
            "note": "done",
        }


def test_tui_form_multi_select_inline_tty_and_non_tty(monkeypatch):
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    city_opts = [("101", "Athens"), ("102", "Sparta"), ("103", "Corinth")]
    fields = [
        Field("before", "Before", kind="text", default="pre"),
        Field(
            "cities",
            "Origin Cities",
            kind="multi_select",
            choices=city_opts,
            require_one=True,
            help_text="Pick at least one city",
        ),
        Field("after", "After", kind="text", default="post"),
    ]

    async def _run_tty():
        # 1) require_one=True rejects empty with inline error, then Up/Down stepping +
        #    Space toggle + moving Up past option 0 + moving Down past last option works!
        cap = _Vt100ScreenCapture(24, 80)
        with cap.attach(), create_pipe_input() as pi:
            async def _drive():
                try:
                    assert await _wait_for_screen(cap, lambda c: "Origin Cities" in c.text())
                    init_txt = cap.text()
                    assert "(0/3 selected)" in init_txt
                    assert "[ ] Athens" in init_txt
                    assert "[ ] Sparta" in init_txt
                    assert "[ ] Corinth" in init_txt

                    # Ctrl+S with 0 selected -> inline error + focuses Origin Cities (option 0 highlighted)!
                    pi.send_text("\x13")
                    assert await _wait_for_screen(
                        cap, lambda c: "Select at least one option." in c.text()
                    )
                    # Highlighted option row uses class:selected
                    assert "selected" in (cap.style_of("Athens") or "")

                    # Currently on cities option 0 (Athens):
                    # Down -> option 1 (Sparta) -> Down -> option 2 (Corinth) -> Space (check Corinth)
                    # Up -> option 1 -> Up -> option 0 -> Space (check Athens)
                    pi.send_text("\x1b[B\x1b[B \x1b[A\x1b[A ")
                    assert await _wait_for_screen(cap, lambda c: "(2/3 selected)" in c.text())
                    checked_txt = cap.text()
                    assert "[x] Athens" in checked_txt
                    assert "[x] Corinth" in checked_txt

                    # Up past option 0 -> steps to Before! Append "1"
                    # Down -> re-enters cities at option 0 -> Down x3 past option 2 -> steps to After! Append "2"
                    # Enter on After (last visible field) -> submits!
                    pi.send_text("\x1b[A1\x1b[B\x1b[B\x1b[B\x1b[B2\r")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver = asyncio.create_task(_drive())
            res = await asyncio.wait_for(
                tui_form("Multi Inline", fields, input=pi, output=cap.output),
                timeout=3.0,
            )
            await driver
            assert res == {
                "before": "pre1",
                "cities": ["101", "103"],
                "after": "post2",
            }

        # 2) 'a' toggles all on / all off, Tab & Shift+Tab jump cleanly as a whole
        with create_pipe_input() as pi:
            # Tab to cities -> 'a' selects all 3 -> Tab jumps straight to After ->
            # Shift+Tab jumps back to cities -> 'a' deselects all -> 'a' selects all ->
            # Space untoggles option 0 (Athens) -> Ctrl+S submits ["102", "103"]!
            pi.send_text("\ta\t\x1b[Zaa \x13")
            res2 = await asyncio.wait_for(
                tui_form("Multi All/Tab", fields, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res2 == {
                "before": "pre",
                "cities": ["102", "103"],
                "after": "post",
            }

        # 3) multi_select as last field: Down past last option steps to Submit button,
        #    Up from Submit re-enters multi_select at its LAST option!
        last_ms = [
            Field("cities", "Cities", kind="multi_select", choices=city_opts, require_one=False),
        ]
        with create_pipe_input() as pi:
            # Down x3 (opt 0 -> 1 -> 2 -> Submit) -> Up (back to opt 2 Corinth) ->
            # Space (check Corinth) -> Down (Submit) -> Enter (submits!)
            pi.send_text("\x1b[B\x1b[B\x1b[B\x1b[A \x1b[B\r")
            res3 = await asyncio.wait_for(
                tui_form("Multi Last", last_ms, input=pi, output=DummyOutput()),
                timeout=3.0,
            )
            assert res3 == {"cities": ["103"]}

    asyncio.run(_run_tty())

    # 4) Non-TTY fallback delegates to tui_multi_select(..., require_one=f.require_one)
    _set_non_tty(monkeypatch, pred=["pre_nt", "1,3", "post_nt"])
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        res_nt = asyncio.run(tui_form("Non-TTY Multi", fields))
        assert res_nt == {
            "before": "pre_nt",
            "cities": ["101", "103"],
            "after": "post_nt",
        }

        # Verify require_one=True is forwarded to tui_multi_select
        import ikabot.helpers.tui.components as comp_mod

        seen_kwargs = []
        orig_ms = comp_mod.tui_multi_select

        async def _spy_ms(*args, **kwargs):
            seen_kwargs.append(dict(kwargs))
            return await orig_ms(*args, **kwargs)

        _set_non_tty(monkeypatch, pred=["x", "all", "y"])
        with patch.object(comp_mod, "tui_multi_select", side_effect=_spy_ms):
            res_all = asyncio.run(tui_form("Non-TTY Multi Spy", fields))
            assert res_all["cities"] == ["101", "102", "103"]
            assert seen_kwargs and seen_kwargs[0]["require_one"] is True

        # Cancel on multi_select returns None
        _set_non_tty(monkeypatch, pred=["x", "0"])
        assert asyncio.run(tui_form("Non-TTY Cancel", fields)) is None


def test_tui_form_choices_fn_dynamic_recomputation(monkeypatch):
    from prompt_toolkit.input.defaults import create_pipe_input

    all_cities = [
        ("101", "Athens (W) [10:10]"),
        ("102", "Sparta (M) [10:11]"),
        ("103", "Corinth (C) [10:12]"),
    ]
    fields = [
        Field("dest", "Destination", kind="select", choices=all_cities),
        Field(
            "backup",
            "Backup City",
            kind="select",
            choices_fn=lambda v: [c for c in all_cities if c[0] != v["dest"]],
        ),
        Field(
            "origins",
            "Origin Cities",
            kind="multi_select",
            default=["102", "103"],
            choices_fn=lambda v: [c for c in all_cities if c[0] != v["dest"]],
        ),
    ]

    async def _run_tty():
        cap = _Vt100ScreenCapture(24, 80)
        with cap.attach(), create_pipe_input() as pi:
            async def _drive():
                try:
                    assert await _wait_for_screen(
                        cap, lambda c: "< (1/3) Athens (W) [10:10] >" in c.text()
                    )
                    snap1 = cap.text()
                    assert "< (1/2) Sparta (M) [10:11] >" in snap1
                    assert "(2/2 selected)" in snap1
                    # Focused select uses class:selected
                    assert "selected" in (cap.style_of("(1/3)") or "")

                    # Cycle dest right: "101" -> "102" (Sparta)
                    # backup previously had "102" -> snaps cleanly to index 0 ("101" Athens)!
                    # origins drops "102" from rendered rows & filtered selection -> only ["103"]!
                    pi.send_text("\x1b[C")
                    assert await _wait_for_screen(
                        cap, lambda c: "< (2/3) Sparta (M) [10:11] >" in c.text()
                    )
                    snap2 = cap.text()
                    assert "< (1/2) Athens (W) [10:10] >" in snap2
                    assert "(1/2 selected)" in snap2
                    assert "[ ] Athens (W) [10:10]" in snap2
                    assert "[x] Corinth (C) [10:12]" in snap2
                    assert "[x] Sparta (M) [10:11]" not in snap2
                    pi.send_text("\x13")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver = asyncio.create_task(_drive())
            res = await asyncio.wait_for(
                tui_form("Dynamic Choices", fields, input=pi, output=cap.output),
                timeout=3.0,
            )
            await driver
            assert res == {
                "dest": "102",
                "backup": "101",
                "origins": ["103"],
            }

        # Empty dynamic choices snap select to None and multi_select to [] cleanly
        empty_dyn = [
            Field("mode", "Mode", kind="bool", default=False),
            Field(
                "pick",
                "Pick",
                kind="select",
                choices_fn=lambda v: [("x", "Only X")] if v["mode"] else [],
            ),
            Field(
                "many",
                "Many",
                kind="multi_select",
                choices_fn=lambda v: [("x", "Only X")] if v["mode"] else [],
            ),
        ]
        cap_e = _Vt100ScreenCapture(24, 80)
        with cap_e.attach(), create_pipe_input() as pi:
            async def _drive_empty():
                try:
                    assert await _wait_for_screen(cap_e, lambda c: "(no options)" in c.text())
                    pi.send_text("\x13")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver_e = asyncio.create_task(_drive_empty())
            res_e = await asyncio.wait_for(
                tui_form("Empty Dyn", empty_dyn, input=pi, output=cap_e.output),
                timeout=3.0,
            )
            await driver_e
            assert res_e == {"mode": False, "pick": None, "many": []}

        # Single-choice select omits (1/1) count and renders "< Only X >"
        cap_s = _Vt100ScreenCapture(24, 80)
        with cap_s.attach(), create_pipe_input() as pi:
            async def _drive_single():
                try:
                    assert await _wait_for_screen(cap_s, lambda c: "(no options)" in c.text())
                    pi.send_text(" ")  # mode=True -> choices has 1 item ("Only X")
                    assert await _wait_for_screen(cap_s, lambda c: "< Only X >" in c.text())
                    assert "(1/1)" not in cap_s.text()
                    pi.send_text("\x13")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver_s = asyncio.create_task(_drive_single())
            res_s = await asyncio.wait_for(
                tui_form("Single Dyn", empty_dyn, input=pi, output=cap_s.output),
                timeout=3.0,
            )
            await driver_s
            assert res_s == {"mode": True, "pick": "x", "many": []}

    asyncio.run(_run_tty())

    # Non-TTY dynamic choices_fn recomputation
    _set_non_tty(monkeypatch, pred=["2", "1", "all"])
    with patch("prompt_toolkit.application.Application", side_effect=AssertionError("No PTK")):
        res_nt = asyncio.run(tui_form("Non-TTY Dyn", fields))
        # dest=2 -> "102"; backup remaining=["101","103"] -> 1 is "101"; origins remaining=["101","103"] -> "all"
        assert res_nt == {
            "dest": "102",
            "backup": "101",
            "origins": ["101", "103"],
        }


def test_tui_form_indent_section_info_fn_and_tall_scrolling_vt100():
    from prompt_toolkit.input.defaults import create_pipe_input

    async def _run():
        # 1) indent, conditional section visibility, and reactive info_fn
        fields = [
            Field("show_adv", "Show Extra", kind="bool", default=False, section="Basic"),
            Field(
                "adv_a",
                "Adv Option A",
                kind="text",
                default="alpha",
                indent=2,
                section="Advanced Settings",
                visible_when=lambda v: v["show_adv"],
            ),
            Field(
                "adv_b",
                "Adv Option B",
                kind="int",
                default=10,
                indent=4,
                visible_when=lambda v: v["show_adv"],
            ),
            Field(
                "alt_first",
                "Alt Hidden First",
                kind="text",
                default="x",
                section="Always Visible Group",
                visible_when=lambda _v: False,
            ),
            Field(
                "alt_second",
                "Alt Visible Second",
                kind="text",
                default="y",
            ),
        ]
        cap = _Vt100ScreenCapture(24, 80)
        with cap.attach(), create_pipe_input() as pi:
            async def _drive():
                try:
                    assert await _wait_for_screen(cap, lambda c: "Live: adv=False" in c.text())
                    snap1 = cap.text()
                    # Header & Basic section visible; Advanced Settings section completely hidden!
                    assert "Basic" in snap1
                    assert "section" in (cap.style_of("Basic") or "")
                    assert "Advanced Settings" not in snap1
                    # Section whose 1st field is hidden but 2nd field is visible STILL renders!
                    assert "Always Visible Group" in snap1
                    assert "Alt Visible Second" in snap1
                    assert "Alt Hidden First" not in snap1
                    # info + info_fn combined dynamically
                    assert "Static banner" in snap1

                    # Toggle show_adv -> True: Advanced Settings section, indented fields, and info_fn update immediately!
                    pi.send_text(" ")
                    assert await _wait_for_screen(
                        cap, lambda c: "Live: adv=True (limit=10)" in c.text()
                    )
                    snap2 = cap.text()
                    assert "Advanced Settings" in snap2
                    assert "section" in (cap.style_of("Advanced Settings") or "")
                    assert "   Adv Option A" in snap2
                    assert "     Adv Option B" in snap2
                    pi.send_text("\x13")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver = asyncio.create_task(_drive())
            res = await asyncio.wait_for(
                tui_form(
                    "Sections & Info",
                    fields,
                    info="Static banner",
                    info_fn=lambda v: (
                        f"Live: adv=True (limit={v['adv_b']})"
                        if v["show_adv"]
                        else "Live: adv=False"
                    ),
                    input=pi,
                    output=cap.output,
                ),
                timeout=3.0,
            )
            await driver
            assert res == {
                "show_adv": True,
                "adv_a": "alpha",
                "adv_b": 10,
                "alt_first": "x",
                "alt_second": "y",
            }

        # 2) Tall 15-field form (with help_text -> >30 rows) scrolling on 24x80 Vt100_Output
        tall_fields = [
            Field(
                f"field_{i:02d}",
                f"Setting {i:02d}",
                kind="text",
                default=f"val{i}",
                help_text=f"Help line for setting {i:02d}",
                section=f"Group {(i - 1) // 5 + 1}" if (i - 1) % 5 == 0 else None,
            )
            for i in range(1, 16)
        ]
        cap_tall = _Vt100ScreenCapture(24, 80)
        with cap_tall.attach(), create_pipe_input() as pi:
            async def _drive_tall():
                try:
                    assert await _wait_for_screen(cap_tall, lambda c: "Setting 01" in c.text())
                    top_lines = cap_tall.lines()
                    assert "Ikabot | Tall 15-Field Form" in top_lines[0]
                    assert "[Esc] Cancel" in top_lines[23]
                    assert "Setting 15" not in cap_tall.text()

                    # Step down 14 times to reach Setting 15 (scrolls body into view!)
                    pi.send_text("\x1b[B" * 14)
                    assert await _wait_for_screen(cap_tall, lambda c: "Setting 15" in c.text())
                    # Header bar and Footer bar stay pinned at row 0 and row 23 while body scrolls!
                    mid_lines = cap_tall.lines()
                    assert "Ikabot | Tall 15-Field Form" in mid_lines[0]
                    assert "[Esc] Cancel" in mid_lines[23]

                    # Step down 1 more time to Submit button, then press Enter!
                    pi.send_text("\x1b[B")
                    assert await _wait_for_screen(cap_tall, lambda c: "Save All" in c.text())
                    assert "Cancel" in cap_tall.text()
                    pi.send_text("\r")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver_t = asyncio.create_task(_drive_tall())
            res_t = await asyncio.wait_for(
                tui_form(
                    "Tall 15-Field Form",
                    tall_fields,
                    submit_label="Save All",
                    input=pi,
                    output=cap_tall.output,
                ),
                timeout=3.0,
            )
            await driver_t
            assert len(res_t) == 15
            assert res_t["field_01"] == "val1"
            assert res_t["field_15"] == "val15"

        # 3) Tall 20-city multi_select scrolls smoothly on 24x80 Vt100_Output
        twenty_cities = [
            (str(100 + i), f"TallCity_{i:02d} (W) [{i}:{i}]") for i in range(1, 21)
        ]
        ms_tall_fields = [
            Field("label", "Plan Name", kind="text", default="raid", section="Header"),
            Field(
                "origins",
                "Origin Cities",
                kind="multi_select",
                choices=twenty_cities,
                require_one=True,
                section="Cities",
            ),
            Field("tail", "Notes", kind="text", default="end", section="Footer"),
        ]
        cap_ms = _Vt100ScreenCapture(24, 80)
        with cap_ms.attach(), create_pipe_input() as pi:
            async def _drive_ms_tall():
                try:
                    assert await _wait_for_screen(cap_ms, lambda c: "TallCity_01" in c.text())
                    assert "TallCity_20" not in cap_ms.text()
                    # Down to origins option 0, then Down 19 times to TallCity_20, Space toggles it!
                    pi.send_text("\x1b[B" + "\x1b[B" * 19 + " ")
                    assert await _wait_for_screen(
                        cap_ms, lambda c: "[x] TallCity_20 (W) [20:20]" in c.text()
                    )
                    # Header & footer remain pinned while multi_select scrolls!
                    ms_lines = cap_ms.lines()
                    assert "Ikabot | Tall Multi" in ms_lines[0]
                    assert "[a] All/None" in ms_lines[23]
                    # Down past last option -> moves to Notes field ("tail"), append "!" + Enter submits!
                    pi.send_text("\x1b[B!\r")
                except Exception:
                    pi.send_text("\x1b")
                    raise

            driver_ms = asyncio.create_task(_drive_ms_tall())
            res_ms = await asyncio.wait_for(
                tui_form("Tall Multi", ms_tall_fields, input=pi, output=cap_ms.output),
                timeout=3.0,
            )
            await driver_ms
            assert res_ms == {
                "label": "raid",
                "origins": ["120"],
                "tail": "end!",
            }

    asyncio.run(_run())


def test_pedirinfo_format_city_choices_and_reuse():
    # Empty input returns []
    assert pedirInfo.format_city_choices([], {}) == []

    ids = ["101", "102", "103", "104", "105"]
    cities = {
        "101": {"name": "Athens", "tradegood": "1", "coords": "[10:10] "},
        "102": {"name": "Nu00e9stor", "tradegood": 2, "coords": "[10:11]"},
        "103": {"name": "Constantinople", "tradegood": "3", "coords": "[10:12]"},
        "104": {"name": "Rho", "tradegood": 4, "coords": ""},
        "105": {"name": "Plain", "tradegood": "", "coords": ""},
    }
    choices = pedirInfo.format_city_choices(ids, cities)
    assert [cid for cid, _lbl in choices] == ["101", "102", "103", "104", "105"]

    labels = dict(choices)
    assert "(W)" in labels["101"] and "[10:10]" in labels["101"]
    assert "Néstor" in labels["102"] and "(M)" in labels["102"] and "[10:11]" in labels["102"]
    assert "(C)" in labels["103"] and "[10:12]" in labels["103"]
    assert "(S)" in labels["104"] and labels["104"].endswith("(S)")
    assert labels["105"] == "Plain"

    # Verify consistent padded alignment across all tradegood abbreviations
    abbr_cols = {
        labels["101"].index("(W)"),
        labels["102"].index("(M)"),
        labels["103"].index("(C)"),
        labels["104"].index("(S)"),
    }
    assert len(abbr_cols) == 1

    # Verify chooseCity and ignoreCities produce identical city labels via format_city_choices
    pedirInfo.clear_city_cache()
    html_cities = _make_city_html(
        '{\\"city_101\\":{\\"id\\":\\"101\\",\\"name\\":\\"Athens\\",\\"coords\\":\\"[10:10]\\",\\"tradegood\\":\\"1\\",\\"relationship\\":\\"ownCity\\"},'
        '\\"city_102\\":{\\"id\\":\\"102\\",\\"name\\":\\"Sparta\\",\\"coords\\":\\"[10:11]\\",\\"tradegood\\":\\"2\\",\\"relationship\\":\\"ownCity\\"}'
    )
    sess = MagicMock(mail="fmt@e.com", username="Hero", mundo="1", servidor="en", padre=True)
    sess.get = AsyncMock(side_effect=lambda url="": html_cities if url == "" else "CITY")

    async def _run_reuse():
        with (
            patch("ikabot.helpers.tui.prompts.is_interactive_tty", return_value=True),
            patch("ikabot.helpers.tui.components.tui_select", new_callable=AsyncMock, return_value="101") as mock_sel,
            patch("ikabot.helpers.tui.components.tui_multi_select", new_callable=AsyncMock, return_value=[]) as mock_ms,
            patch.object(pedirInfo, "getCity", return_value={"id": "101"}),
        ):
            await pedirInfo.chooseCity(sess)
            await pedirInfo.ignoreCities(sess)
            choose_labels = [(cid, lbl) for cid, lbl in mock_sel.await_args.args[1]]
            ignore_labels = [(cid, lbl) for cid, lbl, _pre in mock_ms.await_args.args[1]]
            assert choose_labels == ignore_labels
            ids_f, cities_f = await pedirInfo.getIdsOfCities(sess)
            assert choose_labels == pedirInfo.format_city_choices(ids_f, cities_f)

    try:
        asyncio.run(_run_reuse())
    finally:
        pedirInfo.clear_city_cache()


def test_dynamic_form_and_format_city_choices_never_import_prompt_toolkit_on_non_tty():
    script = (
        "import asyncio, sys\n"
        "from ikabot import config\n"
        "from ikabot.helpers import pedirInfo\n"
        "from ikabot.helpers.tui import Field, tui_form\n"
        "config.predetermined_input = ['n', '1,2']\n"
        "choices = pedirInfo.format_city_choices(['1', '2'], {\n"
        "    '1': {'name': 'Athens', 'tradegood': '1', 'coords': '[1:1]'},\n"
        "    '2': {'name': 'Sparta', 'tradegood': '2', 'coords': '[1:2]'},\n"
        "})\n"
        "fields = [\n"
        "    Field('flag', 'Flag', kind='bool', default=False, section='S1'),\n"
        "    Field('hidden', 'Hidden', kind='text', required=True, indent=2, visible_when=lambda v: v['flag']),\n"
        "    Field('cities', 'Cities', kind='multi_select', choices_fn=lambda _v: choices, require_one=True),\n"
        "]\n"
        "res = asyncio.run(tui_form('NonTTY', fields, info_fn=lambda v: f'flag={v[\"flag\"]}'))\n"
        "assert res == {'flag': False, 'hidden': '', 'cities': ['1', '2']}, res\n"
        "assert 'prompt_toolkit' not in sys.modules, [m for m in sys.modules if 'prompt_toolkit' in m]\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode == 0, (proc.stdout or "") + "\n" + (proc.stderr or "")


# ---------------------------------------------------------------------------
# Regression tests for QA #105 / #107 #4 / #108 #3
# ---------------------------------------------------------------------------


def _make_vt100(rows: int = 24, cols: int = 80):
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output.vt100 import Vt100_Output

    buf = io.StringIO()
    vt = Vt100_Output(buf, get_size=lambda: Size(rows=rows, columns=cols))
    return vt, buf


def test_render_tui_loading_registers_output_truncates_header_and_flushes():
    from prompt_toolkit.output import Output
    from ikabot.helpers.tui import get_tui_output, render_tui_loading, tui_screen_session
    from ikabot.helpers.tui import components as comp

    for rows, cols in ((24, 80), (15, 60)):
        vt, buf = _make_vt100(rows, cols)
        long_title = "Very Long Screen Title " * 5
        with tui_screen_session(output=vt) as proxy:
            assert isinstance(proxy, Output)
            assert get_tui_output() is proxy
            buf.truncate(0)
            buf.seek(0)
            render_tui_loading(long_title, "Fetching data...")
            out = buf.getvalue()
            assert "Fetching data..." in out
            assert "Ikabot" in out
            # Header bar must be truncated to terminal width so narrow screens don't wrap
            plain_lines = comp._ANSI_ESC_RE.sub("", out)
            assert "-" * cols in out
            assert long_title[:cols] not in plain_lines  # truncated with " Ikabot | " prefix

    # If rendering raises, show_cursor and flush still run
    vt2, buf2 = _make_vt100(24, 80)
    with tui_screen_session(output=vt2) as proxy:
        with patch("prompt_toolkit.shortcuts.print_formatted_text", side_effect=RuntimeError("boom")):
            with patch.object(vt2, "show_cursor", wraps=vt2.show_cursor) as mock_show:
                with patch.object(vt2, "flush", wraps=vt2.flush) as mock_flush:
                    render_tui_loading("Title", "Msg")
                    assert mock_show.call_count >= 1
                    assert mock_flush.call_count >= 1


def test_suspend_tui_screen_contract_and_nesting():
    from ikabot.helpers.tui import get_tui_output, suspend_tui_screen, tui_screen_session

    # 1) No active session -> no-op without importing prompt_toolkit
    script = (
        "import sys\n"
        "from ikabot.helpers.tui import suspend_tui_screen\n"
        "with suspend_tui_screen():\n"
        "    pass\n"
        "assert 'prompt_toolkit' not in sys.modules\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], text=True, capture_output=True, timeout=10)
    assert proc.returncode == 0, proc.stderr

    # 2) Active session -> leaves alt screen, restores on exit, and supports nesting
    events = []

    class _SpyVT:
        def enter_alternate_screen(self):
            events.append("enter_alt")

        def quit_alternate_screen(self):
            events.append("quit_alt")

        def erase_screen(self):
            events.append("erase")

        def cursor_goto(self, r, c):
            events.append(("goto", r, c))

        def show_cursor(self):
            events.append("show_cursor")

        def reset_attributes(self):
            events.append("reset_attrs")

        def flush(self):
            events.append("flush")

    spy = _SpyVT()
    with tui_screen_session(output=spy) as proxy:
        events.clear()
        with suspend_tui_screen():
            assert get_tui_output() is None
            assert events == ["show_cursor", "reset_attrs", "quit_alt", "flush"]
            events.clear()
            # Nested suspend is a no-op
            with suspend_tui_screen():
                assert get_tui_output() is None
                assert events == []
            assert get_tui_output() is None
            assert events == []
        assert get_tui_output() is proxy
        assert events == ["enter_alt", "erase", ("goto", 0, 0), "flush"]


def test_raw_prompt_passes_active_tui_output(monkeypatch):
    from ikabot.helpers.tui import prompts, tui_screen_session

    monkeypatch.setattr(prompts, "is_interactive_tty", lambda: True)
    vt, _buf = _make_vt100(24, 80)
    captured = {}

    class _FakePromptSession:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def prompt_async(self, msg, default="", is_password=False):
            return "ok"

    with patch("prompt_toolkit.PromptSession", _FakePromptSession):
        with tui_screen_session(output=vt) as proxy:
            res = asyncio.run(prompts._raw_prompt("Enter: "))
            assert res == "ok"
            assert captured.get("output") is proxy


@pytest.mark.parametrize("rows,cols", [(24, 80), (15, 60)])
def test_tui_view_reaches_bottom_with_wrapped_lines_and_multiline_subtitle(rows, cols):
    from prompt_toolkit.input.defaults import create_pipe_input

    async def _run():
        # Case A: 6 long wrapped lines (~290 chars each) with END6 marker
        long_lines = "\n".join(
            f"LINE{i}_" + ("x" * 280) + f"_END{i}" for i in range(1, 7)
        )
        vt, buf = _make_vt100(rows, cols)
        with create_pipe_input() as pi:
            pi.send_text("Gq")
            await asyncio.wait_for(
                tui_view("Wrapped", long_lines, input=pi, output=vt),
                timeout=3.0,
            )
        assert "END6" in buf.getvalue()

        # Case B: 30 short lines + 4-line subtitle
        short_lines = "\n".join(f"Row {i:02d}" for i in range(1, 31))
        sub = "Sub 1\nSub 2\nSub 3\nSub 4"
        vt2, buf2 = _make_vt100(rows, cols)
        with create_pipe_input() as pi:
            pi.send_text("Gq")
            await asyncio.wait_for(
                tui_view("Subtitle Clip", short_lines, subtitle=sub, input=pi, output=vt2),
                timeout=3.0,
            )
        rendered = buf2.getvalue()
        assert "Row 29" in rendered
        assert "Row 30" in rendered

    asyncio.run(_run())


def test_negative_integer_and_unicode_digit_validation(monkeypatch):
    from ikabot.helpers.tui.components import _validate_value
    from ikabot.helpers.tui.prompts import read_async

    # _validate_value allows negatives when min_val is None or < 0
    assert _validate_value("-5", digit=True) == (True, -5, "")
    assert _validate_value("-5", max_val=-1) == (True, -5, "")
    assert _validate_value("-5", min_val=-10, max_val=0) == (True, -5, "")
    assert _validate_value("-5", min_val=0)[0] is False
    assert _validate_value("²", digit=True)[0] is False

    _set_non_tty(monkeypatch)
    # read_async accepts negatives when min is None or < 0, rejects "²"
    seq = iter(["²", "-2"])
    monkeypatch.setattr("builtins.input", lambda _msg="": next(seq))
    assert asyncio.run(read_async(min=-5, max=5)) == -2

    seq2 = iter(["-3", "4"])
    monkeypatch.setattr("builtins.input", lambda _msg="": next(seq2))
    assert asyncio.run(read_async(min=0, max=5)) == 4

    # pedirInfo.read accepts negatives when min is None or < 0, rejects "²", returns on EOF immediately
    seq3 = iter(["²", "-2"])
    monkeypatch.setattr("builtins.input", lambda _msg="": next(seq3))
    assert pedirInfo.read(min=-5, max=5) == -2

    calls = {"n": 0}

    def _eof(_msg=""):
        calls["n"] += 1
        raise EOFError

    monkeypatch.setattr("builtins.input", _eof)
    assert pedirInfo.read(min=1, max=5) is None
    assert calls["n"] == 1
    assert pedirInfo.read(default="def") == "def"
    assert pedirInfo.read(empty=True) == ""


def test_pedirinfo_non_tty_choose_city_foreign_and_ignore_guards(monkeypatch):
    pedirInfo.clear_city_cache()
    _set_non_tty(monkeypatch)

    async def _run():
        # 1) 0 cities -> allow_none returns None, else KeyboardInterrupt
        sess_empty = MagicMock(mail="a@b.c", username="A", mundo="1", servidor="en", padre=True)
        with patch.object(pedirInfo, "getIdsOfCities", new_callable=AsyncMock, return_value=([], {})):
            assert await pedirInfo.chooseCity(sess_empty, allow_none=True) is None
            with pytest.raises(KeyboardInterrupt):
                await pedirInfo.chooseCity(sess_empty, allow_none=False)

        # 2) string predetermined_input ["1"] works cleanly
        city_html_list = _make_city_html(
            '{\\"city_101\\":{\\"id\\":\\"101\\",\\"name\\":\\"Athens\\",\\"coords\\":\\"[10:10]\\",\\"tradegood\\":\\"1\\",\\"relationship\\":\\"ownCity\\"}'
        )
        city_page = '{"id":"101","name":"Athens"}'
        sess = MagicMock(mail="a2@b.c", username="A2", mundo="1", servidor="en", padre=True)
        sess.get = AsyncMock(side_effect=[city_html_list, city_page])
        monkeypatch.setattr(config, "predetermined_input", ["1"])
        with patch.object(pedirInfo, "getCity", return_value={"id": "101", "name": "Athens"}):
            chosen = await pedirInfo.chooseCity(sess, allow_none=True)
        assert chosen["id"] == "101"

        # 3) EOF during chooseCity returns None when allow_none=True
        monkeypatch.setattr(config, "predetermined_input", [])
        monkeypatch.setattr("builtins.input", lambda _m="": (_ for _ in ()).throw(EOFError()))
        assert await pedirInfo.chooseCity(sess, allow_none=True) is None

        # 4) ignoreCities handles string tradegood "1".."4" and EOF
        monkeypatch.setattr(config, "predetermined_input", ["1", "0"])
        rem_ids, rem_cities = await pedirInfo.ignoreCities(sess, allow_none=True)
        assert rem_ids == []
        assert rem_cities == {}

        # EOF with allow_none=True returns None
        monkeypatch.setattr(config, "predetermined_input", [])
        pedirInfo.clear_city_cache()
        sess2 = MagicMock(mail="a3@b.c", username="A3", mundo="1", servidor="en", padre=True)
        sess2.get = AsyncMock(return_value=city_html_list)
        assert await pedirInfo.ignoreCities(sess2, allow_none=True) is None

        # 5) chooseForeignCity handles EOF / string index safely
        island_map = "jsonData = '{\"data\":{\"10\":{\"10\":[\"50\"]}}}';"
        island_data = {
            "id": "50",
            "cities": [{"type": "city", "state": "", "Name": "Bob", "name": "Troy"}],
        }
        sess_f = MagicMock(mail="f@b.c", username="Alice", mundo="1", servidor="en", padre=True)
        sess_f.get = AsyncMock(return_value=island_map)
        monkeypatch.setattr(config, "predetermined_input", ["10", "10", "1"])
        with patch.object(pedirInfo, "getIsland", return_value=island_data):
            fc = await pedirInfo.chooseForeignCity(sess_f, allow_none=True)
        assert fc["cityName"] == "Troy"

    try:
        asyncio.run(_run())
    finally:
        pedirInfo.clear_city_cache()


def test_botcomm_check_telegram_preserves_predetermined_input(monkeypatch):
    _set_non_tty(monkeypatch, pred=["y", "123456:FAKE_TOKEN"])
    sess = MagicMock(padre=True)
    captured = {}

    async def _fake_update_tg(session, event=None, stdin_fd=None, predetermined_input=None):
        if predetermined_input is not None:
            config.predetermined_input = predetermined_input
        captured["remaining"] = list(config.predetermined_input)
        return True

    # Test real updateTelegramData preserves config.predetermined_input when called with None
    with (
        patch.object(botComm, "_telegram_data_is_valid_async", new_callable=AsyncMock, return_value=False),
        patch.object(botComm, "banner"),
        patch("httpx.AsyncClient") as mock_http,
    ):
        mock_http.return_value.__aenter__ = AsyncMock(
            return_value=MagicMock(get=AsyncMock(return_value=MagicMock(status_code=200, json=lambda: {"ok": False})))
        )
        mock_http.return_value.__aexit__ = AsyncMock(return_value=False)
        # checkTelegramData pops "y" and calls updateTelegramData(session) with predetermined_input=None;
        # updateTelegramData must NOT wipe config.predetermined_input to []!
        asyncio.run(botComm.checkTelegramData(sess))
    assert "123456:FAKE_TOKEN" not in config.predetermined_input  # was consumed by updateTelegramData!

    # Same for updateDiscordData
    _set_non_tty(monkeypatch, pred=["https://discord.example/hook"])
    with patch.object(botComm, "banner"), patch.object(botComm, "_set_session_data_async", new_callable=AsyncMock) as mock_set:
        with patch("httpx.AsyncClient") as mock_http:
            mock_http.return_value.__aenter__ = AsyncMock(
                return_value=MagicMock(post=AsyncMock(return_value=MagicMock(status_code=204)))
            )
            mock_http.return_value.__aexit__ = AsyncMock(return_value=False)
            ok = asyncio.run(botComm.updateDiscordData(sess, predetermined_input=None))
            assert ok is True
            mock_set.assert_awaited_once()


def test_non_tty_multi_select_require_one_retries_and_form_required_empty_select(monkeypatch):
    _set_non_tty(monkeypatch)

    # 1) require_one=True rejects invalid inputs and retries until valid selection
    seq = iter(["abc", "99", "none", "2"])
    monkeypatch.setattr("builtins.input", lambda _msg="": next(seq))
    picked = asyncio.run(
        tui_multi_select(
            "Pick",
            [("a", "A"), ("b", "B")],
            require_one=True,
        )
    )
    assert picked == ["b"]
    assert "Select at least one option." in sys.stdout.getvalue()

    # 2) Non-TTY tui_form returns None when required select has empty choices_fn
    res = asyncio.run(
        tui_form(
            "EmptyReq",
            [Field("s", "Select", kind="select", required=True, choices_fn=lambda _v: [])],
        )
    )
    assert res is None
    assert "Selection is required." in sys.stdout.getvalue()


def test_pr536_expandtabs_in_formatted_text():
    from ikabot.helpers.tui.components import _to_formatted_text

    frags = _to_formatted_text("lv:30\tTown hall")
    rendered = "".join(t for _s, t in frags)
    assert "\t" not in rendered
    assert "lv:30" in rendered and "Town hall" in rendered


def test_pr537_tui_select_shortcuts_tty_and_non_tty(monkeypatch):
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    async def _run_tty():
        with create_pipe_input() as pi:
            pi.send_text("a\r")
            return await asyncio.wait_for(
                tui_select(
                    "Manage",
                    [("t1", "Task 1"), ("t2", "Task 2"), ("save_all", "(a) Save all")],
                    shortcuts=[None, None, "a"],
                    input=pi,
                    output=DummyOutput(),
                ),
                timeout=3.0,
            )

    assert asyncio.run(_run_tty()) == "save_all"

    _set_non_tty(monkeypatch, pred=["a"])
    res = asyncio.run(
        tui_select(
            "Manage",
            [("t1", "Task 1"), ("save_all", "(a) Save all")],
            shortcuts=[None, "a"],
        )
    )
    assert res == "save_all"


@pytest.mark.parametrize("rows,cols", [(24, 80), (15, 60)])
def test_tui_view_actions_bar_tty_scroll_select_cancel_and_non_tty(monkeypatch, rows, cols):
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output.vt100 import Vt100_Output
    from prompt_toolkit.data_structures import Size

    body = "\n".join(f"Line {i:02d}" for i in range(1, 35)) + "\nLAST_ACTION_VIEW_ROW"
    actions = [("back", "Back"), ("save", "Save config"), ("kill", "Kill task")]

    buf = io.StringIO()
    vt = Vt100_Output(buf, get_size=lambda: Size(rows=rows, columns=cols))

    async def _run_select():
        with create_pipe_input() as pi:
            # Scroll to bottom (G), move right twice (-> ->) to "Kill task", press Enter
            pi.send_text("G\x1b[C\x1b[C\r")
            return await asyncio.wait_for(
                tui_view("Task Config", body, subtitle="Started: today", actions=actions, input=pi, output=vt),
                timeout=3.0,
            )

    assert asyncio.run(_run_select()) == "kill"
    rendered = buf.getvalue()
    assert "LAST_ACTION_VIEW_ROW" in rendered
    assert "Save config" in rendered
    assert "Kill task" in rendered

    # Cancel with Esc returns None
    buf2 = io.StringIO()
    vt2 = Vt100_Output(buf2, get_size=lambda: Size(rows=rows, columns=cols))

    async def _run_cancel():
        with create_pipe_input() as pi:
            pi.send_text("\x1b")
            return await asyncio.wait_for(
                tui_view("Task Config", body, actions=actions, input=pi, output=vt2),
                timeout=3.0,
            )

    assert asyncio.run(_run_cancel()) is None

    # Non-TTY numbered fallback
    _set_non_tty(monkeypatch, pred=["2"])
    assert asyncio.run(tui_view("Task Config", "cfg body", actions=actions)) == "save"


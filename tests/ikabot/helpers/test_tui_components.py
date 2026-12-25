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

#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Interactive prompt_toolkit prompts with automatic plain-stdin fallback for
non-TTY pipes and predetermined_input automation.

CRITICAL: ``prompt_toolkit`` is imported lazily ONLY when ``is_interactive_tty()``
returns True so CI pipes (e.g. ``printf "\\n\\n\\n" | python -m ikabot``) and
headless environments never initialize VT100/Win32 console drivers.
"""

import asyncio
import getpass
import sys
from typing import Any, List, Optional, Sequence, Tuple, Union

from ikabot import config


def is_interactive_tty() -> bool:
    """Return True only when stdin & stdout are real interactive TTYs and no
    CLI predetermined_input / has_params automation is active.
    """
    if getattr(config, "has_params", False):
        return False
    try:
        if len(config.predetermined_input) > 0:
            return False
    except Exception:
        pass
    try:
        if sys.stdin is None or sys.stdout is None:
            return False
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def _plain_input(msg: str, password: bool = False) -> str:
    if password:
        return getpass.getpass(msg)
    return input(msg)


async def _raw_prompt(msg: str, *, default: str = "", password: bool = False) -> str:
    if is_interactive_tty():
        from prompt_toolkit import PromptSession

        session = PromptSession()
        return await session.prompt_async(msg, default=default, is_password=password)
    return await asyncio.to_thread(_plain_input, msg, password)


async def read_async(
    min: Optional[int] = None,
    max: Optional[int] = None,
    digit: bool = False,
    msg: str = config.prompt,
    values: Optional[Sequence[Any]] = None,
    empty: bool = False,
    additionalValues: Optional[Sequence[Any]] = None,
    default: Any = None,
    password: bool = False,
    _max_retries: int = 20,
) -> Any:
    """Async counterpart to ``ikabot.helpers.pedirInfo.read()`` with automatic
    ``prompt_toolkit`` vs plain-stdin selection.
    """
    if min is not None and max is not None and min > max:
        print("Error: minimum input value is greater than maximum input value!")
        return None

    for _attempt in range(_max_retries):
        try:
            if len(config.predetermined_input) != 0:
                return config.predetermined_input.pop(0)
        except Exception:
            pass

        try:
            raw = await _raw_prompt(msg, password=password)
        except EOFError:
            if default is not None:
                return default
            if empty:
                return ""
            return None

        if additionalValues is not None and raw in additionalValues:
            return raw
        if raw == "" and default is not None:
            return default
        if raw == "" and empty:
            return raw

        parsed: Any = raw
        if digit or min is not None or max is not None:
            if not raw.isdigit():
                print("Invalid option")
                continue
            try:
                parsed = int(raw)
            except ValueError:
                print("Invalid option")
                continue

        if min is not None and parsed < min:
            print("Invalid option")
            continue
        if max is not None and parsed > max:
            print("Invalid option")
            continue
        if values is not None and parsed not in values:
            print("Invalid option")
            continue
        return parsed

    print("Error: Max recursion depth reached for read_async. Returning None!")
    return None


async def enter_async(msg: str = "\n[Enter]") -> None:
    """Async counterpart to ``ikabot.helpers.gui.enter()``."""
    try:
        if len(config.predetermined_input) > 0:
            return
    except Exception:
        pass
    try:
        await _raw_prompt(msg, password=False)
    except (EOFError, KeyboardInterrupt):
        return


async def prompt_text_async(
    msg: str = "",
    *,
    default: str = "",
    password: bool = False,
    allow_empty: bool = True,
) -> Optional[str]:
    """Prompt for free-form text (or password) with automatic TTY/non-TTY handling."""
    while True:
        try:
            if len(config.predetermined_input) != 0:
                val = str(config.predetermined_input.pop(0))
                if val or allow_empty:
                    return val
                continue
        except Exception:
            pass

        try:
            val = await _raw_prompt(msg, default=default, password=password)
        except (EOFError, KeyboardInterrupt):
            return None

        if val == "" and default:
            val = default
        if not val and not allow_empty:
            print("Value cannot be empty.")
            continue
        return val


async def prompt_confirm_async(msg: str, *, default: bool = True) -> bool:
    """Prompt for a yes/no confirmation."""
    suffix = " [Y/n]: " if default else " [y/N]: "
    ans = await read_async(
        msg=f"{msg}{suffix}",
        values=["y", "Y", "n", "N", ""],
        default="y" if default else "n",
        empty=True,
    )
    if ans is None or ans == "":
        return default
    return str(ans).strip().lower() == "y"


async def prompt_choice_async(
    title: str,
    choices: Sequence[Tuple[Any, str]],
    *,
    allow_cancel: bool = True,
    cancel_label: str = "Back",
    subtitle: Optional[str] = None,
    input: Any = None,
    output: Any = None,
) -> Any:
    """Prompt the user to pick one option from ``[(value, label), ...]``.

    Returns the selected ``value``, or ``None`` if cancelled.
    """
    items = list(choices)
    if not items:
        return None

    use_ptk = is_interactive_tty() or (input is not None and output is not None)
    if not use_ptk:
        print(f"\n{title}")
        if subtitle:
            print(subtitle)
        if allow_cancel:
            print(f"  0) {cancel_label}")
        for idx, (_val, label) in enumerate(items, start=1):
            print(f"  {idx}) {label}")
        choice = await read_async(
            min=0 if allow_cancel else 1,
            max=len(items),
            digit=True,
        )
        if choice is None or (allow_cancel and choice == 0):
            return None
        return items[int(choice) - 1][0]

    # Interactive prompt_toolkit selector (arrow keys + Enter + digits + Esc)
    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    options: List[Tuple[Any, str]] = list(items)
    if allow_cancel:
        options.append((None, cancel_label))

    selected_idx = 0
    digit_buf = ""

    def _render():
        frags: List[Tuple[str, str]] = [("class:title", f" {title}\n")]
        if subtitle:
            frags.append(("class:subtitle", f" {subtitle}\n"))
        frags.append(("", "\n"))
        for idx, (val, label) in enumerate(options):
            num_str = "0" if (allow_cancel and val is None) else str(idx + 1)
            prefix = " > " if idx == selected_idx else "   "
            style = "class:selected" if idx == selected_idx else ""
            if idx == selected_idx:
                frags.append(("[SetCursorPosition]", ""))
            frags.append((style, f"{prefix}({num_str}) {label}\n"))
        frags.append(("", "\n"))
        hint = " [↑/↓] Move | [Enter] Select"
        if allow_cancel:
            hint += " | [Esc/q] Cancel"
        if digit_buf:
            hint += f" | Jump: {digit_buf}"
        frags.append(("class:footer", hint))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal selected_idx, digit_buf
        digit_buf = ""
        selected_idx = (selected_idx - 1) % len(options)

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal selected_idx, digit_buf
        digit_buf = ""
        selected_idx = (selected_idx + 1) % len(options)

    @kb.add("enter")
    def _enter(event):
        event.app.exit(result=options[selected_idx][0])

    @kb.add("backspace")
    def _bs(event):
        nonlocal digit_buf
        digit_buf = digit_buf[:-1]

    for ch in "0123456789":
        @kb.add(ch)
        def _digit(event, d=ch):
            nonlocal selected_idx, digit_buf
            if d == "0" and not digit_buf and allow_cancel:
                selected_idx = len(options) - 1
                return
            digit_buf = (digit_buf + d)[-2:]
            num = int(digit_buf)
            if 1 <= num <= len(items):
                selected_idx = num - 1
            elif len(digit_buf) == 2 and 1 <= int(d) <= len(items):
                digit_buf = d
                selected_idx = int(d) - 1

    if allow_cancel:
        @kb.add("escape")
        @kb.add("q")
        @kb.add("c-c")
        def _cancel(event):
            event.app.exit(result=None)
    else:
        @kb.add("c-c")
        def _ctrl_c(event):
            event.app.exit(result=None)

    style = Style.from_dict(
        {
            "title": "bold fg:ansicyan",
            "subtitle": "fg:ansiyellow",
            "selected": "reverse bold",
            "footer": "fg:ansibrightblack",
        }
    )

    app = Application(
        layout=Layout(HSplit([Window(FormattedTextControl(_render), always_hide_cursor=True)])),
        key_bindings=kb,
        style=style,
        full_screen=True,
        input=input,
        output=output,
    )
    return await app.run_async()


async def prompt_multi_choice_async(
    title: str,
    choices: Sequence[Union[Tuple[Any, str], Tuple[Any, str, bool]]],
    *,
    allow_cancel: bool = True,
    subtitle: Optional[str] = None,
    input: Any = None,
    output: Any = None,
) -> Optional[List[Any]]:
    """Prompt the user to pick one or more options.

    Returns a list of selected values, or ``None`` if cancelled.
    """
    normalized: List[Tuple[Any, str, bool]] = []
    for item in choices:
        if len(item) >= 3:
            normalized.append((item[0], str(item[1]), bool(item[2])))
        else:
            normalized.append((item[0], str(item[1]), False))

    if not normalized:
        return []

    use_ptk = is_interactive_tty() or (input is not None and output is not None)
    if not use_ptk:
        print(f"\n{title}")
        if subtitle:
            print(subtitle)
        if allow_cancel:
            print("  0) Cancel")
        for idx, (_val, label, pre) in enumerate(normalized, start=1):
            mark = "*" if pre else " "
            print(f"  {idx}) [{mark}] {label}")
        raw = await prompt_text_async(
            "Select number(s) separated by commas (or 'all', 0 to cancel): ",
            allow_empty=True,
        )
        if raw is None:
            return None
        cleaned = raw.strip().lower()
        if not cleaned or (allow_cancel and cleaned == "0"):
            return None
        if cleaned == "all":
            return [val for val, _label, _pre in normalized]
        picked: List[Any] = []
        seen = set()
        for token in cleaned.replace(" ", ",").split(","):
            if not token:
                continue
            if token.isdigit():
                idx = int(token)
                if 1 <= idx <= len(normalized) and idx not in seen:
                    seen.add(idx)
                    picked.append(normalized[idx - 1][0])
        return picked

    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    cursor = 0
    checked = [pre for _val, _label, pre in normalized]

    def _render():
        frags: List[Tuple[str, str]] = [("class:title", f" {title}\n")]
        if subtitle:
            frags.append(("class:subtitle", f" {subtitle}\n"))
        frags.append(("", "\n"))
        for idx, (_val, label, _pre) in enumerate(normalized):
            box = "[x]" if checked[idx] else "[ ]"
            prefix = " > " if idx == cursor else "   "
            style = "class:selected" if idx == cursor else ""
            if idx == cursor:
                frags.append(("[SetCursorPosition]", ""))
            frags.append((style, f"{prefix}{box} ({idx + 1}) {label}\n"))
        frags.append(("", "\n"))
        hint = " [↑/↓] Move | [Space] Toggle | [a] All/None | [Enter] Confirm"
        if allow_cancel:
            hint += " | [Esc/q] Cancel"
        frags.append(("class:footer", hint))
        return frags

    kb = KeyBindings()

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal cursor
        cursor = (cursor - 1) % len(normalized)

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal cursor
        cursor = (cursor + 1) % len(normalized)

    @kb.add("space")
    def _toggle(event):
        checked[cursor] = not checked[cursor]

    @kb.add("a")
    def _toggle_all(event):
        target = not all(checked)
        for i in range(len(checked)):
            checked[i] = target

    @kb.add("enter")
    def _confirm(event):
        chosen = [normalized[i][0] for i, on in enumerate(checked) if on]
        if not chosen:
            chosen = [normalized[cursor][0]]
        event.app.exit(result=chosen)

    if allow_cancel:
        @kb.add("escape")
        @kb.add("q")
        @kb.add("c-c")
        def _cancel(event):
            event.app.exit(result=None)
    else:
        @kb.add("c-c")
        def _ctrl_c(event):
            event.app.exit(result=None)

    style = Style.from_dict(
        {
            "title": "bold fg:ansicyan",
            "subtitle": "fg:ansiyellow",
            "selected": "reverse bold",
            "footer": "fg:ansibrightblack",
        }
    )

    app = Application(
        layout=Layout(HSplit([Window(FormattedTextControl(_render), always_hide_cursor=True)])),
        key_bindings=kb,
        style=style,
        full_screen=True,
        input=input,
        output=output,
    )
    return await app.run_async()

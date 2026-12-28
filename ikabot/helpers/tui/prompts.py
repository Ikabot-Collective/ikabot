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
import re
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
        from ikabot.helpers.tui.components import get_tui_output

        tui_out = get_tui_output()
        session = PromptSession(output=tui_out) if tui_out is not None else PromptSession()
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
            allow_neg = min is None or min < 0
            pattern = r"-?\d+" if allow_neg else r"\d+"
            if not re.fullmatch(pattern, raw):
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
                if val == "" and default:
                    val = default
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

    Delegates to :func:`ikabot.helpers.tui.components.tui_select` so Dashboard,
    Account Manager, Submenus, and Configurators share identical chrome & theme.
    """
    from ikabot.helpers.tui.components import tui_select

    return await tui_select(
        title,
        choices,
        subtitle=subtitle,
        allow_cancel=allow_cancel,
        cancel_label=cancel_label,
        input=input,
        output=output,
    )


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

    Delegates to :func:`ikabot.helpers.tui.components.tui_multi_select` with
    ``require_one=True`` so Dashboard, Account Manager, and Configurators share
    identical chrome & theme.
    """
    from ikabot.helpers.tui.components import tui_multi_select

    return await tui_multi_select(
        title,
        choices,
        subtitle=subtitle,
        allow_cancel=allow_cancel,
        require_one=True,
        input=input,
        output=output,
    )

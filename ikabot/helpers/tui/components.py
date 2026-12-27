#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Unified full-screen ``prompt_toolkit`` TUI Component Kit for Ikabot.

Provides a single source of truth for theme, chrome, and interactive components
shared across the Dashboard, Account Manager, Submenus, and all configurators,
with automatic plain-stdin / ``predetermined_input`` fallback for non-TTY pipes.

CRITICAL: ``prompt_toolkit`` is NEVER imported at module import time. Every
``prompt_toolkit`` import stays strictly inside TTY branches so importing this
module in non-TTY / CI environments never loads terminal drivers.
"""

from dataclasses import dataclass
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from ikabot.helpers import gui
from ikabot.helpers.tui.prompts import (
    enter_async,
    is_interactive_tty,
    prompt_confirm_async,
    prompt_text_async,
    read_async,
)

# ---------------------------------------------------------------------------
# Unified Theme (matches IkabotTUI.build_dashboard_app)
# ---------------------------------------------------------------------------

TUI_STYLE: Dict[str, str] = {
    "status": "bg:#004466 fg:#ffffff bold",
    "expired": "bg:#aa0000 fg:#ffff66 bold",
    "notice": "fg:#00aa88 bold",
    "section": "bold fg:ansicyan",
    "title": "bold fg:ansicyan",
    "subtitle": "fg:ansiyellow",
    "info": "",
    "selected": "reverse bold",
    "divider": "fg:ansibrightblack",
    "footer": "bg:#222222 fg:#cccccc",
    "error": "bold fg:#ff5555",
    "success": "bold fg:#55ff55",
    "warning": "bold fg:#ffff55",
    "label": "bold",
    "label.focused": "bold fg:ansicyan",
    "help": "fg:ansibrightblack italic",
    "input": "bg:#1e1e1e fg:#ffffff",
    "input.focused": "bg:#264f78 fg:#ffffff bold",
    "toggle": "fg:ansiwhite",
    "toggle.focused": "reverse bold",
    "button": "bg:#333333 fg:#ffffff",
    "button.focused": "bg:#006699 fg:#ffffff bold",
    "card.info": "bold fg:ansicyan",
    "card.success": "bold fg:#55ff55",
    "card.warning": "bold fg:#ffff55",
    "card.error": "bold fg:#ff5555",
}

_VALID_FIELD_KINDS = frozenset({"text", "int", "bool", "select", "password"})
_VALID_LEVELS = frozenset({"info", "success", "warning", "error"})
_LEVEL_BADGES = {
    "info": "[INFO]",
    "success": "[SUCCESS]",
    "warning": "[WARNING]",
    "error": "[ERROR]",
}
_CANCEL_SENTINEL = object()
_ANSI_ESC_RE = re.compile(r"\x1b\[")


# ---------------------------------------------------------------------------
# Public Schema & Helpers
# ---------------------------------------------------------------------------

@dataclass
class Field:
    """Declarative field specification for :func:`tui_form`."""

    key: str
    label: str
    kind: str = "text"
    default: Any = ""
    required: bool = False
    min_val: Optional[int] = None
    max_val: Optional[int] = None
    choices: Optional[Sequence[Tuple[Any, str]]] = None
    help_text: str = ""
    validator: Optional[Callable[[Any], Optional[str]]] = None
    allow_empty: bool = False

    def __post_init__(self) -> None:
        if self.kind not in _VALID_FIELD_KINDS:
            raise ValueError(
                f"Unsupported Field.kind {self.kind!r}; expected one of {sorted(_VALID_FIELD_KINDS)}"
            )


def tui_active() -> bool:
    """Return True when interactive full-screen TUI mode is active."""
    return is_interactive_tty()


def _use_ptk(input_obj: Any, output_obj: Any) -> bool:
    return is_interactive_tty() or (input_obj is not None and output_obj is not None)


def _format_header_bar(title: str) -> str:
    """Build the unified 1-row top header bar derived from ``gui.get_active_session()``."""
    clean_title = " ".join(str(title or "").splitlines()).strip()
    active = gui.get_active_session()
    acct_part = ""
    if active is not None:
        username = getattr(active, "username", None) or ""
        mundo = getattr(active, "mundo", None)
        servidor = getattr(active, "servidor", None) or ""
        word = getattr(active, "word", None) or ""
        world_tag = (
            f"s{mundo}-{servidor}"
            if mundo not in (None, "") and servidor
            else word
        )
        if word and world_tag and word.lower() != world_tag.lower():
            world_disp = f"{world_tag} ({word})"
        else:
            world_disp = world_tag or word

        if username and world_disp:
            acct_part = f"{username} @ {world_disp}"
        elif username:
            acct_part = str(username)
        elif world_disp:
            acct_part = str(world_disp)

        proxy_msg = gui.format_session_proxy_msg(active).strip()
        if proxy_msg.startswith("using proxy:"):
            proxy_val = proxy_msg[len("using proxy:"):].strip()
            if proxy_val:
                if acct_part:
                    acct_part = f"{acct_part} (proxy: {proxy_val})"
                else:
                    acct_part = f"proxy: {proxy_val}"

    parts = ["Ikabot"]
    if acct_part:
        parts.append(acct_part)
    if clean_title:
        parts.append(clean_title)
    return " " + " | ".join(parts) + " "


def _to_formatted_text(text: str, default_style: str = "") -> List[Tuple[str, str]]:
    """Convert plain or ANSI-colored text into prompt_toolkit FormattedText tuples.

    Must only be called inside TTY branches (imports ``prompt_toolkit`` lazily).
    """
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.expandtabs()
    if not normalized:
        return []
    if _ANSI_ESC_RE.search(normalized):
        from prompt_toolkit.formatted_text import ANSI, to_formatted_text

        return list(to_formatted_text(ANSI(normalized), style=default_style))
    return [(default_style, normalized)]


def _validate_value(
    raw: str,
    *,
    digit: bool = False,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
    allow_empty: bool = False,
    empty_value: Any = "",
    values: Optional[Sequence[Any]] = None,
    additional_values: Optional[Sequence[Any]] = None,
    validator: Optional[Callable[[Any], Optional[str]]] = None,
) -> Tuple[bool, Any, str]:
    """Validate and parse a string input according to shared input/form rules."""
    if additional_values is not None and raw in additional_values:
        if validator is not None:
            err = validator(raw)
            if err:
                return False, None, str(err)
        return True, raw, ""

    if raw == "":
        if allow_empty:
            if validator is not None:
                err = validator(empty_value)
                if err:
                    return False, None, str(err)
            return True, empty_value, ""
        return False, None, "Value cannot be empty."

    parsed: Any = raw
    is_numeric = digit or min_val is not None or max_val is not None
    if is_numeric:
        stripped = raw.strip()
        allow_neg = min_val is not None and min_val < 0
        pattern = r"-?\d+" if allow_neg else r"\d+"
        if not re.fullmatch(pattern, stripped):
            return False, None, "Please enter a valid integer."
        try:
            parsed = int(stripped)
        except ValueError:
            return False, None, "Please enter a valid integer."

        if min_val is not None and parsed < min_val:
            return False, None, f"Value must be at least {min_val}."
        if max_val is not None and parsed > max_val:
            return False, None, f"Value must be at most {max_val}."

    if values is not None and parsed not in values:
        opts = ", ".join(str(v) for v in values)
        return False, None, f"Value must be one of: {opts}."

    if validator is not None:
        err = validator(parsed)
        if err:
            return False, None, str(err)

    return True, parsed, ""


def _build_header_widgets(
    title: str,
    subtitle: Optional[str] = None,
    info: Optional[str] = None,
) -> List[Any]:
    """Construct the shared header / subtitle / info / divider widgets (TTY only)."""
    from prompt_toolkit.layout import Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.layout.dimension import Dimension

    widgets: List[Any] = [
        Window(
            FormattedTextControl(lambda: [("class:status", _format_header_bar(title))]),
            height=1,
            style="class:status",
        )
    ]
    if subtitle:
        sub_text = str(subtitle).replace("\r\n", "\n")
        sub_lines = max(1, len(sub_text.splitlines()))
        widgets.append(
            Window(
                FormattedTextControl(
                    lambda: _to_formatted_text(f" {sub_text}", default_style="class:subtitle")
                ),
                height=Dimension(max=min(sub_lines, 4)),
                dont_extend_height=True,
                wrap_lines=True,
            )
        )
    if info:
        info_text = str(info).replace("\r\n", "\n")
        prefixed = "\n".join(f" {line}" if line else "" for line in info_text.splitlines())
        info_lines = max(1, len(prefixed.splitlines()))
        widgets.append(
            Window(
                FormattedTextControl(
                    lambda: _to_formatted_text(prefixed, default_style="class:info")
                ),
                height=Dimension(max=min(info_lines, 8)),
                dont_extend_height=True,
                wrap_lines=True,
            )
        )
    widgets.append(Window(height=1, char="-", style="class:divider"))
    return widgets


# ---------------------------------------------------------------------------
# 1. tui_select
# ---------------------------------------------------------------------------

async def tui_select(
    title: str,
    choices: Sequence[Tuple[Any, str]],
    *,
    subtitle: Optional[str] = None,
    info: Optional[str] = None,
    allow_cancel: bool = True,
    cancel_label: str = "Back",
    default_index: int = 0,
    shortcuts: Optional[Sequence[Optional[str]]] = None,
    input: Any = None,
    output: Any = None,
) -> Any:
    """Full-screen single-choice selector with non-TTY numbered fallback.

    ``shortcuts`` gives one letter (or ``None``) per choice, which jumps to that choice.

    Returns the selected choice value, or ``None`` if cancelled.
    """
    items = [(val, str(label)) for val, label in choices]
    if not items:
        return None
    by_letter = {
        letter.lower(): idx for idx, letter in enumerate(shortcuts or []) if letter
    }

    if not _use_ptk(input, output):
        print(f"\n{title}")
        if subtitle:
            print(subtitle)
        if info:
            print(info)
        if allow_cancel:
            print(f"  0) {cancel_label}")
        for idx, (_val, label) in enumerate(items, start=1):
            print(f"  {idx}) {label}")
        choice = await read_async(
            min=0 if allow_cancel else 1,
            max=len(items),
            digit=True,
            additionalValues=[v for c in by_letter for v in (c, c.upper())],
        )
        if choice is None:
            return None
        if str(choice).lower() in by_letter:
            return items[by_letter[str(choice).lower()]][0]
        try:
            choice_int = int(choice)
        except (TypeError, ValueError):
            return None
        if allow_cancel and choice_int == 0:
            return None
        if 1 <= choice_int <= len(items):
            return items[choice_int - 1][0]
        return None

    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    options: List[Tuple[Any, str]] = list(items)
    if allow_cancel:
        options.append((_CANCEL_SENTINEL, str(cancel_label)))

    selected_idx = default_index if 0 <= default_index < len(items) else 0
    digit_buf = ""
    max_digits = max(2, len(str(len(items))))

    def _render_list():
        frags: List[Tuple[str, str]] = []
        for idx, (val, label) in enumerate(options):
            is_cancel_row = allow_cancel and val is _CANCEL_SENTINEL
            num_str = "0" if is_cancel_row else str(idx + 1)
            prefix = " > " if idx == selected_idx else "   "
            row_style = "class:selected" if idx == selected_idx else ""
            if idx == selected_idx:
                frags.append(("[SetCursorPosition]", ""))
            frags.append((row_style, f"{prefix}({num_str}) "))
            frags.extend(_to_formatted_text(label, default_style=row_style))
            frags.append((row_style, "\n"))
        return frags

    def _render_footer():
        jump = "#/letter" if by_letter else "#"
        hint = f" [↑/↓/j/k] Move | [{jump}] Jump | [Enter] Select"
        if allow_cancel:
            hint += f" | [Esc/q] {cancel_label}"
        if digit_buf:
            hint += f" | Jump: {digit_buf}"
        return [("class:footer", hint + " ")]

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

    @kb.add("home")
    def _home(event):
        nonlocal selected_idx, digit_buf
        digit_buf = ""
        selected_idx = 0

    @kb.add("end")
    def _end(event):
        nonlocal selected_idx, digit_buf
        digit_buf = ""
        selected_idx = len(options) - 1

    @kb.add("pageup")
    def _pgup(event):
        nonlocal selected_idx, digit_buf
        digit_buf = ""
        selected_idx = max(0, selected_idx - 10)

    @kb.add("pagedown")
    def _pgdn(event):
        nonlocal selected_idx, digit_buf
        digit_buf = ""
        selected_idx = min(len(options) - 1, selected_idx + 10)

    @kb.add("enter")
    def _enter(event):
        val = options[selected_idx][0]
        event.app.exit(result=None if val is _CANCEL_SENTINEL else val)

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
            digit_buf = (digit_buf + d)[-max_digits:]
            num = int(digit_buf)
            if 1 <= num <= len(items):
                selected_idx = num - 1
            elif d == "0" and allow_cancel:
                digit_buf = ""
                selected_idx = len(options) - 1
            elif len(digit_buf) > 1 and 1 <= int(d) <= len(items):
                digit_buf = d
                selected_idx = int(d) - 1

    if allow_cancel:
        @kb.add("escape", eager=True)
        @kb.add("q")
        @kb.add("c-c")
        def _cancel(event):
            event.app.exit(result=None)
    else:
        @kb.add("escape", eager=True)
        def _clear_buf(event):
            nonlocal digit_buf
            digit_buf = ""

        @kb.add("c-c")
        def _ctrl_c(event):
            event.app.exit(result=None)

    # added last so that they win over the j/k/q keys
    for letter, target in by_letter.items():
        @kb.add(letter)
        @kb.add(letter.upper())
        def _shortcut(event, target=target):
            nonlocal selected_idx, digit_buf
            digit_buf = ""
            selected_idx = target

    widgets = _build_header_widgets(title, subtitle=subtitle, info=info)
    widgets.append(Window(FormattedTextControl(_render_list), always_hide_cursor=True))
    widgets.append(
        Window(FormattedTextControl(_render_footer), height=1, style="class:footer")
    )

    app = Application(
        layout=Layout(HSplit(widgets)),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=output,
    )
    return await app.run_async()


# ---------------------------------------------------------------------------
# 2. tui_multi_select
# ---------------------------------------------------------------------------

async def tui_multi_select(
    title: str,
    choices: Sequence[Union[Tuple[Any, str], Tuple[Any, str, bool]]],
    *,
    subtitle: Optional[str] = None,
    info: Optional[str] = None,
    allow_cancel: bool = True,
    require_one: bool = False,
    confirm_label: str = "Confirm",
    input: Any = None,
    output: Any = None,
) -> Optional[List[Any]]:
    """Full-screen multi-choice checklist with non-TTY comma-list fallback.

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

    if not _use_ptk(input, output):
        print(f"\n{title}")
        if subtitle:
            print(subtitle)
        if info:
            print(info)
        if allow_cancel:
            print("  0) Cancel")
        for idx, (_val, label, pre) in enumerate(normalized, start=1):
            mark = "*" if pre else " "
            print(f"  {idx}) [{mark}] {label}")
        cancel_hint = ", 0 to cancel" if allow_cancel else ""
        raw = await prompt_text_async(
            f"Select number(s) separated by commas (or 'all'{cancel_hint}): ",
            allow_empty=True,
        )
        if raw is None:
            return None
        cleaned = raw.strip().lower()
        if allow_cancel and cleaned == "0":
            return None
        if not cleaned:
            pre_vals = [val for val, _lbl, pre in normalized if pre]
            if require_one:
                if pre_vals:
                    return pre_vals
                return None if allow_cancel else [normalized[0][0]]
            return pre_vals
        if cleaned == "none" and not require_one:
            return []
        if cleaned == "all":
            return [val for val, _lbl, _pre in normalized]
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

    def _render_list():
        frags: List[Tuple[str, str]] = []
        for idx, (_val, label, _pre) in enumerate(normalized):
            box = "[x]" if checked[idx] else "[ ]"
            prefix = " > " if idx == cursor else "   "
            row_style = "class:selected" if idx == cursor else ""
            if idx == cursor:
                frags.append(("[SetCursorPosition]", ""))
            frags.append((row_style, f"{prefix}{box} ({idx + 1}) "))
            frags.extend(_to_formatted_text(label, default_style=row_style))
            frags.append((row_style, "\n"))
        return frags

    def _render_footer():
        count = sum(1 for on in checked if on)
        hint = (
            f" [↑/↓/j/k] Move | [Space] Toggle | [a] All/None | "
            f"[Enter] {confirm_label} ({count} selected)"
        )
        if allow_cancel:
            hint += " | [Esc/q] Cancel"
        return [("class:footer", hint + " ")]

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

    @kb.add("home")
    def _home(event):
        nonlocal cursor
        cursor = 0

    @kb.add("end")
    def _end(event):
        nonlocal cursor
        cursor = len(normalized) - 1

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
        if not chosen and require_one:
            chosen = [normalized[cursor][0]]
        event.app.exit(result=chosen)

    if allow_cancel:
        @kb.add("escape", eager=True)
        @kb.add("q")
        @kb.add("c-c")
        def _cancel(event):
            event.app.exit(result=None)
    else:
        @kb.add("c-c")
        def _ctrl_c(event):
            event.app.exit(result=None)

    widgets = _build_header_widgets(title, subtitle=subtitle, info=info)
    widgets.append(Window(FormattedTextControl(_render_list), always_hide_cursor=True))
    widgets.append(
        Window(FormattedTextControl(_render_footer), height=1, style="class:footer")
    )

    app = Application(
        layout=Layout(HSplit(widgets)),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=output,
    )
    return await app.run_async()


# ---------------------------------------------------------------------------
# 3. tui_confirm
# ---------------------------------------------------------------------------

async def tui_confirm(
    title: str,
    message: str = "",
    *,
    default: bool = True,
    yes_label: str = "Yes",
    no_label: str = "No",
    subtitle: Optional[str] = None,
    info: Optional[str] = None,
    allow_cancel: bool = True,
    input: Any = None,
    output: Any = None,
) -> Optional[bool]:
    """Full-screen Yes/No confirmation card with non-TTY fallback.

    Returns ``True``, ``False``, or ``None`` if cancelled.
    """
    if not _use_ptk(input, output):
        if subtitle:
            print(subtitle)
        if info:
            print(info)
        if message and title and message != title:
            print(f"\n{title}")
            prompt_msg = message
        else:
            prompt_msg = message or title
        return await prompt_confirm_async(prompt_msg, default=default)

    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    selected = 0 if default else 1  # 0 = Yes, 1 = No

    def _render_body():
        frags: List[Tuple[str, str]] = [("", "\n")]
        if message:
            prefixed = "\n".join(
                f" {line}" if line else "" for line in str(message).replace("\r\n", "\n").splitlines()
            )
            frags.extend(_to_formatted_text(prefixed))
            frags.append(("", "\n\n"))
        yes_style = "class:button.focused" if selected == 0 else "class:button"
        no_style = "class:button.focused" if selected == 1 else "class:button"
        frags.append(("", "   "))
        if selected == 0:
            frags.append(("[SetCursorPosition]", ""))
        frags.append((yes_style, f"  {yes_label}  "))
        frags.append(("", "    "))
        if selected == 1:
            frags.append(("[SetCursorPosition]", ""))
        frags.append((no_style, f"  {no_label}  "))
        frags.append(("", "\n"))
        return frags

    def _render_footer():
        hint = f" [y] {yes_label} | [n] {no_label} | [←/→/↑/↓] Switch | [Enter] Confirm"
        if allow_cancel:
            hint += " | [Esc/q] Cancel"
        return [("class:footer", hint + " ")]

    kb = KeyBindings()

    @kb.add("y")
    @kb.add("Y")
    def _yes(event):
        event.app.exit(result=True)

    @kb.add("n")
    @kb.add("N")
    def _no(event):
        event.app.exit(result=False)

    @kb.add("left")
    @kb.add("right")
    @kb.add("up")
    @kb.add("down")
    @kb.add("h")
    @kb.add("l")
    @kb.add("j")
    @kb.add("k")
    @kb.add("tab")
    def _switch(event):
        nonlocal selected
        selected = 1 - selected

    @kb.add("enter")
    @kb.add("space")
    def _confirm(event):
        event.app.exit(result=(selected == 0))

    if allow_cancel:
        @kb.add("escape", eager=True)
        @kb.add("q")
        @kb.add("c-c")
        def _cancel(event):
            event.app.exit(result=None)
    else:
        @kb.add("c-c")
        def _ctrl_c(event):
            event.app.exit(result=None)

    widgets = _build_header_widgets(title, subtitle=subtitle, info=info)
    widgets.append(Window(FormattedTextControl(_render_body), wrap_lines=True, always_hide_cursor=True))
    widgets.append(
        Window(FormattedTextControl(_render_footer), height=1, style="class:footer")
    )

    app = Application(
        layout=Layout(HSplit(widgets)),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=output,
    )
    return await app.run_async()


# ---------------------------------------------------------------------------
# 4. tui_input
# ---------------------------------------------------------------------------

async def tui_input(
    title: str,
    prompt_label: str = "Value",
    *,
    subtitle: Optional[str] = None,
    info: Optional[str] = None,
    default: Any = "",
    password: bool = False,
    allow_empty: bool = False,
    digit: bool = False,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
    values: Optional[Sequence[Any]] = None,
    additional_values: Optional[Sequence[Any]] = None,
    validator: Optional[Callable[[Any], Optional[str]]] = None,
    input: Any = None,
    output: Any = None,
) -> Any:
    """Full-screen validated input box with non-TTY / predetermined_input fallback.

    Returns parsed ``int`` (when numeric) or ``str``, or ``None`` if cancelled.
    """
    default_str = "" if default is None else str(default)

    if not _use_ptk(input, output):
        if subtitle:
            print(subtitle)
        if info:
            print(info)
        if default_str and not password:
            prompt_msg = f"{prompt_label} [{default_str}]: "
        else:
            prompt_msg = f"{prompt_label}: "

        for _attempt in range(20):
            raw = await prompt_text_async(
                prompt_msg,
                default=default_str,
                password=password,
                allow_empty=True,
            )
            if raw is None:
                return None
            ok, parsed, err = _validate_value(
                raw,
                digit=digit,
                min_val=min_val,
                max_val=max_val,
                allow_empty=allow_empty,
                values=values,
                additional_values=additional_values,
                validator=validator,
            )
            if ok:
                return parsed
            print(err)
        return None

    from prompt_toolkit.application import Application
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.document import Document
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, VSplit, Window
    from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
    from prompt_toolkit.layout.processors import PasswordProcessor
    from prompt_toolkit.styles import Style

    error_msg = ""
    buf = Buffer(
        document=Document(default_str, cursor_position=len(default_str)),
        multiline=False,
    )

    def _on_text_changed(_buf):
        nonlocal error_msg
        if error_msg:
            error_msg = ""

    buf.on_text_changed += _on_text_changed

    processors = [PasswordProcessor()] if password else []
    input_window = Window(
        content=BufferControl(buffer=buf, input_processors=processors),
        height=1,
        style="class:input.focused",
    )

    kb = KeyBindings()

    @kb.add("enter")
    def _submit(event):
        nonlocal error_msg
        ok, parsed, err = _validate_value(
            buf.text,
            digit=digit,
            min_val=min_val,
            max_val=max_val,
            allow_empty=allow_empty,
            values=values,
            additional_values=additional_values,
            validator=validator,
        )
        if ok:
            event.app.exit(result=parsed)
        else:
            error_msg = err
            event.app.invalidate()

    @kb.add("escape", eager=True)
    @kb.add("c-c")
    def _cancel(event):
        event.app.exit(result=None)

    constraints: List[str] = []
    if min_val is not None and max_val is not None:
        constraints.append(f"{min_val}..{max_val}")
    elif min_val is not None:
        constraints.append(f">= {min_val}")
    elif max_val is not None:
        constraints.append(f"<= {max_val}")
    elif digit:
        constraints.append("integer")
    if allow_empty:
        constraints.append("optional")
    label_suffix = f" ({', '.join(constraints)})" if constraints else ""

    widgets = _build_header_widgets(title, subtitle=subtitle, info=info)
    widgets.append(Window(height=1))
    widgets.append(
        Window(
            FormattedTextControl(
                lambda: [("class:label.focused", f" {prompt_label}{label_suffix}:")]
            ),
            height=1,
        )
    )
    widgets.append(
        VSplit(
            [
                Window(FormattedTextControl("  > "), width=4, height=1, style="class:label.focused"),
                input_window,
                Window(width=2, height=1),
            ],
            height=1,
        )
    )
    widgets.append(Window(height=1))
    widgets.append(
        ConditionalContainer(
            Window(
                FormattedTextControl(lambda: [("class:error", f" ! {error_msg}")]),
                height=1,
            ),
            filter=Condition(lambda: bool(error_msg)),
        )
    )
    widgets.append(Window())  # Flexible spacer pushing footer to bottom
    widgets.append(
        Window(
            FormattedTextControl(
                lambda: [("class:footer", " [Enter] Submit | [Esc / Ctrl+C] Cancel ")]
            ),
            height=1,
            style="class:footer",
        )
    )

    app = Application(
        layout=Layout(HSplit(widgets), focused_element=input_window),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=output,
    )
    return await app.run_async()


# ---------------------------------------------------------------------------
# 5. tui_form
# ---------------------------------------------------------------------------

async def tui_form(
    title: str,
    fields: Sequence[Field],
    *,
    subtitle: Optional[str] = None,
    info: Optional[str] = None,
    submit_label: str = "Continue",
    input: Any = None,
    output: Any = None,
) -> Optional[Dict[str, Any]]:
    """Full-screen multi-field form with inline validation and non-TTY fallback.

    Returns a ``dict`` mapping ``field.key -> typed_value``, or ``None`` if cancelled.
    """
    field_list = list(fields)
    if not field_list:
        return {}

    if not _use_ptk(input, output):
        print(f"\n{title}")
        if subtitle:
            print(subtitle)
        if info:
            print(info)
        result: Dict[str, Any] = {}
        for f in field_list:
            if f.help_text:
                print(f"  ({f.help_text})")
            if f.kind == "bool":
                for _attempt in range(20):
                    val = await tui_confirm(
                        f.label,
                        default=bool(f.default),
                        allow_cancel=True,
                    )
                    if val is None:
                        return None
                    if f.validator is not None:
                        err = f.validator(bool(val))
                        if err:
                            print(err)
                            continue
                    result[f.key] = bool(val)
                    break
                else:
                    return None
            elif f.kind == "select":
                opts = list(f.choices or [])
                if not opts:
                    result[f.key] = f.default
                    continue
                def_idx = 0
                for idx, (cval, _clbl) in enumerate(opts):
                    if cval == f.default:
                        def_idx = idx
                        break
                for _attempt in range(20):
                    val = await tui_select(
                        f.label,
                        opts,
                        allow_cancel=True,
                        default_index=def_idx,
                    )
                    if val is None:
                        return None
                    if f.validator is not None:
                        err = f.validator(val)
                        if err:
                            print(err)
                            continue
                    result[f.key] = val
                    break
                else:
                    return None
            elif f.kind == "int":
                eff_allow_empty = bool(f.allow_empty) and not bool(f.required)
                val = await tui_input(
                    f.label,
                    f.label,
                    default=f.default,
                    digit=True,
                    min_val=f.min_val,
                    max_val=f.max_val,
                    allow_empty=eff_allow_empty,
                    validator=(
                        (lambda v, _v=f.validator, _ae=eff_allow_empty: _v(None if (v == "" and _ae) else v))
                        if f.validator is not None
                        else None
                    ),
                )
                if val is None:
                    return None
                result[f.key] = None if (val == "" and eff_allow_empty) else val
            else:
                eff_allow_empty = bool(f.allow_empty) and not bool(f.required)
                val = await tui_input(
                    f.label,
                    f.label,
                    default=f.default,
                    password=(f.kind == "password"),
                    allow_empty=eff_allow_empty,
                    validator=f.validator,
                )
                if val is None:
                    return None
                result[f.key] = val
        return result

    from prompt_toolkit.application import Application
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.document import Document
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import (
        ConditionalContainer,
        HSplit,
        Layout,
        ScrollablePane,
        VSplit,
        Window,
    )
    from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
    from prompt_toolkit.layout.processors import PasswordProcessor
    from prompt_toolkit.styles import Style

    n_fields = len(field_list)
    total_focusables = n_fields + 2  # fields + Submit + Cancel
    focus_index = 0
    error_msg = ""

    buffers: Dict[int, Buffer] = {}
    bool_vals: Dict[int, bool] = {}
    select_opts: Dict[int, List[Tuple[Any, str]]] = {}
    select_idx: Dict[int, int] = {}
    controls: List[Window] = []
    form_rows: List[Any] = []

    def _clear_error(_buf=None):
        nonlocal error_msg
        if error_msg:
            error_msg = ""

    label_width = min(32, max((len(f.label) for f in field_list), default=10) + 3)

    for idx, f in enumerate(field_list):
        if f.kind in ("text", "int", "password"):
            init_text = "" if f.default is None else str(f.default)
            buf = Buffer(
                document=Document(init_text, cursor_position=len(init_text)),
                multiline=False,
            )
            buf.on_text_changed += _clear_error
            buffers[idx] = buf
            processors = [PasswordProcessor()] if f.kind == "password" else []
            ctrl_win = Window(
                content=BufferControl(buffer=buf, input_processors=processors),
                height=1,
                style=lambda i=idx: "class:input.focused" if focus_index == i else "class:input",
            )
            controls.append(ctrl_win)
        elif f.kind == "bool":
            bool_vals[idx] = bool(f.default)

            def _make_bool_render(i=idx):
                def _render():
                    st = "class:toggle.focused" if focus_index == i else "class:toggle"
                    mark = "[x] Yes" if bool_vals[i] else "[ ] No "
                    return [(st, f" {mark} ")]
                return _render

            ctrl_win = Window(
                content=FormattedTextControl(_make_bool_render(), focusable=True),
                height=1,
            )
            controls.append(ctrl_win)
        elif f.kind == "select":
            opts = [(v, str(lbl)) for v, lbl in (f.choices or [])]
            select_opts[idx] = opts
            start_pos = 0
            for j, (v, _lbl) in enumerate(opts):
                if v == f.default:
                    start_pos = j
                    break
            select_idx[idx] = start_pos

            def _make_sel_render(i=idx):
                def _render():
                    st = "class:toggle.focused" if focus_index == i else "class:toggle"
                    cur_opts = select_opts[i]
                    if not cur_opts:
                        return [(st, " (no options) ")]
                    pos = select_idx[i]
                    lbl = cur_opts[pos][1]
                    return [(st, f" < {lbl} > ({pos + 1}/{len(cur_opts)}) ")]
                return _render

            ctrl_win = Window(
                content=FormattedTextControl(_make_sel_render(), focusable=True),
                height=1,
            )
            controls.append(ctrl_win)

        def _make_label_render(i=idx, lbl_text=f.label, req=f.required):
            def _render():
                st = "class:label.focused" if focus_index == i else "class:label"
                marker = "*" if req else " "
                prefix = ">" if focus_index == i else " "
                return [(st, f"{prefix} {lbl_text}{marker}:")]
            return _render

        form_rows.append(
            VSplit(
                [
                    Window(
                        FormattedTextControl(_make_label_render()),
                        width=label_width,
                        height=1,
                    ),
                    ctrl_win,
                    Window(width=2, height=1),
                ],
                height=1,
            )
        )
        if f.help_text:
            form_rows.append(
                Window(
                    FormattedTextControl(
                        lambda h=f.help_text: [("class:help", f"{' ' * label_width}{h}")]
                    ),
                    height=1,
                )
            )

    submit_win = Window(
        content=FormattedTextControl(
            lambda: [
                (
                    "class:button.focused" if focus_index == n_fields else "class:button",
                    f"  {submit_label}  ",
                )
            ],
            focusable=True,
        ),
        height=1,
        width=len(submit_label) + 4,
    )
    cancel_win = Window(
        content=FormattedTextControl(
            lambda: [
                (
                    "class:button.focused" if focus_index == n_fields + 1 else "class:button",
                    "  Cancel  ",
                )
            ],
            focusable=True,
        ),
        height=1,
        width=10,
    )
    controls.append(submit_win)
    controls.append(cancel_win)

    form_rows.append(Window(height=1))
    form_rows.append(
        VSplit(
            [
                Window(width=2, height=1),
                submit_win,
                Window(width=3, height=1),
                cancel_win,
                Window(height=1),
            ],
            height=1,
        )
    )

    def _set_focus(app_obj, new_idx: int) -> None:
        nonlocal focus_index
        focus_index = new_idx % total_focusables
        app_obj.layout.focus(controls[focus_index])

    def _try_submit(app_obj) -> None:
        nonlocal error_msg
        parsed_result: Dict[str, Any] = {}
        for i, f in enumerate(field_list):
            if f.kind == "bool":
                val: Any = bool_vals[i]
                if f.validator is not None:
                    err = f.validator(val)
                    if err:
                        error_msg = f"{f.label}: {err}"
                        _set_focus(app_obj, i)
                        app_obj.invalidate()
                        return
                parsed_result[f.key] = val
            elif f.kind == "select":
                opts = select_opts[i]
                val = opts[select_idx[i]][0] if opts else None
                if f.required and val is None:
                    error_msg = f"{f.label}: Selection is required."
                    _set_focus(app_obj, i)
                    app_obj.invalidate()
                    return
                if f.validator is not None:
                    err = f.validator(val)
                    if err:
                        error_msg = f"{f.label}: {err}"
                        _set_focus(app_obj, i)
                        app_obj.invalidate()
                        return
                parsed_result[f.key] = val
            else:
                raw = buffers[i].text
                eff_allow_empty = bool(f.allow_empty) and not bool(f.required)
                ok, parsed, err = _validate_value(
                    raw,
                    digit=(f.kind == "int"),
                    min_val=f.min_val if f.kind == "int" else None,
                    max_val=f.max_val if f.kind == "int" else None,
                    allow_empty=eff_allow_empty,
                    empty_value=None if f.kind == "int" else "",
                    validator=f.validator,
                )
                if not ok:
                    error_msg = f"{f.label}: {err}"
                    _set_focus(app_obj, i)
                    app_obj.invalidate()
                    return
                parsed_result[f.key] = parsed
        app_obj.exit(result=parsed_result)

    is_bool_focused = Condition(
        lambda: focus_index < n_fields and field_list[focus_index].kind == "bool"
    )
    is_select_focused = Condition(
        lambda: focus_index < n_fields and field_list[focus_index].kind == "select"
    )
    is_action_focused = Condition(lambda: focus_index >= n_fields)

    kb = KeyBindings()

    @kb.add("tab")
    @kb.add("down")
    def _next_field(event):
        _set_focus(event.app, focus_index + 1)

    @kb.add("s-tab")
    @kb.add("up")
    def _prev_field(event):
        _set_focus(event.app, focus_index - 1)

    @kb.add("space", filter=is_bool_focused)
    @kb.add("left", filter=is_bool_focused)
    @kb.add("right", filter=is_bool_focused)
    def _toggle_bool(event):
        bool_vals[focus_index] = not bool_vals[focus_index]
        _clear_error()

    @kb.add("y", filter=is_bool_focused)
    @kb.add("Y", filter=is_bool_focused)
    def _bool_yes(event):
        bool_vals[focus_index] = True
        _clear_error()

    @kb.add("n", filter=is_bool_focused)
    @kb.add("N", filter=is_bool_focused)
    def _bool_no(event):
        bool_vals[focus_index] = False
        _clear_error()

    @kb.add("space", filter=is_select_focused)
    @kb.add("right", filter=is_select_focused)
    def _select_next(event):
        opts = select_opts[focus_index]
        if opts:
            select_idx[focus_index] = (select_idx[focus_index] + 1) % len(opts)
            _clear_error()

    @kb.add("left", filter=is_select_focused)
    def _select_prev(event):
        opts = select_opts[focus_index]
        if opts:
            select_idx[focus_index] = (select_idx[focus_index] - 1) % len(opts)
            _clear_error()

    @kb.add("left", filter=is_action_focused)
    @kb.add("right", filter=is_action_focused)
    def _switch_buttons(event):
        _set_focus(event.app, n_fields + 1 if focus_index == n_fields else n_fields)

    @kb.add("space", filter=is_action_focused)
    def _press_button(event):
        if focus_index == n_fields + 1:
            event.app.exit(result=None)
        else:
            _try_submit(event.app)

    @kb.add("enter")
    def _enter(event):
        if focus_index == n_fields + 1:
            event.app.exit(result=None)
        elif focus_index == n_fields or focus_index == n_fields - 1:
            _try_submit(event.app)
        else:
            _set_focus(event.app, focus_index + 1)

    @kb.add("c-s")
    def _ctrl_s(event):
        _try_submit(event.app)

    @kb.add("escape", eager=True)
    @kb.add("c-c")
    def _cancel(event):
        event.app.exit(result=None)

    widgets = _build_header_widgets(title, subtitle=subtitle, info=info)
    widgets.append(Window(height=1))
    widgets.append(ScrollablePane(HSplit(form_rows)))
    widgets.append(
        ConditionalContainer(
            Window(
                FormattedTextControl(lambda: [("class:error", f" ! {error_msg}")]),
                height=1,
            ),
            filter=Condition(lambda: bool(error_msg)),
        )
    )
    widgets.append(
        Window(
            FormattedTextControl(
                lambda: [
                    (
                        "class:footer",
                        " [Tab/↑/↓] Next/Prev | [Space/←/→] Toggle | "
                        "[Enter] Next/Submit | [Ctrl+S] Submit | [Esc/Ctrl+C] Cancel ",
                    )
                ]
            ),
            height=1,
            style="class:footer",
        )
    )

    app = Application(
        layout=Layout(HSplit(widgets), focused_element=controls[0]),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=output,
    )
    return await app.run_async()


# ---------------------------------------------------------------------------
# 6. tui_view
# ---------------------------------------------------------------------------

async def tui_view(
    title: str,
    content: str,
    *,
    subtitle: Optional[str] = None,
    footer: Optional[str] = None,
    input: Any = None,
    output: Any = None,
) -> None:
    """Full-screen scrollable plain/ANSI content viewer with non-TTY fallback."""
    if not _use_ptk(input, output):
        if title:
            print(f"\n{title}")
        if subtitle:
            print(subtitle)
        print(content)
        await enter_async()
        return

    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text.utils import split_lines
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    formatted = _to_formatted_text(content)
    lines = list(split_lines(formatted)) if formatted else [[]]
    total_lines = len(lines)
    scroll_offset = 0

    def _page_size(app_obj) -> int:
        try:
            rows = app_obj.output.get_size().rows
        except Exception:
            rows = 24
        return max(5, rows - 5)

    def _max_scroll(app_obj) -> int:
        return max(0, total_lines - _page_size(app_obj))

    def _render_body():
        visible = lines[scroll_offset:]
        out: List[Tuple[str, str]] = []
        for idx, line_frags in enumerate(visible):
            out.append(("", " "))
            out.extend(line_frags)
            if idx < len(visible) - 1:
                out.append(("", "\n"))
        return out

    def _render_footer():
        if footer is not None:
            return [("class:footer", f" {footer} ")]
        cur_line = min(total_lines, scroll_offset + 1)
        return [
            (
                "class:footer",
                f" [↑/↓/j/k/PgUp/PgDn/Home/End] Scroll (Line {cur_line}/{total_lines}) "
                "| [Enter / q / Esc] Close ",
            )
        ]

    kb = KeyBindings()

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal scroll_offset
        scroll_offset = max(0, scroll_offset - 1)

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal scroll_offset
        scroll_offset = min(_max_scroll(event.app), scroll_offset + 1)

    @kb.add("pageup")
    @kb.add("b")
    def _pgup(event):
        nonlocal scroll_offset
        scroll_offset = max(0, scroll_offset - _page_size(event.app))

    @kb.add("pagedown")
    @kb.add("space")
    @kb.add("f")
    def _pgdn(event):
        nonlocal scroll_offset
        scroll_offset = min(_max_scroll(event.app), scroll_offset + _page_size(event.app))

    @kb.add("home")
    @kb.add("g")
    def _home(event):
        nonlocal scroll_offset
        scroll_offset = 0

    @kb.add("end")
    @kb.add("G")
    def _end(event):
        nonlocal scroll_offset
        scroll_offset = _max_scroll(event.app)

    @kb.add("enter")
    @kb.add("q")
    @kb.add("escape", eager=True)
    @kb.add("c-c")
    def _close(event):
        event.app.exit(result=None)

    widgets = _build_header_widgets(title, subtitle=subtitle)
    widgets.append(
        Window(FormattedTextControl(_render_body), wrap_lines=True, always_hide_cursor=True)
    )
    widgets.append(
        Window(FormattedTextControl(_render_footer), height=1, style="class:footer")
    )

    app = Application(
        layout=Layout(HSplit(widgets)),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=output,
    )
    await app.run_async()


# ---------------------------------------------------------------------------
# 7. tui_message
# ---------------------------------------------------------------------------

async def tui_message(
    title: str,
    body: str = "",
    *,
    level: str = "info",
    wait_enter: bool = True,
    input: Any = None,
    output: Any = None,
) -> None:
    """Full-screen styled status card (info / success / warning / error)."""
    norm_level = level if level in _VALID_LEVELS else "info"

    if not _use_ptk(input, output):
        if body:
            print(body)
        elif title:
            print(title)
        if wait_enter:
            await enter_async()
        return

    from prompt_toolkit.application import Application
    from prompt_toolkit.formatted_text.utils import split_lines
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.styles import Style

    badge = _LEVEL_BADGES[norm_level]
    badge_style = f"class:card.{norm_level}"
    formatted_body = _to_formatted_text(body)
    body_lines = list(split_lines(formatted_body)) if formatted_body else []
    scroll_offset = 0

    def _render_card():
        frags: List[Tuple[str, str]] = [
            ("", "\n"),
            (badge_style, f" {badge} {title}\n"),
            ("", "\n"),
        ]
        visible = body_lines[scroll_offset:]
        for idx, line_frags in enumerate(visible):
            frags.append(("", " "))
            frags.extend(line_frags)
            if idx < len(visible) - 1:
                frags.append(("", "\n"))
        return frags

    footer_text = (
        " [Enter / q / Esc] Continue " if wait_enter else " Working... "
    )

    kb = KeyBindings()

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal scroll_offset
        scroll_offset = max(0, scroll_offset - 1)

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal scroll_offset
        if body_lines:
            scroll_offset = min(max(0, len(body_lines) - 1), scroll_offset + 1)

    @kb.add("enter")
    @kb.add("space")
    @kb.add("q")
    @kb.add("escape", eager=True)
    @kb.add("c-c")
    def _close(event):
        event.app.exit(result=None)

    widgets = _build_header_widgets(title)
    widgets.append(
        Window(FormattedTextControl(_render_card), wrap_lines=True, always_hide_cursor=True)
    )
    widgets.append(
        Window(
            FormattedTextControl(lambda: [("class:footer", footer_text)]),
            height=1,
            style="class:footer",
        )
    )

    app = Application(
        layout=Layout(HSplit(widgets)),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=output,
    )

    if not wait_enter:
        exited = False

        def _auto_exit(app_obj):
            nonlocal exited
            if not exited and app_obj.is_running and not app_obj.is_done:
                exited = True
                app_obj.exit(result=None)

        app.after_render += _auto_exit

    await app.run_async()


# ---------------------------------------------------------------------------
# 8. tui_enter
# ---------------------------------------------------------------------------

async def tui_enter(msg: str = "\n[Enter]") -> None:
    """Pause helper: delegates to ``enter_async`` on non-TTY / standalone calls.

    Note: :func:`tui_message` (with ``wait_enter=True``) and :func:`tui_view`
    already wait for Enter via their full-screen footer on TTY, so callers using
    those components do not need an extra ``await tui_enter()``.
    """
    await enter_async(msg)


__all__ = [
    "TUI_STYLE",
    "Field",
    "tui_active",
    "tui_select",
    "tui_multi_select",
    "tui_confirm",
    "tui_input",
    "tui_form",
    "tui_view",
    "tui_message",
    "tui_enter",
]

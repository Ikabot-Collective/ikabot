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

from contextlib import contextmanager
from dataclasses import dataclass
import re
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple, Union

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
    "selected": "bg:#a8a8a8 fg:#111111",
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
    "toggle.focused": "bg:#a8a8a8 fg:#111111",
    "button": "bg:#333333 fg:#ffffff",
    "button.focused": "bg:#006699 fg:#ffffff bold",
    "card.info": "bold fg:ansicyan",
    "card.success": "bold fg:#55ff55",
    "card.warning": "bold fg:#ffff55",
    "card.error": "bold fg:#ff5555",
}

_VALID_FIELD_KINDS = frozenset(
    {"text", "int", "bool", "select", "password", "multi_select"}
)
_VALID_LEVELS = frozenset({"info", "success", "warning", "error"})
_LEVEL_BADGES = {
    "info": "[INFO]",
    "success": "[SUCCESS]",
    "warning": "[WARNING]",
    "error": "[ERROR]",
}
_CANCEL_SENTINEL = object()
_UNSET = object()
_ANSI_ESC_RE = re.compile(r"\x1b\[")
_active_tui_output: Optional[Any] = None
_alt_screen_registered: bool = False


class _PersistentAltScreenOutput:
    """Proxy wrapping a prompt_toolkit Output so consecutive full-screen
    Applications remain inside a single alternate screen buffer without
    flashing the user's shell between screens."""

    def __init__(self, real_output: Any) -> None:
        self._real = real_output

    def enter_alternate_screen(self) -> None:
        self._real.erase_screen()
        self._real.cursor_goto(0, 0)

    def quit_alternate_screen(self) -> None:
        # Stay in alternate screen until tui_screen_session exits.
        pass

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def _ensure_alt_screen_registered() -> None:
    """Lazily register ``_PersistentAltScreenOutput`` as a ``prompt_toolkit.output.Output``."""
    global _alt_screen_registered
    if _alt_screen_registered:
        return
    from prompt_toolkit.output import Output

    Output.register(_PersistentAltScreenOutput)
    _alt_screen_registered = True


def get_tui_output(explicit_output: Any = None) -> Any:
    """Return ``explicit_output`` if provided, else the active persistent TUI output."""
    if explicit_output is not None:
        return explicit_output
    return _active_tui_output


@contextmanager
def suspend_tui_screen() -> Iterator[None]:
    """Temporarily exit the persistent alternate screen buffer so legacy CLI
    flows (raw ``print()``, ``input()``, ``os.system("cls")``, subprocesses)
    can interact with the primary terminal buffer, then restore the alternate
    screen on exit.

    When ``_active_tui_output is None``, yields ``None`` as a no-op without
    importing ``prompt_toolkit``. Safe to nest.
    """
    global _active_tui_output
    proxy = _active_tui_output
    if proxy is None:
        yield None
        return

    real_out = getattr(proxy, "_real", proxy)
    _active_tui_output = None
    try:
        real_out.show_cursor()
    except Exception:
        pass
    try:
        real_out.reset_attributes()
    except Exception:
        pass
    try:
        real_out.quit_alternate_screen()
    except Exception:
        pass
    try:
        real_out.flush()
    except Exception:
        pass
    try:
        yield None
    finally:
        try:
            real_out.enter_alternate_screen()
        except Exception:
            pass
        try:
            real_out.erase_screen()
        except Exception:
            pass
        try:
            real_out.cursor_goto(0, 0)
        except Exception:
            pass
        try:
            real_out.flush()
        except Exception:
            pass
        _active_tui_output = proxy


@contextmanager
def tui_screen_session(output: Any = None) -> Iterator[Optional[Any]]:
    """Keep the terminal in a single alternate screen buffer across TUI screens.

    On non-TTY / CI pipes (with no explicit ``output``), yields ``None`` without
    importing ``prompt_toolkit``.
    """
    global _active_tui_output
    if output is None and not is_interactive_tty():
        yield None
        return

    owns_session = output is not None or _active_tui_output is None
    if not owns_session:
        yield _active_tui_output
        return

    _ensure_alt_screen_registered()

    if output is not None:
        real_out = output
    else:
        from prompt_toolkit.output.defaults import create_output

        real_out = create_output()

    prev_output = _active_tui_output
    proxy = _PersistentAltScreenOutput(real_out)
    real_out.enter_alternate_screen()
    real_out.erase_screen()
    real_out.cursor_goto(0, 0)
    real_out.flush()
    _active_tui_output = proxy
    try:
        yield proxy
    finally:
        _active_tui_output = prev_output
        try:
            real_out.show_cursor()
        except Exception:
            pass
        try:
            real_out.reset_attributes()
        except Exception:
            pass
        try:
            real_out.quit_alternate_screen()
        except Exception:
            pass
        try:
            real_out.flush()
        except Exception:
            pass


def render_tui_loading(title: str, message: str = "Loading...") -> None:
    """Render a minimal loading header + message inside the persistent alt-screen.

    No-op on non-TTY / when no ``tui_screen_session`` is active (never imports
    ``prompt_toolkit`` on non-TTY pipes).
    """
    out = _active_tui_output
    if out is None:
        return
    try:
        from prompt_toolkit.formatted_text import FormattedText
        from prompt_toolkit.output import Output
        from prompt_toolkit.shortcuts import print_formatted_text
        from prompt_toolkit.styles import Style

        width = 80
        try:
            size = out.get_size()
            if size and size.columns:
                width = max(1, int(size.columns))
        except Exception:
            pass
        header = _format_header_bar(title)
        padded_header = header[:width].ljust(width)
        target_out = out if isinstance(out, Output) else getattr(out, "_real", out)
        out.erase_screen()
        out.cursor_goto(0, 0)
        out.hide_cursor()
        print_formatted_text(
            FormattedText(
                [
                    ("class:status", padded_header + "\n"),
                    ("class:divider", "-" * width + "\n"),
                    ("", "\n"),
                    ("class:subtitle", f"  {message}\n"),
                ]
            ),
            style=Style.from_dict(TUI_STYLE),
            output=target_out,
            end="",
        )
    except Exception:
        try:
            out.show_cursor()
        except Exception:
            pass
    finally:
        try:
            out.flush()
        except Exception:
            pass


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
    require_one: bool = False
    visible_when: Optional[Callable[[Dict[str, Any]], bool]] = None
    choices_fn: Optional[Callable[[Dict[str, Any]], Sequence[Tuple[Any, str]]]] = None
    indent: int = 0
    section: Optional[str] = None

    def __post_init__(self) -> None:
        if self.kind not in _VALID_FIELD_KINDS:
            raise ValueError(
                f"Unsupported Field.kind {self.kind!r}; expected one of {sorted(_VALID_FIELD_KINDS)}"
            )
        self.indent = max(0, int(self.indent or 0))


def _normalize_multi_default(default: Any) -> List[Any]:
    if default in (None, ""):
        return []
    if isinstance(default, (list, tuple, set, frozenset)):
        return list(default)
    return [default]


def _normalized_field_default(field: Field) -> Any:
    if field.kind == "bool":
        return bool(field.default)
    if field.kind == "multi_select":
        return _normalize_multi_default(field.default)
    if field.kind == "int":
        if field.default in ("", None):
            return None
        return int(field.default)
    return field.default


def _normalize_choices(raw_choices: Optional[Sequence[Any]]) -> List[Tuple[Any, str]]:
    return [(item[0], str(item[1])) for item in (raw_choices or [])]


def _extract_preselected(raw_choices: Optional[Sequence[Any]]) -> List[Any]:
    return [
        item[0]
        for item in (raw_choices or [])
        if len(item) >= 3 and bool(item[2])
    ]


def _parse_live_int(raw: str) -> Optional[int]:
    stripped = raw.strip()
    if not stripped:
        return None
    if re.fullmatch(r"-?\d+", stripped):
        try:
            return int(stripped)
        except ValueError:
            return None
    return None


def tui_active() -> bool:
    """Return True when interactive full-screen TUI mode is active."""
    return is_interactive_tty()


def _use_ptk(input_obj: Any, output_obj: Any) -> bool:
    return is_interactive_tty() or (
        input_obj is not None and get_tui_output(output_obj) is not None
    )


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
        allow_neg = min_val is None or min_val < 0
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
    info_getter: Optional[Callable[[], Optional[str]]] = None,
) -> List[Any]:
    """Construct the shared header / subtitle / info / divider widgets (TTY only)."""
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.layout import ConditionalContainer, Window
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
    if info_getter is not None:
        static_info = str(info).replace("\r\n", "\n") if info else ""

        def _effective_info() -> str:
            dyn = info_getter()
            dyn_text = str(dyn).replace("\r\n", "\n") if dyn else ""
            if static_info and dyn_text:
                return f"{static_info}\n{dyn_text}"
            return dyn_text or static_info

        def _render_dyn_info() -> List[Tuple[str, str]]:
            txt = _effective_info()
            if not txt:
                return []
            prefixed = "\n".join(f" {line}" if line else "" for line in txt.splitlines())
            return _to_formatted_text(prefixed, default_style="class:info")

        widgets.append(
            ConditionalContainer(
                Window(
                    FormattedTextControl(_render_dyn_info),
                    height=Dimension(max=8),
                    dont_extend_height=True,
                    wrap_lines=True,
                ),
                filter=Condition(lambda: bool(_effective_info())),
            )
        )
    elif info:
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
        output=get_tui_output(output),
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
        for _attempt in range(20):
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
                if re.fullmatch(r"\d+", token):
                    idx = int(token)
                    if 1 <= idx <= len(normalized) and idx not in seen:
                        seen.add(idx)
                        picked.append(normalized[idx - 1][0])
            if require_one and not picked:
                print("Select at least one option.")
                continue
            return picked
        return None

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
        output=get_tui_output(output),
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
        output=get_tui_output(output),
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
        output=get_tui_output(output),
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
    info_fn: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None,
    submit_label: str = "Continue",
    input: Any = None,
    output: Any = None,
) -> Optional[Dict[str, Any]]:
    """Full-screen dynamic multi-field form with inline validation and non-TTY fallback.

    Supports reactive ``visible_when``, dynamic ``choices_fn``, inline
    ``multi_select``, ``indent``, ``section`` sub-headers, live ``info_fn``,
    and scrollable form body.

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
        live_vals: Dict[str, Any] = {
            f.key: _normalized_field_default(f) for f in field_list
        }
        if info_fn is not None:
            preview_vals = dict(live_vals)
            for f in field_list:
                if f.visible_when is not None and not f.visible_when(dict(preview_vals)):
                    preview_vals[f.key] = _normalized_field_default(f)
                    continue
                if f.kind == "select":
                    raw_opts = (
                        f.choices_fn(dict(preview_vals))
                        if f.choices_fn is not None
                        else f.choices
                    )
                    opts = _normalize_choices(raw_opts)
                    if opts:
                        matched = next((v for v, _l in opts if v == f.default), _UNSET)
                        preview_vals[f.key] = opts[0][0] if matched is _UNSET else matched
                    else:
                        preview_vals[f.key] = None
            dyn_info = info_fn(preview_vals)
            if dyn_info:
                print(dyn_info)

        result: Dict[str, Any] = {}
        active_section: Optional[str] = None
        printed_section: Optional[str] = None
        for f in field_list:
            if f.section == "":
                active_section = None
            elif f.section is not None:
                active_section = f.section

            if f.visible_when is not None and not f.visible_when(dict(live_vals)):
                norm_def = _normalized_field_default(f)
                result[f.key] = norm_def
                live_vals[f.key] = norm_def
                continue

            if active_section is not None and active_section != printed_section:
                print(f"\n{active_section}")
                printed_section = active_section

            pad = " " * f.indent
            if f.help_text:
                print(f"{pad}  ({f.help_text})")
            if f.kind == "bool":
                for _attempt in range(20):
                    val = await tui_confirm(
                        f"{pad}{f.label}",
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
                    live_vals[f.key] = bool(val)
                    break
                else:
                    return None
            elif f.kind == "select":
                raw_opts = (
                    f.choices_fn(dict(live_vals))
                    if f.choices_fn is not None
                    else f.choices
                )
                opts = _normalize_choices(raw_opts)
                if not opts:
                    if f.required:
                        print("Selection is required.")
                        return None
                    empty_sel = None if f.choices_fn is not None else f.default
                    result[f.key] = empty_sel
                    live_vals[f.key] = empty_sel
                    continue
                def_idx = 0
                for idx, (cval, _clbl) in enumerate(opts):
                    if cval == f.default:
                        def_idx = idx
                        break
                for _attempt in range(20):
                    val = await tui_select(
                        f"{pad}{f.label}",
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
                    live_vals[f.key] = val
                    break
                else:
                    return None
            elif f.kind == "multi_select":
                raw_opts = (
                    f.choices_fn(dict(live_vals))
                    if f.choices_fn is not None
                    else f.choices
                )
                pre_defaults = _normalize_multi_default(f.default)
                ms_choices: List[Tuple[Any, str, bool]] = []
                for item in (raw_opts or []):
                    pre = (len(item) >= 3 and bool(item[2])) or (
                        item[0] in pre_defaults
                    )
                    ms_choices.append((item[0], str(item[1]), pre))
                if not ms_choices:
                    if f.require_one or f.required:
                        print("Select at least one option.")
                        return None
                    result[f.key] = []
                    live_vals[f.key] = []
                    continue
                for _attempt in range(20):
                    val = await tui_multi_select(
                        f"{pad}{f.label}",
                        ms_choices,
                        allow_cancel=True,
                        require_one=bool(f.require_one or f.required),
                    )
                    if val is None:
                        return None
                    if (f.require_one or f.required) and not val:
                        print("Select at least one option.")
                        continue
                    if f.validator is not None:
                        err = f.validator(val)
                        if err:
                            print(err)
                            continue
                    chosen_list = list(val)
                    result[f.key] = chosen_list
                    live_vals[f.key] = chosen_list
                    break
                else:
                    return None
            elif f.kind == "int":
                eff_allow_empty = bool(f.allow_empty) and not bool(f.required)
                val = await tui_input(
                    f"{pad}{f.label}",
                    f"{pad}{f.label}",
                    default=f.default,
                    digit=True,
                    min_val=f.min_val,
                    max_val=f.max_val,
                    allow_empty=eff_allow_empty,
                    validator=(
                        (
                            lambda v, _v=f.validator, _ae=eff_allow_empty: _v(
                                None if (v == "" and _ae) else v
                            )
                        )
                        if f.validator is not None
                        else None
                    ),
                )
                if val is None:
                    return None
                parsed_int = None if (val == "" and eff_allow_empty) else val
                result[f.key] = parsed_int
                live_vals[f.key] = parsed_int
            else:
                eff_allow_empty = bool(f.allow_empty) and not bool(f.required)
                val = await tui_input(
                    f"{pad}{f.label}",
                    f"{pad}{f.label}",
                    default=f.default,
                    password=(f.kind == "password"),
                    allow_empty=eff_allow_empty,
                    validator=f.validator,
                )
                if val is None:
                    return None
                result[f.key] = val
                live_vals[f.key] = val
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
    from prompt_toolkit.layout.dimension import Dimension
    from prompt_toolkit.layout.processors import PasswordProcessor
    from prompt_toolkit.styles import Style

    n_fields = len(field_list)
    focus_index = 0
    error_msg = ""
    app_ref: List[Any] = [None]

    visible: List[bool] = [True] * n_fields
    buffers: Dict[int, Buffer] = {}
    bool_vals: Dict[int, bool] = {}
    select_opts: Dict[int, List[Tuple[Any, str]]] = {}
    select_idx: Dict[int, int] = {}
    select_val: Dict[int, Any] = {}
    multi_opts: Dict[int, List[Tuple[Any, str]]] = {}
    multi_selected: Dict[int, List[Any]] = {}
    multi_cursor: Dict[int, int] = {}
    multi_initialized: Dict[int, bool] = {}
    live_vals: Dict[str, Any] = {}
    controls: List[Window] = []
    form_rows: List[Any] = []

    def _clear_error(_buf=None) -> None:
        nonlocal error_msg
        if error_msg:
            error_msg = ""

    def _field_live_value(i: int) -> Any:
        f = field_list[i]
        if f.kind == "bool":
            return bool_vals[i]
        if f.kind == "select":
            return None if select_val[i] is _UNSET else select_val[i]
        if f.kind == "multi_select":
            cur_opts = multi_opts[i]
            return [v for v, _lbl in cur_opts if v in multi_selected[i]]
        if f.kind == "int":
            return _parse_live_int(buffers[i].text)
        return buffers[i].text

    def _reconcile_select(i: int, opts: List[Tuple[Any, str]]) -> None:
        select_opts[i] = opts
        if not opts:
            select_idx[i] = 0
            select_val[i] = None
            return
        cur_v = select_val[i]
        if cur_v is not _UNSET:
            for j, (v, _lbl) in enumerate(opts):
                if v == cur_v:
                    select_idx[i] = j
                    select_val[i] = v
                    return
        select_idx[i] = 0
        select_val[i] = opts[0][0]

    def _sync_state(app_obj: Any = None) -> Dict[str, Any]:
        nonlocal focus_index
        vals: Dict[str, Any] = {}
        for i, f in enumerate(field_list):
            vals[f.key] = (
                _field_live_value(i) if visible[i] else _normalized_field_default(f)
            )

        for _pass in range(3):
            changed = False
            for i, f in enumerate(field_list):
                vis = (
                    True
                    if f.visible_when is None
                    else bool(f.visible_when(dict(vals)))
                )
                if vis != visible[i]:
                    visible[i] = vis
                    changed = True

                if not vis:
                    new_val = _normalized_field_default(f)
                else:
                    if f.kind == "select":
                        if f.choices_fn is not None:
                            raw_opts = f.choices_fn(dict(vals))
                            _reconcile_select(i, _normalize_choices(raw_opts))
                        else:
                            _reconcile_select(i, select_opts[i])
                    elif f.kind == "multi_select":
                        if f.choices_fn is not None:
                            raw_opts = f.choices_fn(dict(vals))
                            opts = _normalize_choices(raw_opts)
                            multi_opts[i] = opts
                            if not multi_initialized[i]:
                                multi_initialized[i] = True
                                if not multi_selected[i]:
                                    multi_selected[i] = _extract_preselected(raw_opts)
                            if opts:
                                multi_cursor[i] = min(
                                    multi_cursor[i], len(opts) - 1
                                )
                            else:
                                multi_cursor[i] = 0
                    new_val = _field_live_value(i)

                prev_val = vals.get(f.key, _UNSET)
                if prev_val != new_val or type(prev_val) is not type(new_val):
                    vals[f.key] = new_val
                    changed = True
            if not changed:
                break

        live_vals.clear()
        live_vals.update(vals)

        if focus_index < n_fields and not visible[focus_index]:
            vis_fields = [i for i in range(n_fields) if visible[i]]
            if vis_fields:
                old_idx = focus_index
                focus_index = min(
                    vis_fields, key=lambda idx: (abs(idx - old_idx), idx)
                )
            else:
                focus_index = n_fields
            if (
                focus_index < n_fields
                and field_list[focus_index].kind == "multi_select"
            ):
                multi_cursor[focus_index] = 0
            if app_obj is not None and controls:
                app_obj.layout.focus(controls[focus_index])

        if app_obj is not None:
            app_obj.invalidate()
        return dict(live_vals)

    def _current_values() -> Dict[str, Any]:
        return dict(live_vals)

    def _on_text_changed(_buf=None) -> None:
        _clear_error()
        _sync_state(app_ref[0])

    # Group fields into named sections so a section header renders iff at least
    # one field in that section is currently visible.
    section_members: Dict[int, List[int]] = {}
    section_titles: Dict[int, str] = {}
    cur_sec_anchor: Optional[int] = None
    cur_sec_title: Optional[str] = None
    for idx, f in enumerate(field_list):
        if f.section == "":
            cur_sec_anchor = None
            cur_sec_title = None
        elif f.section is not None and f.section != cur_sec_title:
            cur_sec_anchor = idx
            cur_sec_title = f.section
            section_titles[idx] = f.section
            section_members[idx] = [idx]
        elif cur_sec_anchor is not None:
            section_members[cur_sec_anchor].append(idx)

    non_multi_label_lens = [
        f.indent + len(f.label) for f in field_list if f.kind != "multi_select"
    ]
    label_width = min(40, max(non_multi_label_lens, default=10) + 5)

    for idx, f in enumerate(field_list):
        if idx in section_titles:
            sec_title = section_titles[idx]
            members = list(section_members[idx])
            sec_vis_cond = Condition(
                lambda m=members: any(visible[k] for k in m)
            )
            sec_spacer_cond = Condition(
                lambda m=members, anchor=idx: (
                    any(visible[k] for k in m)
                    and any(visible[j] for j in range(anchor))
                )
            )
            form_rows.append(
                ConditionalContainer(Window(height=1), filter=sec_spacer_cond)
            )
            form_rows.append(
                ConditionalContainer(
                    Window(
                        FormattedTextControl(
                            lambda st=sec_title: [("class:section", f" {st}")]
                        ),
                        height=1,
                    ),
                    filter=sec_vis_cond,
                )
            )

        field_vis_cond = Condition(lambda i=idx: visible[i])
        pad = " " * f.indent

        if f.kind in ("text", "int", "password"):
            init_text = "" if f.default is None else str(f.default)
            buf = Buffer(
                document=Document(init_text, cursor_position=len(init_text)),
                multiline=False,
            )
            buffers[idx] = buf
            processors = [PasswordProcessor()] if f.kind == "password" else []
            ctrl_win = Window(
                content=BufferControl(buffer=buf, input_processors=processors),
                height=1,
                style=lambda i=idx: (
                    "class:input.focused" if focus_index == i else "class:input"
                ),
            )
            controls.append(ctrl_win)
        elif f.kind == "bool":
            bool_vals[idx] = bool(f.default)

            def _make_bool_render(i=idx):
                def _render():
                    focused = focus_index == i
                    st = "class:selected" if focused else "class:toggle"
                    mark = "[x] Yes" if bool_vals[i] else "[ ] No "
                    frags: List[Tuple[str, str]] = []
                    if focused:
                        frags.append(("[SetCursorPosition]", ""))
                    frags.append((st, f" {mark} "))
                    return frags

                return _render

            ctrl_win = Window(
                content=FormattedTextControl(
                    _make_bool_render(), focusable=True, show_cursor=False
                ),
                height=1,
                always_hide_cursor=True,
            )
            controls.append(ctrl_win)
        elif f.kind == "select":
            opts = _normalize_choices(f.choices)
            select_opts[idx] = opts
            select_idx[idx] = 0
            select_val[idx] = f.default
            if f.choices_fn is None:
                _reconcile_select(idx, opts)

            def _make_sel_render(i=idx):
                def _render():
                    focused = focus_index == i
                    st = "class:selected" if focused else "class:toggle"
                    frags: List[Tuple[str, str]] = []
                    if focused:
                        frags.append(("[SetCursorPosition]", ""))
                    cur_opts = select_opts[i]
                    if not cur_opts:
                        frags.append((st, " (no options) "))
                        return frags
                    pos = select_idx[i]
                    lbl = cur_opts[pos][1]
                    if len(cur_opts) > 1:
                        frags.append((st, f" < ({pos + 1}/{len(cur_opts)}) "))
                    else:
                        frags.append((st, " < "))
                    frags.extend(_to_formatted_text(lbl, default_style=st))
                    frags.append((st, " > "))
                    return frags

                return _render

            ctrl_win = Window(
                content=FormattedTextControl(
                    _make_sel_render(), focusable=True, show_cursor=False
                ),
                height=1,
                always_hide_cursor=True,
            )
            controls.append(ctrl_win)
        elif f.kind == "multi_select":
            raw_init = f.choices or []
            multi_opts[idx] = _normalize_choices(raw_init)
            init_sel = _normalize_multi_default(f.default)
            if not init_sel and raw_init:
                init_sel = _extract_preselected(raw_init)
            multi_selected[idx] = list(init_sel)
            multi_cursor[idx] = 0
            multi_initialized[idx] = f.choices_fn is None

            def _make_multi_render(
                i=idx,
                lbl_text=f.label,
                req=(f.required or f.require_one),
                indent_str=pad,
            ):
                def _render():
                    focused = focus_index == i
                    lbl_st = "class:label.focused" if focused else "class:label"
                    marker = "*" if req else " "
                    prefix = ">" if focused else " "
                    cur_opts = multi_opts[i]
                    sel_count = sum(
                        1 for v, _l in cur_opts if v in multi_selected[i]
                    )
                    frags: List[Tuple[str, str]] = []
                    if focused and not cur_opts:
                        frags.append(("[SetCursorPosition]", ""))
                    frags.append((lbl_st, f"{indent_str}{prefix} {lbl_text}{marker}: "))
                    frags.append(
                        ("class:help", f"({sel_count}/{len(cur_opts)} selected)")
                    )
                    if not cur_opts:
                        frags.append(("", f"\n{indent_str}    "))
                        frags.append(("class:help", "(no options)"))
                        return frags
                    cur_pos = min(multi_cursor[i], len(cur_opts) - 1)
                    for opt_idx, (opt_val, opt_lbl) in enumerate(cur_opts):
                        is_cur = focused and opt_idx == cur_pos
                        box = "[x]" if opt_val in multi_selected[i] else "[ ]"
                        row_prefix = " > " if is_cur else "   "
                        row_st = "class:selected" if is_cur else ""
                        frags.append(("", f"\n{indent_str} "))
                        if is_cur:
                            frags.append(("[SetCursorPosition]", ""))
                        frags.append((row_st, f"{row_prefix}{box} "))
                        frags.extend(_to_formatted_text(opt_lbl, default_style=row_st))
                        frags.append((row_st, " "))
                    return frags

                return _render

            ctrl_win = Window(
                content=FormattedTextControl(
                    _make_multi_render(), focusable=True, show_cursor=False
                ),
                height=lambda i=idx: Dimension.exact(
                    1 + max(1, len(multi_opts[i]))
                ),
                dont_extend_height=True,
                always_hide_cursor=True,
            )
            controls.append(ctrl_win)

            ms_rows: List[Any] = [ctrl_win]
            if f.help_text:
                ms_rows.append(
                    Window(
                        FormattedTextControl(
                            lambda h=f.help_text, p=pad: [
                                ("class:help", f"{p}    {h}")
                            ]
                        ),
                        height=1,
                    )
                )
            form_rows.append(
                ConditionalContainer(
                    HSplit(ms_rows) if len(ms_rows) > 1 else ctrl_win,
                    filter=field_vis_cond,
                )
            )
            continue

        def _make_label_render(
            i=idx, lbl_text=f.label, req=f.required, indent_str=pad
        ):
            def _render():
                st = "class:label.focused" if focus_index == i else "class:label"
                marker = "*" if req else " "
                prefix = ">" if focus_index == i else " "
                return [(st, f"{indent_str}{prefix} {lbl_text}{marker}:")]

            return _render

        field_row: Any = VSplit(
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
        if f.help_text:
            field_row = HSplit(
                [
                    field_row,
                    Window(
                        FormattedTextControl(
                            lambda h=f.help_text: [
                                ("class:help", f"{' ' * label_width}{h}")
                            ]
                        ),
                        height=1,
                    ),
                ]
            )
        form_rows.append(ConditionalContainer(field_row, filter=field_vis_cond))

    # Perform initial reactive sync (visibility + dynamic choices) and wire text listeners
    _sync_state(None)
    for buf in buffers.values():
        buf.on_text_changed += _on_text_changed

    init_vis = [i for i in range(n_fields) if visible[i]]
    focus_index = init_vis[0] if init_vis else n_fields

    def _render_submit() -> List[Tuple[str, str]]:
        focused = focus_index == n_fields
        frags: List[Tuple[str, str]] = []
        if focused:
            frags.append(("[SetCursorPosition]", ""))
        frags.append(
            (
                "class:button.focused" if focused else "class:button",
                f"  {submit_label}  ",
            )
        )
        return frags

    def _render_cancel() -> List[Tuple[str, str]]:
        focused = focus_index == n_fields + 1
        frags: List[Tuple[str, str]] = []
        if focused:
            frags.append(("[SetCursorPosition]", ""))
        frags.append(
            (
                "class:button.focused" if focused else "class:button",
                "  Cancel  ",
            )
        )
        return frags

    submit_win = Window(
        content=FormattedTextControl(
            _render_submit, focusable=True, show_cursor=False
        ),
        height=1,
        width=len(submit_label) + 4,
        always_hide_cursor=True,
    )
    cancel_win = Window(
        content=FormattedTextControl(
            _render_cancel, focusable=True, show_cursor=False
        ),
        height=1,
        width=10,
        always_hide_cursor=True,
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

    def _set_focus(app_obj: Any, new_idx: int) -> None:
        nonlocal focus_index
        focus_index = new_idx
        app_obj.layout.focus(controls[focus_index])

    def _step_focus(
        app_obj: Any, delta: int, *, enter_multi_from_bottom: bool = False
    ) -> None:
        nonlocal focus_index
        vis_focusables = [i for i in range(n_fields) if visible[i]] + [
            n_fields,
            n_fields + 1,
        ]
        if focus_index in vis_focusables:
            pos = vis_focusables.index(focus_index)
            new_idx = vis_focusables[(pos + delta) % len(vis_focusables)]
        else:
            new_idx = vis_focusables[0]
        focus_index = new_idx
        if (
            focus_index < n_fields
            and field_list[focus_index].kind == "multi_select"
        ):
            opts = multi_opts[focus_index]
            multi_cursor[focus_index] = (
                (len(opts) - 1) if (enter_multi_from_bottom and opts) else 0
            )
        app_obj.layout.focus(controls[focus_index])

    def _try_submit(app_obj: Any) -> None:
        nonlocal error_msg
        _sync_state(app_obj)
        parsed_result: Dict[str, Any] = {}
        for i, f in enumerate(field_list):
            if not visible[i]:
                parsed_result[f.key] = _normalized_field_default(f)
                continue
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
            elif f.kind == "multi_select":
                cur_opts = multi_opts[i]
                chosen = [v for v, _lbl in cur_opts if v in multi_selected[i]]
                if (f.require_one or f.required) and not chosen:
                    error_msg = f"{f.label}: Select at least one option."
                    _set_focus(app_obj, i)
                    app_obj.invalidate()
                    return
                if f.validator is not None:
                    err = f.validator(chosen)
                    if err:
                        error_msg = f"{f.label}: {err}"
                        _set_focus(app_obj, i)
                        app_obj.invalidate()
                        return
                parsed_result[f.key] = chosen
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
    is_multi_focused = Condition(
        lambda: focus_index < n_fields
        and field_list[focus_index].kind == "multi_select"
    )
    is_action_focused = Condition(lambda: focus_index >= n_fields)

    kb = KeyBindings()

    @kb.add("tab")
    def _tab_next(event):
        _step_focus(event.app, +1, enter_multi_from_bottom=False)

    @kb.add("s-tab")
    def _tab_prev(event):
        _step_focus(event.app, -1, enter_multi_from_bottom=False)

    @kb.add("down")
    def _down(event):
        if (
            focus_index < n_fields
            and field_list[focus_index].kind == "multi_select"
        ):
            opts = multi_opts[focus_index]
            if opts and multi_cursor[focus_index] < len(opts) - 1:
                multi_cursor[focus_index] += 1
                return
        _step_focus(event.app, +1, enter_multi_from_bottom=False)

    @kb.add("up")
    def _up(event):
        if (
            focus_index < n_fields
            and field_list[focus_index].kind == "multi_select"
        ):
            opts = multi_opts[focus_index]
            if opts and multi_cursor[focus_index] > 0:
                multi_cursor[focus_index] -= 1
                return
        _step_focus(event.app, -1, enter_multi_from_bottom=True)

    @kb.add("space", filter=is_bool_focused)
    @kb.add("left", filter=is_bool_focused)
    @kb.add("right", filter=is_bool_focused)
    def _toggle_bool(event):
        bool_vals[focus_index] = not bool_vals[focus_index]
        _clear_error()
        _sync_state(event.app)

    @kb.add("y", filter=is_bool_focused)
    @kb.add("Y", filter=is_bool_focused)
    def _bool_yes(event):
        bool_vals[focus_index] = True
        _clear_error()
        _sync_state(event.app)

    @kb.add("n", filter=is_bool_focused)
    @kb.add("N", filter=is_bool_focused)
    def _bool_no(event):
        bool_vals[focus_index] = False
        _clear_error()
        _sync_state(event.app)

    @kb.add("space", filter=is_select_focused)
    @kb.add("right", filter=is_select_focused)
    def _select_next(event):
        opts = select_opts[focus_index]
        if opts:
            new_pos = (select_idx[focus_index] + 1) % len(opts)
            select_idx[focus_index] = new_pos
            select_val[focus_index] = opts[new_pos][0]
            _clear_error()
            _sync_state(event.app)

    @kb.add("left", filter=is_select_focused)
    def _select_prev(event):
        opts = select_opts[focus_index]
        if opts:
            new_pos = (select_idx[focus_index] - 1) % len(opts)
            select_idx[focus_index] = new_pos
            select_val[focus_index] = opts[new_pos][0]
            _clear_error()
            _sync_state(event.app)

    @kb.add("space", filter=is_multi_focused)
    def _multi_toggle(event):
        opts = multi_opts[focus_index]
        if not opts:
            return
        cur_pos = min(multi_cursor[focus_index], len(opts) - 1)
        val = opts[cur_pos][0]
        sel_list = multi_selected[focus_index]
        if val in sel_list:
            multi_selected[focus_index] = [v for v in sel_list if v != val]
        else:
            sel_list.append(val)
        _clear_error()
        _sync_state(event.app)

    @kb.add("a", filter=is_multi_focused)
    @kb.add("A", filter=is_multi_focused)
    def _multi_toggle_all(event):
        opts = multi_opts[focus_index]
        if not opts:
            return
        sel_list = multi_selected[focus_index]
        if all(v in sel_list for v, _lbl in opts):
            multi_selected[focus_index] = []
        else:
            multi_selected[focus_index] = [v for v, _lbl in opts]
        _clear_error()
        _sync_state(event.app)

    @kb.add("home", filter=is_multi_focused)
    def _multi_home(event):
        multi_cursor[focus_index] = 0

    @kb.add("end", filter=is_multi_focused)
    def _multi_end(event):
        opts = multi_opts[focus_index]
        multi_cursor[focus_index] = max(0, len(opts) - 1)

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
        elif focus_index == n_fields:
            _try_submit(event.app)
        else:
            vis_fields = [i for i in range(n_fields) if visible[i]]
            if not vis_fields or focus_index == vis_fields[-1]:
                _try_submit(event.app)
            else:
                _step_focus(event.app, +1, enter_multi_from_bottom=False)

    @kb.add("c-s")
    def _ctrl_s(event):
        _try_submit(event.app)

    @kb.add("escape", eager=True)
    @kb.add("c-c")
    def _cancel(event):
        event.app.exit(result=None)

    def _render_footer() -> List[Tuple[str, str]]:
        if is_multi_focused():
            hint = (
                " [↑/↓] Item | [Space] Toggle | [a] All/None | "
                "[Tab] Next | [Esc] Cancel "
            )
        else:
            hint = (
                " [Tab/↑/↓] Move | [Space/←/→] Toggle | "
                "[Enter/Ctrl+S] Submit | [Esc] Cancel "
            )
        return [("class:footer", hint)]

    info_getter = (
        (lambda: info_fn(_current_values())) if info_fn is not None else None
    )
    widgets = _build_header_widgets(
        title, subtitle=subtitle, info=info, info_getter=info_getter
    )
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
            FormattedTextControl(_render_footer),
            height=1,
            style="class:footer",
        )
    )

    app = Application(
        layout=Layout(HSplit(widgets), focused_element=controls[focus_index]),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=get_tui_output(output),
    )
    app_ref[0] = app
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
    from prompt_toolkit.utils import get_cwidth

    formatted = _to_formatted_text(content)
    raw_lines = list(split_lines(formatted)) if formatted else [[]]
    sub_chrome_rows = (
        min(max(1, len(str(subtitle).replace("\r\n", "\n").splitlines())), 4)
        if subtitle
        else 0
    )
    chrome_rows = 1 + sub_chrome_rows + 1 + 1  # status + subtitle + divider + footer
    scroll_offset = 0
    app_ref: List[Any] = [None]
    wrap_cache: Dict[str, Any] = {"cols": None, "lines": raw_lines}

    def _terminal_size(app_obj=None) -> Tuple[int, int]:
        target = app_obj if app_obj is not None else app_ref[0]
        if target is not None:
            try:
                sz = target.output.get_size()
                return max(1, int(sz.rows)), max(1, int(sz.columns))
            except Exception:
                pass
        return 24, 80

    def _wrap_line_frags(
        line_frags: List[Tuple[str, str]], max_width: int
    ) -> List[List[Tuple[str, str]]]:
        if max_width <= 0:
            return [list(line_frags)]
        if not line_frags:
            return [[]]
        visual: List[List[Tuple[str, str]]] = []
        cur_line: List[Tuple[str, str]] = []
        cur_w = 0
        for frag in line_frags:
            style = frag[0]
            text = frag[1]
            if not text:
                continue
            buf: List[str] = []
            for ch in text:
                ch_w = max(0, get_cwidth(ch))
                if cur_w + ch_w > max_width and (cur_line or buf):
                    if buf:
                        cur_line.append((style, "".join(buf)))
                        buf = []
                    visual.append(cur_line)
                    cur_line = []
                    cur_w = 0
                buf.append(ch)
                cur_w += ch_w
            if buf:
                cur_line.append((style, "".join(buf)))
        visual.append(cur_line)
        return visual

    def _visual_lines(app_obj=None) -> List[List[Tuple[str, str]]]:
        _rows, cols = _terminal_size(app_obj)
        content_width = max(1, cols - 1)  # 1 col reserved for leading space
        if wrap_cache["cols"] != content_width:
            wrapped: List[List[Tuple[str, str]]] = []
            for line_frags in raw_lines:
                wrapped.extend(_wrap_line_frags(line_frags, content_width))
            wrap_cache["cols"] = content_width
            wrap_cache["lines"] = wrapped or [[]]
        return wrap_cache["lines"]

    def _page_size(app_obj=None) -> int:
        rows, _cols = _terminal_size(app_obj)
        return max(1, rows - chrome_rows)

    def _max_scroll(app_obj=None) -> int:
        return max(0, len(_visual_lines(app_obj)) - _page_size(app_obj))

    def _render_body():
        nonlocal scroll_offset
        vlines = _visual_lines()
        max_sc = max(0, len(vlines) - _page_size())
        if scroll_offset > max_sc:
            scroll_offset = max_sc
        visible = vlines[scroll_offset:]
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
        total_lines = len(_visual_lines())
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
        Window(FormattedTextControl(_render_body), wrap_lines=False, always_hide_cursor=True)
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
        output=get_tui_output(output),
    )
    app_ref[0] = app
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
        output=get_tui_output(output),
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
    "tui_screen_session",
    "suspend_tui_screen",
    "get_tui_output",
    "render_tui_loading",
]

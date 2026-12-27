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
    "status": "bg:#002b44 fg:#ffffff nobold",
    "expired": "bg:#aa0000 fg:#ffff66 bold",
    "notice": "fg:#00aa88 bold",
    "section": "bold fg:ansicyan",
    "title": "bold fg:ansicyan",
    "subtitle": "fg:ansiyellow",
    "info": "",
    "selected": "bg:#222222 fg:#d0d0d0 noreverse",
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
    "toggle.focused": "bg:#222222 fg:#d0d0d0 noreverse",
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
    from prompt_toolkit.layout.dimension import Dimension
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

    is_numeric = digit or min_val is not None or max_val is not None
    input_width = (
        Dimension(min=8, preferred=16, max=20)
        if is_numeric
        else Dimension(min=20, preferred=48, max=56)
    )
    processors = [PasswordProcessor()] if password else []
    input_window = Window(
        content=BufferControl(buffer=buf, input_processors=processors),
        height=1,
        width=input_width,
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
                Window(height=1),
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
            field_width = (
                Dimension(min=8, preferred=16, max=20)
                if f.kind == "int"
                else Dimension(min=16, preferred=36, max=42)
            )
            ctrl_win = Window(
                content=BufferControl(buffer=buf, input_processors=processors),
                height=1,
                width=field_width,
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

        trailing_spacer = (
            Window(height=1)
            if f.kind in ("text", "int", "password")
            else Window(width=2, height=1)
        )
        field_row: Any = VSplit(
            [
                Window(
                    FormattedTextControl(_make_label_render()),
                    width=label_width,
                    height=1,
                ),
                ctrl_win,
                trailing_spacer,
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
    actions: Optional[Sequence[Tuple[Any, str]]] = None,
    default_action: int = 0,
    input: Any = None,
    output: Any = None,
) -> Any:
    """Full-screen scrollable plain/ANSI content viewer with optional action bar.

    When ``actions`` is ``None`` (default), preserves the classic close-only
    viewer behavior and returns ``None``. When ``actions`` is a sequence of
    ``(value, label)`` pairs, renders selectable inline action buttons below
    the scrollable body and returns the chosen action value (or ``None`` if
    cancelled with ``Esc`` / ``q`` / ``Ctrl+C``).
    """
    action_items = (
        [(val, str(label)) for val, label in actions] if actions is not None else []
    )

    if not _use_ptk(input, output):
        if title:
            print(f"\n{title}")
        if subtitle:
            print(subtitle)
        print(content)
        if not action_items:
            await enter_async()
            return None
        print("")
        for idx, (_val, label) in enumerate(action_items, start=1):
            print(f"({idx}) {label}")
        choice = await read_async(min=1, max=len(action_items), digit=True)
        if choice is None:
            return None
        try:
            choice_int = int(choice)
        except (TypeError, ValueError):
            return None
        if 1 <= choice_int <= len(action_items):
            return action_items[choice_int - 1][0]
        return None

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
    action_chrome_rows = 2 if action_items else 0  # divider + 1-row action bar
    chrome_rows = 1 + sub_chrome_rows + 1 + action_chrome_rows + 1
    scroll_offset = 0
    selected_action = (
        max(0, min(int(default_action), len(action_items) - 1))
        if action_items
        else 0
    )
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

    def _render_actions():
        frags: List[Tuple[str, str]] = [("", " ")]
        for idx, (_val, label) in enumerate(action_items):
            style = "class:button.focused" if idx == selected_action else "class:button"
            frags.append((style, f" [ {label} ] "))
            if idx < len(action_items) - 1:
                frags.append(("", "  "))
        return frags

    def _render_footer():
        if footer is not None:
            return [("class:footer", f" {footer} ")]
        total_lines = len(_visual_lines())
        cur_line = min(total_lines, scroll_offset + 1)
        if action_items:
            return [
                (
                    "class:footer",
                    f" [↑/↓/PgUp/PgDn] Scroll (Line {cur_line}/{total_lines}) "
                    "| [←/→/Tab] Action | [Enter] Confirm | [Esc/q] Back ",
                )
            ]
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

    if action_items:
        @kb.add("left")
        @kb.add("h")
        @kb.add("s-tab")
        def _act_prev(event):
            nonlocal selected_action
            selected_action = (selected_action - 1) % len(action_items)

        @kb.add("right")
        @kb.add("l")
        @kb.add("tab")
        def _act_next(event):
            nonlocal selected_action
            selected_action = (selected_action + 1) % len(action_items)

        @kb.add("enter")
        def _act_confirm(event):
            event.app.exit(result=action_items[selected_action][0])
    else:
        @kb.add("enter")
        def _close_enter(event):
            event.app.exit(result=None)

    @kb.add("q")
    @kb.add("escape", eager=True)
    @kb.add("c-c")
    def _close(event):
        event.app.exit(result=None)

    widgets = _build_header_widgets(title, subtitle=subtitle)
    widgets.append(
        Window(FormattedTextControl(_render_body), wrap_lines=False, always_hide_cursor=True)
    )
    if action_items:
        widgets.append(
            Window(
                FormattedTextControl(lambda: [("class:divider", "-" * _terminal_size()[1])]),
                height=1,
            )
        )
        widgets.append(
            Window(FormattedTextControl(_render_actions), height=1, always_hide_cursor=True)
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
    return await app.run_async()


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


# ---------------------------------------------------------------------------
# 9. tui_construction_planner
# ---------------------------------------------------------------------------

_PLANNER_ORDER_OPTIONS: Tuple[Tuple[str, str], ...] = (
    ("priority", "In queue order (priority)"),
    ("time", "Shortest construction time first"),
    ("cost", "Lowest resource cost first"),
)


async def tui_construction_planner(
    city_choices: Sequence[Tuple[str, str]],
    load_city: Callable[[str], Any],
    load_ground_options: Callable[[Dict[str, Any], int], Any],
    *,
    title: str = "Construction List",
    initial_city: Optional[Dict[str, Any]] = None,
    input: Any = None,
    output: Any = None,
) -> Optional[Tuple[List[str], Dict[str, Dict[int, Dict[str, Any]]], Dict[str, str], Dict[str, Dict[str, Any]]]]:
    """Unified multi-city full-screen Construction List planner.

    Layout (top to bottom):
      1. Header bar + live queued summary across all cities
      2. City left-right selector (persists queued upgrades across switches)
      3. Scrollable colored vertical building & empty-plot list
      4. Dynamic inline editor (existing target level OR empty-plot building
         left-right selector + target level)
      5. Dynamic per-city build-order left-right selector (shown when the
         active city has >= 2 queued upgrades)
      6. Inline validation/error row
      7. Confirm / Cancel buttons + context-sensitive footer

    Returns ``(city_queue_order, queued_by_city, order_by_city, city_cache)``
    on confirm, or ``None`` on cancel / non-TTY.
    """
    cities = [(str(cid), str(label)) for cid, label in city_choices]
    if not cities:
        return None
    if not _use_ptk(input, output):
        return None

    import asyncio

    from prompt_toolkit.application import Application
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.filters import Condition
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, VSplit, Window
    from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
    from prompt_toolkit.layout.dimension import Dimension
    from prompt_toolkit.styles import Style

    city_cache: Dict[str, Dict[str, Any]] = {}
    if initial_city is not None:
        city_cache[cities[0][0]] = initial_city
    if cities[0][0] not in city_cache:
        city_cache[cities[0][0]] = await load_city(cities[0][0])

    loading_cities: set = set()
    ground_cache: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    loading_ground: List[Optional[Tuple[str, int]]] = [None]
    bg_tasks: List[Any] = []

    queued_by_city: Dict[str, Dict[int, Dict[str, Any]]] = {}
    order_by_city: Dict[str, str] = {}
    city_queue_order: List[str] = []
    row_by_city: Dict[str, int] = {}
    scroll_by_city: Dict[str, int] = {}

    city_idx = 0
    focus_zone = "list"
    editing_pos: Optional[int] = None
    editing_is_new = False
    new_bldg_options: List[Dict[str, Any]] = []
    new_bldg_idx = 0
    level_buffer = Buffer(multiline=False)
    inline_error = ""
    app_ref: List[Any] = [None]

    def _current_cid() -> str:
        return cities[city_idx][0]

    def _current_city_label() -> str:
        return cities[city_idx][1]

    def _current_places() -> List[Dict[str, Any]]:
        city = city_cache.get(_current_cid())
        if not city:
            return []
        return list(city.get("position") or [])

    def _city_queue(cid: Optional[str] = None) -> Dict[int, Dict[str, Any]]:
        key = _current_cid() if cid is None else cid
        return queued_by_city.get(key) or {}

    def _total_queued() -> Tuple[int, int]:
        total = 0
        ncities = 0
        for cid in city_queue_order:
            q = queued_by_city.get(cid)
            if q:
                total += len(q)
                ncities += 1
        return total, ncities

    def _set_queued(cid: str, pos: int, target: Dict[str, Any]) -> None:
        q = queued_by_city.setdefault(cid, {})
        q[pos] = target
        if cid not in city_queue_order:
            city_queue_order.append(cid)

    def _remove_queued(cid: str, pos: int) -> None:
        nonlocal focus_zone
        q = queued_by_city.get(cid)
        if not q or pos not in q:
            return
        del q[pos]
        if not q:
            queued_by_city.pop(cid, None)
            if cid in city_queue_order:
                city_queue_order.remove(cid)
        if focus_zone == "order" and len(_city_queue()) < 2:
            focus_zone = "confirm"

    def _close_editor(app_obj=None) -> None:
        nonlocal editing_pos, editing_is_new, new_bldg_options, new_bldg_idx, focus_zone
        editing_pos = None
        editing_is_new = False
        new_bldg_options = []
        new_bldg_idx = 0
        loading_ground[0] = None
        level_buffer.text = ""
        focus_zone = "list"
        if app_obj is not None:
            try:
                app_obj.layout.focus(list_win)
            except Exception:
                pass

    def _terminal_size(app_obj=None) -> Tuple[int, int]:
        target = app_obj if app_obj is not None else app_ref[0]
        if target is not None:
            try:
                sz = target.output.get_size()
                return max(1, int(sz.rows)), max(1, int(sz.columns))
            except Exception:
                pass
        return 24, 80

    def _order_idx(cid: str) -> int:
        cur = order_by_city.get(cid, "priority")
        for i, (k, _lbl) in enumerate(_PLANNER_ORDER_OPTIONS):
            if k == cur:
                return i
        return 0

    def _summary_subtitle() -> str:
        total, ncities = _total_queued()
        if total == 0:
            return "Select a city above, pick buildings or empty plots below, then Confirm."
        parts = []
        for cid in city_queue_order:
            q = queued_by_city.get(cid)
            if not q:
                continue
            cname = (city_cache.get(cid) or {}).get("name") or cid
            parts.append(f"{cname}: {len(q)}")
        city_word = "city" if ncities == 1 else "cities"
        return f"Queued: {total} upgrade(s) across {ncities} {city_word} ({', '.join(parts)})"

    def _track_bg_task(coro, app_obj) -> None:
        task = app_obj.create_background_task(coro)
        bg_tasks.append(task)

        def _cleanup(t):
            try:
                bg_tasks.remove(t)
            except ValueError:
                pass

        task.add_done_callback(_cleanup)

    def _ensure_city_loaded(cid: str, app_obj) -> None:
        if cid in city_cache or cid in loading_cities:
            return
        loading_cities.add(cid)

        async def _fetch():
            nonlocal inline_error
            try:
                city_data = await load_city(cid)
                city_cache[cid] = city_data
                if _current_cid() == cid and inline_error.startswith("Failed to load"):
                    inline_error = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if _current_cid() == cid:
                    inline_error = f"Failed to load city: {exc}"
            finally:
                loading_cities.discard(cid)
                app_obj.invalidate()

        _track_bg_task(_fetch(), app_obj)

    def _open_new_bldg_editor(cid: str, pos: int, options: List[Dict[str, Any]], app_obj) -> None:
        nonlocal editing_pos, editing_is_new, new_bldg_options, new_bldg_idx, focus_zone, inline_error
        if not options:
            inline_error = f"Nothing can be built at position {pos}."
            return
        editing_pos = pos
        editing_is_new = True
        new_bldg_options = list(options)
        existing = _city_queue(cid).get(pos)
        new_bldg_idx = 0
        default_lv = "1"
        if existing and existing.get("new"):
            for i, opt in enumerate(new_bldg_options):
                if str(opt.get("buildingId")) == str(existing.get("buildingId")):
                    new_bldg_idx = i
                    break
            default_lv = str(existing.get("upgradeTo", 1))
        level_buffer.text = default_lv
        level_buffer.cursor_position = len(default_lv)
        focus_zone = "editor_new_bldg"
        inline_error = ""
        try:
            app_obj.layout.focus(list_win)
        except Exception:
            pass

    def _start_open_empty_plot(cid: str, city: Dict[str, Any], pos: int, app_obj) -> None:
        nonlocal inline_error
        key = (cid, pos)
        if key in ground_cache:
            _open_new_bldg_editor(cid, pos, ground_cache[key], app_obj)
            return
        if loading_ground[0] == key:
            return
        loading_ground[0] = key
        inline_error = ""

        async def _fetch_ground():
            nonlocal inline_error
            try:
                opts = await load_ground_options(city, pos)
                ground_cache[key] = list(opts or [])
                if loading_ground[0] == key and _current_cid() == cid:
                    loading_ground[0] = None
                    _open_new_bldg_editor(cid, pos, ground_cache[key], app_obj)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if loading_ground[0] == key:
                    loading_ground[0] = None
                    inline_error = f"Failed to load options for pos {pos}: {exc}"
            finally:
                if loading_ground[0] == key:
                    loading_ground[0] = None
                app_obj.invalidate()

        _track_bg_task(_fetch_ground(), app_obj)

    def _switch_city(delta: int, app_obj) -> None:
        nonlocal city_idx, inline_error
        if len(cities) <= 1:
            return
        if editing_pos is not None or loading_ground[0] is not None:
            _close_editor(app_obj)
        city_idx = (city_idx + delta) % len(cities)
        inline_error = ""
        cid = _current_cid()
        _ensure_city_loaded(cid, app_obj)

    def _commit_editor(app_obj) -> bool:
        nonlocal inline_error
        if editing_pos is None:
            return False
        cid = _current_cid()
        city = city_cache.get(cid)
        if not city:
            return False
        pos = editing_pos
        raw_lv = level_buffer.text.strip()
        existing = _city_queue(cid).get(pos)

        if (raw_lv == "" or raw_lv == "0") and existing is not None:
            _remove_queued(cid, pos)
            inline_error = ""
            _close_editor(app_obj)
            return True

        if editing_is_new:
            if not new_bldg_options:
                inline_error = "No building available."
                return False
            if raw_lv == "":
                final_level = 1
            elif re.fullmatch(r"\d+", raw_lv):
                final_level = int(raw_lv)
            else:
                inline_error = "Target level must be a positive integer."
                return False
            if final_level < 1:
                inline_error = "Target level must be at least 1."
                return False
            opt = new_bldg_options[new_bldg_idx]
            target = {
                "position": int(pos),
                "building": opt["building"],
                "name": opt["name"],
                "new": True,
                "level": 0,
                "buildingId": opt["buildingId"],
                "costs": opt["costs"],
                "canAfford": opt["canAfford"],
                "upgradeTo": final_level,
                "transport": None,
            }
            _set_queued(cid, int(pos), target)
            inline_error = ""
            _close_editor(app_obj)
            return True

        places = _current_places()
        place = next((p for p in places if int(p["position"]) == int(pos)), None)
        if place is None:
            _close_editor(app_obj)
            return False
        current_level = int(place["level"]) + (1 if place.get("isBusy") else 0)
        if not re.fullmatch(r"\d+", raw_lv):
            inline_error = f"Target level must be an integer greater than {current_level}."
            return False
        final_level = int(raw_lv)
        if final_level <= current_level:
            inline_error = f"Target level must be greater than {current_level}."
            return False
        target = {
            "position": int(pos),
            "building": place["building"],
            "name": place["name"],
            "new": False,
            "level": current_level,
            "upgradeTo": final_level,
            "transport": None,
        }
        _set_queued(cid, int(pos), target)
        inline_error = ""
        _close_editor(app_obj)
        return True

    def _has_order_row() -> bool:
        return len(_city_queue()) >= 2

    def _has_editor() -> bool:
        return editing_pos is not None or loading_ground[0] is not None

    def _editor_rows() -> int:
        if loading_ground[0] is not None:
            return 2
        if editing_pos is not None:
            return 3 if editing_is_new else 2
        return 0

    def _list_body_height() -> int:
        rows, _cols = _terminal_size()
        # header(1) + subtitle(1) + divider(1) + city(1) + divider(1)
        # + editor + order + error + divider(1) + buttons(1) + footer(1)
        fixed = (
            1 + 1 + 1 + 1 + 1
            + _editor_rows()
            + (1 if _has_order_row() else 0)
            + (1 if inline_error else 0)
            + 1 + 1 + 1
        )
        return max(3, rows - fixed)

    def _render_city_bar() -> List[Tuple[str, str]]:
        cid = _current_cid()
        q_count = len(_city_queue(cid))
        q_suffix = f"  ({q_count} queued)" if q_count > 0 else ""
        left_arrow = "◄ " if len(cities) > 1 else "  "
        right_arrow = " ►" if len(cities) > 1 else "  "
        text = f" {left_arrow}[{city_idx + 1}/{len(cities)}] {_current_city_label()}{right_arrow}{q_suffix}"
        if focus_zone == "city":
            return [("class:label", " City: "), ("class:selected", text)]
        return [("class:label", " City: "), ("", text)]

    def _render_list() -> List[Tuple[str, str]]:
        cid = _current_cid()
        if cid not in city_cache:
            return [("class:subtitle", f"  Loading {_current_city_label()}...")]
        places = _current_places()
        if not places:
            return [("class:warning", "  No building slots found in this city.")]

        sel = row_by_city.get(cid, 0)
        sel = max(0, min(sel, len(places) - 1))
        row_by_city[cid] = sel

        body_h = _list_body_height()
        sc = scroll_by_city.get(cid, 0)
        if sel < sc:
            sc = sel
        elif sel >= sc + body_h:
            sc = sel - body_h + 1
        sc = max(0, min(sc, max(0, len(places) - body_h)))
        scroll_by_city[cid] = sc

        visible = places[sc : sc + body_h]
        q_map = _city_queue(cid)
        frags: List[Tuple[str, str]] = []
        for offset, place in enumerate(visible):
            idx = sc + offset
            pos = int(place["position"])
            is_sel = focus_zone == "list" and idx == sel
            is_editing_row = editing_pos is not None and int(editing_pos) == pos
            row_style = "class:selected" if is_sel else ""

            if place["building"] == "empty":
                if is_sel:
                    line_ansi = f"({pos:>2})          empty ({place.get('type', '?')})"
                else:
                    line_ansi = f"({pos:>2})          \033[37mempty ({place.get('type', '?')})\033[0m"
            else:
                lv = int(place["level"])
                lv_str = f"{lv:>2}+" if place.get("isBusy") else f"{lv:>2} "
                if place.get("isMaxLevel"):
                    color = "\033[90m"
                    max_tag = " (MAX)"
                elif place.get("canUpgrade"):
                    color = "\033[92m"
                    max_tag = ""
                else:
                    color = "\033[91m"
                    max_tag = ""
                line_ansi = f"({pos:>2})  lv:{lv_str}  {color}{place['name']}\033[0m{max_tag}"

            queued = q_map.get(pos)
            badge = ""
            if queued is not None:
                if queued.get("new"):
                    badge = f"  => NEW: {queued['name']} -> lv {queued['upgradeTo']}"
                else:
                    badge = f"  => lv {queued['upgradeTo']}"

            if is_sel:
                frags.append(("[SetCursorPosition]", ""))
                frags.append((row_style, " > "))
            elif is_editing_row:
                frags.append(("class:info", " > "))
            else:
                frags.append(("", "   "))
            frags.extend(_to_formatted_text(line_ansi, default_style=row_style))
            if badge:
                frags.append(("class:selected" if is_sel else "class:info", badge))
            if offset < len(visible) - 1:
                frags.append(("", "\n"))
        return frags

    def _render_new_bldg_row() -> List[Tuple[str, str]]:
        if loading_ground[0] is not None:
            return [("class:subtitle", f" Loading buildable options for position {loading_ground[0][1]}...")]
        if editing_pos is None or not editing_is_new or not new_bldg_options:
            return []
        opt = new_bldg_options[new_bldg_idx]
        cid = _current_cid()
        chosen_new = {
            t["building"]
            for p, t in _city_queue(cid).items()
            if t.get("new") and p != editing_pos
        }
        color = "\033[92m" if opt.get("canAfford") else "\033[91m"
        repeated = " (already chosen)" if opt["building"] in chosen_new else ""
        left_arrow = "◄ " if len(new_bldg_options) > 1 else "  "
        right_arrow = " ►" if len(new_bldg_options) > 1 else "  "
        sel_style = "class:selected" if focus_zone == "editor_new_bldg" else ""
        frags: List[Tuple[str, str]] = [
            ("class:label", f" New building (pos {editing_pos}): "),
            (sel_style, f" {left_arrow}"),
        ]
        frags.extend(_to_formatted_text(f"{color}{opt['name']}\033[0m{repeated}", default_style=sel_style))
        frags.append((sel_style, f"{right_arrow} "))
        return frags

    def _render_level_label() -> List[Tuple[str, str]]:
        if editing_pos is None:
            return []
        if editing_is_new:
            return [("class:label", " Build up to level: ")]
        places = _current_places()
        place = next((p for p in places if int(p["position"]) == int(editing_pos)), None)
        if place is None:
            return [("class:label", " Target level: ")]
        cur = int(place["level"]) + (1 if place.get("isBusy") else 0)
        return [("class:label", f" Target lv ({place['name']}, cur {cur}): ")]

    def _render_order_row() -> List[Tuple[str, str]]:
        cid = _current_cid()
        cname = (city_cache.get(cid) or {}).get("name") or cid
        oi = _order_idx(cid)
        label = _PLANNER_ORDER_OPTIONS[oi][1]
        style = "class:selected" if focus_zone == "order" else ""
        return [
            ("class:label", f" Build order ({cname}): "),
            (style, f" ◄ {label} ► "),
        ]

    def _render_buttons() -> List[Tuple[str, str]]:
        total, ncities = _total_queued()
        if ncities > 1:
            confirm_label = f"Confirm ({total} queued across {ncities} cities)"
        elif total > 0:
            confirm_label = f"Confirm ({total} queued)"
        else:
            confirm_label = "Confirm"
        c_style = "class:button.focused" if focus_zone == "confirm" else "class:button"
        x_style = "class:button.focused" if focus_zone == "cancel" else "class:button"
        return [
            ("", " "),
            (c_style, f" [ {confirm_label} ] "),
            ("", "   "),
            (x_style, " [ Cancel ] "),
        ]

    def _render_footer() -> List[Tuple[str, str]]:
        if focus_zone == "city":
            hint = " [←/→] Switch City | [↓/Enter] Buildings | [Esc/q] Cancel "
        elif focus_zone == "editor_new_bldg":
            hint = " [←/→] Building | [↓/Tab] Target Level | [Enter] Queue | [Esc] Back "
        elif focus_zone == "editor_level":
            hint = " [Type] Level | [Enter] Save (blank/0 removes) | [↑/Shift+Tab] Back | [Esc] Cancel "
        elif focus_zone == "order":
            hint = " [←/→] Build Order | [↑] Buildings | [↓/Tab] Buttons | [Esc/q] Cancel "
        elif focus_zone in ("confirm", "cancel"):
            hint = " [←/→/Tab] Switch | [Enter] Select | [↑] Back | [Esc/q] Cancel "
        else:
            hint = " [↑/↓] Move | [←/→] City ([/]) | [Enter] Queue/Edit | [x] Remove | [Tab] Confirm | [Esc/q] Cancel "
        return [("class:footer", hint)]

    def _render_divider() -> List[Tuple[str, str]]:
        _rows, cols = _terminal_size()
        return [("class:divider", "-" * cols)]

    is_not_level = Condition(lambda: focus_zone != "editor_level")
    is_city_zone = Condition(lambda: focus_zone == "city")
    is_list_zone = Condition(lambda: focus_zone == "list")
    is_new_bldg_zone = Condition(lambda: focus_zone == "editor_new_bldg")
    is_level_zone = Condition(lambda: focus_zone == "editor_level")
    is_order_zone = Condition(lambda: focus_zone == "order")
    is_btn_zone = Condition(lambda: focus_zone in ("confirm", "cancel"))

    kb = KeyBindings()

    # Global Ctrl+C always exits cleanly
    @kb.add("c-c")
    def _ctrl_c(event):
        event.app.exit(result=None)

    # Escape / q: close editor if open, otherwise cancel planner
    @kb.add("escape", eager=True)
    def _escape(event):
        nonlocal inline_error
        if loading_ground[0] is not None or editing_pos is not None:
            inline_error = ""
            _close_editor(event.app)
            return
        event.app.exit(result=None)

    @kb.add("q", filter=is_not_level)
    def _quit_key(event):
        nonlocal inline_error
        if loading_ground[0] is not None or editing_pos is not None:
            inline_error = ""
            _close_editor(event.app)
            return
        event.app.exit(result=None)

    # Convenience city switches from list
    @kb.add("[", filter=is_not_level)
    def _prev_city_bracket(event):
        _switch_city(-1, event.app)

    @kb.add("]", filter=is_not_level)
    def _next_city_bracket(event):
        _switch_city(1, event.app)

    # City selector navigation
    @kb.add("left", filter=is_city_zone)
    @kb.add("h", filter=is_city_zone)
    def _city_left(event):
        _switch_city(-1, event.app)

    @kb.add("right", filter=is_city_zone)
    @kb.add("l", filter=is_city_zone)
    def _city_right(event):
        _switch_city(1, event.app)

    @kb.add("down", filter=is_city_zone)
    @kb.add("j", filter=is_city_zone)
    @kb.add("enter", filter=is_city_zone)
    @kb.add("tab", filter=is_city_zone)
    def _city_down(event):
        nonlocal focus_zone
        focus_zone = "list"

    # Building list navigation
    @kb.add("left", filter=is_list_zone)
    @kb.add("h", filter=is_list_zone)
    def _list_left_city(event):
        _switch_city(-1, event.app)

    @kb.add("right", filter=is_list_zone)
    @kb.add("l", filter=is_list_zone)
    def _list_right_city(event):
        _switch_city(1, event.app)

    @kb.add("up", filter=is_list_zone)
    @kb.add("k", filter=is_list_zone)
    def _list_up(event):
        nonlocal focus_zone
        if loading_ground[0] is not None:
            return
        cid = _current_cid()
        cur = row_by_city.get(cid, 0)
        if cur <= 0:
            focus_zone = "city"
        else:
            row_by_city[cid] = cur - 1

    @kb.add("down", filter=is_list_zone)
    @kb.add("j", filter=is_list_zone)
    def _list_down(event):
        nonlocal focus_zone
        cid = _current_cid()
        if cid not in city_cache or loading_ground[0] is not None:
            return
        places = _current_places()
        cur = row_by_city.get(cid, 0)
        if not places or cur >= len(places) - 1:
            focus_zone = "order" if _has_order_row() else "confirm"
        else:
            row_by_city[cid] = cur + 1

    @kb.add("tab", filter=is_list_zone)
    def _list_tab(event):
        nonlocal focus_zone
        focus_zone = "order" if _has_order_row() else "confirm"

    @kb.add("s-tab", filter=is_list_zone)
    def _list_stab(event):
        nonlocal focus_zone
        focus_zone = "city"

    @kb.add("x", filter=is_list_zone)
    @kb.add("delete", filter=is_list_zone)
    @kb.add("backspace", filter=is_list_zone)
    def _list_remove(event):
        nonlocal inline_error
        cid = _current_cid()
        places = _current_places()
        if not places:
            return
        cur = max(0, min(row_by_city.get(cid, 0), len(places) - 1))
        pos = int(places[cur]["position"])
        if pos in _city_queue(cid):
            _remove_queued(cid, pos)
            inline_error = ""

    @kb.add("enter", filter=is_list_zone)
    def _list_enter(event):
        nonlocal editing_pos, editing_is_new, focus_zone, inline_error
        if loading_ground[0] is not None:
            return
        cid = _current_cid()
        city = city_cache.get(cid)
        if not city:
            return
        places = _current_places()
        if not places:
            return
        cur = max(0, min(row_by_city.get(cid, 0), len(places) - 1))
        place = places[cur]
        pos = int(place["position"])
        if place["building"] == "empty":
            _start_open_empty_plot(cid, city, pos, event.app)
            return
        if place.get("isMaxLevel"):
            inline_error = f"{place['name']} is already at max level."
            return
        current_level = int(place["level"]) + (1 if place.get("isBusy") else 0)
        existing = _city_queue(cid).get(pos)
        prefill = str(existing["upgradeTo"]) if existing else str(current_level + 1)
        editing_pos = pos
        editing_is_new = False
        new_bldg_options.clear()
        level_buffer.text = prefill
        level_buffer.cursor_position = len(prefill)
        focus_zone = "editor_level"
        inline_error = ""
        try:
            event.app.layout.focus(level_win)
        except Exception:
            pass

    # New building left-right selector (inside empty-plot editor)
    @kb.add("left", filter=is_new_bldg_zone)
    @kb.add("h", filter=is_new_bldg_zone)
    def _nb_left(event):
        nonlocal new_bldg_idx
        if new_bldg_options:
            new_bldg_idx = (new_bldg_idx - 1) % len(new_bldg_options)

    @kb.add("right", filter=is_new_bldg_zone)
    @kb.add("l", filter=is_new_bldg_zone)
    def _nb_right(event):
        nonlocal new_bldg_idx
        if new_bldg_options:
            new_bldg_idx = (new_bldg_idx + 1) % len(new_bldg_options)

    @kb.add("down", filter=is_new_bldg_zone)
    @kb.add("j", filter=is_new_bldg_zone)
    @kb.add("tab", filter=is_new_bldg_zone)
    def _nb_down(event):
        nonlocal focus_zone
        focus_zone = "editor_level"
        try:
            event.app.layout.focus(level_win)
        except Exception:
            pass

    @kb.add("enter", filter=is_new_bldg_zone)
    def _nb_enter(event):
        _commit_editor(event.app)

    # Target level input (inside inline editor)
    @kb.add("enter", filter=is_level_zone)
    def _lvl_enter(event):
        _commit_editor(event.app)

    @kb.add("up", filter=is_level_zone)
    @kb.add("s-tab", filter=is_level_zone)
    def _lvl_up(event):
        nonlocal focus_zone
        if editing_is_new:
            focus_zone = "editor_new_bldg"
            try:
                event.app.layout.focus(list_win)
            except Exception:
                pass

    @kb.add("tab", filter=is_level_zone)
    def _lvl_tab(event):
        _commit_editor(event.app)

    # Build order selector
    @kb.add("left", filter=is_order_zone)
    @kb.add("h", filter=is_order_zone)
    def _ord_left(event):
        cid = _current_cid()
        oi = (_order_idx(cid) - 1) % len(_PLANNER_ORDER_OPTIONS)
        order_by_city[cid] = _PLANNER_ORDER_OPTIONS[oi][0]

    @kb.add("right", filter=is_order_zone)
    @kb.add("l", filter=is_order_zone)
    def _ord_right(event):
        cid = _current_cid()
        oi = (_order_idx(cid) + 1) % len(_PLANNER_ORDER_OPTIONS)
        order_by_city[cid] = _PLANNER_ORDER_OPTIONS[oi][0]

    @kb.add("up", filter=is_order_zone)
    @kb.add("k", filter=is_order_zone)
    @kb.add("s-tab", filter=is_order_zone)
    def _ord_up(event):
        nonlocal focus_zone
        focus_zone = "list"

    @kb.add("down", filter=is_order_zone)
    @kb.add("j", filter=is_order_zone)
    @kb.add("tab", filter=is_order_zone)
    @kb.add("enter", filter=is_order_zone)
    def _ord_down(event):
        nonlocal focus_zone
        focus_zone = "confirm"

    # Confirm / Cancel buttons
    @kb.add("left", filter=is_btn_zone)
    @kb.add("right", filter=is_btn_zone)
    @kb.add("h", filter=is_btn_zone)
    @kb.add("l", filter=is_btn_zone)
    @kb.add("tab", filter=is_btn_zone)
    @kb.add("s-tab", filter=is_btn_zone)
    def _btn_toggle(event):
        nonlocal focus_zone
        focus_zone = "cancel" if focus_zone == "confirm" else "confirm"

    @kb.add("up", filter=is_btn_zone)
    @kb.add("k", filter=is_btn_zone)
    def _btn_up(event):
        nonlocal focus_zone
        focus_zone = "order" if _has_order_row() else "list"

    @kb.add("enter", filter=is_btn_zone)
    def _btn_enter(event):
        nonlocal inline_error
        if focus_zone == "cancel":
            event.app.exit(result=None)
            return
        total, _ncities = _total_queued()
        if total == 0:
            inline_error = "Queue at least one building first."
            return
        ordered_cids = [cid for cid in city_queue_order if queued_by_city.get(cid)]
        event.app.exit(result=(ordered_cids, queued_by_city, order_by_city, city_cache))

    # Build layout widgets
    list_win = Window(
        FormattedTextControl(_render_list),
        wrap_lines=False,
        always_hide_cursor=True,
    )
    level_win = Window(
        BufferControl(buffer=level_buffer),
        height=1,
        width=Dimension(min=4, preferred=6, max=10),
        style="class:input.focused",
    )

    editor_block = ConditionalContainer(
        HSplit(
            [
                Window(FormattedTextControl(_render_divider), height=1),
                ConditionalContainer(
                    Window(
                        FormattedTextControl(_render_new_bldg_row),
                        height=1,
                        always_hide_cursor=True,
                    ),
                    filter=Condition(lambda: editing_is_new or loading_ground[0] is not None),
                ),
                ConditionalContainer(
                    VSplit(
                        [
                            Window(
                                FormattedTextControl(_render_level_label),
                                height=1,
                                dont_extend_width=True,
                                always_hide_cursor=True,
                            ),
                            level_win,
                            Window(FormattedTextControl(lambda: [("", " ")]), height=1),
                        ]
                    ),
                    filter=Condition(lambda: editing_pos is not None and loading_ground[0] is None),
                ),
            ]
        ),
        filter=Condition(_has_editor),
    )

    order_block = ConditionalContainer(
        Window(
            FormattedTextControl(_render_order_row),
            height=1,
            always_hide_cursor=True,
        ),
        filter=Condition(_has_order_row),
    )

    error_block = ConditionalContainer(
        Window(
            FormattedTextControl(lambda: [("class:card.error", f" {inline_error}")]),
            height=1,
            always_hide_cursor=True,
        ),
        filter=Condition(lambda: bool(inline_error)),
    )

    widgets: List[Any] = [
        Window(
            FormattedTextControl(lambda: [("class:status", _format_header_bar(title))]),
            height=1,
            style="class:status",
        ),
        Window(
            FormattedTextControl(lambda: [("class:subtitle", f" {_summary_subtitle()}")]),
            height=1,
            always_hide_cursor=True,
        ),
        Window(FormattedTextControl(_render_divider), height=1),
        Window(FormattedTextControl(_render_city_bar), height=1, always_hide_cursor=True),
        Window(FormattedTextControl(_render_divider), height=1),
        list_win,
        editor_block,
        order_block,
        error_block,
        Window(FormattedTextControl(_render_divider), height=1),
        Window(FormattedTextControl(_render_buttons), height=1, always_hide_cursor=True),
        Window(FormattedTextControl(_render_footer), height=1, style="class:footer"),
    ]

    app = Application(
        layout=Layout(HSplit(widgets), focused_element=list_win),
        key_bindings=kb,
        style=Style.from_dict(TUI_STYLE),
        full_screen=True,
        input=input,
        output=get_tui_output(output),
    )
    app_ref[0] = app

    try:
        return await app.run_async()
    finally:
        pending = list(bg_tasks)
        for t in pending:
            if not t.done():
                t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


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
    "tui_construction_planner",
    "tui_screen_session",
    "suspend_tui_screen",
    "get_tui_output",
    "render_tui_loading",
]

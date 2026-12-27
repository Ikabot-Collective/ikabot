#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Multi-account prompt_toolkit TUI package & unified Component Kit for Ikabot.

Importing this package never initializes prompt_toolkit so non-TTY environments
and CI pipes remain completely unaffected.
"""

from ikabot.helpers.tui.components import (
    Field,
    TUI_STYLE,
    get_tui_output,
    render_tui_loading,
    suspend_tui_screen,
    tui_active,
    tui_confirm,
    tui_construction_planner,
    tui_enter,
    tui_form,
    tui_input,
    tui_message,
    tui_multi_select,
    tui_screen_session,
    tui_select,
    tui_view,
)
from ikabot.helpers.tui.prompts import (
    enter_async,
    is_interactive_tty,
    prompt_choice_async,
    prompt_confirm_async,
    prompt_multi_choice_async,
    prompt_text_async,
    read_async,
)


def run_tui(*args, **kwargs):
    """Launch the multi-account prompt_toolkit TUI."""
    from ikabot.helpers.tui.app import run_tui as _run_tui

    return _run_tui(*args, **kwargs)


__all__ = [
    "run_tui",
    "read_async",
    "enter_async",
    "is_interactive_tty",
    "prompt_text_async",
    "prompt_confirm_async",
    "prompt_choice_async",
    "prompt_multi_choice_async",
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

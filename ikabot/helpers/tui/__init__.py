#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""Multi-account prompt_toolkit TUI package for Ikabot.

Importing this package never initializes prompt_toolkit so non-TTY environments
and CI pipes remain completely unaffected.
"""

from ikabot.helpers.tui.prompts import (
    enter_async,
    is_interactive_tty,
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
]

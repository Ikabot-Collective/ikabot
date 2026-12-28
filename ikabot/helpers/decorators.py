#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Decorators for separating interactive configuration from background task execution.

Every ikabot function module has an interactive configuration phase (the ``@configurator``)
and optionally a long-running background phase (the ``@task``).

Usage
-----

**Config-only module** (no background work)::

    @configurator
    def viewArmy(session, event, stdin_fd, predetermined_input):
        # ... interactive display ...
        return None  # signals "nothing to run in background"

**Config + task module**::

    @configurator
    def alertAttacks(session, event, stdin_fd, predetermined_input):
        # ... interactive prompts ...
        minutes = read(msg="How often? ", min=3, default=20)
        return {"session": session, "minutes": minutes}

    @task("alertAttacks")
    def do_it(session, minutes):
        # ALL state needed to run is in the parameters.
        # This function can be invoked independently.
        while True:
            ...

**Blocking configurator** (keeps CLI blocked until task finishes)::

    @configurator(blocking=True)
    def dumpWorld(session, event, stdin_fd, predetermined_input):
        ...
        return {"session": session, "waiting_time": wt, ...}

    @task("dumpWorld")
    def do_it(session, waiting_time, ...):
        ...
"""

import asyncio
import functools
import inspect
import json
import os
import sys
import traceback

import ikabot.config as config
from ikabot.executor.context import TaskCancelled, is_cancelled
from ikabot.helpers.process import set_child_mode
from ikabot.helpers.signals import setInfoSignal


class _NullEvent:
    """No-op Event stand-in passed to @configurator functions during direct TUI invocation."""

    def set(self):
        pass

    def clear(self):
        pass

    def is_set(self):
        return False

    def wait(self, timeout=None):
        return True

# ---------------------------------------------------------------------------
# Task registry
# ---------------------------------------------------------------------------
# Maps configurator function name -> task wrapper function.
# Populated by the @task decorator at import time.
_TASK_REGISTRY = {}
_BACKGROUND_ERROR_TASKS = set()


def _save_task_config(session, result):
    """Persist the task's JSON-serializable config dict onto its processList entry."""
    try:
        clean_config = json.loads(
            json.dumps({k: v for k, v in result.items() if k != "session"}, default=list)
        )
        session.updateProcessEntry(os.getpid(), config=clean_config)
    except Exception:
        pass


async def _send_error_coro(session, info, exc_text):
    try:
        from ikabot.helpers.botComm import sendToBot

        msg = "Error in:\n{}\nCause:\n{}".format(info, exc_text)
        res = sendToBot(session, msg)
        if inspect.isawaitable(res):
            await res
    except Exception:
        pass


def _send_error(session, info, exc_text):
    """Best-effort error notification via Telegram/Discord bot (works from both
    async coroutines and sync worker threads).
    """
    try:
        asyncio.get_running_loop()
        return _send_error_coro(session, info, exc_text)
    except RuntimeError:
        pass

    try:
        target_session = getattr(session, "_async_session", session)
        loop = getattr(session, "_loop", None)
        if loop is not None and not loop.is_closed():
            fut = asyncio.run_coroutine_threadsafe(
                _send_error_coro(target_session, info, exc_text), loop
            )
            fut.result(timeout=15.0)
        else:
            asyncio.run(_send_error_coro(target_session, info, exc_text))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# @task decorator
# ---------------------------------------------------------------------------

def task(configurator_name, prepare=None, prepare_in_menu=False):
    """Register a background task function for a given configurator.

    Parameters
    ----------
    configurator_name : str
        The ``__name__`` of the ``@configurator``-decorated function this task
        belongs to.  This is used as the lookup key so the configurator can
        find and invoke its task automatically.
    prepare : callable, optional
        ``prepare(session, **config)`` checks a config before the task is
        started, from the CLI and from the menu. It raises ``ValueError`` with a
        message for the user, or returns the config to run the task with
        (e.g. with defaults filled in). It runs in the Executor and reads the
        game again, unless ``prepare_in_menu`` is set.
    prepare_in_menu : bool, optional
        For a task started from the menu, run ``prepare`` in the menu, which
        uses the city pages its ``async`` configurator read less than two
        minutes ago instead of asking the game for them again. The CLI is not
        affected. Only for tasks that read again, when they start, whatever may
        have changed since then (resources, prices, free ships).

    The decorated function **must** accept all its runtime state as explicit
    keyword parameters (no reliance on module-level globals for configuration).
    The configurator returns a dict whose keys match the task's parameter names.
    The first positional argument is conventionally ``session``.

    The decorator automatically:
    * calls ``session.logout()`` in a ``finally`` block
    * catches unhandled exceptions and forwards them to the user via
      ``sendToBot``
    """

    def decorator(func):
        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def wrapper(*args, **kwargs):
                session = kwargs.get("session") or (args[0] if args else None)
                try:
                    return await func(*args, **kwargs)
                except (asyncio.CancelledError, TaskCancelled):
                    raise
                except Exception as exc:
                    if not is_cancelled() and type(exc).__name__ != "SessionExpiredError":
                        res = _send_error(session, func.__name__, traceback.format_exc())
                        if inspect.isawaitable(res):
                            await res
                    raise
                finally:
                    if session is not None and hasattr(session, "logout"):
                        try:
                            res = session.logout()
                            if inspect.isawaitable(res):
                                await res
                        except Exception:
                            pass
        else:
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                # Determine session: first positional arg, or keyword 'session'
                session = kwargs.get("session") or (args[0] if args else None)
                try:
                    return func(*args, **kwargs)
                except (asyncio.CancelledError, TaskCancelled):
                    raise
                except Exception as exc:
                    if not is_cancelled() and type(exc).__name__ != "SessionExpiredError":
                        res = _send_error(session, func.__name__, traceback.format_exc())
                        if inspect.isawaitable(res):
                            try:
                                loop = asyncio.get_running_loop()
                                bg_task = loop.create_task(res)
                                _BACKGROUND_ERROR_TASKS.add(bg_task)
                                bg_task.add_done_callback(_BACKGROUND_ERROR_TASKS.discard)
                            except RuntimeError:
                                asyncio.run(res)
                    raise
                finally:
                    if session is not None and hasattr(session, "logout"):
                        try:
                            session.logout()
                        except Exception:
                            pass

        # Register in the global task registry
        _TASK_REGISTRY[configurator_name] = wrapper
        # Keep a reference to the original unwrapped function for direct use
        wrapper.__wrapped__ = func
        wrapper.prepare = prepare
        wrapper.prepare_in_menu = bool(prepare_in_menu and prepare is not None)
        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# @configurator decorator
# ---------------------------------------------------------------------------

def configurator(_func=None, *, blocking=False):
    """Mark a function as a module's interactive configuration entry point.

    Parameters
    ----------
    blocking : bool, optional
        If ``True``, the CLI menu stays blocked until the task finishes
        (used by modules like ``dumpWorld`` that show a live progress UI).
        Default is ``False`` (the normal case where the CLI is released
        immediately after configuration so the user can queue more tasks).

    The decorated function must have the standard ikabot entry signature::

        def func(session, event, stdin_fd, predetermined_input):

    It should **return** one of:

    * ``None`` — config-only module, no background task to run.
    * a ``dict`` — keyword arguments to pass to the matching ``@task``
      function.  The dict keys must match the task function's parameter
      names exactly.  The dict **must** include ``"session"`` so the task
      has access to the game session.

    When invoked directly with ``event=None`` (e.g. from the TUI configurator
    host), the decorator runs ``func`` and returns the resulting config dict
    (or ``None``) directly without launching the ``@task`` locally.
    """

    def decorator(func):
        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def wrapper(session, event=None, stdin_fd=None, predetermined_input=None, *args, **kwargs):
                if predetermined_input is None:
                    predetermined_input = []
                if event is None:
                    config.predetermined_input = predetermined_input
                    try:
                        return await func(session, _NullEvent(), stdin_fd, predetermined_input, *args, **kwargs)
                    except KeyboardInterrupt:
                        return None

                try:
                    if stdin_fd is not None:
                        sys.stdin = os.fdopen(stdin_fd, closefd=False)
                except Exception:
                    pass
                config.predetermined_input = predetermined_input

                try:
                    result = await func(session, event, stdin_fd, predetermined_input, *args, **kwargs)
                except KeyboardInterrupt:
                    event.set()
                    return
                except Exception:
                    event.set()
                    raise

                if result is None:
                    event.set()
                    return

                task_func = _TASK_REGISTRY.get(func.__name__)
                if task_func is None:
                    event.set()
                    return

                if isinstance(result, list):
                    dicts = [r for r in result if isinstance(r, dict)]
                    if not dicts:
                        event.set()
                        return
                    for r in dicts:
                        _save_task_config(session, r)
                    if blocking:
                        try:
                            await asyncio.gather(
                                *(
                                    r_coro
                                    for r_coro in (task_func(**r) for r in dicts)
                                    if inspect.isawaitable(r_coro)
                                )
                            )
                        finally:
                            event.set()
                    else:
                        set_child_mode(session)
                        event.set()
                        await asyncio.gather(
                            *(
                                r_coro
                                for r_coro in (task_func(**r) for r in dicts)
                                if inspect.isawaitable(r_coro)
                            )
                        )
                    return

                _save_task_config(session, result)

                if blocking:
                    try:
                        res = task_func(**result)
                        if inspect.isawaitable(res):
                            await res
                    finally:
                        event.set()
                else:
                    set_child_mode(session)
                    event.set()
                    res = task_func(**result)
                    if inspect.isawaitable(res):
                        await res
        else:
            @functools.wraps(func)
            def wrapper(session, event=None, stdin_fd=None, predetermined_input=None, *args, **kwargs):
                if predetermined_input is None:
                    predetermined_input = []
                if event is None:
                    # Direct TUI / Executor invocation: return config dict (or None) directly.
                    config.predetermined_input = predetermined_input
                    try:
                        return func(session, _NullEvent(), stdin_fd, predetermined_input, *args, **kwargs)
                    except KeyboardInterrupt:
                        return None

                # Set up stdin and predetermined input for the child process
                try:
                    if stdin_fd is not None:
                        # closefd=False: a nested @configurator call (e.g. a custom
                        # module loaded via loadCustomModule) reuses this same
                        # stdin_fd and reopens it too. Closing the fd when this
                        # wrapper's stdin object is replaced/garbage-collected
                        # would break the outer process's terminal input.
                        sys.stdin = os.fdopen(stdin_fd, closefd=False)
                except Exception:
                    pass
                config.predetermined_input = predetermined_input

                try:
                    result = func(session, event, stdin_fd, predetermined_input, *args, **kwargs)
                except KeyboardInterrupt:
                    event.set()
                    return
                except Exception:
                    event.set()
                    raise

                if result is None:
                    # Config-only module — signal completion and exit
                    event.set()
                    return

                # Config + task module — look up the registered task
                task_func = _TASK_REGISTRY.get(func.__name__)
                if task_func is None:
                    # No @task registered for this configurator — treat as
                    # config-only (this is a programming error, but fail safe)
                    event.set()
                    return

                if isinstance(result, list):
                    dicts = [r for r in result if isinstance(r, dict)]
                    if not dicts:
                        event.set()
                        return
                    for r in dicts:
                        _save_task_config(session, r)
                    if blocking:
                        try:
                            for r in dicts:
                                res = task_func(**r)
                                if inspect.isawaitable(res):
                                    asyncio.run(res)
                        finally:
                            event.set()
                    else:
                        set_child_mode(session)
                        event.set()
                        for r in dicts:
                            res = task_func(**r)
                            if inspect.isawaitable(res):
                                asyncio.run(res)
                    return

                _save_task_config(session, result)

                if blocking:
                    # Blocking mode: run the task, THEN release the CLI
                    try:
                        res = task_func(**result)
                        if inspect.isawaitable(res):
                            asyncio.run(res)
                    finally:
                        event.set()
                else:
                    # Normal mode: release the CLI, then run the task in background
                    set_child_mode(session)
                    event.set()
                    res = task_func(**result)
                    if inspect.isawaitable(res):
                        asyncio.run(res)

        # Preserve metadata for introspection
        wrapper._is_configurator = True
        wrapper._blocking = blocking
        wrapper._task_name = func.__name__
        return wrapper

    # Support both @configurator and @configurator(blocking=True) syntax
    if _func is not None:
        # Called as @configurator without parentheses
        return decorator(_func)
    # Called as @configurator(...) with keyword arguments
    return decorator

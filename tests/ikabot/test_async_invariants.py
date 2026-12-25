#! /usr/bin/env python3
# -*- coding: utf-8 -*-

"""AST invariant suite for the Ikabot asyncio migration (Gate 4).

Verifies:
1. All built-in ``@task`` functions (and ``@configurator`` functions) across
   ``ikabot/function/`` are native ``async def``.
2. Zero raw ``time.sleep(...)`` calls inside built-in ``@task`` function bodies.
3. Zero ``multiprocessing`` imports across ``ikabot/`` outside the explicit
   allowlist (``ikabot/executor/legacy_adapter.py``,
   ``ikabot/helpers/piratesDecaptchaPure.py``, and ``ikabot/command_line.py``
   [``freeze_support()`` only]).
4. Zero direct ``session.s.*`` accesses anywhere in ``ikabot/`` outside
   ``ikabot/web/session.py``.
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
IKABOT_DIR = REPO_ROOT / "ikabot"
FUNCTION_DIR = IKABOT_DIR / "function"

ALLOWED_MULTIPROCESSING_IMPORTS = {
    "ikabot/executor/legacy_adapter.py",
    "ikabot/helpers/piratesDecaptchaPure.py",
    "ikabot/command_line.py",
}


def _rel_posix(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))


def _decorator_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for dec in getattr(node, "decorator_list", ()):
        if isinstance(dec, ast.Name):
            names.add(dec.id)
        elif isinstance(dec, ast.Attribute):
            names.add(dec.attr)
        elif isinstance(dec, ast.Call):
            if isinstance(dec.func, ast.Name):
                names.add(dec.func.id)
            elif isinstance(dec.func, ast.Attribute):
                names.add(dec.func.attr)
    return names


def _iter_ikabot_py_files():
    for path in sorted(IKABOT_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path


def _iter_function_py_files():
    for path in sorted(FUNCTION_DIR.glob("*.py")):
        if path.name == "__init__.py":
            continue
        yield path


def _find_time_sleep_calls(fn_node: ast.AST, sleep_aliases: set[str], time_aliases: set[str]) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(fn_node):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "sleep":
            if isinstance(func.value, ast.Name) and func.value.id in time_aliases:
                lines.append(node.lineno)
        elif isinstance(func, ast.Name) and func.id in sleep_aliases:
            lines.append(node.lineno)
    return sorted(lines)


def test_all_builtin_tasks_and_configurators_are_async():
    task_entries = []
    configurator_entries = []
    sync_tasks = []
    sync_configurators = []

    for path in _iter_function_py_files():
        rel = _rel_posix(path)
        tree = _parse(path)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            decs = _decorator_names(node)
            is_async = isinstance(node, ast.AsyncFunctionDef)
            if "task" in decs:
                task_entries.append((rel, node.name, is_async))
                if not is_async:
                    sync_tasks.append(f"{rel}:{node.lineno} {node.name}")
            if "configurator" in decs:
                configurator_entries.append((rel, node.name, is_async))
                if not is_async:
                    sync_configurators.append(f"{rel}:{node.lineno} {node.name}")

    assert len(task_entries) >= 26, f"Expected at least 26 built-in @task functions, found {len(task_entries)}"
    assert not sync_tasks, "Built-in @task functions must be `async def`:\n  " + "\n  ".join(sync_tasks)

    assert len(configurator_entries) >= 42, (
        f"Expected at least 42 built-in @configurator functions, found {len(configurator_entries)}"
    )
    assert not sync_configurators, (
        "Built-in @configurator functions must be `async def`:\n  " + "\n  ".join(sync_configurators)
    )


def test_zero_raw_time_sleep_inside_builtin_task_bodies():
    violations: list[str] = []

    for path in _iter_function_py_files():
        rel = _rel_posix(path)
        tree = _parse(path)

        time_aliases = {"time"}
        sleep_aliases: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "time":
                        time_aliases.add(alias.asname or "time")
            elif isinstance(node, ast.ImportFrom) and node.module == "time":
                for alias in node.names:
                    if alias.name == "sleep":
                        sleep_aliases.add(alias.asname or "sleep")

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if "task" not in _decorator_names(node):
                continue
            for lineno in _find_time_sleep_calls(node, sleep_aliases, time_aliases):
                violations.append(f"{rel}:{lineno} inside @task `{node.name}`")

    assert not violations, (
        "Found raw time.sleep(...) calls inside built-in @task bodies:\n  "
        + "\n  ".join(violations)
    )


def test_zero_multiprocessing_imports_outside_allowlist():
    disallowed_imports: list[str] = []

    for path in _iter_ikabot_py_files():
        rel = _rel_posix(path)
        tree = _parse(path)

        mp_aliases: set[str] = set()
        found_lines: list[int] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "multiprocessing" or alias.name.startswith("multiprocessing."):
                        found_lines.append(node.lineno)
                        mp_aliases.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "multiprocessing" or mod.startswith("multiprocessing."):
                    found_lines.append(node.lineno)

        if found_lines and rel not in ALLOWED_MULTIPROCESSING_IMPORTS:
            for lineno in sorted(set(found_lines)):
                disallowed_imports.append(f"{rel}:{lineno}")

        # command_line.py may ONLY invoke multiprocessing.freeze_support()
        if rel == "ikabot/command_line.py" and mp_aliases:
            bad_attrs: list[str] = []
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id in mp_aliases
                    and node.attr != "freeze_support"
                ):
                    bad_attrs.append(f"{rel}:{node.lineno} {node.value.id}.{node.attr}")
            assert not bad_attrs, (
                "command_line.py may only use multiprocessing.freeze_support():\n  "
                + "\n  ".join(bad_attrs)
            )

    assert not disallowed_imports, (
        "Found disallowed `multiprocessing` imports outside allowlist:\n  "
        + "\n  ".join(disallowed_imports)
    )


def test_zero_direct_session_s_accesses_outside_session_module():
    violations: list[str] = []

    for path in _iter_ikabot_py_files():
        rel = _rel_posix(path)
        if rel == "ikabot/web/session.py":
            continue
        tree = _parse(path)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "s"
                and isinstance(node.value.value, ast.Name)
                and "sess" in node.value.value.id.lower()
            ):
                violations.append(
                    f"{rel}:{node.lineno} {node.value.value.id}.s.{node.attr}"
                )

    assert not violations, (
        "Found direct session.s.* accesses outside ikabot/web/session.py:\n  "
        + "\n  ".join(violations)
    )


def test_python_314_and_deprecation_ast_invariants():
    """Ensure removed/deprecated stdlib APIs stay absent across ikabot/."""
    ast_num_violations: list[str] = []
    load_module_violations: list[str] = []
    utcnow_violations: list[str] = []

    for path in _iter_ikabot_py_files():
        rel = _rel_posix(path)
        tree = _parse(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                if (
                    node.attr == "Num"
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "ast"
                ):
                    ast_num_violations.append(f"{rel}:{node.lineno}")
                elif node.attr == "utcnow":
                    utcnow_violations.append(f"{rel}:{node.lineno}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "load_module"
            ):
                load_module_violations.append(f"{rel}:{node.lineno}")

    assert not ast_num_violations, "Found Python-3.14-removed ast.Num:\n  " + "\n  ".join(ast_num_violations)
    assert not load_module_violations, "Found Python-3.12-removed .load_module():\n  " + "\n  ".join(load_module_violations)
    assert not utcnow_violations, "Found deprecated .utcnow():\n  " + "\n  ".join(utcnow_violations)

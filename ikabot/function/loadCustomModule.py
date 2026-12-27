#! /usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio
import importlib.util
import inspect
import os
import traceback

import httpx

from ikabot.executor.legacy_adapter import run_custom_module_async
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import bcolors
from ikabot.helpers.tui import tui_input, tui_message, tui_select


@configurator
async def loadCustomModule(session, event, stdin_fd, predetermined_input):
    while True:
        try:
            sessionData = session.getSessionData()
            if inspect.isawaitable(sessionData):
                sessionData = await sessionData
            shared_data = (sessionData or {}).get("shared", {})

            # Load only files that actually exist on the system
            modules = [
                path
                for path in shared_data.get("customModules", [])
                if os.path.exists(path)
            ]

            choices = [
                ("add", "+ Add new module (local .py path or URL)"),
                ("remove", "- Remove a module from menu"),
            ]
            for module_path in modules:
                choices.append(
                    (
                        ("run", module_path),
                        f"Run: {os.path.basename(module_path)} ({module_path})",
                    )
                )

            choice = await tui_select(
                "Custom Modules",
                choices,
                subtitle="Run a saved custom module or manage your custom module list.",
                allow_cancel=True,
                cancel_label="Back",
            )

            if choice is None:
                return None

            if choice == "add":
                info_text = (
                    f"{bcolors.WARNING}[WARNING]{bcolors.ENDC} Running third-party code can be dangerous.\n\n"
                    "You can add a local .py file or download one from the internet.\n"
                    "Example: https://raw.githubusercontent.com/Ikabot-Collective/ikabot/refs/heads/master/ikabot/function/logs.py"
                )
                raw_val = await tui_input(
                    "Add Custom Module",
                    "Path or URL (.py)",
                    info=info_text,
                )
                if raw_val is None:
                    continue
                input_val = str(raw_val).strip().replace("\\", "/")

                if not input_val.endswith(".py"):
                    await tui_message(
                        "Invalid Module",
                        "Error: The file must be a .py file!",
                        level="error",
                    )
                    continue

                is_url = input_val.startswith(("http://", "https://"))

                if is_url:
                    try:
                        custom_dir = os.path.join(os.path.dirname(__file__), "custom")
                        os.makedirs(custom_dir, exist_ok=True)

                        filename = os.path.basename(input_val)
                        local_path = os.path.join(custom_dir, filename)

                        async with httpx.AsyncClient(
                            timeout=30.0, follow_redirects=True
                        ) as http_client:
                            resp = await http_client.get(input_val)
                            resp.raise_for_status()
                            with open(local_path, "wb") as f:
                                f.write(resp.content)

                        if not os.path.isfile(local_path):
                            await tui_message(
                                "Download Failed",
                                f"Error: Failed to download file from {input_val}",
                                level="error",
                            )
                            continue

                        path = local_path.replace("\\", "/")
                    except Exception as e:
                        await tui_message(
                            "Download Error",
                            f"Error downloading module: {e}",
                            level="error",
                        )
                        continue
                else:
                    if not os.path.isfile(input_val):
                        await tui_message(
                            "File Not Found",
                            f"Error: file not found at {input_val}",
                            level="error",
                        )
                        continue
                    path = input_val

                if path not in modules:
                    modules.append(path)
                    shared_data["customModules"] = modules
                    set_res = session.setSessionData(shared_data, shared=True)
                    if inspect.isawaitable(set_res):
                        await set_res
                    await tui_message(
                        "Module Added",
                        f"Module added successfully:\n{path}",
                        level="success",
                    )
                else:
                    await tui_message(
                        "Module Already Added",
                        f"Module is already in the list:\n{path}",
                        level="info",
                    )
                continue

            if choice == "remove":
                if not modules:
                    await tui_message(
                        "Remove Module",
                        "No modules available to remove.",
                        level="info",
                    )
                    continue

                rem_choices = [
                    (idx, f"{os.path.basename(m)} ({m})")
                    for idx, m in enumerate(modules)
                ]
                del_idx = await tui_select(
                    "Remove Custom Module",
                    rem_choices,
                    subtitle="Note: this only removes the module from the menu; the file is not deleted.",
                    allow_cancel=True,
                    cancel_label="Back",
                )
                if del_idx is None:
                    continue
                removed = modules.pop(del_idx)
                shared_data["customModules"] = modules
                set_res = session.setSessionData(shared_data, shared=True)
                if inspect.isawaitable(set_res):
                    await set_res
                await tui_message(
                    "Module Removed",
                    f"Module {os.path.basename(removed)} removed from menu.",
                    level="success",
                )
                continue

            if isinstance(choice, tuple) and choice[0] == "run":
                path = choice[1]
                name = os.path.splitext(os.path.basename(path))[0]

                client = getattr(session, "_executor_client", None)
                if client is not None and hasattr(client, "start_task"):
                    result = await run_custom_module_async(
                        session,
                        path,
                        name=name,
                        stdin_fd=stdin_fd,
                        predetermined_input=predetermined_input,
                    )
                    tid = result.get("task_id")
                    if result.get("blocking") and tid is not None:
                        try:
                            while True:
                                task_resp = client.get_task(tid)
                                if inspect.isawaitable(task_resp):
                                    task_resp = await task_resp
                                task_info = task_resp.get("task", {})
                                if task_info.get("state") != "running":
                                    break
                                await asyncio.sleep(0.2)
                        except (KeyboardInterrupt, asyncio.CancelledError):
                            try:
                                stop_res = client.stop_task(task_id=tid)
                                if inspect.isawaitable(stop_res):
                                    await stop_res
                            except Exception:
                                pass
                    elif tid is not None:
                        await tui_message(
                            "Custom Module Started",
                            f"Started custom module '{name}' (task_id={tid}).",
                            level="success",
                        )
                    return None

                # Standalone fallback (outside Executor): preserves 100% backwards
                # compatibility with legacy raw custom modules calling banner/read/enter.
                try:
                    session.updateProcessEntry(os.getpid(), action="lcm_" + name)
                except Exception:
                    pass

                spec = importlib.util.spec_from_file_location(name, path)
                if spec is None or spec.loader is None:
                    raise ImportError(f"Could not load custom module from {path}")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                fn = getattr(module, name)
                if not getattr(fn, "_tui_native", False):
                    try:
                        from ikabot.helpers.tui.components import suspend_tui_screen
                    except ImportError:
                        from contextlib import nullcontext as suspend_tui_screen
                    with suspend_tui_screen():
                        res = fn(session, event, stdin_fd, predetermined_input)
                        if inspect.isawaitable(res):
                            await res
                else:
                    res = fn(session, event, stdin_fd, predetermined_input)
                    if inspect.isawaitable(res):
                        await res

                return None

        except KeyboardInterrupt:
            return None
        except Exception:
            await tui_message(
                "Custom Module Manager Error",
                traceback.format_exc(),
                level="error",
            )
            break
    return None

#! /usr/bin/env python3
# -*- coding: utf-8 -*-
import asyncio
import inspect
import os
import sys
import traceback
from importlib.machinery import SourceFileLoader

import httpx

from ikabot.config import *
from ikabot.executor.legacy_adapter import run_custom_module, run_custom_module_async
from ikabot.helpers.decorators import configurator
from ikabot.helpers.gui import *
from ikabot.helpers.pedirInfo import enter, read


@configurator
async def loadCustomModule(session, event, stdin_fd, predetermined_input):
    while True:
        try:
            banner()
            sessionData = session.getSessionData()
            if inspect.isawaitable(sessionData):
                sessionData = await sessionData
            shared_data = (sessionData or {}).get('shared', {})
            
            # Load only files that actually exist on the system
            modules = [path for path in shared_data.get('customModules', []) if os.path.exists(path)]
            
            print("0) Back")
            print("1) Add new module")
            print("2) Remove a module")
            
            # List custom modules starting from index 3
            for i, module in enumerate(modules):
                print(f"{i + 3}) {module}")

            choice = read(min=0, max=len(modules) + 2, digit=True)

            if choice == 0:
                return None

            elif choice == 1:
                banner()
                print(f'        {bcolors.WARNING}[WARNING]{bcolors.ENDC} Running third party code can be dangerous.')
                print('You can add a local .py file or download one from the internet.')
                print('Example: https://raw.githubusercontent.com/Ikabot-Collective/ikabot/refs/heads/master/ikabot/function/logs.py')
                print('Enter the full path or URL to the .py module:')
                input_val = read().strip().replace('\\', '/')
                
                if not input_val.endswith('.py'):
                    print('Error: The file must be a .py file!')
                    enter()
                    continue
                
                is_url = input_val.startswith(('http://', 'https://'))
                
                if is_url:
                    try:
                        custom_dir = os.path.join(os.path.dirname(__file__), 'custom')
                        os.makedirs(custom_dir, exist_ok=True)
                        
                        filename = os.path.basename(input_val)
                        local_path = os.path.join(custom_dir, filename)
                        
                        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as http_client:
                            resp = await http_client.get(input_val)
                            resp.raise_for_status()
                            with open(local_path, 'wb') as f:
                                f.write(resp.content)
                        
                        if not os.path.isfile(local_path):
                            print(f'\nError: Failed to download file from {input_val}')
                            enter()
                            continue
                        
                        path = local_path.replace('\\', '/')
                        print(f'\nModule downloaded to: {local_path}')
                    except Exception as e:
                        print(f'\nError downloading module: {e}')
                        enter()
                        continue
                else:
                    if not os.path.isfile(input_val):
                        print(f'\nError: file not found at {input_val}')
                        enter()
                        continue
                    path = input_val
                
                if path not in modules:
                    modules.append(path)
                    shared_data['customModules'] = modules
                    set_res = session.setSessionData(shared_data, shared=True)
                    if inspect.isawaitable(set_res):
                        await set_res
                    print("\nModule added successfully.")
                    enter()
                continue

            elif choice == 2:
                banner()
                if not modules:
                    print("No modules available to remove.")
                    enter()
                    continue
                
                print("Note: this only removes the module from the menu, the file is not deleted.")
                print("Select the module to remove:")
                for i, m in enumerate(modules):
                    print(f"{i}) {m}")
                
                del_choice = read(min=0, max=len(modules) - 1, digit=True)
                removed = modules.pop(del_choice)
                
                shared_data['customModules'] = modules
                # Persist deletion to session file
                set_res = session.setSessionData(shared_data, shared=True)
                if inspect.isawaitable(set_res):
                    await set_res
                
                print(f"\nModule {os.path.basename(removed)} removed.")
                enter()
                continue

            else:
                # Execution logic
                path = modules[choice - 3]
                name = os.path.splitext(os.path.basename(path))[0]

                banner()
                print(f'Running module: {name}...\n')

                client = getattr(session, '_executor_client', None)
                if client is not None and hasattr(client, 'start_task'):
                    if inspect.iscoroutinefunction(client.start_task):
                        result = await run_custom_module_async(
                            session,
                            path,
                            name=name,
                            stdin_fd=stdin_fd,
                            predetermined_input=predetermined_input,
                        )
                    else:
                        result = run_custom_module(
                            session,
                            path,
                            name=name,
                            stdin_fd=stdin_fd,
                            predetermined_input=predetermined_input,
                        )
                        if inspect.isawaitable(result):
                            result = await result
                    tid = result.get('task_id')
                    if result.get('blocking') and tid is not None:
                        try:
                            while True:
                                task_resp = client.get_task(tid)
                                if inspect.isawaitable(task_resp):
                                    task_resp = await task_resp
                                task_info = task_resp.get('task', {})
                                if task_info.get('state') != 'running':
                                    break
                                await asyncio.sleep(0.2)
                        except KeyboardInterrupt:
                            try:
                                stop_res = client.stop_task(task_id=tid)
                                if inspect.isawaitable(stop_res):
                                    await stop_res
                            except Exception:
                                pass
                    elif tid is not None:
                        print(f"Started custom module '{name}' (task_id={tid}).")
                    return None

                # Standalone fallback (outside Executor): rewrite our entry in
                # processList so ikabot's running-task display shows the actual
                # module name instead of 'loadCustomModule'.
                try:
                    session.updateProcessEntry(os.getpid(), action='lcm_' + name)
                except Exception:
                    pass

                # Dynamic module loading
                module = SourceFileLoader(name, path).load_module()

                # Execute the function (must match filename)
                res = getattr(module, name)(session, event, stdin_fd, predetermined_input)
                if inspect.isawaitable(res):
                    await res

                return None

        except Exception:
            print('\n>> Error in Custom Module Manager:')
            traceback.print_exc()
            enter()
            break
    return None

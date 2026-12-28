<div align="center">

![Ikabot Banner](assets/banner.png)

[![Downloads](https://static.pepy.tech/badge/ikabot)](https://pepy.tech/project/ikabot) ![GitHub Repo stars](https://img.shields.io/github/stars/Ikabot-Collective/ikabot?style=flat) ![licence](https://img.shields.io/github/license/Ikabot-Collective/ikabot)

Ikabot is an open-source, cross-platform educational Python project for studying stateful async HTTP session management, single-executor multi-account orchestration, and task automation using browser-strategy game mechanics as a testbed.

-[Discover the features](https://github.com/Ikabot-Collective/ikabot/wiki/Features)- 
</div>

## Architecture Highlights
- **Single Background Asyncio Executor**: One lightweight background process (`ikabot.executor`) hosts all accounts and all built-in tasks cooperatively on a single `asyncio` event loop using `httpx[socks]` connection pooling — replacing dozens of forked processes with minimal memory footprint and clean instant cancellation.
- **Native Multi-Account Isolation**: Attach and run multiple Gameforge lobbies, servers, and worlds concurrently inside the same Executor with per-account cookie jars, proxies, city caches, `actionRequestToken` locks, and isolated session-expiry handling (one expired account never interrupts other accounts or stops the Executor).
- **Live Multi-Account TUI (`prompt_toolkit`)**: Running `ikabot` attaches to the running Executor with zero re-login, displaying a live push-updated dashboard with:
  - Instant account switching, adding, and detaching without restarting
  - Interactive onboarding via **Email & Password** (2FA/captcha/blackbox), **`gf-token-production` lobby token** (attach 1 or multiple worlds at once), or **Saved accounts**
  - Reactive session-expiry banners offering instant re-authentication or cookie import
  - Automatic plain-stdin fallback on non-TTY pipes and scripted `predetermined_input`
- **Full CLI & Headless Docker Control**:
  - `ikabot executor start | status | stop [--force] | run --foreground`
  - `ikabot accounts list | add --token=... [--attach-all] | attach | detach [--stop-tasks]`
  - `ikabot tasks list [--all] | info <task_id> | stop <task_id | --all> | logs [--tail N] [--follow]`
  - Existing `--task`, `--config`, `--batch`, and `--cities` JSON automation flags (see [Command-Line Tasks](docs/wiki/Command-Line-Tasks.md))
  - Docker container runs `ikabot executor run --foreground` by default; attach CLI or TUI via `docker exec -it`.
- **Legacy Custom Module Compatibility**: Modern async/sync `@configurator` + `@task` custom modules run directly inside the Executor, while legacy raw `(session, event, stdin_fd, predetermined_input)` custom modules run seamlessly in an isolated subprocess bridged transparently to the Executor's async session and helpers.
- **Public Client API for External UIs (`ikabot/client.py`)**: `AsyncExecutorClient` and `ExecutorClient` expose the full versioned newline-delimited JSON RPC & live push-event protocol (`task_started`, `task_status_changed`, `task_finished`, `task_cancelled`, `task_failed`, `session_attached`, `session_expired`, `log_record`, `executor_stopping`), ready for Web UIs or external tooling:

```python
import asyncio
from ikabot.client import AsyncExecutorClient

async def main():
    async with AsyncExecutorClient() as client:
        print(await client.list_sessions())
        print(await client.list_tasks())
        await client.subscribe(include_logs=True)
        async for event in client.events():
            print(event["event"], event["data"])

asyncio.run(main())
```

## Getting Started
- Checkout the [Getting Started guide](https://github.com/Ikabot-Collective/ikabot/wiki/Getting-Started)
- See [Command-Line Tasks & Background Executor](docs/wiki/Command-Line-Tasks.md) for CLI, multi-account, and Docker usage.

## Contribution Guidelines

- Before contributing code, read the [Contribution Guidelines](.github/CONTRIBUTING.md)
  - GitHub issues are for bugs and feature requests.
  - For questions, help and chat in general, join our Discord Server:

     [![Discord](https://img.shields.io/badge/Discord-Ikabot%20Community-5865F2?logo=discord&logoColor=white)](http://discord.gg/3hyxPRj)

  
- Want to say thanks?
  - Hit the :star: Star :star: button

## Contributors

This project exists thanks to all the people who contribute.

<a href="https://github.com/Ikabot-Collective/ikabot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=Ikabot-Collective/ikabot" />
</a>

## Screenshots

![Ikabot Screenshot](assets/screenshot-1.jpg)

## Disclaimer

This project is developed strictly for **educational and research purposes** to explore Python networking, concurrency, and automation concepts. Ikabot is an independent open-source project and is not affiliated with, endorsed by, or sponsored by Gameforge. Automated interaction with live servers may violate third-party Terms of Service; users assume full responsibility for how they use this software.

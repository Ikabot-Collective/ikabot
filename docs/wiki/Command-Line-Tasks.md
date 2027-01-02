# Command-line tasks & Background Executor

Ikabot runs all accounts and background tasks inside a **single background asyncio Executor process**. Both the interactive TUI (`ikabot`) and the CLI (`ikabot ...`) connect to that shared Executor over loopback TCP (`127.0.0.1`, authenticated via `~/.ikabot/executor.json`). Closing your terminal or TUI never kills running tasks. To stop everything, use **Options > Close Ikabot completely** in the main menu or `ikabot executor stop`.

```bash
ikabot --task=alertAttacks --config='{"minutes": 20}'
```

The command answers with one line of JSON and returns right away. The task runs cooperatively inside the background Executor alongside any other accounts and tasks.

The options and values each task accepts are listed in [CLI Task Reference](CLI-Task-Reference).

---

## Managing the Background Executor

Client commands auto-start the Executor on demand, or you can manage its lifecycle explicitly:

| Command | Description |
|---|---|
| `ikabot executor start [--data-dir DIR]` | Start the detached background Executor if it is not already running. |
| `ikabot executor status [--data-dir DIR] [--json]` | Show Executor PID, listening port, uptime, attached sessions, and running task count. Never auto-starts. |
| `ikabot executor stop [--force] [--timeout SECONDS] [--data-dir DIR] [--json]` | Gracefully cancel all running tasks, close all sessions, and shut down the Executor (`--force` terminates if shutdown times out; `--timeout` sets wait duration). Never auto-starts. |
| `ikabot executor run --foreground [--host HOST] [--port PORT] [--data-dir DIR]` | Run the Executor in the foreground (ideal for Docker, `systemd`, or `supervisor`). |

---

## Managing Multiple Accounts

One Executor hosts any number of Ikariam accounts concurrently — across different worlds, servers, and Gameforge lobbies — with isolated per-account cookies, proxies, city caches, and session-expiry recovery.

| Command | Description |
|---|---|
| `ikabot accounts list [--data-dir DIR] [--json]` | List currently attached Executor sessions and saved accounts on disk. (`ikabot sessions list` is an alias.) |
| `ikabot accounts add --token=<gf-token> [--email=...] [--proxy=...] [--world=...] [--server=...] [--player=...] [--attach-all] [--data-dir DIR] [--json]` | Validate and persist a `gf-token-production` lobby token, list its game accounts, and optionally attach one matching account or `--attach-all` worlds at once. `--proxy` is used from the first request and saved for the email; without it, the one saved for `--email` is used. |
| `ikabot accounts attach [--email=...] [--world=...] [--server=...] [--player=...] [--account-id=...] [--data-dir DIR] [--json]` | Attach a saved account into the running Executor without starting a task yet. |
| `ikabot accounts detach --world=... --player=... [--email=...] [--server=...] [--stop-tasks] [--data-dir DIR] [--json]` | Detach an account from the Executor (optionally stopping only that account's tasks; all other accounts keep running untouched). |

### Example: Add a lobby token and attach all worlds

```bash
ikabot accounts add --token="gf-token-production=<your-token>" --attach-all
ikabot accounts list
```

---

## Managing Running Tasks & Logs

| Command | Description |
|---|---|
| `ikabot tasks list [--email=...] [--world=...] [--server=...] [--player=...] [--all] [--json]` | List running tasks across **all** attached accounts by default, or filter by account. Pass `--all` to include finished/cancelled/failed tasks. |
| `ikabot tasks info <task_id> [--json]` | Show detailed status, account, timestamps, info, error, and saved config for one task. |
| `ikabot tasks stop <task_id \| --all> [--email=...] [--world=...] [--server=...] [--player=...] [--json]` | Cancel a specific task by `task_id` or stop all tasks (optionally scoped to one account). |
| `ikabot tasks logs [--tail N] [--follow] [--email=...] [--player=...] [--task-id=ID] [--json]` | Print recent Executor log entries (`--tail N`) or stream live logs (`--follow`, NDJSON with `--json`). |

---

## Starting Tasks via Flags (`--task`, `--batch`, `--cities`)

| Option | Description |
|---|---|
| `--task=NAME` | The task to start, e.g. `alertAttacks`. Case insensitive. |
| `--config=JSON` | The task's settings as a JSON object. Use `--config=@file.json` to read from a file. Omitted settings use their defaults. |
| `--batch=JSON` | Starts several tasks at once, see [Starting several tasks](#starting-several-tasks). Cannot be combined with `--task` or `--config`. |
| `--cities` | Lists the account's cities with their ids instead of starting a task, see [Finding your city ids](#finding-your-city-ids). |
| `--email=EMAIL` | The lobby email to use. Not needed when only one account matches. |
| `--world=WORLD` | The world, e.g. `s301-en`, `s301`, or the world name. |
| `--player=NAME` | The in-game player name. Needed when a lobby has several accounts on the same world. |
| `--server=LANG` | The server language (e.g. `en`, `de`), when `--world` is ambiguous. |
| `--data-dir=DIR` | Custom directory for `executor.json` and Executor state (defaults to `~/.ikabot`). |
| `--json` | Emit machine-readable JSON output where supported. |
| `--help` | Shows available subcommands and options. |

The CLI reuses an already-attached Executor session or attaches from saved credentials on disk — it never prompts for a password. If more than one account matches, the command returns an error listing the matching accounts.

### JSON response format

Starting a task prints one line of JSON:

```json
{
  "status": "ok",
  "task_id": 1,
  "pid": 1,
  "executor_pid": 5678,
  "host_pid": 5678,
  "task": "alertAttacks",
  "email": "player@example.com",
  "world": "s301-en",
  "username": "PlayerOne",
  "account_key": ["player@example.com", "PlayerOne", "301", "en"]
}
```

- `task_id` is the Executor's integer task identifier (used with `ikabot tasks stop <task_id>` / `ikabot tasks info <task_id>`).
- `executor_pid` (and legacy alias `host_pid`) is the OS PID of the single background Executor process.
- `pid` is retained as a backwards-compatible alias equal to `task_id`.

On error:

```json
{"status": "error", "error": "minutes must be at least 3, got 2", "task": "alertAttacks"}
```

Exit code is `0` when every requested task started cleanly and `1` otherwise.

---

## Writing the config

- The config is a JSON object: keys in double quotes, `true`/`false` for yes/no, lists in `[ ]`.
- City and island ids can be written as numbers (`1111`) or strings (`"1111"`).
- **Windows PowerShell 5.1** strips inner double quotes on CLI arguments. Ikabot recovers many cases automatically, and also accepts UTF-8 files with or without BOM via `--config=@file.json`:

```powershell
Set-Content -Encoding utf8 alert.json '{"minutes": 20}'
ikabot --task=alertAttacks --config=@alert.json
```

### When the config is checked

The config is checked before the task starts: its values, and also the game, for example that the cities are yours. If something is wrong, the task does not start and the error says why.

- **From the command line**, the check always reads the game at that moment. The list of your cities is read once per launch, however many cities the config has.
- **From the menu**, the same check runs on what you chose. Most tasks use the pages the menu read since you opened the function, so they are not requested twice. The next time you open it, they are read again. Tasks that also depend on the market, the workshop, the barracks or the troops still read everything again.

---

## Finding your city ids

```bash
ikabot --world=s301-en --player=PlayerOne --cities
```

```json
{"status": "ok", "email": "player@example.com", "world": "s301-en", "username": "PlayerOne", "account_key": ["player@example.com", "PlayerOne", "301", "en"], "cities": [
  {"id": "1111", "name": "Alpha", "coords": "50:60", "tradegood": "wine"},
  {"id": "2222", "name": "Beta", "coords": "51:62", "tradegood": "sulfur"}
]}
```

---

## Saving the config of a running task

In the menu (**Options > Manage running tasks**):

| Option | What it does |
|---|---|
| Pick a task | Shows the task's config. **Save config** saves it as a `--config` file and shows the command to relaunch it. |
| `(a)` | Saves the configs of several tasks as one `--batch` file. If other accounts have tasks too, choose the accounts first, then unmark the tasks that you do not want to save. |

The `--batch` file starts each task again in the account that was running it, for example after restarting the computer. Run it when those tasks are stopped, or some of them will be running twice. A task that runs only once, like sending resources, starts again from the beginning. The custom modules without `@configurator` and `@task` have no config, so they can not be saved.

Files are saved under `~/.ikabot/tasks/` (Linux/macOS) or `C:\Users\<user>\.ikabot\tasks\` (Windows). If all the accounts are chosen the file is `all_accounts.json`, and saving again replaces it.

---

## Starting several tasks

```json
[
  {"task": "alertAttacks", "player": "PlayerOne", "world": "s301-en", "config": {"minutes": 20}},
  {"task": "alertAttacks", "player": "PlayerTwo", "world": "s301-en", "config": {"minutes": 30}},
  {"task": "webServer", "player": "PlayerOne", "world": "s301-en"}
]
```

```bash
ikabot --batch=@tasks.json
```

Each entry may specify `email`, `world`, `server`, `player`, `task`, and `config`. Command-line flags override every entry in the batch file.

---

## Running Headless in Docker + Attaching CLI / TUI

The Docker image runs the single Executor in the foreground by default (`CMD ["python3", "-m", "ikabot", "executor", "run", "--foreground"]`):

```bash
# Start headless Executor container with persistent ~/.ikabot volume
docker run -d --name ikabot -v ikabot-data:/root/.ikabot ikabot

# Add accounts by lobby token & attach all worlds
docker exec ikabot ikabot accounts add --token="<gf-token-production>" --attach-all

# Launch tasks via CLI
docker exec ikabot ikabot --world=s301-en --player=PlayerOne --task=alertAttacks --config='{"minutes": 20}'

# Or attach the live interactive multi-account TUI at any time (closing it keeps tasks running!)
docker exec -it ikabot ikabot

# Stream live Executor logs
docker exec ikabot ikabot tasks logs --follow
```

---

## Pre-defined input

Legacy positional [pre-defined input](Getting-Started#pre-defined-input) (e.g., `ikabot email@example.com 1 7 1 20 0`) remains supported: CLI dispatch activates when `argv[1:]` starts with a subcommand (`executor`, `accounts`, `sessions`, `tasks`, optionally preceded by `--data-dir` / `--json`) or contains a known CLI flag (`--task`, `--config`, `--batch`, `--cities`, `--email`, `--world`, `--server`, `--player`, `--data-dir`, `--json`, `-h`/`--help`) at any position in `argv[1:]`.

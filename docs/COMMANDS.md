# Command reference

## In Claude Code: `/factory`

You work by task title, never by internal run id. When a command could apply to several tasks, the factory lists
them by number, title, status and pending action, and asks you to choose (`/factory switch <number>`).

| Command | Effect |
|---|---|
| `/factory <request>` | Natural-language change: `add dark mode`, `fix login error`, `create spec for notification management` (spec only), `refactor authentication`, `optimize dashboard performance`. It drafts a spec from your code and knowledge, asks only about unresolved decisions, saves `tasks/<ID>-<slug>.md`, routes the workflow and starts the task. |
| `/factory setup` | Guided onboarding: project, repositories and their roles, commands, protected paths, approvals, budgets, testing integrations. Shows a plan; writes only after you confirm. |
| `/factory help` | This list. |
| `/factory status` | Selected task: stages, pending action, repairs, a waiting checkpoint, queued dashboard requests. |
| `/factory list` | All tasks with status and pending action. |
| `/factory switch [number\|title]` | Select a task. |
| `/factory start <spec> [workflow]` | Start a saved spec (for example one saved as spec-only). |
| `/factory resume` | Continue the selected task. |
| `/factory approve [note]` | Approve the checkpoint you were shown. `contract approved [note]` approves only a contract checkpoint. |
| `/factory reject <feedback>` | Reject it with feedback; then `/factory reopen <stage>` reworks. |
| `/factory reopen [number\|stage] [note]` | Rework a completed stage; downstream stages are invalidated. With no stage, lists the choices. |
| `/factory pause` | Start nothing new; a running stage may finish. |
| `/factory cancel <reason>` | Stop the selected task for good, after you confirm. Nothing is deleted. |
| `/factory inbox` | Take the oldest request queued from the dashboard through normal intake. |
| `/factory dashboard` | Open the dashboard: reuse this installation's running server, or start one on the first free port from 8000. `dashboard --stop` stops it. |
| `/factory doctor` | Diagnostics; every warning or failure has a fix. Changes nothing. |
| `/factory update` | Show code, installed and database versions; explains `python setup.py --update`. Never fetches code. |
| `/factory budget` / `audit` / `schedule` | Budgets used, sanitized audit export, what can start and why the rest waits. |
| `/factory memory [list\|show\|approve\|reject]` | Review proposed project memory. |
| `/factory commit\|push\|pr <repo>` / `pr-status [repo]` | Optional publishing helpers. A push or PR needs a one-time grant from your own terminal (see below). Nothing is ever merged. |

Approvals happen only when you type `/factory approve` or `/factory reject`. A conversational "yes" is never taken as an approval.

## In your terminal

Use the virtual environment's Python: `.venv\Scripts\python.exe` on Windows, `.venv/bin/python` elsewhere. Below, `F` means `<venv python> -m factory`.

| Command | Effect |
|---|---|
| `python setup.py [--update] [--check] [--no-dashboard] [--runtime none]` | Install, repair or update (see [QUICKSTART](QUICKSTART.md)). |
| `F version` | Code version, installed version, database schema, compatibility. Read-only. |
| `F doctor` | Full diagnostics as JSON; exit 1 if anything fails. |
| `F dashboard [--port 8000] [--no-open] [--stop]` | Same as `/factory dashboard`. |
| `F op templates` | Project templates available to onboarding. |
| `F op onboard --answers <file> [--apply] [--replace]` | Validate onboarding answers and show the plan; `--apply` writes it; `--replace` replaces a different `factory.local.yaml` (a backup is kept). |
| `F op detect <path>` | Suggest registry values for one repository. |
| `F op register --name --path --checks '<json>' [--base] [--serves] [--protected] [--requires '<json>']` | Append one repository to the registry. |
| `F op status` / `list` / `switch` / `checkpoint` | The same operations `/factory` uses. |
| `F op requests [--status queued]` | Requests queued from the dashboard. |
| `F op` `authorize <category> --note "..." [--minutes 30]` | **Operator only, in your own terminal.** Allow one sensitive operation (`migration`, `remote-write` with `--operation push\|pr-create --repo <name>`). The guard hook prevents Claude from running it. |
| `F graph <repo> [--files a,b]` | Dependency graph of a repository at its base revision. |
| `F budget <run>` / `F audit <run>` / `F schedule <run>` / `F recover <run>` | Run inspection and crash recovery. |

The lower-level, id-based commands (`next`, `claim`, `report`, `check`, `repair`, `retry`, `abandon`) are the
controller's internal interface and are described in [REFERENCE.md](REFERENCE.md#commands).

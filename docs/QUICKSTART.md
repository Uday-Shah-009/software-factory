# Quick start

## 1. Install

You need:

| Requirement | Why |
|---|---|
| Python 3.10 or newer | the engine (installed into `.venv`; dependencies in `requirements.txt`) |
| Git 2.20 or newer | worktrees, diffs and branches |
| Node.js 18 or newer with npm | the dashboard only (`--no-dashboard` skips it) |
| Claude Code (CLI, desktop app or IDE extension), signed in | the AI runtime that runs the agents |
| GitHub CLI `gh`, signed in (optional) | only for the optional pull-request helpers |

**AI runtime account and usage.** The agents run inside your own Claude Code session, so you need a Claude account
with Claude Code access: a paid Claude plan, or Anthropic API billing. The factory stores no credentials and never
signs in for you. Each task makes several agent invocations (about 7 for a feature: validation, impact, plan, backend,
frontend, QA and review, plus any repairs). The planning, impact and review roles ask for the most capable model tier.
This usage counts against your plan's limits or your API bill. Token counts appear in the dashboard only when Claude
Code reports them, and cost is not metered under Claude Code. Set limits with `/factory setup` (budgets).

```powershell
git clone <this repository> software-factory
cd software-factory
python setup.py
```

`setup.py` runs these steps and is safe to repeat:

1. Checks the prerequisites and tells you how to install any that are missing.
2. Creates `.venv` and installs `requirements.txt` into it.
3. Creates the factory database in `.factory/`, or upgrades an existing one. It checks compatibility first, takes a backup and verifies that every existing row is preserved.
4. Installs the runtime adapter. For Claude Code that is the guard hook, added to `.claude/settings.local.json`; your other settings are kept.
5. Installs (`npm ci`) and builds the dashboard.
6. Runs `doctor` and prints what to do next.

It never writes your repository registry, `factory.local.yaml`, policies, workflows, tasks, memory or runs. Options:
`--no-dashboard` (skip Node.js), `--runtime none` (skip the runtime adapter), `--check` (report only),
`--update` (after you pull a new version; see [Updating](#updating)).

On Linux and macOS use `python3 setup.py`; the virtual environment is `.venv/bin/python` instead of `.venv\Scripts\python.exe`.

## 2. Onboard your project

Open the `software-factory` folder in Claude Code and run `/factory setup`. Claude asks, a few questions at a time:

- project name and description;
- architecture and a starting template: single repository, several repositories, monorepo, enterprise multi-repo, or custom (`templates/projects/`);
- the local path of each repository. The factory suggests test commands and the base branch from the repository itself, and you confirm or correct them;
- which role each repository serves (`backend`, `frontend` or both), its dev and test commands, its protected paths (migrations, generated code, shared modules) and, if its tests use a database, the local test database (provider, the env var name the tests read, `designation: local-test`, migration tool);
- worktree setup per repository: the commands that make a fresh worktree runnable (usually the dependency install) and the git-ignored env files to copy into it;
- budgets;
- testing integrations: extra checks such as integration, Playwright, a security scanner or custom commands, and MCP tools such as TestSprite.

The answers are validated and shown to you as a plan (`op onboard`) before anything is written. After you confirm,
the factory appends your repositories to `repositories.local.yaml` and writes `factory.local.yaml`. Existing entries are
never changed. Running setup again with the same answers changes nothing. You do not write YAML by hand.

Each repository must be a Git repository with at least one commit. Runs start from committed code: uncommitted
changes are not included.

## 3. First task

```text
/factory add a dark mode toggle to the settings page
```

The factory:

1. Reads your repositories (read-only) and drafts a specification in `.factory/drafts/`.
2. Asks you only what the code cannot answer.
3. Saves the spec as `tasks/FEAT-001-...md`.
4. Picks the workflow from the routing policy and the affected repositories, adding gates for risky areas.
5. Creates a worktree per repository and runs the stages.

It stops at each approval checkpoint and shows the evidence. You answer with `/factory approve` or
`/factory reject <feedback>`.

When the run completes, the changes sit on local branches `factory/<run>/<repo>` in worktrees under
`.factory/worktrees/`. Review them, then commit, push and merge with your normal process. The factory does none of
that on its own; `/factory commit|push|pr <repo>` are optional, operator-driven helpers (see [COMMANDS.md](COMMANDS.md)).

## 4. Dashboard

```text
/factory dashboard
```

This opens http://127.0.0.1:8000 (or the next free port), or reuses a dashboard that is already running for this
installation. The dashboard shows tasks, workflows, quality gates, budgets, agents, knowledge and analytics. From it you
can pause, resume, retry, cancel and decide checkpoints. Requests typed in the dashboard are queued: under Claude Code
they run when you type `/factory inbox`, because Claude Code does not pick them up in the background.

## Updating

1. Stop the dashboard (`/factory dashboard --stop`, or `python -m factory dashboard --stop`) and any running task.
2. Get the new version yourself, for example `git pull`.
3. Run `python setup.py --update`.

The update refuses to run, changing nothing, when the database or the recorded installation is newer than the code
(a silent downgrade). Otherwise it backs up the database to `.factory/backups/`, migrates it and verifies the result,
reinstalls dependencies and rebuilds the dashboard. It also lists the shipped policy and workflow files that changed
since the last install, so you can review them. If anything goes wrong, see [Troubleshooting](TROUBLESHOOTING.md#restore-a-database-backup).

## Try it on a disposable repository first

```powershell
python examples/create_demo.py
```

This copies [examples/demo-app](../examples/demo-app) (a tiny monorepo: a Python backend and a plain-JavaScript web
part, each with real tests) into its own Git repository under `.factory/demo/`, and writes onboarding answers for it.
Then, in Claude Code:

```
/factory setup        (say: use the demo answers in .factory/drafts/demo-onboarding.json)
/factory Add a priority (low, normal, high) to todo items and show it in the web list
/factory dashboard
```

Nothing here touches your real repositories or needs network access.

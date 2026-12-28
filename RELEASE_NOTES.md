# Software Factory 2.0.0-rc.2 — release notes

Second release candidate of V2. It covers the seven V2 phases, a release-hardening pass and the cross-platform
fixes found by the first CI runs (see "Changes in this release candidate"). It is intended for a
**private** GitHub repository. It is licensed under Apache-2.0.

## What it is

A local, operator-controlled software factory for one developer. You describe a change in plain language. Claude Code
drafts a specification from your code, and the factory's Python engine runs a workflow of specialised agents in
isolated Git worktrees:

1. spec validation
2. impact analysis
3. planning
4. backend and frontend implementation
5. your real tests
6. QA
7. review

The run stops at approval checkpoints that only you can pass. Nothing is committed, pushed, merged or deployed for
you.

## Features

- **Install:** `python setup.py`.
  - It checks prerequisites, creates the virtual environment and installs dependencies.
  - It creates the database, or upgrades it with a verified backup.
  - It installs the Claude Code guard hook and builds the dashboard, then runs diagnostics.
  - It is safe to repeat. `--update` is for upgrades and `--check` only reports.
- **Onboarding:** `/factory setup`.
  - Guided questions cover the project, repositories and their roles (backend, frontend or both), test and dev
    commands, protected paths, approvals, budgets and testing integrations.
  - You see a plan before anything is written. You never edit YAML.
  - There are 7 project templates: React+FastAPI+PostgreSQL, React+Express+PostgreSQL, frontend-only, backend-only,
    monorepo, multi-repo enterprise and custom.
- **Plain-language requests:** new features, bug fixes, refactors, performance work, changes to existing features, and
  spec-only requests.
  - The factory asks only what the code cannot answer, saves a numbered spec (`tasks/FEAT-001-...`), and routes it to
    the matching workflow.
  - Risky areas add approval gates.
- **Workflows:**
  - Workflows are dependency graphs of stages with real subprocess checks.
  - Approvals are bound to the evidence that was shown.
  - Failed tests and reviews get bounded automatic repair: at most 2 rounds, classified, and never by weakening tests.
  - Changes go into isolated worktrees and branches per repository.
  - Stages can run in parallel, with locks.
  - The engine recovers after a crash.
- **Governance:**
  - Budgets can be hard (refused) or advisory (warned). An explicit hard limit you set is never raised by a workflow
    default.
  - Each role has its own permissions and write scope.
  - Protected paths and a sensitive-operation guard cover destructive git, remote writes, migrations, deployment and
    production access.
  - A sanitized audit export is available, and secrets are redacted by content.
- **Context and memory:**
  - A dependency graph of your repositories.
  - Bounded, deterministic context packages for each agent.
  - Project memory that you approve.
- **Dashboard:** `/factory dashboard`.
  - It shows tasks, progress, the workflow graph, quality gates (tests, integration, browser checks, reviews,
    acceptance), outputs, budgets, agents, knowledge, analytics and settings.
  - From it you can queue requests, pause, resume, retry and cancel, and present and decide checkpoints.
  - It runs only on your machine, reuses a running instance, and moves to another port when its port is taken.
- **Testing integrations:**
  - Per repository: unit, integration, Playwright or e2e, security scanners and custom checks.
  - TestSprite and other MCP tools are used through QA only when you have configured them.
  - An integration that is not available is shown as not run, never as passed.
- **Optional publishing:** commit, push and draft-PR helpers. A push or PR needs a one-time grant from your own
  terminal, and nothing is ever merged.
- **Commands:** `/factory` with setup, help, dashboard, status, approve, reject, pause, resume, cancel, inbox, doctor,
  update, list, switch, reopen, budget, audit, memory, commit, push, pr. You refer to tasks by title or number, never
  by internal id.

## System requirements

- Python 3.10 or newer, Git 2.20 or newer, and Node.js 18 or newer with npm (dashboard only).
- Claude Code (CLI, desktop app or IDE extension), signed in with a Claude account that includes Claude Code: a paid
  plan or Anthropic API billing.
  - A feature task makes about 7 agent invocations, plus any repairs.
  - That usage counts against your plan's limits or your API bill.
  - The factory stores no credentials.
- Optional: GitHub CLI `gh` for pull-request helpers.

## Platform status

| Platform | Status |
|---|---|
| Windows 11 (Python 3.13, Node 22) | **Verified.** 179 automated tests and 14 dashboard browser tests pass. Clean-room install, reinstall and an upgrade of an existing installation all succeeded (on 2.0.0-rc.1). A full workflow ran with real agents (on 2.0.0-rc.1). |
| Windows (CI) | **Verified in CI.** windows-latest, Python 3.10/Node 20 and 3.13/Node 22: install (run twice), 179 tests, version check. |
| Linux | **Verified in CI.** ubuntu-latest, same versions and steps. Not tried by hand. |
| macOS | **Verified in CI.** macos-latest, same versions and steps. Not tried by hand. |

CI runs without an AI runtime (`--runtime none`), so the Claude Code hook install and real agent runs were exercised on
Windows 11 only. The dashboard browser test is not in CI.

## Install

```powershell
git clone <repository> software-factory
cd software-factory
python setup.py          # Linux/macOS: python3 setup.py
```

Open the folder in Claude Code, run `/factory setup`, then make a request. To try it without your own code, run
`python examples/create_demo.py` first. See [docs/QUICKSTART.md](docs/QUICKSTART.md).

## Upgrade

1. Stop the dashboard (`/factory dashboard --stop`) and any running task.
2. Get the new code yourself (`git pull` or `git checkout v2.0.0-rc.2`).
3. Run `python setup.py --update`.

The update refuses to run, and changes nothing, if the database or the recorded installation is newer than the code.
Otherwise it:

- backs up `.factory/factory.db` to `.factory/backups/`;
- migrates the database and verifies that every existing row is unchanged;
- reinstalls dependencies and rebuilds the dashboard;
- lists shipped policy and workflow files that changed since your last install, so you can review them.

It never changes your registry, `factory.local.yaml`, policies, workflows, tasks, memory, runs or evidence.

**Upgrading from an installation without an install record**, which applies to every installation made before this
release: the first `python setup.py` takes a backup named `factory-preinstall-unknown-v<schema>-<time>.db` and records
the version.

## Rollback

1. Stop every factory process.
2. Copy the backup that the upgrade reported over `.factory/factory.db`.
3. Check out the code you used before.

`.factory/install.json` records the installed version. If you go back to older code, delete that file or restore it
too. Otherwise the downgrade check refuses to run, which is deliberate. See
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md#restore-a-database-backup).

## Changes in this release candidate

See [CHANGELOG.md](CHANGELOG.md) under 2.0.0-rc.2 and 2.0.0-rc.1. New in rc.2:

- Cross-repository write detection compares canonical paths, so an edit through a symlink, `..` or macOS `/var`
  is still caught. The guard also blocks writes to factory state through a symlink.
- `factory dashboard --stop` stops only a server it has verified (pid and state), waits for it to exit, handles stale
  records and reports timeouts.

From rc.1: a hard budget you set during setup is enforced for every workflow. Before, a shipped per-workflow default
could silently raise it.

## Known limitations

- Single developer, single machine. The dashboard has no multi-user authentication.
- Not a security sandbox. The guard hook is text matching, so indirection can get around it. Protected paths and role
  write scopes are checked after each stage.
- Role agents are blocked from the approval CLI and the dashboard API's approval endpoints (`factory-approvals`).
  This is text matching: scripts and other indirection get past it, and any process running as your user can still
  use the CLI and the API. It is a guardrail, not a security boundary.
- Under Claude Code, requests typed into the dashboard wait for `/factory inbox`, because there is no background
  execution. Cost is not metered. Tokens count only when the runtime reports them.
- Runs start from committed code. Worktrees lack ignored files such as `node_modules`, so checks that need them must
  prepare them.
- Routing risk paths and protected paths are examples until you replace them with your own module map.
- Linux and macOS are verified by CI only, without an AI runtime. The dashboard browser test is not in CI.
- Other AI runtimes (Codex, Antigravity and others) are documented extension points only (see ADAPTERS.md). Only
  Claude Code is implemented.

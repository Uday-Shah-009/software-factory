# Software Factory

A local, operator-controlled software factory for one developer. You describe a change in plain language, and the
factory turns it into a reviewed specification. It then runs a fixed workflow of specialised agents (spec validation, impact
analysis, planning, implementation, QA, review) in isolated Git worktrees of your repositories. It runs your real
tests and stops at approval checkpoints that only you can pass. A Python engine owns all state transitions; the agent
runtime (today Claude Code) only executes stages.

- **Local-first.** Your code, state and evidence stay on your machine. Nothing is pushed, merged or deployed by the factory.
- **Evidence, not claims.** Tests are real subprocess exit codes. A missing tool or integration is reported as not run, never as a pass.
- **You decide, twice.** An implementation run has two normal review points: the consolidated plan, and the final result. Everything between them (implementation, the approved local test migration, tests, reviews, bounded repairs) runs without further prompts, and stops only for an exceptional blocker. Each decision is bound to the exact evidence you were shown. Remote writes and any other migration need a one-time grant from your own terminal.
- **Any stack.** Workflows talk about `backend` and `frontend` roles. Your repositories (single repo, several repos, a monorepo, many services) declare which roles they serve.

Version: see [VERSION](VERSION). Changes: [CHANGELOG.md](CHANGELOG.md).

## Quick start

Requirements: Python 3.10+, Git, Node.js 18+ (for the dashboard) and [Claude Code](https://claude.com/claude-code)
signed in with a Claude account that includes Claude Code (agent usage counts against your plan or API billing).
Tested on Windows 11; CI passes on Linux, macOS and Windows (without an AI runtime). Details:
[system requirements](docs/QUICKSTART.md#1-install).

```powershell
git clone <this repository> software-factory
cd software-factory
python setup.py            # safe to repeat; never overwrites your configuration
```

Then open the folder in Claude Code and run:

```text
/factory setup             # guided onboarding: project, repositories, commands, approvals, budgets, testing
/factory add dark mode     # any change, in plain language
/factory dashboard         # the local control centre
```

The full walkthrough is in [docs/QUICKSTART.md](docs/QUICKSTART.md). To try it without your own code, run
`python examples/create_demo.py` first: it creates a disposable demo project and its onboarding answers.

## Daily use

| Command | What it does |
|---|---|
| `/factory <request>` | Plain-language change, for example `fix login error`, `create spec for notification management`, `refactor authentication`, `optimize dashboard performance`. It drafts a spec, asks only what the code cannot answer, routes a workflow and starts it. |
| `/factory status` | The selected task: progress, pending action, waiting checkpoint, queued dashboard requests. |
| `/factory approve [note]` / `/factory reject <feedback>` | Decide the checkpoint you were shown. |
| `/factory pause` / `resume` / `cancel <reason>` | Control the selected task. |
| `/factory list` / `switch [number]` | Tasks by title. You never need internal run ids; when several match, you pick by number. |
| `/factory inbox` | Process requests queued from the dashboard. |
| `/factory dashboard` | Open the dashboard; reuses a running one. |
| `/factory doctor` | Diagnostics with a fix for every problem. |
| `/factory update` | Check versions and update the installation safely. |
| `/factory help` | Command list. |

All commands: [docs/COMMANDS.md](docs/COMMANDS.md).

## Documentation

- [Quick start](docs/QUICKSTART.md): install, onboard, first task
- [Commands](docs/COMMANDS.md): every `/factory` and CLI command
- [Architecture](docs/ARCHITECTURE.md): engine, workflows, routing, governance, adapters, extension points
- [Testing integrations](docs/TESTING.md): unit, integration, Playwright, TestSprite, security and custom checks
- [Troubleshooting](docs/TROUBLESHOOTING.md): common problems and recovery, including restoring a database backup
- [Reference](docs/REFERENCE.md): detailed engine behaviour (routing, context, memory, governance, worktree setup, agent isolation, role skills, publishing, dashboard security)
- [Adapters](ADAPTERS.md): the contract a runtime adapter implements
- [Security](SECURITY.md): threat model, guard hook, dashboard API, reporting a vulnerability
- [Release notes](RELEASE_NOTES.md), [Roadmap](ROADMAP.md) and [Contributing](CONTRIBUTING.md)
- Example configurations: [examples/configs](examples/configs)

## What it does not do

The factory never pushes, merges, deploys or touches production on its own. The only migration it applies is the one your approved plan scoped, against the local test database you registered and designated for it, then checks the resulting schema against that scope ([details and supported tools](docs/REFERENCE.md#local-test-database-and-migrations-v21)); never another database. It does not
sandbox the operating system: protected paths, role permissions and the guard hook are checks and runtime hooks, not
an OS-level sandbox. The dashboard is local and single-user, with no multi-user authentication. Under Claude Code the
dashboard cannot start agents: requests queue until `/factory inbox`. See [Known limitations](docs/ARCHITECTURE.md#known-limitations)
and [SECURITY.md](SECURITY.md).

## License

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE).

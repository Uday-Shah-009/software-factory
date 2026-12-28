# Changelog

All notable changes are listed here. Versions follow [Semantic Versioning](https://semver.org/); the current version
is in `VERSION`.

## Unreleased

## 2.0.0-rc.2 — 2026-12-28, second release candidate of V2

Cross-platform fixes found by CI (no new features):
- Write attribution compares canonical paths (symlinks, `..`, Windows short names, macOS `/var` → `/private/var` resolved). Case is folded only on Windows. A cross-repository edit made through a symlink or an equivalent path spelling is now detected. Before, the comparison lowercased paths on every platform and missed such edits.
- The guard also checks the resolved path of a file edit against factory state, so a symlink to `.factory` no longer gets past it.
- `factory dashboard --stop`: the launcher records the pid the server reports for itself. Stop terminates the recorded process tree only after the server on the recorded port confirms that pid and this state, and then waits, within a bounded time, for the process to exit. Stale records (dead or reused pid, port free or serving something else) are removed and nothing is killed. An unverifiable process or a timeout is reported as an error (exit code 1) and the record is kept.
- Elapsed-time budgets read an injectable engine clock. The budget tests check the exact boundary under both advisory and hard enforcement instead of relying on wall-clock time.

## 2.0.0-rc.1 — 2026-12-28, first release candidate of V2

Release hardening (no new product features):
- Budgets: a hard limit you set in `factory.local.yaml` is now a ceiling for every workflow. Before, a shipped per-workflow default (for example `feature: 60`) silently replaced it. A stricter shipped value still applies, and per-workflow limits you set yourself are used as written. Precedence is documented in `docs/ARCHITECTURE.md`.
- Guard hook installer: removes duplicate guard entries within a settings file, reports a guard present in both `.claude/settings.json` and `.claude/settings.local.json` (doctor warns too) without touching the other file, refuses a settings file that is not valid JSON instead of failing midway, and writes atomically. Unrelated settings are kept.
- Versions: pre-releases now sort before their release (`2.0.0-rc.1` < `2.0.0`), so the downgrade check is correct for release candidates.
- The skill now finds the virtual environment's Python on Linux and macOS (`.venv/bin/python`), not only on Windows.
- `.gitignore` excluded the example configurations in `examples/configs/` by file name. They are now distributed.
- Demo project: `examples/demo-app` with `python examples/create_demo.py` (creates a disposable Git repository and onboarding answers) replaces the V1 demo script.
- New `SECURITY.md` (threat model, guard hook as a guardrail, dashboard API, known approval gap) and release notes. The quick start lists system requirements and AI runtime account and usage requirements.
- CI: Windows, Linux and macOS × Python 3.10 with Node 20 and Python 3.13 with Node 22. Fixes found by the first CI runs: the dashboard lock file now includes the `@types/react` peer dependency, so `npm ci` works with default npm settings; `factory dashboard --stop` on Linux and macOS waits until the server has closed its port; tests no longer depend on Windows-only temp paths or Python 3.13 APIs.
- License: Apache-2.0 (`LICENSE`, `NOTICE`).
- Approval security: new `factory-approvals` guard category with a new `scope: agent`. It blocks factory role agents, and commands run in or naming a run worktree, from the approval CLI (`approve`, `op approve|reject|checkpoint`, `memory show|approve|reject`) and from the dashboard API's session-token, checkpoint and memory-decision endpoints. The operator's own approvals keep working, also while stages run. Text matching only, not a security boundary (see `SECURITY.md`).

V2 Phase 7, Distribution and developer experience:
- Installer `python setup.py`: prerequisite checks with fixes, venv and dependencies, a compatibility check (refuses a newer database or a silent downgrade), a verified database backup and upgrade, the runtime adapter step (Claude Code guard hook in `.claude/settings.local.json`), dashboard install and build, then doctor. Idempotent. `--update`, `--check`, `--no-dashboard`, `--runtime`. `scripts/setup.py` forwards to it.
- Version identifier (`VERSION`, `factory.__version__`, `factory version`) and an install record (`.factory/install.json`) that reports shipped defaults changed since the last install.
- Onboarding: `/factory setup` collects the project, repositories, roles, commands, protected paths, approvals, budgets and testing, then `op onboard` plans and applies it. It appends to the registry and writes `factory.local.yaml`, and never changes existing entries.
- Project templates: React+FastAPI+PostgreSQL, React+Express+PostgreSQL, frontend-only, backend-only, monorepo, multi-repository enterprise, custom.
- Repository roles: `serves: [backend, frontend]`. Monorepos (one worktree serving both roles) and several services per role (stages cloned per repository) work with the existing workflows.
- `factory.local.yaml`: always-on approval gates, extra test gates per repository (integration, e2e/Playwright, security, custom), MCP testing tools (TestSprite) reported only from QA evidence, and budget and concurrency overrides. It cannot change roles or sensitive-operation rules.
- `/factory dashboard`: reuses a running dashboard of this installation, picks a free port when the requested one is taken, prevents duplicates and opens the browser. `--stop` stops it. New `/api/instance` endpoint.
- `/factory help`, `/factory update`, and queued-request counts in `/factory status`.
- Distribution: new README, quick start, architecture, command reference, testing and troubleshooting guides, contributing guide, changelog, GitHub Actions workflow, example configurations, and a `.gitignore` that excludes local state, personal settings, project knowledge, tasks and credentials.

V2 Phases 1 to 6 (see `ROADMAP.md` for details):
- Phase 1: doctor, preflight, guided repository registration.
- Phase 2: intent and risk routing with gates; bug-fix, refactor and performance workflows.
- Phase 3: dependency graph, bounded context packages, operator-approved project memory.
- Phase 4: governance: budgets, role permissions, sensitive-operation guard, audit, versioned migrations.
- Phase 5: parallel stages with locks, crash recovery, optional operator-authorized publishing (draft PRs, never merged).
- Phase 6: developer control centre dashboard, request inbox, cancel.

## 1.0.0 — V1

Local engine and Claude Code integration (unreleased internal version):
- Python engine with SQLite state: workflows as dependency graphs of agent, command and approval stages.
- One Git worktree and branch per repository and run. Changes start from committed code, and nothing is committed for you.
- Command stages run the repository's real test commands as subprocesses. Exit codes are the evidence.
- Approval checkpoints are bound to evidence fingerprints. Changed code or evidence makes a decision stale.
- Bounded automatic repair of failed tests and reviews: classified, at most 2 rounds per stage, test weakening detected, and new decisions handed to the operator.
- Rework with `reopen` invalidates downstream stages. There are protected paths and a repository registry.
- Operator commands without run ids (`op status`, `approve`, `reject`, `switch`, `list`), the `/factory` skill and 7 role agents.

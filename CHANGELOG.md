# Changelog

All notable changes are listed here. Versions follow [Semantic Versioning](https://semver.org/); the current version
is in `VERSION`.

## Unreleased

V2.3 (not released; VERSION unchanged):
- Role skills. Markdown guidance in `skills/<name>.md`, assigned per role in `factory.local.yaml` (`skills: {frontend-developer: [design], qa: [security]}`). Each run stores a copy; the text reaches the role through its context package. Unknown roles, missing files and secret-looking text are refused; `doctor`, onboarding and the dashboard Settings page show the assignments. Agents may not change `skills/`. Example design and security skills ship in `skills/examples/`.

V2.2 (feature freeze; not released; VERSION unchanged):
- Worktree setup. A registry entry can list `setup:` commands (argv lists, no shell) that the engine runs in each new worktree, and `env_files:` (git-ignored files such as `.env`) copied from the main checkout. Setup output goes to the run's evidence; a failing command creates nothing. `doctor` and onboarding know both keys.
- Agent isolation. An agent stage fails when a main checkout, another worktree of the run, a copied env file or an operator-owned factory file changed while it ran. The guard refuses a factory role's Edit/Write outside the worktree of its own running stage.
- Removed: parallel stage execution (`concurrency.max_stages`, the `parallel-stages` capability, `F schedule`, the parallel-overlap metric, the dashboard's parallel marks and setting) and the opt-in approval gates (`impact-approval`, `security-approval`, `factory.local.yaml approvals.gates`). Configuration that still sets them is refused with a message. `report --attempt` is optional again.

V2.1 workflow improvements (not released; VERSION unchanged):
- Repository resolution by role everywhere. `preflight` (and so `F preflight <workflow>`) binds workflow roles to repositories through `serves`, the same way run creation does. A monorepo named `app` that serves backend and frontend is no longer reported as missing. A genuinely missing role is reported as `role <name> served: fail`, with the registered repositories and the roles they serve, and a fix.
- Two normal human review points. Routes require `reviews: [plan, final]`: one plan review before any implementation and one final review after every other stage. Risks no longer add routine approvals. Security adds `security-review`, and its findings go to the final review. Shared-module and uncertainty are shown at the plan review. `impact-approval` and `security-approval` remain opt-in extra gates (`factory.local.yaml approvals.gates`). `schema-approval` is gone from the policy; existing runs keep it.
- Database prerequisites and plan-bound local migrations. A registry `database` block (provider, url env name, `designation: local-test`, tool). Schema runs get `db-prerequisites` (right after validation) and `db-migrate` (after the implementation, before its tests). Both are engine-owned stages in `factory/database.py`. The plan approval binds the plan hash, its `### Migration scope` and the verified database fingerprint. Only that repository's migration files open for writing. Out-of-scope, destructive-but-unlisted, unparseable or history-rewriting migrations block; routine migration defects go through bounded repair. No credentials appear in evidence.
- Review reports. `F op checkpoint` returns `review` (plan or final) and a `report`. The final review is refused unless every other stage completed.
- `Blocker:` lines mark exceptional blockers; `F repair` refuses routine categories for them.
- Dashboard: the review track (Review 1 of 2 · Plan → autonomous → Review 2 of 2 · Final), an exceptional-blocker banner, the review report in the checkpoint panel, a Database quality group, and engine-stage labels.
- Planner and backend-developer roles and the `/factory` skill describe the consolidated plan, the migration scope and the autonomous stretch.

V2.1 stabilization:
- Schema verification. `db-migrate` reads the schema from the database before and after the upgrade (SQLite natively; Prisma `db pull --print`, the SQLAlchemy inspector for Alembic, Django introspection, or a configured `introspect` command) and compares it with the approved scope. An approved change missing from the database is a routine failure. A table or column changed without an approved operation blocks. `db-prerequisites` runs the introspection once, so an unverifiable setup stops early. A migration that ran stays recorded as applied even when a later check fails.
- Prisma and Drizzle defaults run `node node_modules/<package>/<entry>` instead of `npx`. `npx` is a `.cmd` launcher on Windows, which checks refuse, so the old defaults could not run there.
- SQLite URLs with an absolute POSIX path (`sqlite:////tmp/x.db`) keep their leading `/`.
- Migration and check output is decoded as UTF-8, so Node tool output is no longer garbled on Windows.
- `factory dashboard --stop`: process liveness on Windows is read from the kernel (`OpenProcess`/`GetExitCodeProcess`) instead of parsing `tasklist` output. A failed or slow `tasklist` read a running dashboard as gone, so the record was dropped as stale and nothing was stopped. A live dashboard that misses one identity probe under load is asked again, within the stop timeout, instead of being reported as unverified. Never-answering programs are still never killed.
- PostgreSQL end-to-end check `tests/e2e_postgres/run.py`: Node.js, Express and Prisma 6 on a throwaway local cluster. It covers early connectivity, impact before planning, one plan review, a Prisma-generated migration applied by the engine, schema introspection, backend integration tests, the refusal of unreachable, staging-named and changed targets and of out-of-scope migrations, and one final review. It reports unverified (exit 2) when PostgreSQL is not installed.
- Dashboard: the final review step says how many gates remain before it is eligible. New browser test `dashboard/e2e/reviews.e2e.mjs` with its fixture builder `reviews_fixture.py`. It covers the two-review track, plan approval, migration status, the exceptional blocker and final approval eligibility.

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

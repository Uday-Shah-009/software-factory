# Architecture

```
 operator ──/factory──▶ runtime (Claude Code skill + agents)          dashboard (React, local)
                          │  executes stages, never writes state          │  reads, operator transitions,
                          ▼                                               ▼  queues requests
                    factory CLI  ─────────────▶  engine (factory/)  ◀── local API (factory/api.py)
                                                   │
                         SQLite state (.factory/factory.db) · evidence · audit · worktrees
                                                   │
                                     your repositories (read at base; changed only in worktrees)
```

## Components

| Part | Where | Owns |
|---|---|---|
| Engine | `factory/core.py`, `routing.py`, `governance.py`, `migrate.py`, `context.py`, `memory.py`, `graph.py`, `publish.py` | Run state and every transition: DAG scheduling, claims, real check subprocesses, evidence fingerprints, approvals, bounded repairs, budgets, locks, audit. Provider-neutral. |
| CLI | `factory/__main__.py` | The only interface runtimes use. JSON out; `op` commands resolve tasks by title, never by guessing. |
| Installer | `setup.py`, `factory/install.py` | Prerequisites, venv, verified database upgrade, install record, dashboard build. Runtime-specific steps come from the adapter's `install()`. |
| Onboarding | `factory/onboard.py`, `templates/projects/` | Turns answers into registry entries and `factory.local.yaml`, with a plan first. |
| Runtime adapter | `factory/adapters/claude_code.py`, `.claude/` | Everything Claude Code-specific: tool classes, the PreToolUse guard, role definitions, hook installation, the skill and agents. |
| Dashboard | `dashboard/`, `factory/api.py`, `factory/views.py`, `factory/launch.py` | Local control centre on 127.0.0.1. It never launches agents. |

## Configuration ownership

| File | Owner | Distributed |
|---|---|---|
| `workflows/*.yaml`, `policies/*.yaml` | operator (shipped defaults) | yes |
| `templates/` | shipped | yes |
| `repositories.local.yaml` | operator, written by onboarding with confirmation | no |
| `factory.local.yaml` | operator, written by onboarding with confirmation | no |
| `knowledge/`, `tasks/` | your project | no (only their README) |
| `.factory/` (database, evidence, audit, worktrees, backups) | engine | no |
| `.claude/settings.local.json` | written by the installer (guard hook) | no |

Agents never write factory state, policies, workflows or the registry. The guard hook blocks direct edits to engine
files, and the engine checks each agent's worktree, HEAD, branch and remotes after every stage.

## Workflows, roles and repositories

Workflows are DAGs of `agent`, `command` and `approval` stages. A stage with a `repo` names a **role slot**:
`backend` or `frontend`. Registry entries map repositories to slots:

```yaml
repositories:
  app:        {path: ..., serves: [backend, frontend], checks: {test-backend: [...], test-frontend: [...]}}   # monorepo
  orders:     {path: ..., serves: [backend], checks: {test: [...]}}                                          # one of several services
  api:        {path: ..., serves: [backend], checks: {test: [...]}}
```

When a run is created, the engine binds each slot stage to the repositories of the run that serve it:

- One repository keeps the stage id.
- Several repositories clone the stage as `<id>-<repo>`. A clone's dependencies pair up by repository, so each service's tests wait for that service's implementation.
- A command stage uses `<check>-<slot>` when the repository defines it (a monorepo's `test-backend`), else `<check>`.
- One worktree per repository. A monorepo's backend and frontend implementers share it and take turns through the repository write lock.

A repository without `serves` serves its own name, so registries made before 2.0.0 behave exactly as before.

## Routing and gates

`policies/routing.yaml` maps the intent (new feature, bug fix, refactor, performance, modification) to a route. The
route picks the workflow for the slot set. Risk evidence (affected paths, their direct importers, classifier flags)
adds gate stages; gates never remove stages. `factory.local.yaml` can add test checks and set budgets:

```yaml
testing:   {gates: [e2e, security], mcp: [testsprite]}
governance: {budgets: {cost_usd: {limit: 10}}}
skills:    {frontend-developer: [design], qa: [security], reviewer: [security]}   # skills/<name>.md, see REFERENCE
```

`testing.gates` splices one command stage per repository that defines the check, after all of that repository's test
stages. Downstream stages wait for it. A local file can change only budgets and workflow budgets; `approvals:` and `governance.concurrency` were removed in V2.2 and are refused. Roles
and sensitive-operation rules stay in `policies/governance.yaml`. See [TESTING.md](TESTING.md).

### Budget precedence

A run's budgets are decided once, when the run is created, and stored with the run. Later policy edits apply to new
runs only. For each budget:

1. Start from `policies/governance.yaml` `budgets` (shipped project defaults).
2. A `workflow_budgets.<workflow>` entry in the shipped file replaces it for that workflow, and may be higher or lower.
3. `factory.local.yaml` `governance.budgets` values replace the shipped project defaults. A **hard** limit set here is a
   ceiling for every workflow. A shipped per-workflow default may be stricter, but it never raises the limit or turns
   it advisory.
4. `factory.local.yaml` `governance.workflow_budgets.<workflow>` values are used exactly as written, because you set
   them for that workflow on purpose.

Example: the shipped `feature: {agent_invocations: {limit: 60}}` with a local `agent_invocations: {limit: 30}` gives
feature runs 30. A local limit of 100 gives feature runs 60 (the stricter shipped value) and other workflows 100.

## Review model and database stages (V2.1)

An implementation route has exactly two normal human review points, checked by routing (`require.reviews`): the
plan review (every implementation stage waits for it) and the final review (it waits for every other stage).
Between them the run is autonomous. Risks add automated gates (`security-review`, `db-prerequisites`,
`db-migrate`), not approvals. `review_of()` in `core.py` labels a checkpoint plan or final, from the stage's `review:`
or, for older snapshots, from the historical ids. `views.review()` assembles each review's report from persisted
records only.

```
validate → db-prerequisites* → impact → plan → [plan review] → implementation ─┬→ db-migrate* → backend tests ─┐
                                                                                └→ frontend tests ─────────────┴→ integration → review → security-review* → [final review]
* only when routing finds the risk
```

`factory/database.py` owns the two engine stages. It parses the target URL without returning it, applies the
authorization rules, checks that the migration files' operations stay inside the approved scope, runs the
project's migration tool, and compares the schema it reads from the database before and after with that scope. The plan approval stores `dbauth:<run>` (plan hash, scope, target fingerprint).
`check_paths` opens that repository's migration file patterns only while that authorization is valid.

## State and upgrades

The SQLite schema version is `PRAGMA user_version`, and migrations are additive. Before a migration, the engine
copies the database to `.factory/backups/` and verifies that every pre-existing row is unchanged. `python setup.py`
adds a compatibility check (it refuses a newer database or a newer recorded install), its own verified pre-install
backup and `.factory/install.json`, which records the version and hashes of the shipped defaults.

## Provider neutrality and extension points (V3)

The engine, CLI, dashboard and installer core know nothing about Claude. Claude-specific code lives in
`factory/adapters/claude_code.py` and `.claude/`. A new runtime (for example Codex or Antigravity) adds:

1. **Runtime entry** in `policies/runtimes.yaml`: capabilities and model tiers. Only claim capabilities it really has.
2. **Adapter module** `factory/adapters/<runtime>.py` with:
   - `install(root, py)`: the runtime's installation step, called by `python setup.py --runtime <runtime>`. It must be idempotent and must not overwrite user settings;
   - the tool-class mapping and role checks used by `doctor` (`check_roles`, `info`);
   - an optional pre-execution guard that writes the shared audit format.
3. **Controller instructions**, the equivalent of `.claude/skills/factory/SKILL.md`: drive the CLI, never write state, stop when a named agent is unavailable.
4. **Role definitions** for the agents named in workflows, within the tool classes of `policies/governance.yaml`.
5. **Inbox consumption** (optional): a runtime that can run in the background may poll `op requests` / `op take-request` / `op close-request`. Claude Code cannot, so it uses `/factory inbox`.

The contract the engine guarantees to adapters is in [ADAPTERS.md](../ADAPTERS.md). No V3 adapter is implemented.

## Known limitations

- Single developer, single machine. The dashboard has no multi-user authentication.
- Not an OS sandbox. Protected paths and role write scopes are checked after each stage, and the guard hook works only in runtimes that support pre-execution hooks.
- Under Claude Code, dashboard requests wait for `/factory inbox`. Cost is unmetered; tokens count only when the runtime reports them.
- Routing risk paths and protected paths are examples until you replace them with your real module map.
- Runs start from committed code. Worktrees do not contain ignored files (`node_modules`, `.venv`, `.env`), so checks that need them must be prepared in the worktree.
- CI passes on Linux, macOS and Windows (Python 3.10 and 3.13) without an AI runtime. Real agent runs and the dashboard browser test were verified on Windows 11 only.
- The guard blocks role agents from the approval CLI and API through text matching only. Indirection gets past it, and any process of your user can still use the CLI and the API (see [SECURITY.md](../SECURITY.md)).
- Under Claude Code, token usage is recorded only when the controller passes the runtime's reported count to `F usage`. Some invocations report none, and those show as unmetered.
- The dashboard end-to-end test needs a locally installed `playwright-core` and Chrome, and is not part of CI.
- Migration scope checking parses common SQL, Alembic and Django forms. Anything else blocks the run, it is not passed. Schema introspection compares tables and columns, not types, indexes, constraints or data. PostgreSQL with Prisma 6 and SQLite are verified end to end; Alembic, Django, Drizzle and MySQL are implemented but not yet run against a real project.
- Only one database per repository, attached to the `backend` role's repository. A schema run spanning several backend repositories needs a `database` block on each.
- MCP testing tools (TestSprite and others) are never installed by the factory. They count only when configured in `.mcp.json` and mentioned in the QA evidence.

# Reference (detailed behaviour, V1 to V2 Phase 6)
The README and the guides in this folder cover installation and daily use; this page keeps the detailed engine behaviour.
Local-first, single developer, one Claude Code controller. This is a separate project; it does not contain your enterprise application code. Python owns DAG scheduling, run state, approval gates, real subprocess checks and tracked-diff verification. The Claude Code skill invokes native subagents; it is not an API-based autonomous job runner.

## Start on Windows (PowerShell)
Extract the ZIP, open the software-factory directory in your terminal, use Python 3.10+ and a recent Git, Node and Claude Code. 
```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\Activate.ps1
python -m unittest discover -s tests -v
python -m factory validate feature
```
If PowerShell blocks activation, use the venv Python path directly in the commands and tell Claude to use it. Linux/macOS: source .venv/bin/activate.

### Setup and diagnostics (V2 Phase 1)
```powershell
python setup.py                      # idempotent: .venv, requirements, database, hook, dashboard, then diagnostics
python setup.py --no-dashboard       # skip Node.js and the dashboard
.venv\Scripts\python.exe -m factory doctor               # full installation diagnostics (JSON; exit 1 on any failure)
.venv\Scripts\python.exe -m factory preflight frontend   # what a new run of one workflow needs
```
In Claude Code: `/factory doctor` shows the same report; `/factory setup` registers a repository interactively (`F op detect <path>` suggests values, the operator confirms, `F op register` validates and appends; existing entries and comments are never rewritten).

Every item is `ok`, `warn`, `fail` or `info`, and every `warn`/`fail` carries a `fix`. Doctor checks Python, packages, Git, Node, the Claude CLI, workflows and their agents, the skill, the policy, the state database (opened read-only), dashboard dependencies, every registered repository (path, Git root, base ref, check executables, git-ignored check files such as `node_modules/...` that worktrees will not have), declared requirements, and lists skill and MCP server names (names only).

`start` now runs preflight first and refuses, listing every problem, before any worktree or branch is created. Optional per-repository requirements, snapshotted into new runs:
```yaml
    requires:
      env: ["TEST_DATABASE_URL"]                   # presence only; values are never read or printed
      services: [{name: db, host: 127.0.0.1, port: 5433}]   # loopback only; other hosts fail without being contacted
```
A command stage whose requirements are not met is refused before it is claimed, so no attempt or repair round is spent. Limitations: service checks are TCP connects (a port that accepts connections can still be the wrong service or a database without the right schema); env checks see only the engine's own process environment; agent stages (e.g. QA) are not gated by the engine, the skill stops on preflight warnings instead; detection covers Vitest, Jest and pytest only.

### First run: safe disposable repository
```powershell
python examples/create_demo.py
```
This copies `examples/demo-app` (a tiny monorepo: Python backend, plain-JavaScript web, real tests) into its own Git repository under `.factory/demo/` and writes onboarding answers for it. In Claude Code, run `/factory setup` and say to use `.factory/drafts/demo-onboarding.json`, then make a request such as `/factory Add a priority to todo items`. See [QUICKSTART.md](QUICKSTART.md).

### Register your repositories
1. Prefer `/factory setup`, which writes the registry for you. By hand: copy repositories.example.yaml to repositories.local.yaml. Use actual absolute paths or paths relative to the registry file. Inspect real test commands. The initial workflows assume two distinct repos; backend-only needs just the backend repo.
2. Customize policies/default.yaml manually with the real shared-module paths (auth, access management, notifications, etc.). Defaults are conservative examples, NOT a verified dependency map. Database migrations require a separate operator-managed workflow.
3. Add per-module docs and API contracts to knowledge/. Use templates/feature.md as a task specification. Do not include credentials or production records.
4. Configure a test command that returns nonzero on failure. Worktrees do not inherit ignored node_modules, .venv or env files: register `setup:` and `env_files:` (see Worktree setup) so the engine prepares each new worktree. Never point env files at production secrets. For Windows npm.cmd, configure a native executable argv (e.g. node followed by the actual npm-cli.js or local Vitest entrypoint) rather than a shell launcher. Example frontend command after installing Vitest: ["node","node_modules/vitest/vitest.mjs","run"]. Replace this with the repo's real command. Backend can use an absolute Python executable path to the intended test environment.
5. Start the configured workflow:
```powershell
python -m factory start feature path/to/approved-feature.md
```
Workflow names map to workflows/<name>.yaml; 'feature' uses both repos, 'backend' uses one.
The engine snapshots YAML, repo refs/checks and blocked paths per run and creates one local branch/worktree per target. Existing working directories are untouched. Worktrees start at committed base refs, not unstaged edits. Do not use live production dependencies or credentials. Only run trusted test commands in a nonproduction environment.

## Workflow format
Each stage has a unique id, type (agent, command, approval), dependsOn list. Agent stages refer to a Markdown role under .claude/agents. Command stages reference a repository and registered check (argv list, no shell). Add stages and registered roles by editing YAML and Markdown, without changing the engine for these supported stage types. A stage is eligible only when all dependencies complete. V1 deliberately executes one running stage per run; DAG branches express dependency independence but not concurrent execution.

A stage may set `baseline: true` (see Workflow routing). Optional top-level `failurePolicy: {autoRepair: true, maxRepairRounds: 2}` controls bounded automatic repair of failed test/review stages. `maxRepairRounds` is 0-2 (the engine caps it at 2) and applies per failed stage, on top of the 3-attempt limit per stage. The policy is snapshotted when a run starts; runs created before this feature use the default shown. Categories `requirements`, `architecture`, `api-contract`, `protected-module`, `database-schema` and `security-policy`, or any classification with `human_decision: true`, always pause for the operator, whatever the policy says. A repair is refused (paused) if its target is not a completed implementation stage (agent with a `repo`) upstream of the failed stage in the DAG, or if it lists protected paths. An authorized repair reopens the target and invalidates every downstream stage, approvals included. When the repaired implementation stage reports pass, the engine fails it if the assertion count in its repo's test files dropped or skip/only markers grew. This is a token count, not a semantic check; the reviewer stage still judges test quality. Every decision and outcome is recorded in the `repairs` table, the event log and the dashboard.
The CLI accepts agent evidence as a Markdown/text file supplied by the controller; it does not authenticate the model's identity or certify the truth of a reviewer statement. Tests are real subprocess exit codes. Test/review evidence fingerprints capture the tracked diff and nonignored new files and stale evidence blocks approvals; they do not cover ignored files, external services, environment changes or live concurrent writes. Protected-path checks are post-execution checks, not OS sandboxing. Tool allowlists and skill instructions are additional advisory/host controls. Never use bypass permissions. Keep protected paths, test commands and worktrees under operator control.

## Workflow routing (V2 Phase 2, active)
`policies/routing.yaml` and the `bugfix`, `refactor` and `performance` workflows are active. Without the policy file, V1 repo-set selection applies (`F doctor` reports which).

- Base route from the intent: feature (backend-only → `backend`, frontend-only → `frontend`, both → `feature`), bugfix (`reproduce` QA baseline), refactor (test runs on the unchanged code before implementation), performance (`baseline-measure` QA baseline). Each route's `require` is checked on the chosen workflow, operator overrides (`--workflow`) included: `reviews: [plan, final]` means exactly one plan review (an approval stage with `review: plan`) that every implementation stage waits for, and exactly one final review (`review: final`) that waits for every other stage; plus any required stages. Older policies with `approvals: N` still validate.
- Risks add gates, never replace or remove stages. Gates are spliced right after their first existing anchor, and the anchor's dependents move behind the gate. A gate that cannot be anchored refuses the run. Since V2.1 risks add automated gates, not routine approvals: security adds `security-review`; database-schema adds `db-prerequisites` and `db-migrate`; shared-module and uncertain add none and are shown at the plan review. A security bugfix keeps `reproduce` and gains `security-review`, whose findings go to the final review. Labels are derived from risks: security-critical, cross-module, schema-change, needs-investigation.
- Risk evidence comes from three sources: paths under `## Affected components` that match `risks.*.paths`; direct importers of those files in the dependency graph that match them; classifier flags (`--risks`). Keywords are advisory only.
- Schema changes are an approved path, not a refusal: see [Local test database and migrations](#local-test-database-and-migrations-v21). Runs created before V2.1 keep their `schema-approval` checkpoint, which still needs an explicit note (`noteRequired`).
- Uncertainty is handled conservatively in two ways:
  - If no Affected-components path exists at the repos' base revision, the engine adds `uncertain` (label needs-investigation, shown at the plan review).
  - The impact stage must end its evidence with `Risk flags: none|uncertain|<risks>`. The engine fails it when the line is missing, says `uncertain`, names an unknown risk, or names a risk the run has no gates for. Gates are fixed at creation, so that last case means a new run.
- Baselines (`baseline: true`) must run with every covered repo at its base commit and unchanged. Their evidence records `Baseline revision: <repo>@<sha> (clean)` and is fingerprinted as `base:<repo>`. Approvals check that binding instead of the current diff.
- Pruning: a run uses only its repositories' stages, with transitive dependencies reduced. `feature` pruned to frontend equals `frontend.yaml` (tested).
- `F op plan-route ...` shows the decision; it writes only the dependency-graph cache. Decisions are stored in the run snapshot (`status.routing`, `diagnostics`) and a `routed` event. The workflow is fixed when the run is created.

Limitations: risk paths are generic examples, so replace them with your real module map. Path evidence needs real paths in the spec. Graph escalation is depth 1. The impact `Risk flags` line is a reported classification; the engine checks its consistency, not its truth. Runs created before activation keep their workflows and have no routing data.

## Context, memory and dependency graph (V2 Phase 3)
Provider-neutral engine features; any agent runtime uses them through the CLI (see `ADAPTERS.md`).

- **Dependency graph**: `F graph <repo> [--ref <commit>] [--files a,b]`. Built from Git objects at a commit (never the working tree): Python imports via `ast`, JS/TS `import`/`require`/dynamic `import()` with relative resolution (extensions and `index.*`). Cached at `.factory/graph/<repo>-<commit>.json`; a new commit is a new cache file. Routing uses it to find direct importers of affected files.
- **Context packages**: `F context <run> <stage> [--budget N]` (default 32000 characters, 4000-200000). Writes `.factory/evidence/<run>/<stage>-context.md` and returns its path, sha256 and per-section sizes. Sections in priority order, each with a budget share: header (stage, role, worktrees, rules, protected paths, routing, baseline note), specification, predecessor evidence (nearest first), approved memory for the run's repos, knowledge files ranked by word overlap with the spec, code map (graph neighbours and excerpts at the base revision of the affected files). The same state gives the same bytes. Blocked paths and `.env*`, key, secret and credential files are never included. Truncated parts are written in full to `<stage>-context/<name>.md`, named in the package.
- **Project memory**: facts in `knowledge/memory/MEM-###-*.md`, included in context packages for their scope (`all` or repository names). Anyone may `F memory propose` (to `.factory/memory/proposals`, refused if it looks like a secret, or a duplicate title). Only the operator promotes: `F memory show <id>`, then `F memory approve|reject <id> --note ...`. Approval is bound to the text that was shown. Every action is logged in `.factory/memory/log.jsonl`.

Limitations: context is measured in characters, not model tokens. Knowledge ranking is word overlap, with no embeddings. Python import resolution is heuristic (repo-relative modules and packages), and JS path aliases (`@/…`, tsconfig `paths`) are not resolved and count as external. Graph-based risk detection goes one importer deep. Memory approval is only as authenticated as access to the CLI.

## Governance (V2 Phase 4)
- **Budgets** (`policies/governance.yaml`, per-workflow overrides, `factory.local.yaml`; precedence in [ARCHITECTURE.md](ARCHITECTURE.md#budget-precedence)): agent invocations, stage attempts, repair rounds, run and stage minutes, tokens, cost. `hard` budgets refuse the next claim or repair (no attempt used); `advisory` ones warn. Tokens and cost count only when reported from real host telemetry; cost is unmetered under Claude Code. `/factory budget` or `python -m factory budget <run>`.
- **Runtime and model** (`policies/runtimes.yaml`): the engine picks a tier from role, risk and complexity, and the runtime maps it to a model name. A run keeps one runtime.
- **Permissions**: per-role tool classes and write scope (`none`/`own-repo`), the registry's `protected` paths, and Git integrity checked at report. The guard hook blocks destructive Git, remote writes, migrations, production access, factory-state writes, and role agents' use of approval operations. `python setup.py` installs it (in `.claude/settings.local.json`); remove it by deleting the `factory_guard.py` entry there (or from `.claude/settings.json` on installs made before 2.0.0). It also applies to your own Claude Code sessions in this folder.
- **Authorizing a migration or remote write**: in your own terminal (the hook blocks Claude from running it), `python -m factory op authorize migration --note "what, where" [--minutes 30]`. The grant allows one matching command and expires.
- **Audit**: `python -m factory audit <run>` writes `.factory/audit/<run>.json`, with invocations, model selection, usage, policy decisions, approvals, repairs, permission violations and stage outcomes, secrets redacted.
- **Migrations**: automatic on start, additive, with a backup in `.factory/backups/` first.
Enforcement strengths and limitations: `ADAPTERS.md`.
- **Guard scope**: blocking applies to factory-managed execution (factory agents, run worktrees, while a stage runs). Factory-control commands and engine-file edits are blocked always. Approval operations (`factory-approvals`, `scope: agent`) are blocked for role agents and worktree commands only, so your own approvals keep working.

## Request inbox and cancel (V2 Phase 6)
`/factory inbox` takes the oldest request queued from the dashboard (`op take-request` hands each one out once), runs Intake with it as untrusted requirement text, and records the outcome (`op close-request --status started|spec-saved|declined`). `/factory cancel <reason>` stops the selected feature for good after you confirm; nothing is deleted. `op annotate-hook-log --at <ts> --note` appends a note about an existing guard log entry without rewriting it.

## Worktree setup and agent isolation (V2.2)
- **Setup**: a registry entry can list `setup:` commands (argv lists, no shell; on Windows use `node <npm-cli.js> ci`, not `npm.cmd`). The engine runs them, in order, in each new worktree right after creating it, with a 30-minute limit per command. Output goes to `.factory/evidence/<run>/setup-<repo>.log`. A failing command removes the new worktrees and creates nothing. `doctor` checks each command like a check.
- **Env files**: `env_files: [.env, api/.env]` copies those files from the main checkout into each new worktree. Only git-ignored files are allowed (they never appear in diffs or commits). Contents are never logged, but agents working in that worktree can read them, so register only local development values.
- **One stage at a time**: a run claims one stage at a time (parallel execution was removed in V2.2). A claim while another stage of the run is running is refused without using an attempt. Shared services (`requires.services`) are still locked across runs.
- **Isolation check (engine)**: when an agent stage starts, the engine records a digest of what it may not change: every main checkout of the run's repositories, the run's other worktrees (all of them for a read-only role), the copied env files, and the operator-owned files (`workflows/`, `policies/`, `.claude/agents|hooks|skills`, `.claude/settings.json`, `repositories.local.yaml`, `factory.local.yaml`, `CLAUDE.md`). If any of them changed when the stage reports, the stage fails with `Changed outside the stage's assigned worktree`. Changes you make yourself during the stage count too: retry the stage.
- **Isolation guard (prevention)**: the guard hook allows a factory role's Edit/Write only inside the worktree of its own running stage, and refuses edits by a role with no running stage. Shell commands are not path-checked; the engine check above catches what they change in the places it watches. Files elsewhere on your machine are not watched.
- **Removed in V2.2 (feature freeze)**: parallel stages (`concurrency.max_stages`, the `parallel-stages` capability, `F schedule`), and the opt-in approval gates `impact-approval`/`security-approval` (`factory.local.yaml approvals.gates`). Configuration that still sets them is refused with a message, not ignored. Existing runs keep their stored stages.

## Role skills (V2.3)
- A skill is a Markdown file in `skills/<name>.md` (project-owned, gitignored; `skills/examples/` has a design and a security starter). Assign skills per role in `factory.local.yaml`: `skills: {frontend-developer: [design], qa: [security], reviewer: [security]}`. Any role in `.claude/agents` can get skills.
- A new run stores a copy (text and sha256) of the skills of the roles it uses; later edits apply to new runs only. The text goes into that role's context package under "Skills", after the specification. Skills are guidance: they never widen a role's permissions, and the package rules still apply.
- Refused before a run starts (and reported by `doctor`): an unknown role, a missing or empty file, a name outside `skills/`, or text that looks like a secret. Agents may not change `skills/`: a stage that does fails the isolation check.

## Recovery and publishing (V2 Phase 5)
- **After a crash**: `python -m factory recover <run>` fails dead command stages (retry them) and lists agent stages to abandon after you confirm they stopped.
- **Publishing (optional)**: `python -m factory publish prepare|commit|push|pr|status <repo> [--run <ref>]`. Commit needs the token shown by prepare. Push and PR each need a grant you create in your own terminal: `python -m factory op authorize remote-write --operation push --repo backend --note "..."` (then `--operation pr-create`). Uses your existing `gh` login; PRs are drafts; nothing is ever merged.

## Commands
Operators work by feature, not run id, through `/factory` in Claude Code:

| Command | Effect |
|---|---|
| `/factory start <spec> [workflow]` | Create a run (default workflow `feature`) and select it. |
| `/factory status` | Selected feature: progress, pending action, repairs; presents a waiting checkpoint. |
| `/factory resume` | Continue the selected feature. |
| `/factory approve [note]` | Approve the checkpoint last presented. |
| `/factory reject <feedback>` | Record feedback and block that checkpoint. |
| `/factory reopen [number\|stage] [note]` | Rework: with no stage, list the reopenable stages (completed agent stages with attempts left) and the feedback that will be used; with a stage, reopen it and invalidate everything downstream. The note defaults to the rejected checkpoint's feedback. |
| `/factory pause` | Start nothing new after the running stage finishes. |
| `/factory switch [number\|title]` | Choose the selected feature. |
| `/factory list` | All features with status and pending action. |
| `/factory <anything else>` | Natural-language request, e.g. `/factory add CSV export to todos`. Claude inspects the registered repos and knowledge, classifies the intent (spec-only, new feature, bug fix, refactor, performance, modification), drafts a spec, and asks only about unresolved decisions. The engine (`op intake`) then validates the spec, saves it as `tasks/<ID>-<slug>.md` (never overwriting), picks the workflow that covers exactly the affected repositories, and, unless spec-only, starts and selects the run. It refuses to implement while open questions remain, and refuses to switch away from an unfinished selected feature without confirmation. |

The selection is stored in the factory database (`settings` table), so it survives new Claude Code sessions. Feature titles come from the spec's first heading. Without an explicit choice, the engine uses the selected feature. If none is selected and exactly one feature fits the operation, it selects that one. If several fit, it asks for a numbered choice. It never switches away from a selected feature that cannot do the operation; it says why. Approvals are bound to the checkpoint presented with `op checkpoint`: a token over the stage, the code fingerprints and all other stage evidence. Approving after any of that changes, approving a checkpoint that was never presented, or approving with several checkpoints ready is refused. These rules live in the engine (`python -m factory op ...`), not only in the skill.

The ID-based commands below stay available as the controller's internal utility, and for backward compatibility. During routine execution operators don't need them.
- `python -m factory list`: list runs and state.
- `python -m factory status RUN_ID`: stages, worktrees, evidence, event log.
- `python -m factory next RUN_ID`: ready stages.
- `python -m factory check RUN_ID STAGE`: execute a ready configured test command.
- `python -m factory approve RUN_ID STAGE --note "reason"`: operator only.
- `python -m factory retry RUN_ID STAGE`: failed stage, with up to 3 total attempts.
- `python -m factory reopen RUN_ID AGENT_STAGE --note "review findings"`: invalidate that completed implementation stage and its downstream stage outputs/approvals for rework. Attempt counters remain bounded.
- `python -m factory abandon RUN_ID STAGE --note "process stopped"`: manually record interrupted running stage after confirming its process is no longer active. Never use this while agent or command is still executing.
- `python -m factory repair RUN_ID STAGE CLASSIFICATION_JSON`: controller only. Decides a bounded automatic repair of a failed test/review stage from a structured classification (`category`, `responsible_stage`, `evidence`, `affected_files`, `correction`, `human_decision`). Prints `{"action": "reopened", ...}` or `{"action": "pause", "reason": ...}`.
- `python -m factory claim RUN_ID STAGE` and `python -m factory report RUN_ID STAGE pass|fail EVIDENCE_FILE`: controller only. No approval or command stages can be reported as passed via this interface.

If a test or review fails, the controller classifies the failure and calls `repair`. Routine bugs inside the approved spec are reopened automatically, up to 2 rounds per failed stage. Anything else pauses for the operator, who can then reopen or retry manually. Attempts are not reset automatically. After human verification, manually commit/PR/merge each repo using normal organization controls. Worktrees are retained for inspection. To remove one, first preserve desired work and manually run git worktree remove on its path (without --force); then delete the corresponding local branch only when safe.

## Developer control centre (V2 Phase 6)
Build once, then serve the API and the built dashboard from one local process:
```powershell
cd dashboard; npm ci; npx vite build; cd ..
.venv\Scripts\python.exe -m uvicorn factory.api:app --host 127.0.0.1 --port 8000
```
Open http://127.0.0.1:8000. For UI development, run `npm run dev` in `dashboard/` as well and open http://127.0.0.1:5173 (it proxies `/api` to port 8000).

Sections: Overview (active/completed/blocked tasks, pending approvals, running agents, repositories, budgets, recent activity, doctor health), Tasks (queue a request, task list, per-task progress, workflow, quality, outputs, spec, GitHub, budget, activity), Workflows (dependency graph of a task with a stage drawer), Agents (runtime connection and capabilities, every agent invocation), Project Knowledge (memory review, knowledge files, dependency graph, impact reports), GitHub, Analytics (filters: date, repository, task type, runtime), Settings (read-only). Light, dark or system theme. Tasks are shown by title; run ids stay internal.

What the dashboard can and cannot do:
- It never launches agents. A request typed in the dashboard is queued in the engine's request inbox; run `/factory inbox` in Claude Code to take it through normal intake. The header shows the runtime's actual connection: "executing" only while a stage claimed through that runtime is running, otherwise "no live connection".
- Operator controls are engine transitions, re-checked atomically by the engine: pause, resume, retry a failed stage (not an approval stage; rework uses `/factory reopen`), cancel with a reason (refused while a stage is running; nothing is deleted), checkpoint present-then-approve/reject (the decision is bound to the presentation you saw; the approval token never leaves the server), memory show-then-approve/reject, and a read-only PR status refresh.
- No remote writes: commit, push and pull requests stay operator commands in the runtime, and push/PR still need a grant created in your own terminal. Nothing is merged.
- Settings are read-only; policies, workflows and the registry are edited in their files.

Security model: the API binds to 127.0.0.1, answers only loopback clients and loopback `Host` headers (DNS rebinding), sends no CORS headers, and requires for every state change a per-process session token (readable only same-origin), an allowed `Origin` and a JSON body. Every dashboard action, including refusals and requests blocked by these checks, is written to `<state>/audit/operator.jsonl` and, for task actions, as an `operator-action` event. Responses are redacted (declared env values and secret patterns; token and state keys dropped; checkpoint presentation details withheld). There is no multi-user authentication: keep it local, and keep the state directory private.

Dashboard end-to-end test (isolated state, cached `playwright-core` and an installed Chrome; nothing is downloaded): start an API on isolated state, then `node dashboard/e2e/dashboard.e2e.mjs` with `PLAYWRIGHT_CORE`, `CHROME`, `BASE` and `SHOTS` set (see the header of the file).
The review-model test builds its own fixture: `python dashboard/e2e/reviews_fixture.py <new dir> --serve 8770`, then
`node dashboard/e2e/reviews.e2e.mjs` with `BASE=http://127.0.0.1:8770` (plan review, migration status, exceptional
blocker, final approval eligibility). Run one browser suite at a time, each against its own fixture.

## Integration with existing tools
Native Claude Code skill/agents are provided as project files. Your existing frontend skill is not included; install or expose it in this project and specify its exact name for the frontend agent. Playwright/TestSprite are not provisioned. Register your real MCP servers and extend the QA agent tool allowlist with their exact authorized tool names; do not auto-install or give them production access. TestSprite may use an external service: approve what code/data may be sent. A missing required QA tool means blocked verification, not a pass.
V1 does not run Claude automatically from Python or require a separate LLM API key. Native agent invocation depends on your installed Claude Code version and subscription limits. If unavailable, stop rather than simulate.
## What is intentionally deferred
Parallel agents, centralized server/workers, external CI enforcement, agent cost telemetry (tokens are metered since Phase 4; cost is not), production schema management, automated git pushes and merges. These need separate designs. The real company repos, frontend workflow, MCP tool configuration and full live Claude session have not been tested here.

## Local test database and migrations (V2.1)
A repository with a database registers it once (operator-owned, in `repositories.local.yaml`; `/factory setup` asks):
```yaml
  app:
    path: D:/work/app
    serves: [backend, frontend]
    checks: {test-backend: [...], test-frontend: [...]}
    database:
      provider: postgresql            # postgresql | mysql | sqlite
      url_env: TEST_DATABASE_URL      # the env var NAME the tests read; its value is never read into evidence
      tool_env: DATABASE_URL          # optional: the name the migration tool reads (gets the same URL)
      designation: local-test         # required: your statement that this is a disposable local database
      migrations:
        tool: alembic                 # alembic | prisma | drizzle | django
        cwd: backend                  # optional, inside the repository (a monorepo's backend folder)
        # optional overrides (argv lists): upgrade, status, heads, verify, introspect, paths
```
Defaults per tool (commands run in `cwd`; each argv[0] must be a native executable on PATH, no `.cmd` launchers, as
for checks, so Node tools run as `node node_modules/<package>/<entry>`):

| Tool | Migration files | upgrade / status / heads / verify | Schema introspection (after the upgrade) |
|---|---|---|---|
| Prisma | `prisma/migrations/*/migration.sql` | `node node_modules/prisma/build/index.js migrate deploy` / `migrate status` | `prisma db pull --print`, parsed (models, `@map`, `@@map`) |
| Alembic | `alembic/versions/*.py`, `migrations/versions/*.py` | `alembic upgrade head` / `alembic current` / `alembic heads` | SQLAlchemy inspector, run with `python` in the repository environment |
| Django | `*/migrations/0*.py` | `python manage.py migrate` / `showmigrations` / – / `migrate --check` | `manage.py shell` with Django's connection introspection |
| Drizzle | `drizzle/*.sql`, `drizzle/meta/*.json` | `node node_modules/drizzle-kit/bin.cjs migrate` | none by default: set `introspect` (below) on PostgreSQL or MySQL |

On SQLite the engine reads the schema itself (read-only), whatever the tool. `introspect` is an argv that prints one
JSON line `{"table": ["column", ...]}` for the target database; it overrides the default.

Supported and verified (V2.1):

| Provider | Tool | Status |
|---|---|---|
| PostgreSQL | Prisma 6 | Verified end to end: PostgreSQL 18.6, Prisma 6.19.3, Node 22, Express ([tests/e2e_postgres](../tests/e2e_postgres/run.py), Windows 11) |
| SQLite | configured commands (`upgrade`, `status`, `verify`) | Verified by the automated suite with real SQLite migrations (`tests/test_v21.py`) |
| PostgreSQL, MySQL, SQLite | Alembic, Django, Drizzle | Implemented (defaults, parsers, introspection) and unit-tested; not yet run against a real project |
| MySQL | any | Configuration accepted; not verified. DDL is not transactional (see limitations) |

Prisma 7 moved the datasource URL into `prisma.config.ts` and changed CLI options; it has not been tested.

A run whose routing finds the `database-schema` risk gets two engine stages:
1. `db-prerequisites`, right after spec validation and before impact analysis: the registry block, the URL in
   `url_env` (scheme matches the provider), the authorization rules (designation, loopback host, a name that does not
   look shared), TCP connectivity, the migration tool's executables, and the tool's status command run with the same
   environment the tests use (driver and credentials). Every problem is listed at once and the stage fails with
   `Blocker: prerequisites`. Fix the environment and retry the stage; nothing was implemented yet. Run creation itself
   refuses a schema run whose repository has no valid `database` block.
2. `db-migrate`, after the implementation stage and before that repository's tests. It needs the plan review's
   authorization (see [SECURITY.md](../SECURITY.md#local-test-migrations-v21)), finds the new migration files,
   checks them against the approved `### Migration scope`, reads the schema, then runs status, heads (single head),
   upgrade, status (at head) and verify, reads the schema again and compares the two with the scope: every approved
   `create_table`, `add_column`, `drop_table` and `drop_column` must show in the database, and every table or column
   that changed must be accounted for by an approved operation. Indexes, constraints, types, renames and data changes
   are listed as not checkable by introspection. Each command is recorded with its redacted output.
   `db-prerequisites` also runs the introspection once, so a database that cannot be verified stops the run early.

The planner must add `## Database migration` with the subsections Schema changes, Affected tables and relationships,
Migration strategy, Data integrity, Effects on modules, Verification commands, Recovery strategy and Migration scope
(`- add_column tasks.due_at`, one operation per line; operations: create_table, drop_table, rename_table, add_column,
drop_column, alter_column, rename_column, create_index, drop_index, add_constraint, drop_constraint, create_type,
drop_type, modify_data). Without them the plan stage fails.

Failures: a `Blocker:` line (prerequisites, target, scope, history, unverifiable operations, a schema change in the
database that no approved operation explains, missing authorization) is an exceptional blocker; `F repair` refuses
routine categories for it. Other failures (no migration file, several heads, a migration error, an applied revision
edited afterwards, an approved change missing from the database after the upgrade) are routine implementation
defects and go through the normal bounded repair. A migration that ran is recorded as applied even when a check
after it fails, so the correction is always a new revision.

## Review model (V2.1)
Normal implementation runs stop for a human exactly twice:
1. **Plan review** (`contract-approval`, `approve-plan` in `backend`): `F op checkpoint` returns `review: plan` and a
   report with the impact report, the consolidated plan, the database prerequisites and the risk labels.
2. **Final review** (`final-approval`, `approve-result`): only when every other stage completed (the engine refuses
   otherwise). Its report covers the requirements, approved plan, implementation evidence, changed files per
   repository, migration results, API contract verification (QA), tests, security and code review findings,
   acceptance criteria, repairs, limitations (gates not configured or not run), reported tokens (or "unmetered") and
   time. The decision is bound to that exact code and evidence. Nothing is merged or deployed.

Between them the controller continues without asking. It stops only for an exceptional blocker: missing
credentials or prerequisites, work beyond the approved plan, a new architecture or schema decision, a prohibited
or unsafe operation, an exhausted hard budget or repair limit, or verification that cannot run. Spec-only intake stays
spec-only. Runs created before V2.1 keep their stages and approvals; their checkpoints are labeled plan or final from
the historical stage ids.

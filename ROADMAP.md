# Roadmap

Software Factory is local-first and built for a single developer. Each version extends the previous one without
replacing it. The deterministic Python engine stays the only writer of run state, human approvals and automatic-repair
limits stay in place, and existing runs and their history are never rewritten.

## Version history

| Version | Status | Summary |
|---|---|---|
| 1.0.0 (V1) | internal | Engine, workflows, checks, approvals bound to evidence, bounded repair, Claude Code skill and agents |
| 2.0.0-rc.1 (V2) | release candidate | Seven phases below plus release hardening |
| 2.0.0-rc.2 (V2) | release candidate | Cross-platform fixes from CI: canonical path attribution, verified dashboard stop, deterministic budget tests; see [CHANGELOG.md](CHANGELOG.md) and [RELEASE_NOTES.md](RELEASE_NOTES.md) |
| 2.1 (V2.1) | implemented, unreleased | Role-based repository resolution, early database prerequisites, plan-bound local test migrations, two normal review points, schema verification by introspection; verified end to end on PostgreSQL + Prisma 6 and SQLite; see [CHANGELOG.md](CHANGELOG.md) |
| V3 | not started | Additional runtime adapters (see "Next") |

## V1 baseline

| Area | What V1 provides |
|---|---|
| Engine | Scheduling of dependency graphs, one running stage per run, 3 attempts per stage, approvals bound by checkpoint tokens, reopen with downstream invalidation, bounded automatic repair (at most 2 rounds; categories that need a human always pause), a test-weakening guard, protected-path checks after each stage, evidence fingerprints |
| State | SQLite `runs`, `stages`, `events`, `repairs` and `settings`; a per-run snapshot of workflow, repositories, checks and blocked paths |
| Workflows | YAML with agent, command and approval stages, `dependsOn` and `failurePolicy`: `feature` (backend and frontend), `backend` and `frontend` |
| Agents | 7 Markdown roles with tool allowlists |
| Operator layer | `/factory` start, status, resume, approve, reject, reopen, pause, switch and list; natural-language intake |
| Dashboard | Read-only API and React UI |

Limitations that motivated V2:

- Environment problems were found mid-run.
- The registry was edited by hand.
- Workflows were chosen only by repository set.
- There were no budgets, no memory and no parallelism.
- There was no GitHub integration and no analytics.

## V2 phases (all done)

1. **Reliability and onboarding:** `doctor`, workflow `preflight`, readiness checks before command stages (declared
   environment variable names and loopback services), and guided repository registration that only appends.
2. **Workflow routing:**
   - The intent picks the workflow: feature, bugfix, refactor, performance or modification.
   - Risk evidence adds approval gates and never removes them.
   - The routing policy is operator-owned.
3. **Context and memory:** a dependency graph per commit, bounded and deterministic context packages for each stage,
   and project memory that only the operator promotes.
4. **Governance:**
   - hard and advisory budgets;
   - runtime and model selection by policy;
   - role permissions;
   - the PreToolUse guard hook;
   - single-use operator grants for migrations and remote writes;
   - a sanitized audit export;
   - versioned migrations with verified backups.
5. **Parallel execution and publishing:**
   - Several stages can run at once, within resource locks.
   - Claims are atomic and reserve budget.
   - Interrupted runs can be recovered, and stale results are rejected.
   - Optional commit, push and draft-PR helpers need a grant for each operation. There is no merge anywhere.
6. **Developer control centre:** a local dashboard with tasks, the workflow graph, quality, outputs, budgets, agents,
   knowledge and analytics. It offers governed operator actions, a request inbox and cancel.
7. **Distribution and developer experience:**
   - installer and update path;
   - onboarding without YAML;
   - project templates;
   - repository roles (`serves`) for monorepos and multiple services;
   - `factory.local.yaml`;
   - testing integrations;
   - dashboard launcher;
   - documentation and CI.

Release hardening for 2.0.0-rc.1:

- Budget precedence fixed.
- Hook installation is safe over existing settings.
- Versions follow semver order.
- Linux and macOS paths are handled in the skill.
- A demo project was added.
- Approval operations are guarded against role agents.
- The release is licensed under Apache-2.0.

## Feature freeze (V2.2)

No new features until real runs on large codebases settle. V2.2 removed what was unused (parallel stages, the opt-in
approval gates) and added only what real runs needed: per-repository worktree setup, env files, and a stronger
agent-isolation check. V3 adapters are not being started. The one exception since is role skills (V2.3), added at
the operator's request: it is configuration fed into the existing context package, with no new engine stage.

## Next

- Run the dashboard browser test in CI, and exercise real agent runs on Linux and macOS (CI covers install and tests only).
- V3, not started:
  - runtime adapters beyond Claude Code (Codex, Antigravity and others) through the contract in
    [ADAPTERS.md](ADAPTERS.md);
  - a runtime that can consume the dashboard inbox in the background.

## Architectural decisions

- **AD-1:** Diagnostics live in `factory/doctor.py`, separate from state transitions. The engine calls only
  `preflight` (on create) and `readiness` (before a command stage).
- **AD-2:** Environment requirements are opt-in per repository (`requires:`) and are snapshotted into new runs.
  Older runs are unaffected.
- **AD-3:** Registration appends text to the registry instead of re-dumping YAML, so comments survive. The result is
  parsed again and rolled back on any mismatch. Changing or removing an entry stays manual.
- **AD-4:** Service checks are TCP connects to loopback hosts only. Anything else is a failure, with no connection
  attempt.
- **AD-5:** There is one workflow per route, pruned to the run's repositories, rather than one file per route and
  repository set.
- **AD-6:** Superseded by AD-8. Only path evidence and classifier flags escalated; keywords were advisory.
- **AD-7:** New workflows and the routing policy were staged in `proposed/` folders until the operator approved them.
- **AD-8:** Risks are overlays. The intent picks the base workflow, and each risk splices gate stages after an anchor
  stage. Gates are never removed and also apply to overrides.
- **AD-9:** Schema changes go through an operator-approved path (`schema-approval`, which needs an explicit note).
  Agents never write migrations.
- **AD-10:** Uncertainty is a risk. Missing or unverifiable affected paths add `impact-approval`, and the impact stage
  must declare `Risk flags:`.
- **AD-11:** Baseline evidence is bound to the base revision: HEAD equals the base and the tree is clean.
- **AD-12:** The dependency graph reads Git objects at a commit, not the working tree, so it is deterministic and can
  be cached per commit.
- **AD-13:** Context packages are bounded by characters, with fixed section shares and the nearest evidence first.
  Truncated text goes to sidecar files.
- **AD-14:** Memory promotion is bound to the text that was presented (a token recorded by `show`). Only approved
  entries reach agents.
- **AD-15:** Provider neutrality.
  - Context, memory, graph and routing have no adapter imports.
  - The adapter surface is the CLI.
  - `ROLES_DIR` is the only place the engine names the Claude Code roles directory.
- **AD-16:** Schema versions use `PRAGMA user_version`, with additive steps only.
  - The backup is taken outside the write lock.
  - Under the lock, the backup is verified against the live data, and every original row must be unchanged after
    the migration.
  - A database newer than the code is refused.
- **AD-17:** Budget consumption is stored as rows in `usage`, so it survives restarts and can be audited. Hard budgets
  are checked before a claim or a repair, so a refusal uses no attempt. Token and cost budgets count only figures the
  runtime reported.
- **AD-18:** Model selection is policy (tiers, then the runtime's model names). The engine never names a model.
- **AD-19:** Permissions come in three strengths: host-enforced (tool lists, the guard hook), checked after execution
  (write scope, Git integrity) and advisory. The guard is text matching: a guardrail, not a sandbox.
- **AD-20:** Operator authorization for migrations and remote writes is a single-use, expiring grant, created by a
  command the guard blocks agents from running. Destructive Git and production access cannot be authorized.
- **AD-21:** Secret handling is based on content (patterns plus the exact values of declared environment variables).
  It applies to context packages, sidecars, memory proposals, hook logs and audit exports.
- **AD-22:** The engine owns scheduling. `claim` re-decides readiness, limits, locks and budget in one
  `BEGIN IMMEDIATE` transaction.
- **AD-23:** Resources are repository read/write locks per run, plus global exclusive locks on declared services and
  named resources. Read-only stages fail if the repository changes while they run.
- **AD-24:** Every result is bound to its claimed attempt. Superseded, duplicate or late results are rejected and
  recorded.
- **AD-25:** Publishing is split into Git (commit, push) and a forge interface (create a PR, read status; there is no
  merge method). Each push or PR needs a single-use grant. No credentials are stored.
- **AD-26:** The guard's default category scope is factory-managed execution. `scope: always` keeps factory-control
  commands and engine-file writes blocked everywhere. A broken install fails closed only for factory-managed shell
  commands.
- **AD-27:** The dashboard never launches agents. Requests go to an engine-owned inbox that a runtime session drains
  through normal intake. The runtime connection is reported only from engine records.
- **AD-28:** The API is a separate layer over provider-neutral read models.
  - It binds to loopback only and checks the Host header.
  - It sends no CORS headers.
  - It uses a session token, an Origin allowlist and JSON-only bodies.
  - It audits every action and every blocked attempt.
  - Checkpoint decisions bind to the presentation the operator saw.
- **AD-29:** Cancel is a run setting, never a deletion. It is refused while a stage runs.
- **AD-30:** Concurrent writes are attributed through the guard's log of edits inside run worktrees.
- **AD-31:** Historical audit records are never rewritten. Corrections are appended as annotations.
- **AD-32:** Workflows keep role slots (`backend`, `frontend`), and registry entries declare which ones they
  `serves`.
  - One serving repository keeps the stage id.
  - Several serving repositories clone the stage per repository.
  - A monorepo uses `<check>-<slot>` commands.
  - Entries without `serves` serve their own name.
- **AD-33:** Developer settings live in a gitignored `factory.local.yaml`.
  - It can only add test checks and set budgets and workflow budgets (V2.2 removed extra approval gates and concurrency).
  - Roles and sensitive-operation rules stay in the operator-owned policy files.
- **AD-34:** Installation is a stdlib-only `setup.py`, not a pip package.
  - A compatibility check refuses a newer database or a newer recorded installation.
  - Each version change is backed up and verified row by row.
  - `.factory/install.json` records the version and the shipped defaults.
  - Runtime-specific installation is the adapter's `install(root, py)`.
- **AD-35:** `factory dashboard` recognises its own server through `/api/instance`. It reuses that server, moves to a
  free port when needed, and stops only the process it recorded.
- **AD-36:** The guard hook is installed in `.claude/settings.local.json`, which is specific to the machine. An
  existing guard in `.claude/settings.json` is refreshed in place.
- **AD-37:** A hard budget set in `factory.local.yaml` caps the shipped per-workflow defaults. A stricter shipped
  value still applies, and per-workflow limits the developer writes explicitly are used as written. Runs keep the
  snapshot taken at creation.
- **AD-38:** The hook installer collapses duplicate guard entries within one settings file. A copy in the other file is
  reported and never edited. A settings file that is not valid JSON is refused.
- **AD-39:** Versions are ordered by semver, pre-releases included (`2.0.0-rc.1` < `2.0.0`).
- **AD-40:** Approval operations get a new guard scope, `agent`. It applies only to a factory role agent or a command
  in, or naming, a run worktree, so the operator's own approvals work while stages run. The `factory-approvals`
  category covers the approval CLI and the dashboard API's token and decision endpoints. Text matching, not a
  security boundary.

# Adapter interface

The engine (`factory/`) is provider-neutral: it holds state, routing, context, memory and the dependency graph, and talks only through the CLI below (JSON on stdout, exit 0 success, 1 error, 2 needs a choice). An agent runtime (Claude Code today; Codex, Antigravity or others later) is an *adapter*: it turns operator input into these calls and runs the roles. Adapter-specific code lives in `factory/adapters/` (Claude Code: role tool mapping, hook guard). The engine core names it only through `ROLES_DIR`, and through `doctor`'s checks for the skill, the agents and the hook. Model names live only in `policies/runtimes.yaml`.

`F` = `<venv python> -m factory`.

## What an adapter must do
1. Route operator text: `F op route <text>` → `{"kind":"command",...}` or `{"kind":"request"}` (intake).
2. Drive the loop: `F next <run>` → ready stages; `F claim <run> <stage>`; for agent stages `F context <run> <stage> [--budget N]` and hand the role the returned `path`; save the role's real evidence to a file; `F report <run> <stage> pass|fail <file>`. Command stages: `F check <run> <stage>`. Failed test/review stages: `F repair <run> <stage> <classification.json>`.
3. Stop at approval stages: `F op checkpoint` to present, and only an explicit operator command for `F op approve --note` / `F op reject --note`. Never approve on the model's own judgement.
4. Never write factory state, workflows, policies, the registry or `knowledge/memory/` directly.

## Capabilities
| Capability | Command | Output |
|---|---|---|
| Diagnostics | `F doctor`, `F preflight <workflow> [--repos]` | checks with ok/warn/fail |
| Onboarding | `F op templates`, `F op onboard --answers <json> [--apply] [--replace]`, `F op detect <path>`, `F op register ... [--serves] [--protected]` | plan, then appended registry entries and `factory.local.yaml` |
| Installation state | `F version`, `F upgrade [--backup]`, `F dashboard [--port] [--no-open] [--stop]` | versions and compatibility; verified upgrade report; dashboard URL (started or reused) |
| Routing | `F op plan-route --intent ... --repos ... --spec-file ... [--risks] [--workflow]` | route, labels, gates, reasons (no state change) |
| Intake / start | `F op intake ...`, `F op start <spec> [--workflow] [--risks]` | task id, run, routing |
| Run control | `F op status / resume / pause / switch / list / reopen` | run summary |
| Context package | `F context <run> <stage> [--budget 4000-200000]` | `{path, sha256, chars, budget, sections[]}` |
| Dependency graph | `F graph <repo> [--ref] [--files ...]` | files, local import edges, external packages at a commit |
| Project memory | `F memory list / propose / show / approve / reject` | proposals and approved entries |

## Guarantees the engine gives every adapter
- Context packages are deterministic for the same run state and budget (same sha256), never exceed the budget, and omit blocked paths and `.env*`/key/secret/credential files. Truncated parts are written in full to sidecar files named in the package.
- The graph is built from Git objects at a commit, not the working tree, and cached per commit.
- Memory reaches context packages only after `show` then `approve` with a note, by the operator; an entry changed after it was shown cannot be approved.
- Baseline stages, impact `Risk flags`, approval fingerprints and repair bounds are enforced by the engine whatever the adapter claims.

## Governance contract (V2 Phase 4)
Policies are operator-owned: `policies/governance.yaml` (budgets, per-role permissions, sensitive command categories) and `policies/runtimes.yaml` (runtimes, capabilities, model tiers, selection rules). Both are validated by `F doctor` and snapshotted into each new run, together with the run's runtime. Runs created before Phase 4 are *ungoverned*: they keep V1 behaviour and report `governed: false`.

| Capability | Command | Output |
|---|---|---|
| Claim with runtime | `F claim <run> <stage> --runtime <name>` | the stage plus `invocation {runtime, model, tier, fallback, reasons, complexity, role, budget_warnings}` |
| Report usage | `F usage <run> <stage> [--tokens N] [--cost-usd X] --source <where it came from>` | budget status |
| Budgets | `F budget <run>` | each budget: limit, `hard`/`advisory`, used, `metered`, exhausted |
| Audit export | `F audit <run> [--out file]` | path and counts; the file is JSON (schema 1) |
| Operator grant | `op authorize <category> --note ... [--minutes 30]` | a single-use grant; run by the operator in their own terminal, never by an adapter |

**Runtimes.** A runtime declares `capabilities` (`subagents`, `tool-restrictions`, `pre-tool-hooks`, `token-telemetry`, `cost-telemetry`), `models` per tier (`fast`/`standard`/`deep`) and a `default_tier`. The engine picks the tier: max(default, role preference, run risks, complexity), where complexity is high with more than one repo or six or more affected paths. It then returns that runtime's model name for the tier. A tier the runtime does not map falls back to its own `default_tier`, flagged `fallback: true`. It never switches to another runtime. Model names are opaque strings to the engine. The adapter passes the returned model to its own mechanism (Claude Code: the Agent tool's `model`). A run is fixed to one runtime; a claim naming another is refused. Starting a run on a runtime that lacks a capability its roles need (`requires`) is refused, naming the missing capabilities.

**Usage telemetry.** `agent_invocations` and stage durations are counted by the engine. Tokens and cost count only when the runtime declares `token-telemetry`/`cost-telemetry` *and* the adapter reports a figure the host actually gave it, with its `source`. Otherwise the budget shows `metered: false` and is never enforced. Adapters must not estimate. (Claude Code: `subagent_tokens` from the task notification; it reports no cost.)

**Guard hook (Claude Code adapter).** `.claude/hooks/factory_guard.py` is a PreToolUse hook (`python setup.py` merges it into `.claude/settings.local.json`, or refreshes an existing entry in `.claude/settings.json`). It blocks shell commands matching the sensitive categories and Edit/Write to factory state. Exit 2 blocks the call. Each blocked or authorized call is appended to `<state>/audit/commands.jsonl` as `{"at", "tool", "command" (secret patterns redacted, first 500 chars), "categories", "decision": "blocked"|"authorized", "agent" (the host's agent type/id when it gives one)}`. At `report` the engine attributes entries inside the stage's claim→report window to that stage. Other runtimes may write the same file in the same format.

## Enforcement guarantees
| Control | How | Strength |
|---|---|---|
| Hard budgets (agent invocations, stage attempts, repair rounds, metered tokens, cost if metered) | refused at `claim`/`repair` before any attempt is used; persisted in SQLite (`usage` table), so restarts don't reset them | engine-enforced |
| Advisory budgets (run/stage minutes by default) | warnings in `invocation.budget_warnings` and `F budget` | advisory |
| Hard `stage_minutes` | command stages: timeout of `F check`; agent stages: fails the stage at `report` | command: enforced; agent: post-execution |
| Role tool lists | `doctor` checks each `.claude/agents/*.md` against the role's policy tool classes; the host enforces the tool list | host-enforced (Claude Code) |
| Sensitive shell commands, writes to factory state | guard hook, before the call | host-enforced, text-pattern based |
| Migrations, remote writes | blocked unless a single-use operator grant exists | host-enforced plus operator grant |
| Destructive Git, production access | always blocked through the factory | host-enforced, text-pattern based |
| Write scope (`none`/`own-repo`), unchanged HEAD/branch/remotes, protected paths | compared at `report` against the state recorded at `claim` | post-execution: detects, cannot prevent |
| Secret content | regex patterns plus exact values of env vars named in `requires.env`, redacted from context packages, sidecars, memory proposals (refused), hook logs and audit exports | best effort |
| Schema migrations | versioned, additive (`PRAGMA user_version`), backup to `<state>/backups/` first, existing rows verified unchanged before commit | engine-enforced |

## Parallel execution contract (V2 Phase 5)
- A runtime declares `parallel-stages` in `policies/runtimes.yaml` only if it can run several agents at once. Without it, or for runs created before Phase 5, the engine's limit is 1 and every stage runs serially, whatever governance says.
- `F schedule <run>` returns `{limit, reason, running, claimable, waiting[{stage, reason}], checkpoints}`. It is a proposal; `F claim` decides atomically and may still refuse (`Concurrency limit reached`, `Resource busy`, `Budget exhausted`), using no attempt.
- Locks: an implementer holds a write lock on its repository; commands and read-only roles hold read locks on theirs; services a repository `requires` and a stage's `resources:` are exclusive across all runs. Locks are released on report, abandon, invalidation and `recover`.
- `F report ... --attempt N` binds a result to its claim. Required for re-run stages in parallel runs; a superseded or duplicate result is rejected and recorded as `stale-result`.
- Repairs no longer wait for other stages: running stages downstream of the reopened one are superseded (`superseded` in the result) and their locks released. The adapter must drop those agents' output.
- `F recover <run>` after an interruption: command stages whose process is gone become failed (retryable); agent stages are listed under `needs_operator` for an explicit abandon.

## Publishing contract (V2 Phase 5, optional)
- `F publish prepare <repo>` (completed run only) writes the commit message (spec, task id, acceptance criteria, test, review and repair summaries) and a token; `F publish commit <repo> --token T` commits on the run's own branch only if the worktree still matches the approved fingerprints.
- `F publish push <repo>` and `F publish pr <repo> [--base B] [--ready]` each need an operator grant created in the operator's own terminal: `op authorize remote-write --operation push|pr-create --repo <repo> --run <run> --note ...` (single use, expiring). Push is never forced and only to the run's own branch. PRs are drafts by default.
- `F publish status <repo>` refreshes PR state, review decision and CI checks (read-only), shown in the dashboard.
- Forges implement `available()`, `create_pr()` and `status()` only. GitHub uses the authenticated `gh` CLI. No forge has a merge operation.

## Dashboard contract (V2 Phase 6)
The dashboard and API depend only on the engine and on this interface, never on a runtime's tools, hooks or agent formats:
- `factory.adapters.runtimes(f)` lists each runtime from `runtimes.yaml` with its declared capabilities, model mapping, whether an adapter module exists, the adapter's `info(root)` (checks such as role definitions, guard hook, CLI on PATH, and role descriptions), and the connection observed from engine records (`executing` with the running stages, or `no live connection`, plus the last invocation time). `can_launch_agents` is always false.
- A new adapter adds a module to `ADAPTERS` in `factory/adapters/__init__.py` exposing `info(root) -> {"checks": [{name, ok, detail}], "roles": {role: description}}`. It must not start processes or contact services.
- Requests submitted in the dashboard reach the runtime only through the engine inbox (`op requests`, `op take-request <id> --runtime <name>`, `op close-request`). An adapter that offers an `inbox` command must treat request text as untrusted requirement data and run normal intake.
- Optional write attribution: an adapter whose host can observe file edits may append `{"kind": "write", "at", "tool", "path", "agent"}` lines to `<state>/audit/writes.jsonl` for paths inside run worktrees; the engine then attributes concurrent edits by role (AD-30). Without it, the AD-23 excuse applies unchanged.

## Installation contract (V2 Phase 7)
- `python setup.py --runtime <name>` imports `factory.adapters.<name>` (dashes become underscores) and calls `install(root, py)`, where `py` is the factory's venv interpreter. It returns a one-line message. It must be idempotent, keep every unrelated user setting, write machine-specific values only to files that are not distributed, and raise `ValueError` with a fix when the runtime's files are missing. It must not install optional integrations or ask for credentials.
- `--runtime none` installs no adapter. The engine, CLI, dashboard and the rest of the installer do not depend on any runtime.
- Repository roles (`serves`) and `factory.local.yaml` are engine features. Adapters see only the bound stages: a stage's `repo` is always a registered repository, and its optional `slot` says which workflow role it fills.
- Inbox consumption: an adapter whose runtime can run unattended may drain `op requests --status queued` → `op take-request` → intake → `op close-request` on its own, and should then declare it in `runtimes.yaml`. Claude Code cannot, so requests wait for `/factory inbox`, and the dashboard says so.

## Known limitations
- Command matching is textual. Indirection (scripts, aliases, encoded strings, `python -c` building a command) can evade it, and harmless text that contains a pattern is blocked (false positives). It is a guard rail, not a sandbox. Roles with shell access can still do anything the OS user can.
- The hook log attributes by time window, so a main-session command during a running stage is attributed to that stage.
- Write-scope and Git checks run after the stage. A violation fails the stage but is not undone automatically.
- Secret detection catches known shapes and declared env values only. Novel secrets in free text can pass.
- Guard scope: outside factory-managed execution (no factory agent, no run worktree path, no running stage), `scope: factory` categories are not enforced, so your own sessions work normally. A main-session command during a running stage counts as managed. `scope: agent` categories (`factory-approvals`: the approval CLI and the dashboard API's token and decision endpoints) apply only to a factory role agent or a command in or naming a run worktree, so the operator's controller can still decide checkpoints while stages run.
- Concurrent writers: a repository is excused from a stage's write-scope check while another stage holds its write lock. Edits made with edit tools are attributed from the host write log (Phase 6), so an implementer editing the other's worktree with Edit/Write now fails; edits made through shell commands, or by two concurrent stages of the same role, are still not attributed.
- The dashboard has no multi-user authentication; its protection is loopback binding, Host and Origin checks and a per-process session token. Any local process running as the same OS user can read `/api/session` from a loopback client.
- Dashboard runtime status comes from engine records: it cannot tell whether a runtime session is open but idle.
- Recovery trusts process ids on the same host; a reused pid can make a dead command stage look alive (it then stays running until abandoned). Agent stages cannot be checked or stopped by the engine; a superseded agent may keep editing its worktree until it ends, and the next attempt's checks see that.
- Token budgets are reserved per invocation but tokens are reported after the agent ends, so concurrent stages can together overshoot a token budget by their in-flight usage. Count budgets (invocations, attempts) cannot overshoot.
- The stable-revision check for readers compares content at report time; it does not prevent a write in the meantime, it fails the reader.
- CI status is fetched only on `publish status`; there is no background polling.
- Token figures are what the host reports to the adapter, and the adapter (the controlling model) relays them. The engine cannot verify them. Cost is unmetered for Claude Code.

## Writing a new adapter
Port the operator commands and loop of `.claude/skills/factory/SKILL.md` to the runtime's own instruction format, provide the seven role definitions (`.claude/agents/*.md` are plain Markdown prompts plus a tool list), add a `runtimes.yaml` entry that declares only the capabilities the runtime really has, pass `--runtime` on every claim, report only host-given usage, and keep the same rule: if the runtime cannot run a role as a separate agent, stop rather than act as the role in the controlling session.

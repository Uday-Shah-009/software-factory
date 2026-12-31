# Security

## Reporting a vulnerability

Please do not open a public issue. Use the repository's private vulnerability reporting (GitHub: Security → Report a
vulnerability) or contact the maintainers privately. Include the version (`python -m factory version`), the platform
and the steps to reproduce.

## What the factory is, and is not

Software Factory is a **local, single-user** orchestration tool. It runs on your machine with your user account's
permissions, and drives AI agents inside your own Claude Code session. It is not a multi-user service, and it is
**not a security sandbox**.

- **Agents run as you.** Role subagents can use the tools Claude Code gives them: shell, file edits and so on.
  Implementers are told to edit only their assigned worktree. The guard refuses a role's Edit/Write outside the
  worktree of its running stage. The engine fails an agent stage that changed a main checkout, another worktree of the
  run (any worktree, for a read-only role), a copied env file or an operator-owned factory file, and checks that no
  commits or protected paths were touched. Shell commands are not path-checked before they run, and files outside
  those places are not watched: this narrows what an agent can do unnoticed, it is not complete isolation.
- **Env files are readable by agents.** Files registered as `env_files` are copied into run worktrees, where agents
  can read them. Register only local development values, never production credentials.
- **The guard hook is a guardrail.** `.claude/hooks/factory_guard.py` is a Claude Code `PreToolUse` hook that matches
  commands against the sensitive-operation patterns in `policies/governance.yaml`: destructive git, remote writes,
  migrations, deployments, production access and factory-state tampering. It blocks known forms and logs every
  decision. Anything it has no pattern for gets through: an unusual spelling, a script that does the same thing, or a
  tool outside its matcher. It only runs where it is installed (`python setup.py`) and in sessions started after
  that.
- **No credentials are stored.** The factory never reads or prints secret values. Repository requirements name
  environment variables (presence is checked, values are not read), and context packages, memory, logs and audit
  exports are redacted by content. Pushes and pull requests use your own `git`/`gh` credentials, and only after a
  one-time grant you give from your own terminal.
- **Nothing is automatic beyond the run.** No commit, push, merge, deploy or production access happens without your
  explicit action. Automatic merging does not exist. The one migration the engine applies itself is described below.

## Approvals

Checkpoints are decided only by an explicit operator action: `/factory approve` or `/factory reject` typed in Claude
Code, or the dashboard. A decision is bound to the evidence that was presented: if code or evidence changes
afterwards, the decision is stale and refused. Every decision is recorded with its note and source.

**Agents and approval operations.** The `factory-approvals` guard category (`policies/governance.yaml`,
`scope: agent`) blocks a factory role agent from these, along with any command run in or naming a factory worktree:

- the approval CLI: `factory approve`, `op approve`, `op reject`, `op checkpoint`, `memory show|approve|reject`;
- the dashboard API's session-token, checkpoint and memory-decision endpoints.

Blocked attempts are written to `.factory/audit/commands.jsonl`. Your own `/factory approve` keeps working, even while
other stages run.

This is a guardrail, **not a security boundary**:

- It matches command text. A script file, an alias, an encoded string or code that builds the request at run time gets
  past it.
- It only sees tools that Claude Code passes to the hook (shell and file edits). It only works where the hook is
  installed, and only in sessions started after installation.
- Every process running as your user can still use the CLI, read the dashboard's session token and call its API.
  Same-user access is not prevented.
- An approval note that names a factory worktree path is treated as agent activity and blocked. Leave paths out of
  approval notes.

Every decision, from any source, is recorded with its note in the run's events and the audit export.

## Dashboard API

The dashboard API (`python -m factory dashboard`) listens on `127.0.0.1` only.

- It answers only loopback clients, and requires a loopback `Host` header, which defends against DNS rebinding.
- It sends no CORS headers, so other websites cannot read its responses.
- Requests that change state need the per-server session token, an allowed `Origin` and a JSON body. Refused attempts
  are audited too.
- The session token is readable from the same origin, so **any local process running as your user can use the API**.
  This is the same trust boundary as the CLI.
- It runs no agents and never executes request text. Requests typed into it are queued for `/factory inbox`.

Do not expose the dashboard port to a network, for example through port forwarding, a tunnel or `--host 0.0.0.0`.

## What is never distributed

`.gitignore` excludes:

- local state: `.factory/` (database, backups, evidence, audit logs, worktrees);
- personal settings: `.claude/settings*.json`, `.mcp.json`, `repositories.local.yaml`, `factory.local.yaml`;
- project knowledge and task specs (`knowledge/*`, `tasks/*` except their READMEs);
- credentials: `.env*`, `*.pem`, `*.key`, `secrets/`;
- `.venv/`, `node_modules/`, build output and logs.

Check `git status` before every commit anyway.

## Local test migrations (V2.1)

Approving a plan that contains a `## Database migration` section authorizes exactly one thing: the engine's
`db-migrate` stage may apply the operations listed under `### Migration scope` to the database the run verified in
`db-prerequisites`. It is a narrow, plan-bound permission, not a disabled protection:

- **Target.** Only a database the operator registered for that repository (`database:` in the registry) with
  `designation: local-test` (or `local-dev`), reached through a loopback host, whose name does not look like a shared
  environment (prod, production, staging, live, replica). All three must hold; host or name alone never suffice. The
  target fingerprint (provider, host, port, name, user, env var name) seen by `db-prerequisites` is bound to the plan
  approval. If the env var points elsewhere at migration time, the stage blocks.
- **Scope.** The plan approval records a hash of the plan and its scope list. If the plan changes or the review is
  invalidated, the authorization lapses. Every operation in the new migration files is parsed (SQL, Alembic, Django).
  An operation outside the scope, a destructive one that is not listed, or one the engine cannot parse (raw SQL in
  variables, `RunPython`, unknown `op.` calls) blocks the run for the operator. So does an edit to a migration that
  existed before the run. Applied revisions of the run are immutable: a fix is a new revision.
- **Files.** Only the migration file patterns of that database open for writing, and only while the plan approval
  stands. Everything else under protected or blocked paths stays protected.
- **Who runs it.** The engine, as a subprocess with the project's own tool (Alembic, Prisma, Drizzle, Django or the
  commands you configured), with the verified URL passed under the name the tool reads. Agents still cannot run
  migration commands: the guard hook keeps blocking them, and an approval grant is still needed for any migration
  outside this stage.
- **Credentials.** The URL and password are never stored or returned. Evidence, events, context packages, the
  dashboard and audit exports carry the fingerprint and `host:port/name` only, and command output is redacted.
- **Failure.** A failed migration fails the stage with the tool's real output. On PostgreSQL and SQLite, DDL is
  transactional, so the database stays at the last revision that applied. A routine defect in an in-scope migration
  is repaired within the repair budget; a scope, target or history problem is an exceptional blocker that only the
  operator resolves. Nothing is rolled back by hand and no failure is skipped.

- **Verification.** The engine reads the schema from the database before and after the upgrade (natively for SQLite;
  through the project's tool otherwise: `prisma db pull --print`, the SQLAlchemy inspector, Django introspection, or
  your `introspect` command). An approved change missing from the database is a routine failure. A table or column
  that changed without an approved operation behind it (a tool hook, a trigger, anything the file parser missed)
  blocks the run for the operator.

Limitations: the operation parser covers the common forms of each tool, not every dialect or ORM API. What it cannot
read blocks the run, it is not passed. Introspection compares tables and columns only: column types, indexes,
constraints, enum types and data changes are not compared. MySQL DDL is not transactional, so a failed MySQL
migration can leave partial changes that the operator must inspect. Verified end to end: PostgreSQL with Prisma 6, and
SQLite; Alembic, Django and Drizzle are implemented but not yet run against a real project (see
[REFERENCE.md](docs/REFERENCE.md#local-test-database-and-migrations-v21)).

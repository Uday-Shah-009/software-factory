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
  Implementers are told to edit only their assigned worktree. The engine checks afterwards that read-only roles changed
  nothing and that no commits or protected paths were touched, and fails the stage when they did. These are
  after-the-fact checks, not prevention.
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
- **Nothing is automatic beyond the run.** No commit, push, merge, deploy, migration or production access happens
  without your explicit action. Automatic merging does not exist.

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

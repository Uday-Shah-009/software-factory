# Testing integrations

Every quality gate produces real evidence or is shown as not run. The engine runs command checks itself as
subprocesses (an argv list, no shell) and records the exit code and output. A missing, unavailable or unconfigured
integration is never counted as a pass.

## Kinds

| Kind | How it runs | Configure |
|---|---|---|
| Unit tests | Workflow command stage `test` per repository | registry `checks.test` (monorepo: `test-backend`, `test-frontend`) |
| Integration, Playwright/e2e, security, custom | Extra command stage per repository, after its test stages | registry `checks.<name>` and `factory.local.yaml` `testing.gates: [<name>]` |
| Cross-repository integration | `integration` QA stage of the workflow | built in |
| TestSprite and other MCP tools | Used by the `qa` agent through the runtime's MCP connection | `.mcp.json` (yourself) and `factory.local.yaml` `testing.mcp: [testsprite]` |

`/factory setup` asks about all of these and writes the configuration after you confirm.

## Command checks

```yaml
# repositories.local.yaml (written by onboarding)
repositories:
  backend:
    checks:
      test: ["python", "-m", "pytest", "-q"]
      security: ["python", "-m", "bandit", "-q", "-r", "app"]   # any scanner installed in that environment
  frontend:
    checks:
      test: ["node", "node_modules/vitest/vitest.mjs", "run"]
      e2e: ["node", "node_modules/@playwright/test/cli.js", "test"]
# factory.local.yaml
testing:
  gates: [e2e, security]
```

For each repository in a run that defines the check, the engine adds a stage `<repo>-<check>` after all of that
repository's test stages, and the integration and review stages wait for it. A repository that does not define the
check gets no stage. The dashboard's quality panel then shows Playwright as "not configured", not as passed.

Checks run in the run's worktree, which starts from committed code without ignored files. A check that needs
`node_modules`, browsers or a test database must prepare or declare them:

- `requires.env` lists the names of environment variables it needs. Only their presence is checked; values are never read or printed.
- `requires.services` lists loopback services it needs, such as a test database on 127.0.0.1.

A command stage whose requirements are missing is refused before it is claimed, so no attempt is spent.

On Windows, use a native executable argv (`node` plus the tool's script) instead of `npm.cmd` or shell launchers.

## TestSprite (MCP)

TestSprite is an MCP server, so the runtime's QA agent uses it, not the engine. The factory never installs it or
gives it credentials:

1. Configure the TestSprite MCP server yourself in `.mcp.json`, following TestSprite's documentation. It may send code or data to an external service: decide what is allowed first.
2. Add `testing: {mcp: [testsprite]}` to `factory.local.yaml` (onboarding does this when you choose it).
3. `doctor` reports whether `.mcp.json` names it. The QA agent is briefed to use it. If the tool is unavailable or does not run, QA fails the stage with that reason.
4. The quality panel shows "TestSprite (via qa)" with the QA stage's status only when QA's evidence mentions it; otherwise "not executed" or "not configured".

## Gates and repairs

Extra checks are ordinary command stages. A failure goes through the same bounded repair as unit tests: at most two
automatic rounds, only for routine implementation bugs, and never by weakening tests. Evidence fingerprints bind each
result to the code it tested, so a later change makes the result stale before approval.

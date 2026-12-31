# Software Factory: instructions for Claude Code

This repository is a local orchestration tool. It drives multi-stage development runs against the repositories you register. It is not one of those target projects.

- Orchestrate runs only when the operator types `/factory`. Do not start, resume or change runs on your own.
- The Python engine (`python -m factory`) owns all state transitions. Never edit `.factory/` (database, evidence, worktrees) by hand.
- The repository registry (`repositories.local.yaml`), `workflows/` and `policies/` are operator-owned. Agents may not change them or write factory state.
- Never push, merge, deploy, apply database migrations or access production systems automatically. Each of these needs an explicit operator decision. The one exception is the engine's own `db-migrate` stage: after the operator approves a plan, the engine (never an agent or this session) applies exactly that plan's migration scope to the registered, designated local test database.
- In a target repository, follow that repository's own instructions (its CLAUDE.md, AGENTS.md, README, contracts) over assumptions.
- Never simulate a passing test, a review or an approval. Report what actually ran, with its output.
- When working on the factory itself, run the tests with `python -m unittest discover -s tests -t .` from the project venv. See CONTRIBUTING.md.

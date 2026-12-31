# Contributing

Thank you for helping. The factory's value is in its guarantees, so changes are judged first on whether they keep them.

## Ground rules

- The engine owns state. Runtimes, agents and the dashboard change state only through engine transitions, and those are re-checked inside the engine.
- No simulated evidence. A check that did not run is reported as not run, never as passed. Do not add code paths that report success without a real exit code or recorded evidence.
- No automatic remote writes. The factory never pushes, merges or deploys by itself, and applies no migration except the plan-scoped local test migration of its `db-migrate` stage. Anything remote needs an explicit operator grant.
- Never overwrite operator-owned configuration: the registry, `factory.local.yaml`, policies, workflows, tasks or memory. Installers and onboarding append, or refuse and explain.
- Keep the engine provider-neutral. Runtime-specific code belongs in `factory/adapters/<runtime>.py` and that runtime's folder (for example `.claude/`).
- Schema changes are additive migrations in `factory/migrate.py`, with a preservation check.

## Development

```powershell
python setup.py
.venv\Scripts\python.exe -m unittest discover -s tests -t . -v    # Linux/macOS: .venv/bin/python
```

The tests build synthetic Git repositories in temporary folders and need Git on PATH. They do not need network
access, credentials or a database server. The dashboard end-to-end test is described in `docs/REFERENCE.md`
("Developer control centre").

The PostgreSQL end-to-end check (Node.js, Express, Prisma 6) is separate, because it needs PostgreSQL server binaries
(`initdb`, `pg_ctl`; on PATH or `FACTORY_E2E_PG_BIN`), Node.js 22+ and npm, and it installs the template's locked
packages: `.venv\Scripts\python.exe tests/e2e_postgres/run.py`. It creates and removes its own throwaway cluster on a
free loopback port (trust auth, no password) and never connects to another server. Exit 0: passed, 1: a check failed,
2: unverified because a prerequisite is missing. Do not run it alongside the unit suite or a browser suite.

For UI work, run `npm run dev` in `dashboard/` (it proxies `/api` to a factory API on port 8000).

## License

By contributing you agree that your contributions are licensed under the [Apache License 2.0](LICENSE).

## Pull requests

- One topic per pull request, with tests for new behaviour and for each refusal path it adds.
- Update the docs that describe the behaviour (`docs/`, `ADAPTERS.md` for contract changes) and add a `CHANGELOG.md` entry under "Unreleased".
- Never commit local state or personal data: `.factory/`, `repositories.local.yaml`, `factory.local.yaml`, `.claude/settings*.json`, `knowledge/` and `tasks/` content, `.env*` files or credentials. `.gitignore` excludes them; check `git status` before committing.

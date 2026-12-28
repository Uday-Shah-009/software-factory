# Contributing

Thank you for helping. The factory's value is in its guarantees, so changes are judged first on whether they keep them.

## Ground rules

- The engine owns state. Runtimes, agents and the dashboard change state only through engine transitions, and those are re-checked inside the engine.
- No simulated evidence. A check that did not run is reported as not run, never as passed. Do not add code paths that report success without a real exit code or recorded evidence.
- No automatic remote writes. The factory never pushes, merges, deploys or applies migrations by itself. Anything remote needs an explicit operator grant.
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

For UI work, run `npm run dev` in `dashboard/` (it proxies `/api` to a factory API on port 8000).

## License

By contributing you agree that your contributions are licensed under the [Apache License 2.0](LICENSE).

## Pull requests

- One topic per pull request, with tests for new behaviour and for each refusal path it adds.
- Update the docs that describe the behaviour (`docs/`, `ADAPTERS.md` for contract changes) and add a `CHANGELOG.md` entry under "Unreleased".
- Never commit local state or personal data: `.factory/`, `repositories.local.yaml`, `factory.local.yaml`, `.claude/settings*.json`, `knowledge/` and `tasks/` content, `.env*` files or credentials. `.gitignore` excludes them; check `git status` before committing.

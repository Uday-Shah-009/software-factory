# Troubleshooting

Start with `/factory doctor` (or `.venv\Scripts\python.exe -m factory doctor`). Every warning and failure has a `fix`.

## Installation

| Symptom | Fix |
|---|---|
| `python: missing` / wrong version | Install Python 3.10+ and run `setup.py` with it (`py -3.12 setup.py` on Windows, `python3 setup.py` elsewhere). |
| `Creating .venv failed` on Debian/Ubuntu | `sudo apt install python3-venv`, then rerun. |
| `Installing requirements failed` | Network, proxy or package index. Fix it and rerun; setup is safe to repeat. |
| `node: missing` | Install Node.js 18+, or `python setup.py --no-dashboard`. |
| `npm ci failed` | Usually network or registry access. `dashboard/package-lock.json` pins exact versions. |
| PowerShell refuses `Activate.ps1` | You do not need activation: call `.venv\Scripts\python.exe` directly. |
| `Incompatible installation: … newer than this code` | You checked out an older version than the one that last used this state. Check out that version or newer; nothing was changed. |
| Guard hook `not installed` | `python setup.py`. It is active in new Claude Code sessions; review it with `/hooks`. |

## Onboarding and runs

| Symptom | Fix |
|---|---|
| `'<name>' is already registered differently` | Existing registry entries are never changed automatically. Edit `repositories.local.yaml` yourself, or choose another name. |
| `factory.local.yaml exists with different settings` | Rerun with `--replace` if you mean it (a backup `factory.local.<time>.yaml.bak` is kept). |
| `<path> is inside <top>, not its root` / a `git` failure on a repository | Register the repository's top folder. It must be a Git repository with at least one commit on its base branch. |
| `No registered workflow covers exactly …` | No repository serves the slot the workflow needs (`backend`/`frontend`). Add `serves` through onboarding, or save the request as spec-only. |
| `Missing command: <repo>/<check>` | The workflow runs a check the repository does not define. Add it to the registry, or `test-<slot>` for a monorepo. |
| A check fails in the worktree but passes in your checkout | Worktrees start from committed code without ignored files (`node_modules`, `.venv`, `.env`). Commit the change, or prepare the dependency in the worktree. Use `requires` for env vars and services. |
| `Preflight failed; nothing was created` | Read every listed item; each has a fix. |
| A stage is stuck `running` after a crash | `python -m factory recover <run>`. Confirm the process stopped, then abandon as it instructs. |

## Dashboard

| Symptom | Fix |
|---|---|
| `The dashboard is not built` | `python setup.py` (or `npm ci` and `npm run build` in `dashboard/`). |
| Opens on another port | The requested port was taken by another program; the notes say which port was used. |
| `A previous dashboard … is running but not answering` | `dashboard --stop` refuses to kill a process it cannot verify. Check the pid in `.factory/dashboard.json`; if it is the dashboard, stop it yourself (Task Manager, `kill <pid>`), then retry. |
| `dashboard --stop` says the record is stale | The recorded process had already exited, or its pid now belongs to another program. The record was removed and nothing was stopped. |
| `dashboard process … did not exit within 10s` | The stop signal was sent but the process is still running. The record is kept; stop the process by its pid, then run `--stop` again. |
| A request typed in the dashboard does nothing | Under Claude Code, requests wait in the inbox: run `/factory inbox`. |
| `403` on actions | Actions need the page's session token and a loopback origin. Reload the page served by the factory (not a copy on another host or port). |

## Restore a database backup

The engine and the installer back up `.factory/factory.db` before every migration or update
(`.factory/backups/factory-v<N>-<time>.db`, `factory-preinstall-<version>-v<N>-<time>.db`). To restore one:

1. Stop the dashboard and every Claude Code session using the factory.
2. Copy the current database aside, for example `copy .factory\factory.db .factory\factory.broken.db`.
3. Copy the backup over `.factory\factory.db`.
4. Check out the factory version that matches the backup (the version is in the file name).
5. Run `.venv\Scripts\python.exe -m factory doctor`.

Worktrees, evidence and audit logs live next to the database and are never deleted by updates.

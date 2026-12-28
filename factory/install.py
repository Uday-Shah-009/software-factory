"""Installation state (V2 Phase 7): version detection, compatibility checks, database backup and verified upgrade,
and the record of shipped defaults. Never fetches code, never edits operator-owned files (registry, factory.local.yaml,
policies, workflows, tasks, memory)."""
import hashlib, json, os, sqlite3
from datetime import datetime, timezone
from pathlib import Path
from . import __version__
from .migrate import LATEST, columns, snapshot

DEFAULTS = ("policies", "workflows", "templates", ".claude/agents", ".claude/skills", ".claude/hooks")

def parse(v):
    """Semantic-version sort key: a pre-release (2.0.0-rc.1) sorts before its release (2.0.0); build metadata is ignored."""
    core, _, pre = str(v).split("+")[0].partition("-")
    try: nums = tuple(int(x) for x in core.split("."))
    except ValueError: return None
    return nums + (((0, tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in pre.split("."))),) if pre else ((1, ()),))

def hashes(root):
    root = Path(root); out = {}
    for d in DEFAULTS:
        for p in sorted((root / d).rglob("*")) if (root / d).is_dir() else []:
            if p.is_file() and "__pycache__" not in p.parts: out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out

def info(root, state):
    """What is installed versus what this code is; read-only."""
    state = Path(state); db = state / "factory.db"; rec = state / "install.json"
    installed = json.loads(rec.read_text(encoding="utf-8")) if rec.is_file() else None
    schema = None
    if db.is_file():
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try: schema = con.execute("PRAGMA user_version").fetchone()[0]
        finally: con.close()
    problems = []
    if schema is not None and schema > LATEST:
        problems.append(f"The factory database is schema v{schema}, newer than this code (v{LATEST}): this code is older than the one that last used it. Check out the newer version again; nothing was changed.")
    if installed and parse(installed.get("version")) and parse(__version__) and parse(installed["version"]) > parse(__version__):
        problems.append(f"Installed version {installed['version']} is newer than this code ({__version__}): refusing a silent downgrade. Check out {installed['version']} or newer; to downgrade on purpose, restore a backup from {state / 'backups'} with the matching code.")
    return {"version": __version__, "installed": installed and installed.get("version"), "schema": schema, "schema_latest": LATEST,
            "database": str(db) if db.is_file() else None, "compatible": not problems, "problems": problems}

def upgrade(root, state, backup_always=False):
    """Back up the database, migrate it through the engine, verify that every pre-existing row is unchanged, and record
    the install. Refuses incompatible states without touching anything. Returns a report."""
    from .core import Factory
    root, state = Path(root), Path(state)
    now = info(root, state)
    if not now["compatible"]: raise ValueError(" ".join(now["problems"]))
    db = state / "factory.db"; backup = before = cols = None
    rec = state / "install.json"
    old = json.loads(rec.read_text(encoding="utf-8")) if rec.is_file() else {}
    changing = now["schema"] != LATEST or old.get("version") != __version__  # a plain reinstall copies nothing
    if db.is_file() and backup_always: changing = True
    if db.is_file() and changing:
        con = sqlite3.connect(db)
        try:
            cols, before = columns(con), snapshot(con)
            folder = state / "backups"; folder.mkdir(parents=True, exist_ok=True)
            backup = folder / f"factory-preinstall-{now['installed'] or 'unknown'}-v{now['schema']}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.db"
            dest = sqlite3.connect(backup); con.backup(dest)
            ok = snapshot(dest) == before; dest.close()
        finally: con.close()
        if not ok: raise ValueError(f"Backup {backup} does not match the database; nothing was migrated. Stop every factory process and retry.")
    if db.is_file() and not changing:
        con = sqlite3.connect(db); cols, before = columns(con), snapshot(con); con.close()
    f = Factory(root, state)  # creates or migrates (the engine's own migration also backs up and verifies)
    integrity = f.db.execute("PRAGMA integrity_check").fetchone()[0]
    after = snapshot(f.db, cols) if cols else {}
    f.db.close()
    changed = [t for t, v in (before or {}).items() if after.get(t) != v]
    if integrity != "ok" or changed:
        raise ValueError(f"Verification failed (integrity {integrity}; changed tables: {', '.join(changed) or 'none'}). Restore {backup} over {db} with every factory process stopped.")
    current = hashes(root)
    changed_defaults = sorted(p for p, h in current.items() if old.get("defaults", {}).get(p) not in (None, h))
    if changing or current != old.get("defaults"):
        rec.write_text(json.dumps({"version": __version__, "schema": LATEST, "at": datetime.now(timezone.utc).isoformat(), "defaults": current}, indent=1), encoding="utf-8")
    return {"version": __version__, "previous": now["installed"], "schema": {"from": now["schema"], "to": LATEST}, "backup": str(backup) if backup else None,
            "rows_preserved": {t: n for t, (n, _) in (before or {}).items()}, "integrity": integrity,
            "defaults_changed_since_last_install": changed_defaults,
            "recovery": f"If anything is wrong: stop every factory process, copy {backup} over {db}, and " + (f"check out version {now['installed']}." if now["installed"] else "go back to the code you used before this install.") if backup else None}

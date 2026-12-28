"""Versioned, additive SQLite migrations (V2 Phase 4). The version is PRAGMA user_version. Before an existing database
is migrated it is copied to <state>/backups/, and afterwards every pre-existing table must keep its exact rows."""
import hashlib, sqlite3
from datetime import datetime, timezone
from pathlib import Path

BASE = """
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, workflow TEXT NOT NULL, spec TEXT NOT NULL, config TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stages (run_id TEXT NOT NULL REFERENCES runs(id), id TEXT NOT NULL, position INTEGER NOT NULL, status TEXT NOT NULL, attempt INTEGER DEFAULT 0, output TEXT DEFAULT '', fingerprints TEXT DEFAULT '{}', PRIMARY KEY(run_id,id));
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, stage TEXT, event TEXT NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS repairs (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id), stage TEXT NOT NULL, target TEXT, round INTEGER, category TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL, classification TEXT NOT NULL, outcome TEXT NOT NULL, guard TEXT, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

def _v1(db):
    # V1/V2-Phase-3 schema, as created before versioning existed (fingerprints was itself an early additive column).
    for stmt in filter(str.strip, BASE.split(";")): db.execute(stmt)
    if "fingerprints" not in {r[1] for r in db.execute("PRAGMA table_info(stages)")}:
        db.execute("ALTER TABLE stages ADD COLUMN fingerprints TEXT DEFAULT '{}'")

def _v2(db):
    # Governance: persisted budget consumption and operator authorizations.
    db.execute("CREATE TABLE IF NOT EXISTS usage (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id), stage TEXT, metric TEXT NOT NULL, amount REAL NOT NULL, source TEXT NOT NULL, at TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS usage_run ON usage(run_id, metric)")
    db.execute("CREATE TABLE IF NOT EXISTS grants (seq INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, run_id TEXT, note TEXT NOT NULL, granted_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT, used_for TEXT)")

def _v3(db):
    # Parallel execution and publishing: resource locks held by running stages, scoped grants, pull request status.
    db.execute("CREATE TABLE IF NOT EXISTS locks (resource TEXT NOT NULL, mode TEXT NOT NULL, run_id TEXT NOT NULL, stage TEXT NOT NULL, attempt INTEGER NOT NULL, snapshot TEXT, at TEXT NOT NULL, PRIMARY KEY(resource, run_id, stage))")
    if "scope" not in {r[1] for r in db.execute("PRAGMA table_info(grants)")}:
        db.execute("ALTER TABLE grants ADD COLUMN scope TEXT")
    db.execute("CREATE TABLE IF NOT EXISTS pull_requests (run_id TEXT NOT NULL REFERENCES runs(id), repo TEXT NOT NULL, forge TEXT NOT NULL, number INTEGER NOT NULL, url TEXT NOT NULL, state TEXT NOT NULL, draft INTEGER NOT NULL, checks TEXT NOT NULL, review TEXT, updated_at TEXT NOT NULL, PRIMARY KEY(run_id, repo))")

def _v4(db):
    # Developer control centre: natural-language requests queued for a runtime session (the dashboard cannot run agents).
    db.execute("CREATE TABLE IF NOT EXISTS requests (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, intent TEXT NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL, runtime TEXT, taken TEXT, note TEXT, task_id TEXT, run_id TEXT, closed TEXT)")

MIGRATIONS = [(1, "base schema", _v1), (2, "usage and grants tables", _v2), (3, "locks, scoped grants, pull requests", _v3), (4, "request inbox", _v4)]
LATEST = MIGRATIONS[-1][0]

def columns(db):
    return {name: [c[1] for c in db.execute(f'PRAGMA table_info("{name}")')]
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()}

def snapshot(db, cols=None):
    """Row count and content hash of every user table (of the given columns only, if cols): the preservation proof."""
    out = {}
    for name, names in (cols or columns(db)).items():
        h, n = hashlib.sha256(), 0
        for row in db.execute(f'SELECT {", ".join(chr(34) + c + chr(34) for c in names)} FROM "{name}" ORDER BY rowid'):
            h.update(repr(tuple(row)).encode()); n += 1
        out[name] = (n, h.hexdigest())
    return out

def migrate(db, path):
    """Bring db (an open connection to file `path`) to LATEST. Returns None or {from, to, backup}."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > LATEST:
        raise ValueError(f"Factory database is version {version}, newer than this engine ({LATEST}); upgrade the engine")
    if version == LATEST: return None
    # Copy first: SQLite's backup cannot run while this connection holds the write lock.
    if db.in_transaction: db.commit()
    backup, copied = None, None
    if snapshot(db):
        folder = Path(path).parent / "backups"; folder.mkdir(exist_ok=True)
        backup = folder / f"factory-v{version}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.db"
        dest = sqlite3.connect(backup); db.backup(dest); copied = snapshot(dest); dest.close()
    db.execute("BEGIN IMMEDIATE")  # one migrator at a time; re-check under the lock
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version >= LATEST:
            db.execute("COMMIT"); return None
        cols = columns(db)
        before = snapshot(db, cols)
        if backup and before != copied:
            raise ValueError("The database changed while it was being backed up; nothing was migrated, retry")
        for number, _, step in MIGRATIONS:
            if number > version: step(db)
        after = snapshot(db, cols)  # additive: new columns and tables may appear, existing values may not change
        changed = [t for t, v in before.items() if after.get(t) != v]
        if changed:
            raise ValueError("Migration would change existing rows of: " + ", ".join(changed))
        db.execute(f"PRAGMA user_version={LATEST}")
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK"); raise
    return {"from": version, "to": LATEST, "backup": str(backup) if backup else None}

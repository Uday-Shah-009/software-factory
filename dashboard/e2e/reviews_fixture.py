"""Isolated V2.1 dashboard fixture: three routed runs on a monorepo with a real SQLite local test database, built by
the engine's public methods (nothing touches the real .factory). Agent stages carry clearly labelled fixture evidence
(no agent runs); the engine stages (db-prereq, db-migrate, checks) and the SQLite migrations really run.

  python dashboard/e2e/reviews_fixture.py <dir> [--serve PORT]

  "Fixture A plan review"    waits at Review 1 of 2 (plan)
  "Fixture B final review"   migrated and tested, waits at Review 2 of 2 (final)
  "Fixture C scope blocker"  plan approved, the migration exceeds the plan: exceptional blocker, final not eligible
"""
import json, os, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(ROOT))
import yaml
from factory.core import Factory
from tests.test_routing import active_root
from tests.test_v21 import CHECK_DB, MIGRATE, PLAN, PY, make_repo

def spec(title):
    return (f"# {title}\n<!-- factory: intent=new-feature repos=app -->\n## Objective\nTasks get an optional due date (dashboard fixture).\n"
            "## Functional requirements\n- Store and return due_at\n## Affected components\n- app: `app/models.py`, `db/schema.sql`\n"
            "## Acceptance criteria\n- A task keeps its due date\n## Non-goals\n- None\n## Open questions\n- None\n")

def build(base):
    base = Path(base).resolve()
    if base.exists(): raise SystemExit(f"{base} exists: give a new directory (the fixture never deletes anything)")
    base.mkdir(parents=True)
    root = active_root(base); f = Factory(root, base / "state"); runs = {}
    for key, title in (("B", "Fixture B final review"), ("C", "Fixture C scope blocker"), ("A", "Fixture A plan review")):
        repo = make_repo(base / f"repo-{key}", {"tools/migrate.py": MIGRATE, "tools/check_db.py": CHECK_DB, "app/models.py": "class Task: pass\n",
                                               "db/schema.sql": "-- see migrations\n", "db/migrations/0001_init.sql": "CREATE TABLE tasks(id INTEGER PRIMARY KEY, title TEXT);\n",
                                               "web/index.js": "export {}\n"})
        url = "sqlite:///" + (base / f"test-{key}.db").as_posix(); os.environ["FACTORY_TEST_DB_URL"] = url
        subprocess.run([PY, "tools/migrate.py", "up"], cwd=repo, env={**os.environ, "DATABASE_URL": url}, check=True, capture_output=True)
        db = {"provider": "sqlite", "url_env": "FACTORY_TEST_DB_URL", "tool_env": "DATABASE_URL", "designation": "local-test",
              "migrations": {"tool": "drizzle", "paths": ["db/migrations/*.sql"], "upgrade": [PY, "tools/migrate.py", "up"],
                             "status": [PY, "tools/migrate.py", "status"], "verify": [PY, "tools/migrate.py", "status", "--check"]}}
        cfg = base / f"repos-{key}.yaml"
        cfg.write_text(yaml.safe_dump({"repositories": {"app": {"path": str(repo), "serves": ["backend", "frontend"], "protected": ["db/migrations/*"],
            "checks": {"test-backend": [PY, "tools/check_db.py"], "test-frontend": [PY, "-c", "print('web ok')"]}, "database": db}}}))
        (base / f"spec-{key}.md").write_text(spec(title))
        run = f.start(None, base / f"spec-{key}.md", cfg, switch=True); runs[key] = run
        wt = Path(f.status(run)["repos"]["app"]["worktree"])
        def agent(k, text):
            a = f.claim(run, k, "agent")["attempt"]; r = f.finish(run, k, text + "\n\n(Dashboard fixture evidence: no agent ran.)", True, "agent", a)
            assert r["status"] == "completed", (k, r)
        def command(k):
            r = f.command(run, k); assert r["status"] == "completed", (k, r["output"])
        agent("validate", "PASS spec complete")
        command("db-prerequisites")
        agent("impact", "Impact: table tasks gains due_at; app/models.py\nRisk flags: database-schema")
        agent("plan", PLAN)
        if key == "A": continue
        cp = f.checkpoint(run); f.decide(run, "approve", "Fixture: plan approved by the fixture builder (not an operator decision)", cp["token"])
        sql = "ALTER TABLE tasks ADD COLUMN due_at TEXT;" + (" CREATE TABLE audit_log(id INTEGER PRIMARY KEY);" if key == "C" else "")
        (wt / "db/migrations/0002_due_at.sql").write_text(sql + "\n"); (wt / "app/models.py").write_text("class Task: due_at = None\n")
        agent("backend", "PASS backend"); agent("frontend", "PASS frontend")
        if key == "C":
            r = f.command(run, "db-migrate"); assert r["status"] == "failed" and "Blocker:" in r["output"], r["output"]
            rep = f.repair(run, "db-migrate", {"category": "implementation-bug", "responsible_stage": "backend", "evidence": "scope violation",
                                               "affected_files": ["app:db/migrations/0002_due_at.sql"], "correction": "-", "human_decision": False})
            assert rep["action"] == "pause", rep
            continue
        for k in ("db-migrate", "backend-tests", "frontend-tests"): command(k)
        agent("integration", "PASS contract verified"); agent("review", "PASS no findings")
    f.close()
    (base / "runs.json").write_text(json.dumps(runs))
    return root, base / "state"

if __name__ == "__main__":
    root, state = build(sys.argv[1])
    print("fixture ready:", state)
    if "--serve" in sys.argv:
        import uvicorn
        from factory.api import create_app
        uvicorn.run(create_app(root=root, state=state), host="127.0.0.1", port=int(sys.argv[sys.argv.index("--serve") + 1]), log_level="warning")

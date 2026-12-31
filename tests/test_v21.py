"""V2.1: role-based repository resolution, early database prerequisites, plan-bound local migrations and the
two-review model. Migrations run for real against a disposable SQLite database through a project-style migration
script (the engine path is the same one PostgreSQL uses; the isolated PostgreSQL E2E lives outside the unit suite)."""
import json, os, socket, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
import yaml
from factory import database as d, doctor, views
from factory.core import DEFAULT_APPROVAL_NOTE, Factory, ROOT, review_of
from factory.routing import validate_policy
from tests.test_routing import active_root, git

PY = sys.executable
MIGRATE = r'''import glob, os, pathlib, sqlite3, sys
path = os.environ["DATABASE_URL"].split("sqlite:///", 1)[1]
db = sqlite3.connect(path, isolation_level=None)
db.execute("CREATE TABLE IF NOT EXISTS _migrations(name TEXT PRIMARY KEY)")
done = {r[0] for r in db.execute("SELECT name FROM _migrations")}
files = sorted(glob.glob("db/migrations/*.sql"))
pending = [f for f in files if pathlib.Path(f).name not in done]
if sys.argv[1] == "status":
    print("applied:", ", ".join(sorted(done)) or "none"); print("pending:", ", ".join(pending) or "none")
    sys.exit(1 if pending and "--check" in sys.argv else 0)
for f in pending:
    db.execute("BEGIN")
    try:
        for stmt in filter(str.strip, open(f).read().split(";")): db.execute(stmt)
        db.execute("INSERT INTO _migrations VALUES(?)", (pathlib.Path(f).name,)); db.execute("COMMIT"); print("applied", f)
    except sqlite3.Error as e:
        db.execute("ROLLBACK"); print("failed", f, e); sys.exit(1)
'''
CHECK_DB = r'''import os, sqlite3
db = sqlite3.connect(os.environ["FACTORY_TEST_DB_URL"].split("sqlite:///", 1)[1])
cols = [r[1] for r in db.execute("PRAGMA table_info(tasks)")]
assert "due_at" in cols, cols
print("tasks columns:", cols)
'''
PLAN = """## Approach
Add a due date.
## Backend
Column and API field.
## Frontend
Show it.
## API contracts
GET /tasks returns due_at.
## Cross-module dependencies
None.
## Risks and mitigations
Nullable column, no data loss.
## Testing strategy
Backend test reads the column.
## Security considerations
None new.
## Acceptance criteria
- AC1 verified by backend tests
## Database migration
### Schema changes
tasks.due_at TEXT NULL
### Affected tables and relationships
tasks only
### Migration strategy
New revision 0002 after 0001.
### Data integrity
Nullable; existing rows unchanged.
### Effects on modules
models and API.
### Verification commands
migrate status --check
### Recovery strategy
Transactional DDL; corrective revision on failure.
### Migration scope
- add_column tasks.due_at
"""

def spec(repos="app"):
    return (f"# Due dates\n<!-- factory: intent=new-feature repos={repos} -->\n## Objective\nDue dates.\n## Functional requirements\n- FR1\n"
            "## Affected components\n- app: `app/models.py`, `db/schema.sql`\n## Acceptance criteria\n- AC1\n## Non-goals\n- None\n## Open questions\n- None\n")

def make_repo(path, files):
    path.mkdir(parents=True)
    for args in (("init",), ("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid")): git(path, *args)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True); (path / name).write_text(text)
    git(path, "add", "."); git(path, "commit", "-m", "fixture")
    return path

def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

class RoleResolutionTests(unittest.TestCase):
    """doctor, preflight, routing and run creation resolve repositories by the roles they serve."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.cfg = self.base / "repos.yaml"; self.ok = [PY, "-c", "print(1)"]
    def tearDown(self): self.temp.cleanup()
    def registry(self, **entries):
        repos = {}
        for name, serves in entries.items():
            path = self.base / name
            if not path.exists(): make_repo(path, {"app/models.py": "x = 1\n", "db/schema.sql": "-- schema\n"})
            repos[name] = {"path": str(path), "checks": {"test": self.ok}, **({"serves": serves} if serves else {})}
        self.cfg.write_text(yaml.safe_dump({"repositories": repos}))
    def pre(self, workflow): return doctor.preflight(ROOT, workflow, self.cfg)
    def fails(self, rep): return [i for i in rep["checks"] if i["status"] == "fail"]

    def test_one_monorepo_serving_both_roles(self):
        self.registry(app=["backend", "frontend"])  # the reported case: a repository named app, not backend/frontend
        for wf in ("feature", "backend", "frontend", "bugfix", "refactor", "performance"):
            with self.subTest(wf=wf): self.assertTrue(self.pre(wf)["ok"], self.fails(self.pre(wf)))

    def test_separate_and_single_role_repositories(self):
        self.registry(api=["backend"], web=["frontend"])
        self.assertTrue(self.pre("feature")["ok"])
        self.registry(api=["backend"])
        self.assertTrue(self.pre("backend")["ok"])
        self.registry(web=["frontend"])
        self.assertTrue(self.pre("frontend")["ok"])

    def test_names_equal_to_roles_still_work(self):
        self.registry(backend=None, frontend=None)
        self.assertTrue(self.pre("feature")["ok"])

    def test_several_repositories_for_one_role(self):
        self.registry(orders=["backend"], billing=["backend"], web=["frontend"])
        self.assertTrue(self.pre("feature")["ok"])
        f = Factory(active_root(self.base), self.base / "state")
        try:
            p = self.base / "s.md"; p.write_text(spec("orders,billing,web").replace("`db/schema.sql`", "`app/models.py`"))
            run = f.start(None, p, self.cfg, switch=True)
            ids = [s["id"] for s in f.status(run)["stages"]]
            self.assertTrue({"backend-orders", "backend-billing", "frontend", "backend-tests-orders", "backend-tests-billing"} <= set(ids), ids)
        finally: f.close()

    def test_missing_role_is_reported_with_a_fix(self):
        self.registry(api=["backend"])
        rep = self.pre("feature")
        bad = self.fails(rep)
        self.assertFalse(rep["ok"]); self.assertEqual(len(bad), 1)
        self.assertIn("needs a repository serving role 'frontend'", bad[0]["detail"]); self.assertIn("api serves backend", bad[0]["detail"])
        self.assertIn("serves list", bad[0]["fix"])

    def test_two_entries_for_one_path_point_to_serves(self):
        self.registry(app=["backend"])
        reg = yaml.safe_load(self.cfg.read_text()); reg["repositories"]["web"] = {**reg["repositories"]["app"], "serves": ["frontend"]}
        self.cfg.write_text(yaml.safe_dump(reg))
        bad = self.fails(self.pre("feature"))
        self.assertTrue(any("share one path" in i["detail"] and "serves: [backend, frontend]" in i["fix"] for i in bad), bad)

    def test_monorepo_run_binds_every_stage_to_the_one_repository(self):
        self.registry(app=["backend", "frontend"])
        f = Factory(active_root(self.base), self.base / "state")
        try:
            p = self.base / "s.md"; p.write_text(spec().replace("`db/schema.sql`", "`app/models.py`"))
            run = f.start(None, p, self.cfg, switch=True)
            st = f.status(run)
            self.assertEqual(sorted(st["repos"]), ["app"]); self.assertEqual(st["workflow"], "feature")
            self.assertEqual({s["repo"] for s in st["stages"] if s.get("repo")}, {"app"})
            self.assertEqual({s.get("slot") for s in st["stages"] if s.get("repo")}, {"backend", "frontend"})
        finally: f.close()

class DatabaseUnitTests(unittest.TestCase):
    CFG = {"provider": "postgresql", "url_env": "TEST_DATABASE_URL", "designation": "local-test", "migrations": {"tool": "alembic"}}
    def target(self, url, cfg=None):
        return d.target(cfg or self.CFG, {"TEST_DATABASE_URL": url})

    def test_schema_introspection_parsing_and_comparison(self):
        pulled = """datasource db {\n  provider = "postgresql"\n}\nmodel Task {\n  id    Int  @id\n  dueAt DateTime? @map("due_at")\n  owner User @relation(fields: [ownerId], references: [id])\n  ownerId Int @map("owner_id")\n  @@map("tasks")\n}\nmodel User {\n  id Int @id\n  tasks Task[]\n}\n"""
        self.assertEqual(d.prisma_tables(pulled), {"tasks": ["id", "due_at", "owner_id"], "User": ["id"]})
        before, after = {"tasks": {"id", "title"}}, {"tasks": {"id", "title", "due_at"}, "notes": {"id"}}
        checked, missing, odd = d.compare([["add_column", "tasks.due_at"], ["create_index", "tasks"]], [], before, after)
        self.assertEqual((missing, odd), ([], ["table notes created"]))
        self.assertIn("add_column tasks.due_at", checked); self.assertIn("(not checkable by introspection: create_index tasks)", checked)
        self.assertEqual(d.compare([["add_column", "tasks.due_at"]], [], before, before)[1], ["add_column tasks.due_at"])
        self.assertEqual(d.compare([["create_table", "public.notes"], ["drop_column", "tasks.title"]], [], before, {"tasks": {"id"}, "notes": {"x"}})[1:], ([], []))
        self.assertEqual(d.compare([["add_column", "tasks.*"]], [], before, {"tasks": {"id", "title", "a", "b"}})[2], [])
        self.assertEqual(self.target("sqlite:////tmp/x.db", {**self.CFG, "provider": "sqlite"})[0]["name"], "/tmp/x.db")  # absolute POSIX path
        self.assertEqual(self.target("sqlite:///C:/x/t.db", {**self.CFG, "provider": "sqlite"})[0]["name"], "C:/x/t.db")
        self.assertEqual(d.tool(self.CFG)["introspect"][-1], "TEST_DATABASE_URL")  # alembic reads the URL through SQLAlchemy
        self.assertNotIn("introspect", d.tool({**self.CFG, "migrations": {"tool": "drizzle"}}))

    def test_configuration_validation(self):
        self.assertEqual(d.validate(self.CFG), [])
        for bad, why in (({**self.CFG, "designation": None}, "designation"), ({**self.CFG, "provider": "oracle"}, "provider"),
                         ({**self.CFG, "url_env": "postgres://x"}, "url_env"), ({**self.CFG, "migrations": {"tool": "flyway"}}, "tool"),
                         ({**self.CFG, "migrations": {"tool": "alembic", "cwd": "../x"}}, "cwd"), ({**self.CFG, "migrations": {"tool": "alembic", "upgrade": "alembic upgrade"}}, "upgrade")):
            with self.subTest(why=why): self.assertTrue(any(why in p for p in d.validate(bad)), d.validate(bad))

    def test_target_is_fingerprinted_without_credentials(self):
        t, problems = self.target("postgresql+psycopg://app:s3cr3t-pw@127.0.0.1:5433/todo_test")
        self.assertEqual(problems, []); self.assertEqual(t["where"], "127.0.0.1:5433/todo_test")
        self.assertNotIn("s3cr3t-pw", json.dumps(t)); self.assertEqual(d.authorized(self.CFG, t), [])
        other, _ = self.target("postgresql://app:other@127.0.0.1:5433/todo_test2")
        self.assertNotEqual(t["fingerprint"], other["fingerprint"])
        self.assertEqual(self.target("")[1], ["TEST_DATABASE_URL is not set in the environment the tests run in"])
        self.assertIn("scheme 'mysql'", self.target("mysql://a@127.0.0.1/x")[1][0])

    def test_only_designated_loopback_non_shared_databases_are_authorized(self):
        cases = {"postgresql://a:b@db.internal:5432/todo_test": "not loopback", "postgresql://a:b@10.0.0.5/todo_test": "not loopback",
                 "postgresql://a:b@127.0.0.1/app_production": "shared environment", "postgresql://a:b@localhost/staging_copy": "shared environment",
                 "postgresql://a:b@127.0.0.1/": "names no database"}
        for url, why in cases.items():
            with self.subTest(url=url): self.assertTrue(any(why in p for p in d.authorized(self.CFG, self.target(url)[0])))
        t, _ = self.target("postgresql://a:b@[::1]:5432/todo_test")
        self.assertEqual(d.authorized(self.CFG, t), [])
        self.assertIn("does not designate", d.authorized({**self.CFG, "designation": "shared"}, t)[0])  # host and name alone never suffice

    def test_redaction(self):
        env = {"TEST_DATABASE_URL": "postgresql://app:pa%40ss@127.0.0.1/x"}
        text = "connect postgresql://app:pa%40ss@127.0.0.1/x failed for pa@ss and pa%40ss; also mysql://u:other@h/db"
        out = d.redact(text, d.secrets(self.CFG, env))
        for secret in ("pa%40ss", "pa@ss", "other@"): self.assertNotIn(secret, out)

    def test_unreachable_database_is_a_prerequisite_failure(self):
        cfg = {**self.CFG, "migrations": {"tool": "alembic", "upgrade": [PY, "-c", "0"], "status": [PY, "-c", "0"], "heads": [PY, "-c", "0"]}}
        env = {**os.environ, "TEST_DATABASE_URL": f"postgresql://app:hunter2-secret@127.0.0.1:{free_port()}/todo_test"}
        ok, lines, t = d.prerequisites(cfg, ROOT, env)
        self.assertFalse(ok); self.assertTrue(any("cannot connect to 127.0.0.1" in l for l in lines), lines)
        self.assertNotIn("hunter2-secret", "\n".join(lines))
        ok, lines, _ = d.prerequisites({**cfg, "migrations": {**cfg["migrations"], "status": ["definitely-not-a-tool-xyz"]}}, ROOT, env)
        self.assertTrue(any("migration status command: Executable not found" in l for l in lines))

    def test_sql_operations(self):
        ops, odd = d.ops_sql('ALTER TABLE "tasks" ADD COLUMN "due_at" TIMESTAMP(3), ADD COLUMN "prio" INT; CREATE INDEX "ix" ON "tasks"("due_at");'
                             "CREATE TABLE IF NOT EXISTS tags(id int); -- comment\nALTER TABLE tasks DROP COLUMN old; DROP TABLE x; DELETE FROM tasks; GRANT ALL ON x TO y")
        self.assertEqual(ops, [("add_column", "tasks.due_at"), ("add_column", "tasks.prio"), ("create_index", "tasks"), ("create_table", "tags"),
                               ("drop_column", "tasks.old"), ("drop_table", "x"), ("modify_data", "tasks")])
        self.assertEqual(odd, ["GRANT ALL ON"])

    def test_alembic_and_django_operations(self):
        alembic = '''revision = "b2"\ndown_revision = "a1"\ndef upgrade():\n    op.add_column("tasks", sa.Column("due_at", sa.DateTime(), nullable=True))
    op.create_index(op.f("ix_tasks_due_at"), "tasks", ["due_at"])\n    op.execute("UPDATE tasks SET due_at = NULL")\n
def downgrade():\n    op.drop_index(op.f("ix_tasks_due_at"), table_name="tasks")\n    op.drop_column("tasks", "due_at")\n'''
        self.assertEqual(d.operations("alembic", {"v/b2.py": alembic})["v/b2.py"],
                         ([("add_column", "tasks.due_at"), ("create_index", "tasks"), ("modify_data", "tasks")], []))
        self.assertEqual(d.ops_python("def upgrade():\n    op.bulk_insert(t, rows)\n", d.ALEMBIC, "op")[1], ["op.bulk_insert"])
        django = "class Migration(migrations.Migration):\n    operations = [migrations.AddField(model_name='task', name='due_at', field=models.DateTimeField(null=True)), migrations.RunPython(f)]"
        self.assertEqual(d.operations("django", {"t/migrations/0002_x.py": django})["t/migrations/0002_x.py"], ([("add_column", "task.due_at")], ["migrations.RunPython"]))

    def test_scope(self):
        scope = [("add_column", "tasks.due_at"), ("create_table", "tags"), ("create_index", "tasks")]
        self.assertEqual(d.violations(scope, [("add_column", "tasks.due_at"), ("create_index", "tasks")]), [])
        self.assertEqual(d.violations(scope, [("drop_table", "users"), ("add_column", "tasks.other")]), ["drop_table users (destructive)", "add_column tasks.other"])
        self.assertEqual(d.violations(scope, [("create_table", "tags"), ("drop_table", "tags")]), [])  # a correction undoing its own addition
        self.assertEqual(d.violations([("alter_column", "tasks.*")], [("alter_column", "tasks.title")]), [])

    def test_plan_sections_and_scope(self):
        self.assertEqual(d.plan_problems(PLAN), []); self.assertEqual(d.scope_of(PLAN)[0], [("add_column", "tasks.due_at")])
        self.assertIn("plan lacks database sections", d.plan_problems("## Approach\nx")[0])
        self.assertIn("unknown operations: nuke tasks", "; ".join(d.plan_problems(PLAN + "- nuke tasks\n")))

class MigrationRunTests(unittest.TestCase):
    """A whole routed run on a monorepo with a real (SQLite) local test database."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.root = active_root(self.base)
        self.repo = make_repo(self.base / "app", {"tools/migrate.py": MIGRATE, "tools/check_db.py": CHECK_DB, "app/models.py": "class Task: pass\n",
                                                  "db/schema.sql": "-- see migrations\n", "db/migrations/0001_init.sql": "CREATE TABLE tasks(id INTEGER PRIMARY KEY, title TEXT);\n",
                                                  "db/env.py": "# migration environment\n", "web/index.js": "export {}\n"})
        self.dbfile = self.base / "test.db"; self.url = "sqlite:///" + self.dbfile.as_posix()
        self.env = mock.patch.dict(os.environ, {"FACTORY_TEST_DB_URL": self.url}); self.env.start()
        subprocess.run([PY, "tools/migrate.py", "up"], cwd=self.repo, env={**os.environ, "DATABASE_URL": self.url}, check=True, capture_output=True)  # the existing schema
        self.db = {"provider": "sqlite", "url_env": "FACTORY_TEST_DB_URL", "tool_env": "DATABASE_URL", "designation": "local-test",
                   "migrations": {"tool": "drizzle", "paths": ["db/migrations/*.sql"], "upgrade": [PY, "tools/migrate.py", "up"],
                                  "status": [PY, "tools/migrate.py", "status"], "verify": [PY, "tools/migrate.py", "status", "--check"]}}
        self.cfg = self.base / "repos.yaml"
        self.cfg.write_text(yaml.safe_dump({"repositories": {"app": {"path": str(self.repo), "serves": ["backend", "frontend"], "protected": ["db/migrations/*", "db/env.py"],
            "checks": {"test-backend": [PY, "tools/check_db.py"], "test-frontend": [PY, "-c", "print('web ok')"]}, "database": self.db}}}))
        self.f = Factory(self.root, self.base / "state")
    def tearDown(self):
        self.f.close(); self.env.stop(); self.temp.cleanup()
    def start(self):
        p = self.base / "spec.md"; p.write_text(spec())
        return self.f.start(None, p, self.cfg, switch=True)
    def agent(self, run, key, evidence="PASS\nRisk flags: database-schema"):
        a = self.f.claim(run, key, "agent")["attempt"]; return self.f.finish(run, key, evidence, True, "agent", a)
    def work(self, run): return Path(self.f.status(run)["repos"]["app"]["worktree"])
    def write(self, run, name, text):
        (self.work(run) / name).parent.mkdir(parents=True, exist_ok=True); (self.work(run) / name).write_text(text)
    def columns(self):
        db = sqlite3.connect(self.dbfile)
        try: return [r[1] for r in db.execute("PRAGMA table_info(tasks)")]
        finally: db.close()
    def review(self, run, note):
        token = self.f.checkpoint(run)["token"]; return self.f.decide(run, "approve", note, token)
    def to_plan_review(self, run):
        self.assertEqual(self.f.command(run, "db-prerequisites")["status"], "completed")
        self.agent(run, "impact", "Impact: tasks table, app/models.py\nRisk flags: database-schema"); self.agent(run, "plan", PLAN)
    def stage(self, run, key): return self.f._stage(run, key)

    def test_full_run_two_reviews_autonomous_migration(self):
        run = self.start()
        st = self.f.status(run)
        self.assertEqual([(s["id"], review_of(s)) for s in st["stages"] if s["type"] == "approval"], [("contract-approval", "plan"), ("final-approval", "final")])
        ids = [s["id"] for s in st["stages"]]
        self.assertLess(ids.index("db-prerequisites"), ids.index("impact")); self.assertLess(ids.index("backend"), ids.index("db-migrate"))
        self.assertEqual(self.stage(run, "backend-tests")["dependsOn"], ["db-migrate"])
        self.agent(run, "validate")
        self.assertEqual(self.stage(run, "impact")["status"], "pending")  # prerequisites first
        pre = self.f.command(run, "db-prerequisites")
        self.assertEqual(pre["status"], "completed", pre["output"]); self.assertIn("Target: sqlite", pre["output"]); self.assertNotIn(self.url, pre["output"])
        self.agent(run, "impact", "Impact: tasks table in app/models.py\nRisk flags: database-schema")
        from factory.context import build
        package = Path(build(self.f, run, "plan")["path"]).read_text(encoding="utf-8")
        self.assertIn("Impact: tasks table in app/models.py", package)  # the planner sees the impact report
        self.agent(run, "plan", PLAN)
        cp = self.f.checkpoint(run)
        self.assertEqual((cp["stage"], cp["review"]), ("contract-approval", "plan"))
        for part in ("Review 1 of 2: plan", "Impact report", "Consolidated plan", "add_column tasks.due_at", "Database prerequisites"): self.assertIn(part, cp["report"])
        self.f.decide(run, "approve", "plan approved", cp["token"])
        self.assertEqual(json.loads(self.f._setting("dbauth:" + run))["scope"], [["add_column", "tasks.due_at"]])
        # autonomous stretch: everything until the final review runs without any approval becoming ready
        self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT;\n"); self.write(run, "app/models.py", "class Task: due_at = None\n")
        self.agent(run, "backend", "PASS backend"); self.write(run, "web/index.js", "export const due = 1\n"); self.agent(run, "frontend", "PASS frontend")
        self.assertFalse(any(s["type"] == "approval" and s["status"] == "ready" for s in self.f.status(run)["stages"]))
        self.assertNotIn("due_at", self.columns())
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "completed", m["output"])
        for part in ("db/migrations/0002_due_at.sql: add_column tasks.due_at", "Schema (introspected from the database): add_column tasks.due_at",
                     "Verified: status ok, verify command passed, schema matches the approved scope", "Applied: db/migrations/0002_due_at.sql"):
            self.assertIn(part, m["output"])
        self.assertIn("due_at", self.columns())
        for k in ("backend-tests", "frontend-tests"): self.assertEqual(self.f.command(run, k)["status"], "completed")
        self.assertIn("tasks columns:", self.stage(run, "backend-tests")["output"])
        self.agent(run, "integration", "PASS contract verified"); self.agent(run, "review", "PASS no findings")
        cp = self.f.checkpoint(run)
        self.assertEqual(cp["review"], "final")
        for part in ("Review 2 of 2: final", "Changed files", "A db/migrations/0002_due_at.sql", "db-migrate (completed)",
                     "PASS contract verified", "PASS no findings", "Tokens: unmetered"):
            self.assertIn(part, cp["report"])
        self.f.decide(run, "approve", "ship it", cp["token"])
        st = self.f.status(run)
        self.assertEqual(st["status"], "completed")
        self.assertEqual(sum(e["event"] == "human-approved" for e in st["events"]), 2)  # exactly two normal review points
        dump = json.dumps([st["events"], [s["output"] for s in st["stages"]], views.task(self.f, run)])
        self.assertNotIn(self.url, dump)

    def test_missing_prerequisites_stop_before_implementation(self):
        run = self.start(); self.agent(run, "validate")
        with mock.patch.dict(os.environ, {"FACTORY_TEST_DB_URL": ""}):
            r = self.f.command(run, "db-prerequisites")
        self.assertEqual(r["status"], "failed"); self.assertIn("FACTORY_TEST_DB_URL is not set", r["output"]); self.assertIn("Blocker: prerequisites", r["output"])
        self.assertEqual(self.stage(run, "impact")["status"], "pending")
        rep = self.f.repair(run, "db-prerequisites", {"category": "implementation-bug", "responsible_stage": "backend", "evidence": "x", "affected_files": [], "correction": "y", "human_decision": False})
        self.assertEqual(rep["action"], "pause"); self.assertIn("Exceptional blocker", rep["reason"])
        self.assertTrue(views.task(self.f, run)["blockers"])
        self.f.retry(run, "db-prerequisites"); self.assertEqual(self.f.command(run, "db-prerequisites")["status"], "completed")  # fixed environment, same run

    def test_plan_without_database_sections_fails(self):
        run = self.start(); self.agent(run, "validate"); self.f.command(run, "db-prerequisites"); self.agent(run, "impact")
        r = self.agent(run, "plan", "## Approach\nJust do it.")
        self.assertEqual(r["status"], "failed"); self.assertIn("Plan incomplete for an approved migration", r["output"])

    def test_migration_paths_open_only_after_plan_approval_and_only_for_new_files(self):
        run = self.start(); self.agent(run, "validate"); self.f.command(run, "db-prerequisites")
        self.write(run, "db/migrations/0002_early.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT;")
        r = self.agent(run, "impact")
        self.assertEqual(r["status"], "failed"); self.assertIn("Protected paths changed: app:db/migrations/0002_early.sql", r["output"])
        (self.work(run) / "db/migrations/0002_early.sql").unlink(); self.f.retry(run, "impact")
        self.agent(run, "impact"); self.agent(run, "plan", PLAN); self.review(run, "plan approved")
        self.write(run, "db/env.py", "# changed\n")  # protected, but not a migration file: still blocked
        self.assertIn("Protected paths changed: app:db/env.py", self.agent(run, "backend", "PASS")["output"])
        git(self.work(run), "checkout", "--", "db/env.py"); self.f.retry(run, "backend")
        self.write(run, "db/migrations/0001_init.sql", "CREATE TABLE tasks(id INTEGER PRIMARY KEY, title TEXT, due_at TEXT);\n")  # rewrites history
        self.agent(run, "backend", "PASS")
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "failed"); self.assertIn("Blocker: revision history", m["output"]); self.assertNotIn("due_at", self.columns())

    def test_scope_violation_and_destructive_operations_block(self):
        run = self.start(); self.agent(run, "validate"); self.to_plan_review(run); self.review(run, "plan approved")
        self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT; DROP TABLE tasks;")
        self.agent(run, "backend", "PASS"); self.agent(run, "frontend", "PASS")
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "failed"); self.assertIn("Blocker: migration scope violation, not in the approved plan: drop_table tasks (destructive)", m["output"])
        self.assertEqual(self.columns(), ["id", "title"])  # nothing ran
        rep = self.f.repair(run, "db-migrate", {"category": "implementation-bug", "responsible_stage": "backend", "evidence": "x", "affected_files": ["app:db/migrations/0002_due_at.sql"], "correction": "y", "human_decision": False})
        self.assertEqual(rep["action"], "pause")

    def test_unauthorized_or_changed_target_is_refused(self):
        run = self.start(); self.agent(run, "validate"); self.to_plan_review(run); self.review(run, "plan approved")
        self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT;"); self.agent(run, "backend", "PASS")
        other = "sqlite:///" + (self.base / "other.db").as_posix()
        with mock.patch.dict(os.environ, {"FACTORY_TEST_DB_URL": other}):
            m = self.f.command(run, "db-migrate")
        self.assertIn("Blocker: database target changed since the plan was approved", m["output"])
        self.assertFalse((self.base / "other.db").exists())
        self.f.retry(run, "db-migrate")
        with mock.patch.dict(os.environ, {"FACTORY_TEST_DB_URL": "sqlite:///" + (self.base / "prod.db").as_posix()}):
            self.assertIn("Blocker: unauthorized database target", self.f.command(run, "db-migrate")["output"])
        self.assertFalse((self.base / "prod.db").exists())

    def test_routine_migration_failure_recovers_and_applied_revisions_are_immutable(self):
        run = self.start(); self.agent(run, "validate"); self.to_plan_review(run); self.review(run, "plan approved")
        self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT; ALTER TABLE tasks ADD COLUMN due_at TEXT;")  # in scope, fails at runtime
        self.agent(run, "backend", "PASS"); self.agent(run, "frontend", "PASS")
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "failed"); self.assertNotIn("Blocker:", m["output"]); self.assertIn("Transactional DDL", m["output"])
        self.assertEqual(self.columns(), ["id", "title"])  # rolled back by the database, not by hand
        rep = self.f.repair(run, "db-migrate", {"category": "implementation-bug", "responsible_stage": "backend", "evidence": "duplicate column",
                                                "affected_files": ["app:db/migrations/0002_due_at.sql"], "correction": "add the column once", "human_decision": False})
        self.assertEqual(rep["action"], "reopened")
        self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT;"); self.agent(run, "backend", "PASS fixed")
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "completed", m["output"]); self.assertIn("due_at", self.columns())
        self.assertEqual(self.f.command(run, "backend-tests")["status"], "completed")
        # an applied revision may not be edited afterwards: corrections are new revisions
        self.f.reopen(run, "backend", "rework"); self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at INTEGER;")
        self.agent(run, "backend", "PASS")
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "failed"); self.assertIn("Applied migrations are immutable", m["output"])

    def migrations(self, **m):
        self.db["migrations"] = {**{k: v for k, v in self.db["migrations"].items() if k not in ("status", "verify")}, **m}
        c = yaml.safe_load(self.cfg.read_text()); c["repositories"]["app"]["database"] = self.db; self.cfg.write_text(yaml.safe_dump(c))
    def approved_migration(self):
        run = self.start(); self.agent(run, "validate"); self.to_plan_review(run); self.review(run, "plan approved")
        self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT;"); self.agent(run, "backend", "PASS"); self.agent(run, "frontend", "PASS")
        return run

    def test_schema_change_the_files_do_not_show_blocks(self):
        # the tool does more than the reviewed files say (a hook, a trigger, a plugin): only the database shows it
        rogue = ("import os,sqlite3,subprocess,sys; subprocess.run([sys.executable,'tools/migrate.py','up'],check=True); "
                 "c=sqlite3.connect(os.environ['DATABASE_URL'].split('sqlite:///',1)[1]); c.execute('CREATE TABLE rogue(x)'); c.close()")
        self.migrations(upgrade=[PY, "-c", rogue]); run = self.approved_migration()
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "failed")
        self.assertIn("Blocker: schema changed outside the approved scope (seen in the database, not in the plan): table rogue created", m["output"])
        self.assertIn("db/migrations/0002_due_at.sql", json.loads(self.f._setting("dbapplied:" + run)))  # it ran: immutable now
        self.assertEqual(self.f.repair(run, "db-migrate", {"category": "implementation-bug", "responsible_stage": "backend", "evidence": "x",
                                                          "affected_files": [], "correction": "y", "human_decision": False})["action"], "pause")

    def test_upgrade_that_changes_nothing_fails_verification(self):
        self.migrations(upgrade=[PY, "-c", "print('migrated')"]); run = self.approved_migration()   # exit 0, no schema change
        m = self.f.command(run, "db-migrate")
        self.assertEqual(m["status"], "failed"); self.assertNotIn("Blocker:", m["output"])
        self.assertIn("the database does not show the approved change: add_column tasks.due_at", m["output"])
        self.assertIn("db/migrations/0002_due_at.sql", json.loads(self.f._setting("dbapplied:" + run)))

    def test_final_approval_needs_every_gate(self):
        run = self.start(); self.agent(run, "validate"); self.to_plan_review(run); self.review(run, "plan approved")
        self.write(run, "db/migrations/0002_due_at.sql", "ALTER TABLE tasks ADD COLUMN due_at TEXT;")
        self.agent(run, "backend", "PASS"); self.agent(run, "frontend", "PASS"); self.f.command(run, "db-migrate")
        for k in ("backend-tests", "frontend-tests"): self.f.command(run, k)
        self.agent(run, "integration", "PASS")
        a = self.f.claim(run, "review", "agent")["attempt"]; self.f.finish(run, "review", "FAIL: injection in query", False, "agent", a)
        with self.assertRaisesRegex(ValueError, "Approval is not ready"): self.f.approve(run, "final-approval", "ship anyway")
        with self.assertRaisesRegex(ValueError, "no checkpoint waiting"): self.f.checkpoint(run)

class BackwardCompatibilityTests(unittest.TestCase):
    def test_existing_runs_keep_their_snapshot_and_old_gates(self):
        with tempfile.TemporaryDirectory() as t:
            base = Path(t); root = active_root(base)
            (root / "policies/routing.yaml").unlink()  # a pre-V2.1 run: no routing, its own workflow
            (root / "workflows/old.yaml").write_text(yaml.safe_dump({"stages": [
                {"id": "plan", "type": "agent", "agent": "planner"}, {"id": "contract-approval", "type": "approval", "dependsOn": ["plan"]},
                {"id": "schema-approval", "type": "approval", "noteRequired": True, "dependsOn": ["contract-approval"]},
                {"id": "final-approval", "type": "approval", "dependsOn": ["schema-approval"]}]}))
            f = Factory(root, base / "state")
            try:
                p = base / "s.md"; p.write_text("# Old\nbody")
                (base / "none.yaml").write_text("repositories: {}\n")
                run = f.create("old", p, base / "none.yaml")
                st = f.status(run)
                self.assertEqual([review_of(s) for s in st["stages"]], [None, "plan", None, "final"])  # derived from the historical ids
                f.claim(run, "plan", "agent"); f.finish(run, "plan", "plan", True, "agent")
                f.approve(run, "contract-approval", "ok")
                with self.assertRaisesRegex(ValueError, "needs an explicit note"): f.approve(run, "schema-approval", DEFAULT_APPROVAL_NOTE)
                f.approve(run, "schema-approval", "applied by the operator"); f.approve(run, "final-approval", "ok")
                self.assertEqual(f.status(run)["status"], "completed")
            finally: f.close()

    def test_older_policy_shape_still_validates(self):
        validate_policy({"routes": {"a": {"workflow": "x", "require": {"approvals": 2}}}, "intents": {"i": "a"}, "risks": {"uncertain": {}}})
        with self.assertRaisesRegex(ValueError, "require.reviews is"):
            validate_policy({"routes": {"a": {"workflow": "x", "require": {"reviews": ["plan"]}}}, "intents": {"i": "a"}, "risks": {"uncertain": {}}})

if __name__ == "__main__":
    unittest.main()

"""V2.1 PostgreSQL E2E: Node.js + Express + Prisma monorepo, disposable local PostgreSQL cluster (127.0.0.1:55432, trust
auth, no password), driven through the engine's public API. Engine stages (db-prereq, db-migrate, checks) run for real.
Agent stages are scripted stand-ins (no model runs): their evidence text is written by this harness, and the backend
"implementer" step edits schema.prisma and GENERATES the migration with Prisma itself. Approvals are made by this
harness, as the test operator of a disposable run.

Usage (from the repository root, project venv): python tests/e2e_postgres/run.py
Needs PostgreSQL server binaries (initdb, pg_ctl; on PATH or FACTORY_E2E_PG_BIN), Node.js 22+ and npm (installs the
template's locked packages). It creates its own cluster in a temp dir and removes it afterwards; it never touches
another PostgreSQL server. Exit 0: every check passed; 1: a check failed; 2: unverified (a prerequisite is missing)."""
import json, os, re, shutil, socket, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(ROOT))
import yaml
from tests.test_routing import active_root, git
from factory.core import Factory, review_of

TPL = Path(__file__).resolve().parent / "template"; PRISMA = "node_modules/prisma/build/index.js"
H = Path(tempfile.mkdtemp(prefix="factory-pg-e2e-"))
def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]
PORT = free_port()
URL = "postgresql://factory@127.0.0.1:%d/{}?schema=public" % PORT
os.environ.update({"CHECKPOINT_DISABLE": "1", "PRISMA_HIDE_UPDATE_MESSAGE": "1"})
LOG = []; FAILS = []
NPM_CI = ["cmd", "/c", "npm ci --prefer-offline --no-audit --no-fund"] if os.name == "nt" else ["npm", "ci", "--prefer-offline", "--no-audit", "--no-fund"]
def log(title, text=""): LOG.append(f"### {title}\n\n```\n{str(text).strip()}\n```\n" if text else f"### {title}\n"); print("==", title)
def check(cond, what):
    (LOG.append(f"- PASS {what}") if cond else (LOG.append(f"- **FAIL** {what}"), FAILS.append(what))); print(("PASS " if cond else "FAIL ") + what)

def sh(argv, cwd, env=None, ok=True):
    p = subprocess.run(argv, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if ok and p.returncode: raise SystemExit(f"{argv} failed ({p.returncode}):\n{p.stdout}\n{p.stderr}")
    return p.returncode, (p.stdout + p.stderr).strip()

def pg(tool):
    d = os.environ.get("FACTORY_E2E_PG_BIN")
    found = shutil.which(tool, path=d) if d else shutil.which(tool)
    if not found and os.name == "nt":
        found = next((str(p) for p in sorted(Path("C:/Program Files/PostgreSQL").glob(f"*/bin/{tool}.exe"), reverse=True)), None)
    return found

def cluster_start():
    """A throwaway cluster: trust auth (no password exists), loopback only, a free port, data in the temp dir."""
    sh([pg("initdb"), "-D", str(H / "data"), "-U", "factory", "-A", "trust", "-E", "UTF8", "--no-locale"], H)
    # output to a file: the server inherits the handles, a pipe would never close
    subprocess.run([pg("pg_ctl"), "-D", str(H / "data"), "-l", str(H / "pg.log"), "-o", f"-p {PORT} -c listen_addresses=127.0.0.1", "-w", "start"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, check=True)
def cluster_stop():
    subprocess.run([pg("pg_ctl"), "-D", str(H / "data"), "-m", "fast", "-w", "stop"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)

def fresh_db(db):
    """Recreate the disposable database on the disposable cluster (fixture reset, outside any run)."""
    for tool in ("dropdb", "createdb"):
        sh([pg(tool), "-h", "127.0.0.1", "-p", str(PORT), "-U", "factory", *(["--if-exists"] if tool == "dropdb" else []), db], H)

def make_repo(path, db):
    fresh_db(db); shutil.rmtree(path, ignore_errors=True)
    shutil.copytree(TPL, path, ignore=shutil.ignore_patterns("node_modules"))
    for a in (("init", "-q"), ("config", "user.name", "E2E"), ("config", "user.email", "e2e@example.invalid")): git(path, *a)
    git(path, "add", "."); git(path, "commit", "-qm", "fixture: todo monorepo")
    sh(NPM_CI, path / "api")
    # the existing schema, applied once by the project's tool before the run (fixture setup, not part of the run)
    code, out = sh(["node", PRISMA, "migrate", "deploy"], path / "api", {"DATABASE_URL": URL.format(db)})
    return out

def registry(path, repo, db_name):
    path.write_text(yaml.safe_dump({"repositories": {"app": {
        "path": str(repo), "serves": ["backend", "frontend"], "protected": ["api/prisma/migrations/*"],
        "checks": {"test-backend": ["node", "--test", "--test-concurrency=1", "api/test/tasks.test.js"], "test-frontend": ["node", "web/check.mjs"]},
        "database": {"provider": "postgresql", "url_env": "TEST_DATABASE_URL", "tool_env": "DATABASE_URL", "designation": "local-test",
                     "migrations": {"tool": "prisma", "cwd": "api"}}}}}))

SPEC = """# Task due dates
<!-- factory: intent=new-feature repos=app -->
## Objective
Tasks can carry an optional due date, stored in the database and shown in the web list.
## Functional requirements
- POST /tasks accepts an optional ISO `dueAt`; GET /tasks returns it.
- The web list shows the due date when present.
## Affected components
- app: `api/prisma/schema.prisma`, `api/src/app.js`, `api/test/tasks.test.js`, `web/app.js`
## Acceptance criteria
- A task created with dueAt is returned with the same dueAt.
- A task without dueAt still works (column nullable).
## Non-goals
- None
## Open questions
- None
"""
PLAN = """## Approach
Add a nullable `due_at` column to `tasks` via a new Prisma migration, expose it as `dueAt` in the API and render it in the web list.
## Backend
`Task.dueAt DateTime? @map("due_at")`; POST validates the ISO string; GET returns it.
## Frontend
`web/app.js` renders `(due <date>)` when dueAt is set.
## API contracts
POST /tasks {title, dueAt?: ISO-8601}; GET /tasks returns dueAt (ISO or null).
## Cross-module dependencies
None.
## Risks and mitigations
Nullable column: existing rows unaffected, no data loss.
## Testing strategy
Backend integration test creates a task with dueAt against the local test database and reads it back.
## Security considerations
Input validated as a date; no new endpoints.
## Acceptance criteria
As in the spec.
## Database migration
### Schema changes
Add nullable column tasks.due_at (timestamp).
### Affected tables
tasks
### Migration strategy
One new Prisma migration generated from schema.prisma; applied by the engine's db-migrate stage.
### Data integrity
Nullable, no default: existing rows keep NULL.
### Effects on modules
api/src/app.js (read/write dueAt), web/app.js (display).
### Verification
Engine introspects the schema after the migration; integration test round-trips dueAt.
### Recovery
Transactional DDL on PostgreSQL: a failed migration leaves the previous revision; corrections are new migrations.
### Migration scope
- add_column tasks.due_at
"""
APP_DUE = '''app.post("/tasks", async (req, res) => {
  if (typeof req.body.title !== "string" || !req.body.title.trim()) return res.status(400).json({ error: "title is required" });
  const dueAt = req.body.dueAt == null ? null : new Date(req.body.dueAt);
  if (dueAt && Number.isNaN(dueAt.getTime())) return res.status(400).json({ error: "dueAt must be an ISO date" });
  res.status(201).json(await prisma.task.create({ data: { title: req.body.title, dueAt } }));
});'''
TEST_DUE = '''
test("stores and returns a due date", async () => {
  const dueAt = "2027-01-15T09:00:00.000Z";
  const r = await fetch(`${base}/tasks`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ title: "due", dueAt }) });
  assert.strictEqual(r.status, 201);
  assert.strictEqual((await r.json()).dueAt, dueAt);
  const list = await (await fetch(`${base}/tasks`)).json();
  assert.strictEqual(list.find((t) => t.title === "due").dueAt, dueAt);
});
'''

class Run:
    def __init__(self, name, db):
        self.base = H / name; self.base.mkdir()
        self.db = db; os.environ["TEST_DATABASE_URL"] = URL.format(db)
        self.repo = self.base / "app"; log(f"[{name}] baseline: prisma migrate deploy on {db}", make_repo(self.repo, db))
        self.cfg = self.base / "repos.yaml"; registry(self.cfg, self.repo, db)
        self.f = Factory(active_root(self.base), self.base / "state")
        (self.base / "spec.md").write_text(SPEC)
        self.run = self.f.start(None, self.base / "spec.md", self.cfg, switch=True)
        self.wt = Path(self.f.status(self.run)["repos"]["app"]["worktree"])
        # dependencies are git-ignored: install them in the run worktree (what `factory doctor` tells operators to do)
        sh(NPM_CI, self.wt / "api")
    def agent(self, key, evidence):
        a = self.f.claim(self.run, key, "agent")["attempt"]; return self.f.finish(self.run, key, evidence, True, "agent", a)
    def command(self, key):
        r = self.f.command(self.run, key); log(f"engine stage {key}: {r['status']}", r.get("output", "")); return r
    def stage(self, key): return self.f._stage(self.run, key)
    def review(self, note):
        cp = self.f.checkpoint(self.run); r = self.f.decide(self.run, "approve", note, cp["token"]); return cp
    def columns(self):
        """Read-only, via the project's own tool (prisma db pull --print), independent of the engine."""
        _, out = sh(["node", PRISMA, "db", "pull", "--print"], self.wt / "api", {"DATABASE_URL": os.environ["TEST_DATABASE_URL"]})
        return out
    def implement(self, extra_model=False):
        """The scripted backend implementer: edit schema.prisma, generate the migration with Prisma (reads the DB, writes
        nothing to it), regenerate the client, change the route and the test."""
        api = self.wt / "api"; schema = api / "prisma/schema.prisma"
        s = schema.read_text().replace("  title String\n", '  title String\n  dueAt DateTime? @map("due_at")\n')
        if extra_model: s += '\nmodel AuditLog {\n  id   Int    @id @default(autoincrement())\n  note String\n\n  @@map("audit_log")\n}\n'
        schema.write_text(s)
        _, sql = sh(["node", PRISMA, "migrate", "diff", "--from-schema-datasource", "prisma/schema.prisma", "--to-schema-datamodel", "prisma/schema.prisma", "--script"],
                    api, {"DATABASE_URL": os.environ["TEST_DATABASE_URL"]})
        mig = api / "prisma/migrations/20261229120000_task_due_at/migration.sql"; mig.parent.mkdir(parents=True); mig.write_text(sql + "\n")
        log("implementer: prisma migrate diff generated", sql)
        sh(["node", PRISMA, "generate"], api)
        app = (api / "src/app.js").read_text()
        app = re.sub(r'app\.post\("/tasks".*?\n\}\);', lambda _: APP_DUE, app, flags=re.S); (api / "src/app.js").write_text(app)
        (api / "test/tasks.test.js").write_text((api / "test/tasks.test.js").read_text() + TEST_DUE)
        (self.wt / "web/app.js").write_text('export function render(tasks) {\n  return tasks.map((t) => `<li>${t.title}${t.dueAt ? ` (due ${t.dueAt.slice(0, 10)})` : ""}</li>`).join("");\n}\n')
        return sql

def main():
    # ---------------- run 1: the normal path ----------------
    r = Run("main", "todo_test")
    st = r.f.status(r.run); ids = [s["id"] for s in st["stages"]]
    log("routed stages", "\n".join(f"{s['id']} ({s['type']}{', review ' + review_of(s) if review_of(s) else ''})" for s in st["stages"]))
    check([review_of(s) for s in st["stages"] if s["type"] == "approval"] == ["plan", "final"], "exactly two approval stages: plan and final (no separate database approval)")
    check(ids.index("db-prerequisites") < ids.index("impact") < ids.index("plan"), "database prerequisites run before impact analysis, impact before planning")
    r.agent("validate", "PASS spec complete (scripted stand-in)")
    check(r.stage("impact")["status"] == "pending", "impact waits for the database prerequisites")
    pre = r.command("db-prerequisites")
    check(pre["status"] == "completed" and "Connectivity: tcp ok" in pre["output"] and "Schema introspection: ok" in pre["output"],
          "early prerequisites: provider, Prisma tool, TCP connectivity, migrate status and introspection all verified")
    r.agent("impact", "Impact (scripted stand-in): table tasks gains due_at; api/prisma/schema.prisma, api/src/app.js, web/app.js.\nRisk flags: database-schema")
    r.agent("plan", PLAN)
    cp = r.review("Plan approved (E2E harness, disposable run)")
    log("plan review report (excerpt)", cp["report"][:2500])
    check(cp["review"] == "plan" and "Impact" in cp["report"] and "add_column tasks.due_at" in cp["report"], "one consolidated plan review carries impact, plan and migration scope")
    sql = r.implement(); r.agent("backend", "PASS backend (scripted stand-in; migration generated by prisma migrate diff)")
    r.agent("frontend", "PASS frontend (scripted stand-in)")
    check(not any(s["type"] == "approval" and s["status"] == "ready" for s in r.f.status(r.run)["stages"]), "no approval requested between the plan and the migration")
    check("due_at" not in r.columns(), "the column does not exist before db-migrate (nothing applied by hand)")
    m = r.command("db-migrate")
    check(m["status"] == "completed", "db-migrate applied the approved Prisma migration (prisma migrate deploy)")
    check("Schema (introspected from the database): add_column tasks.due_at" in m["output"] and "schema matches the approved scope" in m["output"],
          "schema verified by introspecting PostgreSQL after the migration")
    check('"due_at"' in r.columns() or "due_at" in r.columns(), "independent read (prisma db pull): tasks.due_at exists")
    bt = r.command("backend-tests"); ft = r.command("frontend-tests")
    check(bt["status"] == "completed" and "# fail 0" in bt["output"] and "# pass 3" in bt["output"], "backend integration tests pass against PostgreSQL (3 tests, incl. due date round trip)")
    check(ft["status"] == "completed", "frontend check passes")
    r.agent("integration", "PASS contract (scripted stand-in)"); r.agent("review", "PASS no findings (scripted stand-in)")
    cp = r.review("Final approval (E2E harness, disposable run)")
    check(cp["review"] == "final", "final review presented after every gate passed")
    st = r.f.status(r.run)
    check(st["status"] == "completed", "run completed")
    check(sum(e["event"] == "human-approved" for e in st["events"]) == 2, "exactly two human approvals in the whole run")
    check(not [e for e in st["events"] if e["event"] in ("committed", "pushed", "pr-opened")], "nothing committed, pushed or merged")

    # ---------------- run 2: refusals (separate repo, state and database) ----------------
    n = Run("neg", "todo_neg_test"); good = os.environ["TEST_DATABASE_URL"]
    n.agent("validate", "PASS (scripted stand-in)")
    os.environ["TEST_DATABASE_URL"] = URL.format("todo_neg_test").replace(str(PORT), str(free_port()))
    p = n.command("db-prerequisites")
    check(p["status"] == "failed" and "cannot connect to 127.0.0.1:" in p["output"] and "Blocker: prerequisites" in p["output"], "unreachable database stops the run before implementation")
    n.f.retry(n.run, "db-prerequisites"); os.environ["TEST_DATABASE_URL"] = URL.format("todo_staging")
    p = n.command("db-prerequisites")
    check(p["status"] == "failed" and "looks like a shared environment" in p["output"], "a staging-named database is refused at prerequisites (no connection attempted)")
    n.f.retry(n.run, "db-prerequisites"); os.environ["TEST_DATABASE_URL"] = good
    check(n.command("db-prerequisites")["status"] == "completed", "prerequisites pass once the local test database is configured")
    n.agent("impact", "Impact (scripted stand-in): tasks.due_at\nRisk flags: database-schema"); n.agent("plan", PLAN); n.review("Plan approved (E2E harness)")
    n.implement(extra_model=True); n.agent("backend", "PASS (scripted stand-in that exceeded the plan)"); n.agent("frontend", "PASS")
    for url, want, what in ((URL.format("todo_staging"), "Blocker: unauthorized database target", "unauthorized (staging) target refused at db-migrate"),
                            (URL.format("todo_other_test"), "Blocker: database target changed since the plan was approved", "a target other than the approved one is refused"),
                            (good, "Blocker: migration scope violation, not in the approved plan: create_table audit_log", "out-of-scope migration (extra table) blocks")):
        os.environ["TEST_DATABASE_URL"] = url
        m = n.command("db-migrate"); check(m["status"] == "failed" and want in m["output"], what)
        if "scope" not in want: n.f.retry(n.run, "db-migrate")
    os.environ["TEST_DATABASE_URL"] = good
    pulled = n.columns()
    check("due_at" not in pulled and "audit_log" not in pulled, "after the refusals nothing was applied to the database")
    rep = n.f.repair(n.run, "db-migrate", {"category": "implementation-bug", "responsible_stage": "backend", "evidence": "scope", "affected_files": [], "correction": "x", "human_decision": False})
    check(rep["action"] == "pause", "the scope blocker pauses for the operator instead of auto-repairing")
    dump = json.dumps([r.f.status(r.run), n.f.status(n.run)])
    check("factory@127.0.0.1" not in dump, "the database URL never appears in run state or evidence")
    r.f.close(); n.f.close()

if __name__ == "__main__":
    missing = [t for t in ("initdb", "pg_ctl", "createdb", "dropdb") if not pg(t)] + [t for t in ("node", "npm") if not shutil.which(t)]
    if missing:
        print("UNVERIFIED: not available: " + ", ".join(missing) + " (set FACTORY_E2E_PG_BIN to the PostgreSQL bin directory)"); sys.exit(2)
    try:
        cluster_start(); main()
    except BaseException as e:
        import traceback; FAILS.append(f"harness error: {e!r}"); traceback.print_exc()
    finally:
        cluster_stop()
        out = H / "result.md"   # evidence stays in the temp work dir, outside the repository and factory state
        out.write_text("# V2.1 PostgreSQL E2E result\n\n" + "\n".join(LOG) + f"\n\n**{'FAILED: ' + '; '.join(FAILS) if FAILS else 'All checks passed'}**\n", encoding="utf-8")
        print(f"evidence: {out}; work dir: {H}")
        print("FAILED:", FAILS) if FAILS else print("ALL CHECKS PASSED")
    sys.exit(1 if FAILS else 0)

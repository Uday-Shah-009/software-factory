"""V2 Phase 4: budgets, restart persistence, runtime capabilities and model selection, permissions, guard, audit, migrations."""
import json, os, shutil, sqlite3, sys, tempfile, unittest
from datetime import datetime, timedelta
from pathlib import Path
import yaml
from factory import governance as gv
from factory.adapters import claude_code
from factory.context import build
from factory.core import Factory, ROOT
from factory.migrate import LATEST, snapshot
from tests.test_context import git, repo_with

GOV = yaml.safe_load((ROOT / "policies/governance.yaml").read_text(encoding="utf-8"))
RUNTIMES = yaml.safe_load((ROOT / "policies/runtimes.yaml").read_text(encoding="utf-8"))

class Base(unittest.TestCase):
    budgets = {}
    runtimes = None
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        root = self.root = self.base / "root"
        shutil.copytree(ROOT / ".claude/agents", root / ".claude/agents")
        (root / "workflows").mkdir(parents=True); shutil.copy(ROOT / "workflows/backend.yaml", root / "workflows")
        (root / "policies").mkdir(); shutil.copy(ROOT / "policies/default.yaml", root / "policies")
        g = json.loads(json.dumps(GOV)); g["budgets"].update(self.budgets)
        (root / "policies/governance.yaml").write_text(yaml.safe_dump(g))
        (root / "policies/runtimes.yaml").write_text(yaml.safe_dump(self.runtimes or RUNTIMES))
        self.repo = repo_with(self.base / "backend", {"app/routes.py": "x = 1\n", "app/billing/core.py": "y = 2\n", "tests/test_a.py": "assert True\n"})
        self.cfg = self.base / "repos.yaml"
        self.cfg.write_text(yaml.safe_dump({"repositories": {"backend": {"path": str(self.repo), "protected": ["app/billing/**"],
                                                                         "requires": {"env": ["FACTORY_TEST_SECRET"]},
                                                                         "checks": {"test": [sys.executable, "-c", "print('ok')"]}}}}))
        self.spec = self.base / "spec.md"
        self.spec.write_text("# Totals\n## Affected components\n- `app/routes.py`\n")
        self.f = Factory(root, self.base / "state")
    def tearDown(self):
        self.f.close(); self.temp.cleanup()
    def run_(self, **kw):
        return self.f.create("backend", self.spec, self.cfg, **kw)
    def work(self, run):
        return Path(self.f.status(run)["repos"]["backend"]["worktree"])
    def at(self, run):
        """A fixed clock `seconds` after the run was created: elapsed-time budgets become deterministic."""
        t0 = datetime.fromisoformat(self.f.status(run)["created"])
        return lambda seconds: (lambda: t0 + timedelta(seconds=seconds))
    def minutes(self, run):
        return next(b for b in self.f.budget_status(run)["budgets"] if b["budget"] == "run_minutes")
    def done(self, run, *stages, evidence="evidence"):
        for s in stages:
            kind = self.f._stage(run, s)["type"]
            if kind == "approval": self.f.approve(run, s, "ok"); continue
            self.f.claim(run, s, kind); r = self.f.finish(run, s, evidence, True, kind, self.f._stage(run, s)["attempt"])
        return r

class BudgetTests(Base):
    budgets = {"agent_invocations": {"limit": 2, "enforcement": "hard"}, "run_minutes": {"limit": 1, "enforcement": "advisory"},
               "tokens": {"limit": 1000, "enforcement": "hard"}}

    def test_hard_budget_refuses_new_execution_and_survives_restart(self):
        run = self.run_()
        self.done(run, "validate", "impact")
        with self.assertRaisesRegex(ValueError, r"Budget exhausted; no attempt used: agent_invocations 2/2"):
            self.f.claim(run, "plan", "agent")
        self.assertEqual(self.f._stage(run, "plan")["attempt"], 0)
        self.f.close(); self.f = Factory(self.root, self.base / "state")  # restart: consumption is persisted
        with self.assertRaisesRegex(ValueError, "agent_invocations 2/2"): self.f.claim(run, "plan", "agent")
        b = {x["budget"]: x for x in self.f.budget_status(run)["budgets"]}
        self.assertEqual((b["agent_invocations"]["used"], b["agent_invocations"]["exhausted"]), (2, True))
        self.assertEqual(sum(e["event"] == "budget-refused" for e in self.f.status(run)["events"]), 2)

    def test_advisory_budget_warns_and_metered_budgets_need_runtime_telemetry(self):
        run = self.run_(); at = self.at(run)
        self.f.clock = at(59.999)
        self.assertFalse(self.minutes(run)["exhausted"])   # just below the limit
        self.f.clock = at(60)
        self.assertEqual((self.minutes(run)["used"], self.minutes(run)["exhausted"]), (1, True))   # reaching the limit exhausts it
        inv = self.f.claim(run, "validate", "agent")["invocation"]
        self.assertIn("run_minutes 1/1", inv["budget_warnings"])  # advisory: claimed anyway
        with self.assertRaisesRegex(ValueError, "metric must be"): self.f.report_usage(run, "validate", "seconds", 1, "x")
        with self.assertRaisesRegex(ValueError, "non-negative"): self.f.report_usage(run, "validate", "tokens", -1, "x")
        self.f.report_usage(run, "validate", "tokens", 1500, "claude-code task-notification")
        with self.assertRaisesRegex(ValueError, "cost-telemetry; refusing unverifiable cost_usd"):
            self.f.report_usage(run, "validate", "cost_usd", 1.0, "guess")
        self.f.finish(run, "validate", "ok", True, "agent")
        b = {x["budget"]: x for x in self.f.budget_status(run)["budgets"]}
        self.assertEqual((b["tokens"]["used"], b["tokens"]["metered"]), (1500, True))
        self.assertEqual((b["cost_usd"]["metered"], b["cost_usd"]["used"]), (False, None))  # shown as unmetered, never estimated
        with self.assertRaisesRegex(ValueError, "tokens 1500"): self.f.claim(run, "impact", "agent")

class RunMinutesHardTests(Base):
    budgets = {"run_minutes": {"limit": 1, "enforcement": "hard"}}

    def test_hard_elapsed_budget_refuses_exactly_at_the_limit(self):
        run = self.run_(); at = self.at(run)
        self.f.clock = at(59.999); self.done(run, "validate")   # below the limit: runs normally
        self.f.clock = at(60)
        with self.assertRaisesRegex(ValueError, r"Budget exhausted; no attempt used: run_minutes 1/1"): self.f.claim(run, "impact", "agent")
        self.assertEqual(self.f._stage(run, "impact")["attempt"], 0)
        self.f.clock = at(30)   # the gate reads the clock each time; nothing is cached
        self.f.claim(run, "impact", "agent"); self.assertEqual(self.f._stage(run, "impact")["attempt"], 1)

class LimitTests(Base):
    budgets = {"stage_attempts": {"limit": 1, "enforcement": "hard"}, "repair_rounds": {"limit": 1, "enforcement": "hard"}}

    def test_attempt_and_repair_budgets_lower_engine_limits(self):
        run = self.run_()
        self.f.claim(run, "validate", "agent"); self.f.finish(run, "validate", "bad", False, "agent")
        self.f.retry  # retry is allowed by the engine ceiling; the claim enforces the budget
        self.f.db.execute("UPDATE stages SET status='pending' WHERE run_id=? AND id='validate'", (run,)); self.f.db.commit()
        with self.assertRaisesRegex(ValueError, "Attempt limit reached"): self.f.claim(run, "validate", "agent")
        self.assertEqual(self.f._limit(run, "repair_rounds", 2), 1)
        for bad in ({"stage_attempts": {"limit": 4}}, {"repair_rounds": {"limit": 3}}, {"tokens": {"limit": 0}}, {"made_up": {"limit": 1}}, {"tokens": {"limit": 5, "enforcement": "soft"}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError): gv.validate_governance({"budgets": bad})

class RuntimeTests(Base):
    def test_model_selection_by_role_risk_complexity_and_fallback(self):
        rt = RUNTIMES
        self.assertEqual(gv.select_model(rt, "claude-code", "qa", [], "normal")["tier"], "standard")
        self.assertEqual(gv.select_model(rt, "claude-code", "planner", [], "normal")["tier"], "deep")
        sec = gv.select_model(rt, "claude-code", "qa", ["security"], "normal")
        self.assertEqual((sec["tier"], sec["reasons"][0]), ("deep", "tier deep from risk security"))
        self.assertEqual(gv.select_model(rt, "claude-code", "qa", [], "high")["tier"], "deep")
        partial = json.loads(json.dumps(rt)); del partial["runtimes"]["claude-code"]["models"]["deep"]
        fb = gv.select_model(partial, "claude-code", "planner", [], "normal")
        self.assertTrue(fb["fallback"]); self.assertEqual(fb["model"], rt["runtimes"]["claude-code"]["models"]["standard"])
        self.assertEqual(gv.complexity({"a": 1, "b": 2}, []), "high")

    def test_invocation_records_runtime_and_refuses_provider_switch(self):
        run = self.run_()
        s = self.f.claim(run, "validate", "agent", "claude-code")
        self.assertEqual({k: s["invocation"][k] for k in ("runtime", "tier", "role")}, {"runtime": "claude-code", "tier": "standard", "role": "spec-validator"})
        self.assertNotIn("state", s["invocation"])
        self.f.finish(run, "validate", "ok", True, "agent")
        with self.assertRaisesRegex(ValueError, "refusing to switch providers"): self.f.claim(run, "impact", "agent", "codex")
        self.assertEqual(self.f._stage(run, "impact")["attempt"], 0)
        with self.assertRaisesRegex(ValueError, "Unknown runtime 'codex'"): self.run_(runtime="codex")

class UnsupportedRuntimeTests(Base):
    runtimes = {**RUNTIMES, "runtimes": {**RUNTIMES["runtimes"], "plain-cli": {"capabilities": ["subagents"], "models": {"standard": "m1"}, "default_tier": "standard"}}}
    def test_runtime_without_required_capabilities_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Runtime 'plain-cli' lacks required capabilities: backend-developer needs pre-tool-hooks, tool-restrictions"):
            self.run_(runtime="plain-cli")
        self.assertEqual(self.f.runs(), [])  # nothing created
        with self.assertRaisesRegex(ValueError, "lacks required capabilities"):
            gv.check_runtime({**self.runtimes, "requires": {"all": ["subagents", "video"]}}, "claude-code", ["qa"])

class PermissionTests(Base):
    def test_read_only_role_editing_a_worktree_fails_the_stage(self):
        run = self.run_()
        self.f.claim(run, "validate", "agent")
        (self.work(run) / "app/routes.py").write_text("x = 2\n")
        r = self.f.finish(run, "validate", "looks fine", True, "agent")
        self.assertEqual(r["status"], "failed"); self.assertIn("role spec-validator may not change this worktree (writes: none)", r["output"])
        v = [e for e in self.f.status(run)["events"] if e["event"] == "permission-violation"]
        self.assertEqual(json.loads(v[0]["detail"])["source"], "post-execution")

    def test_commits_and_repo_protected_paths_are_violations_for_implementers(self):
        run = self.run_()
        self.done(run, "validate", "impact", "plan", "approve-plan")
        w = self.work(run)
        self.f.claim(run, "implement", "agent")
        (w / "app/routes.py").write_text("x = 3\n")
        self.assertEqual(self.f.finish(run, "implement", "done", True, "agent")["status"], "completed")  # own repo: allowed
        self.f.reopen(run, "implement", "again"); self.f.claim(run, "implement", "agent")
        git(w, "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-qam", "agent commit")
        r = self.f.finish(run, "implement", "done", True, "agent", self.f._stage(run, "implement")["attempt"])
        self.assertEqual(r["status"], "failed"); self.assertIn("backend: head changed", r["output"])
        git(w, "reset", "-q", "--soft", "HEAD~1")
        self.f.retry(run, "implement"); self.f.claim(run, "implement", "agent")
        (w / "app/billing/core.py").write_text("y = 3\n")
        r = self.f.finish(run, "implement", "done", True, "agent", self.f._stage(run, "implement")["attempt"])
        self.assertEqual(r["status"], "failed"); self.assertIn("Protected paths changed: backend:app/billing/core.py", r["output"])

    def test_hook_log_is_attributed_to_the_running_stage(self):
        run = self.run_()
        self.f.claim(run, "validate", "agent")
        log = self.f.state / "audit" / "commands.jsonl"; log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"at": "2000-01-01T00:00:00+00:00", "categories": ["remote-write"], "decision": "blocked", "command": "old"}) + "\n"
                       + json.dumps({"at": "9999-01-01T00:00:00+00:00", "tool": "Bash", "categories": ["remote-write"], "decision": "blocked", "command": "git push"}) + "\n")
        self.f.finish(run, "validate", "ok", True, "agent")
        v = [json.loads(e["detail"]) for e in self.f.status(run)["events"] if e["event"] == "permission-violation"]
        self.assertEqual([(x["source"], x["command"]) for x in v], [("pre-tool-hook", "git push")])

class GuardTests(Base):
    def event(self, cmd, tool="Bash", agent="qa"):
        e = {"tool_name": tool, "tool_input": {"command": cmd} if tool in ("Bash", "PowerShell") else {"file_path": cmd}}
        return {**e, "agent_type": agent} if agent else e
    def test_broken_install_blocks_only_factory_managed_shell_commands(self):
        import subprocess
        hook = self.base / "broken/.claude/hooks/factory_guard.py"; hook.parent.mkdir(parents=True)
        shutil.copy(ROOT / ".claude/hooks/factory_guard.py", hook)          # no engine next to it: every import fails
        (self.base / "broken/.claude/agents").mkdir(); (self.base / "broken/.claude/agents/qa.md").write_text("---\nname: qa\n---\n")
        def code(event):
            return subprocess.run([sys.executable, str(hook)], input=json.dumps(event), text=True, capture_output=True,
                                  env={**os.environ, "FACTORY_STATE": str(self.base / "none")}).returncode
        self.assertEqual(code({"tool_name": "Bash", "tool_input": {"command": "git status"}}), 0)
        self.assertEqual(code({"tool_name": "Bash", "tool_input": {"command": "git status"}, "agent_type": "qa"}), 2)
        self.assertEqual(code({"tool_name": "Bash", "tool_input": {"command": "cd x/worktrees/0123456789ab/b && ls"}}), 2)
        self.assertEqual(code({"tool_name": "Edit", "tool_input": {"file_path": "x"}, "agent_type": "qa"}), 0)
    def test_guard_scope_spares_normal_development_outside_factory_execution(self):
        g, logged = gv.load_governance(self.root), []
        decide = lambda e, running=False: claude_code.guard(e, g, self.f.use_grant, logged.append, lambda: running)
        self.assertEqual(decide(self.event("git stash", agent=None)), (True, ""))                       # main session, no stage running
        self.assertFalse(decide(self.event("git stash", agent=None), running=True)[0])                 # a factory stage is running
        self.assertFalse(decide(self.event("git stash"))[0])                                            # factory role subagent
        self.assertFalse(decide(self.event("cd C:/s/.factory/worktrees/0123456789ab/backend && git stash", agent=None))[0])
        self.assertFalse(decide({**self.event("git stash", agent=None), "cwd": "C:\\s\\worktrees\\0123456789ab"})[0])
        self.assertFalse(decide(self.event("python -m factory op authorize migration --note x", agent=None))[0])  # scope: always
        self.assertFalse(decide(self.event(str(self.root / ".factory" / "factory.db"), "Write", agent=None))[0])
        self.assertEqual(decide(self.event("git stash", agent="general-purpose")), (True, ""))          # not a factory role
    def test_guard_blocks_sensitive_operations_and_uses_one_time_grants(self):
        logged = []
        g = gv.load_governance(self.root)
        decide = lambda e: claude_code.guard(e, g, self.f.use_grant, logged.append)
        self.assertEqual(decide(self.event("git status")), (True, ""))
        self.assertFalse(decide(self.event("git push --force origin main"))[0])
        self.assertIn("never through the factory: destructive-git", decide(self.event("git reset --hard HEAD"))[1])
        self.assertIn("op authorize migration", decide(self.event("alembic upgrade head"))[1])
        self.assertFalse(decide(self.event("python -m factory op authorize migration --note x", "PowerShell"))[0])
        self.assertFalse(decide(self.event(str(self.root / ".factory" / "factory.db"), "Write"))[0])
        self.assertTrue(decide(self.event(str(self.f.state / "evidence" / "x.md"), "Write"))[0])
        with self.assertRaisesRegex(ValueError, "cannot be authorized"): self.f.authorize("production", "deploy", 10)
        with self.assertRaisesRegex(ValueError, "Say what"): self.f.authorize("migration", " ", 10)
        self.f.authorize("migration", "apply 0003 to todo_test only", 10)
        self.assertEqual(decide(self.event("alembic upgrade head")), (True, ""))   # used once
        self.assertFalse(decide(self.event("alembic upgrade head"))[0])
        self.assertEqual([x["decision"] for x in logged][-3:], ["blocked", "authorized", "blocked"])
        self.assertIsNotNone(self.f.db.execute("SELECT used_at FROM grants").fetchone()[0])
        decide(self.event("git push https://bot:s3cretPassw0rd@example.invalid/r.git main"))
        self.assertNotIn("s3cretPassw0rd", logged[-1]["command"])   # hook log is redacted at write time

    def test_roles_are_checked_against_permissions_and_checks_against_sensitive_ops(self):
        self.assertEqual(claude_code.check_roles(ROOT, GOV["roles"]), [])
        (self.root / ".claude/agents/planner.md").write_text("---\nname: planner\ntools: Read, Edit, Bash\n---\nplan\n")
        problems = [p for r, p in claude_code.check_roles(self.root, GOV["roles"]) if r == "planner"]
        self.assertEqual(problems, ["grants tool classes not in its policy: edit, shell", "read-only role has edit tools"])
        from factory.doctor import check_argv
        r = check_argv("backend", "test", [sys.executable, "-c", "x", "&&", "git", "push"], None)
        self.assertEqual(r[0]["status"], "fail"); self.assertIn("remote-write", r[0]["detail"])

class AuditTests(Base):
    def test_audit_export_is_sanitized_and_complete(self):
        os.environ["FACTORY_TEST_SECRET"] = "s3cr3t-value-xyz"
        try:
            run = self.run_()
            self.f.claim(run, "validate", "agent")
            self.f.report_usage(run, "validate", "tokens", 120, "claude-code task-notification")
            self.f.finish(run, "validate", "db postgresql://app:hunter2@localhost/x and token s3cr3t-value-xyz", True, "agent")
            a = self.f.audit(run)
        finally:
            del os.environ["FACTORY_TEST_SECRET"]
        text = json.dumps(a)
        self.assertNotIn("hunter2", text); self.assertNotIn("s3cr3t-value-xyz", text); self.assertGreaterEqual(a["redactions"], 2)
        self.assertEqual(a["schema"], "factory-audit/1")
        for key in ("invocations", "approvals", "repairs", "policy_decisions", "permission_violations", "usage", "budgets", "stages"):
            self.assertIn(key, a)
        self.assertEqual(a["invocations"][0]["detail"]["runtime"], "claude-code"); self.assertNotIn("state", a["invocations"][0]["detail"])
        self.assertEqual([u["metric"] for u in a["usage"]], ["agent_invocations", "tokens", "stage_seconds"])
        self.assertNotIn("output", a["stages"][0]); self.assertEqual(len(a["stages"][0]["evidence"]["sha256"]), 64)

    def test_context_package_and_sidecars_are_redacted_by_content(self):
        run = self.run_()
        self.f.claim(run, "validate", "agent")
        secret = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----\napi_key = 'abcd1234efgh'\n" + "detail\n" * 3000
        self.f.finish(run, "validate", secret, True, "agent")
        self.f.claim(run, "impact", "agent")
        m = build(self.f, run, "impact", 6000)
        pkg = Path(m["path"]).read_text(encoding="utf-8")
        side = (self.f.state / "evidence" / run / "impact-context" / "validate.md").read_text(encoding="utf-8")
        for text in (pkg, side):
            self.assertNotIn("MIIEow", text); self.assertNotIn("abcd1234efgh", text); self.assertIn("[REDACTED:", text)
        self.assertTrue(any(s.get("redactions") for s in m["sections"]))
        self.assertTrue(gv.find_secrets("Authorization: ghp_" + "a" * 36))
        self.assertEqual(gv.find_secrets("token = request.headers['x']\ndef f(password): pass"), [])

class MigrationTests(unittest.TestCase):
    def test_legacy_database_is_backed_up_and_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d); db = sqlite3.connect(state / "factory.db")
            db.executescript("""CREATE TABLE runs (id TEXT PRIMARY KEY, workflow TEXT NOT NULL, spec TEXT NOT NULL, config TEXT NOT NULL, created TEXT NOT NULL);
                CREATE TABLE stages (run_id TEXT NOT NULL REFERENCES runs(id), id TEXT NOT NULL, position INTEGER NOT NULL, status TEXT NOT NULL, attempt INTEGER DEFAULT 0, output TEXT DEFAULT '', PRIMARY KEY(run_id,id));
                CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, stage TEXT, event TEXT NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL);
                CREATE TABLE repairs (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id), stage TEXT NOT NULL, target TEXT, round INTEGER, category TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL, classification TEXT NOT NULL, outcome TEXT NOT NULL, guard TEXT, at TEXT NOT NULL);
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO runs VALUES('r1','feature','# T','{"stages":[],"repos":{}}','2026-01-01T00:00:00+00:00');
                INSERT INTO stages(run_id,id,position,status,attempt,output) VALUES('r1','approve',0,'completed',0,'ok');
                INSERT INTO events(run_id,stage,event,detail,at) VALUES('r1','approve','human-approved','ok','2026-01-01T00:00:00+00:00');
                INSERT INTO repairs(run_id,stage,target,round,category,decision,reason,classification,outcome,guard,at) VALUES('r1','t','i',1,'test-defect','reopened','x','{}','completed',NULL,'2026');
                INSERT INTO settings VALUES('active_run','r1');""")
            db.commit(); db.close()
            f = Factory(ROOT, state); self.addCleanup(f.close)
            self.assertEqual((f.migration["from"], f.migration["to"]), (0, LATEST))
            backup = sqlite3.connect(f.migration["backup"])
            before, after = snapshot(backup), snapshot(f.db)
            backup.close()
            from factory.migrate import columns
            b2 = sqlite3.connect(f.migration["backup"]); cols = columns(b2); b2.close()
            self.assertEqual(snapshot(f.db, cols), before)  # every original column of every row unchanged
            self.assertIn("fingerprints", columns(f.db)["stages"]); self.assertIn("usage", columns(f.db))
            self.assertEqual(f.db.execute("SELECT fingerprints FROM stages").fetchone()[0], "{}")
            self.assertEqual(f.status("r1")["events"][0]["event"], "human-approved")
            f.close()
            f = Factory(ROOT, state); self.assertIsNone(f.migration); f.close()  # idempotent: no second backup
            self.assertEqual(len(list((state / "backups").iterdir())), 1)
            db = sqlite3.connect(state / "factory.db"); db.execute(f"PRAGMA user_version={LATEST + 1}"); db.commit(); db.close()
            with self.assertRaisesRegex(ValueError, "newer than this engine"): Factory(ROOT, state)

    def test_existing_rows_are_preserved_exactly(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d); f = Factory(ROOT, state)
            f.db.execute("INSERT INTO runs VALUES('r','w','s','{}','t')"); f.db.execute("PRAGMA user_version=1"); f.db.commit(); f.close()
            f = Factory(ROOT, state)
            self.assertEqual(f.migration["from"], 1)
            b = sqlite3.connect(f.migration["backup"])
            try: self.assertEqual(snapshot(b)["runs"], snapshot(f.db)["runs"])
            finally: b.close(); f.close()

if __name__ == "__main__":
    unittest.main()

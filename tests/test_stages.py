"""Stage execution: one stage at a time, atomic claims and budget reservation, interruption recovery, stale and
duplicate results, write scope. (Parallel execution was removed in V2.2.)"""
import json, shutil, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock
import yaml
from factory import core
from factory.core import Factory, ROOT
from tests.test_context import git, repo_with

GOV = yaml.safe_load((ROOT / "policies/governance.yaml").read_text(encoding="utf-8"))
RUNTIMES = yaml.safe_load((ROOT / "policies/runtimes.yaml").read_text(encoding="utf-8"))
A = lambda id, agent, deps, repo=None: {"id": id, "type": "agent", "agent": agent, "dependsOn": deps, **({"repo": repo} if repo else {})}
C = lambda id, repo, deps, check="test": {"id": id, "type": "command", "repo": repo, "check": check, "dependsOn": deps}
WORKFLOW = {"name": "par", "failurePolicy": {"autoRepair": True, "maxRepairRounds": 2}, "stages": [
    A("plan", "planner", []),
    A("be-a", "backend-developer", ["plan"], "backend"), A("be-b", "backend-developer", ["plan"], "backend"),
    A("fe", "frontend-developer", ["plan"], "frontend"),
    C("be-tests", "backend", ["be-a"]), C("be-lint", "backend", ["be-a"]), C("fe-tests", "frontend", ["fe"]),
    A("review-a", "reviewer", ["be-tests", "be-lint", "fe-tests", "be-b"]), A("review-b", "reviewer", ["be-tests", "be-lint", "fe-tests", "be-b"]),
    {"id": "final", "type": "approval", "dependsOn": ["review-a", "review-b"]}]}

class Base(unittest.TestCase):
    budgets = {}
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        root = self.root = self.base / "root"
        shutil.copytree(ROOT / ".claude/agents", root / ".claude/agents")
        (root / "workflows").mkdir(parents=True); (root / "workflows/par.yaml").write_text(yaml.safe_dump(WORKFLOW))
        (root / "policies").mkdir(); shutil.copy(ROOT / "policies/default.yaml", root / "policies")
        g = json.loads(json.dumps(GOV)); g["budgets"].update(self.budgets)
        (root / "policies/governance.yaml").write_text(yaml.safe_dump(g))
        (root / "policies/runtimes.yaml").write_text(yaml.safe_dump(RUNTIMES))
        repos = {}
        for name in ("backend", "frontend"):
            path = repo_with(self.base / name, {"app/main.py": "x = 1\n", "tests/test_a.py": "assert True\n"})
            repos[name] = {"path": str(path), "checks": {"test": [sys.executable, "-c", "print('ok')"]}}
        self.cfg = self.base / "repos.yaml"; self.cfg.write_text(yaml.safe_dump({"repositories": repos}))
        self.spec = self.base / "spec.md"; self.spec.write_text("# Parallel\n## Affected components\n- `app/main.py`\n")
        self.f = Factory(root, self.base / "state")
        self.run = self.f.create("par", self.spec, self.cfg)
    def tearDown(self):
        self.f.close(); self.temp.cleanup()
    def other(self):
        return Factory(self.root, self.base / "state")   # a second process's connection
    def kind(self, key):
        return self.f._stage(self.run, key)["type"]
    def claim(self, key, f=None):
        return (f or self.f).claim(self.run, key, self.kind(key))
    def finish(self, key, ok=True, attempt=None, f=None):
        s = self.f._stage(self.run, key)
        return (f or self.f).finish(self.run, key, "evidence", ok, s["type"], attempt or s["attempt"])
    def done(self, *keys):
        for k in keys: self.claim(k); self.finish(k)
    def work(self, repo):
        return Path(self.f.status(self.run)["repos"][repo]["worktree"])

class SerialTests(Base):
    def test_one_stage_at_a_time(self):
        self.done("plan"); self.claim("be-a")
        with self.assertRaisesRegex(ValueError, "be-a is still running; stages run one at a time"): self.claim("fe")
        self.assertEqual(self.f._stage(self.run, "fe")["attempt"], 0)   # the refused claim used no attempt
        self.finish("be-a"); self.claim("fe")

    def test_dependencies_are_enforced(self):
        with self.assertRaisesRegex(ValueError, "not ready"): self.claim("be-a")
        self.done("plan")
        with self.assertRaisesRegex(ValueError, "not ready"): self.claim("be-tests")
        self.done("be-a"); self.claim("be-tests")

    def test_claims_are_atomic_across_connections(self):
        self.done("plan")
        results, gate = [], threading.Barrier(4)
        def go(key):
            f = self.other(); gate.wait()               # each thread is its own connection, all claim at once
            try: results.append(("ok", key, f.claim(self.run, key, "agent")["attempt"]))
            except ValueError as e: results.append(("refused", key, str(e)))
            finally: f.close()
        threads = [threading.Thread(target=go, args=(k,)) for k in ("be-a", "be-a", "fe", "be-b")]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(len(results), 4, results)
        self.assertEqual(len([r for r in results if r[0] == "ok"]), 1, results)
        self.assertEqual(sum(1 for e in self.f.status(self.run)["events"] if e["event"] == "started" and e["stage"] != "plan"), 1)

class BudgetTests(Base):
    budgets = {"agent_invocations": {"limit": 2, "enforcement": "hard"}}
    def test_budget_refuses_without_using_an_attempt(self):
        self.done("plan", "be-a")                                     # 2 of 2 used
        with self.assertRaisesRegex(ValueError, "Budget exhausted; no attempt used: agent_invocations 2/2"): self.claim("fe")
        self.assertEqual((self.f._used(self.run, "agent_invocations"), self.f._stage(self.run, "fe")["attempt"]), (2, 0))

class RecoveryTests(Base):
    def test_failed_stage_releases_its_locks(self):
        self.done("plan"); self.claim("fe")
        self.assertEqual(self.finish("fe", ok=False)["status"], "failed")
        self.assertEqual(self.f.db.execute("SELECT COUNT(*) FROM locks WHERE stage='fe'").fetchone()[0], 0)
        self.assertEqual(self.claim("be-a")["status"], "running")

    def test_interrupted_stages_are_never_marked_completed(self):
        self.done("plan", "be-a"); self.claim("be-tests")
        with mock.patch.object(core, "process_alive", return_value=False):
            r = self.f.recover(self.run)
        self.assertEqual(([x["stage"] for x in r["interrupted"]], r["needs_operator"]), (["be-tests"], []))   # command owner process is gone
        st = self.f._stage(self.run, "be-tests")
        self.assertEqual(st["status"], "failed"); self.assertIn("Interrupted", st["output"])
        with self.assertRaisesRegex(ValueError, "not running"): self.finish("be-tests", attempt=1)   # a late result is rejected
        self.claim("fe")
        with mock.patch.object(core, "process_alive", return_value=False):
            self.assertEqual([x["stage"] for x in self.f.recover(self.run)["needs_operator"]], ["fe"])   # agents: only the operator can confirm
        self.f.abandon(self.run, "fe", "agent process confirmed stopped")
        self.assertEqual(self.f.db.execute("SELECT COUNT(*) FROM locks").fetchone()[0], 0)

class WriteScopeTests(Base):
    def test_a_writer_changing_another_repository_fails(self):
        self.done("plan"); self.claim("be-a")
        (self.work("frontend") / "app/main.py").write_text("y = 3\n")
        s = self.finish("be-a")
        self.assertEqual(s["status"], "failed"); self.assertIn("Changed outside the stage's assigned worktree during the stage: worktree of frontend", s["output"])

    def test_a_reader_whose_repository_changed_fails(self):
        self.done("plan", "be-a", "be-b", "fe", "be-tests", "be-lint", "fe-tests"); self.claim("review-a")
        (self.work("backend") / "app/main.py").write_text("x = 2\n")   # someone edits while it reviews
        r = self.finish("review-a")
        self.assertEqual(r["status"], "failed"); self.assertIn("worktree of backend", r["output"])

class StaleTests(Base):
    def test_duplicate_and_superseded_results_are_rejected(self):
        self.claim("plan"); self.f.finish(self.run, "plan", "e", False, "agent", 1); self.f.retry(self.run, "plan"); self.claim("plan")
        with self.assertRaisesRegex(ValueError, "Stale result: attempt 1"): self.f.finish(self.run, "plan", "late", True, "agent", 1)
        self.f.finish(self.run, "plan", "e", True, "agent")             # the attempt is optional
        with self.assertRaisesRegex(ValueError, "not running"): self.finish("plan", attempt=2)

if __name__ == "__main__":
    unittest.main()

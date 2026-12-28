"""V2 Phase 5 Part A: scheduler, concurrency limits, resource locks, atomic claims and budget reservation, interruption
recovery, repairs while other stages run, stale and duplicate results, runtime capability fallback."""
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
    budgets, max_stages, capabilities = {}, 2, None
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        root = self.root = self.base / "root"
        shutil.copytree(ROOT / ".claude/agents", root / ".claude/agents")
        (root / "workflows").mkdir(parents=True); (root / "workflows/par.yaml").write_text(yaml.safe_dump(WORKFLOW))
        (root / "policies").mkdir(); shutil.copy(ROOT / "policies/default.yaml", root / "policies")
        g = json.loads(json.dumps(GOV)); g["budgets"].update(self.budgets); g["concurrency"] = {"max_stages": self.max_stages}
        (root / "policies/governance.yaml").write_text(yaml.safe_dump(g))
        rt = json.loads(json.dumps(RUNTIMES))
        if self.capabilities is not None: rt["runtimes"]["claude-code"]["capabilities"] = self.capabilities
        (root / "policies/runtimes.yaml").write_text(yaml.safe_dump(rt))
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

class SchedulerTests(Base):
    def test_scheduler_offers_independent_stages_up_to_the_limit_and_respects_locks(self):
        self.done("plan")
        sch = self.f.schedule(self.run)
        self.assertEqual(sch["limit"], 2)
        self.assertEqual(sch["claimable"], ["be-a", "fe"])            # be-b waits: be-a will hold the backend write lock
        self.assertIn("repo:backend", next(w for w in sch["waiting"] if w["stage"] == "be-b")["reason"])
        self.claim("be-a"); self.claim("fe")
        self.assertEqual(self.f.schedule(self.run)["claimable"], [])
        with self.assertRaisesRegex(ValueError, "Concurrency limit reached"): self.claim("be-b")

    def test_conflicting_repository_writes_are_refused(self):
        self.done("plan"); self.claim("be-a")
        with self.assertRaisesRegex(ValueError, r"Resource busy: repo:backend \(write\) held by be-a"): self.claim("be-b")
        self.finish("be-a")
        self.claim("be-b")                                            # released on finish
        with self.assertRaisesRegex(ValueError, "Resource busy: repo:backend"): self.claim("be-tests")   # read waits for the writer

    def test_dependencies_are_enforced(self):
        with self.assertRaisesRegex(ValueError, "not ready"): self.claim("be-a")
        self.done("plan")
        with self.assertRaisesRegex(ValueError, "not ready"): self.claim("be-tests")
        self.done("be-a")
        self.claim("be-tests"); self.claim("fe")       # be-tests reads backend while fe writes frontend
        self.assertEqual(sorted(s["id"] for s in self.f.status(self.run)["stages"] if s["status"] == "running"), ["be-tests", "fe"])

    def test_claims_are_atomic_across_connections(self):
        self.done("plan")
        results, gate = [], threading.Barrier(4)
        def go():
            f = self.other(); gate.wait()               # each thread is its own connection, all claim at once
            try: results.append(("ok", f.claim(self.run, "be-a", "agent")["attempt"]))
            except ValueError as e: results.append(("refused", str(e)))
            finally: f.close()
        threads = [threading.Thread(target=go) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(len(results), 4, results)
        self.assertEqual([r for r in results if r[0] == "ok"], [("ok", 1)])
        self.assertEqual(self.f._stage(self.run, "be-a")["attempt"], 1)
        self.assertEqual(sum(1 for e in self.f.status(self.run)["events"] if e["event"] == "started" and e["stage"] == "be-a"), 1)

    def test_parallel_readers_need_a_stable_revision(self):
        self.done("plan", "be-a", "be-b", "fe", "be-tests", "be-lint", "fe-tests")
        self.assertEqual(self.f.schedule(self.run)["claimable"], ["review-a", "review-b"])
        self.claim("review-a"); self.claim("review-b")                 # shared read locks
        (self.work("backend") / "app/main.py").write_text("x = 2\n")   # someone edits while they review
        r = self.finish("review-a")
        self.assertEqual(r["status"], "failed"); self.assertIn("Revision changed during the stage: backend", r["output"])

class BudgetTests(Base):
    budgets = {"agent_invocations": {"limit": 2, "enforcement": "hard"}}
    def test_budget_is_reserved_atomically_by_concurrent_claims(self):
        self.done("plan")                                             # 1 of 2 used
        results, gate = [], threading.Barrier(2)
        def go(key):
            f = self.other(); gate.wait()
            try: f.claim(self.run, key, "agent"); results.append(key)
            except ValueError as e: results.append("refused: " + str(e))
            finally: f.close()
        threads = [threading.Thread(target=go, args=(k,)) for k in ("be-a", "fe")]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(sum(not r.startswith("refused") for r in results), 1, results)
        self.assertTrue(any("Budget exhausted; no attempt used: agent_invocations 2/2" in r for r in results), results)
        self.assertEqual(self.f._used(self.run, "agent_invocations"), 2)

class RecoveryTests(Base):
    def test_failed_stage_releases_its_locks_and_others_continue(self):
        self.done("plan"); self.claim("be-a"); self.claim("fe")
        self.assertEqual(self.finish("fe", ok=False)["status"], "failed")
        self.assertEqual(self.f.db.execute("SELECT COUNT(*) FROM locks WHERE stage='fe'").fetchone()[0], 0)
        self.assertEqual(self.finish("be-a")["status"], "completed")

    def test_interrupted_stages_are_never_marked_completed(self):
        self.done("plan", "be-a"); self.claim("be-tests"); self.claim("fe")
        with mock.patch.object(core, "process_alive", return_value=False):
            r = self.f.recover(self.run)
        self.assertEqual([x["stage"] for x in r["interrupted"]], ["be-tests"])   # command owner process is gone
        self.assertEqual([x["stage"] for x in r["needs_operator"]], ["fe"])      # agents: only the operator can confirm
        st = {s["id"]: s for s in self.f.status(self.run)["stages"]}
        self.assertEqual((st["be-tests"]["status"], st["fe"]["status"]), ("failed", "running"))
        self.assertIn("Interrupted", st["be-tests"]["output"])
        with self.assertRaisesRegex(ValueError, "not running"): self.finish("be-tests", attempt=1)   # a late result is rejected
        self.f.abandon(self.run, "fe", "agent process confirmed stopped")
        self.assertEqual(self.f.db.execute("SELECT COUNT(*) FROM locks").fetchone()[0], 0)
        with mock.patch.object(core, "process_alive", return_value=True):
            self.assertEqual(self.f.recover(self.run)["interrupted"], [])

class RepairTests(Base):
    def test_repair_while_other_stages_run_supersedes_only_affected_ones(self):
        self.done("plan", "be-a", "be-b")
        self.claim("be-tests"); self.claim("be-lint")
        self.finish("be-tests", ok=False)
        self.claim("fe")                                              # independent: keeps running
        lint = self.f._stage(self.run, "be-lint")["attempt"]
        r = self.f.repair(self.run, "be-tests", {"category": "implementation-bug", "responsible_stage": "be-a", "evidence": "assert failed",
                                                 "affected_files": ["backend:app/main.py"], "correction": "fix it", "human_decision": False})
        self.assertEqual(r["action"], "reopened"); self.assertEqual(r["superseded"], ["be-lint"])
        st = {s["id"]: s["status"] for s in self.f.status(self.run)["stages"]}
        self.assertEqual((st["be-a"], st["be-lint"], st["fe"]), ("ready", "pending", "running"))
        with self.assertRaisesRegex(ValueError, "not running"): self.finish("be-lint", attempt=lint)   # superseded attempt
        self.assertEqual(self.finish("fe")["status"], "completed")
        self.claim("be-a"); self.finish("be-a"); self.claim("be-lint")
        with self.assertRaisesRegex(ValueError, f"Stale result: attempt {lint} was superseded"): self.f.finish(self.run, "be-lint", "old", True, "command", lint)
        self.assertTrue(any(e["event"] == "stale-result" for e in self.f.status(self.run)["events"]))

class WriteScopeTests(Base):
    def test_concurrent_writers_in_different_repositories_are_not_blamed_for_each_other(self):
        self.done("plan"); self.claim("be-a"); self.claim("fe")
        (self.work("backend") / "app/main.py").write_text("x = 2\n"); (self.work("frontend") / "app/main.py").write_text("y = 2\n")
        self.assertEqual(self.finish("fe")["status"], "completed")
        self.assertEqual(self.finish("be-a")["status"], "completed")   # frontend changed by fe while be-a ran, after fe finished

    def test_a_writer_changing_another_repository_without_a_concurrent_owner_fails(self):
        self.done("plan"); self.claim("be-a")
        (self.work("frontend") / "app/main.py").write_text("y = 3\n")
        s = self.finish("be-a")
        self.assertEqual(s["status"], "failed"); self.assertIn("frontend: role backend-developer may not change", s["output"])

class StaleTests(Base):
    def test_duplicate_and_attemptless_results_are_rejected(self):
        self.claim("plan"); self.f.finish(self.run, "plan", "e", False, "agent", 1); self.f.retry(self.run, "plan"); self.claim("plan")
        with self.assertRaisesRegex(ValueError, "attempt is required"): self.f.finish(self.run, "plan", "e", True, "agent")
        with self.assertRaisesRegex(ValueError, "Stale result: attempt 1"): self.f.finish(self.run, "plan", "late", True, "agent", 1)
        self.finish("plan")
        with self.assertRaisesRegex(ValueError, "not running"): self.finish("plan", attempt=2)

class SerialRuntimeTests(Base):
    capabilities = ["subagents", "tool-restrictions", "pre-tool-hooks", "token-telemetry"]   # no parallel-stages
    def test_runtime_without_concurrency_support_runs_serially(self):
        self.done("plan")
        sch = self.f.schedule(self.run)
        self.assertEqual((sch["limit"], sch["claimable"]), (1, ["be-a"]))
        self.assertIn("does not advertise parallel-stages", sch["reason"])
        self.claim("be-a")
        with self.assertRaisesRegex(ValueError, r"Concurrency limit reached \(1 running, limit 1"): self.claim("fe")
        self.f.finish(self.run, "be-a", "e", True, "agent")             # serial runs keep the V1 interface (no attempt needed)

if __name__ == "__main__":
    unittest.main()

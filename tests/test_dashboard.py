"""V2 Phase 6: dashboard API (reads, security, operator actions), task submission, runtime status, workflow graph data,
concurrent updates, analytics correctness, redaction, write attribution and compatibility with older runs."""
import json, os, shutil, socket, sys, tempfile, threading, time, unittest, urllib.request, urllib.error
from pathlib import Path
import yaml, uvicorn
from factory.core import Factory, ROOT
from factory.api import create_app
from factory import views, analytics
from factory.adapters.claude_code import guard
from tests.test_context import repo_with, git

GOV = yaml.safe_load((ROOT / "policies/governance.yaml").read_text(encoding="utf-8"))
SECRET = "s3cr3t-Value-0987654321"
A = lambda id, agent, deps, repo=None: {"id": id, "type": "agent", "agent": agent, "dependsOn": deps, **({"repo": repo} if repo else {})}
WORKFLOW = {"name": "dash", "stages": [A("plan", "planner", []), A("be", "backend-developer", ["plan"], "backend"), A("fe", "frontend-developer", ["plan"], "frontend"),
                                       {"id": "final", "type": "approval", "dependsOn": ["be", "fe"]}]}

def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

class Base(unittest.TestCase):
    governed = True
    @classmethod
    def setUpClass(cls):
        os.environ["FACTORY_TEST_SECRET"] = SECRET
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); base = self.base = Path(self.temp.name)
        root = self.root = base / "root"
        shutil.copytree(ROOT / ".claude/agents", root / ".claude/agents")
        (root / "workflows").mkdir(parents=True); (root / "workflows/dash.yaml").write_text(yaml.safe_dump(WORKFLOW))
        (root / "policies").mkdir(); shutil.copy(ROOT / "policies/default.yaml", root / "policies")
        if self.governed:
            g = json.loads(json.dumps(GOV)); g["concurrency"] = {"max_stages": 2}
            (root / "policies/governance.yaml").write_text(yaml.safe_dump(g)); shutil.copy(ROOT / "policies/runtimes.yaml", root / "policies")
        (root / "knowledge").mkdir(); (root / "knowledge/notes.md").write_text("# Notes\nConventions.\n")
        repos = {}
        for name in ("backend", "frontend"):
            repos[name] = {"path": str(repo_with(base / name, {"app/main.py": "x = 1\n"})), "checks": {"test": [sys.executable, "-c", "print('ok')"]},
                           "requires": {"env": ["FACTORY_TEST_SECRET"]}}
        (root / "repositories.local.yaml").write_text(yaml.safe_dump({"repositories": repos}))
        self.spec = base / "spec.md"; self.spec.write_text("# Dashboard task\n## Acceptance criteria\n- totals add up\n- zero shows $0.00\n")
        self.state = base / "state"
        self.f = Factory(root, self.state)
        self.run = self.f.create("dash", self.spec, runtime="claude-code" if self.governed else None)
        dist = base / "dist"; dist.mkdir(); (dist / "index.html").write_text("<!doctype html><title>Factory</title>")
        self.port = free_port()
        self.app = create_app(root, self.state, dist=dist, token="test-token")
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True); self.thread.start()
        for _ in range(100):
            if self.server.started: break
            time.sleep(0.05)
    def tearDown(self):
        self.server.should_exit = True; self.thread.join(5); self.f.close(); self.temp.cleanup()
    def call(self, path, data=None, token="test-token", origin=None, ctype="application/json", host=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {"Host": host} if host else {}
        if data is not None:
            headers.update({"Content-Type": ctype, "Origin": origin or f"http://127.0.0.1:{self.port}"})
            if token: headers["X-Factory-Token"] = token
        req = urllib.request.Request(url, data=None if data is None else json.dumps(data).encode(), headers=headers, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as r: return r.status, json.loads(r.read() or b"null") if "json" in r.headers.get("content-type", "") else r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")
    def kind(self, key): return self.f._stage(self.run, key)["type"]
    def claim(self, key): return self.f.claim(self.run, key, self.kind(key), runtime="claude-code" if self.governed else None)
    def finish(self, key, ok=True, output="evidence"):
        return self.f.finish(self.run, key, output, ok, self.kind(key), self.f._stage(self.run, key)["attempt"])
    def done(self, *keys):
        for k in keys: self.claim(k); self.finish(k)
    def events(self, name): return [e for e in self.f.status(self.run)["events"] if e["event"] == name]

class ReadTests(Base):
    def test_reads_redact_secrets_and_withhold_approval_tokens(self):
        self.claim("plan"); self.finish("plan", output=f"used {SECRET} to connect")
        self.done("be", "fe")
        token = self.f.checkpoint(self.run)["token"]
        for path in ("/api/overview", "/api/tasks", f"/api/tasks/{self.run}", f"/api/tasks/{self.run}/stages/plan", f"/api/tasks/{self.run}/graph",
                     f"/api/tasks/{self.run}/quality", f"/api/tasks/{self.run}/github", "/api/agents", "/api/settings", "/api/knowledge", "/api/runtimes", "/api/analytics"):
            code, body = self.call(path); text = json.dumps(body)
            self.assertEqual(code, 200, path)
            self.assertNotIn(SECRET, text, path); self.assertNotIn(token, text, path)
        code, body = self.call(f"/api/tasks/{self.run}/stages/plan")
        self.assertIn("[REDACTED:environment-value]", body["output"])
        code, body = self.call(f"/api/tasks/{self.run}")
        self.assertEqual(body["checkpoint"]["stage"], "final"); self.assertNotIn("token", body["checkpoint"])
        self.assertEqual(body["title"], "Dashboard task"); self.assertEqual(body["approvals"], ["final"])

    def test_runtime_connection_status_is_what_the_engine_observes(self):
        code, body = self.call("/api/runtimes")
        rt = next(r for r in body["runtimes"] if r["name"] == "claude-code")
        self.assertFalse(body["can_launch_agents"])
        self.assertEqual(rt["connection"], "no live connection"); self.assertIn("parallel-stages", rt["capabilities"])
        self.assertTrue(rt["adapter"]); self.assertEqual(rt["models"]["deep"], "opus")
        self.claim("plan")
        rt = next(r for r in self.call("/api/runtimes")[1]["runtimes"] if r["name"] == "claude-code")
        self.assertEqual(rt["connection"], "executing"); self.assertEqual(rt["running"], [{"run": self.run, "stage": "plan"}])
        self.assertIsNotNone(rt["last_invocation"])

    def test_workflow_graph_shows_layers_parallelism_repairs_and_invalidation(self):
        self.done("plan"); self.claim("be"); self.claim("fe"); self.finish("be"); self.finish("fe")
        g = self.call(f"/api/tasks/{self.run}/graph")[1]
        nodes = {n["id"]: n for n in g["nodes"]}
        self.assertEqual([nodes[k]["layer"] for k in ("plan", "be", "fe", "final")], [0, 1, 1, 2])
        self.assertEqual(nodes["be"]["parallel_with"], ["fe"]); self.assertEqual(nodes["plan"]["parallel_with"], [])
        self.assertIn({"from": "be", "to": "final"}, g["edges"]); self.assertEqual(nodes["final"]["status"], "ready")
        self.assertIsNotNone(nodes["be"]["duration"])
        self.f.reopen(self.run, "be", "rework")
        nodes = {n["id"]: n for n in self.call(f"/api/tasks/{self.run}/graph")[1]["nodes"]}
        self.assertEqual(nodes["be"]["status"], "ready")
        s = self.call(f"/api/tasks/{self.run}/stages/be")[1]
        self.assertEqual(len(s["attempts"]), 1); self.assertEqual(s["policy"]["role"]["writes"], "own-repo")
        engine = json.loads(next(e["detail"] for e in self.events("invocation") if e["stage"] == "be"))
        self.assertEqual(s["invocations"][0]["model"], engine["model"]); self.assertNotIn("state", s["invocations"][0])

    def test_quality_panel_distinguishes_states(self):
        q = self.call(f"/api/tasks/{self.run}/quality")[1]
        browser = {i["label"]: i["status"] for i in q["groups"]["browser"]}
        self.assertEqual(browser, {"Playwright": "not configured", "TestSprite": "not configured"})
        self.assertEqual(q["acceptance"]["criteria"], ["totals add up", "zero shows $0.00"])
        self.assertEqual(q["acceptance"]["status"], "not configured")                  # no review stage in this workflow
        self.assertEqual([i["status"] for i in q["groups"]["reviews"]], ["not configured"])

    def test_dependency_graph_lists_internal_imports(self):
        repo = Path(yaml.safe_load((self.root / "repositories.local.yaml").read_text())["repositories"]["backend"]["path"])
        (repo / "app/util.py").write_text("def one():\n    return 1\n"); (repo / "app/main.py").write_text("from app.util import one\nx = one()\n")
        git(repo, "add", "-A"); git(repo, "commit", "-m", "import")
        code, g = self.call("/api/knowledge/graph/backend")
        self.assertEqual(code, 200)
        self.assertIn(["app/main.py", "app/util.py"], g["edges"]); self.assertIn("app/util.py", g["files"])
        self.assertEqual(self.call("/api/knowledge/graph/nope")[0], 404)

    def test_static_dashboard_and_session(self):
        code, page = self.call("/")
        self.assertEqual(code, 200); self.assertIn("Factory", page)
        self.assertEqual(self.call("/api/session")[1]["token"], "test-token")
        self.assertEqual(self.call("/api/nope")[0], 404)

class SecurityTests(Base):
    def test_state_changes_need_token_same_origin_and_json(self):
        p = f"/api/tasks/{self.run}/pause"
        self.assertEqual(self.call(p, {}, token=None)[0], 403)
        self.assertEqual(self.call(p, {}, token="wrong")[0], 403)
        self.assertEqual(self.call(p, {}, origin="http://evil.example")[0], 403)
        self.assertEqual(self.call(p, {}, ctype="text/plain")[0], 415)
        self.assertEqual(self.call("/api/tasks", host="evil.example")[0], 403)          # DNS rebinding
        self.assertEqual(self.events("paused"), [])
        code, body = self.call(p, {"note": "lunch"})
        self.assertEqual(code, 200); self.assertEqual(body["status"], "paused")
        act = json.loads(self.events("operator-action")[-1]["detail"])
        self.assertEqual((act["source"], act["action"], act["outcome"]), ("dashboard", "pause", "done"))
        log = [json.loads(l) for l in (self.state / "audit/operator.jsonl").read_text().splitlines()]
        self.assertEqual(log[-1]["action"], "pause")
        rejected = [(e["reason"], e["path"]) for e in log if e["action"] == "rejected-request"]
        self.assertEqual([r for r, _ in rejected], ["missing or wrong session token"] * 2 + ["cross-origin request refused", "JSON body required"])
        self.assertTrue(all(p == f"/api/tasks/{self.run}/pause" for _, p in rejected))
        self.assertNotIn("test-token", (self.state / "audit/operator.jsonl").read_text())

    def test_checkpoint_decisions_are_bound_to_the_reviewed_presentation(self):
        self.done("plan", "be", "fe")
        base = f"/api/tasks/{self.run}/checkpoint"
        self.assertEqual(self.call(base + "/decide", {"verdict": "approve", "note": "ok", "stage": "final", "presented_at": "x"})[0], 409)   # never presented
        code, shown = self.call(base + "/present", {})
        self.assertEqual(code, 200); self.assertNotIn("token", shown)
        self.assertEqual(self.call(base + "/decide", {"verdict": "approve", "note": "", "stage": "final", "presented_at": shown["presented_at"]})[0], 400)
        self.assertEqual(self.call(base + "/decide", {"verdict": "approve", "note": "ok", "stage": "final", "presented_at": "2000-01-01"})[0], 409)
        (Path(self.f.status(self.run)["repos"]["backend"]["worktree"]) / "app/main.py").write_text("x = 9\n")   # evidence changes after presentation
        self.assertIn("Stale", self.call(base + "/decide", {"verdict": "approve", "note": "ok", "stage": "final", "presented_at": shown["presented_at"]})[1]["detail"])
        code, shown = self.call(base + "/present", {})
        code, body = self.call(base + "/decide", {"verdict": "approve", "note": "reviewed diff", "stage": "final", "presented_at": shown["presented_at"]})
        self.assertEqual(code, 200); self.assertEqual(body["status"], "completed")
        self.assertEqual(self.events("human-approved")[-1]["detail"], "[dashboard] reviewed diff")
        refused = [json.loads(e["detail"]) for e in self.events("operator-action") if json.loads(e["detail"])["outcome"] == "refused"]
        self.assertGreaterEqual(len(refused), 2)

    def test_retry_cancel_and_resume_go_through_the_engine(self):
        self.claim("plan")
        self.assertIn("running", self.call(f"/api/tasks/{self.run}/cancel", {"note": "stop"})[1]["detail"])
        self.finish("plan", ok=False)
        self.assertEqual(self.call(f"/api/tasks/{self.run}/stages/plan/retry", {})[0], 200)
        self.assertEqual(self.f._stage(self.run, "plan")["status"], "ready")
        self.assertEqual(self.call(f"/api/tasks/{self.run}/cancel", {})[0], 400)          # reason required
        code, body = self.call(f"/api/tasks/{self.run}/cancel", {"note": "superseded by another task"})
        self.assertEqual((code, body["status"]), (200, "cancelled"))
        with self.assertRaisesRegex(ValueError, "cancelled"): self.claim("plan")
        self.assertEqual(self.call(f"/api/tasks/{self.run}/resume", {})[0], 409)

    def test_memory_review_keeps_show_then_approve_with_exact_content(self):
        from factory.memory import Memory
        m = Memory(self.root, self.state).propose("Use cents", "Amounts are integer cents.", ["all"], "operator")
        p = f"/api/memory/{m['id']}"
        self.assertEqual(self.call(p + "/approve", {"note": "ok"})[0], 409)              # not shown yet
        code, shown = self.call(p + "/show", {})
        self.assertEqual(code, 200); self.assertNotIn("token", shown); self.assertIn("integer cents", shown["body"])
        self.assertEqual(self.call(p + "/approve", {"note": ""})[0], 400)
        self.assertEqual(self.call(p + "/approve", {"note": "agreed"})[1]["status"], "approved")
        k = self.call("/api/knowledge")[1]
        self.assertEqual([x["id"] for x in k["memory"]["approved"]], [m["id"]]); self.assertEqual(k["files"][0]["name"], "notes.md")
        self.assertEqual(self.call("/api/knowledge/files/..%2Fspec.md")[0], 404)

class SubmissionTests(Base):
    def test_requests_are_queued_for_a_runtime_and_taken_once(self):
        code, r = self.call("/api/requests", {"text": "Add dark mode", "intent": "new-feature"})
        self.assertEqual((code, r["status"], r["intent"]), (200, "queued", "new-feature"))
        self.assertEqual(self.call("/api/requests", {"text": "  "})[0], 409)
        self.assertEqual(self.call("/api/requests", {"text": "x", "intent": "deploy"})[0], 409)
        self.assertEqual(self.call("/api/requests")[1][0]["text"], "Add dark mode")
        self.f.take_request(r["id"], "claude-code")
        with self.assertRaisesRegex(ValueError, "in-intake"): self.f.take_request(r["id"], "claude-code")
        done = self.f.close_request(r["id"], "started", "intake done", task_id="FEAT-001", run=self.run)
        self.assertEqual((done["status"], done["task_id"]), ("started", "FEAT-001"))

class ConcurrencyTests(Base):
    def test_concurrent_state_updates_apply_once(self):
        results = []
        barrier = threading.Barrier(6)
        def go():
            barrier.wait(); results.append(self.call(f"/api/tasks/{self.run}/pause", {"note": "race"})[0])
        threads = [threading.Thread(target=go) for _ in range(6)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(sorted(results), [200, 409, 409, 409, 409, 409])
        self.assertEqual(len(self.events("paused")), 1)

def dir_link(link, target, test):
    """A directory symlink, or on Windows without the symlink privilege a junction (resolved the same way)."""
    try: link.symlink_to(target, target_is_directory=True); return
    except (OSError, NotImplementedError) as e: err = e
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link)); return
    test.skipTest(f"cannot create directory links here: {err}")

class AttributionTests(Base):
    def cross_write(self, spell):
        """backend-developer edits the frontend worktree (held by a concurrent stage) through the path `spell(fe)` gives.
        The entry is routed like the hook does it: to <state>/audit/writes.jsonl of the state the guard names."""
        self.done("plan"); self.claim("be"); self.claim("fe")
        fe = Path(self.f.status(self.run)["repos"]["frontend"]["worktree"])
        (fe / "app/main.py").write_text("y = 2\n")
        log = []
        allow, _ = guard({"tool_name": "Edit", "tool_input": {"file_path": str(spell(fe))}, "agent_type": "backend-developer"}, GOV, lambda *a: False, log.append)
        self.assertTrue(allow); self.assertEqual(len(log), 1); self.assertEqual(log[0]["kind"], "write")
        state = Path(log[0].pop("state"))
        self.assertTrue(os.path.samefile(state, self.state))
        self.assertEqual(state, self.state.resolve())          # canonical; Path equality folds case only on Windows
        self.assertEqual(log[0]["path"], str((fe / "app/main.py").resolve()))
        (state / "audit").mkdir(exist_ok=True); (state / "audit/writes.jsonl").write_text(json.dumps(log[0]) + "\n")
        self.assertEqual(self.finish("fe")["status"], "completed")
        s = self.finish("be")
        self.assertEqual(s["status"], "failed"); self.assertIn("host write log", s["output"])

    def test_host_write_log_attributes_a_cross_repository_edit_between_concurrent_writers(self):
        self.cross_write(lambda fe: fe / "app/main.py")

    def test_equivalent_path_spelling_is_attributed(self):
        self.cross_write(lambda fe: fe / "app" / ".." / "app" / "main.py")

    def test_edit_through_a_symlink_is_attributed(self):
        link = self.base / "alias"
        def spell(fe):
            dir_link(link, fe, self)
            return link / "app/main.py"   # the text names no worktree; only the resolved path does
        self.cross_write(spell)

    def test_factory_state_cannot_be_written_through_a_symlink(self):
        real = self.base / "proj/.factory"; real.mkdir(parents=True); link = self.base / "alias"
        dir_link(link, real, self)
        allow, reason = guard({"tool_name": "Write", "tool_input": {"file_path": str(link / "factory.db")}}, GOV, lambda *a: False, lambda e: None)
        self.assertFalse(allow); self.assertIn("only the engine writes factory state", reason)

class PathTests(unittest.TestCase):
    def test_inside_compares_canonical_paths(self):
        from factory.core import inside
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "repo"; (root / "a").mkdir(parents=True); (Path(t) / "repo2").mkdir()
            self.assertTrue(inside(root / "a" / ".." / "a" / "f.py", root))
            self.assertTrue(inside(root, root))
            self.assertFalse(inside(Path(t) / "repo2" / "f.py", root))   # a sibling sharing the prefix is outside
            self.assertFalse(inside(root / ".." / "repo2" / "f.py", root))
            self.assertFalse(inside(None, root))
            upper = Path(str(root).upper()) / "a" / "f.py"
            self.assertEqual(inside(upper, root), os.name == "nt")   # case folds only where paths are case-insensitive
            link = Path(t) / "alias"
            dir_link(link, root, self)
            self.assertTrue(inside(link / "a" / "f.py", root))

class AnalyticsTests(Base):
    def test_metrics_are_computed_from_recorded_times(self):
        self.done("plan"); self.claim("be"); self.claim("fe"); self.finish("be", ok=False); self.finish("fe")
        self.f.retry(self.run, "be"); self.done("be")
        self.f.checkpoint(self.run); self.f.decide(self.run, "approve", "ok")
        T = lambda s: f"2026-01-01T00:{s // 60:02d}:{s % 60:02d}+00:00"
        times = {("plan", "started"): [0], ("plan", "completed"): [60], ("be", "started"): [60, 200], ("be", "failed"): [120], ("be", "completed"): [260],
                 ("fe", "started"): [90], ("fe", "completed"): [150], ("final", "human-approved"): [320]}
        with self.f.db:
            self.f.db.execute("UPDATE runs SET created=? WHERE id=?", (T(0), self.run))
            for (stage, ev), ats in times.items():
                rows = self.f.db.execute("SELECT seq FROM events WHERE run_id=? AND stage=? AND event=? ORDER BY seq", (self.run, stage, ev)).fetchall()
                self.assertEqual(len(rows), len(ats), (stage, ev))
                for row, at in zip(rows, ats): self.f.db.execute("UPDATE events SET at=? WHERE seq=?", (T(at), row["seq"]))
        a = analytics.analytics(self.f)
        self.assertEqual(a["stage_failure_rate"]["value"], 0.25)                 # 1 failed of 4 outcomes
        self.assertEqual(a["first_attempt_success_rate"]["value"], round(2 / 3, 4))
        self.assertEqual(a["task_success_rate"]["value"], 1.0)
        self.assertEqual(a["feature_completion_minutes"]["median"], round(320 / 60, 2))
        # busy 0-150 and 200-260 = 210 s; two running at once 90-120 = 30 s
        self.assertEqual((a["parallel_overlap"]["parallel_seconds"], a["parallel_overlap"]["busy_seconds"]), (30.0, 210.0))
        self.assertEqual(a["approval_wait_minutes"]["median"], 1.0)              # last dependency 260 → decision 320
        self.assertFalse(a["reported_tokens"]["available"]); self.assertFalse(a["cost"]["available"])
        self.assertEqual(a["most_failing_stages"][0]["stage"], "be")
        self.assertEqual(analytics.analytics(self.f, repo="nope")["tasks"], 0)
        self.assertFalse(analytics.analytics(self.f, repo="nope")["stage_failure_rate"]["available"])

class LegacyRunTests(Base):
    governed = False
    def test_runs_without_governance_or_runtime_render(self):
        self.done("plan")
        for path in (f"/api/tasks/{self.run}", f"/api/tasks/{self.run}/graph", f"/api/tasks/{self.run}/quality", "/api/agents", "/api/overview", "/api/analytics"):
            self.assertEqual(self.call(path)[0], 200, path)
        t = self.call(f"/api/tasks/{self.run}")[1]
        self.assertFalse(t["budget"]["governed"]); self.assertEqual(t["concurrency"], 1)
        self.assertEqual(self.call("/api/analytics")[1]["dimensions"]["runtimes"], ["none (run predates runtime selection)"])

if __name__ == "__main__":
    unittest.main()

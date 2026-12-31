"""V2 Phase 7: repository roles (monorepo, multi-repo), factory.local.yaml, onboarding, installer state and the
dashboard launcher. Synthetic repositories in temporary folders only."""
import json, os, socket, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
import yaml
from factory import __version__, install, launch, onboard
from factory.adapters import claude_code
from factory.core import Factory, ROOT, add_tests, bind, load_yaml, slots, validate_workflow
from factory.governance import load_governance, load_local
from tests.test_routing import active_root, git, spec

def repo(path, files={"app.py": "print('ok')\n"}):
    path.mkdir(parents=True)
    for args in (("init",), ("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid")): git(path, *args)
    for name, text in files.items(): (path / name).parent.mkdir(parents=True, exist_ok=True); (path / name).write_text(text)
    git(path, "add", "."); git(path, "commit", "-m", "fixture")
    return path

OK = [sys.executable, "-c", "pass"]
FEATURE = validate_workflow(load_yaml(ROOT / "workflows/feature.yaml"))

class BindingTests(unittest.TestCase):
    def test_identity_without_serves(self):
        self.assertEqual(bind(FEATURE, slots({"backend": {}, "frontend": {}})), FEATURE)

    def test_monorepo_uses_slot_checks_and_one_repo(self):
        reg = {"app": {"serves": ["backend", "frontend"], "checks": {"test-backend": OK, "test-frontend": OK, "e2e": OK}}}
        st = add_tests(bind(FEATURE, slots(reg), {"app": reg["app"]["checks"]}), reg, ["e2e", "missing"])
        validate_workflow({"stages": st})
        by = {s["id"]: s for s in st}
        self.assertEqual({s.get("repo") for s in st} - {None}, {"app"})
        self.assertEqual((by["backend-tests"]["check"], by["frontend-tests"]["check"]), ("test-backend", "test-frontend"))
        self.assertEqual(by["app-e2e"]["dependsOn"], ["backend-tests", "frontend-tests"])  # once, after both
        self.assertEqual(by["integration"]["dependsOn"], ["app-e2e"])
        self.assertFalse(any(s.get("check") == "missing" for s in st))  # not defined: never added, never "passed"

    def test_several_services_clone_stages_pairwise(self):
        st = bind(FEATURE, slots({"api": {"serves": ["backend"]}, "orders": {"serves": ["backend"]}, "web": {"serves": ["frontend"]}}))
        validate_workflow({"stages": st})
        by = {s["id"]: s for s in st}
        self.assertEqual(by["backend-tests-orders"]["dependsOn"], ["backend-orders"])
        self.assertEqual(set(by["integration"]["dependsOn"]), {"backend-tests-api", "backend-tests-orders", "frontend-tests"})
        self.assertEqual(by["backend-api"]["slot"], "backend")

    def test_baseline_is_not_an_anchor(self):
        refactor = validate_workflow(load_yaml(ROOT / "workflows/refactor.yaml"))
        reg = {"backend": {"checks": {"test": OK, "e2e": OK}}}
        st = add_tests(refactor, reg, ["e2e"])
        e2e = next(s for s in st if s.get("check") == "e2e")
        self.assertNotIn("baseline-backend-tests", e2e["dependsOn"])

class RunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.root = active_root(self.base)
        for name in ("governance.yaml",): (self.root / "policies" / name).write_text((ROOT / "policies" / name).read_text(encoding="utf-8"), encoding="utf-8")
        self.mono = repo(self.base / "mono", {"app/routes/todos.py": "x = 1\n", "web/main.js": "1\n"})
        self.cfg = self.base / "repos.yaml"
        self.cfg.write_text(yaml.safe_dump({"repositories": {"app": {"path": str(self.mono), "serves": ["backend", "frontend"],
                                                                     "checks": {"test-backend": OK, "test-frontend": OK, "e2e": OK}}}}))
        self.f = Factory(self.root, self.base / "state")
    def tearDown(self): self.f.close(); self.temp.cleanup()

    def test_monorepo_full_stack_run_with_local_gates(self):
        (self.root / "factory.local.yaml").write_text(yaml.safe_dump({"project": {"name": "Mono"}, "testing": {"gates": ["e2e"]}}))
        r = self.f.intake("new-feature", "Mono thing", ["app"], spec("- app: `app/routes/todos.py`"), config_file=self.cfg, tasks_dir=self.base / "tasks")
        st = self.f.status(r["run"])
        ids = [s["id"] for s in st["stages"]]
        self.assertEqual(st["workflow"], "feature")  # slots backend+frontend
        self.assertIn("app-e2e", ids)
        self.assertEqual(list(st["repos"]), ["app"])  # one worktree
        self.assertTrue(Path(st["repos"]["app"]["worktree"]).is_dir())
        self.assertEqual({s["repo"] for s in st["stages"] if s.get("repo")}, {"app"})

    def test_removed_local_settings_are_refused_not_ignored(self):
        for local in ({"approvals": {"gates": ["impact-approval"]}}, {"governance": {"concurrency": {"max_stages": 2}}}):
            with self.subTest(local=local):
                (self.root / "factory.local.yaml").write_text(yaml.safe_dump(local))
                with self.assertRaisesRegex(ValueError, "removed in V2.2"):
                    self.f.intake("new-feature", "Removed " + next(iter(local)), ["app"], spec("- app: `app/routes/todos.py`"), config_file=self.cfg, tasks_dir=self.base / "tasks")
                self.assertEqual(self.f.runs(), [])

class LocalConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        (self.root / "policies").mkdir(); (self.root / "policies/governance.yaml").write_text((ROOT / "policies/governance.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    def tearDown(self): self.temp.cleanup()
    def write(self, data): (self.root / "factory.local.yaml").write_text(yaml.safe_dump(data))

    def test_budget_override_merges(self):
        self.write({"governance": {"budgets": {"cost_usd": {"limit": 5}}}})
        g = load_governance(self.root)
        self.assertEqual(g["budgets"]["cost_usd"], {"limit": 5, "enforcement": "advisory"})
        self.assertIn("sensitive", g)

    def test_security_policy_cannot_be_overridden(self):
        for key in ("sensitive", "roles"):
            self.write({"governance": {key: {}}})
            with self.assertRaisesRegex(ValueError, "may only set"): load_governance(self.root)
        self.write({"workflows": {}})
        with self.assertRaisesRegex(ValueError, "keys"): load_local(self.root)

class OnboardingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.root = active_root(self.base); (self.root / "templates").mkdir()
        import shutil; shutil.copytree(ROOT / "templates/projects", self.root / "templates/projects")
        (self.root / "policies/governance.yaml").write_text((ROOT / "policies/governance.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        self.api, self.web = repo(self.base / "api"), repo(self.base / "web")
        self.answers = {"project": {"name": "Demo", "description": "Disposable", "template": "react-fastapi-postgres"},
                        "repositories": [{"name": "backend", "path": str(self.api), "checks": {"test": OK}},
                                         {"name": "frontend", "path": str(self.web), "checks": {"test": OK}, "dev": ["npm", "run", "dev"]}],
                        "governance": {"budgets": {"cost_usd": {"limit": 10}}}, "testing": {"gates": ["e2e"], "mcp": ["testsprite"]}}
        self.cfg = self.root / "repositories.local.yaml"
    def tearDown(self): self.temp.cleanup()

    def test_templates_listed(self):
        self.assertTrue({"react-fastapi-postgres", "react-express-postgres", "frontend-only", "backend-only", "monorepo", "multi-repo-enterprise", "custom"} <= set(onboard.templates(self.root)))

    def test_plan_writes_nothing_apply_is_idempotent(self):
        p = onboard.plan(self.root, self.answers)
        self.assertTrue(p["ok"]); self.assertFalse(self.cfg.exists()); self.assertFalse((self.root / "factory.local.yaml").exists())
        self.assertEqual([r["action"] for r in p["repositories"]], ["append", "append"])
        self.assertTrue(any("e2e" in w for w in p["warnings"])); self.assertTrue(any("testsprite" in w for w in p["warnings"]))
        onboard.apply(self.root, self.answers)
        reg = load_yaml(self.cfg)["repositories"]
        self.assertEqual(reg["backend"]["protected"], ["alembic/*", "migrations/*", "*.sql"])  # from the template
        self.assertEqual(reg["backend"]["checks"], {"test": OK})  # the answer wins over the template
        local = load_local(self.root)
        self.assertEqual(local["project"]["dev"], {"backend": ["python", "-m", "uvicorn", "app.main:app", "--reload"], "frontend": ["npm", "run", "dev"]})
        before = (self.cfg.read_bytes(), (self.root / "factory.local.yaml").read_bytes())
        again = onboard.apply(self.root, self.answers)
        self.assertEqual((again["done"], [r["action"] for r in again["repositories"]], again["local"]["action"]), ([], ["keep", "keep"], "keep"))
        self.assertEqual(before, (self.cfg.read_bytes(), (self.root / "factory.local.yaml").read_bytes()))

    def test_conflicts_refuse_and_replace_keeps_backup(self):
        onboard.apply(self.root, self.answers)
        changed = json.loads(json.dumps(self.answers)); changed["repositories"][0]["checks"] = {"test": [sys.executable, "-c", "print(1)"]}
        with self.assertRaisesRegex(ValueError, "registered differently"): onboard.apply(self.root, changed)
        other = json.loads(json.dumps(self.answers)); other["project"]["description"] = "Changed"
        reg = self.cfg.read_bytes()
        with self.assertRaisesRegex(ValueError, "--replace"): onboard.apply(self.root, other)
        r = onboard.apply(self.root, other, replace=True)
        self.assertEqual(load_local(self.root)["project"]["description"], "Changed")
        self.assertEqual(len(list(self.root.glob("factory.local.*.yaml.bak"))), 1)
        self.assertEqual(self.cfg.read_bytes(), reg)
        self.assertTrue(any("backed up" in d for d in r["done"]))

    def test_invalid_answers(self):
        for bad, msg in ((({"project": {}}), "name"), ({"project": {"name": "x", "template": "nope"}}, "Unknown template"),
                         ({"project": {"name": "x"}, "approvals": {"gates": ["impact-approval"]}}, "removed in V2.2"),
                         ({"project": {"name": "x"}, "governance": {"sensitive": {}}}, "may only set")):
            with self.assertRaisesRegex(ValueError, msg): onboard.plan(self.root, bad)

class InstallStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name); self.state = self.base / "state"
        self.root = active_root(self.base)
    def tearDown(self): self.temp.cleanup()

    def test_fresh_then_existing_rows_preserved_with_backup(self):
        r = install.upgrade(self.root, self.state)
        self.assertIsNone(r["backup"]); self.assertEqual(json.loads((self.state / "install.json").read_text())["version"], __version__)
        f = Factory(self.root, self.state)
        with f.db: f.db.execute("INSERT INTO settings(key,value) VALUES('probe','kept')")
        f.close()
        rec = (self.state / "install.json").read_bytes()
        same = install.upgrade(self.root, self.state)  # plain reinstall: no copy, record untouched, rows verified
        self.assertIsNone(same["backup"]); self.assertEqual((self.state / "install.json").read_bytes(), rec); self.assertEqual(same["rows_preserved"]["settings"], 1)
        data = json.loads(rec); data["version"] = "1.9.0"; (self.state / "install.json").write_text(json.dumps(data))  # an update
        r = install.upgrade(self.root, self.state)
        self.assertTrue(Path(r["backup"]).is_file()); self.assertEqual(r["integrity"], "ok"); self.assertEqual(r["previous"], "1.9.0")
        self.assertTrue(install.upgrade(self.root, self.state, backup_always=True)["backup"])
        con = sqlite3.connect(self.state / "factory.db")
        self.assertEqual(con.execute("SELECT value FROM settings WHERE key='probe'").fetchone()[0], "kept"); con.close()
        con = sqlite3.connect(r["backup"]); self.assertEqual(con.execute("SELECT value FROM settings WHERE key='probe'").fetchone()[0], "kept"); con.close()
        self.assertIn("recovery", r)

    def test_changed_defaults_are_reported(self):
        install.upgrade(self.root, self.state)
        p = self.root / "workflows/feature.yaml"; p.write_text(p.read_text() + "\n# operator edit\n")
        self.assertEqual(install.upgrade(self.root, self.state)["defaults_changed_since_last_install"], ["workflows/feature.yaml"])

    def test_downgrade_and_newer_schema_refused_without_changes(self):
        install.upgrade(self.root, self.state)
        rec = self.state / "install.json"; data = json.loads(rec.read_text()); data["version"] = "99.0.0"; rec.write_text(json.dumps(data))
        db = (self.state / "factory.db").read_bytes()
        self.assertFalse(install.info(self.root, self.state)["compatible"])
        with self.assertRaisesRegex(ValueError, "silent downgrade"): install.upgrade(self.root, self.state)
        data["version"] = __version__; rec.write_text(json.dumps(data))
        con = sqlite3.connect(self.state / "factory.db"); con.execute("PRAGMA user_version=99"); con.commit(); con.close()
        db = (self.state / "factory.db").read_bytes()
        with self.assertRaisesRegex(ValueError, "newer than this code"): install.upgrade(self.root, self.state)
        self.assertEqual((self.state / "factory.db").read_bytes(), db)
        self.assertEqual(list((self.state / "backups").glob("*")) if (self.state / "backups").exists() else [], [])

class AdapterInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        import shutil
        for d in ("agents", "skills", "hooks"): shutil.copytree(ROOT / ".claude" / d, self.root / ".claude" / d, ignore=shutil.ignore_patterns("__pycache__"))
    def tearDown(self): self.temp.cleanup()

    def test_local_settings_idempotent_and_kept(self):
        local = self.root / ".claude/settings.local.json"
        local.write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
        self.assertIn("installed in .claude/settings.local.json", claude_code.install(self.root, sys.executable))
        first = local.read_text()
        self.assertIn("already installed", claude_code.install(self.root, sys.executable))
        self.assertEqual(local.read_text(), first)
        data = json.loads(first)
        self.assertEqual(data["permissions"], {"allow": ["Bash(ls)"]}); self.assertEqual(len(data["hooks"]["PreToolUse"]), 1)
        self.assertFalse((self.root / ".claude/settings.json").exists())

    def test_existing_shared_settings_guard_is_refreshed_not_duplicated(self):
        shared = self.root / ".claude/settings.json"
        shared.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "old factory_guard.py"}]}]}}))
        self.assertIn("updated in .claude/settings.json", claude_code.install(self.root, sys.executable))
        self.assertFalse((self.root / ".claude/settings.local.json").exists())
        self.assertEqual(claude_code.hook_installed(self.root), ".claude/settings.json")

class LauncherTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "dashboard/dist/index.html").is_file(), "dashboard not built")
    def test_start_reuse_port_conflict_and_stop(self):
        with tempfile.TemporaryDirectory() as t:
            state = Path(t) / "state"
            blocker = socket.socket(); blocker.bind(("127.0.0.1", 0)); blocker.listen(); port = blocker.getsockname()[1]
            try:
                a = launch.dashboard(ROOT, state, port, open_browser=False)
                self.assertEqual(a["action"], "started"); self.assertNotEqual(a["url"], f"http://127.0.0.1:{port}/")
                self.assertTrue(a["notes"] and "in use" in a["notes"][0])
                b = launch.dashboard(ROOT, state, port, open_browser=False)
                self.assertEqual((b["action"], b["url"]), ("reused", a["url"]))
                self.assertIn("/factory inbox", b["inbox"])
            finally:
                blocker.close()
                s = launch.stop(state)
            self.assertTrue(s["stopped"], s)
            self.assertFalse(launch.alive(s["pid"]))   # the process itself has exited, not only the port
            self.assertIsNone(launch.probe(s["port"], 0.5))
            self.assertFalse((state / "dashboard.json").exists())
            self.assertEqual(launch.stop(state), {"stopped": False, "detail": "no dashboard recorded"})

class StopTests(unittest.TestCase):
    """launch.stop terminates only the recorded process, after the server on its port confirms that pid and state."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.state = Path(self.temp.name) / "state"; self.state.mkdir()
        self.record = self.state / "dashboard.json"
        self.record.write_text(json.dumps({"pid": 4242, "server_pid": 4243, "port": 65000, "root": "x"}), encoding="utf-8")
        self.me = {"app": "software-factory", "state": launch.state_id(self.state), "pid": 4243}
        self.kill = mock.patch.object(launch.os, "kill").start(); self.run_ = mock.patch.object(launch.subprocess, "run").start()
    def tearDown(self):
        mock.patch.stopall(); self.temp.cleanup()
    def stop(self, alive, probe, busy=True, **kw):
        """alive / probe: a fixed answer or a sequence of answers (the last one repeats)."""
        def answers(x):
            seq = list(x) if isinstance(x, list) else [x]
            return lambda *a: seq.pop(0) if len(seq) > 1 else seq[0]
        with mock.patch.object(launch, "alive", side_effect=answers(alive)), mock.patch.object(launch, "probe", side_effect=answers(probe)), \
             mock.patch.object(launch, "busy", return_value=busy):
            return launch.stop(self.state, **kw)
    def killed(self): return self.kill.called or self.run_.called

    def test_verified_server_is_terminated_and_waited_for(self):
        # verified first; then the process stays alive for two polls and the port answers once more after it exits
        s = self.stop([True, True, True, False], [self.me, self.me, None])
        self.assertEqual((s["stopped"], s["pid"]), (True, 4242)); self.assertTrue(self.killed()); self.assertFalse(self.record.exists())

    def test_record_without_server_pid_is_verified_by_state(self):
        self.record.write_text(json.dumps({"pid": 4242, "port": 65000}), encoding="utf-8")
        self.assertTrue(self.stop([True, False], [self.me, None])["stopped"]); self.assertTrue(self.killed())

    def test_stale_record_of_a_dead_process_kills_nothing(self):
        s = self.stop(False, self.me)
        self.assertEqual((s["stopped"], s["stale"]), (False, True)); self.assertFalse(self.killed()); self.assertFalse(self.record.exists())

    def test_reused_pid_serving_another_state_or_pid_is_not_killed(self):
        for other in ({**self.me, "state": "0123456789abcdef"}, {**self.me, "pid": 999}, None):
            with self.subTest(other=other):
                self.record.write_text(json.dumps({"pid": 4242, "server_pid": 4243, "port": 65000}), encoding="utf-8")
                s = self.stop(True, other, busy=other is not None)
                self.assertEqual((s["stopped"], s["stale"]), (False, True)); self.assertFalse(self.killed()); self.assertFalse(self.record.exists())

    def test_a_missed_probe_under_load_is_retried_not_misread(self):
        # the live server misses the first identity probes (slow under load), then answers: it is verified and stopped
        s = self.stop([True, True, False], [None, None, self.me, None])
        self.assertTrue(s["stopped"], s); self.assertTrue(self.killed()); self.assertFalse(self.record.exists())

    def test_unanswering_program_on_the_port_is_never_killed(self):
        s = self.stop(True, None, busy=True, timeout=0.5)
        self.assertEqual((s["stopped"], s["error"]), (False, True)); self.assertIn("not stopping an unverified process", s["detail"])
        self.assertFalse(self.killed()); self.assertTrue(self.record.exists())

    def test_timeout_is_reported_and_the_record_kept(self):
        s = self.stop(True, self.me, timeout=0.3)
        self.assertEqual((s["stopped"], s["error"]), (False, True)); self.assertIn("did not exit within", s["detail"])
        self.assertTrue(self.killed()); self.assertTrue(self.record.exists())

class StopRealProcessTests(unittest.TestCase):
    def test_a_real_unrelated_listener_on_the_recorded_port_survives(self):
        # This test process listens on the port and is "the recorded pid": stop must refuse, or it would kill itself.
        with tempfile.TemporaryDirectory() as t, socket.socket() as other:
            other.bind(("127.0.0.1", 0)); other.listen(); port = other.getsockname()[1]
            state = Path(t); (state / "dashboard.json").write_text(json.dumps({"pid": os.getpid(), "port": port}), encoding="utf-8")
            s = launch.stop(state, timeout=2)
            self.assertEqual((s["stopped"], s.get("error")), (False, True)); self.assertTrue((state / "dashboard.json").exists())

    def test_alive_reads_the_real_process_state(self):
        self.assertTrue(launch.alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait()
        self.assertFalse(launch.alive(p.pid))
        with mock.patch.object(launch.subprocess, "run", side_effect=AssertionError("no tasklist parsing")):
            self.assertTrue(launch.alive(os.getpid()))


class ExampleConfigTests(unittest.TestCase):
    def test_examples_and_templates_are_valid(self):
        from factory.governance import check_local, merge, validate_governance, _load
        for p in sorted((ROOT / "examples/configs").glob("*/factory.local.yaml")):
            d = check_local(yaml.safe_load(p.read_text(encoding="utf-8")))
            if d.get("governance"): validate_governance(merge(_load(ROOT, "governance.yaml"), d["governance"]))
        for p in sorted((ROOT / "examples/configs").glob("*/repositories.local.yaml")):
            for name, r in load_yaml(p)["repositories"].items():
                self.assertTrue(r["checks"] and all(isinstance(v, list) for v in r["checks"].values()), name)
        for name, t in onboard.templates(ROOT).items():
            self.assertTrue(t["description"], name)
        json.loads((ROOT / "examples/configs/onboarding-answers.json").read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main()

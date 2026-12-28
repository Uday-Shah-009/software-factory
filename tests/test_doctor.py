import json, os, socket, subprocess, sys, tempfile, unittest
from pathlib import Path
import yaml
from factory import doctor
from factory.core import Factory, ROOT, route

def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], stderr=subprocess.STDOUT, text=True).strip()

def make_repo(path):
    path.mkdir(parents=True)
    for args in (("init",), ("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid")): git(path, *args)
    (path / "app.py").write_text("print('ok')\n"); git(path, "add", "."); git(path, "commit", "-m", "fixture")
    return path

def statuses(rep, name_prefix):
    return [i["status"] for i in rep["checks"] if i["name"].startswith(name_prefix)]

class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.repo = make_repo(self.base / "backend")
        self.cfg = self.base / "repos.yaml"
        self.test = [sys.executable, "-c", "print(1)"]
    def tearDown(self):
        self.temp.cleanup()
    def write(self, entry):
        self.cfg.write_text(yaml.safe_dump({"repositories": {"backend": entry}}))

    def test_missing_registry_fails_with_fix(self):
        rep = doctor.preflight(ROOT, "backend", self.base / "absent.yaml")
        self.assertFalse(rep["ok"])
        bad = [i for i in rep["checks"] if i["status"] == "fail"]
        self.assertTrue(bad and all(i["fix"] for i in bad)); self.assertIn("/factory setup", bad[0]["fix"])

    def test_every_fail_or_warn_has_a_fix(self):
        self.write({"path": str(self.base / "nowhere"), "checks": {"test": self.test}})
        rep = doctor.doctor(ROOT, self.cfg, self.base / "state")
        self.assertFalse(rep["ok"])
        for i in rep["checks"]:
            if i["status"] in ("fail", "warn"): self.assertTrue(i["fix"], i)

    def test_preflight_ok_and_bad_checks(self):
        self.write({"path": str(self.repo), "checks": {"test": self.test}})
        self.assertTrue(doctor.preflight(ROOT, "backend", self.cfg)["ok"])
        for argv in ([], ["definitely-not-a-binary-xyz"], "python -m pytest"):
            self.write({"path": str(self.repo), "checks": {"test": argv}})
            self.assertEqual(statuses(doctor.preflight(ROOT, "backend", self.cfg), "check test"), ["fail"], argv)

    def test_preflight_unknown_repo_and_workflow(self):
        self.write({"path": str(self.repo), "checks": {"test": self.test}})
        rep = doctor.preflight(ROOT, "feature", self.cfg)  # needs frontend too
        self.assertFalse(rep["ok"]); self.assertIn("fail", statuses(rep, "registered"))
        self.assertFalse(doctor.preflight(ROOT, "no-such-workflow", self.cfg)["ok"])
        self.assertFalse(doctor.preflight(ROOT, "../x", self.cfg)["ok"])

    def test_non_root_and_bad_base(self):
        (self.repo / "sub").mkdir()
        self.write({"path": str(self.repo / "sub"), "checks": {"test": self.test}})
        self.assertIn("not its root", json.dumps(doctor.preflight(ROOT, "backend", self.cfg)))
        self.write({"path": str(self.repo), "base": "no-such-branch", "checks": {"test": self.test}})
        self.assertFalse(doctor.preflight(ROOT, "backend", self.cfg)["ok"])

    def test_create_refuses_before_any_worktree(self):
        self.write({"path": str(self.repo), "checks": {"test": ["definitely-not-a-binary-xyz"]}})
        spec = self.base / "spec.md"; spec.write_text("# Feature\nbody")
        f = Factory(ROOT, self.base / "state")
        try:
            with self.assertRaisesRegex(ValueError, "Preflight failed; nothing was created(.|\n)*definitely-not-a-binary-xyz"):
                f.create("backend", spec, self.cfg)
            self.assertEqual(f.runs(), []); self.assertFalse((self.base / "state/worktrees").exists())
            self.assertEqual(git(self.repo, "branch", "--list", "factory/*"), "")
        finally: f.close()

    def test_requires_env_and_services_never_leak_or_leave_loopback(self):
        os.environ["FACTORY_TEST_SECRET"] = "s3cr3t-value"
        try:
            req = {"env": ["FACTORY_TEST_SECRET", "FACTORY_TEST_UNSET"], "services": [{"name": "remote", "host": "db.example.com", "port": 5432}]}
            self.write({"path": str(self.repo), "checks": {"test": self.test}, "requires": req})
            rep = doctor.doctor(ROOT, self.cfg, self.base / "state")
            self.assertNotIn("s3cr3t-value", json.dumps(rep))
            self.assertEqual(statuses(rep, "env FACTORY_TEST_SECRET"), ["ok"]); self.assertEqual(statuses(rep, "env FACTORY_TEST_UNSET"), ["warn"])
            remote = [i for i in rep["checks"] if i["name"] == "service remote"][0]
            self.assertEqual(remote["status"], "fail"); self.assertIn("not contacted", remote["detail"])
            self.assertEqual(statuses(doctor.readiness("backend", {"env": ["FACTORY_TEST_UNSET"]}), "env"), ["fail"])
        finally: del os.environ["FACTORY_TEST_SECRET"]

    def test_local_service_probe(self):
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(); port = srv.getsockname()[1]
        try: self.assertTrue(doctor.readiness("x", {"services": [{"name": "db", "port": port}]})["ok"])
        finally: srv.close()
        self.assertFalse(doctor.readiness("x", {"services": [{"name": "db", "port": port}]})["ok"])

    def test_command_stage_refused_without_spending_an_attempt(self):
        self.write({"path": str(self.repo), "checks": {"test": self.test}, "requires": {"env": ["FACTORY_TEST_UNSET"]}})
        spec = self.base / "spec.md"; spec.write_text("# Feature\nbody")
        f = Factory(ROOT, self.base / "state")
        try:
            run = f.create("backend", spec, self.cfg)  # requires are warnings at creation
            for s in ("validate", "impact", "plan"): f.claim(run, s, "agent"); f.finish(run, s, "evidence", True, "agent")
            f.approve(run, "approve-plan", "ok"); f.claim(run, "implement", "agent"); f.finish(run, "implement", "evidence", True, "agent")
            with self.assertRaisesRegex(ValueError, "no attempt used(.|\n)*FACTORY_TEST_UNSET"): f.command(run, "tests")
            st = f._stage(run, "tests"); self.assertEqual((st["status"], st["attempt"]), ("ready", 0))
            os.environ["FACTORY_TEST_UNSET"] = "1"
            try: self.assertEqual(f.command(run, "tests")["status"], "completed")
            finally: del os.environ["FACTORY_TEST_UNSET"]
        finally: f.close()

    def test_register_appends_preserves_comments_and_refuses(self):
        self.cfg.write_text("# operator comment\nrepositories:\n  other:\n    path: \"x\"  # keep me\n")
        out = doctor.register(ROOT, "backend", self.repo, "HEAD", {"test": self.test}, self.cfg)
        text = self.cfg.read_text()
        self.assertIn("# operator comment", text); self.assertIn("# keep me", text)
        self.assertEqual(yaml.safe_load(text)["repositories"]["backend"], out["entry"])
        for name, path, checks in (("backend", self.repo, {"test": self.test}), ("dup", self.repo, {"test": self.test}),
                                   ("Bad", self.repo, {"test": self.test}), ("nogit", self.base, {"test": self.test}),
                                   ("nocheck", self.repo, {}), ("missing", self.repo, {"test": ["definitely-not-a-binary-xyz"]})):
            with self.assertRaises(ValueError, msg=name): doctor.register(ROOT, name, path, "HEAD", checks, self.cfg)
        self.assertEqual(self.cfg.read_text(), text)

    def test_register_rolls_back_unparseable_append(self):
        original = "repositories: {}\n"  # flow mapping: an appended block cannot join it
        self.cfg.write_text(original)
        with self.assertRaisesRegex(ValueError, "unchanged"): doctor.register(ROOT, "backend", self.repo, "HEAD", {"test": self.test}, self.cfg)
        self.assertEqual(self.cfg.read_text(), original)

    def test_register_creates_registry_then_preflight_passes(self):
        cfg = self.base / "new.yaml"
        doctor.register(ROOT, "backend", self.repo, "HEAD", {"test": self.test}, cfg)
        self.assertTrue(doctor.preflight(ROOT, "backend", cfg)["ok"])

    def test_detect_suggests_without_writing(self):
        (self.repo / "package.json").write_text(json.dumps({"devDependencies": {"vitest": "^3"}}))
        d = doctor.detect(self.repo)
        self.assertEqual(d["suggested_checks"]["test"], ["node", "node_modules/vitest/vitest.mjs", "run"])
        self.assertTrue(d["is_root"]); self.assertFalse(self.cfg.exists())

    def test_state_check_is_read_only(self):
        self.assertEqual(doctor.state(self.base / "empty")[0]["status"], "warn")
        self.assertFalse((self.base / "empty/factory.db").exists())

    def test_routes(self):
        self.assertEqual(route("setup")["command"], "setup"); self.assertEqual(route("doctor")["command"], "doctor")

if __name__ == "__main__":
    unittest.main()

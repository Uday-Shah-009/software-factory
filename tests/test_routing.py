import itertools, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
import yaml
from factory.core import DEFAULT_APPROVAL_NOTE, Factory, ROOT, load_yaml, prune, spec_meta, validate_workflow
from factory.routing import decide, detect_risks, overlay, review_problems, validate_policy

POLICY = next(p for p in (ROOT / "policies/proposed/routing.yaml", ROOT / "policies/routing.yaml") if p.is_file())  # before or after activation

def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], stderr=subprocess.STDOUT, text=True).strip()

def active_root(base):
    """A factory root with the Phase 2 workflows and routing policy active."""
    root = base / "root"
    shutil.copytree(ROOT / ".claude/agents", root / ".claude/agents")
    (root / "workflows").mkdir(parents=True); (root / "policies").mkdir()
    for p in [*(ROOT / "workflows").glob("*.yaml"), *(ROOT / "workflows/proposed").glob("*.yaml")]: shutil.copy(p, root / "workflows" / p.name)
    shutil.copy(ROOT / "policies/default.yaml", root / "policies/default.yaml")
    shutil.copy(POLICY, root / "policies/routing.yaml")
    return root

def spec(affected="- backend: `app/routes/todos.py`", extra="", nongoals="- None"):
    return (f"# Thing\n## Objective\nDo it. {extra}\n## Functional requirements\n- FR1\n## Affected components\n{affected}\n"
            f"## Acceptance criteria\n- AC1\n## Non-goals\n{nongoals}\n## Open questions\n- None\n")

VERIFIED = {"repos": ["backend"], "verified": ["backend:app/routes/todos.py"], "importers": {}}

class RoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(); cls.root = active_root(Path(cls.temp.name))
        cls.policy = validate_policy(load_yaml(cls.root / "policies/routing.yaml"))
        cls.wfs = {p.stem: validate_workflow(load_yaml(p)) for p in (cls.root / "workflows").glob("*.yaml")}
    @classmethod
    def tearDownClass(cls): cls.temp.cleanup()
    def route(self, intent, repos, text=None, risks=(), override=None, inspect=VERIFIED):
        return decide(self.policy, intent, repos, text or spec(), risks, self.wfs, override, inspect)
    def deps(self, d):
        return {s["id"]: s.get("dependsOn", []) for s in d["stages"]}

    def test_eight_routes(self):
        cases = [("new-feature", ["backend", "frontend"], spec(), "feature", [], []),
                 ("new-feature", ["frontend"], spec(), "frontend", [], []),
                 ("modification", ["backend"], spec(), "backend", [], []),
                 ("bug-fix", ["backend"], spec(), "bugfix", [], []),
                 ("refactor", ["frontend"], spec(), "refactor", [], []),
                 ("performance", ["backend"], spec(), "performance", [], []),
                 ("new-feature", ["backend"], spec("- `app/notifications/email.py`"), "backend", ["cross-module"], []),
                 ("new-feature", ["backend", "frontend"], spec("- D:\\work\\backend\\app\\auth\\deps.py"), "feature", ["security-critical"],
                  ["security-review"])]
        for intent, repos, text, wf, labels, gates in cases:
            with self.subTest(intent=intent, repos=repos, wf=wf):
                d = self.route(intent, repos, text)
                self.assertEqual((d["workflow"], d["labels"], d["gates"], d["override"]), (wf, labels, gates, False))

    def test_security_bugfix_keeps_reproduction_and_adds_gates(self):
        d = self.route("bug-fix", ["backend"], spec("- `app/auth/deps.py`"))
        ids = [s["id"] for s in d["stages"]]
        self.assertEqual(d["workflow"], "bugfix"); self.assertIn("reproduce", ids)
        self.assertEqual(d["gates"], ["security-review"])  # a quality gate; its findings go to the final review
        deps = self.deps(d)
        self.assertEqual((deps["plan"], deps["security-review"], deps["final-approval"]), (["impact"], ["review"], ["security-review"]))
        self.assertEqual((d["approvals"], d["reviews"], d["extra_approvals"]), (2, {"plan": "contract-approval", "final": "final-approval"}, []))

    def test_exactly_two_normal_reviews_on_every_route(self):
        risky = spec("- `app/auth/deps.py`\n- `app/notifications/x.py`\n- `migrations/001.sql`")
        for intent in ("new-feature", "modification", "bug-fix", "refactor", "performance"):
            for repos in (["backend"], ["frontend"], ["backend", "frontend"]):
                with self.subTest(intent=intent, repos=repos):
                    text = risky if "backend" in repos else spec("- `app/auth/x.ts`")
                    d = self.route(intent, repos, text)
                    self.assertEqual((d["approvals"], sorted(d["reviews"]), d["extra_approvals"]), (2, ["final", "plan"], []))

    def test_operator_extra_gates_add_approvals_beyond_the_two_reviews(self):
        d = decide(self.policy, "new-feature", ["backend"], spec("- `app/auth/x.py`"), (), self.wfs, None, VERIFIED, ["impact-approval", "security-approval"])
        self.assertEqual((d["approvals"], d["extra_approvals"], sorted(d["reviews"])), (4, ["impact-approval", "security-approval"], ["final", "plan"]))
        self.assertEqual(self.deps(d)["security-approval"], ["security-review"])

    def test_routing_refuses_a_workflow_without_the_review_structure(self):
        impl = {"id": "impl", "type": "agent", "agent": "dev", "repo": "backend"}
        cases = {"no plan review": [impl, {"id": "ok", "type": "approval", "review": "final", "dependsOn": ["impl"]}],
                 "implementation before": [{"id": "p", "type": "approval", "review": "plan"}, impl,
                                           {"id": "ok", "type": "approval", "review": "final", "dependsOn": ["impl", "p"]}],
                 "not checked before": [{"id": "p", "type": "approval", "review": "plan"}, {**impl, "dependsOn": ["p"]},
                                        {"id": "ok", "type": "approval", "review": "final", "dependsOn": ["p"]}]}
        for why, stages in cases.items():
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, "requires a plan review and a final review"):
                decide(self.policy, "new-feature", ["backend"], spec(), (), {**self.wfs, "x": stages}, "x", VERIFIED)

    def test_schema_change_is_an_approved_path_not_a_refusal(self):
        d = self.route("new-feature", ["backend"], spec("- `db/schema.sql`\n- `app/models.py`"))
        self.assertEqual((d["labels"], d["gates"], d["approvals"]), (["schema-change"], ["db-prerequisites", "db-migrate"], 2))
        deps = self.deps(d)
        # prerequisites right after validation (before impact and planning); the migration after the implementation, before its tests
        self.assertEqual((deps["db-prerequisites"], deps["impact"], deps["db-migrate"], deps["tests"]), (["validate"], ["db-prerequisites"], ["implement"], ["db-migrate"]))
        gate = next(s for s in d["stages"] if s["id"] == "db-migrate")
        self.assertEqual((gate["type"], gate["repo"], gate["check"]), ("command", "backend", "db-migrate"))
        both = self.route("bug-fix", ["backend"], spec("- `migrations/001.sql`\n- `app/auth/x.py`"))
        self.assertEqual(both["gates"], ["db-prerequisites", "db-migrate", "security-review"])
        self.assertEqual(self.deps(both)["reproduce"], ["db-prerequisites"])
        with self.assertRaisesRegex(ValueError, "Cannot enforce gate db-migrate on workflow 'frontend'"):
            self.route("new-feature", ["frontend"], spec("- `web/migrations/001.sql`"))

    def test_uncertain_impact_is_gated(self):
        none = self.route("new-feature", ["backend"], spec("- the todo list somewhere"), inspect={"repos": ["backend"], "verified": [], "importers": {}})
        self.assertEqual((none["labels"], none["gates"]), (["needs-investigation"], []))  # shown at the plan review
        self.assertIn("lists no paths", none["reasons"][-1])
        bad = self.route("new-feature", ["backend"], spec("- `app/nowhere.py`"), inspect={"repos": ["backend"], "verified": [], "importers": {}})
        self.assertIn("no path under Affected components exists", "; ".join(bad["risks"]["uncertain"]))

    def test_dependency_graph_importers_escalate(self):
        inspect = {"repos": ["backend"], "verified": ["backend:app/db.py"], "importers": {"backend:app/db.py": ["backend:app/auth/deps.py"]}}
        d = self.route("new-feature", ["backend"], spec("- `app/db.py`"), inspect=inspect)
        self.assertEqual(d["risks"]["security"], ["backend:app/auth/deps.py imports backend:app/db.py"])

    def test_keywords_are_advisory_and_non_goals_ignored(self):
        d = self.route("new-feature", ["frontend"], spec(extra="Show a password strength hint."))
        self.assertEqual(d["gates"], []); self.assertIn("security", d["advisory"])
        self.assertEqual(detect_risks(self.policy, spec(nongoals="- No authentication or migration changes")), ({}, {}))

    def test_minimum_gates_hold_for_every_route_and_repo_set(self):
        for name, r in self.policy["routes"].items():
            for repos in [*itertools.combinations(["backend", "frontend"], 1), ("backend", "frontend")]:
                target = r["workflow"] if isinstance(r["workflow"], str) else r["workflow"].get(",".join(repos))
                stages = prune(self.wfs[target], repos)
                with self.subTest(route=name, repos=repos):
                    self.assertEqual(review_problems(stages), [])
                    self.assertTrue(set(r["require"].get("stages", [])) <= {s["id"] for s in stages})
                    self.assertEqual({s["repo"] for s in stages if "repo" in s}, set(repos))
                    db = {"db-prerequisites", "db-migrate"} if "backend" not in repos else set()  # need the backend implementation; refused otherwise
                    every = overlay(stages, self.policy["gates"], set(self.policy["gates"]) - db, target)  # every other gate can be enforced
                    self.assertTrue(validate_workflow({"stages": every}))

    def test_override_never_drops_gates(self):
        d = self.route("new-feature", ["backend", "frontend"], override="bugfix")
        self.assertEqual((d["workflow"], d["override"]), ("bugfix", True)); self.assertIn("operator override", d["reasons"][-1])
        d = self.route("new-feature", ["backend"], risks=["security"], override="performance")
        self.assertEqual(d["gates"], ["security-review"])
        with self.assertRaisesRegex(ValueError, "Override refused: route bugfix.*missing reproduce"): self.route("bug-fix", ["backend"], override="backend")
        with self.assertRaisesRegex(ValueError, "does not exist"): self.route("new-feature", ["backend"], override="nope")
        lean = {**self.wfs, "lean": [{"id": "build", "type": "agent", "agent": "dev", "repo": "backend"}, {"id": "ok", "type": "approval", "dependsOn": ["build"]},
                                      {"id": "ok2", "type": "approval", "dependsOn": ["ok"]}]}
        with self.assertRaisesRegex(ValueError, "Cannot enforce gate security-review on workflow 'lean'"):
            decide(self.policy, "new-feature", ["backend"], spec(), ["security"], lean, "lean", VERIFIED)

    def test_bad_inputs(self):
        with self.assertRaisesRegex(ValueError, "Unknown risk flags: sneaky"): self.route("new-feature", ["backend"], risks=["sneaky"])
        with self.assertRaisesRegex(ValueError, "No route for intent"): self.route("spec-only", ["backend"])
        with self.assertRaisesRegex(ValueError, "covers exactly no repositories"): self.route("new-feature", [])
        with self.assertRaisesRegex(ValueError, "Workflow does not cover: mobile"): self.route("bug-fix", ["mobile"])
        ok = {"routes": {"a": {"workflow": "x"}}, "intents": {"i": "a"}, "risks": {"uncertain": {}}}
        validate_policy(ok)
        for bad in ({**ok, "routes": {}}, {**ok, "intents": {"i": "b"}}, {**ok, "risks": {"security": {}}},
                    {**ok, "risks": {"uncertain": {"gates": ["nope"]}}}, {**ok, "gates": {"g": {"type": "agent", "after": ["x"]}}}):
            with self.assertRaises(ValueError): validate_policy(bad)

class PruneAndBaselineTests(unittest.TestCase):
    def test_prune_matches_v1_frontend_workflow(self):
        feature = validate_workflow(load_yaml(ROOT / "workflows/feature.yaml"))
        frontend = validate_workflow(load_yaml(ROOT / "workflows/frontend.yaml"))
        shape = lambda st: [(s["id"], s["type"], s.get("repo"), s.get("dependsOn", [])) for s in st]
        self.assertEqual(shape(prune(feature, ["frontend"])), shape(frontend))
        self.assertEqual(prune(feature, ["backend", "frontend"]), feature)

    def test_prune_rewires_through_dropped_chains(self):
        st = [{"id": "a", "type": "approval"}, {"id": "x", "type": "agent", "agent": "d", "repo": "r1", "dependsOn": ["a"]},
              {"id": "y", "type": "command", "repo": "r1", "check": "t", "dependsOn": ["x"]}, {"id": "z", "type": "agent", "agent": "d", "repo": "r2", "dependsOn": ["a"]},
              {"id": "q", "type": "agent", "agent": "qa", "dependsOn": ["y", "z"]}]
        self.assertEqual([(s["id"], s.get("dependsOn")) for s in prune(st, ["r2"])], [("a", None), ("z", ["a"]), ("q", ["z"])])

    def test_baseline_must_precede_implementation(self):
        impl = {"id": "impl", "type": "agent", "agent": "dev", "repo": "r"}
        for bad in ({"id": "b", "type": "command", "repo": "r", "check": "t", "baseline": True, "dependsOn": ["impl"]},
                    {"id": "b", "type": "approval", "baseline": True}):
            with self.assertRaisesRegex(ValueError, "Baseline stage b"): validate_workflow({"stages": [impl, bad]})

    def test_policy_and_workflow_files_validate(self):
        for p in [*(ROOT / "workflows").glob("*.yaml"), *(ROOT / "workflows/proposed").glob("*.yaml")]: self.assertTrue(validate_workflow(load_yaml(p)), p)
        validate_policy(load_yaml(POLICY))

    def test_spec_meta_old_and_new(self):
        self.assertEqual(spec_meta("<!-- factory: intent=refactor repos=frontend -->"), {"intent": "refactor", "repos": ["frontend"], "risks": []})
        self.assertEqual(spec_meta("<!-- factory: intent=bug-fix repos=a,b risks=security -->")["risks"], ["security"])

class RoutedRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.root = active_root(self.base)
        self.repo = self.base / "backend"; (self.repo / "app/routes").mkdir(parents=True)
        for args in (("init",), ("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid")): git(self.repo, *args)
        (self.repo / "app.py").write_text("print('ok')\n"); (self.repo / "app/routes/todos.py").write_text("from app import db\n")
        git(self.repo, "add", "."); git(self.repo, "commit", "-m", "fixture")
        self.cfg = self.base / "repos.yaml"
        self.cfg.write_text(yaml.safe_dump({"repositories": {"backend": {"path": str(self.repo), "checks": {"test": [sys.executable, "-c", "assert open('app.py').read().strip()"]}}}}))
        self.f = Factory(self.root, self.base / "state")
    def tearDown(self): self.f.close(); self.temp.cleanup()
    def done(self, run, *keys, evidence="evidence\nRisk flags: none"):
        for k in keys: self.f.claim(run, k, "agent"); r = self.f.finish(run, k, evidence, True, "agent")
        return r
    def start(self, intent, affected="- backend: `app/routes/todos.py`", risks=""):
        p = self.base / f"{intent}.md"; p.write_text(f"# R\n<!-- factory: intent={intent} repos=backend{' risks=' + risks if risks else ''} -->\n" + spec(affected))
        return self.f.start(None, p, self.cfg, switch=True)
    def work(self, run): return Path(self.f.status(run)["repos"]["backend"]["worktree"])

    def test_intake_routes_prunes_records_and_restarts_identically(self):
        r = self.f.intake("bug-fix", "Fix totals", ["backend"], spec(), config_file=self.cfg, tasks_dir=self.base / "tasks", risks=["shared-module"])
        st = self.f.status(r["run"])
        self.assertEqual((st["workflow"], st["routing"]["labels"]), ("bugfix", ["cross-module"]))
        self.assertEqual([s["id"] for s in st["stages"] if s["type"] == "approval"], ["contract-approval", "final-approval"]); self.assertNotIn("stages", st["routing"])
        self.assertFalse(any(s.get("repo") == "frontend" for s in st["stages"]))
        self.assertIn("routed", [e["event"] for e in st["events"]])
        self.assertIn("risks=shared-module", Path(r["spec"]).read_text(encoding="utf-8"))
        again = self.f.start(None, r["spec"], self.cfg, switch=True)
        self.assertEqual([s["id"] for s in self.f.status(again)["stages"]], [s["id"] for s in st["stages"]])

    def test_refactor_baseline_is_bound_to_the_base_revision(self):
        run = self.start("refactor")
        self.assertEqual([s["id"] for s in self.f.status(run)["stages"]],
                         ["validate", "impact", "plan", "contract-approval", "baseline-backend-tests", "backend", "backend-tests", "integration", "review", "final-approval"])
        self.done(run, "validate", "impact", "plan"); self.f.approve(run, "contract-approval", "ok")
        with self.assertRaises(ValueError): self.f.claim(run, "backend", "agent")  # baseline first
        (self.work(run) / "app.py").write_text("print('early edit')\n")
        b = self.f.command(run, "baseline-backend-tests")
        self.assertEqual(b["status"], "failed"); self.assertIn("must run on the unchanged base revision", b["output"])
        git(self.work(run), "checkout", "--", "app.py"); self.f.retry(run, "baseline-backend-tests")
        b = self.f.command(run, "baseline-backend-tests")
        base = self.f.status(run)["repos"]["backend"]["base"]
        self.assertEqual(b["status"], "completed"); self.assertIn(f"Baseline revision: backend@{base} (clean)", b["output"])
        self.assertEqual(b["fingerprints"], '{"base:backend": "%s"}' % base)
        self.done(run, "backend")
        (self.work(run) / "app.py").write_text("print('refactored')\n")
        self.assertEqual(self.f.command(run, "backend-tests")["status"], "completed")
        self.done(run, "integration", "review")
        self.f.approve(run, "final-approval", "ok")  # baseline evidence never goes stale against the new diff
        self.assertEqual(self.f.status(run)["status"], "completed")

    def test_impact_evidence_must_classify_risk(self):
        run = self.start("new-feature")
        self.done(run, "validate")
        for evidence, msg in (("analysis only", "lacks a 'Risk flags:' line"), ("x\nRisk flags: uncertain", "investigate further"),
                              ("x\nRisk flags: security", "not gated for: security"), ("x\nRisk flags: made-up", "unknown risk flags")):
            with self.subTest(msg=msg):
                r = self.done(run, "impact", evidence=evidence)
                self.assertEqual(r["status"], "failed"); self.assertIn(msg, r["output"])
                if r["attempt"] < 3: self.f.retry(run, "impact")
                else: break
        run = self.start("new-feature", risks="security")
        self.done(run, "validate")
        self.assertEqual(self.done(run, "impact", evidence="x\n**Risk flags:** security")["status"], "completed")
        # Regression: shared-module needs only impact-approval, which a security run already has.
        run = self.start("new-feature", risks="security")
        self.done(run, "validate")
        self.assertEqual(self.done(run, "impact", evidence="x\nRisk flags: security, shared-module")["status"], "completed")
        run = self.start("new-feature", risks="shared-module")
        self.done(run, "validate")
        self.assertIn("not gated for: security", self.done(run, "impact", evidence="x\nRisk flags: security, shared-module")["output"])

    def test_schema_run_needs_a_registered_local_test_database(self):
        with self.assertRaisesRegex(ValueError, "needs a registered local test database for backend: no database block"):
            self.start("new-feature", "- `app/routes/todos.py`\n- `db/schema.sql`")
        self.assertEqual(self.f.runs(), [])

    def test_unverifiable_paths_add_investigation_gate(self):
        run = self.start("new-feature", "- somewhere in the backend")
        st = self.f.status(run)
        self.assertEqual(st["routing"]["labels"], ["needs-investigation"]); self.assertNotIn("impact-approval", [s["id"] for s in st["stages"]])

    def test_override_and_legacy_without_policy(self):
        p = self.base / "s.md"; p.write_text("# R\n<!-- factory: intent=bug-fix repos=backend -->\n" + spec())
        with self.assertRaisesRegex(ValueError, "Override refused"): self.f.start("backend", p, self.cfg)
        self.assertEqual(self.f.runs(), [])
        (self.root / "policies/routing.yaml").unlink()
        d = self.f.plan_route("new-feature", ["backend"], spec())
        self.assertEqual((d["route"], d["workflow"]), (None, "backend"))

if __name__ == "__main__":
    unittest.main()

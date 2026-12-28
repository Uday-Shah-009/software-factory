import tempfile, unittest, subprocess, sys, json
from pathlib import Path
from factory.core import Factory, NeedsSelection, NeedsStage, validate_workflow, ROOT, route, spec_problems
import yaml

def git(path,*args):
    return subprocess.check_output(["git","-C",str(path),*args],stderr=subprocess.STDOUT,text=True).strip()

class WorkflowTests(unittest.TestCase):
    def test_cycles_and_unknown_dependencies(self):
        for dep in ("a","missing"):
            with self.assertRaises(ValueError):
                validate_workflow({"stages":[{"id":"a","type":"approval","dependsOn":[dep]}]})
    def test_bundled_workflows(self):
        for path in (ROOT/"workflows").glob("*.yaml"):
            self.assertTrue(validate_workflow(yaml.safe_load(path.read_text())))

class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.base=Path(self.temp.name)
        self.repo=self.base/"backend"
        self.repo.mkdir()
        git(self.repo,"init")
        git(self.repo,"config","user.name","Test")
        git(self.repo,"config","user.email","test@example.invalid")
        (self.repo/"app.py").write_text("print('ok')\n")
        git(self.repo,"add",".");git(self.repo,"commit","-m","fixture")
        self.spec=self.base/"spec.md";self.spec.write_text("# Feature\nAdd a test")
        self.cfg=self.base/"repos.yaml"
        self.cfg.write_text(yaml.safe_dump({"repositories":{"backend":{"path":str(self.repo),"checks":{"test":[sys.executable,"-c","assert open('app.py').read().strip()"]}}}}))
        self.f=Factory(ROOT,self.base/"state")
        self.id=self.f.create("backend",self.spec,self.cfg)
    def tearDown(self):
        self.f.close();self.temp.cleanup()
    def agent(self,key,pass_=True):
        self.f.claim(self.id,key,"agent")
        return self.f.finish(self.id,key,"fixture evidence",pass_,"agent",self.f._stage(self.id,key)["attempt"])
    def plan(self):
        for s in ["validate","impact","plan"]: self.agent(s)
        self.f.approve(self.id,"approve-plan","Reviewed by test operator")
    def test_dependency_approval_and_run(self):
        with self.assertRaises(ValueError): self.f.claim(self.id,"implement","agent")
        self.plan()
        with self.assertRaises(ValueError): self.f.claim(self.id,"tests","agent")
        self.agent("implement")
        self.assertEqual(self.f.command(self.id,"tests")["status"],"completed")
        self.agent("review")
        self.f.approve(self.id,"approve-result","Reviewed")
        self.assertEqual(self.f.status(self.id)["status"],"completed")
        self.assertEqual(git(self.repo,"status","--porcelain"),"")
    def test_protected_path_fails(self):
        self.plan()
        work=Path(self.f.status(self.id)["repos"]["backend"]["worktree"])
        (work/".github").mkdir()
        (work/".github"/"foo").write_text("should not be permitted")
        self.assertEqual(self.agent("implement")["status"],"failed")
        self.assertEqual(self.f.status(self.id)["status"],"blocked")
        (work/".github"/"foo").unlink()
        self.f.retry(self.id,"implement")
        self.assertEqual(self.agent("implement")["status"],"completed")
    def test_rework_invalidates(self):
        self.plan();self.agent("implement");self.f.command(self.id,"tests");self.agent("review")
        self.f.reopen(self.id,"implement","Fix reviewer finding")
        states={s["id"]:s["status"] for s in self.f.status(self.id)["stages"]}
        self.assertEqual(states["implement"],"ready")
        self.assertEqual(states["review"],"pending")
        self.assertEqual(states["approve-result"],"pending")
    def test_retry_limit_and_persistence(self):
        for i in range(3):
            self.agent("validate",False)
            if i!=2:self.f.retry(self.id,"validate")
        with self.assertRaises(ValueError):self.f.retry(self.id,"validate")
        other=Factory(ROOT,self.base/"state")
        try: self.assertEqual(other.status(self.id)["stages"][0]["attempt"],3)
        finally: other.close()
    def test_stale_review_rejected(self):
        self.plan();self.agent("implement");self.f.command(self.id,"tests");self.agent("review")
        work=Path(self.f.status(self.id)["repos"]["backend"]["worktree"])
        (work/"app.py").write_text("print('changed after review')")
        with self.assertRaisesRegex(ValueError,"Stale evidence"):
            self.f.approve(self.id,"approve-result","Reviewed")
    def test_abandon(self):
        self.f.claim(self.id,"validate","agent")
        self.f.abandon(self.id,"validate","Operator stopped session")
        self.f.retry(self.id,"validate")
        self.assertEqual(self.agent("validate")["attempt"],2)
    def test_real_command_failure(self):
        self.plan()
        work=Path(self.f.status(self.id)["repos"]["backend"]["worktree"])
        (work/"app.py").write_text("")
        self.agent("implement")
        self.assertEqual(self.f.command(self.id,"tests")["status"],"failed")

class RepairTests(EngineTests):
    def cls(self,**kw):
        return {"category":"implementation-bug","responsible_stage":"implement","evidence":"tests exit=1: app.py is empty",
                "affected_files":["backend:app.py"],"correction":"Restore the module body","human_decision":False,**kw}
    def work(self):
        return Path(self.f.status(self.id)["repos"]["backend"]["worktree"])
    def failing_tests(self):
        self.plan();(self.work()/"app.py").write_text("");self.agent("implement")
        self.assertEqual(self.f.command(self.id,"tests")["status"],"failed")
    def states(self):
        return {s["id"]:s for s in self.f.status(self.id)["stages"]}
    def set_policy(self,policy):
        c=json.loads(self.f.db.execute("SELECT config FROM runs WHERE id=?",(self.id,)).fetchone()["config"])
        if policy is None: c.pop("failure_policy",None)
        else: c["failure_policy"]=policy
        with self.f.db: self.f.db.execute("UPDATE runs SET config=? WHERE id=?",(json.dumps(c),self.id))
    # Inherited engine tests already ran once; don't rerun them in this class.
    test_dependency_approval_and_run=test_protected_path_fails=test_rework_invalidates=test_retry_limit_and_persistence=None
    test_stale_review_rejected=test_abandon=test_real_command_failure=None

    def test_auto_repair_recovers_and_records_outcome(self):
        self.failing_tests()
        r=self.f.repair(self.id,"tests",self.cls())
        self.assertEqual((r["action"],r["target"],r["round"]),("reopened","implement",1))
        s=self.states()
        self.assertEqual((s["implement"]["status"],s["tests"]["status"],s["review"]["status"]),("ready","pending","pending"))
        (self.work()/"app.py").write_text("print('fixed')\n");self.agent("implement")
        self.assertEqual(self.f.command(self.id,"tests")["status"],"completed")
        st=self.f.status(self.id)
        self.assertEqual(st["repairs"][-1]["outcome"],"completed")
        self.assertIn("auto-repair",[e["event"] for e in st["events"]])

    def test_two_round_limit_then_pause(self):
        self.failing_tests()
        for n in (1,2):
            self.assertEqual(self.f.repair(self.id,"tests",self.cls())["round"],n)
            self.agent("implement")
            self.assertEqual(self.f.command(self.id,"tests")["status"],"failed")
        r=self.f.repair(self.id,"tests",self.cls())
        self.assertEqual(r["action"],"pause");self.assertIn("limit reached (2/2)",r["reason"])
        self.assertEqual(self.states()["tests"]["status"],"failed")
        self.assertEqual([x["outcome"] for x in self.f.status(self.id)["repairs"]],["failed","failed","needs-human"])

    def test_policy_rounds_and_disable(self):
        self.failing_tests()
        self.set_policy({"autoRepair":False,"maxRepairRounds":2})
        self.assertIn("disabled",self.f.repair(self.id,"tests",self.cls())["reason"])
        self.set_policy({"autoRepair":True,"maxRepairRounds":1})
        self.f.repair(self.id,"tests",self.cls());self.agent("implement");self.f.command(self.id,"tests")
        self.assertIn("(1/1)",self.f.repair(self.id,"tests",self.cls())["reason"])

    def test_forbidden_repairs_pause_without_changes(self):
        self.failing_tests()
        forbidden=[dict(category="api-contract"),dict(category="database-schema"),dict(human_decision=True),
                   dict(responsible_stage="review"),dict(responsible_stage="validate"),dict(responsible_stage="missing"),
                   dict(affected_files=["backend:.github/workflows/ci.yml"])]
        for kw in forbidden:
            with self.subTest(**{k:str(v) for k,v in kw.items()}):
                self.assertEqual(self.f.repair(self.id,"tests",self.cls(**kw))["action"],"pause")
        s=self.states()
        self.assertEqual((s["tests"]["status"],s["implement"]["status"]),("failed","completed"))
        self.assertEqual({r["decision"] for r in self.f.status(self.id)["repairs"]},{"escalated"})
        for bad in ({**self.cls(),"category":"flaky"},{k:v for k,v in self.cls().items() if k!="evidence"},{**self.cls(),"correction":" "}):
            with self.assertRaises(ValueError): self.f.repair(self.id,"tests",bad)
        with self.assertRaises(ValueError): self.f.repair(self.id,"implement",self.cls())

    def test_repair_invalidates_downstream_evidence(self):
        self.plan();self.agent("implement");self.f.command(self.id,"tests");self.agent("review",False)
        self.assertNotEqual(self.states()["tests"]["fingerprints"],"{}")
        r=self.f.repair(self.id,"review",self.cls(evidence="reviewer: missing input check"))
        self.assertEqual(r["invalidated"],["approve-result","implement","review","tests"])
        s=self.states()
        self.assertEqual((s["tests"]["status"],s["tests"]["output"],s["tests"]["fingerprints"]),("pending","","{}"))
        self.assertEqual((s["review"]["status"],s["approve-result"]["status"],s["approve-plan"]["status"]),("pending","pending","completed"))

    def test_repair_cannot_weaken_tests(self):
        self.plan();(self.work()/"tests").mkdir()
        (self.work()/"tests"/"test_app.py").write_text("def test_a():\n    assert 1\n    assert 2\n")
        (self.work()/"app.py").write_text("");self.agent("implement");self.f.command(self.id,"tests")
        self.f.repair(self.id,"tests",self.cls(category="test-defect"))
        (self.work()/"tests"/"test_app.py").write_text("import pytest\n@pytest.mark.skip\ndef test_a():\n    assert 1\n")
        (self.work()/"app.py").write_text("print('fixed')\n")
        r=self.agent("implement")
        self.assertEqual(r["status"],"failed");self.assertIn("Repair weakened tests: assertions 2->1, skip/only markers 0->1",r["output"])

    def test_target_must_be_upstream_in_dag(self):
        root=self.base/"root"
        (root/"workflows").mkdir(parents=True);(root/".claude/agents").mkdir(parents=True);(root/"policies").mkdir()
        (root/".claude/agents/dev.md").write_text("dev");(root/"policies/default.yaml").write_text("blocked_paths: []\n")
        (root/"workflows/split.yaml").write_text(yaml.safe_dump({"stages":[
            {"id":"impl-a","type":"agent","agent":"dev","repo":"backend"},{"id":"impl-b","type":"agent","agent":"dev","repo":"backend"},
            {"id":"tests-a","type":"command","repo":"backend","check":"test","dependsOn":["impl-a"]}]}))
        f=Factory(root,self.base/"state2")
        try:
            run=f.create("split",self.spec,self.cfg)
            for k in ("impl-a","impl-b"): f.claim(run,k,"agent");f.finish(run,k,"evidence",True,"agent")
            (Path(f.status(run)["repos"]["backend"]["worktree"])/"app.py").write_text("")
            self.assertEqual(f.command(run,"tests-a")["status"],"failed")
            r=f.repair(run,"tests-a",self.cls(responsible_stage="impl-b"))
            self.assertEqual(r["action"],"pause");self.assertIn("not upstream",r["reason"])
            self.assertEqual(f.repair(run,"tests-a",self.cls(responsible_stage="impl-a"))["invalidated"],["impl-a","tests-a"])
        finally: f.close()

    def test_policy_validation_and_legacy_runs(self):
        base={"stages":[{"id":"a","type":"approval"}]}
        for bad in ({"maxRepairRounds":3},{"autoRepair":"yes"},{"maxRepairRounds":True},{"other":1},[]):
            with self.assertRaises(ValueError): validate_workflow({**base,"failurePolicy":bad})
        self.assertTrue(validate_workflow({**base,"failurePolicy":{"maxRepairRounds":0}}))
        self.set_policy(None)  # run created before failure policies existed
        self.assertEqual(self.f.status(self.id)["failure_policy"],{"autoRepair":True,"maxRepairRounds":2})
        self.failing_tests()
        self.assertEqual(self.f.repair(self.id,"tests",self.cls())["action"],"reopened")

class OperatorTests(unittest.TestCase):
    """Active run, resolution and checkpoint-bound approvals (no run ids from the operator)."""
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.base=Path(self.temp.name)
        self.repo=self.base/"backend";self.repo.mkdir()
        for args in (("init",),("config","user.name","Test"),("config","user.email","test@example.invalid")): git(self.repo,*args)
        (self.repo/"app.py").write_text("print('ok')\n");git(self.repo,"add",".");git(self.repo,"commit","-m","fixture")
        self.cfg=self.base/"repos.yaml"
        self.cfg.write_text(yaml.safe_dump({"repositories":{"backend":{"path":str(self.repo),"checks":{"test":[sys.executable,"-c","assert open('app.py').read().strip()"]}}}}))
        self.f=Factory(ROOT,self.base/"state")
    def tearDown(self):
        self.f.close();self.temp.cleanup()
    def spec(self,text):
        p=self.base/(str(abs(hash(text)))+".md");p.write_text(text);return p
    def legacy(self,text):
        return self.f.create("backend",self.spec(text),self.cfg)  # old entry point: never selects
    def to_plan_approval(self,run):
        for s in ("validate","impact","plan"):
            self.f.claim(run,s,"agent");self.f.finish(run,s,"evidence",True,"agent")
    def finish_run(self,run):
        self.to_plan_approval(run);self.f.approve(run,"approve-plan","ok")
        self.f.claim(run,"implement","agent");self.f.finish(run,"implement","evidence",True,"agent")
        self.f.command(run,"tests");self.f.claim(run,"review","agent");self.f.finish(run,"review","evidence",True,"agent")
        self.f.approve(run,"approve-result","ok")

    def test_start_selects_and_selection_persists(self):
        run=self.f.start("backend",self.spec("# Billing export\nbody"),self.cfg)
        self.assertEqual(self.f.selected(),run)
        st=self.f.status(run);self.assertEqual((st["title"],st["selected"]),("Billing export",True))
        other=Factory(ROOT,self.base/"state")  # a new session
        try: self.assertEqual(other.resolve("status")["id"],run)
        finally: other.close()

    def test_single_eligible_run_is_selected(self):
        run=self.legacy("# Only feature")
        self.assertIsNone(self.f.selected())
        self.assertEqual(self.f.resolve("resume")["id"],run);self.assertEqual(self.f.selected(),run)

    def test_multiple_runs_need_a_choice(self):
        self.legacy("# Alpha");self.legacy("# Beta")
        with self.assertRaises(NeedsSelection) as e: self.f.resolve("status")
        self.assertEqual(sorted(r["title"] for r in e.exception.choices),["Alpha","Beta"])
        self.assertIsNone(self.f.selected())

    def test_none_eligible_explains(self):
        with self.assertRaisesRegex(ValueError,"no features yet"): self.f.resolve("status")
        self.legacy("# Alpha")
        with self.assertRaisesRegex(ValueError,"'Alpha' has no checkpoint waiting"): self.f.resolve("approve")

    def test_switch_by_number_title_and_id(self):
        a=self.legacy("# Alpha export");b=self.legacy("# Beta import")
        order=[r["id"] for r in self.f.runs()]
        self.assertEqual(self.f.select(str(order.index(a)+1))["id"],a)
        self.assertEqual(self.f.select("beta")["id"],b)
        self.assertEqual(self.f.select(a)["id"],a)
        with self.assertRaises(NeedsSelection): self.f.select("port")  # matches both titles
        with self.assertRaisesRegex(ValueError,"No feature matches"): self.f.select("gamma")
        self.assertEqual(self.f.selected(),a)
        self.assertIn("selected",[e["event"] for e in self.f.status(a)["events"]])

    def test_ineligible_selected_run_never_switches(self):
        a=self.legacy("# Alpha");b=self.legacy("# Beta");self.to_plan_approval(b)
        self.f.select(a)
        with self.assertRaisesRegex(ValueError,"Selected feature 'Alpha' has no checkpoint"): self.f.resolve("approve")
        self.assertEqual(self.f.selected(),a)

    def test_completed_selected_run(self):
        run=self.f.start("backend",self.spec("# Done feature"),self.cfg);self.finish_run(run)
        self.assertEqual(self.f.status(run)["pending_action"],"Done")
        for op in ("resume","pause","approve"):
            with self.assertRaisesRegex(ValueError,"Selected feature 'Done feature'"): self.f.resolve(op)
        self.assertEqual(self.f.resolve("status")["id"],run)

    def test_pause_blocks_new_stages_until_resume(self):
        run=self.f.start("backend",self.spec("# Pausable"),self.cfg)
        self.f.pause(run)
        st=self.f.status(run);self.assertEqual((st["status"],st["pending_action"]),("paused","Paused"))
        with self.assertRaisesRegex(ValueError,"paused"): self.f.claim(run,"validate","agent")
        with self.assertRaisesRegex(ValueError,"already paused"): self.f.pause(run)
        self.f.resume(run);self.assertEqual(self.f.claim(run,"validate","agent")["status"],"running")
        self.f.pause(run)  # pausing during a running stage lets it finish
        self.assertEqual(self.f.status(run)["pending_action"],"Pausing after validate finishes")
        self.assertEqual(self.f.finish(run,"validate","evidence",True,"agent")["status"],"completed")

    def test_approval_resolves_the_presented_checkpoint(self):
        run=self.f.start("backend",self.spec("# Checkpoints"),self.cfg);self.to_plan_approval(run)
        with self.assertRaisesRegex(ValueError,"has not been presented"): self.f.decide(run,"approve","ok")
        cp=self.f.checkpoint(run)
        self.assertEqual((cp["title"],cp["stage"]),("Checkpoints","approve-plan"))
        with self.assertRaisesRegex(ValueError,"does not match"): self.f.decide(run,"approve","ok",token="000000000000")
        states={s["id"]:s["status"] for s in self.f.decide(run,"approve","ok",token=cp["token"])["stages"]}
        self.assertEqual((states["approve-plan"],states["approve-result"]),("completed","pending"))
        with self.assertRaisesRegex(ValueError,"no checkpoint waiting"): self.f.decide(run,"approve","ok")  # an earlier approval is not a new one

    def test_stale_approval_rejected(self):
        run=self.f.start("backend",self.spec("# Stale"),self.cfg);self.finish_run(run)
        self.f.reopen(run,"review","re-review")
        a=self.f.claim(run,"review","agent")["attempt"];self.f.finish(run,"review","evidence",True,"agent",a)
        self.f.checkpoint(run)
        (Path(self.f.status(run)["repos"]["backend"]["worktree"])/"app.py").write_text("print('changed after presentation')\n")
        with self.assertRaisesRegex(ValueError,"Stale checkpoint"): self.f.decide(run,"approve","ok")
        self.assertEqual({s["id"]:s["status"] for s in self.f.status(run)["stages"]}["approve-result"],"ready")

    def test_stale_when_evidence_changes(self):
        a=self.f.start("backend",self.spec("# Evidence"),self.cfg);self.to_plan_approval(a)
        self.f.checkpoint(a)
        self.f.db.execute("UPDATE stages SET output='different evidence' WHERE run_id=? AND id='plan'",(a,));self.f.db.commit()
        with self.assertRaisesRegex(ValueError,"Stale checkpoint"): self.f.decide(a,"approve","ok")

    def test_reject_records_feedback_and_blocks(self):
        run=self.f.start("backend",self.spec("# Rejectable"),self.cfg);self.to_plan_approval(run)
        self.f.checkpoint(run)
        with self.assertRaisesRegex(ValueError,"feedback"): self.f.decide(run,"reject"," ")
        st=self.f.decide(run,"reject","Plan misses the export format")
        self.assertEqual(st["status"],"blocked")
        plan={s["id"]:s for s in st["stages"]}["approve-plan"]
        self.assertEqual((plan["status"],plan["output"]),("failed","Rejected by operator: Plan misses the export format"))
        self.assertIn("human-rejected",[e["event"] for e in st["events"]])

    def test_legacy_runs_and_cli_compat(self):
        run=self.legacy("No heading line\nmore")  # created through the old entry point
        st=self.f.status(run)
        self.assertEqual((st["title"],st["selected"],st["paused"]),("No heading line",False,False))
        self.to_plan_approval(run)
        self.assertEqual(self.f.approve(run,"approve-plan","legacy id-based approval")["status"],"completed")

    def test_operator_reopen_lists_then_reopens_with_rejection_feedback(self):
        run=self.f.start("backend",self.spec("# Reopenable"),self.cfg)
        self.assertEqual(route("reopen implement fix it")["command"],"reopen")
        self.assertIn("no completed agent stage",self.f.ineligible(self.f.status(run),"reopen"))
        self.finish_run_until_result(run)
        self.f.checkpoint(run);self.f.decide(run,"reject","Fix M1 overflow")
        with self.assertRaises(NeedsStage) as ctx: self.f.op_reopen(run)  # no stage: list, change nothing
        self.assertEqual([c["stage"] for c in ctx.exception.choices],["validate","impact","plan","implement","review"])
        self.assertEqual(ctx.exception.feedback,"Fix M1 overflow")
        self.assertEqual(self.f.status(run)["status"],"blocked")
        with self.assertRaisesRegex(ValueError,"not a reopenable stage"): self.f.op_reopen(run,"tests")
        out=self.f.op_reopen(run,"4")  # by list number; note defaults to the rejection feedback
        self.assertEqual((out["reopened"],out["note"]),("implement","Fix M1 overflow"))
        self.assertEqual(out["invalidated"],["approve-result","implement","review","tests"])
        st=self.f.status(run);by={s["id"]:s for s in st["stages"]}
        self.assertEqual((by["implement"]["status"],by["approve-result"]["status"],by["plan"]["status"]),("ready","pending","completed"))
        self.assertIn("operator-reopened",[e["event"] for e in st["events"]])
        self.assertIsNone(self.f.rejection(st))  # consumed: a later reopen needs its own note
    def test_operator_reopen_needs_note_without_rejection_and_refuses_while_running(self):
        run=self.f.start("backend",self.spec("# Rework"),self.cfg);self.to_plan_approval(run)
        with self.assertRaisesRegex(ValueError,"Say what to rework"): self.f.op_reopen(run,"plan")
        self.assertEqual(self.f.op_reopen(run,"plan","tighten the plan")["reopened"],"plan")
        self.f.claim(run,"plan","agent")
        self.assertIn("running",self.f.ineligible(self.f.status(run),"reopen"))
        with self.assertRaisesRegex(ValueError,"has a stage running"): self.f.resolve("reopen")
    def finish_run_until_result(self,run):
        self.to_plan_approval(run);self.f.approve(run,"approve-plan","ok")
        self.f.claim(run,"implement","agent");self.f.finish(run,"implement","evidence",True,"agent")
        self.f.command(run,"tests");self.f.claim(run,"review","agent");self.f.finish(run,"review","evidence",True,"agent")

DRAFT="""# ignored heading
## Objective
Let users export invoices.
## Functional requirements
- GET /exports returns CSV
## Affected components
- backend: app/routes.py
## Acceptance criteria
- [ ] CSV downloads
## Non-goals
- PDF
## Open questions
- None
"""

class IntakeTests(OperatorTests):
    # Reuses the operator fixture (temp state, backend-only registry); inherited operator tests are not rerun here.
    for _n in [n for n in dir(OperatorTests) if n.startswith("test_")]: locals()[_n]=None
    def setUp(self):
        super().setUp();self.tasks=self.base/"tasks"
    def intake(self,intent="new-feature",title="Invoice export",repos=("backend",),draft=DRAFT,**kw):
        return self.f.intake(intent,title,list(repos),draft,config_file=self.cfg,tasks_dir=self.tasks,**kw)

    def test_route_keeps_commands_and_detects_requests(self):
        for text,cmd in [("","status"),("status","status"),("list","list"),("resume","resume"),("pause","pause"),("switch 2","switch"),
                         ("approve looks good","approve"),("reject needs tests","reject"),("start tasks/x.md","start"),
                         ("contract approved ok","contract-approved"),("inbox","inbox"),("cancel not needed","cancel"),("30e9f6861a0d","legacy-run")]:
            with self.subTest(text=text): self.assertEqual(route(text).get("command"),cmd)
        for text in ("add dark mode","fix the login redirect bug","make GET /todos faster","Refactor schemas","contract renewal page"):
            with self.subTest(text=text): self.assertEqual(route(text),{"kind":"request","text":text})

    def test_spec_only_saves_without_starting(self):
        r=self.intake("spec-only",draft=DRAFT.replace("- None","- Which CSV delimiter?"))
        self.assertEqual((r["task_id"],r["started"],r["workflow"]),("SPEC-001",False,None))
        text=Path(r["spec"]).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# SPEC-001 — Invoice export\n<!-- factory: intent=spec-only repos=backend -->"))
        self.assertNotIn("ignored heading",text);self.assertEqual(r["open_questions"],["Which CSV delimiter?"])
        self.assertEqual((self.f.runs(),self.f.selected()),([],None))
        self.assertEqual(self.intake("spec-only",title="Second spec")["task_id"],"SPEC-002")

    def test_feature_request_starts_and_selects_run(self):
        r=self.intake("bug-fix",title="Export returns wrong totals")
        routed=(ROOT/"policies/routing.yaml").is_file()  # V2 routing sends bug fixes to the bugfix workflow
        self.assertEqual((r["task_id"],r["workflow"],r["started"]),("FIX-001","bugfix" if routed else "backend",True))
        st=self.f.status(self.f.selected())
        self.assertEqual((st["id"],st["title"],st["pending_action"]),(r["run"],"FIX-001 — Export returns wrong totals","Ready: validate"))

    def test_ambiguous_or_incomplete_specs_are_refused(self):
        with self.assertRaisesRegex(ValueError,"missing sections: acceptance criteria"): self.intake(draft=DRAFT.replace("## Acceptance criteria",""))
        with self.assertRaisesRegex(ValueError,"Resolve open questions.*Which CSV delimiter"): self.intake(draft=DRAFT.replace("- None","- Which CSV delimiter?"))
        with self.assertRaisesRegex(ValueError,"Unknown intent"): self.intake("feature")
        self.assertFalse(self.tasks.exists() and any(self.tasks.iterdir()));self.assertEqual(self.f.runs(),[])
        self.assertEqual(spec_problems(DRAFT),{"missing":[],"open_questions":[]})

    def test_workflow_selection_and_limits(self):
        # V1 repo-set selection (used when no policies/routing.yaml exists), on the three V1 workflows only.
        import shutil
        v1=self.base/"v1";(v1/"workflows").mkdir(parents=True)
        for n in ("backend","feature","frontend"): shutil.copy(ROOT/"workflows"/(n+".yaml"),v1/"workflows")
        legacy=Factory(v1,self.base/"state-v1")
        try:
            self.assertEqual(legacy.choose_workflow(["backend"]),"backend")
            self.assertEqual(legacy.choose_workflow(["frontend","backend"]),"feature")
            self.assertEqual(legacy.choose_workflow(["frontend"]),"frontend")  # workflows/frontend.yaml added 2026-12-26
            with self.assertRaisesRegex(ValueError,"No registered workflow covers exactly mobile"): legacy.choose_workflow(["mobile"])
        finally: legacy.close()
        with self.assertRaisesRegex(ValueError,"Unknown repositories: frontend"): self.intake(repos=("frontend",))
        with self.assertRaisesRegex(ValueError,"No registered workflow covers exactly no repositories"): self.intake(repos=())
        self.assertEqual(self.intake("spec-only",repos=())["task_id"],"SPEC-001")  # spec-only needs no workflow

    def test_never_overwrites_or_duplicates(self):
        self.tasks.mkdir();old=self.tasks/"FEAT-001-old.md";old.write_text("# FEAT-001 — Old thing\n")
        r=self.intake()
        self.assertEqual(r["task_id"],"FEAT-002");self.assertEqual(old.read_text(),"# FEAT-001 — Old thing\n")
        with self.assertRaisesRegex(ValueError,"already exists"): self.intake("spec-only",title="invoice EXPORT")
        with self.assertRaisesRegex(ValueError,"already exists"): self.intake(title="Old thing")

    def test_never_silently_switches_active_run(self):
        busy=self.f.start("backend",self.spec("# Busy feature"),self.cfg)
        with self.assertRaisesRegex(ValueError,"Selected feature 'Busy feature' is still active"): self.intake()
        self.assertEqual(self.f.selected(),busy);self.assertFalse(self.tasks.exists() and any(self.tasks.iterdir()))
        self.assertEqual(self.intake("spec-only")["started"],False);self.assertEqual(self.f.selected(),busy)
        with self.assertRaisesRegex(ValueError,"still active"): self.f.start("backend",self.spec("# Other"),self.cfg)
        r=self.intake(title="Confirmed switch",switch=True)
        self.assertEqual(self.f.selected(),r["run"])

    def test_saved_spec_starts_later_with_its_workflow(self):
        spec=self.intake("spec-only")["spec"]
        run=self.f.start(None,spec,self.cfg)
        self.assertEqual((self.f.status(run)["workflow"],self.f.selected()),("backend",run))

if __name__=="__main__":unittest.main()

"""V2 Phase 5 Part B: local commit preparation, human-approved commits, scoped push and pull request authorization,
CI status, no merge. GitHub is mocked (a fake `gh` runner); pushes go to a local bare repository."""
import json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
import yaml
from factory.core import Factory, ROOT
from factory.forges import Forge, detect
from factory.publish import Publisher
from tests.test_context import git, repo_with

class FakeGh:
    """Records every gh invocation; answers pr create / pr view / auth status like the real CLI would."""
    def __init__(self): self.calls = []
    def __call__(self, argv, cwd=None):
        self.calls.append(argv[1:])
        if argv[1:3] == ["pr", "create"]: return 0, "https://github.com/acme/backend/pull/7\n", ""
        if argv[1:3] == ["pr", "view"]:
            return 0, json.dumps({"number": 7, "url": "https://github.com/acme/backend/pull/7", "state": "OPEN", "isDraft": True, "reviewDecision": "REVIEW_REQUIRED",
                                  "statusCheckRollup": [{"name": "unit", "conclusion": "SUCCESS"}, {"name": "lint", "conclusion": "FAILURE"}, {"context": "ci/x", "state": "PENDING"}]}), ""
        if argv[1:3] == ["auth", "status"]: return 0, "Logged in to github.com account someone (keyring)\n", ""
        return 1, "", "unexpected gh call"

class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        root = self.root = self.base / "root"
        shutil.copytree(ROOT / ".claude/agents", root / ".claude/agents")
        (root / "workflows").mkdir(parents=True); shutil.copy(ROOT / "workflows/backend.yaml", root / "workflows")
        (root / "policies").mkdir()
        for name in ("default.yaml", "governance.yaml", "runtimes.yaml"): shutil.copy(ROOT / "policies" / name, root / "policies")
        self.remote = self.base / "remote.git"; subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True)
        repo = repo_with(self.base / "backend", {"app/main.py": "x = 1\n", "tests/test_a.py": "assert True\n"})
        git(repo, "branch", "-M", "main"); git(repo, "remote", "add", "origin", str(self.remote))
        self.cfg = self.base / "repos.yaml"
        self.cfg.write_text(yaml.safe_dump({"repositories": {"backend": {"path": str(repo), "base": "main", "forge": "github",
                                                                         "checks": {"test": [sys.executable, "-c", "print('ok')"]}}}}))
        spec = self.base / "spec.md"
        spec.write_text("# Totals endpoint\ntask: FEAT-009\n## Objective\nReturn totals.\n## Acceptance criteria\n- totals are summed\n## Affected components\n- `app/main.py`\n")
        self.f = Factory(root, self.base / "state")
        self.run = self.f.create("backend", spec, self.cfg)
        self.gh = FakeGh(); self.p = Publisher(self.f, self.gh)
    def tearDown(self):
        self.f.close(); self.temp.cleanup()
    def work(self):
        return Path(self.f.status(self.run)["repos"]["backend"]["worktree"])
    def complete(self):
        for s in ("validate", "impact", "plan"): self.f.claim(self.run, s, "agent"); self.f.finish(self.run, s, "PASS", True, "agent")
        self.f.approve(self.run, "approve-plan", "ok")
        self.f.claim(self.run, "implement", "agent"); (self.work() / "app/main.py").write_text("x = 2\n")
        self.f.finish(self.run, "implement", "changed main", True, "agent")
        self.f.command(self.run, "tests")
        self.f.claim(self.run, "review", "agent"); self.f.finish(self.run, "review", "Verdict: PASS, no findings", True, "agent")
        self.f.approve(self.run, "approve-result", "ok")
    def grant(self, operation, repo="backend", run=None):
        return self.f.authorize("remote-write", "test grant", 10, run or self.run, operation, repo)

class CommitTests(Base):
    def test_commit_needs_a_completed_run_and_the_presented_unchanged_change(self):
        with self.assertRaisesRegex(ValueError, "only a completed run"): self.p.prepare(self.run, "backend")
        self.complete()
        with self.assertRaisesRegex(ValueError, "No commit was prepared"): self.p.commit(self.run, "backend", "abc")
        shown = self.p.prepare(self.run, "backend")
        self.assertEqual(shown["files"], ["app/main.py"])
        msg = Path(shown["message_file"]).read_text(encoding="utf-8")
        for text in ("Totals endpoint (FEAT-009)", "## Acceptance criteria", "totals are summed", "tests: completed", "review (reviewer): completed", "## Repairs"):
            self.assertIn(text, msg)
        with self.assertRaisesRegex(ValueError, "stale or the token does not match"): self.p.commit(self.run, "backend", "000000000000")
        (self.work() / "app/main.py").write_text("x = 3\n")                       # changed after it was approved
        with self.assertRaisesRegex(ValueError, "changed after"): self.p.commit(self.run, "backend", shown["token"])
        (self.work() / "app/main.py").write_text("x = 2\n")
        done = self.p.commit(self.run, "backend", shown["token"])
        self.assertEqual(git(self.work(), "rev-parse", "HEAD"), done["sha"])
        self.assertEqual(git(self.work(), "log", "-1", "--format=%s"), "Totals endpoint (FEAT-009)")
        self.assertEqual(git(self.work(), "status", "--porcelain"), "")

class RemoteTests(Base):
    def setUp(self):
        super().setUp(); self.complete()
        self.p.commit(self.run, "backend", self.p.prepare(self.run, "backend")["token"])
        self.branch = self.f.status(self.run)["repos"]["backend"]["branch"]

    def test_push_needs_an_operator_grant_for_exactly_this_operation_repo_and_run(self):
        with self.assertRaisesRegex(ValueError, "Not authorized: push of backend"): self.p.push(self.run, "backend")
        self.f.authorize("remote-write", "hook-style, unscoped", 10, self.run)          # does not cover an engine push
        self.grant("pr-create")                                                       # wrong operation
        with self.assertRaisesRegex(ValueError, "Not authorized"): self.p.push(self.run, "backend")
        with self.assertRaisesRegex(ValueError, "not part of the selected run"): self.grant("push", repo="frontend")
        with self.assertRaisesRegex(ValueError, "--operation push"): self.f.authorize("migration", "x", 10, self.run, "push", "backend")
        self.grant("push")
        out = self.p.push(self.run, "backend")
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/" + self.branch), out["sha"])
        self.assertNotEqual(subprocess.run(["git", "-C", str(self.remote), "rev-parse", "--verify", "-q", "refs/heads/main"], capture_output=True).returncode, 0)  # base untouched
        with self.assertRaisesRegex(ValueError, "Not authorized"): self.p.push(self.run, "backend")   # a grant is used once
        used = self.f.db.execute("SELECT scope, used_for FROM grants WHERE used_at IS NOT NULL").fetchall()
        self.assertEqual([(r["scope"], r["used_for"]) for r in used], [("push:backend", f"git push origin {self.branch}:refs/heads/{self.branch}")])

    def test_pull_request_needs_a_push_and_its_own_grant_and_never_merges(self):
        with self.assertRaisesRegex(ValueError, "has not been pushed"): self.p.open_pr(self.run, "backend")
        self.grant("push"); self.p.push(self.run, "backend")
        with self.assertRaisesRegex(ValueError, "Not authorized: a pull request"): self.p.open_pr(self.run, "backend")
        self.assertEqual(self.gh.calls, [])                                           # refused before anything reached gh
        self.grant("pr-create")
        pr = self.p.open_pr(self.run, "backend")
        self.assertEqual((pr["number"], pr["draft"]), (7, True))
        create = self.gh.calls[-1]
        self.assertEqual(create[:2], ["pr", "create"]); self.assertIn("--draft", create)
        self.assertEqual(create[create.index("--base") + 1], "main"); self.assertEqual(create[create.index("--head") + 1], self.branch)
        body = Path(create[create.index("--body-file") + 1]).read_text(encoding="utf-8")
        self.assertIn("task FEAT-009", body); self.assertIn("totals are summed", body)
        with self.assertRaisesRegex(ValueError, "already exists"): self.p.open_pr(self.run, "backend")
        status = self.p.pr_status(self.run)[0]
        self.assertEqual(status["checks"]["passed"], 1); self.assertEqual(status["checks"]["failed"], 1); self.assertEqual(status["checks"]["pending"], 1)
        self.assertEqual(self.f.status(self.run)["pull_requests"][0]["checks"]["total"], 3)   # what the dashboard reads
        self.assertFalse(any("merge" in " ".join(c) for c in self.gh.calls))
        self.assertFalse(hasattr(Forge, "merge") or hasattr(Publisher, "merge"))

    def test_forge_detection(self):
        self.assertEqual(detect("git@github.com:acme/x.git"), "github")
        self.assertEqual(detect("https://github.com/acme/x"), "github")
        self.assertIsNone(detect("https://gitlab.example.com/acme/x"))

if __name__ == "__main__":
    unittest.main()

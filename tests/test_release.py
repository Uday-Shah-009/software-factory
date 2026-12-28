"""Release hardening (2.0.0-rc.1): budget precedence, guard hook installation over existing settings, version ordering."""
import json, shutil, sys, tempfile, unittest
from pathlib import Path
import yaml
from factory import governance as gv
from factory.adapters import claude_code
from factory.core import ROOT
from factory.install import parse
from tests.test_governance import Base

SHIPPED = {"budgets": {"agent_invocations": {"limit": 40, "enforcement": "hard"}, "tokens": {"limit": 1000, "enforcement": "advisory"}},
           "workflow_budgets": {"feature": {"agent_invocations": {"limit": 60}}, "backend": {"agent_invocations": {"limit": 50, "enforcement": "advisory"}}}}

def effective(local, workflow):
    return gv.budgets_for(gv.apply_local(json.loads(json.dumps(SHIPPED)), local), workflow)

class BudgetPrecedenceTests(unittest.TestCase):
    def test_shipped_defaults_alone(self):
        self.assertEqual(gv.budgets_for(SHIPPED, "feature")["agent_invocations"], {"limit": 60, "enforcement": "hard"})
        self.assertEqual(gv.budgets_for(SHIPPED, "bugfix")["agent_invocations"], {"limit": 40, "enforcement": "hard"})

    def test_explicit_project_hard_limit_is_not_raised_by_a_workflow_default(self):
        local = {"budgets": {"agent_invocations": {"limit": 30}}}
        self.assertEqual(effective(local, "feature")["agent_invocations"], {"limit": 30, "enforcement": "hard"})
        self.assertEqual(effective(local, "bugfix")["agent_invocations"]["limit"], 30)

    def test_workflow_default_cannot_soften_an_explicit_hard_limit(self):
        self.assertEqual(effective({"budgets": {"agent_invocations": {"limit": 30}}}, "backend")["agent_invocations"], {"limit": 30, "enforcement": "hard"})

    def test_stricter_workflow_default_is_preserved(self):
        self.assertEqual(effective({"budgets": {"agent_invocations": {"limit": 100}}}, "feature")["agent_invocations"]["limit"], 60)
        self.assertEqual(effective({"budgets": {"agent_invocations": {"limit": 100}}}, "bugfix")["agent_invocations"]["limit"], 100)

    def test_explicit_workflow_limit_is_used_as_written(self):
        local = {"budgets": {"agent_invocations": {"limit": 30}}, "workflow_budgets": {"feature": {"agent_invocations": {"limit": 45}}}}
        self.assertEqual(effective(local, "feature")["agent_invocations"]["limit"], 45)

    def test_advisory_project_value_is_not_a_ceiling(self):
        local = {"budgets": {"agent_invocations": {"limit": 30, "enforcement": "advisory"}}}
        self.assertEqual(effective(local, "feature")["agent_invocations"], {"limit": 60, "enforcement": "advisory"})

class RunBudgetTests(Base):
    """A run snapshots its budgets at creation; the developer's hard limit is enforced for that run."""
    def setUp(self):
        super().setUp()
        g = yaml.safe_load((self.root / "policies/governance.yaml").read_text())
        g["workflow_budgets"] = {"backend": {"agent_invocations": {"limit": 50}}}
        (self.root / "policies/governance.yaml").write_text(yaml.safe_dump(g))
        self.local({"agent_invocations": {"limit": 2}})
    def local(self, budgets):
        (self.root / "factory.local.yaml").write_text(yaml.safe_dump({"governance": {"budgets": budgets}}))

    def test_developer_hard_limit_is_enforced_and_snapshotted_per_run(self):
        run = self.run_()
        self.assertEqual(self.f._config(run)["governance"]["budgets"]["agent_invocations"], {"limit": 2, "enforcement": "hard"})
        self.done(run, "validate", "impact")
        with self.assertRaisesRegex(ValueError, "agent_invocations 2/2"): self.f.claim(run, "plan", "agent")
        self.local({"agent_invocations": {"limit": 10}})  # a later change applies to new runs only
        self.assertEqual(self.f._config(run)["governance"]["budgets"]["agent_invocations"]["limit"], 2)
        self.assertEqual(self.f._config(self.run_())["governance"]["budgets"]["agent_invocations"]["limit"], 10)

class HookInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        for d in ("agents", "skills", "hooks"): shutil.copytree(ROOT / ".claude" / d, self.root / ".claude" / d, ignore=shutil.ignore_patterns("__pycache__"))
        self.local, self.shared = self.root / ".claude/settings.local.json", self.root / ".claude/settings.json"
    def tearDown(self): self.temp.cleanup()
    def guard(self, cmd="old factory_guard.py"):
        return {"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]}

    def test_duplicates_in_one_file_are_collapsed_and_other_hooks_kept(self):
        other = {"matcher": "Write", "hooks": [{"type": "command", "command": "my-linter"}]}
        self.local.write_text(json.dumps({"env": {"A": "1"}, "hooks": {"PreToolUse": [self.guard(), other, self.guard("x factory_guard.py")], "Stop": [{"hooks": []}]}}))
        self.assertIn("1 duplicate(s) removed", claude_code.install(self.root, sys.executable))
        data = json.loads(self.local.read_text())
        self.assertEqual(data["env"], {"A": "1"}); self.assertEqual(data["hooks"]["Stop"], [{"hooks": []}])
        self.assertEqual(len(claude_code._guard_entries(data)), 1); self.assertIn(other, data["hooks"]["PreToolUse"])
        before = self.local.read_text()
        self.assertIn("already installed", claude_code.install(self.root, sys.executable)); self.assertEqual(self.local.read_text(), before)

    def test_guard_in_both_files_is_reported_and_shared_file_untouched(self):
        self.shared.write_text(json.dumps({"hooks": {"PreToolUse": [self.guard()]}})); shared = self.shared.read_text()
        self.local.write_text(json.dumps({"hooks": {"PreToolUse": [self.guard()]}}))
        out = claude_code.install(self.root, sys.executable)
        self.assertIn("updated in .claude/settings.local.json", out); self.assertIn("also in .claude/settings.json", out)
        self.assertEqual(self.shared.read_text(), shared)
        self.assertEqual(claude_code.hook_locations(self.root), [".claude/settings.local.json", ".claude/settings.json"])

    def test_invalid_settings_file_is_refused_and_not_overwritten(self):
        self.shared.write_text("{not json"); self.local.write_text(json.dumps({"permissions": {}}))
        with self.assertRaisesRegex(ValueError, "not a valid JSON object"): claude_code.install(self.root, sys.executable)
        self.assertEqual(self.shared.read_text(), "{not json"); self.assertEqual(json.loads(self.local.read_text()), {"permissions": {}})
        self.assertEqual(claude_code.hook_locations(self.root), [])

class VersionTests(unittest.TestCase):
    def test_prerelease_ordering(self):
        self.assertTrue(parse("1.0.0") < parse("2.0.0-rc.1") < parse("2.0.0-rc.2") < parse("2.0.0-rc.10") < parse("2.0.0") < parse("2.0.1"))
        self.assertEqual(parse("2.0.0+build.5"), parse("2.0.0")); self.assertIsNone(parse("two"))

class ApprovalGuardTests(unittest.TestCase):
    """factory-approvals (scope: agent): role agents cannot reach approval operations through the guarded interfaces;
    the operator's controller still can, even while stages run."""
    GOV = gv.load_governance(ROOT)
    WT = "/x/.factory/" + "worktrees/0123456789ab/app"
    BLOCKED = [".venv/Scripts/python.exe -m factory op approve --note ok", "python -m factory op reject --note no",
               "python3 -m factory op checkpoint", "python -m factory approve 0123456789ab final-approval --note x",
               "python -mfactory.__main__ op approve", "python -m factory memory approve 3 --note fine",
               "curl -s http://127.0.0.1:8000/api/session",
               "Invoke-RestMethod -Method Post http://localhost:8000/api/tasks/0123456789ab/checkpoint/decide -Body '{}'",
               "python -c \"import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/memory/4/approve')\""]
    ALLOWED = ["python -m factory op status", "curl -s http://127.0.0.1:8000/api/tasks", "python -m unittest discover -s backend",
               "git diff --stat", "node --test web/test/app.test.mjs"]

    def decide(self, command, agent=None, cwd="/home/dev/software-factory", running=False):
        logged = []
        tool = "PowerShell" if command.startswith("Invoke-") else "Bash"
        event = {"tool_name": tool, "tool_input": {"command": command}, "cwd": cwd, **({"agent_type": agent} if agent else {})}
        allow, reason = claude_code.guard(event, self.GOV, lambda c, cmd: False, logged.append, lambda: running)
        return allow, reason, logged

    def test_role_agents_are_blocked_from_approval_operations(self):
        for role in ("qa", "reviewer", "backend-developer"):
            for command in self.BLOCKED:
                with self.subTest(role=role, command=command):
                    allow, reason, logged = self.decide(command, agent=role)
                    self.assertFalse(allow); self.assertIn("factory-approvals", reason); self.assertEqual(logged[0]["decision"], "blocked")

    def test_commands_in_a_factory_worktree_are_blocked_without_an_agent_name(self):
        self.assertFalse(self.decide("python -m factory op approve", cwd=self.WT)[0])

    def test_operator_controller_approvals_keep_working_even_while_stages_run(self):
        for command in self.BLOCKED:
            with self.subTest(command=command): self.assertEqual(self.decide(command, running=True)[:2], (True, ""))

    def test_ordinary_agent_commands_are_not_affected(self):
        for command in self.ALLOWED:
            with self.subTest(command=command): self.assertTrue(self.decide(command, agent="qa")[0])

    def test_installed_hook_script_end_to_end(self):
        import os, subprocess
        with tempfile.TemporaryDirectory() as state:
            env = {**os.environ, "FACTORY_STATE": state}
            def hook(event):
                return subprocess.run([sys.executable, str(ROOT / ".claude/hooks/factory_guard.py")], input=json.dumps(event), text=True,
                                      capture_output=True, env=env, timeout=60)
            cmd = "python -m factory op approve --note ok"
            agent = hook({"tool_name": "Bash", "agent_type": "reviewer", "cwd": str(ROOT), "tool_input": {"command": cmd}})
            self.assertEqual(agent.returncode, 2); self.assertIn("factory-approvals", agent.stderr)
            operator = hook({"tool_name": "Bash", "cwd": str(ROOT), "tool_input": {"command": cmd}})
            self.assertEqual(operator.returncode, 0, operator.stderr)
            self.assertIn("factory-approvals", (Path(state) / "audit/commands.jsonl").read_text(encoding="utf-8"))

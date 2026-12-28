import json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
import yaml
from factory import graph
from factory.context import build
from factory.core import Factory, ROOT
from factory.memory import Memory

def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], stderr=subprocess.STDOUT, text=True).strip()

def repo_with(path, files):
    path.mkdir(parents=True)
    for args in (("init",), ("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid")): git(path, *args)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True); (path / name).write_text(text)
    git(path, "add", "-A"); git(path, "commit", "-m", "fixture")
    return path

class GraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.repo = repo_with(self.base / "r", {
            "app/__init__.py": "", "app/db.py": "import sqlalchemy\n", "app/models.py": "from .db import x\nfrom app import db\n",
            "app/routes.py": "from app.models import Todo\nimport os\nfrom fastapi import APIRouter\n",
            "src/api.js": "export const a = 1\n", "src/ui/index.jsx": "import x from '../api'\n",
            "src/App.jsx": "import { a } from './api.js'\nimport UI from './ui'\nimport React from 'react'\nimport { q } from '@tanstack/react-query/build'\nconst m = await import('./api')\n"})
    def tearDown(self): self.temp.cleanup()

    def test_python_and_js_resolution(self):
        g = graph.build(self.repo, "HEAD")
        self.assertEqual(g["imports"]["app/models.py"], ["app/__init__.py", "app/db.py"])
        self.assertEqual(g["imports"]["app/routes.py"], ["app/models.py"])
        self.assertEqual(g["external"]["app/routes.py"], ["fastapi", "os"])
        self.assertEqual(g["imports"]["src/App.jsx"], ["src/api.js", "src/ui/index.jsx"])
        self.assertEqual(g["external"]["src/App.jsx"], ["@tanstack/react-query", "react"])
        self.assertEqual(graph.neighbors(g, ["app/models.py"])["app/models.py"]["imported_by"], ["app/routes.py"])

    def test_reads_commits_not_the_working_tree_and_caches_by_commit(self):
        state = self.base / "state"
        g1 = graph.load(state, "r", self.repo)
        (self.repo / "app/routes.py").write_text("import app.db\n")  # uncommitted
        self.assertEqual(graph.load(state, "r", self.repo), g1)
        self.assertTrue((state / "graph" / f"r-{g1['commit']}.json").is_file())
        git(self.repo, "commit", "-am", "change")
        self.assertEqual(graph.load(state, "r", self.repo)["imports"]["app/routes.py"], ["app/db.py"])

    def test_match(self):
        g = graph.build(self.repo, "HEAD")
        self.assertEqual(graph.match(g, "app/db.py"), ["app/db.py"])
        self.assertEqual(graph.match(g, "D:\\work\\r\\app\\db.py"), ["app/db.py"])
        self.assertEqual(graph.match(g, "src/ui"), ["src/ui/index.jsx"])
        self.assertEqual(graph.match(g, "nowhere/x.py"), [])

class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        self.m = Memory(self.base / "root", self.base / "state")
    def tearDown(self): self.temp.cleanup()

    def test_promotion_needs_approval_of_the_presented_text(self):
        p = self.m.propose("Use argv lists for checks", "Never shell strings.", ["backend"], "run1/review", {"backend"})
        self.assertEqual(p["id"], "MEM-001"); self.assertEqual(self.m.for_repos(["backend"]), [])
        with self.assertRaisesRegex(ValueError, "has not been presented"): self.m.approve("MEM-001", "ok")
        shown = self.m.show("MEM-001")
        Path(shown["path"]).write_text(Path(shown["path"]).read_text() + "tampered\n")
        with self.assertRaisesRegex(ValueError, "changed since it was presented"): self.m.approve("MEM-001", "ok")
        self.m.show("MEM-001")
        with self.assertRaisesRegex(ValueError, "note is required"): self.m.approve("MEM-001", " ")
        r = self.m.approve("MEM-001", "Matches the README rule")
        self.assertIn("knowledge", r["path"]); self.assertEqual([e["id"] for e in self.m.for_repos(["backend"])], ["MEM-001"])
        self.assertEqual(self.m.for_repos(["frontend"]), [])
        self.assertEqual(self.m.list()["proposed"], [])
        log = [json.loads(l)["action"] for l in (self.base / "state/memory/log.jsonl").read_text().splitlines()]
        self.assertEqual(log, ["proposed", "approved"])

    def test_rejections_secrets_duplicates_and_scope(self):
        self.m.propose("Fact A", "body", [], "operator")
        self.m.show("MEM-001"); self.m.reject("MEM-001", "not true")
        self.assertEqual(self.m.propose("Fact B", "body", ["all"], "operator")["id"], "MEM-002")  # ids never reused
        with self.assertRaisesRegex(ValueError, "already exists"): self.m.propose("fact b", "x", [], "operator")
        for body in ("db at postgresql://app:hunter2@localhost/db", "password = hunter2", "-----BEGIN RSA PRIVATE KEY-----", "key sk-abcdefghijklmnopqrstuvwx"):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "credential or secret"): self.m.propose("Secret " + body[:5], body, [], "operator")
        with self.assertRaisesRegex(ValueError, "Unknown scope"): self.m.propose("Fact C", "x", ["mobile"], "operator", {"backend"})
        with self.assertRaisesRegex(ValueError, "Body must be"): self.m.propose("Fact D", "x" * 5000, [], "operator")

class ContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.base = Path(self.temp.name)
        root = self.base / "root"
        shutil.copytree(ROOT / ".claude/agents", root / ".claude/agents")
        (root / "workflows").mkdir(parents=True); shutil.copy(ROOT / "workflows/backend.yaml", root / "workflows")
        (root / "policies").mkdir(); shutil.copy(ROOT / "policies/default.yaml", root / "policies")
        (root / "knowledge").mkdir(); (root / "knowledge/project.md").write_text("# Project\nTodos live in app/routes.py.\n")
        self.repo = repo_with(self.base / "backend", {"app/routes.py": "from app import auth\n" + "x = 1\n" * 3000, "app/auth/tokens.py": "SECRET_LOGIC = 1\n",
                                                      ".env": "DATABASE_URL=postgresql://u:p@h/db\n", "app/__init__.py": ""})
        cfg = self.base / "repos.yaml"
        cfg.write_text(yaml.safe_dump({"repositories": {"backend": {"path": str(self.repo), "checks": {"test": [sys.executable, "-c", "print(1)"]}}}}))
        spec = self.base / "spec.md"
        spec.write_text("# Totals\n## Objective\nFix todos.\n## Affected components\n- `app/routes.py`\n- `app/auth/tokens.py`\n- `.env`\n## Acceptance criteria\n- ok\n" + "filler line\n" * 2000)
        self.f = Factory(root, self.base / "state")
        self.run = self.f.create("backend", spec, cfg)
        for s in ("validate", "impact"):
            self.f.claim(self.run, s, "agent"); self.f.finish(self.run, s, f"{s} evidence\n" + "detail\n" * 3000, True, "agent")
        m = Memory(root, self.base / "state")
        for title, scope in (("In scope", ["backend"]), ("Elsewhere", ["frontend"])):
            mid = m.propose(title, f"{title} body", scope, "test")["id"]; m.show(mid); m.approve(mid, "ok")
    def tearDown(self): self.f.close(); self.temp.cleanup()

    def test_bounded_deterministic_and_focused(self):
        for budget in (4000, 12000, 32000):
            with self.subTest(budget=budget):
                a = build(self.f, self.run, "plan", budget); b = build(self.f, self.run, "plan", budget)
                self.assertLessEqual(a["chars"], budget); self.assertEqual(a["sha256"], b["sha256"])
                self.assertEqual(Path(a["path"]).read_bytes().decode("utf-8"), open(a["path"], encoding="utf-8", newline="").read())
        text = Path(build(self.f, self.run, "plan")["path"]).read_text(encoding="utf-8")
        self.assertIn("impact evidence", text); self.assertLess(text.index("### impact"), text.index("### validate"))  # nearest first
        self.assertIn("In scope body", text); self.assertNotIn("Elsewhere body", text)
        self.assertIn("app/routes.py", text); self.assertNotIn("SECRET_LOGIC", text); self.assertNotIn("postgresql://", text)
        self.assertIn("protected path(s) omitted", text) if "No Affected" in text else self.assertNotIn("#### app/auth/tokens.py", text)

    def test_truncated_text_is_complete_in_sidecars(self):
        text = Path(build(self.f, self.run, "plan", 8000)["path"]).read_text(encoding="utf-8")
        side = self.f.state / "evidence" / self.run / "plan-context"  # the engine's resolved state path
        self.assertIn(str(side / "impact.md"), text)
        self.assertEqual((side / "impact.md").read_text(encoding="utf-8"), self.f._stage(self.run, "impact")["output"])
        with self.assertRaisesRegex(ValueError, "Budget must be"): build(self.f, self.run, "plan", 100)

class NeutralityTests(unittest.TestCase):
    def test_v2_modules_are_provider_neutral(self):
        for name in ("context", "memory", "graph", "routing"):
            src = (ROOT / "factory" / f"{name}.py").read_text(encoding="utf-8")
            for coupling in (".claude", "import anthropic", "claude_agent_sdk", "from anthropic"):
                self.assertNotIn(coupling, src, f"{name}: {coupling}")

if __name__ == "__main__":
    unittest.main()

"""Create the disposable demo project: a copy of examples/demo-app as its own Git repository under .factory/demo/
(local, gitignored), plus ready onboarding answers for it. Touches no other repository and needs no network.
Usage: python examples/create_demo.py"""
import json, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / ".factory" / "demo" / "demo-app"
ANSWERS = ROOT / ".factory" / "drafts" / "demo-onboarding.json"

def main():
    if DEMO.exists(): sys.exit(f"{DEMO} already exists: keep using it, or move it away to start over.")
    shutil.copytree(ROOT / "examples" / "demo-app", DEMO)
    git = lambda *a: subprocess.run(["git", "-C", str(DEMO), *a], check=True, capture_output=True)
    git("init", "-b", "main")
    git("add", ".")
    git("-c", "user.name=Factory Demo", "-c", "user.email=factory-demo@example.invalid", "commit", "-m", "Demo project")
    answers = {"project": {"name": "Demo todo", "description": "Disposable demo project", "architecture": "monorepo", "template": "monorepo"},
               "repositories": [{"name": "demo-app", "path": str(DEMO), "base": "main", "serves": ["backend", "frontend"],
                                 "checks": {"test-backend": [sys.executable, "-m", "unittest", "discover", "-s", "backend"],
                                            "test-frontend": ["node", "--test", "web/test/app.test.mjs"],
                                            "syntax": ["node", "--check", "web/app.mjs"]},
                                 "protected": ["backend/migrations/*"]}],
               "approvals": {"gates": ["impact-approval"]},
               "testing": {"gates": ["syntax"]}}
    ANSWERS.parent.mkdir(parents=True, exist_ok=True)
    ANSWERS.write_text(json.dumps(answers, indent=2) + "\n", encoding="utf-8")
    print(f"Created the demo repository at {DEMO}\nOnboarding answers: {ANSWERS}\n")
    print("Next, in Claude Code opened in this folder:\n  /factory setup   (say: use the demo answers in .factory/drafts/demo-onboarding.json)")
    print("Then ask for a change, for example:\n  /factory Add a priority (low, normal, high) to todo items and show it in the web list")

if __name__ == "__main__": main()

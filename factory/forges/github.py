"""GitHub through the official `gh` CLI and its existing login (`gh auth login`, done by the operator)."""
import json, shutil, subprocess
from . import Forge

def _run(argv, cwd=None):
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=120)
    return r.returncode, r.stdout, r.stderr

class GitHub(Forge):
    name = "github"
    def __init__(self, runner=None):
        self.run = runner or _run   # tests inject a fake runner; nothing here talks to GitHub directly
    def _gh(self, args, cwd=None):
        exe = shutil.which("gh") if self.run is _run else "gh"
        if not exe: raise ValueError("GitHub CLI (gh) not found; install it and run `gh auth login` yourself")
        code, out, err = self.run([exe, *args], cwd)
        if code != 0: raise ValueError(f"gh {args[0]} {args[1] if len(args) > 1 else ''} failed (exit {code}): {err.strip()[:400]}")
        return out
    def available(self):
        try: self._gh(["auth", "status"])   # output (account names, scopes) is deliberately not returned
        except ValueError as e: return False, str(e).split(":")[0]
        return True, "gh authenticated"
    def create_pr(self, worktree, base, head, title, body_file, draft=True):
        args = ["pr", "create", "--base", base, "--head", head, "--title", title, "--body-file", str(body_file)]
        out = self._gh(args + (["--draft"] if draft else []), worktree)
        url = out.strip().splitlines()[-1] if out.strip() else ""
        number = int(url.rstrip("/").rsplit("/", 1)[-1]) if url.rstrip("/").rsplit("/", 1)[-1].isdigit() else None
        if not number: raise ValueError("gh pr create did not return a pull request URL")
        return {"number": number, "url": url}
    def status(self, worktree, number):
        data = json.loads(self._gh(["pr", "view", str(number), "--json", "number,url,state,isDraft,reviewDecision,statusCheckRollup"], worktree))
        items = []
        for c in data.get("statusCheckRollup") or []:
            state = (c.get("conclusion") or c.get("state") or c.get("status") or "").upper()
            verdict = "passed" if state in ("SUCCESS", "NEUTRAL", "SKIPPED") else "failed" if state in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE") else "pending"
            items.append({"name": c.get("name") or c.get("context") or "check", "result": verdict})
        count = lambda v: sum(i["result"] == v for i in items)
        return {"number": data["number"], "url": data["url"], "state": data["state"], "draft": bool(data.get("isDraft")),
                "review": data.get("reviewDecision") or None,
                "checks": {"passed": count("passed"), "failed": count("failed"), "pending": count("pending"), "total": len(items), "items": items}}

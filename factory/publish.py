"""Publishing a completed run (V2 Phase 5): local commit preparation, human-approved commits, scoped and authorized
pushes and pull requests, and read-only CI status. Provider-neutral: Git does the commits and pushes, and a forge
integration (factory/forges) opens pull requests and reads their status. Nothing here merges."""
import hashlib, json, re
from pathlib import Path
from .core import git, now, title_of

OPERATIONS = ("push", "pr-create")

def _section(spec, name):
    m = re.search(rf"^##\s+{re.escape(name)}\s*$(.*?)(?=^##\s|\Z)", spec, re.M | re.S | re.I)
    return m.group(1).strip() if m else ""

def _first(text, n=3):
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
    return " ".join(lines[:n])[:400]

class Publisher:
    def __init__(self, factory, forge_runner=None):
        self.f, self.runner = factory, forge_runner

    def _repo(self, run, repo):
        st = self.f.status(run)
        if repo not in st["repos"]: raise ValueError(f"Repository {repo} is not part of this run")
        return st, st["repos"][repo]

    def summary(self, run, repo):
        """What the commit message and pull request say: spec references and recorded evidence, nothing invented."""
        st, r = self._repo(run, repo)
        meta = re.search(r"^task:\s*(\S+)", st["spec"], re.M)
        relevant = lambda s: s.get("repo") in (None, repo)
        tests = [{"stage": s["id"], "status": s["status"], "attempt": s["attempt"],
                  "result": (s["output"].splitlines() or [""])[0][:120]} for s in st["stages"] if s["type"] == "command" and s.get("repo") == repo]
        reviews = [{"stage": s["id"], "agent": s["agent"], "status": s["status"], "verdict": _first(s["output"], 1)[:200]}
                   for s in st["stages"] if s["type"] == "agent" and s.get("agent") in ("reviewer", "qa") and relevant(s)]
        approvals = [{"stage": s["id"], "status": s["status"], "note": s["output"][:200]} for s in st["stages"] if s["type"] == "approval"]
        repairs = [{"stage": x["stage"], "round": x["round"], "target": x["target"], "category": x["category"], "decision": x["decision"], "outcome": x["outcome"]} for x in st["repairs"]]
        return {"title": st["title"], "task": meta.group(1) if meta else None, "run": run, "repo": repo, "branch": r["branch"],
                "objective": _first(_section(st["spec"], "Objective"), 5), "acceptance": _section(st["spec"], "Acceptance criteria"),
                "tests": tests, "reviews": reviews, "approvals": approvals, "repairs": repairs}

    @staticmethod
    def body(s):
        out = [f"Factory run `{s['run']}`" + (f", task {s['task']}" if s["task"] else "") + f", repository `{s['repo']}`.", ""]
        if s["objective"]: out += ["## Objective", s["objective"], ""]
        if s["acceptance"]: out += ["## Acceptance criteria", s["acceptance"], ""]
        out += ["## Tests"] + ([f"- {t['stage']}: {t['status']} (attempt {t['attempt']}) {t['result']}" for t in s["tests"]] or ["- none recorded for this repository"]) + [""]
        out += ["## Reviews"] + ([f"- {v['stage']} ({v['agent']}): {v['status']}. {v['verdict']}" for v in s["reviews"]] or ["- none recorded"]) + [""]
        out += ["## Repairs"] + ([f"- {x['stage']} round {x['round']} -> {x['target']}: {x['category']}, {x['decision']}, {x['outcome']}" for x in s["repairs"]] or ["- none"]) + [""]
        out += ["## Approvals"] + [f"- {a['stage']}: {a['status']}" for a in s["approvals"]]
        return "\n".join(out) + "\n"

    def _changes(self, r):
        raw = git(r["worktree"], "status", "--porcelain=v1", "-z", "--untracked-files=all", binary=True).decode(errors="replace")
        return sorted(x[3:] for x in raw.split("\0") if len(x) > 3)

    def _check_approved(self, st, run, repo):
        if st["status"] != "completed": raise ValueError(f"Run is {st['status']}; only a completed run (all checkpoints approved) can be committed")
        current = self.f.fingerprints(run)[repo]
        for s in st["stages"]:
            digest = json.loads(s.get("fingerprints") or "{}").get(repo)
            if s["status"] == "completed" and digest and digest != current:
                raise ValueError(f"{repo} changed after {s['id']} checked it; the approved code is not what is in the worktree")
        return current

    def _prepared(self, run, repo):
        st, r = self._repo(run, repo)
        fingerprint = self._check_approved(st, run, repo)
        files = self._changes(r)
        if not files: raise ValueError(f"Nothing to commit in {repo}")
        bad = [p for p in self.f.check_paths(run) if p.startswith(repo + ":")]
        if bad: raise ValueError("Protected paths changed: " + ", ".join(bad))
        s = self.summary(run, repo)
        message = f"{s['title']}" + (f" ({s['task']})" if s["task"] else "") + "\n\n" + self.body(s)
        token = hashlib.sha256(json.dumps([run, repo, fingerprint, files, message]).encode()).hexdigest()[:12]
        return r, files, message, token

    def prepare(self, run, repo):
        """Local commit preparation: shows exactly what would be committed; the commit is bound to this token."""
        r, files, message, token = self._prepared(run, repo)
        folder = self.f.state / "publish" / run; folder.mkdir(parents=True, exist_ok=True)
        msg = folder / f"{repo}-commit.md"; msg.write_text(message, encoding="utf-8")
        with self.f.db:
            self.f._setting(f"publish:{run}:{repo}", json.dumps({"token": token, "at": now()}))
            self.f._event(run, None, "commit-prepared", json.dumps({"repo": repo, "token": token, "files": files})[:300])
        return {"repo": repo, "branch": r["branch"], "worktree": r["worktree"], "files": files, "message_file": str(msg), "token": token}

    def commit(self, run, repo, token):
        """Human-approved local commit of the presented change on the run's own branch (hooks run normally)."""
        shown = json.loads(self.f._setting(f"publish:{run}:{repo}") or "null")
        if not shown: raise ValueError(f"No commit was prepared for {repo}; run prepare and review it first")
        r, files, message, current = self._prepared(run, repo)
        if token != shown["token"] or token != current:
            raise ValueError("The prepared commit is stale or the token does not match; prepare it again and review the new state")
        if git(r["worktree"], "rev-parse", "--abbrev-ref", "HEAD") != r["branch"]:
            raise ValueError(f"Worktree is not on {r['branch']}")
        msg = self.f.state / "publish" / run / f"{repo}-commit.md"
        msg.write_text(message, encoding="utf-8")
        git(r["worktree"], "add", "-A", "--", *files)
        git(r["worktree"], "commit", "-F", str(msg))
        sha = git(r["worktree"], "rev-parse", "HEAD")
        with self.f.db:
            self.f._setting(f"publish:{run}:{repo}", delete=True)
            self.f._event(run, None, "committed", json.dumps({"repo": repo, "sha": sha, "branch": r["branch"], "files": files})[:300])
        return {"repo": repo, "sha": sha, "branch": r["branch"], "files": files}

    def _remote(self, r):
        return r.get("remote") or "origin"

    def push(self, run, repo):
        """Push the run's branch (never forced, never a base branch), only with an operator grant for push:<repo>."""
        st, r = self._repo(run, repo)
        head, branch = git(r["worktree"], "rev-parse", "HEAD"), r["branch"]
        if not branch.startswith(f"factory/{run}/"): raise ValueError("Only the run's own factory branch can be pushed")
        if head == r["base"]: raise ValueError(f"{repo} has no commit on {branch}; commit it first")
        if self._changes(r): raise ValueError(f"{repo} has uncommitted changes; prepare and commit them first")
        remote = self._remote(r)
        command = f"git push {remote} {branch}:refs/heads/{branch}"
        if not self.f.use_grant("remote-write", command, scope=f"push:{repo}", run=run):
            raise ValueError(f"Not authorized: push of {repo} needs an operator grant. In your own terminal: "
                             f"python -m factory op authorize remote-write --operation push --repo {repo} --note \"...\"")
        git(r["worktree"], "push", remote, f"{branch}:refs/heads/{branch}")
        with self.f.db:
            self.f._event(run, None, "pushed", json.dumps({"repo": repo, "remote": remote, "branch": branch, "sha": head}))
        return {"repo": repo, "remote": remote, "branch": branch, "sha": head}

    def forge(self, r):
        from . import forges
        name = r.get("forge") or forges.detect(git(r["worktree"], "remote", "get-url", self._remote(r)))
        if not name: raise ValueError("No forge configured or detected for this repository (set forge: github in the registry)")
        return forges.get(name, self.runner)

    def open_pr(self, run, repo, base=None, draft=True):
        """Open a pull request for the pushed branch, only with an operator grant for pr-create:<repo>. Never merges."""
        st, r = self._repo(run, repo)
        pushed = [e for e in st["events"] if e["event"] == "pushed" and json.loads(e["detail"]).get("repo") == repo]
        if not pushed: raise ValueError(f"{repo} has not been pushed by the factory; push it first")
        if self.f.db.execute("SELECT 1 FROM pull_requests WHERE run_id=? AND repo=?", (run, repo)).fetchone():
            raise ValueError(f"A pull request for {repo} already exists for this run")
        base = base or r.get("base_ref")
        if not base or re.fullmatch(r"[0-9a-f]{40}", base) or base == "HEAD":
            raise ValueError("Give the pull request's base branch (the registry base is not a branch name)")
        forge, s = self.forge(r), self.summary(run, repo)
        body = self.f.state / "publish" / run / f"{repo}-pr.md"; body.parent.mkdir(parents=True, exist_ok=True)
        body.write_text(self.body(s), encoding="utf-8")
        command = f"pr create {forge.name} {repo} {r['branch']} -> {base}"
        if not self.f.use_grant("remote-write", command, scope=f"pr-create:{repo}", run=run):
            raise ValueError(f"Not authorized: a pull request for {repo} needs an operator grant. In your own terminal: "
                             f"python -m factory op authorize remote-write --operation pr-create --repo {repo} --note \"...\"")
        title = s["title"] + (f" ({s['task']})" if s["task"] else "")
        pr = forge.create_pr(r["worktree"], base, r["branch"], title, body, draft)
        with self.f.db:
            self.f.db.execute("INSERT INTO pull_requests(run_id,repo,forge,number,url,state,draft,checks,review,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (run, repo, forge.name, pr["number"], pr["url"], "OPEN", int(draft), "{}", None, now()))
            self.f._event(run, None, "pr-opened", json.dumps({"repo": repo, "forge": forge.name, **pr, "draft": draft}))
        return {"repo": repo, "forge": forge.name, **pr, "draft": draft}

    def pr_status(self, run):
        """Read-only refresh of the run's pull requests and CI checks from the forge."""
        st = self.f.status(run); out = []
        for row in self.f.db.execute("SELECT * FROM pull_requests WHERE run_id=? ORDER BY repo", (run,)).fetchall():
            r = st["repos"][row["repo"]]
            try:
                s = self.forge({**r, "forge": row["forge"]}).status(r["worktree"], row["number"])
            except ValueError as e:
                out.append({"repo": row["repo"], "forge": row["forge"], "number": row["number"], "url": row["url"], "state": row["state"], "error": str(e)}); continue
            with self.f.db:
                self.f.db.execute("UPDATE pull_requests SET state=?,draft=?,checks=?,review=?,updated_at=? WHERE run_id=? AND repo=?",
                                  (s["state"], int(s["draft"]), json.dumps(s["checks"]), s["review"], now(), run, row["repo"]))
            out.append({"repo": row["repo"], "forge": row["forge"], **s, "updated_at": now()})
        return out

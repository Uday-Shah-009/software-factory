"""Read models for the developer control centre (V2 Phase 6). Everything is derived from persisted engine records;
nothing here decides or changes state. Provider-neutral: runtime details come only through factory.adapters.
Every value served to a client passes `safe()` (secret redaction, approval and publish tokens withheld)."""
import json, re, subprocess
from datetime import datetime, timezone
from pathlib import Path
from .governance import redact_all, load_governance, load_runtimes
from .core import load_yaml, now

TERMINAL = ("completed", "failed", "abandoned", "superseded", "interrupted", "invalidated")
WITHHELD = {"checkpoint-presented"}           # event detail is the approval token
SECRET_KEYS = {"token", "state"}              # publish tokens; invocation git state (content fingerprints)

def _ts(at): return datetime.fromisoformat(at)
def _secs(a, b): return round((_ts(b) - _ts(a)).total_seconds(), 1)

def registry(f):
    try: return f.registry() or {}
    except (OSError, ValueError): return {}     # no registry file yet (fresh or isolated root)

def env_names(f, runs=()):
    names = set()
    db = lambda r: [r["database"]["url_env"]] if isinstance(r.get("database"), dict) and r["database"].get("url_env") else []
    for r in registry(f).values():
        names |= set(((r or {}).get("requires") or {}).get("env") or []) | set(db(r or {}))
    for st in runs:
        for r in st["repos"].values(): names |= set((r.get("requires") or {}).get("env") or []) | set(db(r))
    return sorted(names)

def scrub(x):
    if isinstance(x, dict): return {k: scrub(v) for k, v in x.items() if k not in SECRET_KEYS}
    if isinstance(x, list): return [scrub(v) for v in x]
    return x

def safe(f, value, runs=()):
    return redact_all(scrub(value), env_names(f, runs))[0]

def event(e):
    d = e["detail"]
    if e["event"] in WITHHELD: d = "(withheld)"
    else:
        try: d = scrub(json.loads(d)) if d and d[0] in "{[" else d
        except ValueError: pass
    return {"seq": e["seq"], "at": e["at"], "stage": e["stage"], "event": e["event"], "detail": d}

def meta(st):
    """Intent and repositories of a task, from its spec header (intake) or routing; older runs: workflow only."""
    m = re.search(r"<!-- factory: intent=(\S+) repos=(\S*)", st.get("spec") or "")
    routing = st.get("routing") or {}
    intent = m.group(1) if m else routing.get("intent") or ("bug-fix" if st["workflow"] == "bugfix" else "feature" if st["workflow"] in ("feature", "backend", "frontend") else st["workflow"])
    return {"intent": intent, "task_id": (re.match(r"([A-Z]+-\d+)", st["title"]) or [None])[0]}

def intervals(st):
    """[(stage, attempt, start, end|None, outcome|None)] from started and terminal events."""
    out, open_ = [], {}
    for e in st["events"]:
        if e["event"] == "started":
            try: att = json.loads(e["detail"]).get("attempt")
            except (ValueError, AttributeError): att = None
            open_[e["stage"]] = [e["stage"], att, e["at"], None, None]
        elif e["event"] in TERMINAL and e["stage"] in open_:
            iv = open_.pop(e["stage"]); iv[3], iv[4] = e["at"], e["event"]; out.append(tuple(iv))
    return out + [tuple(v) for v in open_.values()]

def task_summary(f, st):
    by = lambda s: sum(x["status"] == s for x in st["stages"])
    return {"id": st["id"], "title": st["title"], **meta(st), "status": st["status"], "pending_action": st["pending_action"], "workflow": st["workflow"],
            "repos": sorted(st["repos"]), "runtime": st["runtime"], "created": st["created"], "selected": st["selected"],
            "stages": len(st["stages"]), "completed": by("completed"), "running": by("running"), "failed": by("failed"),
            "approvals": [s["id"] for s in st["stages"] if s["type"] == "approval" and s["status"] == "ready"],
            "reviews": reviews(st), "blockers": blockers(st)}

def tasks(f):
    runs = f.runs()
    return safe(f, [task_summary(f, st) for st in runs], runs)

def budget(f, st, avg=None):
    """Budget consumption, with in-flight agent stages shown for metered budgets (reported only when they end)."""
    b = f.budget_status(st["id"])
    if not b.get("governed"): return b
    flying = [s["id"] for s in st["stages"] if s["status"] == "running" and s["type"] == "agent"]
    for item in b["budgets"]:
        if item["budget"] in ("tokens", "cost_usd") and item.get("metered"):
            item["in_flight"] = flying
            if flying:
                est = round(avg * len(flying)) if avg and item["budget"] == "tokens" else None
                item["overshoot"] = {"possible": True, "estimate": est, "basis": f"{len(flying)} agent(s) in flight × measured average per reported invocation" if est is not None else "no measured average yet",
                                     "note": "Tokens are reported when an agent finishes, so in-flight agents can take usage past the limit."}
    return b

def avg_tokens(f):
    row = f.db.execute("SELECT AVG(amount), COUNT(*) FROM usage WHERE metric='tokens'").fetchone()
    return (row[0], row[1]) if row[1] else (None, 0)

def task(f, run):
    st = f.status(run)
    avg, n = avg_tokens(f)
    usage = {}
    for r in f.db.execute("SELECT stage,metric,SUM(amount) a FROM usage WHERE run_id=? GROUP BY stage,metric", (run,)):
        usage.setdefault(r["stage"], {})[r["metric"]] = r["a"]
    from .core import review_of
    stages = [{k: s.get(k) for k in ("id", "type", "agent", "repo", "check", "dependsOn", "status", "attempt", "gate", "baseline", "output")} | {"review": review_of(s)} | {"usage": usage.get(s["id"], {})} for s in st["stages"]]
    out = {**task_summary(f, st), "spec": st["spec"], "stages": stages, "repairs": st["repairs"], "routing": st["routing"],
           "failure_policy": st["failure_policy"], "events": [event(e) for e in st["events"]][-300:], "budget": budget(f, st, avg),
           "avg_tokens": {"value": avg, "samples": n}, "pull_requests": st["pull_requests"],
           "checkpoint": checkpoint_state(f, run), "can": controls(f, st),
           "review_report": review(f, run) if any(s["type"] == "approval" and s["status"] == "ready" for s in st["stages"]) else None}
    return safe(f, out, [st])

def checkpoint_state(f, run):
    raw = f._setting("checkpoint:" + run)
    if not raw: return None
    c = json.loads(raw)
    return {"stage": c["stage"], "presented_at": c["at"]}     # never the token

def controls(f, st):
    """Which operator controls apply now, as the engine would decide them (the action re-checks atomically)."""
    why = lambda op: f.ineligible(st, op)
    return {"pause": why("pause"), "resume": None if st["paused"] else "is not paused", "cancel": why("cancel"),
            "checkpoint": why("checkpoint"),
            "retry": [s["id"] for s in st["stages"] if s["status"] == "failed" and s["type"] != "approval" and s["attempt"] < 3 and st["status"] != "cancelled"]}

def graph(f, run):
    """Workflow graph of one run: DAG layers, stage states, repair/invalidation marks."""
    st = f.status(run)
    ivs = intervals(st)
    depth = {}
    def d(k):
        if k not in depth:
            s = next(x for x in st["stages"] if x["id"] == k)
            depth[k] = 1 + max((d(p) for p in s.get("dependsOn", [])), default=-1)
        return depth[k]
    repaired = {r["target"] for r in st["repairs"] if r["decision"] == "reopened"}
    flagged = lambda name: {e["stage"] for e in st["events"] if e["event"] == name}
    invalidated, superseded, violations = flagged("invalidated"), flagged("superseded"), flagged("permission-violation")
    nodes = []
    for s in st["stages"]:
        mine = [iv for iv in ivs if iv[0] == s["id"]]
        last = mine[-1] if mine else None
        nodes.append({"id": s["id"], "type": s["type"], "agent": s.get("agent"), "repo": s.get("repo"), "status": s["status"], "attempt": s["attempt"],
                      "layer": d(s["id"]), "depends_on": s.get("dependsOn", []), "repaired": s["id"] in repaired, "invalidated": s["id"] in invalidated,
                      "superseded": s["id"] in superseded, "violations": s["id"] in violations,
                      "started": last[2] if last else None, "ended": last[3] if last else None,
                      "duration": _secs(last[2], last[3]) if last and last[3] else None})
    edges = [{"from": p, "to": s["id"]} for s in st["stages"] for p in s.get("dependsOn", [])]
    return safe(f, {"title": st["title"], "status": st["status"], "nodes": nodes, "edges": edges}, [st])

def stage(f, run, key):
    st = f.status(run); s = next((x for x in st["stages"] if x["id"] == key), None)
    if not s: raise ValueError("Unknown stage: " + key)
    c = f._config(run); g = c.get("governance") or {}
    inv = [event(e) for e in st["events"] if e["stage"] == key and e["event"] == "invocation"]
    attempts = [{"attempt": a, "started": b, "ended": e, "outcome": o, "duration": _secs(b, e) if e else None} for k, a, b, e, o in intervals(st) if k == key]
    policy = {"attempt_limit": f._limit(run, "stage_attempts", 3), "gate": s.get("gate"), "baseline": s.get("baseline"),
              "role": (g.get("roles") or {}).get(s.get("agent")) if s["type"] == "agent" else None,
              "check": (st["repos"].get(s.get("repo")) or {}).get("checks", {}).get(s.get("check")) if s["type"] == "command" else None,
              "approval": "operator decision bound to the presented evidence" if s["type"] == "approval" else None,
              "stage_minutes": (g.get("budgets") or {}).get("stage_minutes")}
    usage = [dict(r) for r in f.db.execute("SELECT metric,amount,source,at FROM usage WHERE run_id=? AND stage=? ORDER BY seq", (run, key))]
    out = {"id": key, "type": s["type"], "agent": s.get("agent"), "repo": s.get("repo"), "status": s["status"], "attempt": s["attempt"],
           "depends_on": s.get("dependsOn", []), "output": s["output"], "attempts": attempts, "invocations": [i["detail"] for i in inv], "usage": usage,
           "policy": policy, "events": [event(e) for e in st["events"] if e["stage"] == key],
           "repairs": [r for r in st["repairs"] if key in (r["stage"], r["target"])]}
    return safe(f, out, [st])

def agents(f):
    """One row per agent stage that has been claimed (latest attempt), with runtime, model, timing and reported usage."""
    rows = []
    for st in f.runs():
        ivs = intervals(st)
        for s in st["stages"]:
            if s["type"] != "agent" or not s["attempt"]: continue
            inv = next((json.loads(e["detail"]) for e in reversed(st["events"]) if e["stage"] == s["id"] and e["event"] == "invocation"), {})
            last = next((iv for iv in reversed(ivs) if iv[0] == s["id"]), None)
            tok = f.db.execute("SELECT SUM(amount) FROM usage WHERE run_id=? AND stage=? AND metric='tokens'", (st["id"], s["id"])).fetchone()[0]
            rows.append({"role": s["agent"], "task": st["title"], "task_ref": st["id"], "stage": s["id"], "repo": s.get("repo"),
                         "runtime": inv.get("runtime") or st["runtime"], "model": inv.get("model"), "tier": inv.get("tier"),
                         "status": s["status"], "attempts": s["attempt"],
                         "started": last[2] if last else None, "duration": _secs(last[2], last[3] or now()) if last else None, "live": bool(last and not last[3]),
                         "tokens": tok, "tokens_reported": tok is not None,
                         "violations": sum(1 for e in st["events"] if e["stage"] == s["id"] and e["event"] == "permission-violation")})
    rows.sort(key=lambda r: (not r["live"], r["started"] or ""), reverse=False)
    return safe(f, {"agents": rows, "note": "Live reasoning is not available; token counts appear only when the runtime reported them."})

CHECKS = [("Playwright", re.compile(r"playwright|e2e", re.I)), ("TestSprite", re.compile(r"testsprite", re.I))]
EXTRA = [("integration", re.compile(r"integration", re.I)), ("reviews", re.compile(r"security|audit|scan|bandit|semgrep", re.I))]  # command checks by name

def quality(f, run):
    """Quality gates of a task: every check with passed/failed/running/blocked/not executed/not configured."""
    st = f.status(run)
    failed_up = lambda s: any(next(x for x in st["stages"] if x["id"] == p)["status"] == "failed" or failed_up(next(x for x in st["stages"] if x["id"] == p)) for p in s.get("dependsOn", []))
    invalidated = {e["stage"] for e in st["events"] if e["event"] == "invalidated"}
    def state(s):
        if s["status"] == "completed": return "passed"
        if s["status"] == "failed": return "failed"
        if s["status"] == "running": return "running"
        if st["status"] in ("blocked", "paused", "cancelled") or failed_up(s): return "blocked"
        return "not executed"
    def item(label, s, kind):
        return {"label": label, "kind": kind, "stage": s["id"], "status": state(s), "attempt": s["attempt"], "rerun_pending": s["id"] in invalidated and s["status"] != "completed",
                "evidence": s["output"][-4000:]}
    groups = {"database": [], "tests": [], "integration": [], "browser": [], "reviews": []}
    for s in st["stages"]:
        if s.get("check") in ("db-prereq", "db-migrate"):
            groups["database"].append(item("Database prerequisites" if s["check"] == "db-prereq" else "Local test migration", s, "command"))
        elif s["type"] == "command":
            label = next((n for n, r in CHECKS if r.search(s.get("check") or "") or r.search(s["id"])), None)
            extra = next((g for g, r in EXTRA if r.search(s.get("check") or "")), None)
            (groups["browser"] if label else groups[extra] if extra else groups["tests"]).append(item(label or f"{s['repo']} {s['check']}", s, "command"))
        elif s.get("agent") == "qa": groups["integration"].append(item(s["id"].replace("-", " "), s, "qa"))
        elif s.get("agent") == "reviewer": groups["reviews"].append(item("Security review" if "security" in s["id"] else "Code review" + (f" ({s['id']})" if s["id"] != "review" else ""), s, "review"))
    from .governance import load_local
    try: mcp = [m for m in ((load_local(f.root).get("testing") or {}).get("mcp") or [])]
    except ValueError: mcp = []
    for m in mcp:  # MCP tools run inside the qa agent; the engine only sees what QA reported
        qa = [s for s in st["stages"] if s.get("agent") == "qa"]
        if not qa: continue
        last = qa[-1]; said = m.lower() in (last["output"] or "").lower()
        groups["browser"].append({**item(f"{'TestSprite' if m.lower() == 'testsprite' else m} (via {last['id']})", last, "qa"),
                                  **({} if said else {"status": "not executed" if state(last) in ("passed", "not executed") else state(last)}),
                                  "note": "Reported by the qa agent through the MCP tool; the engine does not run it itself." + ("" if said else " The qa evidence does not mention it, so it counts as not run.")})
    for name, _ in CHECKS:
        if not any(i["label"] == name or i["label"].startswith(name + " (via") for i in groups["browser"]):
            groups["browser"].append({"label": name, "kind": "command", "stage": None, "status": "not configured", "evidence": "No stage of this workflow runs it; no results were recorded."})
    if not any(i["label"] == "Security review" for i in groups["reviews"]):
        groups["reviews"].append({"label": "Security review", "kind": "review", "stage": None, "status": "not configured", "evidence": "This workflow has no security-review stage."})
    spec = st["spec"]
    m = re.search(r"^##\s*Acceptance criteria\s*$(.*?)(?=^##\s|\Z)", spec, re.M | re.S | re.I)
    criteria = [l.strip()[2:].strip() for l in (m.group(1).splitlines() if m else []) if l.strip().startswith(("- ", "* "))]
    reviews = [i for i in groups["reviews"] if i["stage"]]
    verdict = ("not configured" if not reviews else "failed" if any(i["status"] == "failed" for i in reviews)
               else "passed" if all(i["status"] == "passed" for i in reviews) else "not executed")
    return safe(f, {"title": st["title"], "groups": groups,
                    "acceptance": {"criteria": criteria, "status": verdict if criteria else "not configured",
                                   "note": "The engine does not verify criteria one by one; the status is the review stages' verdict on the spec."},
                    "repairs": st["repairs"]}, [st])

def git(cwd, *args):
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, errors="replace", timeout=20)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired): return None

def github(f, run):
    """Publishing view of a task per repository: branches, changed files, commit/push state, PR, CI and review."""
    st = f.status(run); out = []
    pubs = [event(e) for e in st["events"] if e["event"] in ("commit-prepared", "committed", "pushed", "pr-opened")]
    for name, r in sorted(st["repos"].items()):
        wt = r.get("worktree"); files = []
        if wt and Path(wt).is_dir():
            diff = git(wt, "diff", "--name-status", r["base"]) or ""
            files = [{"status": l.split("\t")[0], "path": l.split("\t")[-1]} for l in diff.splitlines() if l.strip()]
            files += [{"status": "??", "path": p} for p in (git(wt, "ls-files", "--others", "--exclude-standard") or "").splitlines() if p]
        mine = [p for p in pubs if isinstance(p["detail"], dict) and p["detail"].get("repo") == name]
        last = lambda kind: next((p for p in reversed(mine) if p["event"] == kind), None)
        pr = next((p for p in st["pull_requests"] if p["repo"] == name), None)
        out.append({"repo": name, "branch": r.get("branch"), "base": r.get("base_ref") or r.get("base"), "base_commit": r.get("base"), "remote": r.get("remote"), "forge": r.get("forge"),
                    "changed_files": files, "commit": last("committed"), "prepared": last("commit-prepared"), "pushed": last("pushed"), "pull_request": pr,
                    "next": "Commit, push and pull requests are operator commands (/factory commit|push|pr); push and PR need a grant created in your own terminal. Nothing is ever merged."})
    return safe(f, {"title": st["title"], "status": st["status"], "repos": out}, [st])

def knowledge(f):
    from .memory import Memory
    mem = Memory(f.root, f.state).list()
    files = [{"name": p.name, "size": p.stat().st_size} for p in sorted((f.root / "knowledge").glob("*.md")) if p.name != "README.md"]
    impact = [{"task": st["title"], "task_ref": st["id"], "stage": s["id"], "status": s["status"], "report": s["output"]}
              for st in f.runs() for s in st["stages"] if s.get("agent") == "impact-analyst" and s["output"]]
    return safe(f, {"memory": scrub(mem), "files": files, "impact_reports": impact, "repositories": sorted(registry(f))})

def knowledge_file(f, name):
    base = (f.root / "knowledge").resolve(); path = (base / name).resolve()
    if path.parent != base or path.suffix != ".md" or not path.is_file(): raise ValueError("Unknown knowledge file")
    return safe(f, {"name": name, "text": path.read_text(encoding="utf-8", errors="replace")})

def dependency_graph(f, repo):
    from . import graph as g
    reg = registry(f)
    if repo not in reg: raise ValueError("Unknown repository")
    r = reg[repo]
    data = g.load(f.state, repo, r["path"], r.get("base") or "HEAD")
    edges = [[a, b] for a, deps in (data.get("imports") or {}).items() for b in deps][:2000]
    return safe(f, {"repo": repo, "commit": data.get("commit"), "files": data.get("files", []), "edges": edges, "external": data.get("external", {})})

def _skills(f):
    """Role -> assigned skill names (text stays in the files); a broken assignment shows its error instead."""
    from .core import load_skills
    from .governance import load_local
    try: return {role: [s["name"] for s in v] for role, v in load_skills(f.root, load_local(f.root)).items()}
    except ValueError as e: return {"error": str(e)}

def settings(f):
    """Read-only configuration views. Operator-owned files are edited by the operator, never through the dashboard."""
    gov = load_governance(f.root) or {}; rt = load_runtimes(f.root) or {}
    repos = {}
    for name, r in registry(f).items():
        req = r.get("requires") or {}
        repos[name] = {"path": r.get("path"), "base": r.get("base"), "checks": r.get("checks"), "protected": r.get("protected", []),
                       "requires": {"env": req.get("env") or [], "services": req.get("services") or []}, "forge": r.get("forge"), "remote": r.get("remote"),
                       "setup": r.get("setup") or [], "env_files": r.get("env_files") or []}
    from .adapters import runtimes
    out = {"read_only": True,
           "why": "Policies, workflows and the registry are operator-owned files. The dashboard shows them; change them in the files (doctor validates them).",
           "repositories": repos, "workflows": f.workflows(),
           "roles": gov.get("roles", {}), "runtimes": runtimes(f)["runtimes"], "selection": rt.get("selection"), "tiers": rt.get("tiers"),
           "requires": rt.get("requires"), "skills": _skills(f),
           "governance": {k: {"authorizable": v.get("authorizable"), "scope": v.get("scope", "factory"), "patterns": len(v.get("patterns") or [])} for k, v in (gov.get("sensitive") or {}).items()},
           "budgets": gov.get("budgets", {}), "workflow_budgets": gov.get("workflows", {}),
           "protected_paths": {"blocked_paths": (load_yaml(f.root / "policies/default.yaml") or {}).get("blocked_paths", []), "per_repository": {k: v["protected"] for k, v in repos.items()}}}
    return safe(f, out)

_health = {}
def health(f, refresh=False):
    """Doctor summary (cached a minute: it starts subprocesses)."""
    import time
    if refresh or not _health or time.time() - _health["t"] > 60:
        from .doctor import doctor
        rep = doctor(f.root, state_dir=f.state)
        _health.update(t=time.time(), r={"ok": rep["ok"] if "ok" in rep else not any(c["status"] == "fail" for c in rep["checks"]),
                                       "counts": {k: sum(c["status"] == k for c in rep["checks"]) for k in ("ok", "warn", "fail", "info")},
                                       "issues": [c for c in rep["checks"] if c["status"] in ("warn", "fail")]})
    return safe(f, _health["r"])

def overview(f):
    runs = f.runs(); avg, _ = avg_tokens(f)
    summ = [task_summary(f, st) for st in runs]
    recent = sorted(({**event(e), "task": st["title"], "task_ref": st["id"]} for st in runs for e in st["events"]), key=lambda e: e["at"], reverse=True)[:25]
    running = [a for a in agents(f)["agents"] if a["live"]]
    active = [st for st in runs if st["status"] in ("active", "paused")]
    return safe(f, {"counts": {k: sum(t["status"] == k for t in summ) for k in ("active", "paused", "blocked", "completed", "cancelled")},
                    "tasks": summ, "approvals": [{"task": t["title"], "task_ref": t["id"], "stage": a} for t in summ for a in t["approvals"]],
                    "running_agents": running, "repositories": sorted(registry(f)), "recent": recent,
                    "budgets": [{"task": st["title"], "task_ref": st["id"], **budget(f, st, avg)} for st in active],
                    "requests": f.requests(), "health": health(f)}, runs)

def _cut(text, n=6000):
    text = text or ""
    return text if len(text) <= n else text[:n] + f"\n[... {len(text) - n} more characters in the stage evidence ...]"

def blockers(st):
    """Exceptional blockers recorded by the engine (lines starting 'Blocker:' in a failed stage) and repair pauses."""
    out = [{"stage": s["id"], "reason": m} for s in st["stages"] if s["status"] == "failed" for m in re.findall(r"^Blocker: (.+)$", s["output"] or "", re.M)]
    return out + [{"stage": r["stage"], "reason": r["reason"]} for r in st["repairs"] if r["outcome"] == "needs-human"]

def reviews(st):
    from .core import review_of
    return [{"kind": review_of(s), "stage": s["id"], "status": s["status"], "note": s["output"] if s["status"] == "completed" else None}
            for s in st["stages"] if review_of(s)]

def changed_files(r):
    diff, new = git(r["worktree"], "diff", "--no-renames", "--name-status", r["base"], "--"), git(r["worktree"], "ls-files", "--others", "--exclude-standard")
    if diff is None or new is None: return ["(could not read the diff)"]
    return [l.replace("\t", " ", 1) for l in diff.splitlines() if l.strip()] + ["A " + p for p in new.splitlines() if p.strip()]

def review(f, run, stage=None):
    """What the operator reviews at the plan or the final review point, assembled from persisted records only."""
    from .core import review_of
    st = f.status(run); by = {s["id"]: s for s in st["stages"]}
    stage = stage or next((s["id"] for s in st["stages"] if s["type"] == "approval" and s["status"] == "ready"), None)
    kind = review_of(by[stage]) if stage in by else None
    outs = lambda pred: [{"stage": s["id"], "status": s["status"], "output": _cut(s["output"])} for s in st["stages"] if pred(s)]
    routing = st["routing"] or {}
    rep = {"title": st["title"], "stage": stage, "review": kind, "reviews": reviews(st), "labels": routing.get("labels", []),
           "risks": routing.get("risks", {}), "database": outs(lambda s: s.get("check") in ("db-prereq", "db-migrate")), "blockers": blockers(st)}
    if kind == "plan":
        rep |= {"requirements": st["spec"], "impact": outs(lambda s: s.get("agent") == "impact-analyst"), "plan": outs(lambda s: s.get("agent") == "planner")}
    elif kind == "final":
        q = quality(f, run)
        usage = f.db.execute("SELECT SUM(amount) FROM usage WHERE run_id=? AND metric='tokens'", (run,)).fetchone()[0]
        ivs = intervals(st)
        rep |= {"requirements": st["spec"], "plan": outs(lambda s: s.get("agent") == "planner"),
                "implementation": outs(lambda s: s["type"] == "agent" and s.get("repo")),
                "changed_files": {n: changed_files(r) for n, r in st["repos"].items()},
                "api_contract": outs(lambda s: s.get("agent") == "qa"),
                "tests": [{"stage": s["id"], "repo": s.get("repo"), "check": s.get("check"), "status": s["status"], "result": (s["output"] or "").split("\n", 1)[0]}
                          for s in st["stages"] if s["type"] == "command" and s.get("check") not in ("db-prereq", "db-migrate")],
                "findings": outs(lambda s: s.get("agent") == "reviewer"), "acceptance": q["acceptance"], "repairs": st["repairs"],
                "limitations": [f"{i['label']}: {i['status']}" for g in q["groups"].values() for i in g if i["status"] in ("not configured", "not executed")],
                "tokens": {"reported": usage, "note": None if usage is not None else "unmetered: the runtime reported no usage"},
                "time": {"run_seconds": _secs(st["created"], now()), "stage_seconds": round(sum(_secs(b, e) for _, _, b, e, _ in ivs if e), 1)}}
    rep["markdown"] = review_markdown(rep)
    return safe(f, rep, [st])

def review_markdown(r):
    h = {"plan": "Review 1 of 2: plan", "final": "Review 2 of 2: final"}.get(r["review"], "Checkpoint")
    lines = [f"# {h} — {r['title']}", ""]
    if r["labels"]: lines += ["Risk labels: " + ", ".join(r["labels"]), ""]
    def block(title, items):
        if items: lines.extend([f"## {title}", *[f"### {i['stage']} ({i['status']})\n{i['output']}" for i in items], ""])
    if r["blockers"]: lines += ["## Exceptional blockers", *[f"- {b['stage']}: {b['reason']}" for b in r["blockers"]], ""]
    block("Database prerequisites and migration", r["database"])
    if r["review"] == "plan":
        block("Impact report", r["impact"]); block("Consolidated plan", r["plan"])
    if r["review"] == "final":
        block("Approved plan", r["plan"]); block("Implementation", r["implementation"])
        lines += ["## Changed files", *[f"- {n}: {f}" for n, fs in r["changed_files"].items() for f in fs], ""]
        block("API contract and integration verification", r["api_contract"])
        lines += ["## Tests", *[f"- {t['stage']} ({t['repo']} {t['check']}): {t['status']} {t['result']}" for t in r["tests"]], ""]
        block("Security and code review findings", r["findings"])
        lines += ["## Acceptance criteria", f"Status: {r['acceptance']['status']}", *[f"- {c}" for c in r["acceptance"]["criteria"]], ""]
        lines += ["## Repairs", *([f"- {x['stage']} -> {x['target']}: {x['decision']} ({x['category']}) {x['reason']}" for x in r["repairs"]] or ["- None"]), ""]
        lines += ["## Limitations", *([f"- {x}" for x in r["limitations"]] or ["- None recorded"]), ""]
        lines += [f"Tokens: {r['tokens']['reported'] if r['tokens']['reported'] is not None else r['tokens']['note']}",
                  f"Time: run {r['time']['run_seconds']} s wall clock, {r['time']['stage_seconds']} s in stages"]
    return "\n".join(lines)

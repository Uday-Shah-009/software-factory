import fnmatch
import hashlib
import os
import json
import re
import socket
import sqlite3
import subprocess
import uuid
from pathlib import Path
from datetime import datetime, timezone

import yaml

ROOT = Path(__file__).resolve().parents[1]
# Where role definitions (Markdown, one per workflow agent) live. The only adapter-specific path the engine uses; V3: per-adapter setting.
ROLES_DIR = ".claude/agents"

def process_alive(pid):
    """Whether a local process id is running (used only to recover interrupted command stages)."""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h: return False
        code = ctypes.c_ulong()
        try: return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally: k.CloseHandle(h)
    try: os.kill(int(pid), 0)
    except ProcessLookupError: return False
    except PermissionError: return True
    return True

def inside(path, root):
    """Whether `path` is `root` or below it, comparing canonical paths (symlinks, `..`, short names resolved). Case is
    folded only where the platform's paths are case-insensitive (os.path.normcase)."""
    if not path: return False
    try: p, r = (os.path.normcase(str(Path(x).resolve())) for x in (path, root))
    except (OSError, RuntimeError, ValueError): return False
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)

class StaleResult(ValueError):
    """A result for an attempt that is no longer the running one (superseded, abandoned or interrupted)."""

def now():
    return datetime.now(timezone.utc).isoformat()

def load_yaml(path):
    result = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError(f"Expected mapping: {path}")
    return result

# Routine repairs stay inside the approved spec; the rest always pause for a human, whatever the policy says.
ROUTINE_FAILURES = {"implementation-bug", "test-defect"}
HUMAN_FAILURES = {"requirements", "architecture", "api-contract", "protected-module", "database-schema", "security-policy"}
MAX_REPAIR_ROUNDS = 2
DB_CHECKS = {"db-prereq", "db-migrate"}  # engine-owned command stages (factory/database.py), not registry commands
DEFAULT_APPROVAL_NOTE = "Approved by operator via /factory approve"
DEFAULT_FAILURE_POLICY = {"autoRepair": True, "maxRepairRounds": MAX_REPAIR_ROUNDS}

def failure_policy(data):
    policy = data.get("failurePolicy")
    if policy is None:
        return dict(DEFAULT_FAILURE_POLICY)
    if not isinstance(policy, dict) or set(policy) - set(DEFAULT_FAILURE_POLICY):
        raise ValueError("failurePolicy allows only autoRepair and maxRepairRounds")
    result = {**DEFAULT_FAILURE_POLICY, **policy}
    rounds = result["maxRepairRounds"]
    if not isinstance(result["autoRepair"], bool) or isinstance(rounds, bool) or not isinstance(rounds, int) or not 0 <= rounds <= MAX_REPAIR_ROUNDS:
        raise ValueError(f"failurePolicy needs boolean autoRepair and maxRepairRounds 0-{MAX_REPAIR_ROUNDS}")
    return result

def validate_workflow(data):
    failure_policy(data)
    stages = data.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("Workflow must have stages")
    ids = set()
    for s in stages:
        if not isinstance(s, dict) or not re.fullmatch(r"[a-z][a-z0-9-]*", str(s.get("id", ""))):
            raise ValueError("Invalid stage id")
        if s["id"] in ids:
            raise ValueError("Duplicate stage: " + s["id"])
        ids.add(s["id"])
        if s.get("type") not in {"agent", "command", "approval"}:
            raise ValueError("Unknown stage type")
        if s["type"] == "agent" and not re.fullmatch(r"[a-z][a-z0-9-]*", str(s.get("agent", ""))):
            raise ValueError("Agent stage needs a valid registered role")
        if s["type"] == "command" and not (s.get("repo") and s.get("check")):
            raise ValueError("Command stage needs repo and check")
        if not isinstance(s.get("dependsOn", []), list):
            raise ValueError("dependsOn must be a list")
        if s.get("review") is not None and (s["type"] != "approval" or s["review"] not in ("plan", "final")):
            raise ValueError("review is plan or final, on an approval stage")
        if not isinstance(s.get("resources", []), list) or not all(re.fullmatch(r"[a-z][a-z0-9-]*", str(r)) for r in s.get("resources", [])):
            raise ValueError("resources must be a list of names (exclusive locks held while the stage runs)")
    by_id = {s["id"]: s for s in stages}
    visiting, visited = set(), set()
    def visit(key):
        if key not in by_id:
            raise ValueError("Unknown dependency: " + str(key))
        if key in visiting:
            raise ValueError("Cycle detected")
        if key in visited:
            return
        visiting.add(key)
        for dep in by_id[key].get("dependsOn", []):
            visit(dep)
        visiting.remove(key)
        visited.add(key)
    for key in by_id:
        visit(key)
    for s in stages:
        if s.get("baseline"):
            # Baseline evidence describes the unchanged code, so it must precede every implementation stage.
            seen,todo=set(),list(s.get("dependsOn",[]))
            while todo:
                k=todo.pop()
                if k in seen: continue
                seen.add(k); todo+=by_id[k].get("dependsOn",[])
            if s["type"]=="approval" or any(by_id[k]["type"]=="agent" and by_id[k].get("repo") for k in seen):
                raise ValueError("Baseline stage "+s["id"]+" must be an agent or command stage before any implementation stage")
    return stages

REVIEWS = {"contract-approval": "plan", "approve-plan": "plan", "final-approval": "final", "approve-result": "final"}

def review_of(s):
    """plan | final for the two normal human review points (explicit `review:` or the historical stage ids), else None."""
    return (s.get("review") or REVIEWS.get(s["id"])) if s.get("type") == "approval" else None

def slots(registry, targets=None):
    """Workflow repo slot -> registered repositories serving it. A repository serves its own name unless it lists
    `serves` (e.g. a monorepo serving backend and frontend, or several services serving backend)."""
    out={}
    for name,r in registry.items():
        if targets is not None and name not in targets: continue
        for slot in (r.get("serves") if isinstance(r,dict) and r.get("serves") else [name]): out.setdefault(slot,[]).append(name)
    return out

def slots_of(registry, repos):
    """The workflow slots a set of registered repositories covers."""
    return sorted({x for r in repos for x in ((registry.get(r) or {}).get("serves") or [r])})

def bind(stages, served, checks=None):
    """Rewrite workflow repo slots to repositories. One repository keeps the stage id; several clone it as <id>-<repo>
    (dependencies between clones of the same repository pair up). A command stage prefers the check `<check>-<slot>`."""
    targets={s["id"]:(served.get(s["repo"]) or [s["repo"]]) if s.get("repo") else [None] for s in stages}
    ids={k:[k] if len(t)==1 else [f"{k}-{r}" for r in t] for k,t in targets.items()}
    out=[]
    for s in stages:
        for new,t in zip(ids[s["id"]],targets[s["id"]]):
            n={**s,"id":new}
            if t:
                n["repo"]=t
                if t!=s["repo"]: n["slot"]=s["repo"]
                if s["type"]=="command" and f'{s["check"]}-{s["repo"]}' in ((checks or {}).get(t) or {}): n["check"]=f'{s["check"]}-{s["repo"]}'
            if "dependsOn" in s:
                n["dependsOn"]=[x for d in s["dependsOn"] for x in (ids[d] if len(ids[d])==1 or t not in targets[d] else [ids[d][targets[d].index(t)]])]
            out.append(n)
    return out

def add_tests(stages, repos, names):
    """Splice the configured extra test checks (factory.local.yaml testing.gates) after each repository's test
    stage, when that repository defines the command; downstream stages then wait for them. Never removes a stage."""
    stages=[dict(s) for s in stages]
    for name in names:
        for repo in dict.fromkeys(s["repo"] for s in stages if s["type"]=="command"):
            anchors=[s["id"] for s in stages if s["type"]=="command" and s["repo"]==repo and s["check"].split("-")[0]=="test" and not s.get("gate") and not s.get("baseline")]
            if not anchors or name not in ((repos.get(repo) or {}).get("checks") or {}) or any(x.get("repo")==repo and x.get("check")==name for x in stages): continue
            sid=f"{repo}-{name}"  # one run per repository, after all of its test stages (a monorepo has two)
            for x in stages:
                if set(anchors)&set(x.get("dependsOn",[])): x["dependsOn"]=list(dict.fromkeys(sid if d in anchors else d for d in x["dependsOn"]))
            stages.insert(max(i for i,x in enumerate(stages) if x["id"] in anchors)+1,{"id":sid,"type":"command","repo":repo,"check":name,"dependsOn":anchors,"gate":True})
    return stages

def prune(stages, repos):
    """Drop stages of repositories outside this run; dependents inherit a dropped stage's dependencies."""
    repos=set(repos)
    uncovered=repos-{s["repo"] for s in stages if "repo" in s}
    if uncovered:
        raise ValueError("Workflow does not cover: "+", ".join(sorted(uncovered)))
    dropped={s["id"]:s.get("dependsOn",[]) for s in stages if s.get("repo") and s["repo"] not in repos}
    by_id={s["id"]:s for s in stages}
    def up(d):
        return [d] if d not in dropped else [x for p in dropped[d] for x in up(p)]
    def ancestors(k):
        seen,todo=set(),list(by_id[k].get("dependsOn",[]))
        while todo:
            x=todo.pop()
            if x not in seen: seen.add(x); todo+=by_id[x].get("dependsOn",[])
        return seen
    def deps(s):
        found=list(dict.fromkeys(x for d in s["dependsOn"] for x in up(d)))
        return [d for d in found if not any(d in ancestors(o) for o in found if o!=d)]  # keep only edges not implied by another
    return [{**s,**({"dependsOn":deps(s)} if "dependsOn" in s else {})} for s in stages if s["id"] not in dropped]

def title_of(spec):
    # Feature title = first Markdown heading, else first non-empty line; derived, so older runs need no migration.
    lines=[l.strip() for l in spec.splitlines() if l.strip()]
    heading=next((l.lstrip("#").strip() for l in lines if l.startswith("#")),lines[0] if lines else "Untitled feature")
    return heading[:100]

# Natural-language intake: intent -> task id prefix. "spec-only" saves a spec and starts nothing.
INTENTS = {"spec-only":"SPEC","new-feature":"FEAT","bug-fix":"FIX","refactor":"REFACTOR","performance":"PERF","modification":"CHANGE"}
COMMANDS = {"start","status","resume","approve","reject","pause","switch","list","reopen","setup","doctor","memory","inbox","cancel","help","dashboard","update"}
SPEC_SECTIONS = ["objective","functional requirements","affected components","acceptance criteria","non-goals"]

def route(text):
    """Split /factory arguments into a management command or a natural-language request."""
    words=text.split()
    if not words: return {"kind":"command","command":"status","args":""}
    first=words[0].lower()
    if first=="contract" and len(words)>1 and words[1].lower()=="approved":
        return {"kind":"command","command":"contract-approved","args":" ".join(words[2:])}
    if first in COMMANDS:
        return {"kind":"command","command":first,"args":" ".join(words[1:])}
    if len(words)==1 and re.fullmatch(r"[0-9a-f]{12}",first):
        return {"kind":"command","command":"legacy-run","args":first}
    return {"kind":"request","text":text.strip()}

def spec_meta(text):
    m=re.search(r"<!--\s*factory:\s*intent=(\S+)\s+repos=(\S*?)(?:\s+risks=(\S*))?\s*-->",text)
    return {"intent":m.group(1),"repos":[r for r in m.group(2).split(",") if r],"risks":[r for r in (m.group(3) or "").split(",") if r]} if m else {}

def spec_problems(text):
    """Missing required sections and unresolved open questions of a spec draft."""
    heads={h.strip().lower():i for i,h in enumerate(re.findall(r"^#{2,3}\s+(.+?)\s*$",text,re.M))}
    missing=[s for s in SPEC_SECTIONS if not any(h.startswith(s) for h in heads)]
    m=re.search(r"^#{2,3}\s+open questions\s*$(.*?)(?=^#{1,3}\s|\Z)",text,re.M|re.S|re.I)
    open_q=[l.strip()[1:].strip() for l in (m.group(1).splitlines() if m else []) if re.match(r"\s*[-*]\s+\S",l)]
    open_q=[q for q in open_q if q.lower().rstrip(".") not in {"none","n/a"}]
    return {"missing":missing,"open_questions":open_q}

def slug(title):
    return re.sub(r"[^a-z0-9]+","-",title.lower()).strip("-")[:50] or "task"

class NeedsStage(ValueError):
    """op reopen without a stage: the operator must pick one of the reopenable stages."""
    def __init__(self,message,choices,feedback):
        super().__init__(message); self.choices,self.feedback=choices,feedback

class NeedsSelection(ValueError):
    """Several runs fit the operation and none is selected: the operator must choose."""
    def __init__(self,op,choices):
        self.op,self.choices=op,choices
        super().__init__(f"Several features can {op}; choose one with /factory switch <number>")

def git(path, *args, binary=False):
    p = subprocess.run(["git", "-C", str(path), *args], capture_output=True, timeout=60)
    if p.returncode:
        raise ValueError("git failed: " + p.stderr.decode(errors="replace").strip())
    return p.stdout if binary else p.stdout.decode(errors="replace").strip()

def executable(argv0):
    """Resolve a check's argv[0] to a native executable (no shell launchers)."""
    import shutil
    found=shutil.which(argv0)
    if not found:
        raise OSError("Executable not found: "+argv0)
    if os.name=="nt" and found.lower().endswith((".cmd",".bat")):
        # Windows npm.cmd is a trusted local launcher, but avoid shell interpolation.
        raise OSError("Configure a native executable (e.g. node with npm-cli.js or vitest.mjs) instead of .cmd/.bat")
    return found

SKILL_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*")

def load_skills(root, local):
    """factory.local.yaml `skills: {role: [name, ...]}` -> {role: [{name, sha256, text}]}, each from skills/<name>.md.
    Skills are operator guidance added to a role's context package; they never change the role's permissions."""
    from .governance import find_secrets
    raw = local.get("skills") or {}
    if not isinstance(raw, dict): raise ValueError("factory.local.yaml skills must map a role to a list of skill names")
    roles = sorted(p.stem for p in (Path(root) / ROLES_DIR).glob("*.md"))
    out = {}
    for role, names in raw.items():
        if role not in roles: raise ValueError(f"factory.local.yaml skills: unknown role '{role}' (roles: {', '.join(roles)})")
        if not isinstance(names, list) or not all(isinstance(n, str) and SKILL_NAME.fullmatch(n) for n in names):
            raise ValueError(f"factory.local.yaml skills.{role} must be a list of skill names such as design or examples/security")
        for name in names:
            path = Path(root) / "skills" / (name + ".md")
            if not path.is_file(): raise ValueError(f"Skill '{name}' for {role}: skills/{name}.md does not exist")
            text = path.read_text(encoding="utf-8").strip()
            if not text: raise ValueError(f"Skill '{name}' for {role}: skills/{name}.md is empty")
            if find_secrets(text): raise ValueError(f"Skill '{name}' for {role}: skills/{name}.md looks like it contains a secret ({', '.join(find_secrets(text))}); skills go to agents verbatim")
            out.setdefault(role, []).append({"name": name, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text})
    return out

SETUP_TIMEOUT = 1800   # a cold dependency install can take a while; a hung one still ends

def worktree_problems(name, r, source):
    """Registry setup: (list of argv lists) and env_files: (relative paths of git-ignored files in the main checkout)."""
    problems = []
    setup = r.get("setup")
    if setup is not None and (not isinstance(setup, list) or not setup or not all(isinstance(a, list) and a and all(isinstance(x, str) and x for x in a) for a in setup)):
        problems.append(f"{name}: setup must be a list of argv lists, e.g. [[\"node\", \"<npm-cli.js>\", \"ci\"]]")
    env = r.get("env_files")
    if env is not None and (not isinstance(env, list) or not all(isinstance(x, str) and x for x in env)):
        return problems + [f"{name}: env_files must be a list of relative paths"]
    for rel in env or []:
        p = Path(rel)
        if p.is_absolute() or ".." in p.parts:
            problems.append(f"{name}: env file {rel} must be a relative path inside the repository"); continue
        if not (Path(source) / rel).is_file():
            problems.append(f"{name}: env file {rel} does not exist in the main checkout"); continue
        if subprocess.run(["git", "-C", str(source), "check-ignore", "-q", rel], capture_output=True).returncode != 0:
            problems.append(f"{name}: env file {rel} is not git-ignored (only ignored files are copied; tracked ones are already in the worktree)")
    return problems

class Factory:
    def __init__(self, root=ROOT, state_dir=None):
        self.root = Path(root).resolve()
        self.state = Path(state_dir or os.environ.get("FACTORY_STATE") or self.root / ".factory").resolve()  # FACTORY_STATE: isolated state, e.g. tests or a second install
        self.state.mkdir(parents=True, exist_ok=True)
        self.clock = lambda: datetime.now(timezone.utc)  # elapsed-time budgets read this; tests inject a fixed clock
        self.db = sqlite3.connect(self.state / "factory.db", timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        from .migrate import migrate
        try: self.migration = migrate(self.db, self.state / "factory.db")  # versioned, additive, backed up first
        except Exception:
            self.db.close(); raise
    def close(self):
        self.db.close()
    def _event(self, run, stage, event, detail=""):
        self.db.execute("INSERT INTO events(run_id,stage,event,detail,at) VALUES(?,?,?,?,?)", (run,stage,event,detail,now()))
    def create(self, workflow, spec, config_file=None, repos=None, routing=None, runtime=None, targets=None):
        if not re.fullmatch(r"[a-z][a-z0-9-]*", workflow):
            raise ValueError("Invalid workflow name")
        from .doctor import preflight, failure_message
        config_path = Path(config_file or self.root / "repositories.local.yaml").resolve()
        registry = load_yaml(config_path).get("repositories", {}) if config_path.is_file() else {}
        served = slots(registry, targets)
        checked_pre = preflight(self.root, workflow, config_path, repos, served)
        if not checked_pre["ok"]:
            raise ValueError("Preflight failed; nothing was created:\n"+failure_message(checked_pre))
        definition = load_yaml(self.root / "workflows" / (workflow + ".yaml"))
        stages = validate_workflow(definition)
        if routing and routing.get("stages"):
            stages = validate_workflow({"stages": routing["stages"]})  # pruned, with risk gates spliced in
            routing = {k: v for k, v in routing.items() if k != "stages"}
        elif repos:
            stages = prune(stages, repos)
        from .governance import load_local
        local = load_local(self.root)
        stages = validate_workflow({"stages": add_tests(bind(stages, served, {k: v.get("checks") for k, v in registry.items()}), registry, (local.get("testing") or {}).get("gates") or [])})
        spec_text = Path(spec).read_text(encoding="utf-8").strip()
        if not spec_text:
            raise ValueError("Empty specification")
        repos = load_yaml(config_path).get("repositories", {})
        needed = {s["repo"] for s in stages if "repo" in s}
        for s in stages:
            if s["type"] == "agent" and not (self.root / ROLES_DIR / (s["agent"]+".md")).is_file():
                raise ValueError("Agent not registered: " + s["agent"])
        checked = {}
        for name in sorted(needed):
            if not re.fullmatch(r"[a-z][a-z0-9-]*", name) or name not in repos:
                raise ValueError("Unknown repository: " + name)
            r = repos[name]
            path = (config_path.parent / r["path"]).resolve()
            base = git(path, "rev-parse", "--verify", r.get("base", "HEAD")+"^{commit}")
            if Path(git(path,"rev-parse","--show-toplevel")).resolve() != path:
                raise ValueError("Repository path must be git root: " + name)
            checks = r.get("checks", {})
            for s in stages:
                if s.get("repo")==name and s["type"]=="command" and s["check"] in DB_CHECKS:
                    from .database import validate
                    problems=validate(r.get("database")) if r.get("database") else ["no database block in the registry"]
                    if problems: raise ValueError(f"Stage {s['id']} needs a registered local test database for {name}: "+"; ".join(problems))
                elif s.get("repo")==name and s["type"]=="command":
                    argv = checks.get(s["check"])
                    if not isinstance(argv,list) or not argv or not all(isinstance(x,str) and x for x in argv):
                        raise ValueError("Missing command: "+name+"/"+s["check"])
            problems=worktree_problems(name,r,path)
            if problems: raise ValueError("; ".join(problems))
            checked[name] = {"source":str(path),"base":base,"base_ref":r.get("base","HEAD"),"checks":checks,"requires":r.get("requires") or {},"protected":list(r.get("protected") or []),
                             **{k:r[k] for k in ("remote","forge","database","setup","env_files") if r.get(k)}}
        if len({r["source"] for r in checked.values()}) != len(checked):
            raise ValueError("Each registered repository needs its own path (a monorepo is one entry with serves: [backend, frontend])")
        governance = self._govern(workflow, stages, checked, routing, runtime)
        run = uuid.uuid4().hex[:12]
        created = []
        try:
            for name,r in checked.items():
                work = self.state / "worktrees" / run / name
                work.parent.mkdir(parents=True, exist_ok=True)
                branch = f"factory/{run}/{name}"
                git(r["source"],"worktree","add","-b",branch,str(work),r["base"])
                created.append((r["source"],str(work),branch))
                r.update(worktree=str(work),branch=branch)
                self._prepare(run,name,r)
            agents={s["agent"] for s in stages if s["type"]=="agent"}
            snapshot = {"stages":stages,"failure_policy":failure_policy(definition),"repos":checked,"blocked_paths":load_yaml(self.root/"policies/default.yaml").get("blocked_paths",[]),"routing":routing,
                        "skills":{k:v for k,v in load_skills(self.root,local).items() if k in agents},**governance}
            with self.db:
                self.db.execute("INSERT INTO runs VALUES(?,?,?,?,?)",(run,workflow,spec_text,json.dumps(snapshot),now()))
                self.db.executemany("INSERT INTO stages(run_id,id,position,status) VALUES(?,?,?,?)",[(run,s["id"],i,"pending") for i,s in enumerate(stages)])
                self._event(run,None,"created")
                if routing:
                    self._event(run,None,"routed",json.dumps({k:routing[k] for k in ("route","workflow","repos","override","reasons")})[:300])
        except Exception:
            for source, work, branch in reversed(created):
                try:
                    git(source,"worktree","remove","--force",work)   # only the factory's own new worktree: setup output and copied env files
                    git(source,"branch","-d",branch)
                except Exception:
                    pass
            raise
        return run
    def _prepare(self,run,name,r):
        """Make a new worktree runnable: copy the registered env files from the main checkout, then run the registered
        setup commands in it (argv, no shell). Output goes to the run's evidence; env file contents are never logged."""
        import shutil, time
        for rel in r.get("env_files") or []:
            target=Path(r["worktree"])/rel
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(Path(r["source"])/rel,target)
        if not r.get("setup"): return
        log=self.state/"evidence"/run/f"setup-{name}.log"
        log.parent.mkdir(parents=True,exist_ok=True)
        with log.open("w",encoding="utf-8") as f:
            for argv in r["setup"]:
                started=time.monotonic()
                try:
                    p=subprocess.run([executable(argv[0]),*argv[1:]],cwd=r["worktree"],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=SETUP_TIMEOUT)
                    code,out=p.returncode,p.stdout+"\n"+p.stderr
                except (OSError,subprocess.TimeoutExpired) as e:
                    code,out=None,str(e)
                f.write(f"$ {' '.join(argv)}\nexit={code} ({time.monotonic()-started:.0f}s)\n{out}\n")
                if code!=0:
                    raise ValueError(f"Worktree setup failed for {name}: {' '.join(argv)} exit={code}; nothing was created\n{out[-2000:]}\nFull output: {log}")
    def status(self,run):
        row = self.db.execute("SELECT * FROM runs WHERE id=?",(run,)).fetchone()
        if not row:
            raise ValueError("Unknown run")
        config=json.loads(row["config"])
        states={s["id"]:dict(s) for s in self.db.execute("SELECT * FROM stages WHERE run_id=? ORDER BY position",(run,))}
        stages=[]
        for spec in config["stages"]:
            s={**spec,**states[spec["id"]]}
            if s["status"]=="pending" and all(states[d]["status"]=="completed" for d in s.get("dependsOn",[])):
                s["status"]="ready"
            stages.append(s)
        paused=self._setting("paused:"+run) is not None
        cancelled=self._setting("cancelled:"+run)
        overall="cancelled" if cancelled is not None else "completed" if all(s["status"]=="completed" for s in stages) else "blocked" if any(s["status"]=="failed" for s in stages) else "paused" if paused else "active"
        # Runs created before failure policies existed get the default policy.
        return {"id":run,"title":title_of(row["spec"]),"selected":self._setting("active_run")==run,"paused":paused,"pending_action":self._pending(overall,stages,paused),"workflow":row["workflow"],"spec":row["spec"],"created":row["created"],"status":overall,"repos":config["repos"],"failure_policy":config.get("failure_policy",dict(DEFAULT_FAILURE_POLICY)),"routing":config.get("routing"),"governance":config.get("governance"),"runtime":(config.get("runtime") or {}).get("name"),"stages":stages,"events":[dict(e) for e in self.db.execute("SELECT * FROM events WHERE run_id=? ORDER BY seq",(run,))],"repairs":[dict(r) for r in self.db.execute("SELECT * FROM repairs WHERE run_id=? ORDER BY seq",(run,))],
                "pull_requests":[{**dict(r),"checks":json.loads(r["checks"] or "{}"),"draft":bool(r["draft"])} for r in self.db.execute("SELECT * FROM pull_requests WHERE run_id=? ORDER BY repo",(run,))]}
    def runs(self):
        return [self.status(r["id"]) for r in self.db.execute("SELECT id FROM runs ORDER BY created DESC")]
    def _stage(self,run,key):
        return next((s for s in self.status(run)["stages"] if s["id"]==key),None) or self._unknown(key)
    @staticmethod
    def _unknown(key):
        raise ValueError("Unknown stage: "+key)
    def check_paths(self,run):
        row=self.db.execute("SELECT config FROM runs WHERE id=?",(run,)).fetchone()
        c=json.loads(row["config"])
        violations=[]
        allowed=self._migration_paths(run,c)
        for key,r in c["repos"].items():
            paths=set(git(r["worktree"],"diff","--no-renames","--name-only","-z",r["base"],"--",binary=True).decode(errors="replace").split("\0"))
            paths.update(git(r["worktree"],"ls-files","--others","--exclude-standard","-z",binary=True).decode(errors="replace").split("\0"))
            for path in paths-{""}:
                if key in allowed and any(fnmatch.fnmatchcase(path,p) for p in allowed[key]): continue
                if any(fnmatch.fnmatchcase(path,p) for p in [*c["blocked_paths"],*r.get("protected",[])]):
                    violations.append(key+":"+path)
        return sorted(violations)
    def _plan_text(self,run):
        return "\n".join(s["output"] or "" for s in self.status(run)["stages"] if s.get("agent")=="planner")
    def _migration_auth(self,run,c=None):
        """The plan-bound migration authorization, valid only while the plan review that granted it stands unchanged."""
        raw=self._setting("dbauth:"+run)
        if not raw: return None
        auth=json.loads(raw); st=self.status(run)
        review=next((s for s in st["stages"] if s["id"]==auth["review"]),None)
        if not review or review["status"]!="completed" or hashlib.sha256(self._plan_text(run).encode()).hexdigest()!=auth["plan"]: return None
        return auth
    def _migration_paths(self,run,c):
        """Migration file patterns the approved plan opened for writing (repo -> patterns); nothing else is unblocked."""
        repos={s["repo"] for s in c["stages"] if s["type"]=="command" and s.get("check")=="db-migrate"}
        if not repos or not self._migration_auth(run,c): return {}
        from .database import tool
        return {r:tool(c["repos"][r]["database"])["paths"] for r in repos if c["repos"].get(r,{}).get("database")}
    @staticmethod
    def _test_guard(worktree):
        # Deterministic floor for repairs: test assertions may not drop and skip/only markers may not grow.
        # shortcut: counts tokens, not semantics; a reviewer still judges whether a changed assertion is weaker.
        files=git(worktree,"ls-files","-z","--cached","--others","--exclude-standard",binary=True).decode(errors="replace").split("\0")
        asserts=skips=0
        for rel in files:
            if rel and re.search(r"(^|/)(tests?|e2e|__tests__)/|\.(test|spec)\.[jt]sx?$|(^|/)test_[^/]*\.py$",rel) and (Path(worktree)/rel).is_file():
                text=(Path(worktree)/rel).read_text(encoding="utf-8",errors="replace")
                asserts+=len(re.findall(r"\bassert\b|\bexpect\s*\(",text))
                skips+=len(re.findall(r"\.(skip|only|todo)\s*\(|pytest\.mark\.(skip|xfail)|\bx(it|describe|test)\s*\(",text))
        return {"asserts":asserts,"skips":skips}
    def fingerprints(self,run):
        # Bind review and command evidence to the tracked diff and nonignored new files.
        result={}
        for name,r in self.status(run)["repos"].items():
            path=Path(r["worktree"])
            digest=hashlib.sha256()
            digest.update(git(path,"diff","--binary","--no-ext-diff","--no-textconv","--no-renames",r["base"],"--",binary=True))
            files=git(path,"ls-files","--others","--exclude-standard","-z",binary=True).split(b"\0")
            for raw in sorted(x for x in files if x):
                target=path/os.fsdecode(raw)
                digest.update(raw+b"\0")
                if target.is_symlink():
                    digest.update(os.fsencode(os.readlink(target)))
                elif target.is_file():
                    with target.open("rb") as f:
                        for chunk in iter(lambda:f.read(65536),b""):
                            digest.update(chunk)
                else:
                    raise ValueError("Unexpected untracked path: "+str(target))
            result[name]=digest.hexdigest()
        return result
    # Operator-owned files an agent stage must never change (policy, registry, roles, the guard itself). Not
    # .claude/settings.local.json: Claude Code writes the operator's own permission answers there during a stage.
    OWNED = ("workflows","policies","skills",".claude/agents",".claude/hooks",".claude/skills",".claude/settings.json",
             "repositories.local.yaml","factory.local.yaml","CLAUDE.md")
    def _outside(self,run,s):
        """Digest of everything an agent stage may not change: the main checkouts, the run's other worktrees (all of
        them for a read-only role), the copied env files and the operator-owned factory files. Compared at report time,
        so a write that slipped past the guard (a shell redirect, a script) still fails the stage."""
        c=self._config(run); perm=((c.get("governance") or {}).get("roles") or {}).get(s.get("agent")) or {}
        own=s.get("repo") if s.get("repo") and (perm.get("writes") or "own-repo")!="none" else None
        def digest(path):
            h=hashlib.sha256()
            for f in sorted(path.rglob("*")) if path.is_dir() else [path] if path.is_file() else []:
                if f.is_file() and "__pycache__" not in f.parts: h.update(f.relative_to(path if path.is_dir() else path.parent).as_posix().encode()+b"\0"+f.read_bytes())
            return h.hexdigest() if path.exists() else "absent"
        work=self.fingerprints(run); out={}
        for name,r in c["repos"].items():
            out["main checkout of "+name]=hashlib.sha256(git(r["source"],"rev-parse","HEAD").encode()+git(r["source"],"status","--porcelain","-z","--untracked-files=all",binary=True)).hexdigest()
            if name!=own: out["worktree of "+name]=work[name]
            for rel in r.get("env_files") or []: out[f"env file {name}:{rel}"]=digest(Path(r["worktree"])/rel)
        for rel in self.OWNED: out[rel]=digest(self.root/rel)
        return out
    def claim(self,run,key,kind,runtime=None):
        """Atomically start one stage: readiness, attempt limit, one-stage-at-a-time, the budget reservation and the
        resource locks are all decided inside one write transaction, so concurrent claims cannot double-start or overspend."""
        c=self._config(run); gov=c.get("governance"); refused=None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            s=self._stage(run,key)
            if s["status"]!="ready" or s["type"]!=kind:
                raise ValueError(f"Stage {key} is not ready for {kind} (status {s['status']})")
            if s["attempt"]>=self._limit(run,"stage_attempts",3):
                raise ValueError("Attempt limit reached")
            if self._setting("paused:"+run) is not None:
                raise ValueError("Run is paused; resume it before starting another stage")
            if self._setting("cancelled:"+run) is not None:
                raise ValueError("Run is cancelled; no stage can start")
            running=[x["id"] for x in self.status(run)["stages"] if x["status"]=="running"]
            if running:   # one stage at a time (V2.2): the isolation check compares the whole run around each agent stage
                raise ValueError(f"Stage {', '.join(running)} is still running; stages run one at a time, so report it first")
            need=self._resources(run,c,s)
            busy=self._conflict(run,need,self._held())
            if busy: raise ValueError("Resource busy: "+busy)
            if gov:
                refused,warnings=self._budget_gate(run,key,kind)   # reserved below in this same transaction
                if refused: self._event(run,key,"budget-refused",json.dumps({"refused":refused}))
            if not refused:
                invocation=self._invocation(run,s,runtime) if gov else None
                if kind=="agent": self._setting(f"outside:{run}:{key}",json.dumps(self._outside(run,s)))
                self.db.execute("UPDATE stages SET status='running', attempt=attempt+1 WHERE run_id=? AND id=?",(run,key))
                self._event(run,key,"started",json.dumps({"attempt":s["attempt"]+1,"kind":kind,"pid":os.getpid(),"host":socket.gethostname()}))
                snaps=(invocation or {}).get("state") or {}
                for res,mode in sorted(need.items()):
                    repo=res.split(":",2)[2] if res.startswith(f"repo:{run}:") else None
                    snap=(snaps.get(repo) or {}).get("content") if mode=="read" and repo else None
                    self.db.execute("INSERT INTO locks(resource,mode,run_id,stage,attempt,snapshot,at) VALUES(?,?,?,?,?,?,?)",(res,mode,run,key,s["attempt"]+1,snap,now()))
                if invocation is not None:
                    invocation["budget_warnings"]=warnings
                    invocation["locks"]={self._display(run,r):m for r,m in need.items()}
                    self._event(run,key,"invocation",json.dumps(invocation))
                    if kind=="agent": self._use(run,key,"agent_invocations",1,invocation["runtime"])
        if refused:
            raise ValueError("Budget exhausted; no attempt used: "+"; ".join(refused))
        result=self._stage(run,key)
        if invocation is not None:
            result["invocation"]={k:v for k,v in invocation.items() if k!="state"}
        return result
    def finish(self,run,key,output,success,kind,attempt=None):
        try: return self._finish(run,key,output,success,kind,attempt)
        except StaleResult as e:
            with self.db: self._event(run,key,"stale-result",str(e)[:300])   # recorded, never applied
            raise
    def _finish(self,run,key,output,success,kind,attempt):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            s=self._stage(run,key)
            if attempt is not None and s["status"]!="running":
                raise StaleResult(f"Stage {key} is not running (status {s['status']}); the result for attempt {attempt} was rejected")
            if s["status"]!="running" or s["type"]!=kind:
                raise ValueError("Stage is not running with expected type")
            if attempt is not None and int(attempt)!=s["attempt"]:
                raise StaleResult(f"Stale result: attempt {attempt} was superseded (current attempt {s['attempt']})")
            if not output.strip():
                raise ValueError("Evidence required")
            before=self._setting(f"outside:{run}:{key}") if kind=="agent" else None
            if before:
                self._setting(f"outside:{run}:{key}",delete=True)
                after=self._outside(run,s); before=json.loads(before)
                moved=sorted(k for k in before if after.get(k)!=before[k])
                if success and moved:
                    success=False; output+="\nChanged outside the stage's assigned worktree during the stage: "+", ".join(moved)+" (an agent may write only its own run worktree; if you changed these yourself, retry the stage)"
            changed=self._moved(run,key)
            if success and changed:
                success=False; output+="\nRevision changed during the stage: "+", ".join(changed)+" (it read a revision that is no longer there)"
            if success:
                bad=self.check_paths(run)
                if bad:
                    success=False
                    output+="\nProtected paths changed: "+", ".join(bad)
            if success and kind=="agent" and s.get("repo"):
                for row in self.db.execute("SELECT guard FROM repairs WHERE run_id=? AND target=? AND decision='reopened' AND outcome='pending'",(run,key)).fetchall():
                    before,after=json.loads(row["guard"]),self._test_guard(self.status(run)["repos"][s["repo"]]["worktree"])
                    if after["asserts"]<before["asserts"] or after["skips"]>before["skips"]:
                        success=False
                        output+=f"\nRepair weakened tests: assertions {before['asserts']}->{after['asserts']}, skip/only markers {before['skips']}->{after['skips']}"
            routing=json.loads(self.db.execute("SELECT config FROM runs WHERE id=?",(run,)).fetchone()["config"]).get("routing")
            if success and kind=="agent" and s.get("agent")=="impact-analyst" and routing and routing.get("risk_names"):
                if "risk_gates" not in routing:  # routed before risk_gates were recorded: use the active policy
                    routing={**routing,"risk_gates":{k:v.get("gates",[]) for k,v in ((self.routing_policy() or {}).get("risks") or {}).items()}}
                problem=self._impact_problem(output,routing)
                if problem:
                    success=False; output+="\n"+problem
            if success and kind=="agent" and s.get("agent")=="planner" and any(x.get("check")=="db-migrate" for x in self._config(run)["stages"]):
                from .database import plan_problems
                problems=plan_problems(output)
                if problems: success=False; output+="\nPlan incomplete for an approved migration: "+"; ".join(problems)
            if self._config(run).get("governance"):
                success,output=self._governed_finish(run,s,kind,success,output)
            fingerprints={}
            if success and s.get("baseline"):
                fingerprints,problem=self._baseline(run,s)
                if problem:
                    success=False; fingerprints={}; output+="\n"+problem
                else:
                    output+="\nBaseline revision: "+", ".join(f"{k[5:]}@{v} (clean)" for k,v in fingerprints.items())
            if success and not s.get("baseline") and s.get("check")!="db-prereq" and (kind=="command" or s.get("agent") in {"qa","reviewer"}):  # prerequisites describe the environment, not the code
                fingerprints=self.fingerprints(run)
                if kind=="command":
                    fingerprints={s["repo"]:fingerprints[s["repo"]]}
            status="completed" if success else "failed"
            self._release(run,key)
            self.db.execute("UPDATE stages SET status=?,output=?,fingerprints=? WHERE run_id=? AND id=?",(status,output,json.dumps(fingerprints),run,key))
            self.db.execute("UPDATE repairs SET outcome=? WHERE run_id=? AND stage=? AND decision='reopened' AND outcome='pending'",(status,run,key))
            self._event(run,key,status,output[:300])
        return self._stage(run,key)
    @staticmethod
    def _impact_problem(output,routing):
        """Conservative gate on impact evidence: a classification is required, uncertainty stops the run, and risks the
        routing did not gate need a re-routed run (gates are fixed when a run is created)."""
        found=re.findall(r"^\W*risk flags\W*:\s*(.+?)\s*$",output,re.I|re.M)
        if not found:
            return "Impact evidence lacks a 'Risk flags:' line (none, uncertain, or comma-separated: "+", ".join(routing["risk_names"])+")"
        flags={f.strip().lower() for f in re.sub(r"[^\w,\-]"," ",found[-1]).split(",") if f.strip()}-{"none"}  # tolerate Markdown emphasis/code
        unknown=flags-set(routing["risk_names"])
        if unknown: return "Impact reported unknown risk flags: "+", ".join(sorted(unknown))
        if "uncertain" in flags:
            return "Impact could not classify risk reliably: investigate further before planning (retry the impact stage with the missing context, e.g. the real paths, consumers or schema)"
        # A reported risk is covered when the run already has every gate the policy requires for it.
        have=set(routing.get("gates") or [])
        uncovered=sorted(f for f in flags if f not in routing["risks"] and not set(routing["risk_gates"].get(f,["?"]))<=have)
        if uncovered:
            return "Impact found risks this run is not gated for: "+", ".join(uncovered)+". Start a new run so routing adds their gates (/factory start <spec> with --risks "+",".join(uncovered)+")"
        return None
    def _baseline(self,run,s):
        """Bind baseline evidence to the original revision: every repo it covers must be at its base commit, unchanged."""
        repos=self.status(run)["repos"]
        names=[s["repo"]] if s.get("repo") else sorted(repos)
        result={}
        for name in names:
            r=repos[name]
            head=git(r["worktree"],"rev-parse","HEAD")
            dirty=git(r["worktree"],"status","--porcelain","--untracked-files=all")
            if head!=r["base"] or dirty:
                return {},f"Baseline must run on the unchanged base revision {r['base'][:10]}: {name} is at {head[:10]}"+(" with uncommitted changes" if dirty else "")
            result["base:"+name]=r["base"]
        return result,None
    def approve(self,run,key,note):
        if not note.strip():
            raise ValueError("Approval note required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            s=self._stage(run,key)
            if s["type"]!="approval" or s["status"]!="ready":
                raise ValueError("Approval is not ready")
            bad=self.check_paths(run)
            if bad:
                raise ValueError("Protected paths changed: "+", ".join(bad))
            if s.get("noteRequired") and note.strip()==DEFAULT_APPROVAL_NOTE:
                raise ValueError(f"{key} needs an explicit note: what was decided or applied, where and by whom")
            current=self.fingerprints(run)
            st=self.status(run)
            for prior in st["stages"]:
                if prior["status"]=="completed":
                    for name,digest in json.loads(prior.get("fingerprints") or "{}").items():
                        if name.startswith("base:"):
                            if st["repos"][name[5:]]["base"]!=digest:
                                raise ValueError("Baseline evidence from "+prior["id"]+" is bound to another revision")
                        elif current.get(name)!=digest:
                            raise ValueError("Stale evidence from "+prior["id"]+"; reopen an upstream implementation stage and rerun checks")
            if review_of(s)=="final":
                open_=[x["id"] for x in st["stages"] if x["id"]!=key and x["status"]!="completed"]
                if open_: raise ValueError("Final approval needs every mandatory gate passed; not completed: "+", ".join(open_))
            c=self._config(run)
            if review_of(s)=="plan" and any(x.get("check")=="db-migrate" for x in c["stages"]):
                from .database import scope_of
                pre=self._setting("dbtarget:"+run)
                if not pre: raise ValueError("Plan approval needs the database prerequisites verified first (stage db-prerequisites)")
                scope,_=scope_of(self._plan_text(run))
                self._setting("dbauth:"+run,json.dumps({"review":key,"plan":hashlib.sha256(self._plan_text(run).encode()).hexdigest(),
                    "target":json.loads(pre)["fingerprint"],"scope":scope,"at":now()}))
                self._event(run,key,"migration-authorized",json.dumps({"target":json.loads(pre)["where"],"scope":[" ".join(x) for x in scope]})[:300])
            self.db.execute("UPDATE stages SET status='completed',output=? WHERE run_id=? AND id=?",(note,run,key))
            self._event(run,key,"human-approved",note[:300])
        return self._stage(run,key)
    def abandon(self,run,key,note):
        # Operator must first confirm the subprocess or agent has stopped.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            s=self._stage(run,key)
            if s["status"]!="running" or not note.strip():
                raise ValueError("Only a running stage can be abandoned, with an explanation")
            self._release(run,key)
            self.db.execute("UPDATE stages SET status='failed',output=? WHERE run_id=? AND id=?",(note,run,key))
            self._event(run,key,"abandoned",note[:300])
    def retry(self,run,key):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            s=self._stage(run,key)
            if self._setting("cancelled:"+run) is not None: raise ValueError("Run is cancelled; nothing can be retried")
            if s["status"]!="failed" or s["attempt"]>=3:
                raise ValueError("Only failed stages with attempts remaining can retry")
            self.db.execute("UPDATE stages SET status='pending' WHERE run_id=? AND id=?",(run,key))
            self._event(run,key,"retry")
    def reopen(self,run,key,note):
        # Explicit rework invalidates all downstream evidence, including approvals.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            state=self.status(run)
            target=self._stage(run,key)
            if not note.strip() or target["type"]!="agent" or target["status"]!="completed" or target["attempt"]>=3:
                raise ValueError("Choose a completed agent stage with attempts remaining and explain rework")
            if any(s["status"]=="running" for s in state["stages"]):
                raise ValueError("Cannot reopen while a stage is running")
            return self._invalidate(run,state,key,note)
    @staticmethod
    def _closure(stages,start,edge):
        # edge(stage) gives the ids a stage links to; returns every id reachable from start.
        by_id={s["id"]:s for s in stages}
        seen,todo=set(),[start]
        while todo:
            for nxt in edge(by_id[todo.pop()]):
                if nxt not in seen:
                    seen.add(nxt); todo.append(nxt)
        return seen
    def _invalidate(self,run,state,key,note):
        affected={key}|self._closure(state["stages"],key,lambda s:[x["id"] for x in state["stages"] if s["id"] in x.get("dependsOn",[])])
        for s in state["stages"]:
            if s["id"] in affected:
                if s["status"]=="running":
                    self._release(run,s["id"])
                    self._event(run,s["id"],"superseded",json.dumps({"attempt":s["attempt"],"note":note[:200]}))
                self.db.execute("UPDATE stages SET status='pending',output='',fingerprints='{}' WHERE run_id=? AND id=?",(run,s["id"]))
                self._event(run,s["id"],"invalidated",note[:300])
        return sorted(affected)
    def repair(self,run,key,classification):
        """Decide a bounded automatic repair for a failed test/review stage.
        Returns {"action":"reopened"|"pause", ...}; every decision is recorded."""
        c=classification
        need={"category":str,"responsible_stage":str,"evidence":str,"affected_files":list,"correction":str,"human_decision":bool}
        if not isinstance(c,dict) or any(not isinstance(c.get(k),t) for k,t in need.items()) or not all(isinstance(p,str) and p for p in c["affected_files"]):
            raise ValueError("Classification needs category, responsible_stage, evidence, affected_files, correction, human_decision")
        if c["category"] not in ROUTINE_FAILURES|HUMAN_FAILURES:
            raise ValueError("Unknown failure category: "+c["category"])
        if not c["evidence"].strip() or not c["correction"].strip():
            raise ValueError("Classification evidence and correction are required")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            state=self.status(run)
            failed=self._stage(run,key)
            if failed["status"]!="failed" or failed["type"]=="approval" or (failed["type"]=="agent" and failed.get("repo")):
                raise ValueError("Only a failed test or review stage can be repaired")
            running={s["id"] for s in state["stages"] if s["status"]=="running"}
            policy=state["failure_policy"]
            target=next((s for s in state["stages"] if s["id"]==c["responsible_stage"]),None)
            done=sum(1 for r in state["repairs"] if r["stage"]==key and r["decision"]=="reopened")
            limit=min(policy["maxRepairRounds"],MAX_REPAIR_ROUNDS,self._limit(run,"repair_rounds",MAX_REPAIR_ROUNDS))
            blocked=json.loads(self.db.execute("SELECT config FROM runs WHERE id=?",(run,)).fetchone()["config"])["blocked_paths"]
            protected=[p for p in c["affected_files"] if any(fnmatch.fnmatchcase(p.split(":",1)[-1].replace("\\","/"),b) for b in blocked)]
            reason=None
            blocker=re.search(r"^Blocker: (.+)$",failed["output"] or "",re.M)
            if blocker:
                reason="Exceptional blocker, operator decision required: "+blocker.group(1)[:200]
            elif c["human_decision"] or c["category"] in HUMAN_FAILURES:
                reason="Human decision required: "+c["category"]
            elif not policy["autoRepair"]:
                reason="Automatic repair disabled by workflow failurePolicy"
            elif done>=limit:
                reason=f"Automatic repair limit reached ({done}/{limit}) for {key}"
            elif protected:
                reason="Repair would touch protected paths: "+", ".join(protected)
            elif not target or target["type"]!="agent" or not target.get("repo"):
                reason="Responsible stage is not an implementation stage: "+c["responsible_stage"]
            elif target["id"] not in self._closure(state["stages"],key,lambda s:s.get("dependsOn",[])):
                reason="Responsible stage is not upstream of "+key
            elif target["status"]!="completed":
                reason="Responsible stage is not completed: "+target["id"]
            elif target["attempt"]>=3:
                reason="Responsible stage has no attempts left: "+target["id"]
            elif failed["attempt"]>=3:
                reason="Failed stage has no attempts left: "+key
            decision="pause" if reason else "reopened"
            reason=reason or f"Round {done+1}/{limit}: {c['correction']}"
            guard=None if decision=="pause" else json.dumps(self._test_guard(state["repos"][target["repo"]]["worktree"]))
            self.db.execute("INSERT INTO repairs(run_id,stage,target,round,category,decision,reason,classification,outcome,guard,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (run,key,c["responsible_stage"],None if decision=="pause" else done+1,c["category"],"escalated" if decision=="pause" else "reopened",reason,json.dumps(c),"needs-human" if decision=="pause" else "pending",guard,now()))
            if decision=="pause":
                self._event(run,key,"repair-escalated",reason[:300])
                return {"action":"pause","stage":key,"reason":reason}
            affected=self._invalidate(run,state,target["id"],f"Auto-repair of {key}: {reason}")
            superseded=sorted(running&set(affected))
            self._event(run,key,"auto-repair",json.dumps({"round":done+1,"target":target["id"],"category":c["category"],"affected":affected,"superseded":superseded})[:300])
        # Superseded stages were running: their agents or processes should be stopped; any late result is rejected as stale.
        return {"action":"reopened","stage":key,"target":target["id"],"round":done+1,"limit":limit,"invalidated":affected,"superseded":superseded}
    def command(self,run,key):
        spec=self._stage(run,key)
        if spec["type"]=="command" and spec["status"]=="ready":
            # Environment problems are the operator's, not code failures: refuse before claiming, so no attempt or repair is spent.
            from .doctor import readiness, failure_message
            ready=readiness(spec["repo"],self.status(run)["repos"][spec["repo"]].get("requires"))
            if not ready["ok"]:
                raise ValueError(f"Not ready to run {key}; no attempt used:\n"+failure_message(ready))
        s=self.claim(run,key,"command")
        repo=self.status(run)["repos"][s["repo"]]
        if s["check"] in DB_CHECKS:
            ok,output=self._database_stage(run,s,repo)
            return self.finish(run,key,output,ok,"command",s["attempt"])
        argv=repo["checks"][s["check"]]
        try:
            b=(self._config(run).get("governance") or {}).get("budgets",{}).get("stage_minutes")
            timeout=int(b["limit"]*60) if b and b["enforcement"]=="hard" else 600
            result=subprocess.run([executable(argv[0]),*argv[1:]],cwd=repo["worktree"],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=timeout)
            output=f"exit={result.returncode}\n"+result.stdout+"\n"+result.stderr
            ok=result.returncode==0
        except (OSError,subprocess.TimeoutExpired) as e:
            output=str(e)
            ok=False
        return self.finish(run,key,(output[:100]+"\n[... truncated ...]\n"+output[-23900:]) if len(output)>24000 else output,ok,"command",s["attempt"])

    def _database_stage(self,run,s,repo):
        """db-prereq: verify the local test database early. db-migrate: apply exactly the approved migration."""
        from . import database as d
        cfg=repo["database"]
        if s["check"]=="db-prereq":
            ok,lines,t=d.prerequisites(cfg,repo["worktree"])
            with self.db:
                if ok: self._setting("dbtarget:"+run,json.dumps({"fingerprint":t["fingerprint"],"where":t["where"],"at":now()}))
                else: self._setting("dbtarget:"+run,delete=True)
            return ok,"\n".join(lines+([] if ok else ["Blocker: prerequisites: the local test database is not ready (fix the items above, then retry this stage)"]))
        auth=self._migration_auth(run)
        if not auth:
            return False,"Blocker: no migration authorization: the plan review that approves this migration is missing, or the plan changed after approval"
        applied=json.loads(self._setting("dbapplied:"+run) or "{}")
        ok,lines,blocker,now_applied=d.migrate(cfg,repo["worktree"],repo["base"],auth,applied)
        if now_applied:   # applied to the database, even when a check after the upgrade failed: immutable from now on
            with self.db: self._setting("dbapplied:"+run,json.dumps({**applied,**now_applied}))
        lines.append("Approved scope: "+", ".join(" ".join(x) for x in auth["scope"]))
        return ok,"\n".join(lines+([f"Blocker: {blocker}"] if blocker else []))

    # ---- Resource locks (shared services across runs) and recovery after an interruption ----
    def _resources(self,run,c,s):
        """Resources a stage needs while it runs: {resource: read|write|exclusive}. Repository locks are per run (each
        run has its own worktrees); service and named locks are global (shared test environments)."""
        roles=(c.get("governance") or {}).get("roles") or {}
        need={}
        def services(repo):
            for svc in ((c["repos"][repo].get("requires") or {}).get("services") or []):
                need[f"svc:{svc.get('host','127.0.0.1')}:{svc['port']}"]="exclusive"
        for name in s.get("resources") or []: need["res:"+str(name)]="exclusive"
        if s["type"]=="command":
            need[f"repo:{run}:{s['repo']}"]="read"; services(s["repo"])
        elif s["type"]=="agent":
            perm=roles.get(s["agent"]) or {}
            writes=perm.get("writes") or ("own-repo" if s.get("repo") else "none")
            if s.get("repo") and writes!="none":
                need[f"repo:{run}:{s['repo']}"]="write"
            else:
                for repo in c["repos"]: need[f"repo:{run}:{repo}"]="read"
                if "shell" in (perm.get("tools") or (["shell"] if s["agent"]=="qa" else [])):
                    for repo in c["repos"]: services(repo)
        return need
    @staticmethod
    def _display(run,res):
        return re.sub(rf"^repo:{re.escape(run)}:","repo:",res)
    def _held(self):
        return [dict(r) for r in self.db.execute("SELECT resource,mode,run_id,stage FROM locks")]
    def _conflict(self,run,need,held):
        for h in held:
            mode=need.get(h["resource"])
            if mode and not (mode=="read" and h["mode"]=="read"):
                where="" if h["run_id"]==run else f" of run {h['run_id']}"
                return f"{self._display(run,h['resource'])} ({h['mode']}) held by {h['stage']}{where}"
        return None
    def _release(self,run,key):
        self.db.execute("DELETE FROM locks WHERE run_id=? AND stage=?",(run,key))
    def _moved(self,run,key):
        """Repositories whose content changed since this stage took its read lock (readers need a stable revision)."""
        rows=self.db.execute("SELECT resource,snapshot FROM locks WHERE run_id=? AND stage=? AND mode='read' AND snapshot IS NOT NULL",(run,key)).fetchall()
        if not rows: return []
        current=self.fingerprints(run)
        return sorted(r["resource"].split(":",2)[2] for r in rows if current.get(r["resource"].split(":",2)[2])!=r["snapshot"])
    def recover(self,run):
        """After an interruption: command stages whose owning process is gone are failed (never completed) and their
        locks released; running agent stages are listed for the operator, who confirms with abandon. Orphan locks are removed."""
        interrupted,operator=[],[]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for s in self.status(run)["stages"]:
                if s["status"]!="running": continue
                row=self.db.execute("SELECT detail,at FROM events WHERE run_id=? AND stage=? AND event='started' ORDER BY seq DESC LIMIT 1",(run,s["id"])).fetchone()
                try: owner=json.loads(row["detail"]) if row else {}
                except ValueError: owner={}
                if s["type"]=="command" and owner.get("host")==socket.gethostname() and owner.get("pid") and not process_alive(owner["pid"]):
                    note=f"Interrupted: the process that ran this stage (pid {owner['pid']}) is gone; no result was recorded. Retry the stage."
                    self._release(run,s["id"])
                    self.db.execute("UPDATE stages SET status='failed',output=? WHERE run_id=? AND id=?",(note,run,s["id"]))
                    self._event(run,s["id"],"interrupted",note)
                    interrupted.append({"stage":s["id"],"attempt":s["attempt"],"pid":owner["pid"]})
                else:
                    operator.append({"stage":s["id"],"type":s["type"],"attempt":s["attempt"],"claimed_at":row["at"] if row else None,
                                     "action":"confirm the agent or process has stopped, then: abandon <run> <stage> --note ..."})
            orphans=self.db.execute("DELETE FROM locks WHERE run_id=? AND NOT EXISTS (SELECT 1 FROM stages s WHERE s.run_id=locks.run_id AND s.id=locks.stage AND s.status='running' AND s.attempt=locks.attempt)",(run,)).rowcount
        return {"interrupted":interrupted,"needs_operator":operator,"released_orphan_locks":orphans}

    # ---- Governance (V2 Phase 4): budgets, runtime/model selection, permissions, authorizations, audit ----
    def _config(self,run):
        row=self.db.execute("SELECT config FROM runs WHERE id=?",(run,)).fetchone()
        if not row: raise ValueError("Unknown run")
        return json.loads(row["config"])
    def _govern(self,workflow,stages,repos,routing,runtime):
        """Snapshot for a new run: budgets, role permissions and the runtime (validated against every role's needs)."""
        from . import governance as gv
        g,rt=gv.load_governance(self.root),gv.load_runtimes(self.root)
        out={}
        if g: out["governance"]={"budgets":gv.budgets_for(g,workflow),"roles":g.get("roles") or {}}
        if rt:
            name=runtime or rt["default"]
            roles=sorted({s["agent"] for s in stages if s["type"]=="agent"})
            gv.check_runtime(rt,name,roles)
            from .routing import affected_paths
            out["runtime"]={"name":name,"tiers":rt["tiers"],"definition":rt["runtimes"][name],"selection":rt.get("selection") or {},"requires":rt.get("requires") or {}}
        elif runtime:
            raise ValueError("No policies/runtimes.yaml: cannot select runtime "+runtime)
        return out
    def _limit(self,run,name,ceiling):
        b=((self._config(run).get("governance") or {}).get("budgets") or {}).get(name)
        return min(ceiling,int(b["limit"])) if b and b["enforcement"]=="hard" else ceiling
    def _use(self,run,stage,metric,amount,source):
        self.db.execute("INSERT INTO usage(run_id,stage,metric,amount,source,at) VALUES(?,?,?,?,?,?)",(run,stage,metric,amount,source,now()))
    def _used(self,run,metric):
        return self.db.execute("SELECT COALESCE(SUM(amount),0) FROM usage WHERE run_id=? AND metric=?",(run,metric)).fetchone()[0]
    def budget_status(self,run):
        """Every configured budget with its consumption. Metered budgets without runtime telemetry are 'unmetered'."""
        from .governance import TELEMETRY
        c=self._config(run); g=c.get("governance")
        if not g: return {"governed":False,"note":"run predates governance: built-in limits only (3 attempts per stage, 2 repair rounds)"}
        caps=set(((c.get("runtime") or {}).get("definition") or {}).get("capabilities") or [])
        st=self.status(run); started=datetime.fromisoformat(st["created"])
        running=[(s["id"],self._claimed_at(run,s["id"])) for s in st["stages"] if s["status"]=="running"]
        result=[]
        for name,b in sorted(g["budgets"].items()):
            item={"budget":name,"limit":b["limit"],"enforcement":b["enforcement"]}
            if name in TELEMETRY:
                item["metered"]=TELEMETRY[name] in caps
                item["used"]=self._used(run,name) if item["metered"] else None
            elif name=="agent_invocations": item["used"]=self._used(run,name)
            elif name=="stage_attempts": item["used"]=max((s["attempt"] for s in st["stages"]),default=0); item["scope"]="highest per stage"
            elif name=="repair_rounds":
                rounds=[sum(1 for r in st["repairs"] if r["stage"]==k and r["decision"]=="reopened") for k in {r["stage"] for r in st["repairs"]}]
                item["used"]=max(rounds,default=0); item["scope"]="highest per failed stage"
            elif name=="run_minutes": item["used"]=(self.clock()-started).total_seconds()/60
            elif name=="stage_minutes":
                item["used"]=max(((self.clock()-datetime.fromisoformat(at)).total_seconds()/60 for _,at in running if at),default=0); item["scope"]="running stage"
            item["exhausted"]=item.get("used") is not None and item["used"]>=b["limit"]
            if isinstance(item.get("used"),float): item["used"]=int(item["used"]) if item["used"].is_integer() else round(item["used"],2)
            result.append(item)
        return {"governed":True,"runtime":(c.get("runtime") or {}).get("name"),"budgets":result}
    def _budget_gate(self,run,key,kind):
        """(refusals, warnings) for claiming `key` now. Hard budgets refuse; advisory ones warn."""
        refused,warnings=[],[]
        for b in self.budget_status(run)["budgets"]:
            name=b["budget"]
            if name in ("stage_attempts","repair_rounds","stage_minutes") or b.get("used") is None: continue  # enforced elsewhere / unmetered
            if name=="agent_invocations" and kind!="agent": continue
            if b["exhausted"]:
                msg=f"{name} {b['used']}/{b['limit']}"
                (refused if b["enforcement"]=="hard" else warnings).append(msg)
        return refused,warnings
    def _claimed_at(self,run,key):
        row=self.db.execute("SELECT at FROM events WHERE run_id=? AND stage=? AND event='started' ORDER BY seq DESC LIMIT 1",(run,key)).fetchone()
        return row["at"] if row else None
    def _git_state(self,run):
        state={}
        fps=self.fingerprints(run)
        for name,r in self.status(run)["repos"].items():
            try: branch=git(r["worktree"],"symbolic-ref","--short","HEAD")
            except ValueError: branch="(detached)"
            state[name]={"head":git(r["worktree"],"rev-parse","HEAD"),"branch":branch,"remotes":git(r["worktree"],"remote","-v"),"content":fps[name]}
        return state
    def _invocation(self,run,s,runtime):
        """Runtime and model for an agent stage (fixed runtime per run: never switched), plus the repository state to compare after."""
        from . import governance as gv
        from .routing import affected_paths
        c=self._config(run); rt=c.get("runtime")
        out={"stage":s["id"],"kind":s["type"],"attempt":s["attempt"]+1,"runtime":None,"model":None,"state":self._git_state(run)}
        if not rt:
            if runtime: raise ValueError("This run has no runtime configuration; it predates policies/runtimes.yaml")
            return out
        if runtime and runtime!=rt["name"]:
            raise ValueError(f"Run was created for runtime '{rt['name']}', not '{runtime}'; refusing to switch providers (start a new run)")
        if s["type"]=="agent":
            policy={"tiers":rt["tiers"],"runtimes":{rt["name"]:rt["definition"]},"selection":rt["selection"],"requires":rt["requires"]}
            gv.check_runtime(policy,rt["name"],[s["agent"]])
            risks=sorted(((c.get("routing") or {}).get("risks") or {}))
            level=gv.complexity(c["repos"],affected_paths(self.db.execute("SELECT spec FROM runs WHERE id=?",(run,)).fetchone()["spec"]))
            out.update(gv.select_model(policy,rt["name"],s["agent"],risks,level),complexity=level,role=s["agent"])
        else:
            out["runtime"]="engine"
        return out
    def _writer_roles(self,run,key,since):
        """{repo: roles of the other stages that held its write lock while this stage ran}."""
        out={}
        for r in self.db.execute("SELECT seq,stage,detail FROM events WHERE run_id=? AND event='invocation' AND stage!=?",(run,key)):
            d=json.loads(r["detail"]); locks=d.get("locks") or {}
            end=self.db.execute("SELECT seq FROM events WHERE run_id=? AND stage=? AND seq>? AND event IN ('completed','failed','abandoned','superseded','interrupted','invalidated') ORDER BY seq LIMIT 1",(run,r["stage"],r["seq"])).fetchone()
            if end is not None and end["seq"]<=since: continue
            for x,m in locks.items():
                if m=="write" and x.startswith("repo:"): out.setdefault(x[5:],set()).add(d.get("role"))
        return out
    def _write_log(self,since):
        """File writes the host's hook saw in factory worktrees since `since` (kind=write entries)."""
        path=self.state/"audit"/"writes.jsonl"
        if not path.is_file(): return []
        out=[]
        for line in path.read_text(encoding="utf-8",errors="replace").splitlines():
            try: e=json.loads(line)
            except ValueError: continue
            if e.get("at","")>=since: out.append(e)
        return out
    def _concurrent_writers(self,run,key,since):
        """Repositories another stage of this run held a write lock on while this stage ran (claimed after event `since`
        or still holding it then). Their changes belong to that stage and are checked against its own write scope."""
        out=set()
        for r in self.db.execute("SELECT seq,stage,detail FROM events WHERE run_id=? AND event='invocation' AND stage!=?",(run,key)):
            locks=json.loads(r["detail"]).get("locks") or {}
            repos={x[5:] for x,m in locks.items() if m=="write" and x.startswith("repo:")}
            if not repos: continue
            end=self.db.execute("SELECT seq FROM events WHERE run_id=? AND stage=? AND seq>? AND event IN ('completed','failed','abandoned','superseded','interrupted','invalidated') ORDER BY seq LIMIT 1",(run,r["stage"],r["seq"])).fetchone()
            if end is None or end["seq"]>since: out|=repos
        return out
    def _governed_finish(self,run,s,kind,success,output):
        """Post-execution controls: stage duration, role write scope and Git integrity, sensitive operations seen by the host hook."""
        c=self._config(run); g=c["governance"]
        row=self.db.execute("SELECT seq,detail,at FROM events WHERE run_id=? AND stage=? AND event='invocation' ORDER BY seq DESC LIMIT 1",(run,s["id"])).fetchone()
        if not row: return success,output
        inv,claimed=json.loads(row["detail"]),row["at"]
        others=self._concurrent_writers(run,s["id"],row["seq"])
        seconds=(self.clock()-datetime.fromisoformat(claimed)).total_seconds()
        self._use(run,s["id"],"stage_seconds",round(seconds,1),"engine-clock")
        b=g["budgets"].get("stage_minutes")
        if b and seconds>b["limit"]*60:
            msg=f"Stage duration {seconds/60:.1f} min exceeded the {b['limit']} min budget ({b['enforcement']})"
            self._event(run,s["id"],"budget-exceeded",msg)
            if b["enforcement"]=="hard" and kind=="agent": success=False
            output+="\n"+msg
        violations=[]
        before,after=inv["state"],self._git_state(run)
        for name,was in before.items():
            now_=after.get(name,{})
            for field in ("head","branch","remotes"):
                if now_.get(field)!=was[field]:
                    violations.append(f"{name}: {field} changed ({'commits, history rewrites and branch or remote changes are not allowed in a stage' if field!='remotes' else 'remote configuration changed'})")
        if kind=="agent":
            role=(g.get("roles") or {}).get(s["agent"]) or {"writes":"none"}  # unknown roles are read-only
            allowed={s["repo"]} if role["writes"]=="own-repo" and s.get("repo") else set()
            for name,was in before.items():
                if name not in allowed and name not in others and after.get(name,{}).get("content")!=was["content"]:
                    violations.append(f"{name}: role {s['agent']} may not change this worktree (writes: {role['writes']})")
            # A repository excused because another stage held its write lock: the host's file-write log can still show
            # this role writing there. Only edits through the host's edit tools are logged; shell writes are not.
            owners=self._writer_roles(run,s["id"],row["seq"])
            for name in sorted(others-allowed):
                if s["agent"] in owners.get(name,set()): continue   # same role on both sides: not attributable
                worktree=c["repos"][name]["worktree"]
                hits=[w for w in self._write_log(claimed) if w.get("agent")==s["agent"] and inside(w.get("path"),worktree)]
                if hits: violations.append(f"{name}: role {s['agent']} wrote {hits[0]['path']} (host write log) while another stage held this repository")
        for entry in self._hook_log(claimed):
            kind_="permission-violation" if entry.get("decision")=="blocked" else "authorized-operation"
            self._event(run,s["id"],kind_,json.dumps({"source":"pre-tool-hook",**{k:entry.get(k) for k in ("at","tool","categories","decision","command")}}))
        for v in violations:
            self._event(run,s["id"],"permission-violation",json.dumps({"source":"post-execution","violation":v}))
        if violations:
            success=False; output+="\nPermission violations: "+"; ".join(violations)
        return success,output
    def _hook_log(self,since):
        """Sensitive commands the runtime's pre-execution hook saw since `since` (it writes <state>/audit/commands.jsonl)."""
        path=self.state/"audit"/"commands.jsonl"
        if not path.is_file(): return []
        out=[]
        for line in path.read_text(encoding="utf-8",errors="replace").splitlines():
            try: e=json.loads(line)
            except ValueError: continue
            if e.get("at","")>=since and e.get("categories"): out.append(e)
        return out
    def report_usage(self,run,key,metric,amount,source):
        """Usage reported by the runtime's own telemetry; refused when the run's runtime does not declare that telemetry."""
        from .governance import TELEMETRY
        import math
        if metric not in TELEMETRY: raise ValueError("metric must be tokens or cost_usd")
        if isinstance(amount,bool) or not isinstance(amount,(int,float)) or not math.isfinite(amount) or amount<0:
            raise ValueError("amount must be a non-negative number")
        if not str(source).strip(): raise ValueError("source is required (where the runtime reported it)")
        c=self._config(run); rt=c.get("runtime")
        caps=set(((rt or {}).get("definition") or {}).get("capabilities") or [])
        if TELEMETRY[metric] not in caps:
            raise ValueError(f"Runtime {(rt or {}).get('name') or '(none)'} does not declare {TELEMETRY[metric]}; refusing unverifiable {metric} figures")
        self._stage(run,key)
        if not self.db.execute("SELECT 1 FROM events WHERE run_id=? AND stage=? AND event='invocation'",(run,key)).fetchone():
            raise ValueError(f"Stage {key} has no recorded invocation")
        with self.db:
            self._use(run,key,metric,amount,source)
            self._event(run,key,"usage-reported",json.dumps({"metric":metric,"amount":amount,"source":source}))
        return self.budget_status(run)
    def authorize(self,category,note,minutes=30,run=None,operation=None,repo=None):
        """Operator grant for one authorizable sensitive operation, used once. Unscoped grants are used by the host hook
        (e.g. a migration command); scoped ones (operation + repository of a run) only by that engine operation."""
        from .governance import load_governance
        g=load_governance(self.root) or {}
        cat=(g.get("sensitive") or {}).get(category)
        if not cat: raise ValueError("Unknown sensitive category: "+category)
        if not cat.get("authorizable"): raise ValueError(f"{category} cannot be authorized through the factory; do it yourself outside it")
        if not note.strip(): raise ValueError("Say what is authorized, where and why")
        if not 1<=int(minutes)<=240: raise ValueError("minutes must be 1-240")
        scope=None
        if operation or repo:
            from .publish import OPERATIONS
            if category!="remote-write" or operation not in OPERATIONS or not repo:
                raise ValueError("Scoped authorization is remote-write with --operation "+"|".join(OPERATIONS)+" and --repo")
            if not run: raise ValueError("Select the feature first: a scoped authorization belongs to one run")
            if repo not in self._config(run)["repos"]: raise ValueError(f"Repository {repo} is not part of the selected run")
            scope=f"{operation}:{repo}"
        from datetime import timedelta
        expires=(datetime.now(timezone.utc)+timedelta(minutes=int(minutes))).isoformat()
        with self.db:
            self.db.execute("INSERT INTO grants(category,run_id,note,granted_at,expires_at,scope) VALUES(?,?,?,?,?,?)",(category,run,note,now(),expires,scope))
            if run: self._event(run,None,"authorization-granted",json.dumps({"category":category,"scope":scope,"note":note,"expires":expires}))
        return {"category":category,"scope":scope,"expires_at":expires,"run":run}
    def use_grant(self,category,command,scope=None,run=None):
        """Consume one unused, unexpired grant. Unscoped use (the hook) never consumes a scoped grant; scoped use needs
        a grant for exactly that operation, repository and run."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if scope: row=self.db.execute("SELECT seq,run_id FROM grants WHERE category=? AND scope=? AND run_id=? AND used_at IS NULL AND expires_at>? ORDER BY seq LIMIT 1",(category,scope,run,now())).fetchone()
            else: row=self.db.execute("SELECT seq,run_id FROM grants WHERE category=? AND scope IS NULL AND used_at IS NULL AND expires_at>? ORDER BY seq LIMIT 1",(category,now())).fetchone()
            if not row: return False
            self.db.execute("UPDATE grants SET used_at=?,used_for=? WHERE seq=?",(now(),command[:500],row["seq"]))
            if row["run_id"]: self._event(row["run_id"],None,"authorization-used",json.dumps({"category":category,"scope":scope,"command":command[:500]}))
        return True
    def audit(self,run):
        """Sanitized machine-readable audit record of one run. Evidence text is summarized by length and hash, never copied."""
        from .governance import redact_all
        st=self.status(run); c=self._config(run)
        env=[n for r in c["repos"].values() for n in ((r.get("requires") or {}).get("env") or [])]
        def detail(e):
            try: return json.loads(e["detail"])
            except ValueError: return e["detail"]
        events=[{"seq":e["seq"],"at":e["at"],"stage":e["stage"],"event":e["event"],"detail":detail(e)} for e in st["events"]]
        for e in events:
            if e["event"]=="invocation" and isinstance(e["detail"],dict):
                e["detail"]={k:v for k,v in e["detail"].items() if k!="state"}
                e["detail"]["repos_at_claim"]={k:{"head":v["head"],"branch":v["branch"]} for k,v in json.loads(next(x["detail"] for x in st["events"] if x["seq"]==e["seq"]))["state"].items()}
        record={"schema":"factory-audit/1","exported_at":now(),
            "run":{"id":run,"title":st["title"],"workflow":st["workflow"],"created":st["created"],"status":st["status"],"pending_action":st["pending_action"],"runtime":st["runtime"]},
            "routing":st["routing"],"governance":st["governance"],"budgets":self.budget_status(run),
            "repos":{k:{"base":v["base"],"branch":v.get("branch")} for k,v in st["repos"].items()},
            "stages":[{"id":s["id"],"type":s["type"],"agent":s.get("agent"),"repo":s.get("repo"),"gate":bool(s.get("gate")),"status":s["status"],"attempt":s["attempt"],
                       "evidence":{"chars":len(s["output"]),"sha256":hashlib.sha256(s["output"].encode()).hexdigest()}} for s in st["stages"]],
            "invocations":[e for e in events if e["event"]=="invocation"],
            "approvals":[e for e in events if e["event"] in ("human-approved","human-rejected","checkpoint-presented")],
            "repairs":[{k:r[k] for k in ("seq","at","stage","target","round","category","decision","reason","outcome")} for r in st["repairs"]],
            "policy_decisions":[e for e in events if e["event"] in ("routed","budget-refused","budget-exceeded","authorization-granted","authorization-used","superseded","stale-result","interrupted")],
            "publishing":[e for e in events if e["event"] in ("commit-prepared","committed","pushed","pr-opened")],
            "operator_actions":[e for e in events if e["event"] in ("operator-action","paused","resumed","cancelled","retry","abandoned","operator-reopened")],
            "permission_violations":[e for e in events if e["event"]=="permission-violation"],
            "usage":[dict(r) for r in self.db.execute("SELECT stage,metric,amount,source,at FROM usage WHERE run_id=? ORDER BY seq",(run,))],
            "events":events}
        record,n=redact_all(record,env)
        record["redactions"]=n
        return record

    # ---- Operator layer: active run, resolution, pause and checkpoint-bound decisions ----
    def _setting(self,key,value=...,delete=False):
        if delete:
            self.db.execute("DELETE FROM settings WHERE key=?",(key,)); return None
        if value is ...:
            row=self.db.execute("SELECT value FROM settings WHERE key=?",(key,)).fetchone()
            return row["value"] if row else None
        self.db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,value))
    @staticmethod
    def _pending(overall,stages,paused):
        running=[s["id"] for s in stages if s["status"]=="running"]
        failed=[s["id"] for s in stages if s["status"]=="failed"]
        approvals=[s["id"] for s in stages if s["status"]=="ready" and s["type"]=="approval"]
        ready=[s["id"] for s in stages if s["status"]=="ready"]
        if overall=="completed": return "Done"
        if overall=="cancelled": return "Cancelled"
        if failed: return "Needs attention: "+", ".join(failed)+" failed"
        if running: return ("Pausing after "+running[0]+" finishes") if paused else "Running: "+running[0]
        if paused: return "Paused"
        if approvals: return "Awaiting approval: "+", ".join(approvals)
        return ("Ready: "+", ".join(ready)) if ready else "Waiting"
    def selected(self):
        return self._setting("active_run")
    def start(self,workflow,spec,config_file=None,switch=False,risks=(),runtime=None):
        """Create a run and select it. Refuses to move the selection off an unfinished feature unless switch=True.
        With policies/routing.yaml and a spec carrying intent/repos metadata, the router decides; workflow is then an override."""
        text=Path(spec).read_text(encoding="utf-8")
        meta=spec_meta(text)
        decision=None
        if meta.get("repos") and meta["intent"]!="spec-only" and self.routing_policy():
            decision=self.plan_route(meta["intent"],meta["repos"],text,[*meta["risks"],*risks],workflow,config_file)
            workflow=decision["workflow"]
        elif workflow is None:
            workflow=self.choose_workflow(self._slots_of(meta["repos"],config_file)) if meta.get("repos") else "feature"
        self._guard_selection(switch)
        run=self.create(workflow,spec,config_file,decision and decision["repos"],decision,runtime,meta.get("repos") or None)
        self.select(run)
        return run
    def _guard_selection(self,switch):
        sel=self.selected()
        if sel and not switch and self.db.execute("SELECT 1 FROM runs WHERE id=?",(sel,)).fetchone():
            st=self.status(sel)
            if st["status"]!="completed":
                raise ValueError(f"Selected feature '{st['title']}' is still {st['status']} ({st['pending_action']}); confirm switching to the new feature, or save the spec only")
    def _find(self,ref,runs):
        # ref = list number (as shown by `list`), exact run id, or a unique part of the feature title.
        ref=str(ref).strip()
        if ref.isdigit() and 1<=int(ref)<=len(runs) and not any(r["id"]==ref for r in runs):
            return runs[int(ref)-1]
        exact=[r for r in runs if r["id"]==ref]
        hits=exact or [r for r in runs if ref.lower() in r["title"].lower()]
        if len(hits)==1: return hits[0]
        if not hits: raise ValueError(f"No feature matches '{ref}'")
        raise NeedsSelection("match '"+ref+"'",hits)
    def select(self,ref):
        runs=self.runs()
        run=self._find(ref,runs)
        with self.db:
            self._setting("active_run",run["id"])
            self._event(run["id"],None,"selected",run["title"][:300])
        return self.status(run["id"])
    @staticmethod
    def ineligible(st,op):
        """Why run state st cannot do op, or None if it can."""
        if op in ("status","switch","list"): return None
        if st["status"]=="cancelled": return "is cancelled"
        if op=="cancel":
            if st["status"]=="completed": return "is completed"
            return "has a stage running; wait for it to finish or abandon it first" if any(s["status"]=="running" for s in st["stages"]) else None
        if op=="resume": return "is completed" if st["status"]=="completed" else None
        if op=="pause":
            return "is completed" if st["status"]=="completed" else "is already paused" if st["paused"] else None
        if op=="reopen":
            if any(s["status"]=="running" for s in st["stages"]): return "has a stage running; wait for it to finish"
            return None if Factory.reopenable(st) else "has no completed agent stage that can be reopened"
        if op in ("approve","reject","checkpoint"):
            if any(s["type"]=="approval" and s["status"]=="ready" for s in st["stages"]): return None
            return "has no checkpoint waiting for approval ("+st["pending_action"]+")"
        raise ValueError("Unknown operation: "+op)
    def resolve(self,op,ref=None):
        runs=self.runs()
        if ref:
            st=self._find(ref,runs)
        else:
            active=self.selected()
            st=next((r for r in runs if r["id"]==active),None)
            if not st:
                fits=[r for r in runs if not self.ineligible(r,op)]
                if len(fits)>1: raise NeedsSelection(op,fits)
                if not fits:
                    why="; ".join(f"'{r['title']}' {self.ineligible(r,op)}" for r in runs)
                    raise ValueError(f"No feature can {op}: "+(why or "no features yet; start one with /factory start <spec>"))
                return self.select(fits[0]["id"])
        reason=self.ineligible(st,op)
        if reason:
            # Never fall back to another run: the operator chose this one.
            raise ValueError(f"{'Selected f' if not ref else 'F'}eature '{st['title']}' {reason}. Use /factory switch to choose another feature.")
        return st
    def pause(self,run,note="Paused by operator"):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")   # re-checked under the write lock: concurrent requests cannot double-apply
            st=self.status(run)
            reason=self.ineligible(st,"pause")
            if reason: raise ValueError(f"Feature '{st['title']}' {reason}")
            self._setting("paused:"+run,note)
            self._event(run,None,"paused",note[:300])
        return self.status(run)
    def resume(self,run):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            st=self.status(run)
            reason=self.ineligible(st,"resume")
            if reason: raise ValueError(f"Feature '{st['title']}' {reason}")
            if st["paused"]:
                self._setting("paused:"+run,delete=True)
                self._event(run,None,"resumed")
        return self.status(run)
    def cancel(self,run,note):
        """Stop a task for good: no stage can start afterwards. Refused while a stage runs (stop or abandon it first).
        Worktrees, evidence and history are kept; nothing is deleted."""
        if not note.strip(): raise ValueError("A reason is required to cancel")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            st=self.status(run)
            reason=self.ineligible(st,"cancel")
            if reason: raise ValueError(f"Feature '{st['title']}' {reason}")
            self._setting("cancelled:"+run,note[:300])
            if self._setting("active_run")==run: self._setting("active_run",delete=True)
            self._event(run,None,"cancelled",note[:300])
        return self.status(run)

    # ---- Request inbox (V2 Phase 6): a dashboard records a request; a runtime session takes it into intake ----
    def submit_request(self,text,intent="auto",source="dashboard"):
        text=str(text).strip()
        if not text or len(text)>4000: raise ValueError("Request text must be 1-4000 characters")
        if intent!="auto" and intent not in INTENTS: raise ValueError(f"Unknown intent '{intent}' (use auto or one of: {', '.join(sorted(INTENTS))})")
        with self.db:
            cur=self.db.execute("INSERT INTO requests(text,intent,source,status,created) VALUES(?,?,?,'queued',?)",(text,intent,source,now()))
        return self.request(cur.lastrowid)
    def request(self,rid):
        row=self.db.execute("SELECT * FROM requests WHERE id=?",(rid,)).fetchone()
        if not row: raise ValueError(f"Unknown request {rid}")
        return dict(row)
    def requests(self,status=None):
        q="SELECT * FROM requests"+(" WHERE status=?" if status else "")+" ORDER BY id"
        return [dict(r) for r in self.db.execute(q,(status,) if status else ())]
    def take_request(self,rid,runtime):
        """A runtime session claims a queued request for intake (exactly once)."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            r=self.request(rid)
            if r["status"]!="queued": raise ValueError(f"Request {rid} is {r['status']}, not queued")
            self.db.execute("UPDATE requests SET status='in-intake',runtime=?,taken=? WHERE id=?",(runtime,now(),rid))
        return self.request(rid)
    def close_request(self,rid,status,note="",task_id=None,run=None):
        if status not in ("started","spec-saved","declined"): raise ValueError("status must be started, spec-saved or declined")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            r=self.request(rid)
            if r["status"]!="in-intake": raise ValueError(f"Request {rid} is {r['status']}; only a request in intake can be closed")
            self.db.execute("UPDATE requests SET status=?,note=?,task_id=?,run_id=?,closed=? WHERE id=?",(status,note[:500],task_id,run,now(),rid))
        return self.request(rid)
    def operator_action(self,run,action,detail,source):
        """Audit record of a state-changing operator request made outside the CLI (e.g. the dashboard)."""
        with self.db: self._event(run,None,"operator-action",json.dumps({"source":source,"action":action,**detail})[:1000])
    def annotate_hook_log(self,refers_to_at,note):
        """Append an explicit, attributed annotation to the host hook log. History is never rewritten."""
        if not note.strip() or not refers_to_at.strip(): raise ValueError("Give the entry's at timestamp and a note")
        path=self.state/"audit"/"commands.jsonl"; path.parent.mkdir(parents=True,exist_ok=True)
        entry={"at":now(),"annotation":note[:500],"refers_to_at":refers_to_at}
        with path.open("a",encoding="utf-8") as f: f.write(json.dumps(entry)+"\n")
        return entry
    def hook_log(self,limit=200):
        """Recent host hook log entries with their annotations attached (read-only)."""
        path=self.state/"audit"/"commands.jsonl"
        if not path.is_file(): return []
        rows=[]
        for line in path.read_text(encoding="utf-8",errors="replace").splitlines():
            try: rows.append(json.loads(line))
            except ValueError: continue
        notes={}
        for e in rows:
            if "annotation" in e: notes.setdefault(e.get("refers_to_at"),[]).append({"at":e["at"],"note":e["annotation"]})
        out=[{**e,"annotations":notes.get(e.get("at"),[])} for e in rows if "annotation" not in e and e.get("categories")]
        return out[-limit:]
    def _checkpoint_stage(self,st):
        ready=[s["id"] for s in st["stages"] if s["type"]=="approval" and s["status"]=="ready"]
        if not ready: raise ValueError(f"Feature '{st['title']}' has no checkpoint waiting for approval")
        if len(ready)>1: raise ValueError(f"Feature '{st['title']}' has several checkpoints ready ({', '.join(ready)}); refusing to guess")
        return ready[0]
    def _token(self,run,stage):
        # Binds a decision to the code (fingerprints) and evidence (every other stage's state and output) shown to the operator.
        st=self.status(run)
        evidence=[(s["id"],s["status"],s["attempt"],hashlib.sha256(s["output"].encode()).hexdigest()) for s in st["stages"] if s["id"]!=stage]
        blob=json.dumps({"run":run,"stage":stage,"code":self.fingerprints(run),"evidence":evidence},sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:12]
    def checkpoint(self,run):
        """Present the pending checkpoint; the next approve/reject is bound to exactly this state."""
        st=self.status(run)
        stage=self._checkpoint_stage(st)
        token=self._token(run,stage)
        with self.db:
            self._setting("checkpoint:"+run,json.dumps({"stage":stage,"token":token,"at":now()}))
            self._event(run,stage,"checkpoint-presented",token)
        done=[{"stage":s["id"],"attempt":s["attempt"]} for s in st["stages"] if s["status"]=="completed"]
        from .views import review
        report=review(self,run,stage)
        return {"title":st["title"],"stage":stage,"review":report["review"],"token":token,"completed":done,"repairs":len(st["repairs"]),"report":report["markdown"]}
    @staticmethod
    def reopenable(st):
        """Completed agent stages with attempts left, in workflow order (what reopen accepts)."""
        return [s for s in st["stages"] if s["type"]=="agent" and s["status"]=="completed" and s["attempt"]<3]
    @staticmethod
    def rejection(st):
        """Feedback of a still-failed rejected checkpoint, if any: the default rework note."""
        prefix="Rejected by operator: "
        return next((s["output"][len(prefix):] for s in reversed(st["stages"])
                     if s["type"]=="approval" and s["status"]=="failed" and s["output"].startswith(prefix)),None)
    def op_reopen(self,run,ref=None,note=None):
        """Operator rework: reopen a stage by id or list number; no ref lists the choices.
        The note defaults to the feedback of the rejected checkpoint."""
        st=self.status(run)
        stages=self.reopenable(st)
        feedback=self.rejection(st)
        choices=[{"n":i+1,"stage":s["id"],"agent":s.get("agent"),"repo":s.get("repo"),"attempt":s["attempt"]} for i,s in enumerate(stages)]
        if not ref:
            raise NeedsStage(f"Choose the stage of '{st['title']}' to reopen: /factory reopen <number|stage> [note]",choices,feedback)
        ref=str(ref).strip()
        target=next((s for s in stages if s["id"]==ref),None) or (stages[int(ref)-1] if ref.isdigit() and 1<=int(ref)<=len(stages) else None)
        if not target:
            names=", ".join(s["id"] for s in stages) or "none"
            raise ValueError(f"'{ref}' is not a reopenable stage of '{st['title']}' (choose from: {names})")
        note=(note or "").strip() or feedback
        if not note: raise ValueError("Say what to rework: /factory reopen "+target["id"]+" <note>")
        affected=self.reopen(run,target["id"],note)
        with self.db: self._event(run,target["id"],"operator-reopened",note[:300])
        return {"reopened":target["id"],"note":note,"invalidated":affected}
    def decide(self,run,verdict,note,token=None):
        """Operator approve/reject of the presented checkpoint. Stale, unpresented or ambiguous decisions are refused."""
        if verdict not in ("approve","reject"): raise ValueError("verdict must be approve or reject")
        if not note.strip(): raise ValueError("A note is required" if verdict=="approve" else "Rejection feedback is required")
        st=self.status(run)
        stage=self._checkpoint_stage(st)
        raw=self._setting("checkpoint:"+run)
        shown=json.loads(raw) if raw else None
        if not shown or shown["stage"]!=stage:
            raise ValueError(f"Checkpoint '{stage}' of '{st['title']}' has not been presented; show it with /factory status first")
        if token and token!=shown["token"]:
            raise ValueError(f"Token {token} does not match the checkpoint last presented ({shown['token']}); refusing")
        if self._token(run,stage)!=shown["token"]:
            raise ValueError(f"Stale checkpoint: code or evidence of '{st['title']}' changed since '{stage}' was presented; review it again")
        if verdict=="approve":
            self.approve(run,stage,note)
        else:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("UPDATE stages SET status='failed',output=? WHERE run_id=? AND id=?",("Rejected by operator: "+note,run,stage))
                self._event(run,stage,"human-rejected",note[:300])
        with self.db:
            self._setting("checkpoint:"+run,delete=True)
        return self.status(run)

    # ---- Natural-language intake: deterministic half (the skill writes the spec text) ----
    def _slots_of(self,repos,config_file=None):
        path=Path(config_file or self.root/"repositories.local.yaml")
        return slots_of(self.registry(path) if path.is_file() else {},repos)
    def registry(self,config_file=None):
        return load_yaml(Path(config_file or self.root/"repositories.local.yaml")).get("repositories",{})
    def workflows(self):
        result={}
        for path in sorted((self.root/"workflows").glob("*.yaml")):
            stages=validate_workflow(load_yaml(path))
            result[path.stem]=sorted({s["repo"] for s in stages if "repo" in s})
        return result
    def routing_policy(self):
        from .routing import load_policy
        return load_policy(self.root)
    def plan_route(self,intent,repos,spec_text,risks=(),override=None,config_file=None):
        """Routing decision; writes nothing but the dependency-graph cache. None-policy installs keep V1 repo-set selection."""
        from .routing import decide
        from .governance import load_local
        policy=self.routing_policy()
        want=self._slots_of(repos,config_file)
        if not policy:
            return {"route":None,"workflow":override or self.choose_workflow(want),"repos":want,"targets":sorted(set(repos)),"risks":{},"advisory":{},
                    "reasons":["no policies/routing.yaml: workflow chosen by repository set"],"override":bool(override)}
        stages={p.stem:validate_workflow(load_yaml(p)) for p in sorted((self.root/"workflows").glob("*.yaml"))}
        return {**decide(policy,intent,want,spec_text,risks,stages,override,self.inspect(repos,spec_text,config_file)),"targets":sorted(set(repos))}
    def inspect(self,repos,spec_text,config_file=None):
        """Deterministic evidence for routing: which Affected-components paths exist at each repo's base, and their direct importers."""
        from . import graph
        from .routing import affected_paths
        config=Path(config_file or self.root/"repositories.local.yaml").resolve()
        reg=self.registry(config)
        verified,importers=[],{}
        for name in sorted(set(repos)):
            if name not in reg: raise ValueError("Unknown repository: "+name)
            g=graph.load(self.state,name,(config.parent/reg[name]["path"]).resolve(),reg[name].get("base","HEAD"))
            rev=graph.importers(g)
            for t in affected_paths(spec_text):
                for f in graph.match(g,t):
                    verified.append(name+":"+f); importers[name+":"+f]=[name+":"+i for i in rev.get(f,[])]
        return {"repos":sorted(set(repos)),"verified":sorted(set(verified)),"importers":importers}
    def choose_workflow(self,repos):
        want=sorted(set(repos))
        fits=[name for name,used in self.workflows().items() if used==want]
        if len(fits)==1: return fits[0]
        have="; ".join(f"{n}: {', '.join(r) or 'no repos'}" for n,r in self.workflows().items())
        if not fits: raise ValueError(f"No registered workflow covers exactly {', '.join(want) or 'no repositories'} (available: {have}); a workflow must be added by the operator")
        raise ValueError(f"Several workflows cover {', '.join(want)}: {', '.join(fits)}; refusing to guess")
    def context(self,config_file=None,tasks_dir=None):
        """What intake must inspect before writing a spec."""
        tasks=Path(tasks_dir or self.root/"tasks")
        return {"repositories":{k:v.get("path") for k,v in self.registry(config_file).items()},
                "workflows":self.workflows(),"intents":sorted(INTENTS),
                "knowledge":sorted(str(p) for p in (self.root/"knowledge").glob("*.md") if p.name!="README.md"),
                "template":str(self.root/"templates"/"feature.md"),
                "existing_specs":sorted(p.name for p in tasks.glob("*.md") if p.name!="README.md") if tasks.is_dir() else [],
                "selected":(lambda s:{"title":s["title"],"status":s["status"]} if s else None)(self.status(self.selected()) if self.selected() else None)}
    def intake(self,intent,title,repos,draft,switch=False,config_file=None,tasks_dir=None,risks=(),workflow=None,runtime=None):
        """Save a new spec under a fresh task id (never overwriting) and, unless spec-only, start and select its run."""
        if intent not in INTENTS: raise ValueError(f"Unknown intent '{intent}' (use one of: {', '.join(sorted(INTENTS))})")
        title=" ".join(str(title).split())
        if not title or len(title)>80: raise ValueError("Title must be 1-80 characters on one line")
        registered=self.registry(config_file)
        unknown=[r for r in repos if r not in registered]
        if unknown: raise ValueError("Unknown repositories: "+", ".join(unknown)+" (registered: "+", ".join(registered)+")")
        problems=spec_problems(draft)
        if problems["missing"]: raise ValueError("Spec is missing sections: "+", ".join(problems["missing"]))
        implement=intent!="spec-only"
        if implement and problems["open_questions"]:
            raise ValueError("Resolve open questions before implementation (or save as spec-only): "+"; ".join(problems["open_questions"]))
        decision=self.plan_route(intent,repos,draft,risks,workflow,config_file) if implement else None
        workflow=decision and decision["workflow"]
        tasks=Path(tasks_dir or self.root/"tasks"); tasks.mkdir(parents=True,exist_ok=True)
        norm=lambda t:re.sub(r"^[A-Z]+-\d+\s*\W?\s*","",t).strip().lower()  # "ID — title", any separator char
        taken=[title_of(p.read_text(encoding="utf-8",errors="replace")) for p in tasks.glob("*.md") if p.name!="README.md"]+[r["title"] for r in self.runs()]
        if any(norm(t)==title.lower() for t in taken):
            raise ValueError(f"A feature titled '{title}' already exists; switch to it or choose a distinct title")
        if implement: self._guard_selection(switch)  # before anything is written
        prefix=INTENTS[intent]
        numbers=[int(m.group(1)) for p in tasks.glob(prefix+"-*.md") if (m:=re.match(prefix+r"-(\d+)",p.name))]
        task_id=f"{prefix}-{max(numbers,default=0)+1:03d}"
        body=re.sub(r"\A\s*#\s[^\n]*\n","",draft.strip()+"\n")  # the engine owns the H1
        path=tasks/f"{task_id}-{slug(title)}.md"
        with open(path,"x",encoding="utf-8") as f:  # "x": never overwrite
            f.write(f"# {task_id} — {title}\n<!-- factory: intent={intent} repos={','.join(repos)}{' risks='+','.join(risks) if risks else ''} -->\n\n{body}")
        try:
            run=self.start(workflow if decision and decision["override"] else None,path,config_file,switch=True,runtime=runtime) if implement else None
        except (ValueError,OSError) as e:
            raise ValueError(f"Spec saved as {path} ({task_id}), but the run could not start: {e}")
        return {"task_id":task_id,"title":title,"intent":intent,"spec":str(path),"workflow":workflow,"routing":decision and {k:v for k,v in decision.items() if k!="stages"},"started":bool(run),"run":run,
                "open_questions":problems["open_questions"]}

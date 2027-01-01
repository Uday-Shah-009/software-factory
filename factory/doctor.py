"""Phase 1: installation diagnostics, workflow preflight, readiness and repository registration.
Deterministic. Never reads secret files, never prints env values, never contacts a non-loopback host."""
import importlib.util, json, os, re, shutil, socket, sqlite3, subprocess, sys
from pathlib import Path
import yaml
from .core import DB_CHECKS, ROLES_DIR, load_yaml, validate_workflow, git, executable, prune, bind, slots, worktree_problems

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
NAME = re.compile(r"[a-z][a-z0-9-]*")

def item(area, name, status, detail, fix=""):
    return {"area": area, "name": name, "status": status, "detail": detail, "fix": fix}

def report(items):
    return {"ok": not any(i["status"] == "fail" for i in items), "checks": items}

def failure_message(rep):
    return "\n".join(f"- [{i['area']}] {i['name']}: {i['detail']}" + (f" -> {i['fix']}" if i["fix"] else "") for i in rep["checks"] if i["status"] == "fail")

# ---- environment and project ----
def environment():
    out = []
    v = sys.version_info
    out.append(item("env", "python", "ok" if v >= (3, 10) else "fail", f"{v.major}.{v.minor}.{v.micro} at {sys.executable}", "" if v >= (3, 10) else "Install Python 3.10+ and rerun python setup.py"))
    if sys.prefix == sys.base_prefix:
        out.append(item("env", "venv", "warn", "Not running inside a virtual environment", "Use .venv/Scripts/python.exe (Windows) or .venv/bin/python; run python setup.py to create it"))
    for mod, need, why in (("yaml", "fail", "engine"), ("fastapi", "warn", "dashboard API"), ("uvicorn", "warn", "dashboard API")):
        found = importlib.util.find_spec(mod) is not None
        out.append(item("env", "package " + mod, "ok" if found else need, f"{'installed' if found else 'missing'} ({why})", "" if found else "Run python setup.py (installs requirements.txt into .venv)"))
    for tool, need, why in (("git", "fail", "worktrees and diffs"), ("node", "warn", "frontend checks and dashboard"), ("claude", "warn", "Claude Code CLI; not needed when using the desktop app")):
        path = shutil.which(tool)
        detail = path or "not on PATH"
        if path and tool in ("git", "node"):
            try: detail = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=15).stdout.strip() or path
            except (OSError, subprocess.TimeoutExpired): pass
        out.append(item("env", tool, "ok" if path else need, f"{detail} ({why})", "" if path else f"Install {tool} and make sure it is on PATH"))
    return out

def project(root):
    root = Path(root); out = []
    agents = {p.stem for p in (root / ROLES_DIR).glob("*.md")}
    out.append(item("project", "agents", "ok" if agents else "fail", ", ".join(sorted(agents)) or "none registered", "" if agents else "Restore .claude/agents/*.md from the factory distribution"))
    wfs = sorted((root / "workflows").glob("*.yaml"))
    if not wfs: out.append(item("project", "workflows", "fail", "no workflows/*.yaml", "Restore the bundled workflows"))
    for p in wfs:
        try:
            stages = validate_workflow(load_yaml(p))
            missing = sorted({s["agent"] for s in stages if s["type"] == "agent"} - agents)
            out.append(item("project", "workflow " + p.stem, "fail" if missing else "ok",
                            ("unregistered agents: " + ", ".join(missing)) if missing else f"{len(stages)} stages, repos: {', '.join(sorted({s['repo'] for s in stages if 'repo' in s})) or 'none'}",
                            "Add the agent file under .claude/agents or fix the workflow (operator-owned)" if missing else ""))
        except (ValueError, yaml.YAMLError) as e:
            out.append(item("project", "workflow " + p.stem, "fail", str(e), f"Fix workflows/{p.name} (operator-owned), then: python -m factory validate {p.stem}"))
    if (root / "policies/routing.yaml").is_file():
        from .routing import load_policy
        try:
            pol = load_policy(root)
            names = {p.stem for p in wfs}
            used = {w for r in pol["routes"].values() for w in ([r["workflow"]] if isinstance(r["workflow"], str) else r["workflow"].values())}
            missing = sorted(used - names)
            out.append(item("project", "routing policy", "fail" if missing else "ok", ("unknown workflows: " + ", ".join(missing)) if missing else f"{len(pol['routes'])} routes",
                            "Add the workflow files or fix policies/routing.yaml (operator-owned)" if missing else ""))
        except (ValueError, yaml.YAMLError) as e:
            out.append(item("project", "routing policy", "fail", str(e), "Fix policies/routing.yaml (operator-owned)"))
    else:
        out.append(item("project", "routing policy", "info", "no policies/routing.yaml: workflows are chosen by repository set (V1)"))
    out += governance(root)
    skill = root / ".claude/skills/factory/SKILL.md"
    out.append(item("project", "factory skill", "ok" if skill.is_file() else "fail", str(skill), "" if skill.is_file() else "Restore .claude/skills/factory/SKILL.md"))
    try:
        blocked = load_yaml(root / "policies/default.yaml").get("blocked_paths")
        ok = isinstance(blocked, list)
        out.append(item("project", "policy", "ok" if ok else "fail", f"{len(blocked)} blocked path patterns" if ok else "blocked_paths is not a list", "" if ok else "Fix policies/default.yaml (operator-owned)"))
    except (OSError, ValueError, yaml.YAMLError) as e:
        out.append(item("project", "policy", "fail", str(e), "Restore policies/default.yaml"))
    return out

def governance(root):
    """Budgets/permissions and runtime policies, the roles' tool lists against permissions, the guard hook (adapter checks)."""
    from . import governance as gv
    from .adapters import claude_code
    out, g = [], None
    try:
        g = gv.load_governance(root)
        if g is None:
            out.append(item("governance", "policy", "warn", "no policies/governance.yaml: no budgets, role permissions or sensitive-operation rules", "Restore policies/governance.yaml (operator-owned)"))
        else:
            hard = sorted(n for n, b in (g.get("budgets") or {}).items() if b.get("enforcement", "hard") == "hard")
            out.append(item("governance", "policy", "ok", f"{len(g.get('budgets') or {})} budgets (hard: {', '.join(hard) or 'none'}), {len(g.get('roles') or {})} roles, {len(g.get('sensitive') or {})} sensitive categories"))
            for role, problem in claude_code.check_roles(root, g.get("roles") or {}):
                out.append(item("governance", "role " + role, "fail", problem, f"Align {claude_code.ROLES_DIR}/{role}.md tools: with policies/governance.yaml roles.{role}"))
            agents = {p.stem for p in (Path(root) / ROLES_DIR).glob("*.md")}
            for role in sorted(agents - set(g.get("roles") or {})):
                out.append(item("governance", "role " + role, "warn", "no permissions entry: treated as read-only (writes: none)", f"Add roles.{role} to policies/governance.yaml"))
    except (ValueError, yaml.YAMLError, re.error) as e:
        out.append(item("governance", "policy", "fail", str(e), "Fix policies/governance.yaml (operator-owned)"))
    try:
        rt = gv.load_runtimes(root)
        if rt is None:
            out.append(item("governance", "runtimes", "warn", "no policies/runtimes.yaml: no model selection or capability checks", "Restore policies/runtimes.yaml (operator-owned)"))
        else:
            roles = sorted({s["agent"] for p in (Path(root) / "workflows").glob("*.yaml") for s in validate_workflow(load_yaml(p)) if s["type"] == "agent"})
            gv.check_runtime(rt, rt["default"], roles)
            out.append(item("governance", "runtimes", "ok", f"default {rt['default']}; {len(rt['runtimes'])} runtime(s); default supports every workflow role"))
            if "pre-tool-hooks" in rt["runtimes"].get("claude-code", {}).get("capabilities", []) and not claude_code.hook_installed(root):
                out.append(item("governance", "guard hook", "warn", "claude-code declares pre-tool-hooks but the factory guard is not installed: sensitive commands are only detected after the fact", "Run: python setup.py (installs the guard for the claude-code runtime)"))
            elif len(claude_code.hook_locations(root)) > 1:
                out.append(item("governance", "guard hook", "warn", "the guard is installed in " + " and ".join(claude_code.hook_locations(root)) + ", so it runs twice per tool call", "Remove the factory_guard entry from one of them (python setup.py keeps the first)"))
            elif claude_code.hook_installed(root):
                out.append(item("governance", "guard hook", "ok", f"{claude_code.hook_installed(root)} PreToolUse -> " + claude_code.HOOK_SCRIPT))
    except (ValueError, yaml.YAMLError) as e:
        out.append(item("governance", "runtimes", "fail", str(e), "Fix policies/runtimes.yaml (operator-owned)"))
    return out

def forges(config=None):
    """Optional publishing integration: which forges the registry uses and whether their CLI is installed and logged in."""
    from . import forges as fg
    try: repos = (load_yaml(Path(config)) if config and Path(config).is_file() else {}).get("repositories") or {}
    except (ValueError, yaml.YAMLError): return []
    used = sorted({r["forge"] for r in repos.values() if isinstance(r, dict) and r.get("forge")})
    if not used:
        return [item("publishing", "forge", "info", "no repository sets forge: (pull requests are optional; GitHub is detected from the remote URL)")]
    out = []
    for name in used:
        try: ok, msg = fg.get(name).available()
        except ValueError as e: ok, msg = False, str(e)
        out.append(item("publishing", name, "ok" if ok else "warn", msg, "" if ok else "Install the forge CLI and log in yourself (for GitHub: gh auth login); the factory never asks for tokens"))
    return out

def state(state_dir):
    db = Path(state_dir) / "factory.db"
    if not db.is_file():
        return [item("state", "database", "warn", f"{db} does not exist yet", "Created automatically on first start; nothing to do")]
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)  # read-only: diagnostics never write state
        try:
            check = con.execute("PRAGMA quick_check").fetchone()[0]
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0] if "runs" in tables else 0
            version = con.execute("PRAGMA user_version").fetchone()[0]
        finally: con.close()
    except sqlite3.Error as e:
        return [item("state", "database", "fail", f"{db}: {e}", "Restore the most recent .factory/factory.db.bak-* copy; do not delete the database")]
    missing = {"runs", "stages", "events", "repairs", "settings"} - tables
    if check != "ok" or missing:
        return [item("state", "database", "fail", f"quick_check={check}; missing tables: {', '.join(sorted(missing)) or 'none'}", "Back up .factory/factory.db, then restore from a .bak-* copy")]
    from .migrate import LATEST
    if version > LATEST:
        return [item("state", "database", "fail", f"schema version {version} is newer than this engine ({LATEST})", "Upgrade the factory engine")]
    note = "" if version == LATEST else f"; schema v{version} -> v{LATEST} is migrated (after a backup to .factory/backups/) on the next engine command"
    return [item("state", "database", "ok", f"{runs} runs, integrity ok, schema v{version}{note}")]

def dashboard(root):
    nm, dist = Path(root) / "dashboard/node_modules", Path(root) / "dashboard/dist/index.html"
    return [item("project", "dashboard deps", "ok" if nm.is_dir() else "warn", "installed" if nm.is_dir() else "dashboard/node_modules missing", "" if nm.is_dir() else "Run: python setup.py (npm ci in dashboard/; needs Node.js 18+)"),
            item("project", "dashboard build", "ok" if dist.is_file() else "warn", "built" if dist.is_file() else "dashboard/dist missing: /factory dashboard cannot start", "" if dist.is_file() else "Run: python setup.py (npm run build in dashboard/)")]

def local(root, state_dir):
    """factory.local.yaml (onboarding), testing integrations and the install record."""
    from . import __version__
    from .governance import load_local
    out = []
    try:
        cfg = load_local(root)
        name = (cfg.get("project") or {}).get("name")
        out.append(item("project", "factory.local.yaml", "ok" if cfg else "info", f"project {name!r}" if cfg else "not written yet (defaults apply)", "" if cfg else "Run /factory setup to configure the project"))
        from .core import load_skills
        for role, skills in load_skills(root, cfg).items():
            out.append(item("skills", role, "ok", ", ".join(s["name"] for s in skills)))
        for m in (cfg.get("testing") or {}).get("mcp") or []:
            try: servers = json.loads((Path(root) / ".mcp.json").read_text(encoding="utf-8")).get("mcpServers") or {}
            except (OSError, ValueError): servers = {}
            ok = any(m.lower() in k.lower() for k in servers)
            out.append(item("testing", "mcp " + m, "ok" if ok else "warn", "configured in .mcp.json (availability is checked by the runtime when the qa stage runs)" if ok else "not configured in .mcp.json: the qa stage reports it as not run",
                            "" if ok else f"Add the {m} MCP server to .mcp.json yourself (the factory never installs integrations)"))
    except (ValueError, yaml.YAMLError) as e:
        out.append(item("project", "factory.local.yaml", "fail", str(e), "Fix factory.local.yaml or rerun /factory setup"))
    rec = Path(state_dir) / "install.json"
    try: installed = json.loads(rec.read_text(encoding="utf-8")).get("version") if rec.is_file() else None
    except (OSError, ValueError): installed = None
    out.append(item("project", "version", "ok" if installed == __version__ else "warn", f"code {__version__}, installed {installed or 'not recorded'}", "" if installed == __version__ else "Run: python setup.py (records the install; with --update after pulling a new version)"))
    return out

def capabilities(root):
    """Names only: skill and MCP server names, never their config values."""
    root = Path(root); out = []
    proj = sorted(p.parent.name for p in (root / ".claude/skills").glob("*/SKILL.md"))
    user_dir = Path.home() / ".claude/skills"
    user = sorted(p.name for p in user_dir.iterdir() if p.is_dir() and not p.name.startswith(".")) if user_dir.is_dir() else []
    out.append(item("capabilities", "skills", "info", f"project: {', '.join(proj) or 'none'}; user: {', '.join(user) or 'none'}"))
    mcp = root / ".mcp.json"
    if mcp.is_file():
        try:
            names = sorted(json.loads(mcp.read_text(encoding="utf-8")).get("mcpServers", {}))
            out.append(item("capabilities", "mcp servers", "info", "project .mcp.json: " + (", ".join(names) or "none")))
        except (ValueError, AttributeError) as e:
            out.append(item("capabilities", "mcp servers", "warn", f".mcp.json unreadable: {e}", "Fix .mcp.json (operator-owned)"))
    else:
        out.append(item("capabilities", "mcp servers", "info", "no project .mcp.json; Playwright/TestSprite MCP not provisioned. QA reports blocked verification when it needs a missing tool."))
    return out

# ---- registry and repositories ----
def load_registry(config):
    config = Path(config)
    if not config.is_file():
        return None, [item("registry", "file", "fail", f"{config} not found", "Run /factory setup to register a repository, or copy repositories.example.yaml to repositories.local.yaml and edit it")]
    try:
        repos = load_yaml(config).get("repositories")
    except (ValueError, yaml.YAMLError) as e:
        return None, [item("registry", "file", "fail", f"{config}: {e}", "Fix the YAML (operator-owned)")]
    if not isinstance(repos, dict) or not repos:
        return None, [item("registry", "file", "fail", "no repositories registered", "Run /factory setup")]
    return repos, [item("registry", "file", "ok", f"{config}: {', '.join(repos)}")]

def check_argv(name, check, argv, source):
    area = "repo " + name
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
        return [item(area, "check " + check, "fail", "must be a non-empty list of strings (argv, no shell)", f"Set repositories.{name}.checks.{check} to e.g. [\"python\", \"-m\", \"pytest\", \"-q\"]")]
    try: exe = executable(argv[0])
    except OSError as e:
        return [item(area, "check " + check, "fail", str(e), "Use an absolute path or a native executable on PATH (Windows: node + the tool's .js entry, not npm.cmd)")]
    from .governance import classify, load_governance
    hits = classify(" ".join(argv), load_governance(Path(__file__).resolve().parents[1]) or {})
    if hits:
        return [item(area, "check " + check, "fail", "check runs a sensitive operation: " + ", ".join(h["category"] for h in hits), "Checks must be local tests/builds; run migrations, pushes or deploys yourself, outside the factory")]
    out = [item(area, "check " + check, "ok", exe + " " + " ".join(argv[1:]))]
    for arg in argv[1:]:
        # Relative file args resolve inside the worktree, which never contains ignored files such as node_modules.
        if "/" in arg and not arg.startswith("-") and not Path(arg).is_absolute() and source and (Path(source) / arg).exists():
            if subprocess.run(["git", "-C", str(source), "check-ignore", "-q", arg], capture_output=True).returncode == 0:
                out.append(item(area, "check " + check, "warn", f"'{arg}' is git-ignored, so new worktrees will not have it", "Add setup: to the registry entry (e.g. [[\"node\", \"<npm-cli.js>\", \"ci\"]]) so the engine installs it in each new worktree"))
    return out

def requirements(name, req, strict=False):
    """Declared env var names and loopback services. Values are never read beyond presence."""
    area = "repo " + name; out = []
    if not req: return out
    if not isinstance(req, dict) or set(req) - {"env", "services"}:
        return [item(area, "requires", "fail", "requires allows only env (list of names) and services (list of {name, host, port})", "Fix the registry entry")]
    for var in req.get("env", []):
        present = bool(os.environ.get(str(var)))
        out.append(item(area, "env " + str(var), "ok" if present else ("fail" if strict else "warn"), "set" if present else "not set in this shell",
                        "" if present else f"Set {var} in the controller's environment (e.g. dot-source your local env script) without printing it"))
    for svc in req.get("services", []):
        label = "service " + str(svc.get("name", "?")) if isinstance(svc, dict) else "service"
        host, port = (svc.get("host", "127.0.0.1"), svc.get("port")) if isinstance(svc, dict) else (None, None)
        if not isinstance(port, int) or isinstance(port, bool):
            out.append(item(area, label, "fail", "needs an integer port", "Fix the registry entry")); continue
        if host not in LOCAL_HOSTS:
            out.append(item(area, label, "fail", f"{host}:{port} is not a loopback host; not contacted", "Only local services may be declared; production and remote hosts are never accessed")); continue
        try:
            socket.create_connection((host, port), timeout=1).close()
            out.append(item(area, label, "ok", f"{host}:{port} accepting connections"))
        except OSError:
            out.append(item(area, label, "fail" if strict else "warn", f"{host}:{port} not reachable",
                            "Start the local service (e.g. Docker Desktop, then docker compose up -d for a database)"))
    return out

def repository(name, r, config, checks=None, strict_requires=False):
    """Diagnose one registry entry. checks=None means all of its checks."""
    area = "repo " + name
    if not NAME.fullmatch(name):
        return [item(area, "name", "fail", "names must match [a-z][a-z0-9-]*", "Rename the registry entry")]
    if not isinstance(r, dict) or not r.get("path"):
        return [item(area, "path", "fail", "missing path", "Add path: to the registry entry")]
    path = (Path(config).parent / r["path"]).resolve()
    if not path.is_dir():
        return [item(area, "path", "fail", f"{path} does not exist", "Fix the path (absolute, or relative to the registry file)")]
    try:
        top = Path(git(path, "rev-parse", "--show-toplevel")).resolve()
        base = git(path, "rev-parse", "--verify", r.get("base", "HEAD") + "^{commit}")
    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
        return [item(area, "git", "fail", str(e), f"Make {path} a Git repository with a commit on base '{r.get('base', 'HEAD')}'")]
    if top != path:
        return [item(area, "git", "fail", f"{path} is inside {top}, not its root", "Register the repository root")]
    out = [item(area, "git", "ok", f"{path} @ {r.get('base', 'HEAD')} = {base[:10]}")]
    if git(path, "status", "--porcelain", "--untracked-files=no"):
        out.append(item(area, "working tree", "warn", "uncommitted changes in the source repo", "Runs start from the committed base ref; commit or stash if the run needs those changes"))
    all_checks = r.get("checks") or {}
    for c in (sorted(all_checks) if checks is None else checks):
        out += check_argv(name, c, all_checks.get(c), path)
    if checks is None and not all_checks:
        out.append(item(area, "checks", "warn", "no checks registered", "Add checks.test (argv list) so command stages can run"))
    problems = worktree_problems(name, r, path)
    out += [item(area, "worktree setup", "fail", p, "Fix setup:/env_files: in the registry entry") for p in problems]
    if r.get("setup") and not problems:
        for i, argv in enumerate(r["setup"], 1): out += check_argv(name, f"setup {i}", argv, None)
        out = [x for x in out if "git-ignored, so new worktrees" not in x["detail"]]   # setup: installs them in each new worktree
    if r.get("env_files") and not problems:
        out.append(item(area, "env files", "ok", f"{len(r['env_files'])} copied into each new worktree (agents there can read them)"))
    return out + requirements(name, r.get("requires"), strict_requires)

def registry(config):
    repos, out = load_registry(config)
    if repos:
        paths = {}
        for name, r in repos.items():
            out += repository(name, r, config)
            if isinstance(r, dict) and r.get("path"):
                paths.setdefault(str((Path(config).parent / r["path"]).resolve()).lower(), []).append(name)
        out += [item("registry", "distinct paths", "warn", f"{', '.join(n)} share one path", "Workflows that use both will be refused; register each repository once") for n in paths.values() if len(n) > 1]
    return out

# ---- entry points ----
def doctor(root, config=None, state_dir=None):
    root = Path(root)
    return report(environment() + project(root) + state(state_dir or root / ".factory") + dashboard(root) + local(root, state_dir or root / ".factory")
                  + registry(config or root / "repositories.local.yaml") + forges(config or root / "repositories.local.yaml") + capabilities(root))

def preflight(root, workflow, config=None, repos=None, served=None):
    """Everything a new run of this workflow needs. Failing items block run creation; requires are warnings here."""
    root = Path(root); config = Path(config or root / "repositories.local.yaml")
    if not NAME.fullmatch(workflow or ""):
        return report([item("workflow", str(workflow), "fail", "invalid workflow name", "Use a name from workflows/*.yaml")])
    path = root / "workflows" / (workflow + ".yaml")
    try:
        stages = validate_workflow(load_yaml(path))
        if repos: stages = prune(stages, repos)
        registry = (load_yaml(config).get("repositories") or {}) if config.is_file() else {}
        if served is None and registry: served = slots(registry)  # the same role resolution run creation uses
        if served: stages = bind(stages, served, {k: (v or {}).get("checks") for k, v in registry.items()})
    except (OSError, ValueError, yaml.YAMLError) as e:
        names = ", ".join(p.stem for p in sorted((root / "workflows").glob("*.yaml")))
        return report([item("workflow", workflow, "fail", str(e), f"Available workflows: {names or 'none'}")])
    out = [item("workflow", workflow, "ok", f"{len(stages)} stages")]
    for agent in sorted({s["agent"] for s in stages if s["type"] == "agent"}):
        ok = (root / ROLES_DIR / (agent + ".md")).is_file()
        out.append(item("workflow", "agent " + agent, "ok" if ok else "fail", "registered" if ok else "not registered", "" if ok else f"Add .claude/agents/{agent}.md or fix the workflow"))
    needed = sorted({s["repo"] for s in stages if "repo" in s})
    if not needed: return report(out)
    repos, reg = load_registry(config)
    out += reg
    if repos is None: return report(out)
    sources = {}
    roles = lambda n: ", ".join((repos[n] or {}).get("serves") or [n]) if isinstance(repos[n], dict) else n
    for name in needed:
        if name not in repos:
            who = "; ".join(f"{n} serves {roles(n)}" for n in repos) or "none"
            out.append(item("role " + name, "served", "fail", f"workflow '{workflow}' needs a repository serving role '{name}'; registered: {who}",
                            f"Add '{name}' to the serves list of the repository that implements it, or register one (/factory setup)")); continue
        stage_checks = {s["check"] for s in stages if s.get("repo") == name and s["type"] == "command"}
        out += repository(name, repos[name], config, sorted(stage_checks - DB_CHECKS))
        if stage_checks & DB_CHECKS: out += database(name, repos[name])
        if isinstance(repos[name], dict) and repos[name].get("path"):
            sources.setdefault(str((config.parent / repos[name]["path"]).resolve()).lower(), []).append(name)
    out += [item("registry", "distinct paths", "fail", f"{', '.join(n)} share one path", "A monorepo is one entry that serves several roles (serves: [backend, frontend])") for n in sources.values() if len(n) > 1]
    return report(out)

def database(name, entry):
    """Registry configuration of the local test database a migrating run needs; the URL value is never read here."""
    from .database import validate
    cfg = (entry or {}).get("database") if isinstance(entry, dict) else None
    if not cfg:
        return [item("repo " + name, "database", "fail", "the run applies an approved migration but no local test database is registered",
                     "Add database: {provider, url_env, designation: local-test, migrations: {tool}} to this repository in repositories.local.yaml (docs/REFERENCE.md)")]
    problems = validate(cfg)
    if problems: return [item("repo " + name, "database", "fail", "; ".join(problems), "Fix the database block in repositories.local.yaml (docs/REFERENCE.md)")]
    env = cfg["url_env"] in os.environ
    return [item("repo " + name, "database", "ok", f"{cfg['provider']} via {cfg['migrations']['tool']}, designated {cfg['designation']}"),
            item("repo " + name, "database env " + cfg["url_env"], "ok" if env else "warn", "set" if env else "not set",
                 "" if env else f"Set {cfg['url_env']} to the local test database URL before the run reaches db-prerequisites")]

def readiness(name, req):
    """Strict requires check before a command stage: env names set and loopback services up."""
    return report(requirements(name, req, strict=True))

# ---- registration (/factory setup) ----
def detect(path):
    """Suggest registry values for a local repository. Suggestions only; the operator confirms."""
    path = Path(path).resolve()
    if not path.is_dir(): raise ValueError(f"{path} does not exist")
    top = Path(git(path, "rev-parse", "--show-toplevel")).resolve()
    branch = git(top, "rev-parse", "--abbrev-ref", "HEAD")
    checks, notes = {}, []
    pkg = top / "package.json"
    if pkg.is_file():
        data = json.loads(pkg.read_text(encoding="utf-8"))
        deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
        if "vitest" in deps: checks["test"] = ["node", "node_modules/vitest/vitest.mjs", "run"]
        elif "jest" in deps: checks["test"] = ["node", "node_modules/jest/bin/jest.js"]
        if checks: notes.append("Node checks need dependencies installed inside each run worktree (npm ci there)")
        elif "test" in data.get("scripts", {}): notes.append(f"package.json test script: {data['scripts']['test']!r}; translate it to a native argv")
    if not checks and any((top / f).exists() for f in ("pyproject.toml", "pytest.ini", "setup.cfg", "tests")):
        venv = next((p for p in (top / ".venv/Scripts/python.exe", top / ".venv/bin/python") if p.is_file()), None)
        checks["test"] = [venv.as_posix() if venv else "python", "-m", "pytest", "-q"]
        if not venv: notes.append("No .venv found in the repo; use an absolute interpreter path for the intended test environment")
    if not checks: notes.append("No test runner detected; ask the operator for the exact test command")
    return {"path": top.as_posix(), "is_root": top == path, "branch": branch, "suggested_name": re.sub(r"[^a-z0-9-]+", "-", top.name.lower()).strip("-") or "repo",
            "suggested_checks": checks, "notes": notes}

def register(root, name, path, base, checks, config=None, requires=None, serves=None, protected=None):
    """Validate a new registry entry and append it, preserving the file's comments. Never edits existing entries."""
    config = Path(config or Path(root) / "repositories.local.yaml")
    if not NAME.fullmatch(name or ""): raise ValueError("Name must match [a-z][a-z0-9-]*")
    if not isinstance(checks, dict) or not checks: raise ValueError("At least one check is required, e.g. test: [\"python\", \"-m\", \"pytest\", \"-q\"]")
    entry = {"path": Path(path).resolve().as_posix(), "base": base or "HEAD", "checks": checks}
    if requires: entry["requires"] = requires
    for key, v in (("serves", serves), ("protected", protected)):
        if v is None: continue
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v): raise ValueError(f"{key} must be a list of names")
        if key == "serves" and not all(NAME.fullmatch(x) for x in v): raise ValueError("serves names workflow slots such as backend, frontend")
        if v: entry[key] = v
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    existing = (load_yaml(config).get("repositories") or {}) if text.strip() else {}
    if name in existing: raise ValueError(f"'{name}' is already registered; edit {config} manually to change it")
    for other, r in existing.items():
        if isinstance(r, dict) and r.get("path") and (config.parent / r["path"]).resolve() == Path(entry["path"]):
            raise ValueError(f"{entry['path']} is already registered as '{other}'")
    problems = [i for i in repository(name, entry, config) if i["status"] == "fail" and not i["name"].startswith(("env ", "service "))]
    if problems: raise ValueError("Not registered:\n" + failure_message(report(problems)))
    block = f"  {name}:\n" + "".join(f"    {k}: {json.dumps(v)}\n" for k, v in entry.items() if k != "checks")
    block += "    checks:\n" + "".join(f"      {k}: {json.dumps(v)}\n" for k, v in checks.items())
    new = (text if text.strip() else "# Repository registry (operator-owned). Entries appended by /factory setup.\nrepositories:\n")
    new = new + ("" if new.endswith("\n") else "\n") + block
    config.write_text(new, encoding="utf-8")
    try:
        after = load_yaml(config).get("repositories") or {}
        if {k: v for k, v in after.items() if k != name} != existing or after.get(name) != entry:
            raise ValueError("appended entry did not parse as expected")
    except (ValueError, yaml.YAMLError) as e:
        if text: config.write_text(text, encoding="utf-8")
        else: config.unlink()
        raise ValueError(f"Registry left unchanged ({e}); add the entry manually under 'repositories:'")
    return {"registered": name, "config": str(config), "entry": entry}

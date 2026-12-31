"""Claude Code integration: maps abstract tool classes to Claude Code tools, implements the PreToolUse guard and
reads role definitions. Everything Claude-specific lives here (V3 boundary); the engine sees only the CLI contract."""
import json, os, re
from datetime import datetime, timezone
from pathlib import Path
from factory.governance import redact

ROLES_DIR = ".claude/agents"
HOOK_SCRIPT = ".claude/hooks/factory_guard.py"
# Abstract tool class (policies/governance.yaml roles.*.tools) for each Claude Code tool a role definition may list.
TOOL_CLASSES = {"Read": "read", "Grep": "read", "Glob": "read", "Edit": "edit", "Write": "edit", "NotebookEdit": "edit",
                "MultiEdit": "edit", "Bash": "shell", "PowerShell": "shell", "Skill": "skill", "WebFetch": "network", "WebSearch": "network"}
SHELL_TOOLS = {"Bash", "PowerShell"}
# Files only the engine writes: guarded against direct Edit/Write by any session or subagent.
ENGINE_FILES = [r"(^|[\\/])\.factory[\\/](factory\.db[^\\/]*|memory[\\/].*|audit[\\/].*|backups[\\/].*|graph[\\/].*)$", r"(^|[\\/])knowledge[\\/]memory[\\/]"]

def role_tools(path):
    """Tool names from a role definition's front matter `tools:` line; None when absent (Claude Code then grants all)."""
    text = Path(path).read_text(encoding="utf-8")
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    line = re.search(r"^tools:\s*(.+)$", m.group(1), re.M) if m else None
    return [t.strip() for t in line.group(1).split(",") if t.strip()] if line else None

def check_roles(root, roles):
    """[(role, problem)] where a role definition grants more than governance allows."""
    problems = []
    for role, perm in sorted(roles.items()):
        path = Path(root) / ROLES_DIR / f"{role}.md"
        if not path.is_file(): continue
        tools = role_tools(path)
        if tools is None:
            problems.append((role, "no tools: list, so the host grants every tool")); continue
        unknown = [t for t in tools if t not in TOOL_CLASSES]
        extra = sorted({TOOL_CLASSES[t] for t in tools if t in TOOL_CLASSES} - set(perm.get("tools", [])))
        if unknown: problems.append((role, "unmapped tools: " + ", ".join(unknown)))
        if extra: problems.append((role, "grants tool classes not in its policy: " + ", ".join(extra)))
        if perm.get("writes") == "none" and any(TOOL_CLASSES.get(t) == "edit" for t in tools):
            problems.append((role, "read-only role has edit tools"))
    return problems

SETTINGS = (".claude/settings.local.json", ".claude/settings.json")  # local first: it holds this machine's absolute paths
MATCHER = "Bash|PowerShell|Edit|Write|NotebookEdit|MultiEdit"

def _guard_entries(data):
    return [(entry, h) for entry in ((data.get("hooks") or {}).get("PreToolUse") or []) for h in entry.get("hooks", []) if "factory_guard" in h.get("command", "")]

def _settings(path, strict=True):
    """A settings file as a dict ({} if absent). An unreadable one raises (strict) or counts as empty: never overwrite it."""
    if not path.is_file(): return {}
    try: data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): data = None
    if isinstance(data, dict): return data
    if strict: raise ValueError(f"{path} is not a valid JSON object: fix or move it, then rerun (the installer never overwrites it)")
    return {}

def hook_locations(root):
    """Every settings file that contains the guard (more than one means it runs twice)."""
    return [rel for rel in SETTINGS if _guard_entries(_settings(Path(root) / rel, strict=False))]

def hook_installed(root):
    """The settings file that installs the guard, or None."""
    return (hook_locations(root) or [None])[0]

def install(root, py):
    """Installer step for the claude-code runtime: add the PreToolUse guard to .claude/settings.local.json (not
    distributed), or refresh it where it already is, keeping every other setting. Extra copies of the guard in the same
    file are removed; a copy in the other settings file is reported, not touched. Idempotent."""
    root = Path(root)
    for want in ("agents", "skills/factory/SKILL.md", "hooks/factory_guard.py"):
        if not (root / ".claude" / want).exists(): raise ValueError(f".claude/{want} is missing from this checkout")
    command = f'"{Path(py).as_posix()}" "{(root / HOOK_SCRIPT).as_posix()}"'
    for rel in SETTINGS: _settings(root / rel)  # refuse early on a broken file, before writing anything
    homes = hook_locations(root)
    where = homes[0] if homes else SETTINGS[0]
    note = f"; the guard is also in {homes[1]}, so it runs twice: remove one copy (left unchanged)" if len(homes) > 1 else ""
    path = root / where
    data = _settings(path)
    found = _guard_entries(data)
    if len(found) == 1 and found[0][1]["command"] == command and found[0][0].get("matcher") == MATCHER:
        return f"guard hook already installed in {where}{note}"
    emptied = []
    for e, h in found[1:]:
        e["hooks"].remove(h)
        if not e["hooks"]: emptied.append(id(e))
    if emptied: data["hooks"]["PreToolUse"] = [e for e in data["hooks"]["PreToolUse"] if id(e) not in emptied]
    if found:
        found[0][1]["command"] = command; found[0][0]["matcher"] = MATCHER
    else:
        data.setdefault("hooks", {}).setdefault("PreToolUse", []).append({"matcher": MATCHER, "hooks": [{"type": "command", "command": command, "timeout": 20}]})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8"); os.replace(tmp, path)
    what = "installed" if not found else "updated" + (f", {len(found) - 1} duplicate(s) removed," if len(found) > 1 else "")
    return f"guard hook {what} in {where} (active in new Claude Code sessions; review it with /hooks){note}"

WORKTREE = re.compile(r"worktrees[\\/][0-9a-f]{12}([\\/]|$|[\s\"'])", re.I)

def factory_managed(event, governance, running=lambda: False):
    """True when a tool call is part of factory-managed execution: a factory role subagent, a factory worktree in the
    command, path or cwd, or a stage running in the factory state. Outside it, `scope: factory` categories don't apply.
    With the default `running`, only the first two count: that is the narrower `scope: agent`."""
    if (event.get("agent_type") or "") in (governance.get("roles") or {}): return True
    args = event.get("tool_input") or {}
    text = " ".join(str(x) for x in (args.get("command"), args.get("file_path"), event.get("cwd")) if x)
    return bool(WORKTREE.search(text)) or running()

def guard(event, governance, use_grant, log, running=lambda: False, writable=lambda agent: None):
    """PreToolUse decision for one tool call. Returns (allow, reason). `use_grant(category, command)` consumes an
    operator authorization; `log(entry)` appends to the audit log; `running()` says whether a factory stage is running;
    `writable(role)` lists the worktrees a factory role may edit now (None: not checked).
    Never raises on unknown input: unknown means allow."""
    tool, args = event.get("tool_name", ""), event.get("tool_input") or {}
    if tool in SHELL_TOOLS:
        from ..governance import classify
        command = str(args.get("command", ""))
        hits = classify(command, governance)
        if hits and not all(h["scope"] == "always" for h in hits):
            agent = factory_managed(event, governance)   # a factory role, or a factory worktree in the call
            managed = agent or (any(h["scope"] == "factory" for h in hits) and running())
            # scope factory: any factory-managed execution; scope agent: only a role or worktree, never the operator's
            # own controller commands (approvals must keep working while other stages run)
            hits = [h for h in hits if h["scope"] == "always" or (h["scope"] == "factory" and managed) or (h["scope"] == "agent" and agent)]
        if not hits: return True, ""
        blocked = [h for h in hits if not h["authorizable"]]
        decision, reason = "blocked", ""
        if blocked:
            reason = "never through the factory: " + ", ".join(h["category"] for h in blocked)
        elif all(use_grant(h["category"], command) for h in hits):
            decision = "authorized"
        else:
            reason = "needs an operator authorization: run `python -m factory op authorize " + hits[0]["category"] + " --note ...` in your own terminal"
        log({"at": datetime.now(timezone.utc).isoformat(), "tool": tool, "command": redact(command)[0][:500], "categories": [h["category"] for h in hits],
             "decision": decision, "agent": event.get("agent_type") or event.get("agent_id")})
        return decision == "authorized", (f"Factory guard blocked a sensitive operation ({reason})." if decision == "blocked" else "")
    if tool in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
        target = str(args.get("file_path") or args.get("notebook_path") or "")
        real = canonical(target, event.get("cwd"))
        if any(re.search(p, t, re.I) for p in ENGINE_FILES for t in (target, real)):   # a symlink or ../ can't hide factory state
            log({"at": datetime.now(timezone.utc).isoformat(), "tool": tool, "command": target[:500], "categories": ["factory-control"], "decision": "blocked",
                 "agent": event.get("agent_type") or event.get("agent_id")})
            return False, "Factory guard: only the engine writes factory state and approved memory; use the factory CLI."
        agent = event.get("agent_type") or ""
        roots = writable(agent) if agent in (governance.get("roles") or {}) else None
        if roots is not None and not any(inside(real, r) for r in roots):
            log({"at": datetime.now(timezone.utc).isoformat(), "tool": tool, "command": target[:500], "categories": ["outside-worktree"], "decision": "blocked", "agent": agent})
            return False, (f"Factory guard: {agent} may edit only its assigned run worktree ({', '.join(roots)})" if roots
                           else f"Factory guard: no running factory stage is assigned to {agent}, so it may not edit files")
        m = WORKTREE_PATH.search(real) or WORKTREE_PATH.search(target)
        if m:   # write attribution for concurrent stages: which role edited which run worktree (canonical paths)
            log({"kind": "write", "at": datetime.now(timezone.utc).isoformat(), "tool": tool, "path": m.string[:500],
                 "agent": event.get("agent_type") or event.get("agent_id"), "state": m.group("state")})
    return True, ""

def inside(path, root):
    """path is root or below it (canonical, case-insensitive on Windows)."""
    a, b = os.path.normcase(canonical(path)), os.path.normcase(canonical(root))
    try: return os.path.commonpath([a, b]) == b
    except ValueError: return False   # different drives, or a relative path that could not be resolved

def assigned_worktrees(db, agent):
    """Worktrees a factory role may edit: those of its running stages that own a repository and may write it.
    Reads the factory database read-only; a role with no such stage may edit nothing."""
    import sqlite3
    if not Path(db).is_file(): return []
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        rows = con.execute("SELECT s.id, r.config FROM stages s JOIN runs r ON r.id = s.run_id WHERE s.status = 'running'").fetchall()
    finally: con.close()
    out = []
    for stage, raw in rows:
        c = json.loads(raw); spec = next((x for x in c["stages"] if x["id"] == stage), {})
        perm = ((c.get("governance") or {}).get("roles") or {}).get(agent) or {}
        if spec.get("agent") == agent and spec.get("repo") and (perm.get("writes") or "own-repo") != "none":
            out.append(c["repos"][spec["repo"]]["worktree"])
    return out

def canonical(path, cwd=None):
    """Absolute path with symlinks, `..` and Windows short names resolved, so equivalent spellings compare equal.
    The file need not exist. Falls back to the text given when the path cannot be resolved."""
    if not path: return path
    try:
        p = Path(path)
        if not p.is_absolute():
            if not cwd: return path
            p = Path(cwd) / p
        return str(p.resolve())
    except (OSError, RuntimeError, ValueError):
        return path

# <state>/worktrees/<run>/<repo>/...: the state directory owning a worktree path (isolated state directories have their own).
WORKTREE_PATH = re.compile(r"^(?P<state>.+?)[\\/]worktrees[\\/](?P<run>[0-9a-f]{12})[\\/](?P<repo>[^\\/]+)[\\/]", re.I)

def info(root):
    """Provider-neutral adapter report for the dashboard: installation checks and role descriptions (front matter)."""
    import shutil
    root = Path(root); roles = {}
    for path in sorted((root / ROLES_DIR).glob("*.md")):
        m = re.match(r"---\s*\n(.*?)\n---", path.read_text(encoding="utf-8"), re.S)
        d = re.search(r"^description:\s*(.+)$", m.group(1), re.M) if m else None
        roles[path.stem] = d.group(1).strip() if d else ""
    checks = [{"name": "role definitions", "ok": bool(roles), "detail": f"{len(roles)} roles in {ROLES_DIR}"},
              {"name": "pre-tool guard hook", "ok": bool(hook_installed(root)), "detail": f"installed in {hook_installed(root)}" if hook_installed(root) else "not installed (python setup.py)"},
              {"name": "runtime CLI on PATH", "ok": shutil.which("claude") is not None, "detail": "claude found" if shutil.which("claude") else "claude not found on PATH"}]
    return {"checks": checks, "roles": roles}

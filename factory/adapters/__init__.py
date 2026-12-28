"""Provider-neutral runtime interface used by the dashboard and reports. Each runtime adapter module may provide
`info(root) -> {checks: [{name, ok, detail}], roles: {role: description}}`; runtimes without an adapter (Codex,
Antigravity, ... are V3) are listed from policies/runtimes.yaml with `adapter: false`. Nothing here launches agents."""
import json
from ..governance import load_runtimes

ADAPTERS = {"claude-code": "claude_code"}

def _module(name):
    mod = ADAPTERS.get(name)
    if not mod: return None
    from importlib import import_module
    return import_module(f"{__name__}.{mod}")

def runtimes(f):
    """Every configured runtime: declared capabilities and model mapping, adapter checks, and the connection state the
    engine can actually observe (stages claimed by it that are still running, its last recorded invocation)."""
    rt = load_runtimes(f.root) or {}
    last, active = {}, {}
    for e in f.db.execute("SELECT run_id,stage,detail,at FROM events WHERE event='invocation' ORDER BY seq"):
        try: d = json.loads(e["detail"])
        except ValueError: continue
        name = d.get("runtime")
        if name: last[name] = e["at"]
    for r in f.db.execute("SELECT run_id,id FROM stages WHERE status='running'"):
        row = f.db.execute("SELECT detail FROM events WHERE run_id=? AND stage=? AND event='invocation' ORDER BY seq DESC LIMIT 1", (r["run_id"], r["id"])).fetchone()
        name = (json.loads(row["detail"]).get("runtime") if row else None) or "unknown"
        active.setdefault(name, []).append({"run": r["run_id"], "stage": r["id"]})
    out = []
    for name, d in sorted((rt.get("runtimes") or {}).items()):
        mod = _module(name)
        info = mod.info(f.root) if mod and hasattr(mod, "info") else {"checks": [], "roles": {}}
        running = active.get(name, [])
        out.append({"name": name, "default": name == rt.get("default"), "capabilities": d.get("capabilities") or [], "models": d.get("models") or {},
                    "adapter": bool(mod), "checks": info["checks"], "roles": info["roles"],
                    "connection": "executing" if running else "no live connection",
                    "connection_detail": (f"{len(running)} stage(s) claimed through this runtime are running" if running else
                                          "The engine has no live channel to a runtime session. Work starts only when an operator runs the factory loop in the runtime (e.g. /factory resume)."),
                    "running": running, "last_invocation": last.get(name)})
    return {"runtimes": out, "can_launch_agents": False,
            "note": "The dashboard and API never launch agents; they read engine state and record operator decisions."}

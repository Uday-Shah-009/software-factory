"""Onboarding (V2 Phase 7): project templates and the answers file /factory setup collects. `plan` validates and
shows what would be written; `apply` appends registry entries (never edits existing ones) and writes factory.local.yaml
(never replaces a different one unless asked, keeping a backup). Nothing here installs anything or touches secrets."""
import shutil
from datetime import datetime, timezone
from pathlib import Path
import yaml
from .core import load_yaml
from .doctor import NAME, register, repository, report
from .governance import apply_local, check_local, validate_governance, _load

ARCHITECTURES = {"single-repo", "multi-repo", "monorepo", "custom"}

def templates(root):
    out = {}
    for p in sorted((Path(root) / "templates" / "projects").glob("*.yaml")):
        t = load_yaml(p) or {}
        out[p.stem] = {"description": t.get("description", ""), "architecture": t.get("architecture"), "stacks": t.get("stacks") or {},
                       "repositories": {k: {"serves": (v or {}).get("serves") or [k]} for k, v in (t.get("repositories") or {}).items()}}
    return out

def _entry(name, given, template):
    base = ((template.get("repositories") or {}).get(name) or {}) if template else {}
    e = {**base, **{k: v for k, v in given.items() if v not in (None, "", [], {})}}
    if not e.get("path"): raise ValueError(f"Repository '{name}' needs a path")
    return {"path": Path(e["path"]).expanduser().resolve().as_posix(), "base": e.get("base") or "HEAD", "checks": e.get("checks") or {},
            **{k: e[k] for k in ("requires", "serves", "protected") if e.get(k)}}, e.get("dev")

def plan(root, answers, config=None, replace=False):
    """Validate the answers; returns what apply would do. Writes nothing."""
    root = Path(root); config = Path(config or root / "repositories.local.yaml")
    if not isinstance(answers, dict): raise ValueError("Answers must be a JSON object")
    proj = dict(answers.get("project") or {})
    if not str(proj.get("name") or "").strip(): raise ValueError("project.name is required")
    if proj.get("architecture") and proj["architecture"] not in ARCHITECTURES: raise ValueError("project.architecture must be one of: " + ", ".join(sorted(ARCHITECTURES)))
    tname = proj.get("template")
    template = None
    if tname:
        path = root / "templates" / "projects" / f"{tname}.yaml"
        if not NAME.fullmatch(tname) or not path.is_file(): raise ValueError(f"Unknown template '{tname}' (available: {', '.join(templates(root))})")
        template = load_yaml(path) or {}
        proj.setdefault("architecture", template.get("architecture")); proj.setdefault("stacks", template.get("stacks") or {})
    existing = (load_yaml(config).get("repositories") or {}) if config.is_file() and config.read_text(encoding="utf-8").strip() else {}
    repos, dev, items = [], {}, []
    for r in answers.get("repositories") or []:
        name = r.get("name")
        if not NAME.fullmatch(name or ""): raise ValueError(f"Repository name '{name}' must match [a-z][a-z0-9-]*")
        entry, d = _entry(name, {k: v for k, v in r.items() if k not in ("name", "dev")} | ({"dev": r["dev"]} if r.get("dev") else {}), template)
        if d: dev[name] = d
        if name in existing:
            same = {k: existing[name].get(k) for k in entry} == entry and Path(existing[name]["path"]).resolve() == Path(entry["path"])
            repos.append({"name": name, "action": "keep" if same else "conflict", "entry": entry,
                          **({} if same else {"detail": f"'{name}' is already registered differently; edit {config.name} yourself or choose another name"})}); continue
        checks = [i for i in repository(name, entry, config) if i["status"] == "fail" and not i["name"].startswith(("env ", "service "))]
        repos.append({"name": name, "action": "fail" if checks else "append", "entry": entry, **({"detail": "; ".join(f"{i['name']}: {i['detail']}" for i in checks)} if checks else {})})
    served = sorted({s for r in repos for s in r["entry"].get("serves") or [r["name"]]} | {s for k, v in existing.items() for s in ((v or {}).get("serves") or [k])})
    local = {"project": {k: v for k, v in {**proj, "dev": dev or None}.items() if v not in (None, "", {}, [])}}
    for key in ("approvals", "governance", "testing"):
        if answers.get(key): local[key] = answers[key]
    gates = set((_load(root, "routing.yaml") or {}).get("gates") or {})
    unknown = set((local.get("approvals") or {}).get("gates") or []) - gates
    if unknown: raise ValueError("Unknown approval gates: " + ", ".join(sorted(unknown)) + f" (routing.yaml defines: {', '.join(sorted(gates)) or 'none'})")
    if local.get("governance"): validate_governance(apply_local(_load(root, "governance.yaml") or {}, local["governance"]))
    target = root / "factory.local.yaml"
    check_local(local)
    current = target.read_text(encoding="utf-8") if target.is_file() else None
    local_action = "create" if current is None else "keep" if yaml.safe_load(current) == local else ("replace" if replace else "conflict")
    warnings = []
    defined = {c for r in repos for c in r["entry"]["checks"]} | {c for v in existing.values() for c in ((v or {}).get("checks") or {})}
    for g in (local.get("testing") or {}).get("gates") or []:
        if g not in defined: warnings.append(f"testing gate '{g}' is not a check of any repository: it will not run, and quality shows it as not configured")
    for m in (local.get("testing") or {}).get("mcp") or []:
        warnings.append(f"MCP integration '{m}' is used by the qa stage only when its server is configured in .mcp.json and available to the runtime; without it the stage reports the check as not run")
    slots_missing = [s for s in ("backend", "frontend") if s not in served]
    if slots_missing: warnings.append("No repository serves " + " or ".join(slots_missing) + ": workflows needing it cannot start")
    return {"ok": all(r["action"] in ("append", "keep") for r in repos) and local_action != "conflict", "repositories": repos,
            "local": {"path": str(target), "action": local_action, "content": local}, "serves": served, "warnings": warnings,
            "registry": str(config)}

def apply(root, answers, config=None, replace=False):
    p = plan(root, answers, config, replace)
    if not p["ok"]:
        raise ValueError("Nothing was written: " + "; ".join([f"{r['name']}: {r.get('detail', r['action'])}" for r in p["repositories"] if r["action"] not in ("append", "keep")]
                                                         + ([f"{p['local']['path']} exists with different settings (rerun with --replace to back it up and replace it)"] if p["local"]["action"] == "conflict" else [])))
    done = []
    for r in p["repositories"]:
        if r["action"] != "append": continue
        e = r["entry"]
        register(root, r["name"], e["path"], e["base"], e["checks"], config, e.get("requires"), e.get("serves"), e.get("protected"))
        done.append(f"registered {r['name']}")
    target = Path(p["local"]["path"])
    if p["local"]["action"] in ("create", "replace"):
        if target.is_file():
            backup = target.with_name(f"factory.local.{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.yaml.bak"); shutil.copy2(target, backup)
            done.append(f"backed up {target.name} to {backup.name}")
        target.write_text("# Project settings written by /factory setup (operator-owned, not distributed). Re-run setup or edit by hand.\n"
                          + yaml.safe_dump(p["local"]["content"], sort_keys=False, allow_unicode=True), encoding="utf-8")
        done.append(f"wrote {target.name}")
    return {**p, "done": done}

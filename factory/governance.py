"""Governance (V2 Phase 4): budgets, runtime/model selection, role permissions, sensitive operations, secret scanning.
Provider-neutral: runtime names, model ids and capabilities are opaque strings from operator-owned policies
(policies/governance.yaml, policies/runtimes.yaml); the engine never picks a provider or a model on its own."""
import os, re
from pathlib import Path
import yaml

MAX_ATTEMPTS, MAX_REPAIR_ROUNDS = 3, 2  # engine ceilings; budgets may only lower them
BUDGETS = ("agent_invocations", "stage_attempts", "repair_rounds", "run_minutes", "stage_minutes", "tokens", "cost_usd")
TELEMETRY = {"tokens": "token-telemetry", "cost_usd": "cost-telemetry"}  # metered budgets need the runtime to report them
WRITES = ("none", "own-repo")

# Content-based secret detection (beyond file-name exclusions).
SECRET_PATTERNS = [
    ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"),
    ("url-credentials", r"\b[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:[^\s/@'\"]+@"),
    ("assignment", r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)\b\s*[:=]\s*(?!\s)(?![\"']?\s*(?:$|[,)\]}]))[^\s,;)\]}]+"),
    ("env-secret", r"(?m)^\s*(?:export\s+|\$env:)?[A-Z][A-Z0-9_]*(?:PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE_KEY|DATABASE_URL)[A-Z0-9_]*\s*=\s*\S+"),
    ("api-key", r"\b(?:sk-[A-Za-z0-9_-]{20,}|sk-ant-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35})"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
]
_SECRET_RE = [(k, re.compile(p)) for k, p in SECRET_PATTERNS]

def _env_values(names):
    # Exact values of sensitive environment variables visible to the engine (never stored or printed).
    return [v for n in names for v in [os.environ.get(n, "")] if len(v) >= 8]

def find_secrets(text, env_names=()):
    kinds = [k for k, r in _SECRET_RE if r.search(text)]
    return kinds + (["environment-value"] if any(v in text for v in _env_values(env_names)) else [])

def redact(text, env_names=()):
    """Returns (text with secrets replaced by [REDACTED:<kind>], number of redactions)."""
    count = 0
    for value in _env_values(env_names):
        n = text.count(value); count += n; text = text.replace(value, "[REDACTED:environment-value]")
    for kind, r in _SECRET_RE:
        text, n = r.subn(f"[REDACTED:{kind}]", text); count += n
    return text, count

def redact_all(obj, env_names=()):
    """Recursively redact every string of a JSON-like value; returns (value, count)."""
    total = 0
    def walk(x):
        nonlocal total
        if isinstance(x, str):
            x, n = redact(x, env_names); total += n; return x
        if isinstance(x, dict): return {k: walk(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)): return [walk(v) for v in x]
        return x
    return walk(obj), total

def _load(root, name):
    path = Path(root) / "policies" / name
    if not path.is_file(): return None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict): raise ValueError(f"policies/{name} must be a mapping")
    return data

LOCAL_KEYS = {"project", "governance", "testing", "skills"}
REMOVED = "was removed in V2.2 (feature freeze: every run has exactly a plan review and a final review, and stages run one at a time); delete it from factory.local.yaml"

def load_local(root):
    """factory.local.yaml: the developer's own project settings written by onboarding (gitignored). It can add
    test checks, assign skills to roles and override governance budgets; it never removes workflow stages."""
    path = Path(root) / "factory.local.yaml"
    if not path.is_file(): return {}
    return check_local(yaml.safe_load(path.read_text(encoding="utf-8")) or {})

def check_local(data):
    if isinstance(data, dict) and "approvals" in data: raise ValueError("factory.local.yaml approvals.gates " + REMOVED)
    if isinstance(data, dict) and "concurrency" in (data.get("governance") or {}): raise ValueError("factory.local.yaml governance.concurrency " + REMOVED)
    if not isinstance(data, dict) or set(data) - LOCAL_KEYS:
        raise ValueError("factory.local.yaml must be a mapping with keys: " + ", ".join(sorted(LOCAL_KEYS)))
    extra = set(data.get("governance") or {}) - {"budgets", "workflow_budgets"}
    if extra:  # roles and sensitive categories are security policy: only policies/governance.yaml may change them
        raise ValueError("factory.local.yaml governance may only set budgets and workflow_budgets (not: " + ", ".join(sorted(extra)) + ")")
    for key, kind in (("testing", "gates"), ("testing", "mcp")):
        v = (data.get(key) or {}).get(kind, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v): raise ValueError(f"factory.local.yaml {key}.{kind} must be a list of names")
    return data

def apply_local(base, local):
    """Developer governance (factory.local.yaml) over the shipped defaults. A hard project budget the developer sets is a
    ceiling: a shipped per-workflow default may be stricter but never raises or softens it. Per-workflow limits the
    developer writes explicitly are used as written."""
    data = merge(base, local)
    mine, explicit = local.get("budgets") or {}, local.get("workflow_budgets") or {}
    for wf, over in (data.get("workflow_budgets") or {}).items():
        for name, b in list((over or {}).items()):
            p = (data.get("budgets") or {}).get(name)
            if name in mine and name not in (explicit.get(wf) or {}) and p.get("enforcement", "hard") == "hard":
                over[name] = {"limit": min(b.get("limit", p["limit"]), p["limit"]), "enforcement": "hard"}
    return data

def merge(base, over):
    if not isinstance(base, dict) or not isinstance(over, dict): return over
    return {**base, **{k: merge(base.get(k), v) for k, v in over.items()}}

def load_governance(root):
    data = _load(root, "governance.yaml")
    local = load_local(root).get("governance")
    if local: data = apply_local(data or {}, local)
    if data is not None: validate_governance(data)
    return data

def load_runtimes(root):
    data = _load(root, "runtimes.yaml")
    if data is not None: validate_runtimes(data)
    return data

def _budget(name, b):
    if not isinstance(b, dict) or set(b) - {"limit", "enforcement"} or b.get("enforcement", "hard") not in ("hard", "advisory"):
        raise ValueError(f"Budget {name} needs limit and enforcement hard|advisory")
    lim = b.get("limit")
    if isinstance(lim, bool) or not isinstance(lim, (int, float)) or lim <= 0:
        raise ValueError(f"Budget {name} needs a positive limit")
    if name == "stage_attempts" and lim > MAX_ATTEMPTS or name == "repair_rounds" and lim > MAX_REPAIR_ROUNDS:
        raise ValueError(f"Budget {name} may not exceed the engine limit")

def validate_governance(g):
    if "concurrency" in g: raise ValueError("governance.yaml concurrency " + REMOVED.replace("factory.local.yaml", "policies/governance.yaml"))
    if set(g) - {"budgets", "workflow_budgets", "roles", "sensitive"}:
        raise ValueError("governance.yaml allows budgets, workflow_budgets, roles, sensitive")
    for name, b in (g.get("budgets") or {}).items():
        if name not in BUDGETS: raise ValueError("Unknown budget: " + name)
        _budget(name, b)
    for wf, over in (g.get("workflow_budgets") or {}).items():
        for name, b in (over or {}).items():
            if name not in BUDGETS: raise ValueError(f"Unknown budget in {wf}: {name}")
            _budget(name, {**(g.get("budgets") or {}).get(name, {}), **b})
    for role, r in (g.get("roles") or {}).items():
        if not isinstance(r, dict) or r.get("writes") not in WRITES or not isinstance(r.get("tools", []), list):
            raise ValueError(f"Role {role} needs writes: none|own-repo and a tools list")
    for cat, c in (g.get("sensitive") or {}).items():
        if not isinstance(c, dict) or not isinstance(c.get("patterns"), list) or not isinstance(c.get("authorizable", False), bool):
            raise ValueError(f"Sensitive category {cat} needs patterns and boolean authorizable")
        if c.get("scope", "factory") not in ("factory", "agent", "always"):
            raise ValueError(f"Sensitive category {cat}: scope must be factory, agent or always")
        for p in c["patterns"]: re.compile(p)
    return g

def validate_runtimes(rt):
    runtimes, sel = rt.get("runtimes"), rt.get("selection") or {}
    tiers = rt.get("tiers")
    if not isinstance(runtimes, dict) or not runtimes or rt.get("default") not in runtimes:
        raise ValueError("runtimes.yaml needs runtimes and a default that is one of them")
    if not isinstance(tiers, list) or not tiers: raise ValueError("runtimes.yaml needs an ordered tiers list")
    for name, r in runtimes.items():
        if not isinstance(r, dict) or not isinstance(r.get("capabilities"), list) or not isinstance(r.get("models", {}), dict):
            raise ValueError(f"Runtime {name} needs capabilities and models")
        if set(r.get("models", {})) - set(tiers): raise ValueError(f"Runtime {name} maps unknown tiers")
        if r.get("default_tier") and r["default_tier"] not in r.get("models", {}): raise ValueError(f"Runtime {name}: default_tier has no model")
    for key in ("agents", "risks", "complexity"):
        for k, t in (sel.get(key) or {}).items():
            if t not in tiers: raise ValueError(f"selection.{key}.{k}: unknown tier {t}")
    if sel.get("default_tier", tiers[0]) not in tiers: raise ValueError("selection.default_tier: unknown tier")
    return rt

def budgets_for(g, workflow):
    if not g: return {}
    over = (g.get("workflow_budgets") or {}).get(workflow) or {}
    return {n: {"enforcement": "hard", **(g.get("budgets") or {}).get(n, {}), **over.get(n, {})} for n in BUDGETS if n in (g.get("budgets") or {}) or n in over}

def required_capabilities(rt, roles):
    req = rt.get("requires") or {}
    return {role: sorted(set(req.get("all", [])) | set(req.get(role, []))) for role in roles}

def check_runtime(rt, runtime, roles):
    """Refuse a runtime that is unknown or lacks a capability some role of the workflow needs."""
    if runtime not in rt["runtimes"]:
        raise ValueError(f"Unknown runtime '{runtime}' (configured: {', '.join(rt['runtimes'])})")
    have = set(rt["runtimes"][runtime]["capabilities"])
    missing = {role: [c for c in caps if c not in have] for role, caps in required_capabilities(rt, roles).items()}
    missing = {k: v for k, v in missing.items() if v}
    if missing:
        raise ValueError(f"Runtime '{runtime}' lacks required capabilities: " + "; ".join(f"{r} needs {', '.join(c)}" for r, c in sorted(missing.items())))

def complexity(repos, affected):
    # shortcut: two coarse classes from deterministic run facts; extend when a real signal (e.g. diff size) is wanted.
    return "high" if len(repos) > 1 or len(affected) >= 6 else "normal"

def select_model(rt, runtime, role, risks, level):
    """Tier = the highest of the role preference, the run's risks and its complexity; model = the runtime's model for that
    tier, else the runtime's default tier (recorded as a fallback). Never another runtime."""
    tiers, sel = rt["tiers"], rt.get("selection") or {}
    r = rt["runtimes"][runtime]
    wanted = [(sel.get("default_tier", tiers[0]), "default")]
    if role in (sel.get("agents") or {}): wanted.append((sel["agents"][role], f"role {role}"))
    wanted += [(sel["risks"][k], f"risk {k}") for k in sorted(risks) if k in (sel.get("risks") or {})]
    if level in (sel.get("complexity") or {}): wanted.append((sel["complexity"][level], f"complexity {level}"))
    tier, why = max(wanted, key=lambda t: tiers.index(t[0]))
    reasons = [f"tier {tier} from {why}"]
    model, fallback = r.get("models", {}).get(tier), False
    if model is None:
        fb = r.get("default_tier")
        if not fb: raise ValueError(f"Runtime '{runtime}' has no model for tier {tier} and no default_tier")
        model, fallback = r["models"][fb], True
        reasons.append(f"runtime {runtime} has no {tier} model: fell back to its default tier {fb}")
    return {"runtime": runtime, "tier": tier, "model": model, "fallback": fallback, "reasons": reasons}

def classify(command, g):
    """Sensitive-operation categories a shell command matches: [{category, authorizable, scope, pattern}]."""
    hits = []
    for cat, c in sorted(((g or {}).get("sensitive") or {}).items()):
        p = next((p for p in c["patterns"] if re.search(p, command, re.I)), None)
        if p: hits.append({"category": cat, "authorizable": c.get("authorizable", False), "scope": c.get("scope", "factory"), "pattern": p})
    return hits

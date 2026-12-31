"""Deterministic workflow routing (V2 Phase 2). Provider-neutral.
The AI classifier proposes an intent and risk flags; operator-owned rules decide. The intent picks a base route and
workflow; every risk adds gate stages (overlays) to that workflow, overrides included. Gates are only ever added."""
import fnmatch, re
from pathlib import Path
from .core import load_yaml, prune, review_of

GATE_KEYS = {"type", "agent", "after", "noteRequired", "repo", "check"}

def load_policy(root):
    path = Path(root) / "policies" / "routing.yaml"
    return validate_policy(load_yaml(path)) if path.is_file() else None

def validate_policy(p):
    routes, intents, risks, gates = p.get("routes"), p.get("intents"), p.get("risks"), p.get("gates", {})
    if not all(isinstance(x, dict) and x for x in (routes, intents, risks)) or not isinstance(gates, dict):
        raise ValueError("routing.yaml needs routes, intents and risks mappings (gates optional)")
    for name, r in routes.items():
        if not isinstance(r, dict) or not (isinstance(r.get("workflow"), str) or (isinstance(r.get("workflow"), dict) and r["workflow"])):
            raise ValueError(f"route {name}: workflow must be a name or a mapping of repo sets to names")
        req = r.get("require", {})
        if not isinstance(req, dict) or set(req) - {"approvals", "stages", "reviews"}:
            raise ValueError(f"route {name}: require allows reviews, approvals and stages")
        if "reviews" in req and sorted(req["reviews"]) != ["final", "plan"]:
            raise ValueError(f"route {name}: require.reviews is [plan, final] (one plan review before implementation, one final review after every gate)")
    for intent, route in intents.items():
        if route not in routes: raise ValueError(f"intent {intent} maps to unknown route {route}")
    for gid, g in gates.items():
        if not isinstance(g, dict) or set(g) - GATE_KEYS or g.get("type") not in {"approval", "agent", "command"} or not g.get("after") \
                or (g["type"] == "agent" and not g.get("agent")) or (g["type"] == "command" and not (g.get("repo") and g.get("check"))):
            raise ValueError(f"gate {gid}: needs type approval|agent|command (agent needs agent; command needs repo and check), after: [anchor stage ids]")
    if "uncertain" not in risks:
        raise ValueError("risks must define 'uncertain': the gates added when affected paths cannot be verified")
    for rid, r in risks.items():
        if not isinstance(r, dict) or set(r) - {"label", "paths", "keywords", "gates"}:
            raise ValueError(f"risk {rid}: allows label, paths, keywords, gates")
        unknown = set(r.get("gates", [])) - set(gates)
        if unknown: raise ValueError(f"risk {rid}: undefined gates {', '.join(sorted(unknown))}")
    return p

def overlay(stages, gates, wanted, workflow):
    """Splice gate stages in, in policy order: a gate goes right after its first existing anchor and takes over the
    anchor's dependents. A gate whose anchor is missing is refused: it could not be enforced."""
    stages = [dict(s) for s in stages]
    for gid, g in gates.items():
        if gid not in wanted or any(s["id"] == gid for s in stages): continue
        ids = [s["id"] for s in stages]
        anchor = next((a for a in g["after"] if a in ids), None)
        if not anchor:
            raise ValueError(f"Cannot enforce gate {gid} on workflow '{workflow}': none of its anchors ({', '.join(g['after'])}) exist")
        for s in stages:
            if anchor in s.get("dependsOn", []): s["dependsOn"] = [gid if d == anchor else d for d in s["dependsOn"]]
        stage = {"id": gid, "type": g["type"], "dependsOn": [anchor], **({"agent": g["agent"]} if g["type"] == "agent" else {}),
                 **({"repo": g["repo"], "check": g["check"]} if g["type"] == "command" else {}),
                 **({"noteRequired": True} if g.get("noteRequired") else {}), "gate": True}
        stages.insert(ids.index(anchor) + 1, stage)
    return stages

def _sections(text):
    """Spec text minus Non-goals and Open questions, where 'no auth changes' must not count as an auth change."""
    keep, skip = [], False
    for part in re.split(r"^(#{1,3}\s+.*)$", text, flags=re.M):
        if re.match(r"#{1,3}\s+", part): skip = bool(re.match(r"#{1,3}\s+(non-goals|open questions)", part, re.I))
        if not skip: keep.append(part)
    return "".join(keep)

def affected_paths(text):
    m = re.search(r"^#{2,3}\s+affected components\s*$(.*?)(?=^#{1,3}\s|\Z)", text, re.M | re.S | re.I)
    return sorted({t.replace("\\", "/").strip("/") for t in re.findall(r"[\w.\-*\\/:]*[\\/][\w.\-*\\/]+", m.group(1) if m else "")})

def _risky(rule, path):
    return any(fnmatch.fnmatchcase("/" + path, p) or fnmatch.fnmatchcase("/" + path + "/", p) for p in rule.get("paths", []))

def detect_risks(policy, spec_text, inspect=None):
    """Escalating evidence: risk paths in Affected components, risk paths among direct importers of affected files (graph),
    and 'uncertain' when no affected path exists in the repositories. Keyword hits are advisory only."""
    tokens = affected_paths(spec_text)
    escalating, advisory = {}, {}
    for risk, rule in policy["risks"].items():
        hits = ["path " + t for t in tokens if _risky(rule, t)]
        if inspect:
            hits += [f"{imp} imports {f}" for f, imps in sorted(inspect["importers"].items()) for imp in imps if _risky(rule, imp.split(":", 1)[-1])]
        if hits: escalating[risk] = hits
        words = [k for k in rule.get("keywords", []) if re.search(r"\b" + re.escape(k) + r"\b", _sections(spec_text), re.I)]
        if words: advisory[risk] = ["keyword '" + k + "'" for k in words]
    if inspect is not None and not inspect["verified"]:
        escalating.setdefault("uncertain", []).append("no path under Affected components exists at the base revision of " + ", ".join(inspect["repos"]) if tokens
                                                      else "Affected components lists no paths")
    return escalating, advisory

def decide(policy, intent, repos, spec_text, proposed=(), workflows=None, override=None, inspect=None, extra_gates=()):
    """Pure routing decision. workflows: {name: validated stages}; inspect: {"repos", "verified", "importers"} from the
    dependency graph (None skips path verification). Raises ValueError with the reason when refused."""
    repos = sorted(set(repos))
    routes, risks_def, gates = policy["routes"], policy["risks"], policy.get("gates", {})
    if intent not in policy["intents"]:
        raise ValueError(f"No route for intent '{intent}' (routing.yaml intents: {', '.join(policy['intents'])})")
    unknown = set(proposed) - set(risks_def)
    if unknown: raise ValueError("Unknown risk flags: " + ", ".join(sorted(unknown)) + " (defined: " + ", ".join(risks_def) + ")")
    route = policy["intents"][intent]
    if not repos:
        raise ValueError(f"No registered workflow covers exactly no repositories for route {route}")
    escalating, advisory = detect_risks(policy, spec_text, inspect)
    risks = {k: list(v) for k, v in escalating.items()}
    for r in proposed: risks.setdefault(r, []).append("proposed by classifier")
    reasons = [f"intent {intent} -> route {route}"] + [f"risk {r} adds {', '.join(risks_def[r].get('gates', [])) or 'no gates'}: {'; '.join(v)}" for r, v in sorted(risks.items())]
    target = routes[route]["workflow"]
    if isinstance(target, dict):
        target = target.get(",".join(repos))
        if not target and not override:
            raise ValueError(f"No registered workflow covers exactly {', '.join(repos)} for route {route} (routing.yaml maps: {', '.join(routes[route]['workflow'])})")
    chosen = override or target
    if chosen not in (workflows or {}):
        raise ValueError(f"Workflow '{chosen}' does not exist (available: {', '.join(sorted(workflows or {}))})")
    unknown = set(extra_gates) - set(gates)
    if unknown: raise ValueError("factory.local.yaml approvals.gates names unknown gates: " + ", ".join(sorted(unknown)) + " (routing.yaml gates: " + ", ".join(gates) + ")")
    wanted = {g for r in risks for g in risks_def[r].get("gates", [])} | set(extra_gates)
    if extra_gates: reasons.append("factory.local.yaml always adds " + ", ".join(extra_gates))
    stages = overlay(prune(workflows[chosen], repos), gates, wanted, chosen)
    need = routes[route].get("require", {})
    approvals = sum(s["type"] == "approval" for s in stages)
    missing = [s for s in need.get("stages", []) if s not in {x["id"] for x in stages}]
    problems = review_problems(stages) if "reviews" in need else []
    if approvals < need.get("approvals", 0) or missing or problems:
        detail = (f"route {route} requires " + ("a plan review and a final review" if "reviews" in need else f"{need.get('approvals', 0)} approvals")
                  + (f" and stages {', '.join(need['stages'])}" if need.get("stages") else "") + f"; '{chosen}' has {approvals} approvals"
                  + (f", missing {', '.join(missing)}" if missing else "") + (f" ({'; '.join(problems)})" if problems else ""))
        raise ValueError(("Override refused: " if override and override != target else "Routing policy error: ") + detail)
    if override and override != target: reasons.append(f"operator override: {target} -> {override}")
    labels = sorted({risks_def[r].get("label", r) for r in risks})
    return {"route": route, "labels": labels, "workflow": chosen, "repos": repos, "risks": risks, "advisory": advisory, "reasons": reasons,
            "gates": [s["id"] for s in stages if s.get("gate")], "approvals": approvals,
            "reviews": {review_of(s): s["id"] for s in stages if review_of(s)}, "extra_approvals": [s["id"] for s in stages if s["type"] == "approval" and not review_of(s)], "override": bool(override and override != target),
            "risk_names": sorted(risks_def), "risk_gates": {k: list(v.get("gates", [])) for k, v in sorted(risks_def.items())}, "stages": stages}

def review_problems(stages):
    """The two normal review points: exactly one plan review that every implementation stage waits for, and exactly
    one final review that waits for every other stage. Extra approvals (operator-configured gates) are allowed."""
    by_id = {s["id"]: s for s in stages}
    def ancestors(k):
        seen, todo = set(), list(by_id[k].get("dependsOn", []))
        while todo:
            x = todo.pop()
            if x not in seen: seen.add(x); todo += by_id[x].get("dependsOn", [])
        return seen
    plan = [s["id"] for s in stages if review_of(s) == "plan"]; final = [s["id"] for s in stages if review_of(s) == "final"]
    out = [f"{len(plan)} plan reviews"] if len(plan) != 1 else []
    out += [f"{len(final)} final reviews"] if len(final) != 1 else []
    if out: return out
    late = [s["id"] for s in stages if s["type"] == "agent" and s.get("repo") and plan[0] not in ancestors(s["id"])]
    early = [s["id"] for s in stages if s["id"] != final[0] and s["id"] not in ancestors(final[0])]
    return ([f"implementation before the plan review: {', '.join(late)}"] if late else []) + ([f"not checked before the final review: {', '.join(early)}"] if early else [])

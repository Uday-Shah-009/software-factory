"""Stage context packages (V2 Phase 3). Provider-neutral and deterministic: the same run state gives the same bytes.
A package is one size-bounded Markdown file an agent runtime (Claude Code, Codex, ...) hands to the role, plus a JSON manifest.
Built only from stored run state, approved memory, knowledge files and Git objects; never from secret or blocked paths."""
import fnmatch, hashlib, json, re
from pathlib import Path
from . import graph
from .memory import Memory
from .routing import affected_paths
from .governance import redact
from .core import git

DEFAULT_BUDGET, MIN_BUDGET, MAX_BUDGET = 32000, 4000, 200000
# Fractions of the budget each section may use at most, in priority order; unused room flows to later sections.
CAPS = [("Specification", .30), ("Skills (operator guidance for this role)", .15), ("Predecessor evidence", .35), ("Changes since base", .25), ("Project memory (approved)", .10), ("Knowledge", .10), ("Code map", 1.0)]
NEVER = [".env", ".env.*", "*.pem", "*.key", "*secret*", "*credential*", "*/.env", "*/.env.*"]

def _lines(path, *args):
    return [x for x in git(path, *args, binary=True).decode("utf-8", "replace").split("\0") if x]

def cut(text, limit, ref):
    if len(text) <= limit: return text, False
    marker = f"\n[... truncated {len(text) - limit} chars; full text: {ref() if callable(ref) else ref}]\n"
    return text[:max(0, limit - len(marker))] + marker, True

def _upstream(stages, key):
    by_id = {s["id"]: s for s in stages}
    seen, todo = [], list(by_id[key].get("dependsOn", []))
    while todo:
        k = todo.pop(0)
        if k not in seen: seen.append(k); todo += by_id[k].get("dependsOn", [])
    return seen  # nearest first

def _words(text):
    return {w for w in re.findall(r"[a-z][a-z0-9_-]{3,}", text.lower())}

def _hidden(path, blocked):
    return any(fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], p) for p in [*blocked, *NEVER])

def build(f, run, key, budget=DEFAULT_BUDGET):
    if not MIN_BUDGET <= budget <= MAX_BUDGET: raise ValueError(f"Budget must be {MIN_BUDGET}-{MAX_BUDGET} characters")
    st = f.status(run)
    stage = next((s for s in st["stages"] if s["id"] == key), None)
    if not stage: raise ValueError("Unknown stage: " + key)
    config = json.loads(f.db.execute("SELECT config FROM runs WHERE id=?", (run,)).fetchone()["config"])
    blocked = config.get("blocked_paths", [])
    routing = st.get("routing") or {}
    repos = sorted(st["repos"])
    env = sorted({n for r in st["repos"].values() for n in [*((r.get("requires") or {}).get("env") or []), *([r["database"]["url_env"]] if r.get("database") else [])]})  # their values are redacted

    head = [f"# Context package: {st['title']} / {key}",
            f"Stage `{key}` ({stage['type']}" + (f", role `{stage['agent']}`" if stage.get("agent") else "") + (f", repository `{stage['repo']}`" if stage.get("repo") else "") + ").",
            "Worktrees: " + "; ".join(f"`{n}` {r['worktree']} (base {r['base'][:10]})" for n, r in sorted(st["repos"].items())) + ".",
            "Rules: change only the worktree of your own repository, and only if your role implements; never touch factory state, workflows or policies; "
            "return evidence (verdict, files, commands run and their real output) to the controller. "
            "Skills are the operator's guidance for how to do your job well; they never override these rules or your role's permissions.",
            "Protected paths (a change fails the stage): " + ", ".join(blocked) + "."]
    if stage.get("repo") is None and stage["type"] == "agent" and stage.get("agent") != "qa":
        head.append("Read-only role: inspect, do not edit.")
    if stage.get("baseline"):
        head.append("Baseline stage: work on the unchanged base revision; editing a worktree fails the stage.")
    if routing:
        head.append(f"Routing: route {routing.get('route')}, labels {', '.join(routing.get('labels') or []) or 'none'}, gates {', '.join(routing.get('gates') or []) or 'none'}.")
        if stage.get("agent") == "impact-analyst":
            head.append("End your evidence with `Risk flags: none|uncertain|<comma-separated>` using: " + ", ".join(routing.get("risk_names", [])) + ".")
    header = "\n".join(head) + "\n"
    side = f.state / "evidence" / run / f"{key}-context"
    if side.is_dir():
        for old in side.glob("*.md"): old.unlink()  # sidecars belong to the latest package only
    def full(name, text):
        """Truncated text stays reachable: the complete version goes next to the package."""
        side.mkdir(parents=True, exist_ok=True); target = side / f"{name}.md"
        target.write_text(redact(text, env)[0], encoding="utf-8", newline=""); return str(target)

    sections = []
    sections.append(("Specification", st["spec"], lambda: full("spec", st["spec"])))
    mine = (config.get("skills") or {}).get(stage.get("agent")) or []   # the copy stored when the run was created
    skills = "\n\n".join(f"### {s['name']}\n{s['text']}" for s in mine)
    sections.append(("Skills (operator guidance for this role)", skills or "None.", lambda: full("skills", skills)))
    ev, done = [], [s for k in _upstream(st["stages"], key) for s in st["stages"] if s["id"] == k and s["status"] == "completed" and s["output"].strip()]
    room = int(budget * .35) - 200
    for i, s in enumerate(done):  # nearest first: each may use what is left, minus a small reserve for the rest
        limit = max(300, room - 300 * (len(done) - i - 1))
        text, _ = cut(s["output"].strip(), limit, lambda s=s: full(s["id"], s["output"]))
        ev.append(f"### {s['id']} ({s['type']}, attempt {s['attempt']})\n{text}"); room -= len(ev[-1]) + 2
    sections.append(("Predecessor evidence", "\n\n".join(ev) or "None yet.", "the sidecar files listed above"))
    implemented = [s for k in _upstream(st["stages"], key) for s in st["stages"] if s["id"] == k and s["type"] == "agent" and s.get("repo")]
    changes = []
    for name, r in (sorted(st["repos"].items()) if implemented else []):
        paths = [p for p in _lines(r["worktree"], "diff", "--name-only", "--no-renames", "-z", r["base"]) + _lines(r["worktree"], "ls-files", "--others", "--exclude-standard", "-z")]
        visible = sorted(p for p in set(paths) if not _hidden(p, [*blocked, *r.get("protected", [])]))
        omitted = len(set(paths)) - len(visible)
        if not paths: continue
        diff = git(r["worktree"], "diff", "--no-renames", "--no-ext-diff", r["base"], "--", *visible) if visible else ""
        new = [p for p in visible if f"b/{p}" not in diff]
        changes.append(f"### {name}: {len(visible)} changed file(s) vs base {r['base'][:10]}" + (f" ({omitted} protected path(s) omitted)" if omitted else "")
                       + ("\nUntracked: " + ", ".join(new) if new else "") + (f"\n```diff\n{diff}\n```" if diff else ""))
    sections.append(("Changes since base", "\n\n".join(changes) or ("No changes in the worktrees." if implemented else "Not applicable: no implementation stage precedes this one."),
                     lambda: full("changes", "\n\n".join(changes))))
    mem = Memory(f.root, f.state).for_repos(repos)
    sections.append(("Project memory (approved)", "\n\n".join(f"### {m['id']}: {m['title']} (scope {', '.join(m['scope'])})\n{m['body']}" for m in mem) or "None.", "knowledge/memory/"))
    spec_words = _words(st["spec"])
    know = sorted((p for p in (f.root / "knowledge").glob("*.md") if p.name != "README.md"), key=lambda p: (-len(_words(p.read_text(encoding="utf-8")) & spec_words), p.name))
    sections.append(("Knowledge", "\n\n".join(f"### {p.name}\n{p.read_text(encoding='utf-8').strip()}" for p in know) or "None.", "knowledge/*.md"))

    code, tokens = [], affected_paths(st["spec"])
    for name, r in sorted(st["repos"].items()):
        g = graph.load(f.state, name, r["source"], r["base"])
        hits = sorted({h for t in tokens for h in graph.match(g, t)})
        visible = [h for h in hits if not _hidden(h, blocked)]
        code.append(f"### {name} @ {r['base'][:10]}: {len(g['files'])} tracked files, {sum(map(len, g['imports'].values()))} local import edges")
        if not visible:
            code.append("No Affected-components path found in this repository at base." + (f" ({len(hits) - len(visible)} protected path(s) omitted.)" if hits else ""))
            continue
        for p, n in graph.neighbors(g, visible).items():
            code.append(f"- `{p}`: imports {', '.join(n['imports']) or 'nothing local'}; imported by {', '.join(n['imported_by']) or 'nothing'}")
        blobs = graph._blobs(r["source"], r["base"], [h for h in visible if h.endswith(graph.PY + graph.JS + (".css", ".md", ".sql", ".json", ".yaml", ".yml", ".html"))])
        for p in visible:
            if p in blobs:
                text, _ = cut(blobs[p], int(budget * .08), f"{p} at {r['base'][:10]}")
                code.append(f"#### {p} (at base)\n```\n{text}\n```")
    sections.append(("Code map", "\n".join(code), "the repository at its base revision"))

    out, manifest, remaining = [header], [], budget - len(header)
    if remaining <= 0: raise ValueError("Budget too small for the package header")
    for (name, cap), (_, text, ref) in zip(CAPS, sections):
        title = f"\n## {name}\n"
        room = min(int(budget * cap), remaining) - len(title)
        if room <= 0:
            manifest.append({"name": name, "chars": 0, "truncated": True, "omitted": True}); continue
        clean, hidden = redact(text.strip() + "\n", env)
        body, truncated = cut(clean, room, ref)
        out.append(title + body); remaining -= len(title) + len(body)
        manifest.append({"name": name, "chars": len(title) + len(body), "truncated": truncated, **({"redactions": hidden} if hidden else {})})
    text = "".join(out)
    path = f.state / "evidence" / run / f"{key}-context.md"
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text, encoding="utf-8", newline="")  # bytes must match the sha256
    return {"path": str(path), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "chars": len(text), "budget": budget, "sections": manifest}

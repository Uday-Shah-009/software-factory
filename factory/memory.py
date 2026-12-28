"""Project memory (V2 Phase 3). Provider-neutral.
Anyone (controller, adapter, operator) may propose a fact; only an operator approval of the exact presented text promotes
it to knowledge/memory/, which context packages read. Proposals and the decision log stay in the private state dir."""
import hashlib, json, re
from pathlib import Path
import yaml
from .core import now, slug

from .governance import find_secrets  # content-based, shared with context packages and audit exports
MAX_BODY = 4000

class Memory:
    def __init__(self, root, state):
        self.approved = Path(root) / "knowledge" / "memory"
        self.dir = Path(state) / "memory"
        self.proposals, self.rejected, self.presented = self.dir / "proposals", self.dir / "rejected", self.dir / "presented"

    @staticmethod
    def _parse(path):
        text = path.read_text(encoding="utf-8")
        m = re.match(r"---\n(.*?)\n---\n(.*)\Z", text, re.S)
        if not m: raise ValueError(f"{path.name}: missing front matter")
        return {**yaml.safe_load(m.group(1)), "body": m.group(2).strip(), "path": str(path)}

    @staticmethod
    def _write(path, meta, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8") as f:  # never overwrite
            f.write("---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True) + "---\n" + body.strip() + "\n")

    def _all(self, folder):
        return [self._parse(p) for p in sorted(folder.glob("MEM-*.md"))] if folder.is_dir() else []

    def _find(self, mem_id):
        hits = list(self.proposals.glob(mem_id + ".md")) if re.fullmatch(r"MEM-\d{3,}", mem_id or "") else []
        if not hits: raise ValueError(f"No proposal {mem_id} (see: memory list)")
        return hits[0]

    @staticmethod
    def token(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]

    def _log(self, **entry):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "log.jsonl", "a", encoding="utf-8") as f: f.write(json.dumps({"at": now(), **entry}) + "\n")

    def propose(self, title, body, scope, source, known_scopes=None):
        title = " ".join(str(title).split())
        if not 1 <= len(title) <= 100: raise ValueError("Title must be 1-100 characters on one line")
        if not body.strip() or len(body) > MAX_BODY: raise ValueError(f"Body must be 1-{MAX_BODY} characters: one focused fact, decision or convention")
        if find_secrets(title + "\n" + body): raise ValueError("Refused: the text looks like it contains a credential or secret")
        scope = sorted(set(scope)) or ["all"]
        if known_scopes is not None:
            bad = [s for s in scope if s != "all" and s not in known_scopes]
            if bad: raise ValueError("Unknown scope: " + ", ".join(bad) + " (use registered repositories or all)")
        if not str(source).strip(): raise ValueError("Source required (e.g. run/stage, or operator)")
        existing = self._all(self.proposals) + self._all(self.approved)
        if any(e["title"].lower() == title.lower() for e in existing): raise ValueError(f"A memory titled '{title}' already exists or is proposed")
        n = max([int(re.match(r"MEM-(\d+)", p.name).group(1)) for d in (self.proposals, self.rejected, self.approved) if d.is_dir() for p in d.glob("MEM-*.md")], default=0) + 1
        mem_id = f"MEM-{n:03d}"
        self._write(self.proposals / f"{mem_id}.md", {"id": mem_id, "title": title, "scope": scope, "status": "proposed", "source": str(source), "proposed": now()}, body)
        self._log(id=mem_id, action="proposed", source=str(source))
        return {"id": mem_id, "title": title, "scope": scope, "status": "proposed"}

    def show(self, mem_id):
        """Present a proposal; the next approve/reject is bound to exactly this text."""
        path = self._find(mem_id)
        tok = self.token(path)
        self.presented.mkdir(parents=True, exist_ok=True); (self.presented / mem_id).write_text(tok, encoding="utf-8")
        return {**self._parse(path), "token": tok}

    def _decide(self, mem_id, note):
        if not note.strip(): raise ValueError("A note is required")
        path = self._find(mem_id)
        shown = self.presented / mem_id
        if not shown.is_file(): raise ValueError(f"{mem_id} has not been presented; show it first")
        if shown.read_text(encoding="utf-8") != self.token(path): raise ValueError(f"{mem_id} changed since it was presented; show it again")
        return path, self._parse(path)

    def approve(self, mem_id, note):
        path, m = self._decide(mem_id, note)
        meta = {k: m[k] for k in ("id", "title", "scope", "source", "proposed")}
        target = self.approved / f"{mem_id}-{slug(m['title'])}.md"
        self._write(target, {**meta, "status": "approved", "approved": now(), "approval_note": note.strip()}, m["body"])
        path.unlink(); (self.presented / mem_id).unlink()
        self._log(id=mem_id, action="approved", note=note.strip())
        return {"id": mem_id, "status": "approved", "path": str(target)}

    def reject(self, mem_id, note):
        path, m = self._decide(mem_id, note)
        self._write(self.rejected / path.name, {**{k: m[k] for k in ("id", "title", "scope", "source", "proposed")}, "status": "rejected", "rejected": now(), "note": note.strip()}, m["body"])
        path.unlink(); (self.presented / mem_id).unlink()
        self._log(id=mem_id, action="rejected", note=note.strip())
        return {"id": mem_id, "status": "rejected"}

    def list(self):
        pick = lambda e: {k: e[k] for k in ("id", "title", "scope", "status", "source")}
        return {"proposed": [pick(e) for e in self._all(self.proposals)], "approved": [pick(e) for e in self._all(self.approved)]}

    def for_repos(self, repos):
        """Approved entries in scope for these repositories, in id order."""
        return [e for e in self._all(self.approved) if "all" in e["scope"] or set(e["scope"]) & set(repos)]

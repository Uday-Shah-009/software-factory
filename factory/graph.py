"""Deterministic import graph of one repository revision (Python and JS/TS). Provider-neutral; no embeddings.
Read from Git objects at a commit (never the working tree), cached under <state>/graph/<name>-<commit>.json."""
import ast, json, posixpath, re, subprocess
from pathlib import Path
from .core import git

PY = (".py",)
JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
MAX_BYTES = 512 * 1024  # skip generated/minified giants
JS_SPEC = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(\s*|\brequire\s*\(\s*|^\s*import\s+)['"]([^'"\n]+)['"]""", re.M)

def _blobs(repo, commit, paths):
    """Contents of paths at commit via one `git cat-file --batch` call."""
    if not paths: return {}
    p = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"], input="".join(f"{commit}:{x}\n" for x in paths).encode(),
                       capture_output=True, timeout=120)
    out, data, i = {}, p.stdout, 0
    for path in paths:
        nl = data.index(b"\n", i); header = data[i:nl].split(); i = nl + 1
        if len(header) < 3 or header[1] != b"blob": continue
        size = int(header[2]); out[path] = data[i:i + size].decode("utf-8", "replace"); i += size + 1
    return out

def _py_index(files):
    full, suffix = {}, {}
    for f in files:
        if not f.endswith(".py"): continue
        mod = f[:-3].replace("/", ".")
        if mod.endswith(".__init__"): mod = mod[:-9]
        full[mod] = f
        parts = mod.split(".")
        for k in range(1, len(parts)): suffix.setdefault(".".join(parts[k:]), []).append(f)
    return full, suffix

def _py_imports(path, text, full, suffix):
    try: tree = ast.parse(text)
    except SyntaxError: return [], []
    pkg = path[:-3].replace("/", ".").split(".")[:-1] if not path.endswith("__init__.py") else path.split("/")[:-1]
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import): names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(pkg[:len(pkg) - node.level + 1] + ([node.module] if node.module else [])) if node.level else (node.module or "")
            names += [base] + [base + "." + a.name for a in node.names if a.name != "*"]
    local, external, tops = set(), set(), {m.split(".")[0] for m in full} | set(suffix)
    for n in names:
        n = n.strip(".")
        if not n: continue
        hit = full.get(n) or (suffix[n][0] if len(suffix.get(n, [])) == 1 else None)
        if hit: local.add(hit) if hit != path else None
        elif n.split(".")[0] not in tops: external.add(n.split(".")[0])
    return sorted(local), sorted(external)

def _js_imports(path, text, files):
    local, external = set(), set()
    for spec in JS_SPEC.findall(text):
        if not spec.startswith("."):
            external.add("/".join(spec.split("/")[:2 if spec.startswith("@") else 1])); continue
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        for cand in [base] + [base + e for e in JS] + [base + "/index" + e for e in JS]:
            if cand in files and cand != path: local.add(cand); break
    return sorted(local), sorted(external)

def build(repo, commit):
    sizes = {}
    for line in git(repo, "ls-tree", "-r", "-l", "-z", commit, binary=True).decode("utf-8", "replace").split("\0"):
        if "\t" in line:
            meta, path = line.split("\t", 1); sizes[path] = meta.split()[3]  # "<mode> <type> <sha> <size>\t<path>"
    files = sorted(sizes)
    src = [f for f in files if f.endswith(PY + JS) and sizes[f].isdigit() and int(sizes[f]) <= MAX_BYTES]
    texts = _blobs(repo, commit, src)
    full, suffix = _py_index(files); fileset = set(files)
    imports, external = {}, {}
    for f in src:
        loc, ext = _py_imports(f, texts.get(f, ""), full, suffix) if f.endswith(PY) else _js_imports(f, texts.get(f, ""), fileset)
        if loc: imports[f] = loc
        if ext: external[f] = ext
    return {"commit": commit, "files": sorted(files), "imports": imports, "external": external}

def load(state_dir, name, repo, ref="HEAD"):
    commit = git(repo, "rev-parse", "--verify", ref + "^{commit}")
    cache = Path(state_dir) / "graph" / f"{name}-{commit}.json"
    if cache.is_file(): return json.loads(cache.read_text(encoding="utf-8"))
    g = build(repo, commit)
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp"); tmp.write_text(json.dumps(g), encoding="utf-8"); tmp.replace(cache)
    return g

def importers(g):
    rev = {}
    for f, deps in g["imports"].items():
        for d in deps: rev.setdefault(d, []).append(f)
    return {k: sorted(v) for k, v in rev.items()}

def match(g, token):
    """Tracked files a spec path refers to: exact file, a file the token ends with, or everything under a directory."""
    t = token.replace("\\", "/").strip("/")
    hits = [f for f in g["files"] if f == t or t.endswith("/" + f) or f.startswith(t + "/")]
    if not hits:  # absolute path into the repo: strip leading segments until something matches
        parts = t.split("/")
        for k in range(1, len(parts)):
            sub = "/".join(parts[k:])
            hits = [f for f in g["files"] if f == sub or f.startswith(sub + "/")]
            if hits: break
    return sorted(hits)

def neighbors(g, paths):
    rev = importers(g)
    return {p: {"imports": g["imports"].get(p, []), "imported_by": rev.get(p, [])} for p in paths}

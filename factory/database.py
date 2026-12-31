"""Local test-database prerequisites and plan-bound migrations (V2.1). Provider-neutral, engine-only.

The operator registers the database of a repository (`database:` in repositories.local.yaml): provider, the NAME of
the env var holding its URL (the one the tests use), an explicit `designation: local-test`, and the migration tool.
The engine never stores, logs or returns the URL or its password: evidence carries a fingerprint and host:port/db.

A migration runs only as the engine stage `db-migrate`, after the operator approved the plan. That approval is bound
to the plan text (its `Migration scope` list), the database target fingerprint seen by `db-prereq`, and the migration
files the implementer generated: every operation in them must be inside the approved scope, applied migrations are
immutable, and anything unparseable or out of scope blocks the run for the operator."""
import fnmatch, hashlib, ipaddress, json, os, re, socket, sqlite3, subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

CHECKS = {"db-prereq", "db-migrate"}
DESIGNATIONS = {"local-test", "local-dev"}
PROVIDERS = {"postgresql": 5432, "mysql": 3306, "sqlite": None}
SCHEMES = {"postgresql": ("postgres", "postgresql"), "mysql": ("mysql", "mariadb"), "sqlite": ("sqlite",)}
UNSAFE_NAME = re.compile(r"prod|production|staging|stage|live|primary|replica", re.I)
PRISMA = "node_modules/prisma/build/index.js"
# Default commands per tool; argv lists, run in the repository (or migrations.cwd) without a shell.
TOOLS = {
    "alembic": {"paths": ["alembic/versions/*.py", "*/alembic/versions/*.py", "migrations/versions/*.py", "*/migrations/versions/*.py"],
                "status": ["alembic", "current"], "heads": ["alembic", "heads"], "upgrade": ["alembic", "upgrade", "head"]},
    # node + the package's own entry point: checks never run .cmd shims (npx is npx.cmd on Windows)
    "prisma": {"paths": ["prisma/migrations/*/migration.sql", "*/prisma/migrations/*/migration.sql"],
               "status": ["node", PRISMA, "migrate", "status"], "upgrade": ["node", PRISMA, "migrate", "deploy"]},
    "drizzle": {"paths": ["drizzle/*.sql", "*/drizzle/*.sql", "drizzle/meta/*.json", "*/drizzle/meta/*.json"],
                "upgrade": ["node", "node_modules/drizzle-kit/bin.cjs", "migrate"]},
    "django": {"paths": ["*/migrations/0*.py"], "status": ["python", "manage.py", "showmigrations"],
               "upgrade": ["python", "manage.py", "migrate"], "verify": ["python", "manage.py", "migrate", "--check"]},
}
# Schema introspection after the upgrade, through the project's own tooling: {table: [columns]} as the DATABASE reports
# it. SQLite is read natively; drizzle on a server database needs migrations.introspect (argv printing that JSON).
SQLA = ("import json,os,sys,sqlalchemy as s;i=s.inspect(s.create_engine(os.environ[sys.argv[1]]));"
        "print(json.dumps({t:[c['name'] for c in i.get_columns(t)] for t in i.get_table_names()}))")
DJANGO_SCHEMA = ("import json;from django.db import connection as c;k=c.cursor();"
                 "print(json.dumps({t:[d.name for d in c.introspection.get_table_description(k,t)] for t in c.introspection.table_names(k)}))")
INTROSPECT = {"alembic": ["python", "-c", SQLA, "{env}"], "django": ["python", "manage.py", "shell", "-c", DJANGO_SCHEMA],
              "prisma": ["node", PRISMA, "db", "pull", "--print"]}
BOOKKEEPING = {"alembic_version", "django_migrations", "_prisma_migrations", "__drizzle_migrations", "sqlite_sequence"}
PLAN_SECTIONS = ["schema changes", "affected tables", "migration strategy", "data integrity", "effects on", "verification", "recovery", "migration scope"]
OPS = {"create_table", "drop_table", "rename_table", "add_column", "drop_column", "alter_column", "rename_column",
       "create_index", "drop_index", "add_constraint", "drop_constraint", "create_type", "drop_type", "modify_data"}
DESTRUCTIVE = {"drop_table", "rename_table", "drop_column", "alter_column", "rename_column", "drop_index", "drop_constraint", "drop_type", "modify_data"}
REVERSES = {"drop_table": "create_table", "drop_column": "add_column", "drop_index": "create_index", "drop_constraint": "add_constraint", "drop_type": "create_type"}

def validate(cfg):
    """Problems with a registry `database` block (configuration only; nothing is contacted)."""
    if not isinstance(cfg, dict): return ["database must be a mapping"]
    out = []
    if cfg.get("provider") not in PROVIDERS: out.append(f"database.provider must be one of {', '.join(PROVIDERS)}")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", str(cfg.get("url_env", ""))): out.append("database.url_env must name the env var with the test database URL (e.g. TEST_DATABASE_URL)")
    if cfg.get("tool_env") is not None and not re.fullmatch(r"[A-Z][A-Z0-9_]*", str(cfg["tool_env"])): out.append("database.tool_env must be an env var name")
    if cfg.get("designation") not in DESIGNATIONS:
        out.append("database.designation must be local-test or local-dev: the operator's explicit statement that this is a disposable local database")
    m = cfg.get("migrations")
    if not isinstance(m, dict) or m.get("tool") not in TOOLS: out.append(f"database.migrations.tool must be one of {', '.join(TOOLS)}")
    else:
        for k in ("status", "heads", "upgrade", "verify", "introspect"):
            if k in m and not (isinstance(m[k], list) and m[k] and all(isinstance(x, str) and x for x in m[k])): out.append(f"database.migrations.{k} must be a non-empty argv list")
        if "paths" in m and not (isinstance(m["paths"], list) and m["paths"] and all(isinstance(x, str) and x for x in m["paths"])): out.append("database.migrations.paths must be a list of path patterns")
        if "cwd" in m and (not isinstance(m["cwd"], str) or Path(m["cwd"]).is_absolute() or ".." in Path(m["cwd"]).parts): out.append("database.migrations.cwd must be a relative path inside the repository")
    return out

def tool(cfg):
    """The effective migration commands: tool defaults overridden by the registry."""
    m = cfg["migrations"]
    out = {**TOOLS[m["tool"]], **{k: m[k] for k in ("paths", "status", "heads", "upgrade", "verify", "introspect", "cwd") if k in m}, "tool": m["tool"]}
    if "introspect" not in out and m["tool"] in INTROSPECT and cfg.get("provider") != "sqlite":
        out["introspect"] = [cfg.get("tool_env") or cfg["url_env"] if x == "{env}" else x for x in INTROSPECT[m["tool"]]]
    return out

def target(cfg, environ=None):
    """Parse the URL from the env var; returns ({provider, host, port, name, where, fingerprint}, problems).
    The URL and password never leave this function."""
    env = os.environ if environ is None else environ
    raw = env.get(cfg["url_env"])
    if not raw: return None, [f"{cfg['url_env']} is not set in the environment the tests run in"]
    try:
        u = urlsplit(raw); port = u.port
    except ValueError:
        return None, [f"{cfg['url_env']} is not a valid database URL"]
    scheme = u.scheme.split("+")[0].lower()
    if scheme not in SCHEMES.get(cfg["provider"], ()):
        return None, [f"{cfg['url_env']} uses scheme '{scheme}', not the registered provider {cfg['provider']}"]
    if cfg["provider"] == "sqlite":
        name = unquote(u.path[1:] if u.path.startswith("/") else u.path) or ":memory:"   # sqlite:////abs keeps its leading /
        t = {"provider": "sqlite", "host": "local-file", "port": None, "name": name, "user": ""}
    else:
        t = {"provider": cfg["provider"], "host": (u.hostname or "").lower(), "port": port or PROVIDERS[cfg["provider"]],
             "name": unquote(u.path.lstrip("/")), "user": unquote(u.username or "")}
    t["where"] = f"local file {Path(t['name']).name}" if t["provider"] == "sqlite" else f"{t['host']}:{t['port']}/{t['name']}"
    t["fingerprint"] = hashlib.sha256("|".join(map(str, (t["provider"], t["host"], t["port"], t["name"], t["user"], cfg["url_env"]))).encode()).hexdigest()[:16]
    return t, []

def loopback(host):
    if host in ("localhost", "local-file"): return True
    try: return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError: return False

def authorized(cfg, t):
    """Every independent reason this target may not be migrated automatically (all must pass: the operator's
    designation, a loopback host, and a name that does not look like a shared environment)."""
    out = []
    if cfg.get("designation") not in DESIGNATIONS: out.append("the registry does not designate this database local-test or local-dev")
    if not loopback(t["host"]): out.append(f"host {t['host'] or '(none)'} is not loopback: only a local database is migrated automatically")
    if not t["name"]: out.append("the URL names no database")
    elif UNSAFE_NAME.search(Path(t["name"]).name) or UNSAFE_NAME.search(cfg["url_env"]): out.append(f"database '{t['name']}' or {cfg['url_env']} looks like a shared environment (prod/staging/live)")
    return out

def secrets(cfg, environ=None):
    """Values that must never appear in evidence: the URL, its password and its user:password pair."""
    raw = (os.environ if environ is None else environ).get(cfg["url_env"]) or ""
    out = [raw] if raw else []
    try:
        u = urlsplit(raw)
        if u.password: out += [u.password, unquote(u.password)]
    except ValueError: pass
    return [s for s in out if len(s) >= 3]

def redact(text, values):
    for v in sorted(values, key=len, reverse=True): text = text.replace(v, "<redacted>")
    return re.sub(r"(\w+://[^:/\s@]+:)[^@\s]+@", r"\1<redacted>@", text)  # any other URL credentials

def tcp(host, port, timeout=3.0):
    try:
        with socket.create_connection((host, port), timeout=timeout): return None
    except OSError as e: return f"cannot connect to {host}:{port} ({e.__class__.__name__})"

def run(argv, cwd, env, timeout=300):
    from .core import executable
    try:
        p = subprocess.run([executable(argv[0]), *argv[1:]], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, (p.stdout + ("\n" + p.stderr if p.stderr else "")).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)

def environment(cfg, environ=None):
    """The subprocess env: the engine's own, plus the URL under the name the tool reads (tool_env, default url_env),
    so the tool can only reach the database the prerequisites verified."""
    env = dict(os.environ if environ is None else environ)
    if cfg.get("tool_env") and env.get(cfg["url_env"]): env[cfg["tool_env"]] = env[cfg["url_env"]]
    return env

def diagnose(output):
    if re.search(r"No module named|ModuleNotFoundError|Cannot find module|could not load driver|driver.*not (found|installed)", output, re.I): return "database driver or migration tool package missing in the repository environment"
    if re.search(r"could not connect|connection refused|ECONNREFUSED|timeout expired|Can't reach database", output, re.I): return "database not reachable with the configured URL"
    if re.search(r"authentication failed|password authentication|access denied", output, re.I): return "database rejected the credentials"
    if re.search(r"does not exist", output, re.I): return "the database or a referenced object does not exist"
    return None

def prerequisites(cfg, worktree, environ=None):
    """Everything an approved migration and the DB tests need, checked once, early. Returns (ok, lines, target)."""
    lines, problems = [], validate(cfg)
    if problems: return False, ["Configuration: " + p for p in problems], None
    t, problems = target(cfg, environ)
    if t:
        lines.append(f"Target: {t['provider']} {t['where']} (fingerprint {t['fingerprint']}; URL from {cfg['url_env']}, not recorded)")
        problems += authorized(cfg, t)
        if t["provider"] != "sqlite" and not problems:
            err = tcp(t["host"], t["port"]); problems += [err] if err else []
            lines.append("Connectivity: " + ("tcp ok" if not err else err))
    tl = tool(cfg); cwd = Path(worktree) / tl.get("cwd", ".")
    lines.append(f"Provider: {cfg['provider']}; migration tool: {tl['tool']} (in {tl.get('cwd', '.')})")
    from .core import executable
    for k in ("upgrade", "status", "heads", "verify", "introspect"):
        if k in tl:
            try: executable(tl[k][0])
            except OSError as e: problems.append(f"migration {k} command: {e}")
    if not cwd.is_dir(): problems.append(f"migrations.cwd {tl.get('cwd')} does not exist in the repository")
    if t and t["provider"] != "sqlite" and "introspect" not in tl:
        problems.append(f"no schema introspection for {tl['tool']} on {t['provider']}: set database.migrations.introspect (argv printing {{table: [columns]}} JSON)")
    if not problems and "status" in tl:
        code, out = run(tl["status"], cwd, environment(cfg, environ), timeout=120)
        out = redact(out, secrets(cfg, environ))
        lines.append(f"$ {' '.join(tl['status'])}\nexit={code}\n{out[-3000:]}")
        if code != 0: problems.append("migration status failed: " + (diagnose(out) or "see output above"))
    if not problems and t:
        sc, why = schema(cfg, tl, t, cwd, environment(cfg, environ), hide=secrets(cfg, environ))
        lines.append("Schema introspection: " + (f"ok, {len(sc)} tables" if sc is not None else why))
        if sc is None: problems.append("schema introspection failed: the migration could not be verified against the database")
    return not problems, lines + ["Problem: " + p for p in problems], t

# ---- the approved plan: required sections and the machine-checkable migration scope ----
def plan_problems(text):
    heads = [h.strip().lower() for h in re.findall(r"^#{2,4}\s+(.+)$", text, re.M)]
    missing = [s for s in PLAN_SECTIONS if not any(s in h for h in heads)]
    out = ["plan lacks database sections: " + ", ".join(missing)] if missing else []
    scope, bad = scope_of(text)
    if not scope and not missing: out.append("Migration scope lists no operations (one '- <operation> <table>[.<column>]' per line)")
    if bad: out.append("Migration scope has unknown operations: " + "; ".join(bad) + f" (use: {', '.join(sorted(OPS))})")
    return out

def scope_of(text):
    m = re.search(r"^#{2,4}\s+migration scope\b[^\n]*$(.*?)(?=^#{1,4}\s|\Z)", text, re.M | re.S | re.I)
    scope, bad = [], []
    for line in (m.group(1).splitlines() if m else []):
        line = line.strip().strip("`")
        if not line.startswith(("- ", "* ")): continue
        parts = line[2:].strip().strip("`").split()
        if len(parts) >= 2 and parts[0].lower() in OPS: scope.append((parts[0].lower(), norm(parts[1])))
        else: bad.append(line[2:].strip())
    return scope, bad

def norm(name):
    return ".".join(p.strip('"`[]\'') for p in name.lower().split(".")[-2:])

# ---- operations in migration files ----
def _upgrade_body(text):
    m = re.search(r"^def upgrade\(.*?$(.*?)(?=^def |\Z)", text, re.M | re.S)
    return m.group(1) if m else text

Q = r"""['"]([\w.]+)['"]"""
ALEMBIC = [("create_table", rf"op\.create_table\(\s*{Q}", "{0}"), ("drop_table", rf"op\.drop_table\(\s*{Q}", "{0}"),
           ("rename_table", rf"op\.rename_table\(\s*{Q}", "{0}"),
           ("add_column", rf"op\.add_column\(\s*{Q}\s*,\s*sa\.Column\(\s*{Q}", "{0}.{1}"),
           ("drop_column", rf"op\.drop_column\(\s*{Q}\s*,\s*{Q}", "{0}.{1}"), ("alter_column", rf"op\.alter_column\(\s*{Q}\s*,\s*{Q}", "{0}.{1}"),
           ("create_index", rf"op\.create_index\(\s*(?:op\.f\()?{Q}\)?\s*,\s*{Q}", "{1}"), ("drop_index", rf"op\.drop_index\(\s*(?:op\.f\()?{Q}\)?(?:\s*,\s*table_name\s*=\s*{Q})?", "{1}"),
           ("add_constraint", rf"op\.create_(?:foreign_key|unique_constraint|check_constraint|primary_key)\(\s*(?:op\.f\()?{Q}\)?\s*,\s*{Q}", "{1}"),
           ("drop_constraint", rf"op\.drop_constraint\(\s*(?:op\.f\()?{Q}\)?\s*,\s*{Q}", "{1}")]
DJANGO = [("create_table", rf"migrations\.CreateModel\(\s*name\s*=\s*{Q}", "{0}"), ("drop_table", rf"migrations\.DeleteModel\(\s*name\s*=\s*{Q}", "{0}"),
          ("add_column", rf"migrations\.AddField\(\s*model_name\s*=\s*{Q}\s*,\s*name\s*=\s*{Q}", "{0}.{1}"),
          ("drop_column", rf"migrations\.RemoveField\(\s*model_name\s*=\s*{Q}\s*,\s*name\s*=\s*{Q}", "{0}.{1}"),
          ("alter_column", rf"migrations\.AlterField\(\s*model_name\s*=\s*{Q}\s*,\s*name\s*=\s*{Q}", "{0}.{1}"),
          ("create_index", rf"migrations\.AddIndex\(\s*model_name\s*=\s*{Q}", "{0}"), ("drop_index", rf"migrations\.RemoveIndex\(\s*model_name\s*=\s*{Q}", "{0}"),
          ("add_constraint", rf"migrations\.AddConstraint\(\s*model_name\s*=\s*{Q}", "{0}"), ("drop_constraint", rf"migrations\.RemoveConstraint\(\s*model_name\s*=\s*{Q}", "{0}")]

def ops_python(text, rules, call):
    """(ops, unverifiable) for an alembic or django migration: every call must be one we recognise."""
    body = _upgrade_body(text) if call == "op" else text
    found, spans = [], []
    for name, rx, fmt in rules:
        for m in re.finditer(rx, body):
            found.append((name, norm(fmt.format(*[g or "" for g in m.groups()]).strip(".")) or "*"))
            spans.append(m.start())
    # every call on the module (op.x( / migrations.X() must be a recognised one
    calls = [m.start() for m in re.finditer(rf"\b{'op' if call == 'op' else 'migrations'}\.(\w+)\(", body)
             if not (call == "op" and m.group(1) == "f") and not (call == "migrations" and m.group(1) in ("Migration", "swappable_dependency"))]
    odd = sorted({re.match(r"[\w.]+", body[i:]).group(0) for i in calls if i not in spans})
    sqls = re.findall(r"op\.execute\(\s*(?:sa\.text\()?\s*(?:'''|\"\"\"|['\"])(.*?)(?:'''|\"\"\"|['\"])\s*\)", body, re.S) if call == "op" else []
    if sqls:
        odd = [o for o in odd if o != "op.execute"]  # shortcut: one SQL literal clears every op.execute; a mixed literal/variable file passes the variable one
        for s in sqls:
            o, u = ops_sql(s); found += o; odd += u
    return found, odd

def ops_sql(text):
    text = re.sub(r"--[^\n]*|/\*.*?\*/", "", text, flags=re.S)
    found, odd = [], []
    ident = r"(?:IF\s+(?:NOT\s+)?EXISTS\s+)?((?:[\"`\[]?\w+[\"`\]]?\.)?[\"`\[]?\w+[\"`\]]?)"
    for stmt in (s.strip() for s in text.split(";")):
        if not stmt or re.match(r"(BEGIN|COMMIT|START TRANSACTION|SET\s|PRAGMA\s)", stmt, re.I): continue
        if m := re.match(rf"CREATE\s+(?:UNLOGGED\s+)?TABLE\s+{ident}", stmt, re.I): found.append(("create_table", norm(m.group(1))))
        elif m := re.match(rf"DROP\s+TABLE\s+{ident}", stmt, re.I): found.append(("drop_table", norm(m.group(1))))
        elif m := re.match(rf"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?\S+\s+ON\s+(?:ONLY\s+)?{ident}", stmt, re.I): found.append(("create_index", norm(m.group(1))))
        elif re.match(r"DROP\s+INDEX\b", stmt, re.I): found.append(("drop_index", "*"))
        elif m := re.match(rf"CREATE\s+TYPE\s+{ident}", stmt, re.I): found.append(("create_type", norm(m.group(1))))
        elif m := re.match(rf"DROP\s+TYPE\s+{ident}", stmt, re.I): found.append(("drop_type", norm(m.group(1))))
        elif m := re.match(rf"(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?)\s+(?:ONLY\s+)?{ident}", stmt, re.I): found.append(("modify_data", norm(m.group(1))))
        elif m := re.match(rf"ALTER\s+TABLE\s+(?:ONLY\s+)?{ident}\s+(.*)", stmt, re.I | re.S):
            table = norm(m.group(1))
            for action in re.split(r",\s*(?=(?:ADD|DROP|ALTER|RENAME)\b)", m.group(2), flags=re.I):
                col = lambda a: norm(table + "." + re.match(r"[\"`\[]?(\w+)", a).group(1))
                if a := re.match(r"ADD\s+CONSTRAINT\s+", action, re.I): found.append(("add_constraint", table))
                elif re.match(r"ADD\s+(PRIMARY|FOREIGN|UNIQUE|CHECK)\b", action, re.I): found.append(("add_constraint", table))
                elif a := re.match(r"ADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(.*)", action, re.I | re.S): found.append(("add_column", col(a.group(1))))
                elif re.match(r"DROP\s+CONSTRAINT\b", action, re.I): found.append(("drop_constraint", table))
                elif a := re.match(r"DROP\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?(.*)", action, re.I | re.S): found.append(("drop_column", col(a.group(1))))
                elif a := re.match(r"ALTER\s+(?:COLUMN\s+)?(.*)", action, re.I | re.S): found.append(("alter_column", col(a.group(1))))
                elif re.match(r"RENAME\s+(?:COLUMN\s+)?\w", action, re.I): found.append(("rename_column" if not re.match(r"RENAME\s+TO\b", action, re.I) else "rename_table", table))
                else: odd.append("ALTER TABLE " + action.strip()[:60])
        else: odd.append(stmt.split()[0].upper() + " " + " ".join(stmt.split()[1:3])[:60])
    return found, odd

def operations(tool_name, files):
    """{path: (ops, unverifiable)} for the given {path: text} migration files."""
    out = {}
    for path, text in files.items():
        if path.endswith(".json"): out[path] = ([], []); continue  # drizzle snapshots: metadata, no statements
        if path.endswith(".sql"): out[path] = ops_sql(text)
        elif tool_name == "django": out[path] = ops_python(text, DJANGO, "migrations")
        else: out[path] = ops_python(text, ALEMBIC, "op")
    return out

def violations(scope, ops):
    """Operations outside the approved scope. A destructive op is in scope only if listed, or if it reverses an op
    this same change created (a corrective migration undoing its own addition)."""
    allowed = {tuple(x) for x in scope}  # stored as JSON lists
    created = {(n, t) for n, t in ops if n in REVERSES.values() and (n, t) in allowed}
    covered = lambda n, t: (n, t) in allowed or (n, t.split(".")[0] + ".*") in allowed or (t == "*" and any(a == n for a, _ in allowed))
    return [f"{n} {t}" + (" (destructive)" if n in DESTRUCTIVE else "") for n, t in dict.fromkeys(ops)
            if not covered(n, t) and not (n in REVERSES and (REVERSES[n], t) in created)]

def matches(path, patterns):
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)

# ---- schema verification ----
def schema(cfg, tl, t, cwd, env, hide=()):
    """({table: {columns}} lower-cased, bookkeeping tables left out, None) or (None, why)."""
    if t["provider"] == "sqlite":
        path = Path(t["name"]) if Path(t["name"]).is_absolute() else Path(cwd) / t["name"]
        if not path.is_file(): return {}, None   # not created yet: an empty schema
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try: raw = {n: [r[1] for r in con.execute(f'PRAGMA table_info("{n}")')] for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.Error as e: return None, f"sqlite introspection failed ({e})"
        finally: con.close()
    else:
        if "introspect" not in tl: return None, f"no schema introspection configured for {tl['tool']} on {t['provider']}"
        code, out = run(tl["introspect"], cwd, env, timeout=180)
        out = redact(out, hide)
        if tl["tool"] == "prisma" and tl["introspect"] == INTROSPECT["prisma"]:
            if "P4001" in out: return {}, None   # prisma: "the introspected database was empty"
            if code != 0: return None, f"prisma db pull failed (exit {code}): {(diagnose(out) or out[-300:])}"
            raw = prisma_tables(out)
        else:
            js = next((l for l in reversed(out.splitlines()) if l.strip().startswith("{")), None)
            if code != 0 or js is None: return None, f"introspection command failed (exit {code}): {(diagnose(out) or out[-300:])}"
            try: raw = json.loads(js)
            except ValueError: return None, "introspection output is not {table: [columns]} JSON"
    return {k.lower(): {c.lower() for c in v} for k, v in raw.items() if k.lower() not in BOOKKEEPING and not k.lower().startswith("sqlite_")}, None

def prisma_tables(text):
    """{table: [columns]} from a Prisma schema (db pull output): scalar fields, by their @map / @@map names."""
    models = re.findall(r"^model\s+(\w+)\s*\{(.*?)^\}", text, re.M | re.S)
    names, out = {m for m, _ in models}, {}
    for model, body in models:
        cols = []
        for line in (l.strip() for l in body.splitlines()):
            f = re.match(r"(\w+)\s+(\w+)", line)
            if not f or line.startswith(("//", "@@")) or f.group(2) in names: continue   # relation fields are not columns
            m = re.search(r'@map\(\s*(?:name:\s*)?"([^"]+)"', line)
            cols.append(m.group(1) if m else f.group(1))
        m = re.search(r'@@map\(\s*(?:name:\s*)?"([^"]+)"', body)
        out[m.group(1) if m else model] = cols
    return out

def compare(scope, ops, before, after):
    """(checked, missing, unexplained). checked/missing: what the approved scope says the schema must now show;
    unexplained: tables or columns that changed but no approved operation accounts for (the parser missed something)."""
    allowed = {tuple(x) for x in scope}
    def by(n, table, col=None):
        return any(x == n and (y in (table, f"{table}.*", f"{table}.{col}") or y.endswith("." + table)) for x, y in allowed)
    reversed_ = {(REVERSES[n], x) for n, x in ops if n in REVERSES}   # undone within this change: no longer expected
    checked, missing, unchecked = [], [], []
    for n, x in sorted(allowed):
        if (n, x) in reversed_ or x.endswith("*"): continue
        tbl, col = (x.split(".")[-2:] if "." in x else (x, None)) if n.endswith("column") else (x.split(".")[-1], None)
        present = {"create_table": lambda: tbl in after, "drop_table": lambda: tbl not in after,
                   "add_column": lambda: col in after.get(tbl, set()), "drop_column": lambda: col not in after.get(tbl, set())}.get(n)
        if present is None: unchecked.append(f"{n} {x}")
        elif present(): checked.append(f"{n} {x}")
        else: missing.append(f"{n} {x}")
    rename = lambda t: by("rename_table", t) or any(n == "rename_table" for n, _ in allowed)
    unexplained = [f"table {t} created" for t in sorted(set(after) - set(before)) if not (by("create_table", t) or rename(t))]
    unexplained += [f"table {t} dropped" for t in sorted(set(before) - set(after)) if not (by("drop_table", t) or rename(t))]
    for t in sorted(set(before) & set(after)):
        unexplained += [f"column {t}.{c} added" for c in sorted(after[t] - before[t]) if not (by("add_column", t, c) or by("rename_column", t, c))]
        unexplained += [f"column {t}.{c} dropped" for c in sorted(before[t] - after[t]) if not (by("drop_column", t, c) or by("rename_column", t, c))]
    return checked + [f"(not checkable by introspection: {u})" for u in unchecked], missing, unexplained

# ---- the engine-controlled migration ----
def files(worktree, base, patterns):
    """New migration files of this change {path: text}, and migration files that existed at base and changed."""
    from .core import git
    raw = git(worktree, "diff", "--no-renames", "--name-status", "-z", base, "--", binary=True).decode(errors="replace").split("\0")
    pairs = list(zip(raw[0::2], raw[1::2]))
    pairs += [("A", p) for p in git(worktree, "ls-files", "--others", "--exclude-standard", "-z", binary=True).decode(errors="replace").split("\0") if p]
    new, changed = {}, []
    for status, path in pairs:
        if not path or not matches(path, patterns): continue
        if status == "A": new[path] = (Path(worktree) / path).read_text(encoding="utf-8", errors="replace")
        else: changed.append(path)
    return new, sorted(changed)

def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()

def migrate(cfg, worktree, base, auth, applied, environ=None):
    """Apply the approved migration. auth: {"target", "scope"} bound at plan approval; applied: {path: sha} already
    applied by an earlier attempt of this run. Returns (ok, lines, blocker, applied_now)."""
    tl = tool(cfg); cwd = Path(worktree) / tl.get("cwd", "."); hide = secrets(cfg, environ)
    lines = [f"Tool: {tl['tool']} in {tl.get('cwd', '.')}"]
    t, problems = target(cfg, environ)
    if not t: return False, lines + problems, "prerequisites: " + "; ".join(problems), {}
    lines.append(f"Target: {t['provider']} {t['where']} (fingerprint {t['fingerprint']})")
    refused = authorized(cfg, t)
    if refused: return False, lines, "unauthorized database target: " + "; ".join(refused), {}
    if t["fingerprint"] != auth["target"]:
        return False, lines, f"database target changed since the plan was approved (approved {auth['target']}, now {t['fingerprint']})", {}
    new, changed = files(worktree, base, tl["paths"])
    if changed: return False, lines, "revision history: migrations that existed before this change were modified or removed: " + ", ".join(changed), {}
    if not new:
        return False, lines + [f"No migration artifact: no new file matches {', '.join(tl['paths'])}. The approved plan requires one (implementation-bug: generate it)."], None, {}
    edited = [p for p, h in applied.items() if p not in new or digest(new[p]) != h]
    if edited:
        return False, lines + ["Applied migrations are immutable: " + ", ".join(edited) + " changed after being applied to the test database. "
                               "Restore them and add a new revision for the correction (implementation-bug)."], None, {}
    found, odd = [], []
    for path, (o, u) in operations(tl["tool"], new).items():
        lines.append(f"{path}: " + (", ".join(f"{n} {x}" for n, x in o) or "no schema operations") + (f"; unverifiable: {', '.join(u)}" if u else ""))
        found += o; odd += [f"{path}: {x}" for x in u]
    if odd: return False, lines, "unverifiable migration operations (the engine cannot check them against the approved scope): " + "; ".join(odd), {}
    outside = violations(auth["scope"], found)
    if outside: return False, lines, "migration scope violation, not in the approved plan: " + ", ".join(outside), {}
    env = environment(cfg, environ)
    def step(name):
        code, out = run(tl[name], cwd, env)
        out = redact(out, hide)
        lines.append(f"$ {' '.join(tl[name])}\nexit={code}\n{out[-4000:]}")
        return code, out
    heads = []
    if "heads" in tl:
        code, out = step("heads")
        heads = re.findall(r"^([0-9a-f]{4,})\b.*\(head\)", out, re.M)
        if code != 0: return False, lines + ["Problem: could not read the revision history: " + (diagnose(out) or "see output")], None, {}
        if len(heads) > 1: return False, lines + [f"Problem: the revision history has {len(heads)} heads ({', '.join(heads)}); the new revision must follow the current head (implementation-bug)"], None, {}
    if "status" in tl: step("status")
    before, why = schema(cfg, tl, t, cwd, env, hide)
    if before is None: return False, lines + ["Problem: cannot read the schema before migrating: " + why], None, {}
    code, out = step("upgrade")
    if code != 0:
        return False, lines + ["Problem: migration failed: " + (diagnose(out) or "see output") + ". Transactional DDL (PostgreSQL, SQLite) leaves the database at the last revision that applied;"
                               " the next attempt resumes from there. Nothing was rolled back by hand."], None, {}
    verified, done = [], {p: digest(x) for p, x in new.items()}   # applied from here on: immutable even if a check below fails
    if "status" in tl:
        code, out = step("status")
        if code != 0: return False, lines + ["Problem: status after the migration failed"], None, done
        missing = [h for h in heads if h not in out]
        if missing: return False, lines + ["Problem: database is not at the head revision after upgrade: " + ", ".join(missing)], None, done
        verified.append("status at head" if heads else "status ok")
    if "verify" in tl:
        code, out = step("verify")
        if code != 0: return False, lines + ["Problem: schema verification command failed"], None, done
        verified.append("verify command passed")
    after, why = schema(cfg, tl, t, cwd, env, hide)
    if after is None: return False, lines + ["Problem: cannot read the schema after migrating: " + why], None, done
    checked, missing, unexplained = compare(auth["scope"], found, before, after)
    lines.append("Schema (introspected from the database): " + "; ".join(checked or ["no checkable operations"]))
    if unexplained:
        return False, lines + ["Applied: " + ", ".join(sorted(new))], "schema changed outside the approved scope (seen in the database, not in the plan): " + ", ".join(unexplained), done
    if missing:
        return False, lines + ["Problem: the database does not show the approved change: " + ", ".join(missing) + " (implementation-bug: add a new revision that makes it)"], None, done
    verified.append("schema matches the approved scope")
    lines.append("Verified: " + ", ".join(verified))
    lines.append("Applied: " + ", ".join(sorted(new)))
    return True, lines, None, done

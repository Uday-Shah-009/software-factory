"""Software Factory installer: cross-platform, idempotent, stdlib only. Run with any Python 3.10+:

    python setup.py              install or repair (safe to repeat)
    python setup.py --update     after you pulled a new version: backup, verified migration, rebuild
    python setup.py --check      report prerequisites and versions; change nothing

Creates .venv and installs requirements.txt into it, creates or upgrades the factory database (backed up and verified
first), installs the runtime adapter (claude-code: guard hook in .claude/settings.local.json), installs and builds the
dashboard, then runs diagnostics. It never writes the repository registry, factory.local.yaml, policies, workflows,
tasks, memory or runs, never fetches code, and never installs optional integrations.

This is not a setuptools script: the factory is a local tool you run from its checkout, not a pip package."""
import argparse, json, os, re, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MIN_PY, MIN_NODE = (3, 10), 18

def run(argv, **kw):
    print("+", " ".join(str(a) for a in argv), flush=True)
    return subprocess.run([str(a) for a in argv], **kw).returncode

def out(argv):
    try: return subprocess.run([str(a) for a in argv], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired): return ""

def prerequisites(dashboard):
    """[(name, ok, detail, how to fix)]; git and Python are required, Node.js only for the dashboard."""
    items = [("python", sys.version_info >= MIN_PY, sys.version.split()[0], f"Install Python {MIN_PY[0]}.{MIN_PY[1]}+ from python.org (or your package manager) and rerun with it")]
    git = shutil.which("git")
    items.append(("git", bool(git), out([git, "--version"]) if git else "not found", "Install Git (git-scm.com) and make sure `git` is on PATH"))
    if dashboard:
        node, npm = shutil.which("node"), shutil.which("npm")
        v = out([node, "--version"]) if node else ""
        major = int(m.group(1)) if (m := re.match(r"v(\d+)", v)) else 0
        items.append(("node", major >= MIN_NODE, v or "not found", f"Install Node.js {MIN_NODE}+ (nodejs.org), or rerun with --no-dashboard"))
        items.append(("npm", bool(npm), out([npm, "--version"]) if npm else "not found", "npm ships with Node.js; reinstall Node.js"))
    return items

def diagnostics(py, first):
    """Run doctor and print a summary. Before onboarding, the missing registry is expected and not a failure."""
    print("+", py, "-m factory doctor", flush=True)
    r = subprocess.run([str(py), "-m", "factory", "doctor"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    try: checks = json.loads(r.stdout)["checks"]
    except (ValueError, KeyError):
        print(r.stdout + r.stderr); return r.returncode or 1
    expected = lambda c: first and c["area"] == "registry"
    print(f"  {sum(c['status'] == 'ok' for c in checks)} checks ok")
    for c in checks:
        if c["status"] in ("warn", "fail"):
            print(f"  [{'expected' if expected(c) else c['status']}] {c['area']} {c['name']}: {c['detail']}" + (f"\n      fix: {c['fix']}" if c["fix"] else ""))
    print("  Full report: .venv python -m factory doctor")
    return 1 if any(c["status"] == "fail" and not expected(c) for c in checks) else 0

def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 2)[2])
    p.add_argument("--update", action="store_true", help="reinstall dependencies and rebuild the dashboard after pulling a new version")
    p.add_argument("--check", action="store_true", help="only report prerequisites and the installed version")
    p.add_argument("--no-dashboard", action="store_true", help="skip Node.js and the dashboard")
    p.add_argument("--runtime", default="claude-code", help="runtime adapter to install (default claude-code); 'none' skips it")
    p.add_argument("--hooks", action="store_true", help=argparse.SUPPRESS)       # compatibility with scripts/setup.py
    p.add_argument("--dashboard", action="store_true", help=argparse.SUPPRESS)   # (both are now the default)
    a = p.parse_args()
    dash = not a.no_dashboard
    print(f"Software Factory {(ROOT / 'VERSION').read_text(encoding='utf-8').strip()} at {ROOT}\n\nPrerequisites:")
    missing = []
    for name, ok, detail, fix in prerequisites(dash):
        print(f"  [{'ok' if ok else 'missing'}] {name}: {detail}")
        if not ok: missing.append(f"  - {name}: {fix}")
    if missing:
        sys.exit("\nInstall the missing prerequisites, then rerun `python setup.py` (it is safe to repeat):\n" + "\n".join(missing))
    venv = ROOT / ".venv"
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if a.check:
        if py.is_file(): run([py, "-m", "factory", "version"], cwd=ROOT)
        else: print("\nNot installed yet (.venv missing): run `python setup.py`.")
        return
    print("\n1. Python environment")
    if not py.is_file():
        if run([sys.executable, "-m", "venv", venv]): sys.exit("Creating .venv failed (on Debian/Ubuntu: apt install python3-venv); fix and rerun")
    else: print("= .venv exists")
    if run([py, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", ROOT / "requirements.txt"]):
        sys.exit("Installing requirements failed (network, proxy or package index?); fix and rerun, setup is safe to repeat")
    print("\n2. Factory database (compatibility check, backup, verified migration)")
    if run([py, "-m", "factory", "version"], cwd=ROOT): sys.exit("Incompatible installation: see the problems above. Nothing was changed.")
    if run([py, "-m", "factory", "upgrade", *(["--backup"] if a.update else [])], cwd=ROOT): sys.exit("Database upgrade refused or failed; the message above says how to recover. Nothing else was changed.")
    print("\n3. Runtime adapter")
    if a.runtime != "none":
        module = "factory.adapters." + a.runtime.replace("-", "_")
        code = f"import sys,importlib;m=importlib.import_module({module!r});print('= '+m.install({str(ROOT)!r},{str(py)!r}))"
        if run([py, "-c", code], cwd=ROOT): sys.exit(f"Installing the {a.runtime} adapter failed; see above")
    else: print("= skipped (--runtime none)")
    print("\n4. Dashboard")
    if dash:
        npm = shutil.which("npm"); web = ROOT / "dashboard"
        if a.update or not (web / "node_modules").is_dir():
            if run([npm, "ci", "--no-audit", "--no-fund"], cwd=web): sys.exit("npm ci failed in dashboard/ (network or registry?); fix and rerun")
        else: print("= dashboard/node_modules exists (use --update to reinstall)")
        if a.update or not (web / "dist" / "index.html").is_file():
            if run([npm, "run", "build"], cwd=web): sys.exit("Building the dashboard failed; see above")
        else: print("= dashboard/dist exists (use --update to rebuild)")
    else: print("= skipped (--no-dashboard)")
    print("\n5. Diagnostics")
    first = not (ROOT / "repositories.local.yaml").is_file()
    code = diagnostics(py, first)
    print("\nSetup complete." if code == 0 else "\nSetup finished, but diagnostics report failures above (each has a fix).")
    print("Next: open this folder in Claude Code and run " + ("/factory setup to configure your project." if first else "/factory status, or /factory dashboard."))
    sys.exit(code)

if __name__ == "__main__":
    main()

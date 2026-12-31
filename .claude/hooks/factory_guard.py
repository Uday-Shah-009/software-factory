"""Claude Code PreToolUse hook: blocks sensitive shell operations and direct writes to factory state.
Exit 2 blocks the tool call and shows stderr to the model. Install: python setup.py (writes .claude/settings.local.json)."""
import json, os, sqlite3, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

def main(event):
    from factory.adapters.claude_code import guard, assigned_worktrees
    from factory.governance import load_governance
    from factory.core import Factory
    governance = load_governance(ROOT) or {}
    state = [None]
    def factory():
        if state[0] is None: state[0] = Factory(ROOT)
        return state[0]
    def log(entry):
        if entry.get("kind") == "write":   # file-write attribution goes to the state that owns the worktree
            state_dir = Path(entry.pop("state"))
            if not (state_dir / "factory.db").is_file(): return   # not a factory state: nothing to attribute
            path = state_dir / "audit" / "writes.jsonl"
        else:
            path = factory().state / "audit" / "commands.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f: f.write(json.dumps(entry) + "\n")
    def running():  # read-only peek, no migration: is any factory stage running?
        db = Path(os.environ.get("FACTORY_STATE") or ROOT / ".factory") / "factory.db"
        if not db.is_file(): return False
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try: return con.execute("SELECT 1 FROM stages WHERE status='running' LIMIT 1").fetchone() is not None
        finally: con.close()
    try:
        db = Path(os.environ.get("FACTORY_STATE") or ROOT / ".factory") / "factory.db"
        allow, reason = guard(event, governance, lambda c, cmd: factory().use_grant(c, cmd), log, running, lambda agent: assigned_worktrees(db, agent))
    finally:
        if state[0] is not None: state[0].close()
    if allow: return 0
    print(reason, file=sys.stderr)
    return 2

if __name__ == "__main__":
    try: event = json.load(sys.stdin)
    except ValueError: sys.exit(0)
    try: sys.exit(main(event))
    except Exception as e:
        # Fail closed for shell commands that may be factory-managed (a factory role, a factory worktree, or a stage
        # running); normal development is not blocked by a broken factory install. File edits stay possible to fix it.
        import re
        args = event.get("tool_input") or {}
        text = " ".join(str(x) for x in (args.get("command"), event.get("cwd")) if x)
        roles = {f.stem for f in (ROOT / ".claude" / "agents").glob("*.md")}
        def stage_running():
            try:
                db = Path(os.environ.get("FACTORY_STATE") or ROOT / ".factory") / "factory.db"
                con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
                try: return con.execute("SELECT 1 FROM stages WHERE status='running' LIMIT 1").fetchone() is not None
                finally: con.close()
            except Exception: return False
        managed = (event.get("agent_type") in roles or re.search(r"worktrees[\\/][0-9a-f]{12}", text, re.I) or stage_running())
        if event.get("tool_name") in ("Bash", "PowerShell") and managed:
            print(f"Factory guard error ({type(e).__name__}: {e}); blocking this factory-managed shell command. Fix the factory install, then retry.", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)

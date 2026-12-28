"""`factory dashboard` (V2 Phase 7): reuse the running dashboard of this install and state, or start one detached,
choosing a free loopback port when the requested one is taken by something else. Never starts a second instance."""
import hashlib, json, os, socket, subprocess, sys, time, urllib.request, webbrowser
from pathlib import Path

def state_id(state):
    return hashlib.sha256(str(Path(state).resolve()).lower().encode()).hexdigest()[:16]

def probe(port, timeout=1.0):
    """The factory instance answering on 127.0.0.1:port, or None (nothing there, or something else)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/instance", timeout=timeout) as r:
            data = json.loads(r.read().decode())
        return data if data.get("app") == "software-factory" else None
    except (OSError, ValueError):
        return None

def busy(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0

def alive(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True).stdout
        return f'"{pid}"' in out
    try: os.kill(pid, 0); return True
    except OSError: return False

def dashboard(root, state, port=8000, open_browser=True, wait=20.0):
    root, state = Path(root).resolve(), Path(state).resolve()
    if not (root / "dashboard" / "dist" / "index.html").is_file():
        raise ValueError("The dashboard is not built: run `python setup.py` (or `npm ci` and `npm run build` in dashboard/)")
    me, record = state_id(state), state / "dashboard.json"
    rec = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else None
    found = None
    for p in dict.fromkeys([*( [rec["port"]] if rec else []), port]):
        i = probe(p)
        if i and i.get("state") == me: found = p; break
    notes = []
    if found:
        url = f"http://127.0.0.1:{found}/"; action = "reused"
    else:
        if rec and alive(rec["pid"]) and busy(rec["port"]):
            raise ValueError(f"A previous dashboard (pid {rec['pid']}, port {rec['port']}) is running but not answering; stop it, then retry")
        chosen = next((p for p in range(port, port + 20) if not busy(p)), None)
        if chosen is None: raise ValueError(f"Ports {port}-{port + 19} are all in use; pass --port")
        if chosen != port: notes.append(f"port {port} is in use by another program; using {chosen}")
        state.mkdir(parents=True, exist_ok=True)
        log = open(state / "dashboard.log", "ab")
        flags = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}  # detached
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "factory.api:app", "--host", "127.0.0.1", "--port", str(chosen)], cwd=root,
                                env={**os.environ, "FACTORY_STATE": str(state)}, stdout=log, stderr=log, stdin=subprocess.DEVNULL, **flags)
        log.close()  # the server keeps its own handle
        deadline = time.time() + wait
        while time.time() < deadline and not (probe(chosen) or {}).get("state") == me:
            if proc.poll() is not None: raise ValueError(f"The dashboard server exited (code {proc.returncode}); see {state / 'dashboard.log'}")
            time.sleep(0.3)
        if (probe(chosen) or {}).get("state") != me:
            raise ValueError(f"The dashboard did not answer within {wait:.0f}s; see {state / 'dashboard.log'} (pid {proc.pid})")
        record.write_text(json.dumps({"pid": proc.pid, "port": chosen, "root": str(root)}), encoding="utf-8")
        url = f"http://127.0.0.1:{chosen}/"; action = "started"
    if open_browser: webbrowser.open(url)
    return {"url": url, "action": action, "notes": notes, "opened": bool(open_browser),
            "inbox": "Requests submitted in the dashboard are queued; the claude-code runtime does not consume them in the background. Run /factory inbox in Claude Code to process them."}

def stop(state):
    """Stop the dashboard this state started (recorded pid only)."""
    record = Path(state) / "dashboard.json"
    if not record.is_file(): return {"stopped": False, "detail": "no dashboard recorded"}
    rec = json.loads(record.read_text(encoding="utf-8"))
    if alive(rec["pid"]) and (probe(rec["port"]) or {}).get("state") == state_id(state):
        if os.name == "nt": subprocess.run(["taskkill", "/PID", str(rec["pid"]), "/T", "/F"], capture_output=True)
        else: os.kill(rec["pid"], 15)
        for _ in range(50):  # SIGTERM returns at once: report stopped only once the port no longer answers
            if probe(rec["port"], 0.2) is None: break
            time.sleep(0.1)
    record.unlink()
    return {"stopped": True, "pid": rec["pid"], "port": rec["port"]}

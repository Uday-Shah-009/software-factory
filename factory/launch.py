"""`factory dashboard` (V2 Phase 7): reuse the running dashboard of this install and state, or start one detached,
choosing a free loopback port when the requested one is taken by something else. Never starts a second instance."""
import hashlib, json, os, signal, socket, subprocess, sys, time, urllib.request, webbrowser
from pathlib import Path

def state_id(state):
    # canonical path; normcase folds case only where the filesystem does (Windows)
    return hashlib.sha256(os.path.normcase(str(Path(state).resolve())).encode()).hexdigest()[:16]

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
    if os.name == "nt":   # ask the kernel directly: parsing tasklist output read a failed query as "not running"
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() != 87   # ERROR_INVALID_PARAMETER: no such process; access denied etc.: it exists
        try:
            code = ctypes.c_ulong()
            if not k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code)): return True   # unknown: never assume it is gone
            return code.value == 259   # STILL_ACTIVE
        finally: k.CloseHandle(ctypes.c_void_p(h))
    try:   # a terminated child of this process stays a zombie (and "alive") until reaped
        if os.waitpid(pid, os.WNOHANG)[0] == pid: return False
    except ChildProcessError: pass   # not our child: its parent reaps it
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
        info = probe(chosen) or {}
        if info.get("state") != me:
            raise ValueError(f"The dashboard did not answer within {wait:.0f}s; see {state / 'dashboard.log'} (pid {proc.pid})")
        # pid: the process started (a venv launcher on Windows); server_pid: the process actually serving, as it reports itself
        record.write_text(json.dumps({"pid": proc.pid, "server_pid": info.get("pid"), "port": chosen, "root": str(root)}), encoding="utf-8")
        url = f"http://127.0.0.1:{chosen}/"; action = "started"
    if open_browser: webbrowser.open(url)
    return {"url": url, "action": action, "notes": notes, "opened": bool(open_browser),
            "inbox": "Requests submitted in the dashboard are queued; the claude-code runtime does not consume them in the background. Run /factory inbox in Claude Code to process them."}

def stop(state, timeout=10.0):
    """Stop the dashboard this state started: only the recorded process (tree), and only after the server on the recorded
    port confirms it serves this state from the recorded server pid. Anything else on the port is never touched."""
    record = Path(state) / "dashboard.json"
    if not record.is_file(): return {"stopped": False, "detail": "no dashboard recorded"}
    rec = json.loads(record.read_text(encoding="utf-8")); pid, port = rec["pid"], rec["port"]
    server = rec.get("server_pid")   # older records lack it: then only the state is verified
    info = probe(port)
    if not alive(pid):
        record.unlink()
        return {"stopped": False, "stale": True, "pid": pid, "port": port, "detail": f"recorded dashboard process {pid} is not running; removed the stale record"}
    deadline = time.monotonic() + timeout
    while info is None and busy(port) and time.monotonic() < deadline:   # a loaded server can miss one probe: ask again, never assume
        time.sleep(0.2); info = probe(port)
    if not info or info.get("state") != state_id(state) or (server is not None and info.get("pid") != server):
        if info or not busy(port):   # the port is free or serves something else: the pid was reused, the record is stale
            record.unlink()
            return {"stopped": False, "stale": True, "pid": pid, "port": port,
                    "detail": f"port {port} is not served by dashboard process {pid} of this state; removed the stale record and stopped nothing"}
        return {"stopped": False, "error": True, "pid": pid, "port": port,   # our pid is alive and something holds the port but does not answer
                "detail": f"process {pid} is running but port {port} does not answer as this dashboard; not stopping an unverified process. Stop it yourself if it is the dashboard."}
    if os.name == "nt": subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        for p in dict.fromkeys(x for x in (pid, server) if x):
            try: os.kill(p, signal.SIGTERM)
            except ProcessLookupError: pass
    deadline = time.monotonic() + timeout
    while alive(pid) or (server and server != pid and alive(server)) or probe(port, 0.2):   # termination is asynchronous
        if time.monotonic() > deadline:
            return {"stopped": False, "error": True, "pid": pid, "port": port, "detail": f"dashboard process {pid} did not exit within {timeout:.0f}s; the record is kept"}
        time.sleep(0.1)
    record.unlink()
    return {"stopped": True, "pid": pid, "port": port}

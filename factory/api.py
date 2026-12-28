"""Dashboard API (V2 Phase 6): read models from factory.views/analytics and a small set of operator actions that call
the engine's own transitions. It never launches agents, edits policies or performs remote writes.

Security: loopback clients only; the Host header must be a loopback name (DNS rebinding); no CORS (same origin only);
state-changing requests need the per-server session token, an allowed Origin and a JSON body. Every action is audited.
Run: python -m uvicorn factory.api:app --host 127.0.0.1 --port 8000   (serves dashboard/dist at / when built)"""
import hmac, json, os, re, secrets
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from .core import Factory, ROOT
from . import views, analytics as an
from .adapters import runtimes

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
LOOPBACK_CLIENTS = {"127.0.0.1", "::1", "localhost"}
DIST = ROOT / "dashboard" / "dist"

def create_app(root=ROOT, state=None, dist=DIST, token=None, origins=None, forge_runner=None, clients=LOOPBACK_CLIENTS):
    app = FastAPI(title="Factory control centre API", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token or secrets.token_urlsafe(32)
    # Origins allowed to change state: the API's own loopback origins (any port) plus the Vite dev server by default.
    extra = set(origins or {"http://127.0.0.1:5173", "http://localhost:5173"})

    def factory():
        return Factory(root, state)

    state_dir = Path(state or os.environ.get("FACTORY_STATE") or Path(root) / ".factory")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        def refuse(reason, code=403):
            # Blocked state-changing attempts are audited too (no headers or body are stored: they may carry the token).
            if request.method not in ("GET", "HEAD"):
                entry = {"at": datetime.now(timezone.utc).isoformat(), "source": "dashboard", "action": "rejected-request",
                         "method": request.method, "path": request.url.path[:200], "client": client, "reason": reason, "outcome": "refused"}
                (state_dir / "audit").mkdir(parents=True, exist_ok=True)
                with (state_dir / "audit" / "operator.jsonl").open("a", encoding="utf-8") as fh: fh.write(json.dumps(entry) + "\n")
            return JSONResponse({"error": reason}, code)
        client = request.client.host if request.client else ""
        if client not in clients:
            return refuse("loopback clients only")
        host = (request.headers.get("host") or "").rsplit(":", 1)[0] if not (request.headers.get("host") or "").startswith("[") else "[::1]"
        if host not in LOOPBACK_HOSTS:
            return refuse("unexpected Host header")
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin") or ""
            own = {f"http://{h}:{request.url.port}" for h in ("127.0.0.1", "localhost")}
            if origin not in own | extra:
                return refuse("cross-origin request refused")
            if not hmac.compare_digest(request.headers.get("x-factory-token", ""), app.state.token):
                return refuse("missing or wrong session token")
            if (request.headers.get("content-type") or "").split(";")[0].strip() != "application/json":
                return refuse("JSON body required", 415)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def run(fn):
        f = factory()
        try: return fn(f)
        except ValueError as e: raise HTTPException(404 if re.match(r"Unknown (run|stage|request|knowledge file|repository)", str(e)) else 409, str(e))
        finally: f.close()

    def act(f, run_id, action, fn, **detail):
        """Run one operator action through the engine and audit it, also when the engine refuses it."""
        try:
            result = fn()
        except ValueError as e:
            audit(f, run_id, action, {**detail, "outcome": "refused", "reason": str(e)[:300]}); raise
        audit(f, run_id, action, {**detail, "outcome": "done"})
        return result

    def audit(f, run_id, action, detail):
        entry = {"at": datetime.now(timezone.utc).isoformat(), "source": "dashboard", "action": action, "run": run_id, **detail}
        path = f.state / "audit" / "operator.jsonl"; path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh: fh.write(json.dumps(entry) + "\n")
        if run_id: f.operator_action(run_id, action, detail, "dashboard")

    async def body(request):
        try: data = await request.json()
        except ValueError: raise HTTPException(400, "invalid JSON")
        if not isinstance(data, dict): raise HTTPException(400, "JSON object required")
        return data

    def note(data, required=True, default=""):
        n = str(data.get("note") or default).strip()
        if required and not n: raise HTTPException(400, "A note is required")
        return n[:500]

    # ---- session and reads ----
    @app.get("/api/session")
    def session():
        # Readable only from the same origin (no CORS) and only via a loopback Host: other sites cannot read it.
        return {"token": app.state.token, "can_launch_agents": False}

    @app.get("/api/instance")
    def instance():
        # Lets `factory dashboard` recognise its own server (same install and state) before reusing a port.
        from . import __version__
        from .launch import state_id
        return {"app": "software-factory", "version": __version__, "state": state_id(state_dir), "pid": os.getpid()}  # pid: stop verifies it

    @app.get("/api/overview")
    def overview(): return run(views.overview)
    @app.get("/api/health")
    def health(refresh: bool = False): return run(lambda f: views.health(f, refresh))
    @app.get("/api/tasks")
    def tasks(): return run(views.tasks)
    @app.get("/api/runs")   # Phase 1-5 dashboard compatibility
    def runs(): return run(views.tasks)
    @app.get("/api/tasks/{run_id}")
    def task(run_id: str): return run(lambda f: views.task(f, run_id))
    @app.get("/api/tasks/{run_id}/graph")
    def graph(run_id: str): return run(lambda f: views.graph(f, run_id))
    @app.get("/api/tasks/{run_id}/stages/{key}")
    def stage(run_id: str, key: str): return run(lambda f: views.stage(f, run_id, key))
    @app.get("/api/tasks/{run_id}/quality")
    def quality(run_id: str): return run(lambda f: views.quality(f, run_id))
    @app.get("/api/tasks/{run_id}/github")
    def github(run_id: str): return run(lambda f: views.github(f, run_id))
    @app.get("/api/agents")
    def agents(): return run(views.agents)
    @app.get("/api/runtimes")
    def rts(): return run(lambda f: views.safe(f, runtimes(f)))
    @app.get("/api/knowledge")
    def knowledge(): return run(views.knowledge)
    @app.get("/api/knowledge/files/{name}")
    def kfile(name: str): return run(lambda f: views.knowledge_file(f, name))
    @app.get("/api/knowledge/graph/{repo}")
    def kgraph(repo: str): return run(lambda f: views.dependency_graph(f, repo))
    @app.get("/api/analytics")
    def analytics(since: str = None, until: str = None, repo: str = None, task_type: str = None, runtime: str = None):
        return run(lambda f: an.analytics(f, since=since, until=until, repo=repo, task_type=task_type, runtime=runtime))
    @app.get("/api/settings")
    def settings(): return run(views.settings)
    @app.get("/api/requests")
    def requests(): return run(lambda f: views.safe(f, f.requests()))
    @app.get("/api/guard-log")
    def guard_log(): return run(lambda f: views.safe(f, f.hook_log()))

    # ---- operator actions (each one is an engine transition, re-checked atomically by the engine) ----
    @app.post("/api/requests")
    async def submit(request: Request):
        data = await body(request)
        return run(lambda f: act(f, None, "submit-request", lambda: f.submit_request(data.get("text", ""), data.get("intent") or "auto"), intent=data.get("intent") or "auto"))

    @app.post("/api/tasks/{run_id}/pause")
    async def pause(run_id: str, request: Request):
        data = await body(request); n = note(data, False, "Paused from the dashboard")
        return run(lambda f: views.task(f, act(f, run_id, "pause", lambda: f.pause(run_id, n), note=n)["id"]))

    @app.post("/api/tasks/{run_id}/resume")
    async def resume(run_id: str, request: Request):
        await body(request)
        return run(lambda f: views.task(f, act(f, run_id, "resume", lambda: f.resume(run_id))["id"]))

    @app.post("/api/tasks/{run_id}/cancel")
    async def cancel(run_id: str, request: Request):
        data = await body(request); n = note(data)
        return run(lambda f: views.task(f, act(f, run_id, "cancel", lambda: f.cancel(run_id, n), note=n)["id"]))

    @app.post("/api/tasks/{run_id}/stages/{key}/retry")
    async def retry(run_id: str, key: str, request: Request):
        await body(request)
        def go(f):
            s = f._stage(run_id, key)
            if s["type"] == "approval": raise ValueError("A rejected checkpoint is reworked with reopen, not retried")
            f.retry(run_id, key); return views.task(f, run_id)
        return run(lambda f: act(f, run_id, "retry", lambda: go(f), stage=key))

    @app.post("/api/tasks/{run_id}/checkpoint/present")
    async def present(run_id: str, request: Request):
        await body(request)
        def go(f):
            c = f.checkpoint(run_id)
            return {"stage": c["stage"], "presented_at": views.checkpoint_state(f, run_id)["presented_at"], "completed": c["completed"], "repairs": c["repairs"]}
        return run(lambda f: act(f, run_id, "present-checkpoint", lambda: go(f)))

    @app.post("/api/tasks/{run_id}/checkpoint/decide")
    async def decide(run_id: str, request: Request):
        data = await body(request); verdict = data.get("verdict"); n = note(data)
        def go(f):
            shown = f._setting("checkpoint:" + run_id)
            shown = json.loads(shown) if shown else None
            if not shown or shown["at"] != data.get("presented_at") or shown["stage"] != data.get("stage"):
                raise ValueError("This decision is not for the checkpoint presentation you reviewed; present it again")
            # The token stays server-side: binding is to the presentation the operator saw, checked by the engine.
            f.decide(run_id, verdict, "[dashboard] " + n, token=shown["token"])
            return views.task(f, run_id)
        return run(lambda f: act(f, run_id, "decide-checkpoint", lambda: go(f), verdict=verdict, stage=data.get("stage"), note=n))

    @app.post("/api/memory/{mem_id}/show")
    async def mshow(mem_id: str, request: Request):
        await body(request)
        from .memory import Memory
        return run(lambda f: views.safe(f, act(f, None, "show-memory", lambda: Memory(f.root, f.state).show(mem_id), memory=mem_id)))

    @app.post("/api/memory/{mem_id}/{verdict}")
    async def mdecide(mem_id: str, verdict: str, request: Request):
        if verdict not in ("approve", "reject"): raise HTTPException(404, "Unknown action")
        data = await body(request); n = note(data)
        from .memory import Memory
        return run(lambda f: views.safe(f, act(f, None, verdict + "-memory", lambda: getattr(Memory(f.root, f.state), verdict)(mem_id, "[dashboard] " + n), memory=mem_id, note=n)))

    @app.post("/api/tasks/{run_id}/pull-requests/refresh")
    async def refresh(run_id: str, request: Request):
        await body(request)
        from .publish import Publisher
        return run(lambda f: views.safe(f, act(f, run_id, "refresh-pull-requests", lambda: Publisher(f, forge_runner).pr_status(run_id))))

    # ---- built dashboard (same origin as the API) ----
    @app.get("/{path:path}", include_in_schema=False)
    def static(path: str):
        base = Path(dist).resolve()
        target = (base / path).resolve() if path else base / "index.html"
        if path.startswith("api/"): raise HTTPException(404, "Unknown endpoint")
        if not str(target).startswith(str(base)) or not target.is_file(): target = base / "index.html"
        if not target.is_file(): return JSONResponse({"error": "dashboard not built: cd dashboard && npm run build"}, 404)
        return FileResponse(target)
    return app

app = create_app(state=os.environ.get("FACTORY_STATE") or None)

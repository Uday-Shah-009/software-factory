import argparse, json, sys
from pathlib import Path
from .core import Factory, NeedsSelection, NeedsStage, ROOT, DEFAULT_APPROVAL_NOTE, load_yaml, validate_workflow, route
from . import doctor, graph
from .context import build as build_context, DEFAULT_BUDGET
from .memory import Memory

def summary(st):
    # Operator view: feature title first; the raw id is kept for diagnostics only.
    return {"title":st["title"],"status":st["status"],"pending_action":st["pending_action"],"selected":st["selected"],
            "stages":[{"stage":s["id"],"status":s["status"],"attempt":s["attempt"]} for s in st["stages"]],
            "repairs":[{"stage":r["stage"],"round":r["round"],"target":r["target"],"decision":r["decision"],"outcome":r["outcome"]} for r in st["repairs"]],
            "route":(st.get("routing") or {}).get("route"),"runtime":st.get("runtime"),"risk_labels":(st.get("routing") or {}).get("labels"),
            "diagnostics":{"run_id":st["id"],"workflow":st["workflow"]}}

def csv(text):
    return [x.strip() for x in (text or "").split(",") if x.strip()]

def choices(f,runs):
    order=[r["id"] for r in f.runs()]
    return [{"n":order.index(r["id"])+1,"title":r["title"],"status":r["status"],"pending_action":r["pending_action"],"selected":r["selected"]} for r in runs]


def main():
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")  # titles carry non-ASCII (e.g. em dash); the Windows console default would mangle them
    p=argparse.ArgumentParser(description="Local factory control plane")
    sub=p.add_subparsers(dest="action",required=True)
    v=sub.add_parser("validate"); v.add_argument("workflow")
    v=sub.add_parser("start"); v.add_argument("workflow"); v.add_argument("spec"); v.add_argument("--config")
    sub.add_parser("list")
    v=sub.add_parser("doctor",help="installation diagnostics; exit 1 if anything fails"); v.add_argument("--config")
    v=sub.add_parser("context",help="write the stage's size-bounded context package; prints its manifest"); v.add_argument("run"); v.add_argument("stage"); v.add_argument("--budget",type=int,default=DEFAULT_BUDGET,help="characters")
    v=sub.add_parser("graph",help="dependency graph of a registered repository at a revision"); v.add_argument("repo"); v.add_argument("--ref",help="default: the registry base"); v.add_argument("--files",default="",help="comma-separated paths: show their imports and importers"); v.add_argument("--config")
    mem=sub.add_parser("memory",help="project memory: proposals need an operator approval of the presented text").add_subparsers(dest="mem",required=True)
    mem.add_parser("list")
    v=mem.add_parser("propose"); v.add_argument("--title",required=True); v.add_argument("--body-file",required=True); v.add_argument("--scope",default="all",help="comma-separated repositories, or all"); v.add_argument("--source",required=True,help="e.g. <run>/<stage> or operator")
    v=mem.add_parser("show"); v.add_argument("id")
    for name in ("approve","reject"):
        v=mem.add_parser(name); v.add_argument("id"); v.add_argument("--note",required=True)
    v=sub.add_parser("preflight",help="what a new run of WORKFLOW needs; exit 1 if anything fails"); v.add_argument("workflow"); v.add_argument("--config")
    for name in ("status","next"):
        v=sub.add_parser(name); v.add_argument("run")
    v=sub.add_parser("schedule",help="which ready stages can be claimed now (concurrency limit, resource locks) and why others wait"); v.add_argument("run")
    v=sub.add_parser("recover",help="after an interruption: fail command stages whose process is gone, list agent stages for the operator"); v.add_argument("run")
    pub=sub.add_parser("publish",help="local commit preparation, human-approved commit, authorized push and pull request, CI status").add_subparsers(dest="pub",required=True)
    for name in ("prepare","commit","push","pr"):
        v=pub.add_parser(name); v.add_argument("repo"); v.add_argument("--run",dest="ref",help="feature number, title or run id; default: selected")
        if name=="commit": v.add_argument("--token",required=True,help="the token shown by prepare")
        if name=="pr": v.add_argument("--base",help="target branch; default: the registry base"); v.add_argument("--ready",action="store_true",help="open as ready for review instead of draft")
    v=pub.add_parser("status"); v.add_argument("--run",dest="ref")
    for name in ("claim","check","retry"):
        v=sub.add_parser(name); v.add_argument("run"); v.add_argument("stage")
        if name=="claim": v.add_argument("--runtime",help="the adapter's runtime name; refused if the run was created for another")
    v=sub.add_parser("budget",help="budgets of a run and their consumption"); v.add_argument("run")
    v=sub.add_parser("usage",help="record usage the runtime itself reported (never estimates)"); v.add_argument("run"); v.add_argument("stage")
    v.add_argument("--tokens",type=float); v.add_argument("--cost-usd",type=float); v.add_argument("--source",required=True,help="where the runtime reported it")
    v=sub.add_parser("audit",help="sanitized machine-readable audit export of a run"); v.add_argument("run"); v.add_argument("--out",help="default: <state>/audit/<run>.json")
    v=sub.add_parser("report"); v.add_argument("run"); v.add_argument("stage"); v.add_argument("result",choices=["pass","fail"]); v.add_argument("evidence"); v.add_argument("--attempt",type=int,help="the attempt returned by claim; required when stages run in parallel")
    v=sub.add_parser("repair",help="internal: decide a bounded automatic repair from a JSON classification"); v.add_argument("run"); v.add_argument("stage"); v.add_argument("classification")
    for name in ("approve","reopen","abandon"):
        v=sub.add_parser(name); v.add_argument("run"); v.add_argument("stage"); v.add_argument("--note",required=True)
    op=sub.add_parser("op",help="operator commands without run ids (used by /factory)").add_subparsers(dest="op",required=True)
    v=op.add_parser("authorize",help="OPERATOR ONLY, in your own terminal: allow one sensitive operation (e.g. migration, remote-write)")
    v.add_argument("category"); v.add_argument("--note",required=True); v.add_argument("--minutes",type=int,default=30)
    v.add_argument("--operation",help="remote-write only: push or pr-create, for --repo of the selected feature"); v.add_argument("--repo")
    v=op.add_parser("start"); v.add_argument("spec"); v.add_argument("--runtime",help="default: runtimes.yaml default"); v.add_argument("--workflow",help="default: routed from the spec's factory metadata, else feature; with routing.yaml this is an override"); v.add_argument("--config"); v.add_argument("--switch",action="store_true",help="operator confirmed leaving an unfinished selected feature")
    v.add_argument("--risks",default="",help="comma-separated risk flags proposed by the classifier (escalate only)")
    v=op.add_parser("plan-route",help="show the routing decision without writing anything"); v.add_argument("--intent",required=True); v.add_argument("--repos",default=""); v.add_argument("--spec-file",required=True); v.add_argument("--risks",default=""); v.add_argument("--workflow",help="operator override to check"); v.add_argument("--config")
    v=op.add_parser("route"); v.add_argument("text",nargs="*")
    op.add_parser("context")
    v=op.add_parser("intake"); v.add_argument("--intent",required=True); v.add_argument("--title",required=True); v.add_argument("--repos",default="",help="comma-separated registered repos")
    v.add_argument("--spec-file",required=True,help="draft written by the controller"); v.add_argument("--switch",action="store_true"); v.add_argument("--config")
    v.add_argument("--risks",default="",help="comma-separated risk flags proposed by the classifier (escalate only)"); v.add_argument("--workflow",help="operator override; refused if below the route's minimum gates"); v.add_argument("--runtime")
    op.add_parser("list")
    v=op.add_parser("detect",help="suggest registry values for a local repository"); v.add_argument("path")
    v=op.add_parser("register",help="validate and append a repository to the registry (operator-confirmed)")
    v.add_argument("--name",required=True); v.add_argument("--path",required=True); v.add_argument("--base",default="HEAD")
    v.add_argument("--checks",required=True,help='JSON object, e.g. {"test": ["python", "-m", "pytest", "-q"]}'); v.add_argument("--requires",help='JSON, e.g. {"env": ["TEST_DATABASE_URL"], "services": [{"name": "db", "port": 5433}]}'); v.add_argument("--config")
    v.add_argument("--serves",default="",help="comma-separated workflow slots this repository serves (default: its name), e.g. backend,frontend for a monorepo"); v.add_argument("--protected",default="",help="comma-separated path patterns agents may not change")
    for name in ("status","resume","pause","switch","checkpoint"):
        v=op.add_parser(name); v.add_argument("ref",nargs="?",help="list number, feature title or run id")
    v=op.add_parser("reopen"); v.add_argument("stage",nargs="?",help="stage id or number from the list; omit to list"); v.add_argument("--run",dest="ref"); v.add_argument("--note",help="default: feedback of the rejected checkpoint")
    for name in ("approve","reject"):
        v=op.add_parser(name); v.add_argument("--run",dest="ref"); v.add_argument("--token"); v.add_argument("--note",required=(name=="reject"),default=DEFAULT_APPROVAL_NOTE)
    v=op.add_parser("cancel",help="stop a feature for good (refused while a stage runs)"); v.add_argument("ref",nargs="?"); v.add_argument("--note",required=True)
    v=op.add_parser("requests",help="requests submitted from the dashboard"); v.add_argument("--status",choices=["queued","in-intake","started","spec-saved","declined"])
    v=op.add_parser("take-request",help="claim a queued request for intake in this runtime session"); v.add_argument("id",type=int); v.add_argument("--runtime",default="claude-code")
    v=op.add_parser("close-request",help="record the intake outcome of a request"); v.add_argument("id",type=int); v.add_argument("--status",required=True,choices=["started","spec-saved","declined"]); v.add_argument("--note",default=""); v.add_argument("--task-id"); v.add_argument("--run",dest="ref")
    v=op.add_parser("annotate-hook-log",help="append an explicit note about an existing hook log entry (history is never rewritten)"); v.add_argument("--at",required=True,help="the entry's at timestamp"); v.add_argument("--note",required=True)
    sub.add_parser("version",help="code version, installed version and database schema; read-only")
    v=sub.add_parser("upgrade",help="used by setup.py: back up, migrate and verify the database, record the install"); v.add_argument("--backup",action="store_true",help="back up even when nothing changes (setup.py --update)")
    v=sub.add_parser("dashboard",help="open the dashboard: reuse this install's running server or start one"); v.add_argument("--port",type=int,default=8000); v.add_argument("--no-open",action="store_true"); v.add_argument("--stop",action="store_true",help="stop the dashboard this state started")
    op.add_parser("templates",help="project templates for onboarding")
    v=op.add_parser("onboard",help="validate onboarding answers; --apply writes the registry entries and factory.local.yaml")
    v.add_argument("--answers",required=True,help="JSON file written by /factory setup"); v.add_argument("--apply",action="store_true"); v.add_argument("--replace",action="store_true",help="replace a different factory.local.yaml (a backup is kept)"); v.add_argument("--config")
    a=p.parse_args()
    if a.action in ("version","upgrade","dashboard"):  # before Factory(): opening it would already migrate the database
        from . import install, launch
        import os
        state=Path(os.environ.get("FACTORY_STATE") or ROOT/".factory")
        try:
            result=(install.info(ROOT,state) if a.action=="version" else install.upgrade(ROOT,state,a.backup) if a.action=="upgrade"
                    else launch.stop(state) if a.stop else launch.dashboard(ROOT,state,a.port,not a.no_open))
        except (ValueError,OSError) as e:
            print(f"Factory: {e}",file=sys.stderr); return 1
        print(json.dumps(result,indent=2,ensure_ascii=False)); return 0 if result.get("compatible",True) and not result.get("error") else 1
    f=Factory()
    try:
        if a.action=="validate":
            name=a.workflow
            if not name.replace("-","").isalnum(): raise ValueError("Invalid workflow")
            result=validate_workflow(load_yaml(ROOT/"workflows"/(name+".yaml")))
        elif a.action=="start": result={"run":f.create(a.workflow,a.spec,a.config)}
        elif a.action=="list": result=f.runs()
        elif a.action=="context": result=build_context(f,a.run,a.stage,a.budget)
        elif a.action=="graph":
            cfg=Path(a.config or ROOT/"repositories.local.yaml").resolve(); reg=f.registry(cfg)
            if a.repo not in reg: raise ValueError("Unknown repository: "+a.repo)
            g=graph.load(f.state,a.repo,(cfg.parent/reg[a.repo]["path"]).resolve(),a.ref or reg[a.repo].get("base","HEAD"))
            files=[m for t in csv(a.files) for m in graph.match(g,t)]
            result={"repo":a.repo,"commit":g["commit"],"files":len(g["files"]),"edges":sum(map(len,g["imports"].values())),
                    "external":sorted({e for v in g["external"].values() for e in v}),"neighbors":graph.neighbors(g,files) if files else {}}
        elif a.action=="memory":
            m=Memory(ROOT,f.state)
            if a.mem=="list": result=m.list()
            elif a.mem=="propose": result=m.propose(a.title,Path(a.body_file).read_text(encoding="utf-8"),csv(a.scope),a.source,set(f.registry()) if (ROOT/"repositories.local.yaml").is_file() else None)
            elif a.mem=="show": result=m.show(a.id)
            else: result=getattr(m,a.mem)(a.id,a.note)
        elif a.action in ("doctor","preflight"):
            result=doctor.doctor(ROOT,a.config,f.state) if a.action=="doctor" else doctor.preflight(ROOT,a.workflow,a.config)
            print(json.dumps(result,indent=2,ensure_ascii=False))
            return 0 if result["ok"] else 1
        elif a.action=="status": result=f.status(a.run)
        elif a.action=="next":
            result=[s for s in f.status(a.run)["stages"] if s["status"]=="ready"]
        elif a.action=="claim": result=f.claim(a.run,a.stage,"agent",a.runtime)
        elif a.action=="budget": result=f.budget_status(a.run)
        elif a.action=="usage":
            if a.tokens is None and a.cost_usd is None: raise ValueError("Give --tokens and/or --cost-usd")
            for metric,amount in (("tokens",a.tokens),("cost_usd",a.cost_usd)):
                if amount is not None: result=f.report_usage(a.run,a.stage,metric,amount,a.source)
        elif a.action=="audit":
            record=f.audit(a.run)
            out=Path(a.out or f.state/"audit"/(a.run+".json")); out.parent.mkdir(parents=True,exist_ok=True)
            out.write_text(json.dumps(record,indent=2,ensure_ascii=False,default=str),encoding="utf-8")
            result={"path":str(out),"events":len(record["events"]),"invocations":len(record["invocations"]),"violations":len(record["permission_violations"]),"redactions":record["redactions"]}
        elif a.action=="report": result=f.finish(a.run,a.stage,Path(a.evidence).read_text(encoding="utf-8"),a.result=="pass","agent",a.attempt)
        elif a.action=="schedule": result=f.schedule(a.run)
        elif a.action=="recover": result=f.recover(a.run)
        elif a.action=="publish":
            from .publish import Publisher
            pb=Publisher(f); run=f.resolve("status",a.ref)["id"]
            if a.pub=="prepare": result=pb.prepare(run,a.repo)
            elif a.pub=="commit": result=pb.commit(run,a.repo,a.token)
            elif a.pub=="push": result=pb.push(run,a.repo)
            elif a.pub=="pr": result=pb.open_pr(run,a.repo,a.base,draft=not a.ready)
            else: result=pb.pr_status(run)
        elif a.action=="check": result=f.command(a.run,a.stage)
        elif a.action=="approve": result=f.approve(a.run,a.stage,a.note)
        elif a.action=="abandon": f.abandon(a.run,a.stage,a.note); result=f.status(a.run)
        elif a.action=="retry": f.retry(a.run,a.stage); result=f.status(a.run)
        elif a.action=="reopen": f.reopen(a.run,a.stage,a.note); result=f.status(a.run)
        elif a.action=="repair": result=f.repair(a.run,a.stage,json.loads(Path(a.classification).read_text(encoding="utf-8")))
        elif a.action=="op":
            if a.op=="start": result=summary(f.status(f.start(a.workflow,a.spec,a.config,a.switch,csv(a.risks),a.runtime)))
            elif a.op=="authorize": result=f.authorize(a.category,a.note,a.minutes,f.selected(),a.operation,a.repo)
            elif a.op=="plan-route": result=f.plan_route(a.intent,csv(a.repos),Path(a.spec_file).read_text(encoding="utf-8"),csv(a.risks),a.workflow,a.config); result.pop("stages",None)
            elif a.op=="route": result=route(" ".join(a.text))
            elif a.op=="context": result=f.context()
            elif a.op=="intake":
                result=f.intake(a.intent,a.title,csv(a.repos),Path(a.spec_file).read_text(encoding="utf-8"),a.switch,a.config,risks=csv(a.risks),workflow=a.workflow,runtime=a.runtime)
                if result["run"]: result["status"]=summary(f.status(result.pop("run")))
            elif a.op=="list": result=choices(f,f.runs())
            elif a.op=="detect": result=doctor.detect(a.path)
            elif a.op=="register": result=doctor.register(ROOT,a.name,a.path,a.base,json.loads(a.checks),a.config,json.loads(a.requires) if a.requires else None,csv(a.serves) or None,csv(a.protected) or None)
            elif a.op=="switch":
                if not a.ref: raise NeedsSelection("switch",f.runs())
                result=summary(f.select(a.ref))
            elif a.op=="status":
                queued=len(f.requests("queued"))
                if not f.runs() and not a.ref: result={"title":None,"status":"no tasks yet","queued_requests":queued}
                else: result={**summary(f.resolve("status",a.ref)),"queued_requests":queued}
            elif a.op=="templates":
                from .onboard import templates; result=templates(ROOT)
            elif a.op=="onboard":
                from . import onboard
                answers=json.loads(Path(a.answers).read_text(encoding="utf-8"))
                result=(onboard.apply if a.apply else onboard.plan)(ROOT,answers,a.config,a.replace)
            elif a.op=="resume": result=summary(f.resume(f.resolve("resume",a.ref)["id"]))
            elif a.op=="pause": result=summary(f.pause(f.resolve("pause",a.ref)["id"]))
            elif a.op=="reopen":
                run=f.resolve("reopen",a.ref)["id"]
                result=f.op_reopen(run,a.stage,a.note); result["status"]=summary(f.status(run))
            elif a.op=="checkpoint": result=f.checkpoint(f.resolve("checkpoint",a.ref)["id"])
            elif a.op=="cancel": result=summary(f.cancel(f.resolve("cancel",a.ref)["id"],a.note))
            elif a.op=="requests": result=f.requests(a.status)
            elif a.op=="take-request": result=f.take_request(a.id,a.runtime)
            elif a.op=="close-request": result=f.close_request(a.id,a.status,a.note,a.task_id,f.resolve("status",a.ref)["id"] if a.ref else None)
            elif a.op=="annotate-hook-log": result=f.annotate_hook_log(a.at,a.note)
            else: result=summary(f.decide(f.resolve(a.op,a.ref)["id"],a.op,a.note,a.token))
        print(json.dumps(result,indent=2,ensure_ascii=False,default=str))
        return 1 if isinstance(result,dict) and result.get("status")=="failed" else 0
    except NeedsStage as e:
        print(json.dumps({"needs_stage":"reopen","message":str(e),"feedback":e.feedback,"choices":e.choices},indent=2,ensure_ascii=False))
        return 2
    except NeedsSelection as e:
        print(json.dumps({"needs_selection":e.op,"message":str(e),"choices":choices(f,e.choices)},indent=2,ensure_ascii=False))
        return 2
    except (ValueError,OSError,KeyError) as e:  # json.JSONDecodeError is a ValueError
        print(f"Factory: {e}",file=sys.stderr)
        return 1
    finally:
        f.close()
if __name__=="__main__":
    sys.exit(main())

"""Development analytics from persisted engine records only (V2 Phase 6). Every metric says how many samples it
rests on; a metric with no samples is `available: false`, never zero. No savings or estimates are reported."""
from statistics import mean, median
from .views import intervals, meta, _secs, safe

def metric(values, unit, note=""):
    values = [v for v in values if v is not None]
    if not values: return {"available": False, "n": 0, "unit": unit, "note": note or "no samples in the selected range"}
    return {"available": True, "n": len(values), "unit": unit, "mean": round(mean(values), 2), "median": round(median(values), 2),
            "min": round(min(values), 2), "max": round(max(values), 2), "note": note}

def rate(hits, total, note=""):
    if not total: return {"available": False, "n": 0, "unit": "ratio", "note": note or "no samples in the selected range"}
    return {"available": True, "n": total, "unit": "ratio", "value": round(hits / total, 4), "hits": hits, "note": note}

def runtime_of(st):
    return st["runtime"] or "none (run predates runtime selection)"

def select(f, since=None, until=None, repo=None, task_type=None, runtime=None):
    out = []
    for st in f.runs():
        if since and st["created"] < since: continue
        if until and st["created"] > until: continue
        if repo and repo not in st["repos"]: continue
        if task_type and meta(st)["intent"] != task_type: continue
        if runtime and runtime_of(st) != runtime: continue
        out.append(st)
    return out

def overlap(ivs, at_now):
    """(seconds with >=2 stages running, seconds with >=1 running) by sweeping interval end points."""
    points = sorted([(iv[2], 1) for iv in ivs] + [(iv[3] or at_now, -1) for iv in ivs])
    par = busy = 0.0; depth = 0; prev = None
    for at, step in points:
        if prev is not None and depth:
            dt = _secs(prev, at); busy += dt
            if depth >= 2: par += dt
        depth += step; prev = at
    return par, busy

def analytics(f, **filters):
    from .core import now
    at_now = now(); runs = select(f, **filters)
    finished = [st for st in runs if st["status"] in ("completed", "blocked", "cancelled")]
    completion, outcomes, first, agent_dur, waits, par_total, busy_total = [], [], [], {}, [], 0.0, 0.0
    failures = {}
    for st in runs:
        ivs = intervals(st)
        types = {s["id"]: s for s in st["stages"]}
        if st["status"] == "completed":
            ends = [e["at"] for e in st["events"] if e["event"] in ("completed", "human-approved")]
            if ends: completion.append(_secs(st["created"], max(ends)) / 60)
        seen = set()
        for k, att, start, end, out in ivs:
            if out in ("completed", "failed"):
                outcomes.append(out == "failed")
                if out == "failed": failures[(st["title"], k)] = failures.get((st["title"], k), 0) + 1
                if k not in seen:
                    seen.add(k); first.append(out == "completed")
            s = types.get(k)
            if s and s["type"] == "agent" and end:
                agent_dur.setdefault(s["agent"], []).append(_secs(start, end))
        p, b = overlap(ivs, at_now); par_total += p; busy_total += b
        for e in st["events"]:
            if e["event"] in ("human-approved", "human-rejected") and e["stage"] in types:
                deps = types[e["stage"]].get("dependsOn", [])
                ready = [x["at"] for x in st["events"] if x["event"] == "completed" and x["stage"] in deps and x["at"] <= e["at"]]
                if deps and ready: waits.append(_secs(max(ready), e["at"]) / 60)
                elif not deps: waits.append(_secs(st["created"], e["at"]) / 60)
    ids = [st["id"] for st in runs]
    q = ",".join("?" * len(ids)) or "''"
    repairs = [dict(r) for r in f.db.execute(f"SELECT outcome FROM repairs WHERE decision='reopened' AND run_id IN ({q})", ids)]
    settled = [r for r in repairs if r["outcome"] in ("completed", "failed")]
    tokens = [dict(r) for r in f.db.execute(f"SELECT run_id,stage,amount FROM usage WHERE metric='tokens' AND run_id IN ({q})", ids)]
    invocations = f.db.execute(f"SELECT COUNT(*) FROM events WHERE event='invocation' AND detail LIKE ? AND run_id IN ({q})", ['%"kind": "agent"%', *ids]).fetchone()[0]
    top = sorted(({"task": t, "stage": k, "failures": n} for (t, k), n in failures.items()), key=lambda x: -x["failures"])[:10]
    out = {"filters": {k: v for k, v in filters.items() if v}, "tasks": len(runs),
           "feature_completion_minutes": metric(completion, "minutes", "created → last completion or approval, completed tasks only"),
           "task_success_rate": rate(sum(st["status"] == "completed" for st in finished), len(finished), "completed / (completed + blocked + cancelled); active tasks excluded"),
           "stage_failure_rate": rate(sum(outcomes), len(outcomes), "failed / reported stage attempts"),
           "first_attempt_success_rate": rate(sum(first), len(first), "stages whose first reported attempt passed"),
           "auto_repair_success_rate": rate(sum(r["outcome"] == "completed" for r in settled), len(settled), f"settled automatic repairs ({len(repairs) - len(settled)} still pending)"),
           "agent_duration_seconds": {role: metric(v, "seconds") for role, v in sorted(agent_dur.items())},
           "parallel_overlap": ({"available": True, "unit": "ratio", "value": round(par_total / busy_total, 4), "parallel_seconds": round(par_total, 1), "busy_seconds": round(busy_total, 1),
                                 "note": "share of busy time with two or more stages running"} if busy_total else {"available": False, "n": 0, "note": "no timed stage executions"}),
           "approval_wait_minutes": metric(waits, "minutes", "checkpoint ready (dependencies completed) → operator decision"),
           "reported_tokens": ({"available": True, "unit": "tokens", "total": sum(t["amount"] for t in tokens), "reports": len(tokens), "invocations": invocations,
                                "note": f"only tokens the runtime reported; {len(tokens)} of {invocations} agent invocations reported usage"} if tokens else
                               {"available": False, "n": 0, "note": "no runtime reported token usage for these tasks"}),
           "cost": {"available": False, "note": "no runtime in this installation reports cost"},
           "most_failing_stages": top,
           "dimensions": {"repositories": sorted({r for st in f.runs() for r in st["repos"]}), "task_types": sorted({meta(st)["intent"] for st in f.runs()}),
                          "runtimes": sorted({runtime_of(st) for st in f.runs()})}}
    return safe(f, out, runs)

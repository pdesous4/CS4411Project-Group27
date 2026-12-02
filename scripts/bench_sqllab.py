"""
E3: synchronous vs asynchronous (Celery) query execution in SQL Lab.

    docker compose run --rm tools python scripts/bench_sqllab.py            # 5 reps
    docker compose run --rm tools python scripts/bench_sqllab.py --reps 10 --poll 0.05

The queries are the 8 chart SQL statements Superset generates (one set per
backend), so the database work is the same as on the dashboard.

  sync   POST /api/v1/sqllab/execute/ {runAsync: false}
         The web server runs the query itself and returns the rows.
  async  POST /api/v1/sqllab/execute/ {runAsync: true}
         The web server stores the query, puts a task on the Redis broker and
         answers "pending" at once. A Celery worker runs the query and writes
         the result to the Redis results backend. We poll the query's status
         every --poll seconds and then fetch the rows from
         /api/v1/sqllab/results/, like the SQL Lab page does.

Recorded per async query:
  submit_ms   time until the web server answered "pending"
  done_ms     time until the status was "success" (worker finished)
  total_ms    time until the rows were downloaded (what a user waits for)
  queue_ms / exec_ms  from Superset's own timestamps (start -> worker start
              -> end), when the API exposes them

Note: the SQL Lab page itself polls about every 2 s, so a user sees up to ~2 s
more latency than total_ms; we poll faster to measure the system, not the UI.

Output:
  results/sqllab_<label>_<timestamp>.csv          one row per execution
  results/sqllab_summary_<label>_<timestamp>.csv  per query+backend+mode stats
  results/env_sqllab_<label>_<timestamp>.json
"""
import argparse
import json
import random
import time
import uuid

from common import (BACKENDS, SCHEMAS, admin_client, capture_environment, chart_sql,
                    dashboard_charts, database_ids, default_label, results_path, stats,
                    timestamp, write_csv)

QUERY_LIMIT = 100_000   # SQL Lab adds a LIMIT; keep it above every chart's row count
DONE = {"success", "failed", "stopped", "timed_out"}


def execute(api, db_id, schema, sql, run_async):
    tag = uuid.uuid4().hex[:10]           # Superset's client_id column is 11 chars max
    sql = f"-- sqllab bench {tag}\n{sql}"  # makes each run unique and findable
    payload = {"database_id": db_id, "schema": schema, "sql": sql, "runAsync": run_async,
               "client_id": tag, "queryLimit": QUERY_LIMIT, "expand_data": False,
               "select_as_cta": False, "ctas_method": "TABLE", "templateParams": "{}"}
    t0 = time.perf_counter()
    res = api.post("/api/v1/sqllab/execute/", payload)
    return t0, (time.perf_counter() - t0) * 1000, res, sql


def find_query_id(api, res, sql):
    """Numeric query id: `queryId` in the response, else search the history by SQL text."""
    q = res.get("query", {})
    if q.get("queryId"):
        return q["queryId"]
    history = api.get("/api/v1/query/", params={
        "q": "(order_column:changed_on,order_direction:desc,page_size:50)"})["result"]
    return next(h["id"] for h in history if h["sql"] == sql)


def server_times(q):
    """queue/exec split from Superset's timestamps (ms since epoch), when available."""
    start, running, end = (q.get(k) for k in ("start_time", "start_running_time", "end_time"))
    out = {}
    try:
        if start and running:
            out["queue_ms"] = round(float(running) - float(start), 1)
        if running and end:
            out["exec_ms"] = round(float(end) - float(running), 1)
    except (TypeError, ValueError):
        pass
    return out


def run_sync(api, db_id, schema, sql):
    t0, ms, res, _ = execute(api, db_id, schema, sql, run_async=False)
    if res.get("status") != "success":
        raise RuntimeError(f"sync query failed: {json.dumps(res)[:500]}")
    return {"total_ms": round(ms, 1), "rowcount": len(res.get("data", []))}


def run_async(api, db_id, schema, sql, poll):
    t0, submit_ms, res, tagged = execute(api, db_id, schema, sql, run_async=True)
    qid = find_query_id(api, res, tagged)
    while True:
        q = api.get(f"/api/v1/query/{qid}")["result"]
        if q["status"] in DONE:
            break
        if time.perf_counter() - t0 > 3600:
            raise RuntimeError(f"async query {qid} did not finish in 1 h")
        time.sleep(poll)
    done_ms = (time.perf_counter() - t0) * 1000
    if q["status"] != "success":
        raise RuntimeError(f"async query {qid} ended with status {q['status']}: "
                           f"{q.get('error_message')}")
    data = api.get("/api/v1/sqllab/results/",
                   params={"q": f"(key:'{q['results_key']}')"})["data"]
    total_ms = (time.perf_counter() - t0) * 1000
    return {"submit_ms": round(submit_ms, 1), "done_ms": round(done_ms, 1),
            "total_ms": round(total_ms, 1), "rowcount": len(data), **server_times(q)}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--poll", type=float, default=0.05, help="status poll interval (s)")
    parser.add_argument("--label", default=default_label())
    parser.add_argument("--seed", type=int, default=4411)
    args = parser.parse_args()
    rng = random.Random(args.seed)

    api = admin_client()
    charts = dashboard_charts(api)
    db_ids = database_ids(api)
    stamp = timestamp()
    env_path = capture_environment("sqllab", args.label, stamp,
                                   {"reps": args.reps, "poll_s": args.poll})

    rows = []
    print(f"SQL Lab sync vs async '{args.label}': {len(charts)} queries x {len(BACKENDS)} "
          f"backends x 2 modes x {args.reps} reps (poll {args.poll * 1000:.0f} ms)")
    for name, ids in charts.items():
        for backend in BACKENDS:
            sql = chart_sql(api, ids[backend])
            db, schema = db_ids[backend], SCHEMAS[backend]
            modes = {"sync": lambda: run_sync(api, db, schema, sql),
                     "async": lambda: run_async(api, db, schema, sql, args.poll)}
            for fn in modes.values():  # untimed warm-up
                fn()
            for rep in range(1, args.reps + 1):
                order = list(modes)
                rng.shuffle(order)
                for mode in order:
                    api.ensure_fresh()
                    rows.append({"label": args.label, "timestamp": stamp, "backend": backend,
                                 "query": name, "mode": mode, "rep": rep, **modes[mode]()})
            med = {m: stats([r["total_ms"] for r in rows if r["query"] == name
                             and r["backend"] == backend and r["mode"] == m])["median_ms"]
                   for m in modes}
            print(f"  {name[:45]:<46}{backend:<11} sync {med['sync']:>8.1f} ms   "
                  f"async {med['async']:>8.1f} ms   ({med['async'] - med['sync']:+.1f})")

    summary = []
    for name in charts:
        for backend in BACKENDS:
            for mode in ("sync", "async"):
                sel = [r for r in rows if r["query"] == name and r["backend"] == backend
                       and r["mode"] == mode]
                entry = {"label": args.label, "query": name, "backend": backend, "mode": mode,
                         **stats([r["total_ms"] for r in sel])}
                for col in ("submit_ms", "done_ms", "queue_ms", "exec_ms"):
                    vals = [r[col] for r in sel if r.get(col) is not None]
                    if vals:
                        entry[f"{col[:-3]}_median_ms"] = stats(vals)["median_ms"]
                summary.append(entry)

    raw = results_path("sqllab", args.label, stamp)
    summ = results_path("sqllab_summary", args.label, stamp)
    write_csv(raw, rows)
    write_csv(summ, summary)
    print(f"\nWrote {raw}\n      {summ}\n      {env_path}")


if __name__ == "__main__":
    main()

"""
E5: several users loading the dashboard at the same time.

    docker compose run --rm tools python scripts/bench_concurrency.py
    docker compose run --rm tools python scripts/bench_concurrency.py --users 1 2 4 8 16 --loads 3

Each simulated user loads the whole dashboard `--loads` times in a row. A
dashboard load = the 8 chart requests, sent `--parallel` at a time (browsers
open about 6 connections per host), and it ends when the slowest chart
arrives. All users start together.

Modes (all by default, choose with --modes):
  api_cold  GET /api/v1/chart/<id>/data/?force=true   Superset + database
  api_warm  GET /api/v1/chart/<id>/data/              Superset + Redis cache only
  direct    the same SQL straight to the database, one connection per worker
            thread (no Superset). Comparing it with api_cold shows whether
            the bottleneck under load is Superset or the database.

What limits Superset here: gunicorn runs SERVER_WORKER_AMOUNT (2) worker
processes x 20 threads by default, and each cold chart opens its own
database connection.

Keep users x parallel below PostgreSQL's max_connections (100) for `direct`.

Output:
  results/concurrency_<label>_<timestamp>.csv           one row per chart request
  results/concurrency_loads_<label>_<timestamp>.csv     one row per dashboard load
  results/concurrency_summary_<label>_<timestamp>.csv   per backend+mode+users
  results/env_concurrency_<label>_<timestamp>.json
"""
import argparse
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from common import (BACKENDS, admin_client, capture_environment, chart_sql, close, connect,
                    dashboard_charts, default_label, results_path, run_sql, stats, timestamp,
                    write_csv)
from superset_api import SupersetClient

TIMEOUT = 600  # seconds per HTTP request


def new_user_client():
    api = SupersetClient()
    api.login(os.environ["SUPERSET_ADMIN_USER"], os.environ["SUPERSET_ADMIN_PASSWORD"])
    return api


class DirectRunner:
    """Runs SQL directly; every worker thread keeps its own DB connection."""

    def __init__(self, backend):
        self.backend = backend
        self.local = threading.local()
        self.all = []
        self.lock = threading.Lock()

    def run(self, sql):
        if not hasattr(self.local, "conn"):
            self.local.conn = connect(self.backend)
            with self.lock:
                self.all.append(self.local.conn)
        return len(run_sql(self.backend, self.local.conn, sql))

    def close(self):
        for c in self.all:
            close(self.backend, c)


def one_request(mode, api, runner, chart):
    params = {"force": "true"} if mode == "api_cold" else {}
    for attempt in (1, 2):
        t0 = time.perf_counter()
        try:
            if mode == "direct":
                runner.run(chart["sql"])
            else:
                api.get(f"/api/v1/chart/{chart['id']}/data/", params=params, timeout=TIMEOUT)
            err = ""
        except requests.ConnectionError as e:
            # A kept-alive connection closed by the server just as we reused it
            # (gunicorn's keep-alive is 2 s). Browsers retry these; so do we.
            err = str(e)[:200]
            if attempt == 1:
                continue
        except Exception as e:  # e.g. HTTP 500 when Superset runs out of connections
            err = str(e)[:200]
        return t0, time.perf_counter(), err


def user_loop(user, mode, backend, charts, loads, parallel, start_evt, runner, out, lock):
    api = new_user_client() if mode != "direct" else None
    start_evt.wait()
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        for load in range(1, loads + 1):
            if api:
                api.ensure_fresh()
            t_load = time.perf_counter()
            futures = {c["name"]: pool.submit(one_request, mode, api, runner, c) for c in charts}
            results = {n: f.result() for n, f in futures.items()}
            load_ms = (max(t1 for _, t1, _ in results.values()) - t_load) * 1000
            with lock:
                out["loads"].append({"user": user, "load": load, "load_ms": round(load_ms, 1),
                                     "errors": sum(1 for *_, e in results.values() if e)})
                for n, (t0, t1, err) in results.items():
                    out["requests"].append({"user": user, "load": load, "chart": n,
                                            "ms": round((t1 - t0) * 1000, 1), "error": err})


def run_level(mode, backend, charts, users, loads, parallel):
    out, lock = {"loads": [], "requests": []}, threading.Lock()
    runner = DirectRunner(backend) if mode == "direct" else None
    start_evt = threading.Event()
    threads = [threading.Thread(target=user_loop, args=(u, mode, backend, charts, loads,
                                                        parallel, start_evt, runner, out, lock))
               for u in range(1, users + 1)]
    for t in threads:
        t.start()
    time.sleep(1)  # let every user finish logging in
    t0 = time.perf_counter()
    start_evt.set()
    for t in threads:
        t.join()
    wall_s = time.perf_counter() - t0
    if runner:
        runner.close()
    return out, wall_s


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--users", type=int, nargs="+", default=[1, 2, 4, 8])
    parser.add_argument("--loads", type=int, default=2, help="dashboard loads per user")
    parser.add_argument("--parallel", type=int, default=6,
                        help="concurrent chart requests per user (browser-like)")
    parser.add_argument("--modes", nargs="+", default=["api_cold", "api_warm", "direct"],
                        choices=["api_cold", "api_warm", "direct"])
    parser.add_argument("--backends", nargs="+", default=BACKENDS, choices=BACKENDS)
    parser.add_argument("--label", default=default_label())
    args = parser.parse_args()

    api = admin_client()
    names_ids = dashboard_charts(api)
    stamp = timestamp()
    env_path = capture_environment("concurrency", args.label, stamp, vars(args))

    req_rows, load_rows, summary = [], [], []
    for backend in args.backends:
        charts = [{"name": n, "id": ids[backend], "sql": chart_sql(api, ids[backend])}
                  for n, ids in names_ids.items()]
        for mode in args.modes:
            # Prime: fills the Redis cache for api_warm, warms DB buffers for the rest
            for c in charts:
                api.get(f"/api/v1/chart/{c['id']}/data/", timeout=TIMEOUT)
            for users in args.users:
                out, wall_s = run_level(mode, backend, charts, users, args.loads, args.parallel)
                base = {"label": args.label, "timestamp": stamp, "backend": backend,
                        "mode": mode, "users": users}
                req_rows += [{**base, **r} for r in out["requests"]]
                load_rows += [{**base, **r} for r in out["loads"]]
                ls = stats([r["load_ms"] for r in out["loads"]])
                rs = stats([r["ms"] for r in out["requests"] if not r["error"]])
                errors = sum(1 for r in out["requests"] if r["error"])
                summary.append({
                    **base, "loads": len(out["loads"]), "wall_s": round(wall_s, 2),
                    "throughput_loads_per_s": round(len(out["loads"]) / wall_s, 3),
                    "load_median_ms": ls.get("median_ms"), "load_p95_ms": ls.get("p95_ms"),
                    "request_median_ms": rs.get("median_ms"), "request_p95_ms": rs.get("p95_ms"),
                    "errors": errors,
                })
                print(f"  {backend:<11}{mode:<9} users {users:>3}  load median "
                      f"{ls.get('median_ms') or 0:>9.1f} ms  p95 {ls.get('p95_ms') or 0:>9.1f} ms  "
                      f"{len(out['loads']) / wall_s:>6.2f} loads/s"
                      + (f"  ERRORS: {errors}" if errors else ""))

    paths = [results_path("concurrency", args.label, stamp),
             results_path("concurrency_loads", args.label, stamp),
             results_path("concurrency_summary", args.label, stamp)]
    for p, rows in zip(paths, (req_rows, load_rows, summary)):
        write_csv(p, rows)
    print("\nWrote " + "\n      ".join(paths + [env_path]))


if __name__ == "__main__":
    main()

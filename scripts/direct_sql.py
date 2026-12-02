"""
E1: how much time does Superset add on top of the database?

    docker compose run --rm tools python scripts/direct_sql.py            # 5 reps
    docker compose run --rm tools python scripts/direct_sql.py --reps 10

For every chart on both backends we take the exact SQL Superset generates
(result_type "query") and time three ways of getting the same result:

  api           GET /api/v1/chart/<id>/data/?force=true  (cache bypassed)
                = HTTP + auth/permission checks + SQL generation + new DB
                  connection + query + pandas post-processing + JSON encoding
  direct        the same SQL through the same Python driver (psycopg2 /
                clickhouse-connect) on a connection that stays open
  direct_newconn  the same, but opening a new connection for every query.
                Superset does not keep a pool for analytics databases by
                default, so this is the fairer "database only" baseline.

All three run in a random order inside each repetition, after an untimed
warm-up, so database buffers are equally warm for all of them.

    Superset overhead = api - direct_newconn  (and api - direct)

Output:
  results/direct_<label>_<timestamp>.csv          one row per measurement
  results/direct_summary_<label>_<timestamp>.csv  per chart+backend medians and overhead
  results/env_direct_<label>_<timestamp>.json
"""
import argparse
import random
import statistics
import time

from common import (BACKENDS, admin_client, capture_environment, chart_sql, close, connect,
                    dashboard_charts, default_label, results_path, run_sql, timestamp, write_csv)


def time_api(api, chart_id):
    t0 = time.perf_counter()
    res = api.get(f"/api/v1/chart/{chart_id}/data/", params={"force": "true"})["result"][0]
    return (time.perf_counter() - t0) * 1000, res["rowcount"]


def time_direct(backend, conn, sql):
    t0 = time.perf_counter()
    rows = run_sql(backend, conn, sql)
    return (time.perf_counter() - t0) * 1000, len(rows)


def time_direct_newconn(backend, sql):
    t0 = time.perf_counter()
    conn = connect(backend)
    rows = run_sql(backend, conn, sql)
    close(backend, conn)
    return (time.perf_counter() - t0) * 1000, len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--label", default=default_label())
    parser.add_argument("--seed", type=int, default=4411, help="seed for the run order")
    args = parser.parse_args()
    rng = random.Random(args.seed)

    api = admin_client()
    charts = dashboard_charts(api)
    stamp = timestamp()
    env_path = capture_environment("direct", args.label, stamp,
                                   {"reps": args.reps, "seed": args.seed})
    conns = {b: connect(b) for b in BACKENDS}

    rows, summary = [], []
    print(f"Superset overhead '{args.label}': {len(charts)} charts x {len(BACKENDS)} backends "
          f"x 3 methods x {args.reps} reps")
    for name, ids in charts.items():
        for backend in BACKENDS:
            chart_id = ids[backend]
            sql = chart_sql(api, chart_id)
            methods = {
                "api": lambda: time_api(api, chart_id),
                "direct": lambda: time_direct(backend, conns[backend], sql),
                "direct_newconn": lambda: time_direct_newconn(backend, sql),
            }
            for fn in methods.values():  # untimed warm-up
                fn()
            for rep in range(1, args.reps + 1):
                order = list(methods)
                rng.shuffle(order)
                for method in order:
                    api.ensure_fresh()
                    ms, rowcount = methods[method]()
                    rows.append({"label": args.label, "timestamp": stamp, "backend": backend,
                                 "chart": name, "chart_id": chart_id, "method": method,
                                 "rep": rep, "ms": round(ms, 1), "rowcount": rowcount})

            med = {m: statistics.median(r["ms"] for r in rows if r["chart"] == name
                                        and r["backend"] == backend and r["method"] == m)
                   for m in methods}
            counts = {r["rowcount"] for r in rows if r["chart"] == name and r["backend"] == backend}
            overhead = med["api"] - med["direct_newconn"]
            summary.append({
                "label": args.label, "chart": name, "backend": backend, "reps": args.reps,
                "api_median_ms": round(med["api"], 1),
                "direct_median_ms": round(med["direct"], 1),
                "direct_newconn_median_ms": round(med["direct_newconn"], 1),
                "connect_ms": round(med["direct_newconn"] - med["direct"], 1),
                "overhead_ms": round(overhead, 1),
                "overhead_vs_persistent_ms": round(med["api"] - med["direct"], 1),
                "overhead_pct_of_api": round(100 * overhead / med["api"], 1),
                "rowcount": max(counts),
                "rowcounts_match": len(counts) == 1,
            })
            flag = "" if len(counts) == 1 else "  WARNING: row counts differ " + str(counts)
            print(f"  {name[:40]:<41}{backend:<11} api {med['api']:>8.1f}  "
                  f"direct {med['direct']:>8.1f}  newconn {med['direct_newconn']:>8.1f}  "
                  f"overhead {overhead:>7.1f} ms ({100 * overhead / med['api']:>4.1f}%){flag}")

    for b, c in conns.items():
        close(b, c)

    raw = results_path("direct", args.label, stamp)
    summ = results_path("direct_summary", args.label, stamp)
    write_csv(raw, rows)
    write_csv(summ, summary)

    print("\nWhole dashboard (sum of medians):")
    for b in BACKENDS:
        s = [r for r in summary if r["backend"] == b]
        api_t = sum(r["api_median_ms"] for r in s)
        db_t = sum(r["direct_newconn_median_ms"] for r in s)
        print(f"  {b:<11} api {api_t:>9.1f} ms   direct {db_t:>9.1f} ms   "
              f"Superset adds {api_t - db_t:>8.1f} ms ({100 * (api_t - db_t) / api_t:.1f}%)")
    print(f"\nWrote {raw}\n      {summ}\n      {env_path}")


if __name__ == "__main__":
    main()

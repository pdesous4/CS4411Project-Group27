"""
file created by: tseaman
indexing test to see how a date filter changes query time

    docker compose run --rm tools python scripts/date_filter.py

for one chart (trips per day) on both backends, use three pickup-date ranges
(1 day, 1 week, all data) and time:
  superset the chart request with the date filter
  direct the SQL superset generated, run straight on the database
  noindex postgreSQL only, same SQL with index scans switched off for the session
superset's overhead = superset - direct. index benefit = noindex - direct

dates are in Jan 2025, works at every data size
Output: table in the terminal and results/datefilter_<label>_<timestamp>.csv
"""
import argparse
import copy
import statistics
import time

from common import (BACKENDS, admin_client, connect, connect_postgres, dashboard_charts,
                    default_label, results_path, run_sql, timestamp, write_csv)

# test settings
CHART = "Trips per day"
RANGES = {
    "1 day": "2025-01-15T00:00:00 : 2025-01-16T00:00:00",
    "1 week": "2025-01-15T00:00:00 : 2025-01-22T00:00:00",
    "all data": "No filter",
}

# helper function to send chart request to superset and return result
def post(api, qc, result_type):
    q = copy.deepcopy(qc)
    q["result_type"], q["force"] = result_type, True
    return api.post("/api/v1/chart/data", q)["result"][0]

# stopwatch helper for timing
def timed(fn):
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000

def main():
    # read command line options
    parser = argparse.ArgumentParser()
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--label", default=default_label())
    args = parser.parse_args()

    # log in to superset and find charts id on eah dashboard
    api = admin_client()
    chart_ids = dashboard_charts(api)[CHART]
    rows = []
    for backend in BACKENDS:
        # open direct connection to database
        db = connect(backend)
        noindex = None
        if backend == "PostgreSQL":
            # second postgres connection, index scans switched off
            noindex = connect_postgres()
            with noindex.cursor() as cur:
                for s in ("enable_indexscan", "enable_bitmapscan", "enable_indexonlyscan"):
                    cur.execute(f"SET {s} = off")
        # the chart's saved query - reuse for each date range
        base = api.get(f"/api/v1/chart/{chart_ids[backend]}")["result"]["query_context"]
        import json
        base = json.loads(base)
        for name, rng in RANGES.items():
            # swap date range into a copy of chart's query
            qc = copy.deepcopy(base)
            qc["queries"][0]["filters"] = [
                {"col": "pickup_datetime", "op": "TEMPORAL_RANGE", "val": rng}]
            # ask superset for sql it generates
            sql = post(api, qc, "query")["query"].strip().rstrip(";")
            # things to be timed
            tests = {"superset": lambda: post(api, qc, "full"),
                     "direct": lambda: run_sql(backend, db, sql)}
            if noindex:
                tests["noindex"] = lambda: run_sql(backend, noindex, sql)
            times = {k: [] for k in tests}
            # warm up
            for fn in tests.values():
                fn()
            for _ in range(args.reps):
                for k, fn in tests.items():
                    api.ensure_fresh()
                    times[k].append(timed(fn))
            # median per test then overhead = superset - direct
            med = {k: round(statistics.median(v)) for k, v in times.items()}
            rows.append({"label": args.label, "backend": backend, "range": name,
                         "superset_ms": med["superset"], "direct_ms": med["direct"],
                         "overhead_ms": med["superset"] - med["direct"],
                         "noindex_ms": med.get("noindex", "")})
            print(f"{backend:<11}{name:<10} superset {med['superset']:>7}  direct "
                  f"{med['direct']:>7}  overhead {med['superset'] - med['direct']:>6}  "
                  f"noindex {med.get('noindex', '-')}")
        db.close()
    # saving to csv
    path = results_path("datefilter", args.label, timestamp())
    write_csv(path, rows)
    print(f"\nWrote {path}")

if __name__ == "__main__":
    main()

"""
Time every dashboard chart's query on both backends through the Superset API.

    docker compose run --rm tools python scripts/benchmark.py            # 5 reps
    docker compose run --rm tools python scripts/benchmark.py --reps 10

For each chart on each backend it measures two modes:

  cold  GET /api/v1/chart/<id>/data/?force=true
        `force=true` makes Superset skip its Redis cache and send the SQL to the
        database every time. (The database's own buffers / OS page cache can
        still be warm; see README "Interpreting the results".)
  warm  GET /api/v1/chart/<id>/data/
        The previous cold run stored the result in Redis, so this is answered
        from the cache without touching the database. We check `is_cached`.

Times are wall-clock milliseconds measured by this script, so they include
Superset's own overhead (HTTP, SQL generation, result serialization), which is
the same for both backends.

Output:
  results/benchmark_<label>_<timestamp>.csv   one row per request
  results/summary_<label>_<timestamp>.csv     median/mean/min/max per chart+mode
"""
import argparse
import csv
import datetime as dt
import os
import statistics
import time

from superset_api import SupersetClient

DASHBOARDS = {"PostgreSQL": "nyc-taxi-postgres", "ClickHouse": "nyc-taxi-clickhouse"}


def time_chart(api, chart_id, force):
    """Run one chart query; return (milliseconds, is_cached, rowcount)."""
    params = {"force": "true"} if force else {}
    t0 = time.perf_counter()
    res = api.get(f"/api/v1/chart/{chart_id}/data/", params=params)["result"][0]
    ms = (time.perf_counter() - t0) * 1000
    return ms, bool(res.get("is_cached")), res["rowcount"], res["data"]


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reps", type=int, default=5, help="repetitions per chart per mode")
    parser.add_argument("--label", default=f"months{os.getenv('MONTHS', '1')}",
                        help="tag stored in the CSV, e.g. the data size (default: months<MONTHS>)")
    args = parser.parse_args()

    api = SupersetClient()
    api.wait_until_healthy()
    api.login(os.environ["SUPERSET_ADMIN_USER"], os.environ["SUPERSET_ADMIN_PASSWORD"])

    # Find the charts on each backend's dashboard, matched by name so the two
    # dashboards are compared chart-for-chart.
    charts = {}
    for backend, slug in DASHBOARDS.items():
        for c in api.get(f"/api/v1/dashboard/{slug}/charts")["result"]:
            name = c["slice_name"].rsplit(" [", 1)[0]  # strip " [PostgreSQL]"
            charts.setdefault(name, {})[backend] = c["id"]
    total_trips = {}

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    os.makedirs("results", exist_ok=True)
    raw_path = f"results/benchmark_{args.label}_{stamp}.csv"
    rows = []

    print(f"Benchmark '{args.label}': {len(charts)} charts x {len(DASHBOARDS)} backends "
          f"x 2 modes x {args.reps} reps")
    for name, ids in charts.items():
        for backend, chart_id in ids.items():
            # Untimed warm-up: opens DB connections and loads data into the DB's
            # memory, so "cold" measures query execution rather than first-touch disk I/O.
            _, _, _, data = time_chart(api, chart_id, force=True)
            if name == "Total trips":
                total_trips[backend] = list(data[0].values())[0]

            for mode, force in (("cold", True), ("warm", False)):
                for rep in range(1, args.reps + 1):
                    ms, cached, rowcount, _ = time_chart(api, chart_id, force)
                    rows.append({
                        "label": args.label, "timestamp": stamp, "backend": backend,
                        "chart": name, "chart_id": chart_id, "mode": mode, "rep": rep,
                        "ms": round(ms, 1), "is_cached": cached, "rowcount": rowcount,
                    })
                    # Sanity check that the cache behaved as expected
                    if cached != (mode == "warm"):
                        print(f"  WARNING: {backend} '{name}' {mode} rep {rep}: is_cached={cached}")
            med = {m: statistics.median(r["ms"] for r in rows if r["chart"] == name
                                        and r["backend"] == backend and r["mode"] == m)
                   for m in ("cold", "warm")}
            print(f"  {name[:45]:<46}{backend:<11} cold {med['cold']:>8.1f} ms   "
                  f"warm {med['warm']:>7.1f} ms")

    for r in rows:
        r["total_trips"] = total_trips.get(r["backend"])
    with open(raw_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    # Summary: one line per (chart, backend, mode)
    summary_path = f"results/summary_{args.label}_{stamp}.csv"
    groups = {}
    for r in rows:
        groups.setdefault((r["chart"], r["backend"], r["mode"]), []).append(r["ms"])
    with open(summary_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["label", "total_trips", "chart", "backend", "mode", "reps",
                    "median_ms", "mean_ms", "min_ms", "max_ms"])
        for (chart, backend, mode), times in groups.items():
            w.writerow([args.label, total_trips.get(backend), chart, backend, mode, len(times),
                        round(statistics.median(times), 1), round(statistics.mean(times), 1),
                        round(min(times), 1), round(max(times), 1)])

    # Headline: total cold time for the whole dashboard on each backend
    print("\nSum of median cold times (≈ loading the whole dashboard uncached):")
    for backend in DASHBOARDS:
        total = sum(statistics.median(t) for (c, b, m), t in groups.items()
                    if b == backend and m == "cold")
        print(f"  {backend:<11} {total:>9.1f} ms   ({total_trips.get(backend):,} trips)")
    print(f"\nWrote {raw_path}\n      {summary_path}")


if __name__ == "__main__":
    main()

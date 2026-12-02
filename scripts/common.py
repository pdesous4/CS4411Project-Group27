"""
Helpers shared by the experiment scripts (benchmark, explain, direct_sql,
bench_sqllab, bench_concurrency).

    - logging in to Superset
    - finding the 8 charts on each backend's dashboard
    - asking Superset for the SQL it generates for a chart
    - opening direct database connections (bypassing Superset)
    - recording the machine / software environment next to every result file
    - small statistics and CSV helpers
"""
import csv
import datetime as dt
import importlib.metadata
import json
import os
import platform
import re
import statistics

import clickhouse_connect
import psycopg2

from superset_api import SupersetClient

# Slug of each backend's dashboard, created by bootstrap.py
DASHBOARDS = {"PostgreSQL": "nyc-taxi-postgres", "ClickHouse": "nyc-taxi-clickhouse"}
BACKENDS = list(DASHBOARDS)
SCHEMAS = {"PostgreSQL": "public", "ClickHouse": os.getenv("TAXI_CH_DB", "taxi")}


# ---------------------------------------------------------------------------
# Superset
# ---------------------------------------------------------------------------
def admin_client():
    api = SupersetClient()
    api.wait_until_healthy()
    api.login(os.environ["SUPERSET_ADMIN_USER"], os.environ["SUPERSET_ADMIN_PASSWORD"])
    return api


def dashboard_charts(api):
    """{chart name: {backend: chart_id}}, matched by name across the two dashboards."""
    charts = {}
    for backend, slug in DASHBOARDS.items():
        for c in api.get(f"/api/v1/dashboard/{slug}/charts")["result"]:
            name = c["slice_name"].rsplit(" [", 1)[0]  # strip " [PostgreSQL]"
            charts.setdefault(name, {})[backend] = c["id"]
    return charts


def database_ids(api):
    """{backend: Superset database id}."""
    ids = {}
    for d in api.list_all("database"):
        for backend in BACKENDS:
            if d["database_name"] == f"NYC Taxi ({backend})":
                ids[backend] = d["id"]
    return ids


def chart_query_context(api, chart_id):
    """The chart's stored query_context: the request the dashboard sends to /chart/data."""
    chart = api.get(f"/api/v1/chart/{chart_id}")["result"]
    if not chart.get("query_context"):
        raise RuntimeError(f"chart {chart_id} has no query_context; re-run bootstrap.py")
    return json.loads(chart["query_context"])


def chart_sql(api, chart_id):
    """The exact SQL Superset generates for a chart, without running it.

    Same request as the dashboard makes, but with result_type "query", which
    makes Superset stop after SQL generation and return the SQL text.
    """
    qc = chart_query_context(api, chart_id)
    qc["result_type"] = "query"
    qc["force"] = True
    res = api.post("/api/v1/chart/data", qc)["result"]
    return res[0]["query"].strip().rstrip(";")


# ---------------------------------------------------------------------------
# Direct database connections (same drivers Superset uses)
# ---------------------------------------------------------------------------
def connect_postgres():
    conn = psycopg2.connect(
        host="taxi-postgres", port=5432,
        dbname=os.environ["TAXI_PG_DB"],
        user=os.environ["TAXI_PG_USER"],
        password=os.environ["TAXI_PG_PASSWORD"],
    )
    conn.autocommit = True
    return conn


def connect_clickhouse():
    return clickhouse_connect.get_client(
        host="taxi-clickhouse", port=8123,
        database=os.environ["TAXI_CH_DB"],
        username=os.environ["TAXI_CH_USER"],
        password=os.environ["TAXI_CH_PASSWORD"],
        send_receive_timeout=3600,
    )


def connect(backend):
    return connect_postgres() if backend == "PostgreSQL" else connect_clickhouse()


def run_sql(backend, conn, sql):
    """Execute SQL and fetch every row (like Superset does). Returns the rows."""
    if backend == "PostgreSQL":
        with conn.cursor() as cur:
            cur.execute(sql)  # no parameters, so '%' in the SQL is not special
            return cur.fetchall()
    return conn.query(sql).result_rows


def close(backend, conn):
    conn.close()


# ---------------------------------------------------------------------------
# Environment capture: written next to every result file
# ---------------------------------------------------------------------------
def _read_proc(path, key):
    try:
        with open(path) as f:
            for line in f:
                if line.startswith(key):
                    return line.split(":", 1)[1].strip()
    except OSError:
        return None


def _version(pkg):
    try:
        return importlib.metadata.version(pkg)
    except importlib.metadata.PackageNotFoundError:
        return None


def capture_environment(script, label, stamp, extra=None):
    """Write results/env_<script>_<label>_<stamp>.json with machine + software details.

    Runs inside the tools container, so CPU/RAM are those of the Docker VM
    (on Windows: the WSL2 VM), which is what the databases actually get.
    Docker/Compose versions are not visible from inside a container; run
    scripts/host_info.sh on the host for those.
    """
    mem_kb = _read_proc("/proc/meminfo", "MemTotal")
    months, first, last = loaded_months()
    info = {
        "script": script, "label": label, "timestamp": stamp,
        "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "months_loaded": months, "first_month": first, "last_month": last,
        "machine": {
            "cpu_model": _read_proc("/proc/cpuinfo", "model name"),
            "logical_cpus": os.cpu_count(),
            "mem_total_gb": round(int(mem_kb.split()[0]) / 1024**2, 1) if mem_kb else None,
            "kernel": platform.release(),
            "arch": platform.machine(),
        },
        "software": {
            "python": platform.python_version(),
            "apache-superset": _version("apache-superset"),
            "psycopg2-binary": _version("psycopg2-binary"),
            "clickhouse-connect": _version("clickhouse-connect"),
        },
        "superset_server": {
            "gunicorn_workers": os.getenv("SERVER_WORKER_AMOUNT"),
            "gunicorn_timeout": os.getenv("GUNICORN_TIMEOUT"),
        },
        "postgres": {}, "clickhouse": {},
    }
    try:
        pg = connect_postgres()
        with pg.cursor() as cur:
            cur.execute("SELECT version()")
            info["postgres"]["version"] = cur.fetchone()[0]
            for s in ("shared_buffers", "work_mem", "effective_cache_size",
                      "max_parallel_workers_per_gather", "jit", "max_connections"):
                cur.execute(f"SHOW {s}")
                info["postgres"][s] = cur.fetchone()[0]
            cur.execute("SELECT count(*), pg_total_relation_size('trips') FROM trips")
            rows, size = cur.fetchone()
            info["postgres"].update(trips_rows=rows, trips_total_bytes=size)
        pg.close()
    except Exception as e:  # environment capture must never break a benchmark
        info["postgres"]["error"] = str(e)
    try:
        ch = connect_clickhouse()
        info["clickhouse"]["version"] = ch.query("SELECT version()").result_rows[0][0]
        rows, comp, uncomp = ch.query(
            "SELECT sum(rows), sum(data_compressed_bytes), sum(data_uncompressed_bytes) "
            "FROM system.parts WHERE active AND table = 'trips' AND database = currentDatabase()"
        ).result_rows[0]
        info["clickhouse"].update(trips_rows=int(rows), trips_compressed_bytes=int(comp),
                                  trips_uncompressed_bytes=int(uncomp))
        ch.close()
    except Exception as e:
        info["clickhouse"]["error"] = str(e)
    if extra:
        info["parameters"] = extra
    path = results_path(f"env_{script}", label, stamp, "json")
    with open(path, "w") as f:
        json.dump(info, f, indent=2, default=str)
    return path


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def loaded_months():
    """(number of months, first month, last month) actually in the database.

    Read from the data rather than $MONTHS, which only says what the *next*
    load_data.py run would load. min/max use the pickup_datetime index.
    """
    try:
        conn = connect_postgres()
        with conn.cursor() as cur:
            cur.execute("SELECT min(pickup_datetime), max(pickup_datetime) FROM trips")
            lo, hi = cur.fetchone()
        conn.close()
        n = (hi.year - lo.year) * 12 + hi.month - lo.month + 1
        return n, lo.strftime("%Y-%m"), hi.strftime("%Y-%m")
    except Exception:
        return None, None, None


def default_label():
    n = loaded_months()[0]
    return f"months{n if n else os.getenv('MONTHS', '1')}"


def timestamp():
    return dt.datetime.now().strftime("%Y%m%d_%H%M%S")


def results_path(prefix, label, stamp, ext="csv"):
    os.makedirs("results", exist_ok=True)
    return f"results/{prefix}_{label}_{stamp}.{ext}"


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50]


def write_csv(path, rows):
    if not rows:
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))  # union, first-seen order
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def p95(values):
    values = sorted(values)
    if len(values) < 2:
        return values[0] if values else None
    return statistics.quantiles(values, n=20, method="inclusive")[18]


def stats(values):
    """median / mean / p95 / min / max, rounded to 0.1 ms."""
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0}
    return {"n": len(values),
            "median_ms": round(statistics.median(values), 1),
            "mean_ms": round(statistics.mean(values), 1),
            "p95_ms": round(p95(values), 1),
            "min_ms": round(min(values), 1),
            "max_ms": round(max(values), 1)}

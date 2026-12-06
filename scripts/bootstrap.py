"""
Initialise Superset and build the NYC Taxi dashboards, one per backend.

    docker compose run --rm tools python scripts/bootstrap.py

Steps:
    1. Superset CLI: `superset db upgrade`, create the admin user, `superset init`
    2. REST API, for each backend (PostgreSQL, ClickHouse):
         a. register the database connection (async SQL Lab enabled)
         b. create datasets: physical `trips`, physical `taxi_zones`, and the
            virtual `trips_enriched` (trips LEFT JOIN taxi_zones)
         c. create 8 charts
         d. assemble a dashboard with native filters (date range, borough)
         e. export the dashboard as a ZIP into ./dashboards
    3. Verify: run every chart's query through the API and compare the numbers
       returned by the two backends, then run one async SQL Lab query per
       database to prove the Celery worker and Redis results backend work.
    4. Feature demos (checked against hand-written SQL run directly on each DB):
         a. row-level security: a "Queens Analyst" user who only sees Queens
         b. Jinja templating: a saved SQL Lab query with a {{ borough }}
            parameter, and a virtual dataset that pushes the dashboard's
            borough filter inside its own SQL with filter_values()

Re-running is safe: objects created by a previous run are deleted and rebuilt.
"""
import argparse
import json
import math
import os
import subprocess
import time
import uuid

from superset_api import SupersetClient

ADMIN_USER = os.environ["SUPERSET_ADMIN_USER"]
ADMIN_PASSWORD = os.environ["SUPERSET_ADMIN_PASSWORD"]
ADMIN_EMAIL = os.environ.get("SUPERSET_ADMIN_EMAIL", "admin@example.com")

# Row-level-security demo user (sees only Queens pickups)
RLS_ROLE = "Queens Analyst"
RLS_RULE = "Queens only"
RLS_BOROUGH = "Queens"
RLS_USER = os.environ.get("RLS_DEMO_USER", "queens_analyst")
RLS_PASSWORD = os.environ.get("RLS_DEMO_PASSWORD", "queens")

# Both backends hold identical tables, so the only differences are the
# connection string and the schema (ClickHouse calls its "schema" a database).
BACKENDS = [
    {
        "key": "postgres",
        "label": "PostgreSQL",
        "database_name": "NYC Taxi (PostgreSQL)",
        "uri": "postgresql+psycopg2://{u}:{p}@taxi-postgres:5432/{db}".format(
            u=os.environ["TAXI_PG_USER"], p=os.environ["TAXI_PG_PASSWORD"],
            db=os.environ["TAXI_PG_DB"]),
        "schema": "public",
    },
    {
        "key": "clickhouse",
        "label": "ClickHouse",
        "database_name": "NYC Taxi (ClickHouse)",
        "uri": "clickhousedb://{u}:{p}@taxi-clickhouse:8123/{db}".format(
            u=os.environ["TAXI_CH_USER"], p=os.environ["TAXI_CH_PASSWORD"],
            db=os.environ["TAXI_CH_DB"]),
        "schema": os.environ["TAXI_CH_DB"],
    },
]

# ---------------------------------------------------------------------------
# The virtual dataset: trips joined with the zone lookup. This SQL is written
# to be valid in BOTH PostgreSQL and ClickHouse, so the two dashboards run
# exactly the same logical query.
# ---------------------------------------------------------------------------
ENRICHED_DATASET = "trips_enriched"
ENRICHED_SQL = """\
SELECT
    t.pickup_datetime,
    t.dropoff_datetime,
    t.passenger_count,
    t.trip_distance,
    t.fare_amount,
    t.tip_amount,
    t.total_amount,
    t.payment_type,
    CASE t.payment_type
        WHEN 0 THEN 'Flex Fare'
        WHEN 1 THEN 'Credit card'
        WHEN 2 THEN 'Cash'
        WHEN 3 THEN 'No charge'
        WHEN 4 THEN 'Dispute'
        WHEN 5 THEN 'Unknown'
        WHEN 6 THEN 'Voided trip'
        ELSE 'Other'
    END AS payment_type_name,
    EXTRACT(HOUR FROM t.pickup_datetime) AS pickup_hour,
    -- 1-mile histogram bins; everything 30 miles or more goes in the "30" bin
    LEAST(FLOOR(t.trip_distance), 30) AS distance_bin_miles,
    z.borough AS pickup_borough,
    z.zone AS pickup_zone
FROM trips AS t
LEFT JOIN taxi_zones AS z ON z.location_id = t.pu_location_id
"""

# Saved metrics added to the virtual dataset (Superset adds "count" itself).
METRICS = [
    {"metric_name": "trip_count", "expression": "COUNT(*)", "verbose_name": "Trips",
     "d3format": ",d"},
    {"metric_name": "avg_fare", "expression": "AVG(fare_amount)", "verbose_name": "Avg fare ($)",
     "d3format": "$,.2f"},
    {"metric_name": "tip_pct",
     "expression": "100.0 * SUM(tip_amount) / NULLIF(SUM(fare_amount), 0)",
     "verbose_name": "Tip % of fare", "d3format": ",.1f"},
]

# Friendly column labels shown in charts and tables
VERBOSE_NAMES = {
    "pickup_datetime": "Pickup time", "pickup_hour": "Hour of day",
    "distance_bin_miles": "Trip distance (miles)", "pickup_borough": "Pickup borough",
    "pickup_zone": "Pickup zone", "payment_type_name": "Payment type",
}

# ---------------------------------------------------------------------------
# Jinja demos. Superset renders these templates before the SQL reaches the DB.
# ---------------------------------------------------------------------------
# A virtual dataset that applies the dashboard's borough filter INSIDE its own
# SQL (before the join's output is grouped), instead of Superset wrapping a
# WHERE around the whole subquery.
JINJA_DATASET = "trips_jinja_borough"
JINJA_DATASET_SQL = """\
SELECT
    t.pickup_datetime,
    t.fare_amount,
    z.borough AS pickup_borough,
    z.zone AS pickup_zone
FROM trips AS t
LEFT JOIN taxi_zones AS z ON z.location_id = t.pu_location_id
{% if filter_values('pickup_borough') %}
WHERE z.borough IN {{ filter_values('pickup_borough') | where_in }}
{% endif %}
"""
# A saved SQL Lab query with a parameter (set in SQL Lab's "Parameters" box)
JINJA_SAVED_QUERY = "Trips in one borough (Jinja demo)"
JINJA_SAVED_SQL = """\
-- Jinja demo: Superset fills in the template before sending the SQL.
-- Run by {{ current_username() }}; change "borough" under Parameters.
SELECT z.borough AS borough, COUNT(*) AS trips
FROM trips AS t
LEFT JOIN taxi_zones AS z ON z.location_id = t.pu_location_id
WHERE z.borough = '{{ borough }}'
GROUP BY z.borough
"""
JINJA_PARAMS = {"borough": "Queens"}

# Every chart carries this (empty) time filter, so the dashboard's date-range
# native filter has something to override.
TIME_FILTER = {
    "clause": "WHERE", "subject": "pickup_datetime", "operator": "TEMPORAL_RANGE",
    "comparator": "No filter", "expressionType": "SIMPLE",
}


def daily_axis():
    """x-axis column for a time series, truncated to days."""
    return {"columnType": "BASE_AXIS", "sqlExpression": "pickup_datetime",
            "label": "pickup_datetime", "expressionType": "SQL", "timeGrain": "P1D"}


def bar(x, metric, sort_by=None, ascending=True, row_limit=10000, horizontal=False,
        rotate_labels=False):
    """Form-data + query spec for an ECharts bar chart with a categorical x-axis."""
    return {
        "viz_type": "echarts_timeseries_bar",
        "params": {
            "x_axis": x, "metrics": [metric], "groupby": [],
            "x_axis_sort": sort_by or x, "x_axis_sort_asc": ascending,
            "row_limit": row_limit,
            "orientation": "horizontal" if horizontal else "vertical",
            "show_value": False, "show_legend": False,
            "y_axis_format": "SMART_NUMBER", "truncateYAxis": False,
            "x_axis_title_margin": 15, "y_axis_title_margin": 15,
            # tilt long category names so ECharts doesn't hide every other label
            "xAxisLabelRotation": 45 if rotate_labels else 0,
        },
        "query": {
            "columns": [x], "metrics": [metric], "row_limit": row_limit,
            "orderby": [[sort_by or x, ascending]],
        },
    }


# ---------------------------------------------------------------------------
# The 8 charts. `params` is what the Superset UI ("Explore") reads to draw the
# chart; `query` is used to build the stored query_context, which is what the
# /api/v1/chart/<id>/data endpoint (and our benchmark) executes.
# Grid: `width` is out of 12 columns per row; `row` groups charts into rows.
# ---------------------------------------------------------------------------
CHARTS = [
    {"name": "Total trips", "row": 1, "width": 3, "viz_type": "big_number_total",
     "params": {"metric": "trip_count", "subheader": "trips",
                "header_font_size": 0.4, "subheader_font_size": 0.125,
                "y_axis_format": ",d"},
     "query": {"columns": [], "metrics": ["trip_count"], "row_limit": 1, "orderby": []}},

    {"name": "Trips per day", "row": 1, "width": 9, "viz_type": "echarts_timeseries_line",
     "params": {"x_axis": "pickup_datetime", "time_grain_sqla": "P1D",
                "metrics": ["trip_count"], "groupby": [], "row_limit": 10000,
                "show_legend": False, "markerEnabled": True, "rich_tooltip": True},
     "query": {"columns": [daily_axis()], "metrics": ["trip_count"], "row_limit": 10000,
               "orderby": [], "time_grain": "P1D"}},

    {"name": "Trips by hour of day", "row": 2, "width": 6,
     **bar("pickup_hour", "trip_count")},

    {"name": "Trip distance distribution (1-mile bins, 30 = 30+)", "row": 2, "width": 6,
     **bar("distance_bin_miles", "trip_count")},

    {"name": "Average fare by pickup borough", "row": 3, "width": 4,
     **bar("pickup_borough", "avg_fare", sort_by="avg_fare", ascending=False,
           rotate_labels=True)},

    {"name": "Tip % by payment type", "row": 3, "width": 4,
     **bar("payment_type_name", "tip_pct", sort_by="tip_pct", ascending=False,
           rotate_labels=True)},

    {"name": "Top 10 pickup zones", "row": 3, "width": 4,
     **bar("pickup_zone", "trip_count", sort_by="trip_count", ascending=False,
           row_limit=10, horizontal=True)},

    {"name": "Trips by pickup zone", "row": 4, "width": 12, "viz_type": "table",
     "params": {"query_mode": "aggregate", "groupby": ["pickup_borough", "pickup_zone"],
                "metrics": ["trip_count", "avg_fare", "tip_pct"],
                "timeseries_limit_metric": "trip_count", "order_desc": True,
                "row_limit": 300, "include_search": True, "page_length": 20,
                "server_pagination": False},
     "query": {"columns": ["pickup_borough", "pickup_zone"],
               "metrics": ["trip_count", "avg_fare", "tip_pct"],
               "orderby": [["trip_count", False]], "row_limit": 300}},
]


# ---------------------------------------------------------------------------
# Step 1: Superset CLI initialisation
# ---------------------------------------------------------------------------
def init_superset():
    def run(*args):
        print(f"  $ superset {' '.join(args[:2])}")  # don't echo the password
        subprocess.run(["superset", *args], check=True)

    run("db", "upgrade")
    # create-admin prints a message and exits 0 if the user already exists
    run("fab", "create-admin", "--username", ADMIN_USER, "--firstname", "Admin",
        "--lastname", "User", "--email", ADMIN_EMAIL, "--password", ADMIN_PASSWORD)
    run("init")


# ---------------------------------------------------------------------------
# Step 2: REST API objects
# ---------------------------------------------------------------------------
def slug(backend):
    return f"nyc-taxi-{backend['key']}"


def cleanup_previous_run(api, backend):
    """Delete the dashboard, charts and datasets a previous run created."""
    suffix = f" [{backend['label']}]"
    # The RLS rule points at the datasets, so remove it before deleting them
    for rule in api.list_all("rowlevelsecurity"):
        if rule["name"] == RLS_RULE:
            api.delete(f"/api/v1/rowlevelsecurity/{rule['id']}")
    for dash in api.list_all("dashboard"):
        if dash["slug"] == slug(backend):
            api.delete(f"/api/v1/dashboard/{dash['id']}")
    for chart in api.list_all("chart"):
        if chart["slice_name"].endswith(suffix):
            api.delete(f"/api/v1/chart/{chart['id']}")
    for ds in api.list_all("dataset"):
        if ds["database"]["database_name"] == backend["database_name"]:
            api.delete(f"/api/v1/dataset/{ds['id']}")


def upsert_database(api, backend):
    payload = {
        "database_name": backend["database_name"],
        "sqlalchemy_uri": backend["uri"],
        "expose_in_sqllab": True,
        "allow_run_async": True,      # SQL Lab queries go to the Celery worker
        "allow_ctas": False, "allow_cvas": False, "allow_dml": False,
    }
    existing = [d for d in api.list_all("database")
                if d["database_name"] == backend["database_name"]]
    if existing:
        db_id = existing[0]["id"]
        api.put(f"/api/v1/database/{db_id}", payload)
    else:
        db_id = api.post("/api/v1/database/", payload)["id"]
    # Prove the connection works before going further
    api.post("/api/v1/database/test_connection/", {
        "database_name": backend["database_name"], "sqlalchemy_uri": backend["uri"]})
    print(f"  database '{backend['database_name']}' id={db_id} (connection OK)")
    return db_id


def create_dataset(api, db_id, schema, table_name, sql=None):
    payload = {"database": db_id, "schema": schema, "table_name": table_name}
    if sql:
        payload["sql"] = sql
    ds_id = api.post("/api/v1/dataset/", payload)["id"]
    # Superset reads the column list from the database; mark the timestamp
    # columns as temporal so time grains and the date-range filter work.
    ds = api.get(f"/api/v1/dataset/{ds_id}")["result"]
    allowed = {"id", "column_name", "type", "verbose_name", "description", "expression",
               "filterable", "groupby", "is_active", "is_dttm", "python_date_format"}
    columns = []
    for col in ds["columns"]:
        col = {k: v for k, v in col.items() if k in allowed and v is not None}
        col["is_dttm"] = col["column_name"] in ("pickup_datetime", "dropoff_datetime")
        if col["column_name"] in VERBOSE_NAMES:
            col["verbose_name"] = VERBOSE_NAMES[col["column_name"]]
        columns.append(col)
    update = {"columns": columns}
    if any(c["is_dttm"] for c in columns):
        update["main_dttm_col"] = "pickup_datetime"
    if sql:
        existing = [{"id": m["id"], "metric_name": m["metric_name"],
                     "expression": m["expression"]} for m in ds["metrics"]]
        update["metrics"] = existing + METRICS
    api.put(f"/api/v1/dataset/{ds_id}", update)
    print(f"  dataset '{table_name}' id={ds_id}")
    return ds_id


def build_query_context(ds_id, chart):
    """The JSON the chart-data API executes. Mirrors what the UI would send."""
    q = chart["query"]
    query = {
        "columns": q["columns"],
        "metrics": q["metrics"],
        "orderby": q["orderby"],
        "row_limit": q["row_limit"],
        "filters": [{"col": "pickup_datetime", "op": "TEMPORAL_RANGE", "val": "No filter"}],
        "extras": {"having": "", "where": ""},
        "series_columns": [],
        "order_desc": True,
    }
    if "time_grain" in q:
        query["extras"]["time_grain_sqla"] = q["time_grain"]
    return {
        "datasource": {"id": ds_id, "type": "table"},
        "force": False,
        "queries": [query],
        "form_data": chart_params(ds_id, chart),
        "result_format": "json",
        "result_type": "full",
    }


def chart_params(ds_id, chart):
    return {
        "datasource": f"{ds_id}__table",
        "viz_type": chart["viz_type"],
        "adhoc_filters": [TIME_FILTER],
        "granularity_sqla": "pickup_datetime",
        "time_range": "No filter",
        **chart["params"],
    }


def create_charts(api, ds_id, dash_id, backend, charts=CHARTS):
    created = []
    for chart in charts:
        name = f"{chart['name']} [{backend['label']}]"
        res = api.post("/api/v1/chart/", {
            "slice_name": name,
            "viz_type": chart["viz_type"],
            "datasource_id": ds_id,
            "datasource_type": "table",
            "params": json.dumps(chart_params(ds_id, chart)),
            "query_context": json.dumps(build_query_context(ds_id, chart)),
            "dashboards": [dash_id] if dash_id else [],
        })
        created.append({**chart, "id": res["id"], "slice_name": name})
        print(f"  chart id={res['id']:<4} {name}")
    return created


def layout(charts):
    """Build the dashboard grid (position_json): ROOT > GRID > ROW > CHART."""
    pos = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [],
                    "parents": ["ROOT_ID"]},
        "HEADER_ID": {"type": "HEADER", "id": "HEADER_ID", "meta": {"text": "NYC Taxi"}},
    }
    rows = sorted({c["row"] for c in charts})
    for r in rows:
        row_id = f"ROW-{r}"
        pos["GRID_ID"]["children"].append(row_id)
        pos[row_id] = {"type": "ROW", "id": row_id, "children": [],
                       "parents": ["ROOT_ID", "GRID_ID"],
                       "meta": {"background": "BACKGROUND_TRANSPARENT"}}
        for c in [c for c in charts if c["row"] == r]:
            cid = f"CHART-{c['id']}"
            pos[row_id]["children"].append(cid)
            pos[cid] = {"type": "CHART", "id": cid, "children": [],
                        "parents": ["ROOT_ID", "GRID_ID", row_id],
                        "meta": {"chartId": c["id"], "width": c["width"],
                                 "height": 90 if c["viz_type"] == "table" else 50,
                                 "sliceName": c["slice_name"]}}
    return pos


def native_filters(ds_id, chart_ids):
    """Two dashboard-level filters: a date range and a borough picker."""
    common = {
        "type": "NATIVE_FILTER", "cascadeParentIds": [], "chartsInScope": chart_ids,
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
        "description": "",
    }
    return [
        {**common, "id": f"NATIVE_FILTER-{uuid.uuid4().hex[:10]}",
         "name": "Pickup date", "filterType": "filter_time", "targets": [{}],
         "controlValues": {"enableEmptyFilter": False}},
        {**common, "id": f"NATIVE_FILTER-{uuid.uuid4().hex[:10]}",
         "name": "Pickup borough", "filterType": "filter_select",
         "targets": [{"datasetId": ds_id, "column": {"name": "pickup_borough"}}],
         "controlValues": {"multiSelect": True, "enableEmptyFilter": False,
                           "defaultToFirstItem": False, "inverseSelection": False,
                           "searchAllOptions": False}},
    ]


def build_backend(api, backend):
    print(f"\n=== {backend['label']} ===")
    cleanup_previous_run(api, backend)
    db_id = upsert_database(api, backend)

    create_dataset(api, db_id, backend["schema"], "trips")
    create_dataset(api, db_id, backend["schema"], "taxi_zones")
    ds_id = create_dataset(api, db_id, backend["schema"], ENRICHED_DATASET, ENRICHED_SQL)
    backend["db_id"], backend["enriched_ds_id"] = db_id, ds_id

    # Create an empty dashboard first so charts can be attached to it on creation
    dash_id = api.post("/api/v1/dashboard/", {
        "dashboard_title": f"NYC Yellow Taxi - {backend['label']}",
        "slug": slug(backend), "published": True,
    })["id"]
    charts = create_charts(api, ds_id, dash_id, backend)
    chart_ids = [c["id"] for c in charts]

    api.put(f"/api/v1/dashboard/{dash_id}", {
        "position_json": json.dumps(layout(charts)),
        "json_metadata": json.dumps({
            "native_filter_configuration": native_filters(ds_id, chart_ids),
            "color_scheme": "supersetColors",
            "refresh_frequency": 0,
            "cross_filters_enabled": False,
        }),
    })
    print(f"  dashboard id={dash_id}  ->  {os.getenv('PUBLIC_URL', 'http://localhost:8088')}"
          f"/superset/dashboard/{slug(backend)}/")

    # Export as a re-importable ZIP (Dashboards > Import in the UI)
    os.makedirs("dashboards", exist_ok=True)
    zip_path = f"dashboards/{slug(backend)}.zip"
    with open(zip_path, "wb") as f:
        f.write(api.get_raw("/api/v1/dashboard/export/", params={"q": f"!({dash_id})"}).content)
    print(f"  exported {zip_path}")

    # Jinja demo dataset + one chart (kept off the dashboard so the dashboards
    # and the benchmark stay exactly as before)
    jinja_ds = create_dataset(api, db_id, backend["schema"], JINJA_DATASET, JINJA_DATASET_SQL)
    jinja_chart = {"name": "Trips by borough, Jinja filter pushdown",
                   **bar("pickup_borough", "trip_count", rotate_labels=True)}
    backend["jinja_chart_id"] = create_charts(api, jinja_ds, None, backend,
                                              [jinja_chart])[0]["id"]
    return charts


# ---------------------------------------------------------------------------
# Step 3: verification - run every chart query on both backends
# ---------------------------------------------------------------------------
def normalize(rows):
    """Put a result set in a fixed row order so two backends can be compared.

    Row order can legitimately differ (e.g. Postgres sorts NULLs first in
    DESC order, ClickHouse last). Floats are rounded only to build the sort
    key; the values themselves are compared with a tolerance in same_rows().
    """
    def key(row):
        return repr(tuple(round(v, 3) if isinstance(v, float) else v for v in row))
    return sorted((tuple(row.values()) for row in rows), key=key)


def same_rows(a, b):
    """True if two result sets are equal up to row order and float noise.

    Floating-point sums differ in the last digits because the databases add
    numbers in a different order, and that order can change between runs.
    Rounding both sides is not enough: a value that sits on a rounding
    boundary (e.g. 31.7468125 at 6 decimals) can round either way.
    """
    a, b = normalize(a), normalize(b)
    if len(a) != len(b):
        return False
    for ra, rb in zip(a, b):
        if len(ra) != len(rb):
            return False
        for x, y in zip(ra, rb):
            if isinstance(x, float) or isinstance(y, float):
                if x is None or y is None or not math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-9):
                    return False
            elif x != y:
                return False
    return True


def verify(api, built):
    print("\n=== Verifying chart queries through /api/v1/chart/<id>/data ===")
    ok = True
    backends = list(built)
    for i, chart in enumerate(CHARTS):
        results = {}
        for backend in backends:
            chart_id = built[backend][i]["id"]
            results[backend] = api.get(f"/api/v1/chart/{chart_id}/data/",
                                       params={"force": "true"})["result"][0]["data"]
        counts = ", ".join(f"{b}: {len(r)} rows" for b, r in results.items())
        same = same_rows(results[backends[0]], results[backends[1]])
        status = "MATCH" if same else "DIFFERENT"
        print(f"  {chart['name'][:50]:<51} {counts:<40} {status}")
        if not all(results.values()) or not same:
            ok = False
    if not ok:
        raise SystemExit("ERROR: a chart returned no data or the backends disagree")
    total = built[backends[0]][0]["id"]
    value = api.get(f"/api/v1/chart/{total}/data/")["result"][0]["data"][0]["trip_count"]
    print(f"\nAll {len(CHARTS)} charts returned identical data on both backends "
          f"({value:,} trips).")


def verify_async_sqllab(api):
    """Run one SQL Lab query per database in async mode (Celery worker + Redis results)."""
    print("\n=== Verifying async SQL Lab (Celery worker -> Redis results backend) ===")
    for d in api.list_all("database"):
        # A unique comment lets us find this exact query in the query history
        sql = f"SELECT COUNT(*) AS n FROM trips -- bootstrap check {time.time()}"
        api.post("/api/v1/sqllab/execute/", {
            "database_id": d["id"], "sql": sql, "runAsync": True,
            "client_id": f"b{int(time.time() * 1000) % 10**9}"})
        for _ in range(300):  # the worker picks it up; poll for up to 5 minutes
            time.sleep(1)
            history = api.get("/api/v1/query/", params={
                "q": "(order_column:changed_on,order_direction:desc,page_size:20)"})["result"]
            query = next((q for q in history if q["sql"] == sql), None)
            if query and query["status"] in ("success", "failed"):
                break
        if not query or query["status"] != "success":
            raise SystemExit(f"ERROR: async SQL Lab query on {d['database_name']} did not succeed")
        key = api.get(f"/api/v1/query/{query['id']}")["result"]["results_key"]
        rows = api.get("/api/v1/sqllab/results/", params={"q": f"(key:'{key}')"})["data"]
        print(f"  {d['database_name']:<24} status=success  COUNT(*)={rows[0]['n']:,}")


# ---------------------------------------------------------------------------
# Step 4: feature demos
# ---------------------------------------------------------------------------
def direct_count(backend, where):
    """Count trips straight from the database (no Superset) to check the demos."""
    from common import close, connect, run_sql
    conn = connect(backend["label"])
    n = run_sql(backend["label"], conn,
                "SELECT COUNT(*) FROM trips AS t LEFT JOIN taxi_zones AS z "
                f"ON z.location_id = t.pu_location_id WHERE {where}")[0][0]
    close(backend["label"], conn)
    return int(n)


def find_one(api, resource, key, value):
    return next((o for o in api.list_all(resource) if o.get(key) == value), None)


def setup_rls(api):
    """Role + user + RLS rule: the user sees only Queens pickups on both dashboards.

    The user gets Superset's built-in Gamma role (can use dashboards, no data)
    plus our role, which grants access to the two trips_enriched datasets.
    The RLS rule adds `pickup_borough = 'Queens'` to every query that user runs
    on those datasets, and Superset includes it in the cache key.
    """
    print(f"\n=== Row-level security: user '{RLS_USER}' sees only {RLS_BOROUGH} ===")
    # 1. Role with datasource_access on both virtual datasets. Superset names
    #    that permission's resource "[<database>].[<table>](id:<dataset id>)".
    wanted = {f"[{b['database_name']}].[{ENRICHED_DATASET}](id:{b['enriched_ds_id']})"
              for b in BACKENDS}
    perm_ids = [p["id"] for p in api.list_all("security/permissions-resources")
                if p["permission"]["name"] == "datasource_access"
                and p["view_menu"]["name"] in wanted]
    if len(perm_ids) != len(wanted):
        raise SystemExit(f"ERROR: found {len(perm_ids)} of {len(wanted)} dataset permissions")
    role = find_one(api, "security/roles", "name", RLS_ROLE)
    role_id = role["id"] if role else api.post("/api/v1/security/roles/", {"name": RLS_ROLE})["id"]
    api.post(f"/api/v1/security/roles/{role_id}/permissions",
             {"permission_view_menu_ids": perm_ids})
    gamma_id = find_one(api, "security/roles", "name", "Gamma")["id"]

    # 2. User (recreated so the password always matches .env)
    old = find_one(api, "security/users", "username", RLS_USER)
    if old:
        api.delete(f"/api/v1/security/users/{old['id']}")
    api.post("/api/v1/security/users/", {
        "username": RLS_USER, "first_name": "Queens", "last_name": "Analyst",
        "email": f"{RLS_USER}@example.com", "active": True, "password": RLS_PASSWORD,
        "roles": [gamma_id, role_id]})

    # 3. RLS rule on both datasets
    old = find_one(api, "rowlevelsecurity", "name", RLS_RULE)
    if old:
        api.delete(f"/api/v1/rowlevelsecurity/{old['id']}")
    api.post("/api/v1/rowlevelsecurity/", {
        "name": RLS_RULE, "filter_type": "Regular", "group_key": "borough",
        "tables": [b["enriched_ds_id"] for b in BACKENDS], "roles": [role_id],
        "clause": f"pickup_borough = '{RLS_BOROUGH}'",
        "description": "Demo: members of this role only see trips picked up in Queens"})
    print(f"  role '{RLS_ROLE}' id={role_id}, user '{RLS_USER}', rule '{RLS_RULE}'")


def verify_rls(api, built):
    """Log in as the RLS user: 'Total trips' must equal a direct Queens count."""
    user = SupersetClient()
    user.login(RLS_USER, RLS_PASSWORD)
    for backend in BACKENDS:
        chart_id = built[backend["label"]][0]["id"]  # "Total trips"
        seen = user.get(f"/api/v1/chart/{chart_id}/data/",
                        params={"force": "true"})["result"][0]["data"][0]["trip_count"]
        admin = api.get(f"/api/v1/chart/{chart_id}/data/")["result"][0]["data"][0]["trip_count"]
        expected = direct_count(backend, f"z.borough = '{RLS_BOROUGH}'")
        status = "OK" if seen == expected else "MISMATCH"
        print(f"  {backend['label']:<11} admin sees {admin:>12,}   {RLS_USER} sees {seen:>12,}"
              f"   direct SQL {expected:>12,}   {status}")
        if seen != expected:
            raise SystemExit("ERROR: row-level security did not filter as expected")


def setup_and_verify_jinja(api):
    print("\n=== Jinja templating ===")
    old = [q for q in api.list_all("saved_query") if q["label"] == JINJA_SAVED_QUERY]
    for q in old:
        api.delete(f"/api/v1/saved_query/{q['id']}")
    for backend in BACKENDS:
        api.post("/api/v1/saved_query/", {
            "db_id": backend["db_id"], "schema": backend["schema"],
            "label": JINJA_SAVED_QUERY, "sql": JINJA_SAVED_SQL,
            "template_parameters": json.dumps(JINJA_PARAMS),
            "description": "Jinja demo: {{ borough }} parameter and current_username()"})

        # a. Run the saved query's SQL synchronously with the template parameter
        res = api.post("/api/v1/sqllab/execute/", {
            "database_id": backend["db_id"], "schema": backend["schema"],
            "sql": JINJA_SAVED_SQL, "runAsync": False, "queryLimit": 1000,
            "client_id": uuid.uuid4().hex[:10], "templateParams": json.dumps(JINJA_PARAMS)})
        got = res["data"][0]["trips"]
        expected = direct_count(backend, f"z.borough = '{JINJA_PARAMS['borough']}'")
        status = "OK" if got == expected else "MISMATCH"
        print(f"  {backend['label']:<11} saved query, borough={JINJA_PARAMS['borough']}: "
              f"{got:,} trips (direct SQL {expected:,}) {status}")
        if got != expected:
            raise SystemExit("ERROR: Jinja-templated SQL Lab query returned the wrong count")

        # b. Filter pushdown: with a borough filter on the chart, the rendered
        #    SQL should contain the WHERE inside the dataset's own subquery.
        from common import chart_query_context
        qc = chart_query_context(api, backend["jinja_chart_id"])
        qc["queries"][0]["filters"].append(
            {"col": "pickup_borough", "op": "IN", "val": [JINJA_PARAMS["borough"]]})
        qc["form_data"]["adhoc_filters"] = qc["form_data"].get("adhoc_filters", []) + [{
            "clause": "WHERE", "subject": "pickup_borough", "operator": "IN",
            "comparator": [JINJA_PARAMS["borough"]], "expressionType": "SIMPLE"}]
        qc["result_type"] = "query"
        sql = api.post("/api/v1/chart/data", qc)["result"][0]["query"]
        pushed = f"z.borough IN ('{JINJA_PARAMS['borough']}')" in sql
        print(f"  {backend['label']:<11} filter_values() pushdown into dataset SQL: "
              + ("OK" if pushed else "NOT SEEN (check the chart in Explore: "
                 "'View query' with a borough filter)"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init-only", action="store_true",
                        help="only run step 1 (used by the superset-init container)")
    args = parser.parse_args()

    print("Step 1: superset db upgrade / create admin / init")
    init_superset()
    if args.init_only:
        return

    print("\nStep 2: building databases, datasets, charts and dashboards via the REST API")
    api = SupersetClient()
    api.wait_until_healthy()
    api.login(ADMIN_USER, ADMIN_PASSWORD)
    built = {b["label"]: build_backend(api, b) for b in BACKENDS}

    verify(api, built)
    verify_async_sqllab(api)

    print("\nStep 4: feature demos")
    setup_rls(api)
    verify_rls(api, built)
    setup_and_verify_jinja(api)
    print("\nDone. Open http://localhost:8088 and log in as "
          f"'{ADMIN_USER}' to see the dashboards, or as '{RLS_USER}' "
          f"to see them filtered to {RLS_BOROUGH}.")


if __name__ == "__main__":
    main()

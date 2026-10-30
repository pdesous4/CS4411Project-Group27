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

Re-running is safe: objects created by a previous run are deleted and rebuilt.
"""
import argparse
import json
import os
import subprocess
import time
import uuid

from superset_api import SupersetClient

ADMIN_USER = os.environ["SUPERSET_ADMIN_USER"]
ADMIN_PASSWORD = os.environ["SUPERSET_ADMIN_PASSWORD"]
ADMIN_EMAIL = os.environ.get("SUPERSET_ADMIN_EMAIL", "admin@example.com")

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


def create_charts(api, ds_id, dash_id, backend):
    created = []
    for chart in CHARTS:
        name = f"{chart['name']} [{backend['label']}]"
        res = api.post("/api/v1/chart/", {
            "slice_name": name,
            "viz_type": chart["viz_type"],
            "datasource_id": ds_id,
            "datasource_type": "table",
            "params": json.dumps(chart_params(ds_id, chart)),
            "query_context": json.dumps(build_query_context(ds_id, chart)),
            "dashboards": [dash_id],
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
    return charts


# ---------------------------------------------------------------------------
# Step 3: verification - run every chart query on both backends
# ---------------------------------------------------------------------------
def normalize(rows):
    """Make two result sets comparable: same row order, floats rounded.

    Row order can legitimately differ (e.g. Postgres sorts NULLs first in
    DESC order, ClickHouse last), and floating-point sums can differ in the
    last digits because the databases add numbers in a different order.
    """
    def clean(v):
        return round(v, 6) if isinstance(v, float) else v
    return sorted((tuple(clean(v) for v in row.values()) for row in rows), key=repr)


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
        same = normalize(results[backends[0]]) == normalize(results[backends[1]])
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
    print("\nDone. Open http://localhost:8088 and log in as "
          f"'{ADMIN_USER}' to see the dashboards.")


if __name__ == "__main__":
    main()

"""
Download NYC Yellow Taxi trip data and load it into PostgreSQL AND ClickHouse.

Run it inside the `tools` container, which has every dependency:

    docker compose run --rm tools python scripts/load_data.py
    MONTHS=12 docker compose run --rm tools python scripts/load_data.py

Settings (environment variables, defaults in .env):
    START_MONTH  first month to load, YYYY-MM          (default 2025-01)
    MONTHS       number of consecutive months to load  (default 1)

What it does:
    1. Downloads the monthly Parquet files and the zone lookup CSV into ./data
       (files already downloaded are reused).
    2. (Re)creates the `taxi_zones` and `trips` tables in both databases.
       The script is a full reload: old data is dropped every time.
    3. Reads each Parquet file in batches, cleans/renames columns, and inserts
       the same rows into both databases.
    4. Builds the Postgres indexes, optimizes the ClickHouse table, and prints
       row counts for both so you can check they match.
"""
import datetime as dt
import io
import os
import sys
import time
import urllib.request

import clickhouse_connect
import psycopg2
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

# Official NYC TLC download locations (linked from
# https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
TRIP_URL = "https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_{ym}.parquet"
ZONE_URL = "https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv"

DATA_DIR = "data"
BATCH_ROWS = 500_000  # rows read from Parquet and inserted at a time

# ---------------------------------------------------------------------------
# Target schema. One list drives both databases and the Arrow cleaning step:
#   (our column name, source column in the Parquet file, Arrow type, Postgres type, ClickHouse type)
# Source names are matched case-insensitively because TLC has changed the
# capitalization over the years (e.g. "Airport_fee" vs "airport_fee").
# Columns missing from older files (cbd_congestion_fee started in 2025) are filled with NULL.
# ---------------------------------------------------------------------------
COLUMNS = [
    ("vendor_id",             "vendorid",              pa.int16(),         "SMALLINT",         "Int16"),
    ("pickup_datetime",       "tpep_pickup_datetime",  pa.timestamp("us"), "TIMESTAMP NOT NULL", "DateTime"),
    ("dropoff_datetime",      "tpep_dropoff_datetime", pa.timestamp("us"), "TIMESTAMP",        "DateTime"),
    ("passenger_count",       "passenger_count",       pa.int16(),         "SMALLINT",         "Nullable(Int16)"),
    ("trip_distance",         "trip_distance",         pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("ratecode_id",           "ratecodeid",            pa.int16(),         "SMALLINT",         "Nullable(Int16)"),
    ("store_and_fwd_flag",    "store_and_fwd_flag",    pa.string(),        "CHAR(1)",          "Nullable(FixedString(1))"),
    ("pu_location_id",        "pulocationid",          pa.int16(),         "SMALLINT",         "Int16"),
    ("do_location_id",        "dolocationid",          pa.int16(),         "SMALLINT",         "Int16"),
    ("payment_type",          "payment_type",          pa.int16(),         "SMALLINT",         "Int16"),
    ("fare_amount",           "fare_amount",           pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("extra",                 "extra",                 pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("mta_tax",               "mta_tax",               pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("tip_amount",            "tip_amount",            pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("tolls_amount",          "tolls_amount",          pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("improvement_surcharge", "improvement_surcharge", pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("total_amount",          "total_amount",          pa.float64(),       "DOUBLE PRECISION", "Float64"),
    ("congestion_surcharge",  "congestion_surcharge",  pa.float64(),       "DOUBLE PRECISION", "Nullable(Float64)"),
    ("airport_fee",           "airport_fee",           pa.float64(),       "DOUBLE PRECISION", "Nullable(Float64)"),
    ("cbd_congestion_fee",    "cbd_congestion_fee",    pa.float64(),       "DOUBLE PRECISION", "Nullable(Float64)"),
]
COLUMN_NAMES = [c[0] for c in COLUMNS]
ARROW_SCHEMA = pa.schema([(c[0], c[2]) for c in COLUMNS])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def months_to_load():
    """Return ["2025-01", "2025-02", ...] based on START_MONTH and MONTHS."""
    start = dt.datetime.strptime(os.getenv("START_MONTH", "2025-01"), "%Y-%m")
    n = int(os.getenv("MONTHS", "1"))
    out = []
    year, month = start.year, start.month
    for _ in range(n):
        out.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return out


def download(url, path):
    """Download url to path unless the file is already there."""
    if os.path.exists(path) and os.path.getsize(path) > 0:
        print(f"  cached   {path}")
        return
    print(f"  download {url}")
    tmp = path + ".part"
    with urllib.request.urlopen(url) as resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 20):
            f.write(chunk)
    os.replace(tmp, path)  # only rename once complete, so a crash never leaves a half file


def clean_batch(batch, month_start, month_end):
    """Rename/cast one Arrow batch to our schema and drop out-of-month rows.

    TLC files contain a handful of rows whose pickup time is outside the
    file's month (clock errors, e.g. 2008 or 2099). We keep only rows whose
    pickup falls inside the month the file is for.
    """
    by_lower = {name.lower(): name for name in batch.schema.names}
    arrays = []
    for name, source, arrow_type, _, _ in COLUMNS:
        if source in by_lower:
            arrays.append(pc.cast(batch.column(by_lower[source]), arrow_type, safe=False))
        else:
            arrays.append(pa.nulls(batch.num_rows, arrow_type))
    table = pa.Table.from_arrays(arrays, schema=ARROW_SCHEMA)

    pickup = table["pickup_datetime"]
    in_month = pc.and_(
        pc.greater_equal(pickup, pa.scalar(month_start, pa.timestamp("us"))),
        pc.less(pickup, pa.scalar(month_end, pa.timestamp("us"))),
    )
    return table.filter(in_month)


def pg_copy(pg_cur, table_name, arrow_table, columns):
    """Bulk-load an Arrow table into Postgres with COPY (much faster than INSERT)."""
    buf = io.BytesIO()
    pacsv.write_csv(arrow_table, buf, pacsv.WriteOptions(include_header=False))
    buf.seek(0)
    pg_cur.copy_expert(
        f"COPY {table_name} ({', '.join(columns)}) FROM STDIN WITH (FORMAT csv)", buf
    )


# ---------------------------------------------------------------------------
# Database connections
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


# ---------------------------------------------------------------------------
# Schema creation
# ---------------------------------------------------------------------------
def create_postgres_schema(cur):
    cur.execute("DROP TABLE IF EXISTS trips")
    cur.execute("DROP TABLE IF EXISTS taxi_zones")
    cur.execute("""
        CREATE TABLE taxi_zones (
            location_id  SMALLINT PRIMARY KEY,
            borough      TEXT,
            zone         TEXT,
            service_zone TEXT
        )""")
    cols = ",\n  ".join(f"{name} {pg_type}" for name, _, _, pg_type, _ in COLUMNS)
    # Indexes are created AFTER loading (see create_postgres_indexes): building
    # them once at the end is much faster than updating them on every insert.
    cur.execute(f"CREATE TABLE trips (\n  {cols}\n)")


def create_postgres_indexes(cur):
    print("  building Postgres indexes (pickup_datetime, pu_location_id, do_location_id)...")
    cur.execute("CREATE INDEX idx_trips_pickup_datetime ON trips (pickup_datetime)")
    cur.execute("CREATE INDEX idx_trips_pu_location ON trips (pu_location_id)")
    cur.execute("CREATE INDEX idx_trips_do_location ON trips (do_location_id)")
    # Refresh planner statistics and the visibility map (enables index-only scans)
    cur.execute("VACUUM ANALYZE trips")
    cur.execute("VACUUM ANALYZE taxi_zones")


def create_clickhouse_schema(ch):
    ch.command("DROP TABLE IF EXISTS trips")
    ch.command("DROP TABLE IF EXISTS taxi_zones")
    ch.command("""
        CREATE TABLE taxi_zones (
            location_id  Int16,
            borough      String,
            zone         String,
            service_zone String
        ) ENGINE = MergeTree ORDER BY location_id""")
    cols = ",\n  ".join(f"{name} {ch_type}" for name, _, _, _, ch_type in COLUMNS)
    # MergeTree stores rows sorted by the ORDER BY key, so date-range filters only
    # read the relevant blocks. Monthly partitions make it cheap to drop/reload a month.
    ch.command(f"""
        CREATE TABLE trips (
          {cols}
        ) ENGINE = MergeTree
        PARTITION BY toYYYYMM(pickup_datetime)
        ORDER BY pickup_datetime""")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def load_zones(pg_cur, ch):
    path = os.path.join(DATA_DIR, "taxi_zone_lookup.csv")
    download(ZONE_URL, path)
    zones = pacsv.read_csv(path)
    zones = pa.table({
        "location_id": pc.cast(zones["LocationID"], pa.int16()),
        "borough": pc.fill_null(zones["Borough"], "Unknown"),
        "zone": pc.fill_null(zones["Zone"], "Unknown"),
        "service_zone": pc.fill_null(zones["service_zone"], "Unknown"),
    })
    pg_copy(pg_cur, "taxi_zones", zones, zones.column_names)
    ch.insert_arrow("taxi_zones", zones)
    print(f"  loaded {zones.num_rows} zones")


def load_month(ym, pg_cur, ch):
    path = os.path.join(DATA_DIR, f"yellow_tripdata_{ym}.parquet")
    download(TRIP_URL.format(ym=ym), path)

    month_start = dt.datetime.strptime(ym, "%Y-%m")
    month_end = (month_start + dt.timedelta(days=32)).replace(day=1)

    parquet = pq.ParquetFile(path)
    kept = dropped = 0
    t0 = time.time()
    for batch in parquet.iter_batches(batch_size=BATCH_ROWS):
        table = clean_batch(batch, month_start, month_end)
        dropped += batch.num_rows - table.num_rows
        pg_copy(pg_cur, "trips", table, COLUMN_NAMES)
        ch.insert_arrow("trips", table)
        kept += table.num_rows
        print(f"    {ym}: {kept:,} rows loaded", end="\r", flush=True)
    print(f"    {ym}: {kept:,} rows loaded, {dropped:,} out-of-month rows dropped "
          f"({time.time() - t0:.0f}s)")
    return kept


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    months = months_to_load()
    print(f"Loading {len(months)} month(s): {months[0]} .. {months[-1]}")

    pg = connect_postgres()
    pg_cur = pg.cursor()
    ch = connect_clickhouse()

    print("Creating schemas (existing tables are dropped)...")
    create_postgres_schema(pg_cur)
    create_clickhouse_schema(ch)

    print("Loading taxi zones...")
    load_zones(pg_cur, ch)

    print("Loading trips...")
    expected = 0
    for ym in months:
        expected += load_month(ym, pg_cur, ch)

    print("Finishing up...")
    create_postgres_indexes(pg_cur)
    print("  merging ClickHouse parts (OPTIMIZE TABLE ... FINAL)...")
    ch.command("OPTIMIZE TABLE trips FINAL")

    # --- Verify: both databases must contain exactly the same number of rows
    pg_cur.execute("SELECT COUNT(*) FROM trips")
    pg_trips = pg_cur.fetchone()[0]
    pg_cur.execute("SELECT COUNT(*) FROM taxi_zones")
    pg_zones = pg_cur.fetchone()[0]
    ch_trips = ch.command("SELECT count() FROM trips")
    ch_zones = ch.command("SELECT count() FROM taxi_zones")

    print()
    print("Row counts")
    print(f"  {'table':<12}{'PostgreSQL':>14}{'ClickHouse':>14}")
    print(f"  {'trips':<12}{pg_trips:>14,}{ch_trips:>14,}")
    print(f"  {'taxi_zones':<12}{pg_zones:>14,}{ch_zones:>14,}")

    if pg_trips == ch_trips == expected and pg_zones == ch_zones:
        print("OK: both databases contain the same data.")
    else:
        print("ERROR: row counts differ!")
        sys.exit(1)


if __name__ == "__main__":
    main()

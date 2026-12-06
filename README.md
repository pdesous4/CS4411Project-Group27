# NYC Taxi on Apache Superset: PostgreSQL vs ClickHouse

A reproducible COMPSCI 4411 case study. One `docker compose up` plus two
commands gives you:

1. **Apache Superset 6.1.0** with **Redis** caching and **Celery** async workers
2. The **NYC TLC Yellow Taxi** trip records (+ taxi zone lookup) loaded into
   **PostgreSQL 16** (row store, baseline) and **ClickHouse 26.8** (column store)
3. Both databases registered as Superset connections
4. Two identical dashboards (8 charts + 2 native filters), one per backend,
   built entirely through Superset's REST API and exported as ZIPs
5. A benchmark that times every chart on both backends with and without the cache

---

## Contents

- [Prerequisites](#prerequisites)
- [Quick start (exact commands)](#quick-start)
- [Step-by-step with expected output](#step-by-step-with-expected-output)
- [Changing the data size](#changing-the-data-size)
- [Running the benchmark](#running-the-benchmark)
- [Experiments: what Superset adds](#experiments-what-superset-adds)
- [Feature demos: row-level security and Jinja](#feature-demos-row-level-security-and-jinja)
- [What's on the dashboard](#whats-on-the-dashboard)
- [Using one dashboard with the other backend (swap step)](#swapping-a-dashboard-to-the-other-backend)
- [Re-importing the exported dashboards](#re-importing-the-exported-dashboards)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)
- [Versions](#versions)

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Docker Engine 24+ with Compose v2 | Tested with Docker Desktop 27.5.1 / Compose v2.32.4 |
| **8 GB RAM for Docker** (16 GB recommended for 12 months) | Docker Desktop → Settings → Resources |
| ~3 GB disk for 1 month, ~15 GB for 12 months | images + downloads + both databases |
| Internet access | to pull images and download the TLC files |
| `bash`, `openssl` (optional) | to generate a secret key |

**Windows:** run everything from a WSL2 terminal (Ubuntu). In Docker Desktop
enable *Settings → Resources → WSL Integration →* your distro, then *Apply & Restart*.
Check with `docker version` inside WSL.

**macOS:** use the default Terminal (zsh or bash). Start Docker Desktop first
(whale icon in the menu bar) and check its memory limit under *Settings → Resources*:
Docker Desktop's default is often below the 8 GB listed above. On an 8 GB Mac,
stick to 1 month of data. The commands below work unchanged on macOS (BSD `sed`)
and Linux (GNU `sed`).

Nothing else (Python, database clients...) needs to be installed on your
machine: all scripts run inside a container.

---

## Quick start

```bash
git clone https://github.com/pdesous4/CS4411Project-Group27.git && cd CS4411Project-Group27

# 1. configuration: copy the template and put a random SUPERSET_SECRET_KEY in it
#    (-i.bak works on both GNU and BSD/macOS sed; the backup is deleted right after)
cp .env.example .env
sed -i.bak "s|^SUPERSET_SECRET_KEY=.*|SUPERSET_SECRET_KEY=$(openssl rand -base64 42)|" .env && rm .env.bak

# (optional) check Docker, its memory, free disk, ports and .env before starting
bash scripts/preflight.sh

# 2. start the stack (first run builds the image: ~2 min; then ~80 s to become healthy)
docker compose up -d --build --wait

# 3. download + load the taxi data into both databases (1 month: ~2 min)
docker compose run --rm tools python scripts/load_data.py

# 4. register DBs, create datasets, charts, dashboards; export ZIPs; verify
docker compose run --rm tools python scripts/bootstrap.py

# 5. (optional) benchmark
docker compose run --rm tools python scripts/benchmark.py
```

Open **http://localhost:8088**, log in with `admin` / `admin` (from `.env`), and go to
*Dashboards*:

- `NYC Yellow Taxi - PostgreSQL` → http://localhost:8088/superset/dashboard/nyc-taxi-postgres/
- `NYC Yellow Taxi - ClickHouse` → http://localhost:8088/superset/dashboard/nyc-taxi-clickhouse/

To stop: `docker compose down` (keeps data). To wipe everything: `docker compose down -v`.

---

## Step-by-step with expected output

### Step 2: `docker compose up -d --build --wait`

The first run builds `cs4411/superset:6.1.0-taxi` (official image + DB drivers)
and pulls Redis, Postgres and ClickHouse. It ends with (the `cs4411proj-` prefix
is the Compose project name, taken from the folder name, so a fresh clone shows
`cs4411project-group27-` instead):

```
 Container cs4411proj-superset-init-1     Exited
 Container cs4411proj-superset-1          Healthy
 Container cs4411proj-superset-worker-1   Healthy
 Container cs4411proj-superset-beat-1     Healthy
```

`superset-init` is a one-shot container that runs `superset db upgrade`, creates the
admin user and runs `superset init`; it is *supposed* to exit (code 0). Check:

```bash
docker compose ps -a
```
```
SERVICE           STATUS
redis             Up (healthy)
superset          Up (healthy)
superset-beat     Up (healthy)
superset-db       Up (healthy)
superset-init     Exited (0)
superset-worker   Up (healthy)
taxi-clickhouse   Up (healthy)
taxi-postgres     Up (healthy)
```

### Step 3: `docker compose run --rm tools python scripts/load_data.py`

```
Loading 1 month(s): 2025-01 .. 2025-01
Creating schemas (existing tables are dropped)...
Loading taxi zones...
  download https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv
  loaded 265 zones
Loading trips...
  download https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2025-01.parquet
    2025-01: 3,475,204 rows loaded, 22 out-of-month rows dropped (34s)
Finishing up...
  building Postgres indexes (pickup_datetime, pu_location_id, do_location_id)...
  merging ClickHouse parts (OPTIMIZE TABLE ... FINAL)...

Row counts
  table           PostgreSQL    ClickHouse
  trips            3,475,204     3,475,204
  taxi_zones             265           265
OK: both databases contain the same data.
```

Downloads are cached in `./data/`; re-running reuses them and fully reloads both
databases (tables are dropped and recreated).

**Schemas created** (identical columns in both):

| | PostgreSQL | ClickHouse |
|---|---|---|
| `trips` | heap table; B-tree indexes on `pickup_datetime`, `pu_location_id`, `do_location_id` | `MergeTree`, `PARTITION BY toYYYYMM(pickup_datetime)`, `ORDER BY pickup_datetime` |
| `taxi_zones` | `location_id` primary key | `MergeTree ORDER BY location_id` |

See `COLUMNS` in [`scripts/load_data.py`](scripts/load_data.py) for column types.

### Step 4: `docker compose run --rm tools python scripts/bootstrap.py`

```
Step 1: superset db upgrade / create admin / init
Step 2: building databases, datasets, charts and dashboards via the REST API
=== PostgreSQL ===
  database 'NYC Taxi (PostgreSQL)' id=1 (connection OK)
  dataset 'trips' id=1
  dataset 'taxi_zones' id=2
  dataset 'trips_enriched' id=3
  chart id=1    Total trips [PostgreSQL]
  ...
  chart id=8    Trips by pickup zone [PostgreSQL]
  dashboard id=1  ->  http://localhost:8088/superset/dashboard/nyc-taxi-postgres/
  exported dashboards/nyc-taxi-postgres.zip
=== ClickHouse ===
  ... (same for ClickHouse)

=== Verifying chart queries through /api/v1/chart/<id>/data ===
  Total trips                                         PostgreSQL: 1 rows, ClickHouse: 1 rows   MATCH
  Trips per day                                       PostgreSQL: 31 rows, ClickHouse: 31 rows MATCH
  Trips by hour of day                                PostgreSQL: 24 rows, ClickHouse: 24 rows MATCH
  Trip distance distribution (1-mile bins, 30 = 30+)  PostgreSQL: 31 rows, ClickHouse: 31 rows MATCH
  Average fare by pickup borough                      PostgreSQL: 8 rows, ClickHouse: 8 rows   MATCH
  Tip % by payment type                               PostgreSQL: 6 rows, ClickHouse: 6 rows   MATCH
  Top 10 pickup zones                                 PostgreSQL: 10 rows, ClickHouse: 10 rows MATCH
  Trips by pickup zone                                PostgreSQL: 260 rows, ClickHouse: 260 rows MATCH

All 8 charts returned identical data on both backends (3,475,204 trips).

=== Verifying async SQL Lab (Celery worker -> Redis results backend) ===
  NYC Taxi (PostgreSQL)    status=success  COUNT(*)=3,475,204
  NYC Taxi (ClickHouse)    status=success  COUNT(*)=3,475,204
```

The verification runs every chart's query on both backends (cache bypassed) and
compares the full result sets, then runs one SQL Lab query per database in async
mode to prove the Celery worker and the Redis results backend work. IDs may differ on re-runs: bootstrap deletes and
rebuilds its own objects each time, so it is safe to run again.

---

## Changing the data size

Two settings in `.env` (or on the command line) control what is loaded:

| Variable | Default | Meaning |
|---|---|---|
| `START_MONTH` | `2025-01` | first month (YYYY-MM) |
| `MONTHS` | `1` | number of consecutive months |

```bash
# full year 2025 (48.7M rows, ~10 min to load)
MONTHS=12 docker compose run --rm tools python scripts/load_data.py

# a different window, e.g. 3 months starting March 2024
START_MONTH=2024-03 MONTHS=3 docker compose run --rm tools python scripts/load_data.py
```

You do **not** need to re-run `bootstrap.py` after changing the data: the
datasets and charts query the same table names. Superset's cache may still hold
results for the old data for up to 24 h, so either use the dashboard's
*Refresh dashboard* menu item, run the benchmark (its cold runs refresh the
cache), or flush it:

```bash
docker compose exec redis redis-cli -n 2 FLUSHDB    # DB 2 = Superset caches
```

Available months are listed on the
[TLC Trip Record Data page](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
(files are published with a ~2 month delay).

---

## Running the benchmark

```bash
docker compose run --rm tools python scripts/benchmark.py              # 5 reps (default)
docker compose run --rm tools python scripts/benchmark.py --reps 10
docker compose run --rm tools python scripts/benchmark.py --label test   # custom label
```

For every chart on each dashboard the script:

1. runs one **untimed warm-up** query (opens connections, pulls data into the DB's memory),
2. **cold** × N: `GET /api/v1/chart/<id>/data/?force=true`, which skips Superset's Redis
   cache, so the SQL goes to the database every time,
3. **warm** × N: the same request without `force`, answered from Redis
   (the script checks the response's `is_cached` flag and warns if it is wrong).

Output in `results/`:

| File | Content |
|---|---|
| `benchmark_<label>_<timestamp>.csv` | one row per request: `label, timestamp, backend, chart, chart_id, mode, rep, ms, is_cached, rowcount, total_trips` |
| `summary_<label>_<timestamp>.csv` | per chart/backend/mode: `reps, median_ms, mean_ms, min_ms, max_ms` |

`label` defaults to `months<N>`, where N is the number of months actually loaded, so runs at different data sizes are easy to
tell apart when you combine CSVs.

Example console output (1 month, 3.48M trips, the run in `results/`):

```
  Trips per day                                 PostgreSQL  cold   1493.2 ms   warm   112.8 ms
  Trips per day                                 ClickHouse  cold    245.0 ms   warm   107.8 ms
  ...
Sum of median cold times (≈ loading the whole dashboard uncached):
  PostgreSQL     7036.6 ms   (3,475,204 trips)
  ClickHouse     2409.0 ms   (3,475,204 trips)
```

### Results from our run

Median **cold** (cache bypassed) time in ms, 10 reps (`run_experiments.sh <N> --reps 10`),
on a 16-thread / 16 GB WSL2 laptop (Intel i9-10885H). The dashboard totals sum
individual chart medians. Experiment E5 measures concurrent dashboard loads. Source: `results/summary_months{1,3,12}_20261202_*.csv`,
the same files `make_figures.py` uses for the report's PostgreSQL/ClickHouse speedup
figure (the report's scaling section uses E1's direct-SQL times, so its numbers differ slightly).

To regenerate this table and the report's figures and LaTeX tables from the exact
December runs, use `--published`. This works from the committed result files without
starting Docker or rerunning any benchmarks.

```bash
python3 analysis/results_table.py --published   # add --mode warm for cached requests
python3 -m venv .venv
.venv/bin/python -m pip install -r analysis/requirements.txt
.venv/bin/python analysis/make_figures.py --published
```

The report figures and LaTeX tables are written to `docs-and-reports/final-report/figures/`.
Omit `--published` to analyze the newest local results for each experiment and data size.

| Chart | PG 1 mo | CH 1 mo | PG 3 mo | CH 3 mo | PG 12 mo | CH 12 mo | PG/CH @12 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Total trips | 432 | 354 | 469 | 267 | 1,101 | 316 | 3.5× |
| Trips per day | 1,957 | 305 | 3,293 | 305 | 7,504 | 396 | 18.9× |
| Trips by hour of day | 2,704 | 344 | 6,274 | 295 | 11,467 | 414 | 27.7× |
| Trip distance distribution (1-mile bins, 30 = 30+) | 702 | 317 | 1,140 | 303 | 3,767 | 437 | 8.6× |
| Average fare by pickup borough | 943 | 488 | 1,784 | 373 | 6,360 | 675 | 9.4× |
| Tip % by payment type | 835 | 568 | 1,644 | 374 | 5,566 | 778 | 7.2× |
| Top 10 pickup zones | 902 | 409 | 1,290 | 384 | 4,418 | 791 | 5.6× |
| Trips by pickup zone | 1,285 | 458 | 2,477 | 508 | 8,969 | 1,272 | 7.0× |
| **Whole dashboard (sum)** | **9,762** | **3,242** | **18,371** | **2,810** | **49,152** | **5,079** | **9.7×** |

1 month = 3,475,204 trips; 3 months = 11,197,940; 12 months = 48,722,388 trips
(14× more rows than 1 month). Going from 1 to 12 months, the whole dashboard got
~5.0× slower on Postgres and ~1.6× slower on ClickHouse. **Warm** (cached) requests
took 105-240 ms on both backends at every size, since the database isn't contacted.

An earlier 5-rep run from October (`results/summary_months{1,12}_20261030_*.csv`)
shows the same pattern (9.0× whole-dashboard gap at 12 months instead of 9.7×).

### Interpreting the results

* Times are **end-to-end through Superset** (HTTP + permission checks + SQL
  generation + DB execution + serialization), measured by the client. The
  warm (cached) numbers (~110 ms) are effectively Superset's fixed overhead;
  subtract them to estimate time spent in the database.
* **"Cold" means Superset's cache is bypassed.** PostgreSQL shared buffers,
  ClickHouse caches and the OS page cache can still be warm after the warm-up query.
* **Fairness notes.** Postgres was given more memory than its tiny defaults
  (`shared_buffers=2GB`, `work_mem=64MB`, 4 parallel workers; see
  `docker-compose.yml`), since ClickHouse uses available memory by default.
  Neither container has CPU/memory limits; both run on the same host.
* Postgres can skip the zone join for charts that don't use zone columns
  (*join elimination*: `LEFT JOIN` on a primary key with no columns used);
  ClickHouse always performs it. That is part of what is being compared.

---

## Experiments: what Superset adds

The benchmark above compares backends. These scripts measure **Superset itself**:
its overhead on top of the database, its cache, its Celery async path, and the
SQL it generates. Each script writes CSVs to `results/` plus an
`env_<script>_<label>_<timestamp>.json` with the machine, software versions,
Postgres settings and table sizes.

| # | Script | Question | Main output |
|---|---|---|---|
| E1 | `direct_sql.py` | How much time does Superset add to each chart? Same SQL timed through the chart-data API vs. directly through the same driver (persistent connection and new connection per query) | `direct_summary_*.csv`: `overhead_ms`, `overhead_pct_of_api` |
| E2 | `benchmark.py` | What does the Redis cache save? (cold vs. warm) | `summary_*.csv` |
| E3 | `bench_sqllab.py` | What does async execution through Celery cost compared with sync? | `sqllab_summary_*.csv`: sync vs. async, submit/queue/exec times |
| E4 | `explain.py` | What SQL does Superset generate for each backend, and how does each DB run it? | `results/sql/<label>/*.sql` + `.diff`, `results/plans/<label>/`, `explain_*.csv` |
| E5 | `bench_concurrency.py` | How do latency and throughput change with 1–8 simultaneous users? Superset (cold, cached) vs. direct SQL | `concurrency_summary_*.csv` |

**Data sizes tested:** S = 1 month (2025-01, 3,475,204 rows), M = 3 months
(2025-01 to 2025-03), L = 12 months (2025, 48,722,388 rows).

Run everything for one size (loads the data first, ~10 min load for 12 months):

```bash
bash scripts/run_experiments.sh 1
bash scripts/run_experiments.sh 3
bash scripts/run_experiments.sh 12
bash scripts/run_experiments.sh 12 --reps 10    # cache, direct SQL and SQL Lab repetitions
```

Or run one script at a time, e.g.

```bash
docker compose run --rm tools python scripts/direct_sql.py --reps 5
docker compose run --rm tools python scripts/bench_concurrency.py --users 1 2 4 8 16 --loads 3
bash scripts/host_info.sh       # Docker/Compose versions (not visible inside containers)
```

Notes:
* The runner reuses data when the loaded start month and date range match the request.
  A different window reloads both databases, so finish one experiment run before starting another.
* `bench_concurrency.py --modes direct` opens `users × parallel` DB connections;
  keep it under Postgres' `max_connections` (100).
* E3 polls the query status every 50 ms (`--poll`); the SQL Lab page polls about
  every 2 s, so users see slightly more latency than measured.

---

## Feature demos: row-level security and Jinja

`bootstrap.py` (step 4) sets these up and checks them against SQL run directly
on each database:

* **Row-level security.** User `queens_analyst` / `queens` (change it with
  `RLS_DEMO_USER` / `RLS_DEMO_PASSWORD` in `.env`) has the *Gamma* role plus a
  *Queens Analyst* role with access to both `trips_enriched` datasets. The RLS
  rule *Queens only* adds `pickup_borough = 'Queens'` to all their queries. Log
  in as that user: both dashboards show only Queens.
* **Jinja templating** (`ENABLE_TEMPLATE_PROCESSING` in `superset_config.py`):
  * SQL Lab → *Saved queries* → **Trips in one borough (Jinja demo)** uses
    `{{ borough }}` (set under *Parameters*) and `{{ current_username() }}`.
  * Dataset `trips_jinja_borough` uses `{{ filter_values('pickup_borough') }}`
    to put a borough filter *inside* its own SQL. Open the chart
    *Trips by borough, Jinja filter pushdown*, add a borough filter, and choose
    *View query* to see the rendered SQL.

These need `FAB_ADD_SECURITY_API` and the feature flag from `superset_config.py`.
If the stack was already running when you pulled this change, restart it:
`docker compose restart superset superset-worker superset-beat`.

---

## What's on the dashboard

Both dashboards are built from the **`trips_enriched`** virtual dataset:

```sql
SELECT t.pickup_datetime, ..., t.fare_amount, t.tip_amount,
       CASE t.payment_type WHEN 1 THEN 'Credit card' ... END AS payment_type_name,
       EXTRACT(HOUR FROM t.pickup_datetime)  AS pickup_hour,
       LEAST(FLOOR(t.trip_distance), 30)     AS distance_bin_miles,
       z.borough AS pickup_borough, z.zone AS pickup_zone
FROM trips t LEFT JOIN taxi_zones z ON z.location_id = t.pu_location_id
```

The SQL is valid in both dialects, so both dashboards run the same logical query.
Saved metrics: `trip_count = COUNT(*)`, `avg_fare = AVG(fare_amount)`,
`tip_pct = 100 * SUM(tip_amount) / NULLIF(SUM(fare_amount), 0)`.

| # | Chart | Type |
|---|---|---|
| 1 | Total trips | Big Number (KPI) |
| 2 | Trips per day | Line (time series, daily grain) |
| 3 | Trips by hour of day | Bar |
| 4 | Trip distance distribution (1-mile bins, 30 = 30+) | Bar histogram, binned in the DB |
| 5 | Average fare by pickup borough | Bar |
| 6 | Tip % by payment type | Bar |
| 7 | Top 10 pickup zones | Horizontal bar |
| 8 | Trips by pickup zone | Table (trips, avg fare, tip % per zone) |

**Native filters:** *Pickup date* (time range) and *Pickup borough* (multi-select).
Both apply to all 8 charts.

> Why not Superset's "Histogram" chart type? It downloads raw rows and bins them in
> Python, which would benchmark data transfer rather than the database (and it
> silently truncates at the row limit). Here the binning happens in SQL over all rows.

> Tip % is only meaningful for credit-card trips: cash tips aren't recorded in the
> TLC data, so cash shows ≈0%.

---

## Swapping a dashboard to the other backend

The repo already builds one dashboard per backend. If you want to point a single
dashboard (e.g. one you edited by hand) at the other database instead:

1. *Datasets* → find `trips_enriched` whose database is `NYC Taxi (PostgreSQL)`
   → click **Edit** (pencil icon).
2. In the dataset editor click the **lock icon** to unlock the source, change
   **Database** to `NYC Taxi (ClickHouse)` and **Schema** to `taxi`. The SQL
   is dialect-neutral, so it doesn't need to change.
3. *Save*, confirm. Every chart on that dataset (and the borough filter) now queries ClickHouse.

API equivalent: `PUT /api/v1/dataset/<id>` with `{"database_id": <clickhouse db id>, "schema": "taxi"}`.

---

## Re-importing the exported dashboards

`bootstrap.py` writes `dashboards/nyc-taxi-postgres.zip` and
`dashboards/nyc-taxi-clickhouse.zip` (dashboard + charts + dataset + database
connection). To restore them into any Superset (with the data loaded):

```bash
docker compose run --rm tools python scripts/import_dashboards.py
```

or in the UI: *Dashboards → ⤓ Import* → choose the ZIP → enter the database
password from `.env` when prompted (exports never contain passwords).

---

## Troubleshooting

Run `bash scripts/preflight.sh` first: it checks most of the setup causes below
(Docker not running, `.env` or secret key missing, too little memory or disk,
ports taken) and says what to change.

| Symptom | Cause / fix |
|---|---|
| `docker: command not found` in WSL | Enable Docker Desktop → Settings → Resources → WSL Integration for your distro. |
| `superset-init` exits with code ≠ 0 | `docker compose logs superset-init`. Usually `.env` is missing or `SUPERSET_SECRET_KEY` is empty. |
| `KeyError: 'SUPERSET_SECRET_KEY'` | You didn't create `.env` (`cp .env.example .env`). |
| Superset never becomes healthy / `--wait` times out | `docker compose logs superset`. Give Docker ≥ 8 GB RAM. First boot takes ~80 s. |
| Port 8088 already in use | Set `SUPERSET_PORT=8089` in `.env`, `docker compose up -d`. (Scripts talk to Superset over the internal network, so they need no change.) |
| Ports 5433 / 8123 already in use | They're only for optional host access; change or delete those `ports:` lines. |
| Load script: `HTTP Error 403/404` | That month isn't published yet (≈2-month delay) or the URL changed; check the TLC page. |
| Load script killed / `exit 137` | Out of memory. Raise Docker's memory or lower `BATCH_ROWS` in `load_data.py`. |
| A half-downloaded Parquet file | Downloads go to `*.part` and are renamed only when complete; delete `data/*.part` and re-run. |
| Charts show old numbers after reloading data | Cached results (24 h). `docker compose exec redis redis-cli -n 2 FLUSHDB`, or *Refresh dashboard*. |
| Chart error "timeout" on 12 months (Postgres) | Web timeout is 300 s (`GUNICORN_TIMEOUT`, `SUPERSET_WEBSERVER_TIMEOUT`). Raise both if needed. |
| `bootstrap.py`: `401 Unauthorized` | Admin password in `.env` changed after the user was created. Run `docker compose exec superset superset fab reset-password --username admin --password <new>`. |
| SQL Lab query stays "pending" | The Celery worker isn't running: `docker compose ps superset-worker`, `docker compose logs superset-worker`. |
| Start completely fresh | `docker compose down -v` (deletes all DB volumes; downloads in `./data` are kept). |

Useful commands:

```bash
docker compose logs -f superset superset-worker        # follow logs
docker compose exec taxi-postgres psql -U taxi -d taxi # Postgres shell
docker compose exec taxi-clickhouse clickhouse-client -u taxi --password taxi_ch_pw -d taxi
docker compose exec redis redis-cli -n 2 DBSIZE        # number of cached entries
```

Real problems hit while building this (and their fixes) are in
[CHALLENGES.md](CHALLENGES.md).

---

## Project structure

```
CS4411Project-Group27/
├── docker-compose.yml          # the whole stack (see diagram below)
├── .env.example                # copy to .env; all passwords/secret key/data size
├── superset/
│   ├── Dockerfile              # apache/superset:6.1.0 + psycopg2 + clickhouse-connect
│   └── superset_config.py      # Redis caches, Celery, async SQL Lab, SECRET_KEY from env
├── scripts/                    # run with: docker compose run --rm tools python scripts/<name>.py
│   ├── load_data.py            # download Parquet/CSV -> create schemas -> load PG + CH -> row counts
│   ├── bootstrap.py            # superset init + REST API: DBs, datasets, charts, dashboards, export, verify
│   ├── benchmark.py            # E2: time each chart, cold vs warm cache, N reps -> results/*.csv
│   ├── direct_sql.py           # E1: chart-data API vs. the same SQL run directly (Superset overhead)
│   ├── bench_sqllab.py         # E3: SQL Lab sync vs. async (Celery)
│   ├── explain.py              # E4: generated SQL per backend + EXPLAIN plans
│   ├── bench_concurrency.py    # E5: concurrent users, Superset vs. direct
│   ├── common.py               # shared helpers + environment capture
│   ├── run_experiments.sh      # host: load one size and run E1-E5
│   ├── host_info.sh            # host: Docker/Compose versions, CPU, RAM
│   ├── preflight.sh            # host: check Docker, memory, disk, ports, .env before starting
│   ├── import_dashboards.py    # re-import dashboards/*.zip
│   └── superset_api.py         # small REST client (login, CSRF, GET/POST/PUT/DELETE)
├── dashboards/                 # exported dashboard ZIPs (re-importable)
├── results/                    # benchmark CSVs
├── data/                       # downloaded Parquet files (git-ignored)
├── analysis/
│   ├── make_figures.py         # results/*.csv -> report figures and tables
│   ├── results_table.py        # results/summary_*.csv -> README results table (stdlib only)
│   └── result_inputs.py        # file selection and published run timestamps
├── docs-and-reports/
│   ├── final-report/           # final report (LaTeX source, figures, built PDF)
│   ├── patrick-proposal/       # project proposal (LaTeX + PDF)
│   └── Group27_Proposal_Word.docx
├── README.md
└── CHALLENGES.md               # problems encountered and how they were solved
```

```
                    browser  http://localhost:8088
                               │
                               ▼
  ┌──────────────┐    ┌──────────────────┐   cache / queue  ┌───────────────────────┐
  │ superset-db  │◄───│ superset         │◄────────────────►│ redis                 │
  │ (metadata,   │    │ web server + API │                  │ 0 Celery broker       │
  │  Postgres)   │    └────────┬─────────┘                  │ 1 Celery results      │
  └──────────────┘             │ chart SQL                  │ 2 Superset caches     │
         ▲                     │                            │ 3 SQL Lab results     │
         │            ┌────────┴──────────┐                 └──────────▲────────────┘
         │            ▼                   ▼                            │
         │   ┌────────────────┐  ┌──────────────────┐     ┌────────────┴──────────┐
         │   │ taxi-postgres  │  │ taxi-clickhouse  │◄────│ superset-worker       │
         │   │ trips          │  │ trips (MergeTree)│     │ (Celery: async SQL Lab)│
         │   │ taxi_zones     │  │ taxi_zones       │     ├───────────────────────┤
         │   └────────▲───────┘  └────────▲─────────┘     │ superset-beat (sched.)│
         │            │      load         │               └───────────────────────┘
         │   ┌────────┴───────────────────┴─────────┐
         └───│ superset-init (one-shot: db upgrade) │
             │ tools (one-shot: load_data,          │──── REST API ───► superset
             │        bootstrap, benchmark)         │
             └──────────────────────────────────────┘
```

---

## Versions

| Component | Version | Where pinned |
|---|---|---|
| Apache Superset | **6.1.0** (latest stable; 7.0.0 was still RC) | `superset/Dockerfile` |
| psycopg2-binary | 2.9.9 | `superset/Dockerfile` |
| clickhouse-connect | 0.15.1 (Superset 6.1.0 requires < 1.0) | `superset/Dockerfile` |
| Python (in image) | 3.10 | base image |
| pyarrow / pandas (in image) | 16.1.0 / 2.1.4 | base image |
| PostgreSQL (taxi data + metadata) | 16.14-alpine | `docker-compose.yml` |
| ClickHouse | 26.8.36.3-alpine (26.8 LTS) | `docker-compose.yml` |
| Redis | 7.4.9-alpine | `docker-compose.yml` |
| Dataset | NYC TLC Yellow Taxi, default 2025-01 | `.env` |

Data source: NYC Taxi & Limousine Commission,
[TLC Trip Record Data](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page).
Trip files: `https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_YYYY-MM.parquet`;
zones: `https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv`.

# Challenges and how they were solved

Real problems hit while building and running this project (Superset 6.1.0,
Docker Desktop 27.5.1 on Windows 11 + WSL2 Ubuntu 22.04), in the order they came up.

---

## 1. `docker` not found inside WSL

**Symptom.** `docker: command not found ... We recommend to activate the WSL integration in Docker Desktop settings.`

**Cause.** Docker Desktop was installed on Windows but (a) not running and (b) the WSL integration for the Ubuntu distro was switched off.

**Fix.** Start Docker Desktop → *Settings → Resources → WSL Integration* → enable the distro → *Apply & Restart*. Documented in README *Prerequisites*.

---

## 2. Picking compatible versions: Superset 6.1.0 rejects the newest ClickHouse driver

**Symptom.** The newest `clickhouse-connect` on PyPI is 1.11.0, but Superset 6.1.0's `pyproject.toml` declares `clickhouse = ["clickhouse-connect>=0.13.0, <1.0"]`.

**Fix.** Pin `clickhouse-connect==0.15.1` (the newest 0.x). Likewise `psycopg2-binary==2.9.9` is the exact version Superset 6.1.0 declares. Lesson: for reproducibility, take driver versions from the application's own dependency file, not from "latest".

Also note: Superset 7.0.0 was only at release candidate (rc2) when this was built, so the newest *stable* release, 6.1.0, was used.

---

## 3. The official image has no database drivers, and `pip install` is the wrong tool

**Symptom.** The `apache/superset:6.1.0` ("lean") image cannot connect to Postgres or ClickHouse out of the box.

**Cause.** Since 4.1 the lean image ships with no DB drivers. Since 5.x its Python packages live in a virtualenv at `/app/.venv` managed by `uv`, and that venv contains no `pip`.

**Fix.** `superset/Dockerfile` switches to root and runs `uv pip install --python /app/.venv/bin/python ...`, then switches back to the `superset` user.

---

## 4. `docker compose build` failed: `image "cs4411/superset:6.1.0-taxi": already exists`

**Symptom.** Building failed with three `CANCELED` steps and `failed to solve: image ... already exists`.

**Cause.** The web server, Celery worker, Celery beat and tools services shared one YAML anchor containing both `build:` and `image:`. Compose therefore built the *same* image tag four times in parallel, and the exports collided.

**Fix.** Only the `superset` service has `build:`; the others reference the image by name with `pull_policy: never` (so Compose doesn't try to download a non-existent `cs4411/superset` from Docker Hub).

---

## 5. Superset web server crash-looped on first start

**Symptom.** `docker compose up` showed the web server restarting every few seconds with `sqlalchemy.exc.SQLAlchemyError: ()` / `Worker failed to boot` and the log hint `Pending database migrations: run 'superset db upgrade'`.

**Cause.** Superset 6.x refuses to boot against an empty metadata database. Running `superset db upgrade` later (from a bootstrap script) meant the stack looked broken until then.

**Fix.** Added a one-shot `superset-init` service that runs `scripts/bootstrap.py --init-only` (db upgrade + create admin + init) and exits. The web server, worker and beat have `depends_on: superset-init: condition: service_completed_successfully`. The full bootstrap still repeats these steps; they are idempotent.

Follow-ups:
* `superset-init` inherited the shared `depends_on` list, which made it depend on *itself*. Gave it its own list.
* The `tools` service also inherited that dependency, so every `docker compose run tools ...` re-ran init (~15 s). Gave `tools` its own list without it.
* `docker compose up --wait` exited with an error because Celery beat had no health check. Added one (beat is healthy once it has written its pid file).

---

## 6. Messy source data

* **Out-of-month rows.** The January 2025 file contains pickups from 2024-12-31 20:47 to 2025-02-01 00:00 (clock/timezone errors). Older files contain years like 2008 and 2099. The loader keeps only rows whose pickup is inside the file's month and prints how many it dropped (22 for 2025-01).
* **Column names change between years.** e.g. `Airport_fee` vs `airport_fee`, and `cbd_congestion_fee` only exists from January 2025. The loader matches columns case-insensitively and fills missing ones with NULL, so any month can be loaded.
* **Types change between years.** `passenger_count`/`RatecodeID` are int64 in 2025 but double in some older files. Everything is cast to a fixed target schema (`COLUMNS` in `load_data.py`).
* **New code values.** `payment_type = 0` ("Flex Fare") appears in 2025 data (540,149 rows in January) but is missing from older data dictionaries; without a label it would show as "Other".

---

## 7. Fast, identical loading into two very different databases

Loading the same rows into both DBs from one pass over each Parquet file (Arrow batches of 500k rows):

* **Postgres:** row-by-row `INSERT` would take far too long; we stream each batch through `COPY ... FROM STDIN (FORMAT csv)`. Indexes are created *after* the load (one bulk build is much faster than maintaining them during inserts) followed by `VACUUM ANALYZE`.
* **ClickHouse:** `client.insert_arrow()` sends the Arrow batch natively. Each insert creates a "part"; `OPTIMIZE TABLE trips FINAL` merges them so query timings are not affected by background merges.
* **Verification:** besides row counts, min/max pickup time, `SUM(fare_amount)`, `COUNT(passenger_count)` (non-null), `store_and_fwd_flag='Y'` and `SUM(cbd_congestion_fee)` were compared by hand and are identical in both DBs.

---

## 8. Charts created through the REST API have no `query_context`

**Problem.** When you save a chart in the UI, the browser stores both `params` (form data) and `query_context` (the actual query spec). Charts created through `POST /api/v1/chart/` only get what you send. Without a `query_context`, `GET /api/v1/chart/<id>/data/` (used for verification and the benchmark) cannot run the chart.

**Fix.** `bootstrap.py` builds both for each chart from one definition (`CHARTS`), so the dashboard (which uses `params`) and the API (which uses `query_context`) run the same query.

---

## 9. One SQL query for two SQL dialects

The `trips_enriched` virtual dataset (trips `LEFT JOIN` taxi_zones) had to be valid in both Postgres and ClickHouse so both dashboards run the *same* logical query. We stuck to the common subset: `CASE`, `EXTRACT(HOUR FROM ...)`, `FLOOR`, `LEAST`, `NULLIF`. Superset then generates the dialect-specific parts itself (e.g. `TO_TIMESTAMP(...)` vs `toDateTime(...)` for the date filter, `DATE_TRUNC` vs `toStartOfDay` for daily grain).

---

## 10. "Same query, different answers?" NULL ordering and float rounding

The first verification printed the first row of each result, and two charts looked different between backends:

* **Tip % by payment type:** Postgres returned `Unknown → NULL` first, ClickHouse returned `Credit card → 22.8` first. Postgres sorts NULLs *first* in `DESC` order, ClickHouse sorts them *last*. (The NULL itself is correct: the single "Unknown" trip has a total fare of 0, and `NULLIF` avoids dividing by zero.)
* **Trips per day:** the query has no `ORDER BY` (the chart sorts on the client), so each DB returned days in a different order.
* **Floats:** `AVG(fare_amount)` was `14.28957853121306` vs `14.289578531213026`. Floating-point addition isn't associative, and the two engines add in different orders.

**Fix.** Verification now compares *whole* result sets after sorting rows and rounding floats to 6 decimals. All 8 charts match.

---

## 11. Exported dashboards don't contain database passwords

**Symptom.** In the exported ZIP the URI is `postgresql+psycopg2://taxi:XXXXXXXXXX@...`; importing it as-is would create a connection that can't log in.

**Fix.** `scripts/import_dashboards.py` sends the passwords from `.env` in the `passwords` field of `POST /api/v1/dashboard/import/` (the API equivalent of the password prompt in the UI's import dialog).

---

## 12. Checking that the dashboards *render*, not just that the API works

API checks prove the queries work, but not that the stored `params` are valid for the front-end chart plugins. Playwright/Chromium could not run directly in WSL (missing system libraries, no sudo), so the official `mcr.microsoft.com/playwright/python:v1.55.0-jammy` container was attached to the Compose network to log in, screenshot both dashboards, select "Queens" in the borough filter and read the KPI. This surfaced cosmetic problems that were then fixed:

* the big-number subheader ("trips") was rendered larger than the number itself → set `subheader_font_size`;
* ECharts hid every other x-axis label on the borough and payment-type charts → rotate labels 45°;
* table headers showed raw names like `pickup_borough` → set `verbose_name` on dataset columns.

Filter check: borough = Queens gave 294,981 trips on both dashboards, equal to a hand-written SQL count in each database.

---

## 13. Design decision: a database-side histogram

Superset's built-in Histogram chart fetches *raw rows* (up to the row limit) and bins them in Python. That would measure network/pandas cost rather than database speed, and silently truncate at the row limit. Instead the virtual dataset has a `distance_bin_miles` column (`LEAST(FLOOR(trip_distance), 30)`) and the chart is a bar chart of `COUNT(*)` per bin, so binning happens inside the database over all rows.

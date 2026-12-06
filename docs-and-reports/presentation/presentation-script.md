# Presentation script: Apache Superset on PostgreSQL and ClickHouse

Group 27, 15 minutes, five parts of about 3 minutes, one speaker each.

Slides: https://claude.ai/artifact/75pYsNDGFtmXC2Qs9v9nxU (18 slides; each slide's speaker
notes hold the matching part of this script; download as .pptx or PDF from the deck).

Each part is about 400 spoken words, which takes 3 minutes at a normal pace.
Read it through out loud once with a timer; cut the sentences marked *(optional)*
if you run long. Numbers are the same as in the final report (size L = 12 months
= 48.7 million trips unless stated otherwise).

| Part | Topic | Speaker | Time |
|---|---|---|---|
| 1 | What Superset is and how it works inside | Speaker 1 | 0:00 – 3:00 |
| 2 | Live demo of the features | Speaker 2 | 3:00 – 6:00 |
| 3 | Questions, setup and method | Speaker 3 | 6:00 – 9:00 |
| 4 | Results: overhead, cache, scaling, SQL | Speaker 4 | 9:00 – 12:00 |
| 5 | Concurrency, lessons learned, conclusion | Speaker 5 | 12:00 – 15:00 |

**Before recording:** start the stack (`docker compose up -d --wait`), log in to
http://localhost:8088 as `admin` in one browser window and as `queens_analyst`
(password `queens`) in a private window, and open both dashboards once so they
are not empty on screen. The stack currently has 1 month loaded; the RLS demo will
then show 3,475,204 vs 294,981 trips instead of the 12-month numbers. Either say
"at one month of data" in part 2, or load 12 months first
(`MONTHS=12` in `.env`, then `load_data.py` and `bootstrap.py`, about 15 minutes).

---

## Part 1: What Superset is and how it works (Speaker 1, 0:00 – 3:00)

**Slides:** title slide with all five names → "What is Superset?" → architecture
diagram (Figure 1 of the report) → the seven steps of one chart request.

> Hi, we're Group 27, and our project is about Apache Superset, an open-source
> business intelligence platform. If you've used Tableau or Power BI, Superset
> plays the same role: you connect a database, explore it in a SQL editor or a
> no-code chart builder, and put charts together into interactive dashboards. It
> started at Airbnb and is now a top-level Apache project.
>
> What makes it interesting from a data-management point of view is what it
> *doesn't* do. Superset stores no analytical data and has no query engine. It
> keeps only a small metadata database, with users, charts, dashboards and
> connection settings, and it turns every chart into SQL that it sends to someone
> else's database. So how fast a dashboard feels depends on three things: the
> database behind it, Superset's own processing, and Superset's caching and
> asynchronous layers. Our project measures all three.
>
> Here is our deployment. The web server is a Flask application run by gunicorn;
> it serves the React front end and a REST API that the front end itself uses.
> Next to it is the metadata database, a PostgreSQL instance just for Superset's
> own state. Redis is used for four things: as the Celery message broker, for
> Celery results, for Superset's caches, and for SQL Lab results. Celery workers
> run queries in the background, and Celery beat schedules periodic jobs like
> reports. At the bottom are the two analytical databases we compare: PostgreSQL,
> a row store, and ClickHouse, a column store.
>
> When you open a dashboard, the browser sends one request per chart. Each request
> goes through seven steps: check the user's login and permissions; build a query
> object from the chart definition, adding dashboard filters and row-level
> security; look it up in the Redis cache; if it's not there, generate SQL for that
> specific database; run it and load the rows into pandas; post-process; and
> finally store the result in the cache and send JSON back to the browser, which
> draws the chart. Only one of those seven steps happens inside the database.
> Everything else is the cost of the BI layer, and that's what our first
> experiment measures.
>
> *(optional)* One design point worth knowing: the web servers and workers keep no
> state between requests, so you can scale Superset by simply adding more of them
> behind a load balancer. The limits are the parts they all share: Redis, the
> metadata database and the analytical database. We'll see one of those limits
> at the end.
>
> Now [Speaker 2] will show you what this looks like in practice.

---

## Part 2: Live demo of the features (Speaker 2, 3:00 – 6:00)

**Screen:** the browser. Have every tab ready before you start; the timings below
are a guide. If anything fails live, switch to the screenshots in the report.

> I'm going to show you the features we set up, all in our running deployment.
>
> **[Dashboards list → "NYC Yellow Taxi – ClickHouse"]** This is one of our two
> dashboards. We built two identical ones, one on PostgreSQL and one on ClickHouse,
> each with eight charts over the New York City yellow-taxi trip records: total
> trips, trips per day, trips by hour, a trip-distance histogram, average fare by
> borough, tip percentage by payment type, the top ten pickup zones and a table per
> zone.
>
> **[Change the borough filter to Manhattan]** These two controls are native
> filters. When I pick a borough, every chart on the dashboard gets a new
> condition and re-queries the database. The selected value is part of each
> chart's cache key, so each filter value is cached separately.
>
> **[Open one chart in Explore, e.g. "Average fare by borough"]** This is Explore,
> the no-code chart builder. You pick a dataset and a chart type, then metrics,
> dimensions and filters, with no SQL. Under the hood it sends exactly the same
> request as the dashboard does. **[Click "View query"]** And here is the SQL that
> Superset generated for ClickHouse. For PostgreSQL the same chart produces
> different SQL, because each database has its own dialect.
>
> **[SQL Lab → run `SELECT COUNT(*) FROM trips`]** This is SQL Lab, the SQL editor.
> We enabled asynchronous execution, so this query isn't run by the web server at
> all: it's put on a queue in Redis, a Celery worker runs it, writes the result
> back to Redis, and the browser picks it up.
>
> **[Switch to the private window logged in as queens_analyst, same dashboard]**
> Now security. I'm logged in here as a test user, queens_analyst. Superset has a
> row-level-security rule for this user's role that adds
> `pickup_borough = 'Queens'` to every query. **[Point at Total trips]** So the
> same "Total trips" chart that shows 48.7 million trips for the admin shows
> 4.6 million for this user, on both backends, and those numbers match counts we
> ran directly in the databases. *(At 1 month: 3,475,204 for admin and 294,981
> for queens_analyst.)*
>
> *(optional)* We also demonstrated Jinja templating: SQL in a dataset or saved
> query can contain parameters and macros, like the dashboard's own filter value,
> that Superset fills in before sending the query.
>
> Everything you just saw, the databases, datasets, charts, dashboards, filters
> and security rules, is created by one script through Superset's REST API, so
> anyone can rebuild it. [Speaker 3] will explain how we set up the study.

---

## Part 3: Questions, setup and method (Speaker 3, 6:00 – 9:00)

**Slides:** "Four questions" (Q1–Q4) → deployment and versions (Table 1) → data
sizes (Table 2) → the five experiments, each tagged with its question.

> Our proposal feedback asked us to keep Superset at the centre, so we didn't just
> benchmark two databases. We asked four questions about Superset itself.
>
> Q1: how much latency does Superset add on top of the database, and how much does
> its cache save? Q2: how does that change with data size and with the backend's
> storage layout? Q3: what does running queries through Celery cost? And Q4: how
> does Superset behave when several users load a dashboard at the same time?
>
> **[Deployment slide]** Everything runs in Docker Compose on one laptop: an
> 8-core i9 with 16 gigabytes of memory. We used Superset 6.1.0, PostgreSQL 16 and
> ClickHouse 26.8, with every image and driver version pinned. Because PostgreSQL's
> default memory settings are tiny, we gave it a 2-gigabyte buffer pool and four
> parallel workers per query, to keep the comparison fair.
>
> **[Data slide]** The data is the public TLC yellow-taxi trip records for 2025.
> Our loader reads each monthly Parquet file once and writes the same rows into
> both databases. We tested three sizes: one month, 3.5 million trips; three
> months, 11.2 million; and the full year, 48.7 million trips. At that size the
> table takes 9.3 gigabytes in PostgreSQL and only 1.6 in ClickHouse, because
> ClickHouse compresses each column.
>
> **[Experiments slide]** We ran five experiments, each 10 times after a warm-up,
> and we report medians.
>
> E1 measures Superset's overhead: for each chart we take the exact SQL Superset
> generates and time it through Superset's chart API and directly against the
> database, with the same driver. The difference is what Superset adds. That answers Q1.
>
> E2 measures the cache: each chart with the cache bypassed, then served from
> Redis. Running E1 and E2 at all three sizes answers Q2.
>
> E3 runs the same queries in SQL Lab synchronously and through Celery, and uses
> Superset's own timestamps to split the time into submitting, queueing and
> running. That's Q3.
>
> E4 collects the SQL Superset generates for each backend and the databases'
> query plans, to explain *why* the backends differ.
>
> And E5 simulates 1, 2, 4 and 8 users loading the full dashboard at once,
> through Superset and directly, which answers Q4.
>
> *(optional)* Every script records the machine and software versions next to its
> results, and we checked that the whole setup rebuilds from a fresh clone of our
> repository.
>
> [Speaker 4] will now go through what we found.

---

## Part 4: Results (Speaker 4, 9:00 – 12:00)

**Slides:** Figure 2 (time per chart, database vs. overhead) → Figure 3 (whole
dashboard per size) → Figure 5 (PostgreSQL ÷ ClickHouse per chart) → the two SQL
listings and Table 4 (bytes read).

> **[Figure 2]** Here's where a chart's time goes at 48.7 million trips. The
> coloured part is the database; the grey part is Superset. On ClickHouse,
> Superset adds a steady 200 to 300 milliseconds per chart. On PostgreSQL it's a
> similar amount, but noisier, because the queries themselves take several
> seconds and vary from run to run by about as much as the overhead.
>
> **[Figure 3]** For the whole eight-chart dashboard, Superset adds about two
> seconds: 2.2 on PostgreSQL and 1.9 on ClickHouse. Almost the same cost, but a
> very different share. Behind PostgreSQL it's only 4% of what the user waits
> for. Behind ClickHouse it's a third, and at the smallest size it's 78%. So the
> faster the database, the more of the wait is Superset itself.
>
> And that overhead doesn't grow with the data. From one month to twelve, the
> database time went from 7.3 to 49.7 seconds on PostgreSQL and from 0.7 to
> 3.7 seconds on ClickHouse, but Superset's part stayed between 1.8 and 2.8
> seconds at every size. It's a cost per request, not per row.
>
> The cache changes everything: from Redis the whole dashboard loads in about
> 0.9 seconds on both backends. That's 59 times faster than uncached PostgreSQL
> and 6 times faster than uncached ClickHouse.
>
> **[Figure 5]** Comparing the backends directly, through Superset, PostgreSQL is
> 3.5 to 28 times slower per chart at the largest size, and the gap grows with the
> data. The worst case is "trips by hour of day", where every timestamp has to be
> processed.
>
> **[SQL listings + Table 4]** Why? Experiment E4 shows it. Superset generates
> almost the same SQL for both. Only the time function, the quoting and the
> GROUP BY differ. But PostgreSQL stores whole rows, so a full scan reads about
> 7.8 gigabytes per chart whatever columns the query uses. ClickHouse stores each
> column separately and reads only what it needs: between 0.1 and 1 gigabyte,
> 8 to 27 times less. It also processes values in batches rather than one row at a
> time. For "trips by hour" that makes the database-only gap 90 times: 13.9 seconds
> against 0.15. *(optional)* PostgreSQL's optimizer still helped: it removed an
> unnecessary join in five charts and answered two charts from an index alone.
>
> Finally Celery: running a query asynchronously cost a median of 139 milliseconds
> on ClickHouse and 257 on PostgreSQL, about 94 to submit and 55 waiting in the
> queue. So async execution doesn't make queries faster; it makes long queries
> safe, because they no longer hold a web server thread or hit HTTP timeouts.
>
> [Speaker 5] will cover what happened with several users, and wrap up.

---

## Part 5: Concurrency, lessons learned, conclusion (Speaker 5, 12:00 – 15:00)

**Slides:** Figure 7 (concurrent users) → limitations → "What we learned building
it" → conclusion with Q1–Q4 answered → thank you / repository link.

> **[Figure 7]** In our last experiment, up to eight simulated users load the
> dashboard at once. Without the cache, Superset's curve follows the direct-SQL
> curve on both backends. The database is the bottleneck, so each user's wait
> grows roughly in proportion to the number of users. Cached loads slow down too,
> from about half a second to about three seconds at eight users, even though no
> database is involved. That's the limit of the two web server processes we ran.
>
> The interesting failure was PostgreSQL at eight users: 24 of 128 requests failed
> with an HTTP 500. The logs showed that each request holds a connection to
> Superset's *metadata* database while its chart query runs. When PostgreSQL
> queries took minutes, that pool ran out and requests timed out. ClickHouse
> queries finish fast enough that it never happened. That's exactly the shared
> component limit we mentioned at the start: a setting in Superset, not in the
> analytical database.
>
> **[Limitations]** A few limits to keep in mind: everything ran on one laptop, so
> there's no network latency and all components share the CPU; "cold" only
> bypassed Superset's cache, not the databases' own memory; and we tested one
> workload of eight aggregate charts, which favours a column store.
>
> **[Lessons]** Building it taught us a lot about Superset too. The official image
> ships with no database drivers, and the newest ClickHouse driver is rejected by
> Superset's own dependency rules, so we pinned versions from Superset's
> dependency file. Charts created through the API don't get the query definition
> the UI saves, so we had to build it ourselves. Exported dashboards leave out
> database passwords. And when we checked that both backends return the same data,
> differences in NULL sorting and floating-point rounding looked like errors but
> weren't. *(optional)* Our repository's CHALLENGES file documents sixteen of
> these.
>
> **[Conclusion]** So, our four questions. One: Superset adds about 200 to
> 300 milliseconds per chart, and its cache serves a whole dashboard in under a
> second. Two: that cost doesn't grow with the data, so its share depends on the
> backend, from 4% behind PostgreSQL to a third or more behind ClickHouse.
> Three: Celery costs one to three tenths of a second and buys robustness rather
> than speed. Four: under load, the database is the bottleneck for uncached
> dashboards, and Superset's own web servers and connection pools are the next
> limit.
>
> The practical lesson: for dashboard-style aggregates, choose a column store, and
> once the database is fast, the remaining improvements are in Superset's own
> settings: cache timeouts, web server processes and connection pools.
>
> Everything is reproducible from our GitHub repository with one
> `docker compose up` and two scripts. Thank you.

---

## Timing checklist

- [ ] Each speaker has read their part aloud with a timer (target 2:45 – 3:00).
- [ ] Demo tabs are open and logged in before recording; both dashboards loaded once.
- [ ] Decide whether the demo shows 1-month or 12-month numbers and say it in part 2.
- [ ] Slides use the report's figures (`docs-and-reports/final-report/figures/*.png`).
- [ ] All five members speak; names on the title slide.

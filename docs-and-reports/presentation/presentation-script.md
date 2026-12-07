# Presentation script: Apache Superset on PostgreSQL and ClickHouse

Group 27, 15 minutes, five parts of about 3 minutes, one speaker each.

Slides: `Group27-presentation.pptx` in this folder (18 slides, 16:9; each slide's speaker
notes hold the matching part of this script).

Each part is about 400 spoken words, which takes 3 minutes at a normal pace.
Read it through out loud once with a timer; cut the sentences marked *(optional)*
if you run long. Numbers are the same as in the final report (size L = 12 months
= 48.7 million trips unless stated otherwise).

| Part | Topic | Speaker | Time |
|---|---|---|---|
| 1 | What Superset is and how it works inside | Ashiti Patel | 0:00 – 3:00 |
| 2 | Video demo of the running system | Patrick DeSousa | 3:00 – 6:00 |
| 3 | Questions, setup and method | Piercen DiBerardo | 6:00 – 9:00 |
| 4 | Results: overhead, cache, scaling, SQL | Trevor Seaman | 9:00 – 12:00 |
| 5 | Concurrency, lessons learned, conclusion | Haochen Ding | 12:00 – 15:00 |

**Demo.** Part 2 is a pre-recorded screen-capture demo of the running system,
narrated by Patrick and edited into the presentation video. Nothing has to be
running while the other parts are recorded. The scene-by-scene steps are in Part 2.

---

## Part 1: What Superset is and how it works (Ashiti Patel, 0:00 – 3:00)

**Slides 1–4:** title slide with all five names → "What is Superset?" → architecture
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
> Now Patrick will show you the system running.

---

## Part 2: Video demo of the running system (Patrick DeSousa, 3:00 – 6:00)

**Slide 5** ("Demo: the running system") introduces the video; cut to the recording
right after it.

**Format:** a pre-recorded screen capture of our deployment with all 12 months loaded
(48.7 million trips), with Patrick narrating over it. It replaces the screenshot
slides. Record it in short clips (one per scene below) and join them, so a slow
load can be retaken without redoing the whole part. Keep the finished video under
3:00.

**Before recording:**
- Start the stack with 12 months loaded and run `scripts/bootstrap.py`.
- Log in as admin at `http://localhost:8088`.
- Open the ClickHouse dashboard once as admin and once as `queens_analyst` so it is
  cached, with the "Pickup borough" filter empty. Also open the chart
  **Average fare by pickup borough [PostgreSQL]** once (Scene 3).
- Have a private/incognito window ready for `queens_analyst`.
- Use browser zoom of about 125% so text is readable in the video.

### Scene 1: the dashboard and its filters (about 0:50)

**On screen:** open **NYC Yellow Taxi - ClickHouse**. Scroll slowly through the
eight charts. Then pick **Queens** in the "Pickup borough" native filter and click
*Apply*; let the charts reload.

> This is our deployment running, with the full year of New York yellow-taxi
> data, 48.7 million trips. We built two identical dashboards, one on PostgreSQL
> and one on ClickHouse, each with eight charts: total trips, trips per day,
> trips by hour, trip distances, average fare by borough, tip percentage by
> payment type, the top ten pickup zones and a table per zone.
>
> On the left are native filters. When I pick Queens and apply it, every chart
> gets a new condition and sends a new query to ClickHouse. You can see each one
> reload. The filter value is part of every chart's cache key, so Queens is now
> cached separately from the unfiltered dashboard.

### Scene 2: the cache (about 0:35)

**On screen:** clear the filter. On the "Trips per day" chart open the ⋮ menu and
choose *Force refresh*; it takes a moment. Then reload the browser page; the
chart appears immediately. Hover the chart header to show "Cached …" if visible.

> Superset caches every chart's result in Redis. Force refresh bypasses that
> cache and sends the query to the database again; that took about a second here.
> Reloading the page gets the same chart straight from Redis, without touching
> the database at all. For the whole dashboard, that's the difference between
> several seconds and under one, and behind PostgreSQL it's almost a minute
> against under one.

### Scene 3: Explore and SQL Lab (about 0:50)

**On screen:** open the chart **Average fare by pickup borough [PostgreSQL]** in
Explore (open it once beforehand so it loads from the cache). Point at the dataset,
chart type, metric and dimension; open *View query* and copy the SQL. Then go to
**SQL Lab**, select the PostgreSQL database, paste the SQL and run it. It takes
about 9 seconds, so the "pending" state is clearly visible before the result (the
same 8 rows as the chart) arrives.

> This is Explore, the no-code chart builder. I pick a dataset, a chart type, a
> metric and a dimension, and Superset writes the SQL. Here is that SQL for
> PostgreSQL; the same chart on ClickHouse produces slightly different SQL,
> because each database has its own dialect. Explore sends exactly the same
> request as the dashboard, so a chart costs the same in both places.
>
> And this is SQL Lab, the SQL editor. I can take the exact SQL Superset
> generated and run it myself. As you can see, when I click run it says pending
> for a bit. That means the web server didn't run this query itself. It put it on
> a queue in Redis and answered straight away, and now a Celery worker, a
> separate background process, is running it on the database. When the worker
> finishes, it saves the result back to Redis, and the browser picks it up.
> That's this moment. So a long query never ties up the web server, and the
> browser can't time out waiting for it.

### Scene 4: row-level security (about 0:35)

**On screen:** in the private window, log in as `queens_analyst` and open the same
dashboard. Show "Total trips" next to the admin window (side by side, or cut
between them).

> Last, security. This is the same dashboard, logged in as a test user,
> queens_analyst. A row-level-security rule on that user's role adds
> pickup_borough equals Queens to every query Superset runs for them. Total
> trips drop from 48.7 million to 4.6 million. We checked those numbers against
> counts run directly in both databases, and they match.
>
> Everything in this demo, the database connections, datasets, charts,
> dashboards, filters and security rules, is created by one script through
> Superset's REST API, so anyone can rebuild it. Piercen will now explain how
> we set up the study.

---

## Part 3: Questions, setup and method (Piercen DiBerardo, 6:00 – 9:00)

**Slides 6–8:** "Four questions" (Q1–Q4) → setup: deployment, versions and data
sizes → the five experiments, each tagged with its question.

> You've just seen how Superset turns taxi data into a dashboard. When you open
> that dashboard, where does the wait come from? We wanted to measure how much
> time Superset adds, how much its cache saves, and how those numbers change
> with the amount of data and the database behind it. We also wanted to see
> what changes when queries run in the background or several users open the
> dashboard at once.
>
> **[Slide 7]** We ran Superset, PostgreSQL and ClickHouse in Docker Compose on
> the same laptop. Both databases got the same New York City yellow-taxi records
> and served the same eight charts. PostgreSQL stores data by row, and
> ClickHouse stores it by column. We tested one month, three months and the
> full year of 2025. That's about 3.5 million, 11.2 million and 48.7 million
> trips. Running the same workload at each size let us compare how the two
> backends scaled.
>
> **[Slide 8]** In E1, we took the SQL Superset generated for each chart and
> timed it two ways: through Superset's chart API and directly against the
> database using the same driver. The difference estimates how much time
> Superset adds.
>
> In E2, we timed chart requests with Superset's Redis cache bypassed and
> again with the results served from Redis. That tells us how much time the
> cache saves. We ran both comparisons at all three data sizes.
>
> In E3, we ran the same SQL Lab queries synchronously and through Celery.
> Superset's timestamps let us break down the asynchronous path into time
> spent submitting, waiting in the queue and running the query.
>
> In E4, we compared the SQL and query plans from each database to understand
> why their timings differed.
>
> Finally, in E5, we simulated one, two, four and eight users loading the
> dashboard at the same time. We compared requests through Superset with
> direct database queries to see where the system slowed down under load.
>
> *(optional)* We saved the exact benchmark files behind the report so reviewers
> can regenerate the figures and tables without rerunning the experiments.
>
> Trevor will now show you what we found.

---

## Part 4: Results (Trevor Seaman, 9:00 – 12:00)

**Slides 9–14:** time per chart (database vs. overhead) → whole dashboard per
size → flat overhead and the cache → PostgreSQL ÷ ClickHouse per chart → the two
SQL listings and bytes read → Celery.

> **[Slide 9]** Here's where a chart's time goes at 48.7 million trips. The
> coloured part is the database; the grey part is Superset. On ClickHouse,
> Superset adds a steady 200 to 300 milliseconds per chart. On PostgreSQL it's a
> similar amount, but noisier, because the queries themselves take several
> seconds and vary from run to run.
>
> **[Slide 10]** For the whole eight-chart dashboard, Superset adds about two
> seconds: 2.2 on PostgreSQL and 1.9 on ClickHouse. Almost the same cost, but a
> very different share. Behind PostgreSQL it's only 4% of what the user waits
> for. Behind ClickHouse it's a third, and at the smallest size it's 78%. So the
> faster the database, the more of the wait is Superset itself.
>
> **[Slide 11]** The overhead doesn't grow with the data. From one month of data to twelve, the
> database time went from 7.3 to 49.7 seconds on PostgreSQL and from 0.7 to
> 3.7 seconds on ClickHouse, but Superset's part stayed between 1.8 and 2.8
> seconds at every size. It's a cost per request, not per row.
>
> The cache changes everything: from Redis the whole dashboard loads in about
> 0.9 seconds on both backends. That's 59 times faster than uncached PostgreSQL
> and 6 times faster than uncached ClickHouse.
>
> **[Slide 12]** Comparing the backends directly, through Superset, PostgreSQL is
> 3.5 to 28 times slower per chart at the largest size, and the gap grows with the
> data. The worst case is "trips by hour of day", where every timestamp has to be
> processed.
>
> **[Slide 13]** Experiment E4 demonstrates this. Superset generates
> almost the same SQL for both. Only the time function, the quoting and the
> GROUP BY differ. But PostgreSQL stores whole rows, so a full scan reads about
> 7.8 gigabytes per chart whatever columns the query uses. ClickHouse stores each
> column separately and reads only what it needs: between 0.1 and 1 gigabyte,
> 8 to 27 times less. It also processes values in batches rather than one row at a
> time. For "trips by hour" that makes the database-only gap 90 times: 13.9 seconds
> against 0.15.
>
> **[Slide 14]** Finally Celery: running a query asynchronously cost a median of 139 milliseconds
> on ClickHouse and 257 on PostgreSQL, about 94 to submit and 55 waiting in the
> queue. So async execution doesn't make queries faster; it makes long queries
> safe, because they no longer hold a web server thread or hit HTTP timeouts.
>
> [Speaker 5] will cover what happened with several users, and wrap up.

---

## Part 5: Concurrency, lessons learned, conclusion (Speaker 5, 12:00 – 15:00)

**Slides 15–18:** concurrent users (also talk through the limitations here) →
"Four lessons from building it" → conclusion with Q1–Q4 answered → thank you /
repository link.

> **[Slide 15]** In our last experiment, up to eight simulated users load the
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
> **[Still slide 15]** A few limits to keep in mind: everything ran on one laptop, so
> there's no network latency and all components share the CPU; "cold" only
> bypassed Superset's cache, not the databases' own memory; and we tested one
> workload of eight aggregate charts, which favours a column store.
>
> **[Slide 16]** Building it taught us a lot about Superset too. The official image
> ships with no database drivers, and the newest ClickHouse driver is rejected by
> Superset's own dependency rules, so we pinned versions from Superset's
> dependency file. Charts created through the API don't get the query definition
> the UI saves, so we had to build it ourselves. Exported dashboards leave out
> database passwords. And when we checked that both backends return the same data,
> differences in NULL sorting and floating-point rounding looked like errors but
> weren't. *(optional)* Our repository's CHALLENGES file documents sixteen of
> these.
>
> **[Slide 17]** So, our four questions. One: Superset adds about 200 to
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
> `docker compose up` and a few scripts. **[Slide 18]** Thank you.

---

## Timing checklist

- [ ] Each speaker has read their part aloud with a timer (target 2:45 – 3:00).
- [x] All five names are on the title slide of `Group27-presentation.pptx`.
- [ ] Part 2 demo recorded, edited to under 3:00, and placed in place of the screenshot slides.
- [ ] All five members speak; names on the title slide.

"""
E4: capture the SQL Superset generates for every chart on both backends, and
the database's query plan for it.

    docker compose run --rm tools python scripts/explain.py
    docker compose run --rm tools python scripts/explain.py --no-analyze   # plans only, no execution

For each of the 8 charts:
  1. Ask Superset for the chart's SQL (/api/v1/chart/data with result_type
     "query"): the same SQL the dashboard runs, but not executed.
  2. Save the PostgreSQL and ClickHouse versions side by side, plus a unified
     diff, so the report can show how Superset translates one chart
     definition into two SQL dialects.
  3. Ask each database how it runs that SQL:
       PostgreSQL  EXPLAIN (ANALYZE, BUFFERS, VERBOSE)  text + JSON
       ClickHouse  EXPLAIN indexes = 1, EXPLAIN PIPELINE, and the query's
                   own statistics from system.query_log (rows/bytes read,
                   duration, memory)

Output:
  results/sql/<label>/NN_<chart>.{postgresql,clickhouse}.sql
  results/sql/<label>/NN_<chart>.diff
  results/plans/<label>/NN_<chart>.postgresql.{txt,json}
  results/plans/<label>/NN_<chart>.clickhouse.txt
  results/explain_<label>_<timestamp>.csv      one row per chart: key plan numbers
  results/env_explain_<label>_<timestamp>.json
"""
import argparse
import difflib
import json
import os
import uuid

from common import (BACKENDS, admin_client, capture_environment, chart_sql, connect_clickhouse,
                    connect_postgres, dashboard_charts, default_label, results_path, slugify,
                    timestamp, write_csv)


def explain_postgres(conn, sql, analyze):
    """Return (text plan, json plan, summary numbers)."""
    opts = "ANALYZE, BUFFERS, VERBOSE" if analyze else "VERBOSE"
    with conn.cursor() as cur:
        cur.execute(f"EXPLAIN ({opts}, FORMAT TEXT) {sql}")
        text = "\n".join(r[0] for r in cur.fetchall())
        cur.execute(f"EXPLAIN ({opts}, FORMAT JSON) {sql}")
        plan = cur.fetchone()[0]
        if isinstance(plan, str):
            plan = json.loads(plan)
    top = plan[0]
    root = top["Plan"]
    node_types = set()

    def walk(node):
        node_types.add(node["Node Type"])
        for child in node.get("Plans", []):
            walk(child)
    walk(root)
    summary = {
        "pg_planning_ms": top.get("Planning Time"),
        "pg_execution_ms": top.get("Execution Time"),
        "pg_total_cost": root.get("Total Cost"),
        "pg_shared_hit_blocks": root.get("Shared Hit Blocks"),
        "pg_shared_read_blocks": root.get("Shared Read Blocks"),
        "pg_workers_launched": max((n.get("Workers Launched", 0) for n in _nodes(root)), default=0),
        "pg_node_types": " ".join(sorted(node_types)),
        # Did Postgres drop the LEFT JOIN to taxi_zones (join elimination)?
        "pg_join_eliminated": not any("Join" in t or t == "Nested Loop" for t in node_types),
    }
    return text, plan, summary


def _nodes(node):
    yield node
    for child in node.get("Plans", []):
        yield from _nodes(child)


def explain_clickhouse(client, sql, analyze):
    """Return (text plan, summary numbers)."""
    parts = []
    for kind in ("EXPLAIN indexes = 1", "EXPLAIN PIPELINE"):
        rows = client.query(f"{kind} {sql}").result_rows
        parts.append(f"-- {kind}\n" + "\n".join(r[0] for r in rows))
    summary = {}
    if analyze:
        # Run the query once with a unique tag, then read its statistics from
        # system.query_log (ClickHouse's equivalent of EXPLAIN ANALYZE numbers).
        tag = f"explain-{uuid.uuid4().hex}"
        client.query(sql, settings={"log_comment": tag})
        try:
            client.command("SYSTEM FLUSH LOGS")
            rows = client.query(
                "SELECT query_duration_ms, read_rows, read_bytes, result_rows, memory_usage "
                f"FROM system.query_log WHERE log_comment = '{tag}' AND type = 'QueryFinish' "
                "ORDER BY event_time_microseconds DESC LIMIT 1").result_rows
            if rows:
                dur, rrows, rbytes, res_rows, mem = rows[0]
                summary = {"ch_duration_ms": dur, "ch_read_rows": rrows, "ch_read_bytes": rbytes,
                           "ch_result_rows": res_rows, "ch_memory_bytes": mem}
                parts.append(f"-- system.query_log\n{json.dumps(summary, indent=2)}")
        except Exception as e:  # needs SYSTEM FLUSH LOGS privilege
            parts.append(f"-- system.query_log unavailable: {e}")
    return "\n\n".join(parts) + "\n", summary


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", default=default_label())
    parser.add_argument("--no-analyze", action="store_true",
                        help="only show plans; don't execute the queries")
    args = parser.parse_args()
    analyze = not args.no_analyze

    api = admin_client()
    charts = dashboard_charts(api)
    stamp = timestamp()
    sql_dir = f"results/sql/{args.label}"
    plan_dir = f"results/plans/{args.label}"
    os.makedirs(sql_dir, exist_ok=True)
    os.makedirs(plan_dir, exist_ok=True)
    env_path = capture_environment("explain", args.label, stamp, {"analyze": analyze})

    pg = connect_postgres()
    ch = connect_clickhouse()
    rows = []
    print(f"Capturing generated SQL and plans for {len(charts)} charts ({args.label})")
    for i, (name, ids) in enumerate(charts.items(), 1):
        base = f"{i:02d}_{slugify(name)}"
        sql = {b: chart_sql(api, ids[b]) for b in BACKENDS}
        for b in BACKENDS:
            with open(f"{sql_dir}/{base}.{b.lower()}.sql", "w") as f:
                f.write(f"-- {name} [{b}], generated by Superset (chart id {ids[b]})\n{sql[b]}\n")
        diff = list(difflib.unified_diff(
            sql["PostgreSQL"].splitlines(), sql["ClickHouse"].splitlines(),
            "postgresql.sql", "clickhouse.sql", lineterm=""))
        with open(f"{sql_dir}/{base}.diff", "w") as f:
            f.write("\n".join(diff) + "\n")

        pg_text, pg_json, pg_sum = explain_postgres(pg, sql["PostgreSQL"], analyze)
        with open(f"{plan_dir}/{base}.postgresql.txt", "w") as f:
            f.write(pg_text + "\n")
        with open(f"{plan_dir}/{base}.postgresql.json", "w") as f:
            json.dump(pg_json, f, indent=2)
        ch_text, ch_sum = explain_clickhouse(ch, sql["ClickHouse"], analyze)
        with open(f"{plan_dir}/{base}.clickhouse.txt", "w") as f:
            f.write(ch_text)

        changed = sum(1 for d in diff if d[:1] in "+-" and d[:3] not in ("+++", "---"))
        rows.append({"label": args.label, "timestamp": stamp, "chart": name,
                     "file": base, "pg_sql_chars": len(sql["PostgreSQL"]),
                     "ch_sql_chars": len(sql["ClickHouse"]), "diff_lines": changed,
                     **pg_sum, **ch_sum})
        print(f"  {name[:45]:<46} diff {changed:>2} lines   "
              f"PG exec {pg_sum.get('pg_execution_ms') or 0:>9.1f} ms   "
              f"CH {ch_sum.get('ch_duration_ms') or 0:>6} ms "
              f"read {(ch_sum.get('ch_read_bytes') or 0) / 1e6:>8.1f} MB")
    pg.close()
    ch.close()

    path = results_path("explain", args.label, stamp)
    write_csv(path, rows)
    print(f"\nWrote {sql_dir}/, {plan_dir}/\n      {path}\n      {env_path}")


if __name__ == "__main__":
    main()

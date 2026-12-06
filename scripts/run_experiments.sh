#!/usr/bin/env bash
# Phase 2: load one data size and run every experiment on it.
#   bash scripts/run_experiments.sh 1     # 1 month  (S)
#   bash scripts/run_experiments.sh 3     # 3 months (M)
#   bash scripts/run_experiments.sh 12    # 12 months (L)
# Options such as --reps go to the cache, direct SQL and SQL Lab benchmarks.
# The query-plan and concurrency runs use their own defaults.
set -euo pipefail
months="${1:?usage: run_experiments.sh <months> [--reps N]}"; shift || true
export MONTHS="$months"
run() { echo; echo ">>> $*"; docker compose run --rm tools python "$@"; }

bash scripts/host_info.sh
# Resolve the requested window inside Compose so .env and shell overrides work
# exactly as they do for load_data.py.
window_status=$(docker compose run --rm tools python -c '
import sys
sys.path.insert(0, "scripts")
from common import loaded_months
from load_data import months_to_load

months = months_to_load()
if not months:
    raise SystemExit("MONTHS must be positive")
if loaded_months() == (len(months), months[0], months[-1]):
    print("match")
' | tail -1)
if [ "$window_status" = "match" ]; then
  echo "Requested taxi data window already loaded; skipping load_data.py"
else
  run scripts/load_data.py
fi
run scripts/benchmark.py "$@"        # E2: Redis cache, PG vs CH
run scripts/explain.py               # E4: generated SQL + plans
run scripts/direct_sql.py "$@"       # E1: Superset overhead
run scripts/bench_sqllab.py "$@"     # E3: sync vs async (Celery)
run scripts/bench_concurrency.py     # E5: concurrent users
echo; echo "All experiments for MONTHS=$months done. Results are in results/."

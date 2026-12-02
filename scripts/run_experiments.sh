#!/usr/bin/env bash
# Phase 2: load one data size and run every experiment on it.
#   bash scripts/run_experiments.sh 1     # 1 month  (S)
#   bash scripts/run_experiments.sh 3     # 3 months (M)
#   bash scripts/run_experiments.sh 12    # 12 months (L)
# Extra arguments are passed to every Python script, e.g. --reps 10.
set -euo pipefail
months="${1:?usage: run_experiments.sh <months> [--reps N]}"; shift || true
export MONTHS="$months"
run() { echo; echo ">>> $*"; docker compose run --rm tools python "$@"; }

bash scripts/host_info.sh
# Skip the (slow) reload when exactly this many months are already loaded
loaded=$(docker compose run --rm tools python -c \
  "import sys; sys.path.insert(0, 'scripts'); import common; print(common.loaded_months()[0])" 2>/dev/null | tail -1)
if [ "$loaded" = "$months" ]; then
  echo "$months month(s) already loaded; skipping load_data.py"
else
  run scripts/load_data.py
fi
run scripts/benchmark.py "$@"        # E2: Redis cache, PG vs CH
run scripts/explain.py               # E4: generated SQL + plans
run scripts/direct_sql.py "$@"       # E1: Superset overhead
run scripts/bench_sqllab.py "$@"     # E3: sync vs async (Celery)
run scripts/bench_concurrency.py     # E5: concurrent users
echo; echo "All experiments for MONTHS=$months done. Results are in results/."

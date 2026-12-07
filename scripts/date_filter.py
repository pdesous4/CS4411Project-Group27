"""
file created by: tseaman
indexing test to see how a date filter changes query time

    docker compose run --rm tools python scripts/date_filter.py

for one chart (trips per day) on both backends, use three pickup-date ranges
(1 day, 1 week, all data) and time:
  superset the chart request with the date filter
  direct the SQL superset generated, run straight on the database
  noindex postgreSQL only, same SQL with index scans switched off for the session
superset's overhead = superset - direct. index benefit = noindex - direct

dates are in Jan 2025, works at every data size
Output: table in the terminal and results/datefilter_<label>_<timestamp>.csv
"""
import argparse
import copy
import statistics
import time

from common import (BACKENDS, admin_client, connect, connect_postgres, dashboard_charts,
                    default_label, results_path, run_sql, timestamp, write_csv)

def main():
    return

if __name__ == "__main__":
    main()

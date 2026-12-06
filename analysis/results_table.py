"""
Print the README's "Results from our run" table from the benchmark CSVs.

    python3 analysis/results_table.py              # cold (cache bypassed), all sizes
    python3 analysis/results_table.py --mode warm  # cached requests instead

Runs on the host with the standard library only (no pandas needed). Like
make_figures.py it uses the newest results/summary_<label>_<timestamp>.csv for
each data size (months1 / months3 / months12) and skips sizes not run yet, so
the README table and the report figures always come from the same files.

Output is a Markdown table (median ms per chart, backend and size, plus the
PostgreSQL / ClickHouse ratio at the largest size) followed by the files used
and how much each backend slowed down from the smallest to the largest size.
"""
import argparse
import csv
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "results")
LABELS = ["months1", "months3", "months12"]
SIZE = {"months1": "1 mo", "months3": "3 mo", "months12": "12 mo"}
BACKENDS = [("PostgreSQL", "PG"), ("ClickHouse", "CH")]


def latest(prefix, label, ext="csv"):
    """Newest results/<prefix>_<label>_<YYYYmmdd_HHMMSS>.<ext>, or None (same rule as make_figures.py)."""
    pat = re.compile(rf"^{re.escape(prefix)}_{label}_\d{{8}}_\d{{6}}\.{ext}$")
    files = sorted(f for f in os.listdir(RESULTS) if pat.match(f))
    return os.path.join(RESULTS, files[-1]) if files else None


def load_summary(path, mode):
    """({chart: {backend: median_ms}}, chart order, total_trips, reps) for one summary CSV."""
    medians, order, trips, reps = {}, [], 0, set()
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            if row["mode"] != mode:
                continue
            chart = row["chart"]
            if chart not in medians:
                medians[chart] = {}
                order.append(chart)
            medians[chart][row["backend"]] = float(row["median_ms"])
            trips = max(trips, int(row["total_trips"]))
            reps.add(row["reps"])
    return medians, order, trips, reps


def machine(label):
    """Short host description from the env JSON written next to the benchmark CSVs."""
    path = latest("env_benchmark", label, "json")
    if not path:
        return None
    with open(path) as f:
        m = json.load(f).get("machine", {})
    kernel = "WSL2" if "WSL2" in m.get("kernel", "") else m.get("kernel", "")
    return f"{m.get('cpu_model', '?')}, {m.get('logical_cpus', '?')} threads, {m.get('mem_total_gb', '?')} GB, {kernel}"


def fmt(ms):
    return f"{ms:,.0f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["cold", "warm"], default="cold")
    args = ap.parse_args()

    runs = {}
    for label in LABELS:
        path = latest("summary", label)
        if path:
            runs[label] = (path, *load_summary(path, args.mode))
    if not runs:
        raise SystemExit(f"no results/summary_<label>_*.csv files found in {RESULTS}")
    labels = list(runs)
    big = labels[-1]
    order = runs[big][2]

    head = ["Chart"] + [f"{short} {SIZE[l]}" for l in labels for _, short in BACKENDS] + [f"PG/CH @{SIZE[big].split()[0]}"]
    print("| " + " | ".join(head) + " |")
    print("|---|" + "---:|" * (len(head) - 1))
    totals = {(l, b): 0.0 for l in labels for b, _ in BACKENDS}
    for chart in order:
        cells = [chart]
        for l in labels:
            for b, _ in BACKENDS:
                ms = runs[l][1].get(chart, {}).get(b)
                cells.append(fmt(ms) if ms is not None else "–")
                totals[(l, b)] += ms or 0.0
        pg, ch = (runs[big][1][chart].get(b) for b, _ in BACKENDS)
        cells.append(f"{pg / ch:.1f}×" if pg and ch else "–")
        print("| " + " | ".join(cells) + " |")
    cells = ["**Whole dashboard (sum)**"]
    for l in labels:
        cells += [f"**{fmt(totals[(l, b)])}**" for b, _ in BACKENDS]
    cells.append(f"**{totals[(big, 'PostgreSQL')] / totals[(big, 'ClickHouse')]:.1f}×**")
    print("| " + " | ".join(cells) + " |")

    print()
    for l in labels:
        path, _, _, trips, reps = runs[l]
        print(f"{SIZE[l]:>5}: {trips:,} trips, reps={'/'.join(sorted(reps))}, {os.path.relpath(path, ROOT)}")
    small = labels[0]
    if big != small:
        rows = runs[big][3] / runs[small][3]
        ratio = ", ".join(f"{b} {totals[(big, b)] / totals[(small, b)]:.1f}×" for b, _ in BACKENDS)
        print(f"{SIZE[small]} -> {SIZE[big]}: {rows:.0f}× more rows; whole-dashboard time {SIZE[big]} / {SIZE[small]}: {ratio}")
    host = machine(big)
    if host:
        print(f"host: {host}")


if __name__ == "__main__":
    main()

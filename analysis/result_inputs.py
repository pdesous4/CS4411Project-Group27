"""Find the result files for a new analysis or the submitted December study."""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "results")
LABELS = ("months1", "months3", "months12")

# Each experiment ran separately at each size. Related files from one run
# (for example direct timings, summary and environment) share its timestamp.
PUBLISHED_RUNS = {
    "benchmark": ("20261202_044724", "20261202_040936", "20261202_012635"),
    "direct": ("20261202_045118", "20261202_041523", "20261202_015600"),
    "sqllab": ("20261202_045712", "20261202_042645", "20261202_022710"),
    "concurrency": ("20261202_050213", "20261202_043458", "20261202_025059"),
    "explain": ("20261202_045032", "20261202_041409", "20261202_013711"),
}
EXPERIMENT = {
    "summary": "benchmark",
    "env_benchmark": "benchmark",
    "direct": "direct",
    "direct_summary": "direct",
    "env_direct": "direct",
    "sqllab_summary": "sqllab",
    "concurrency_summary": "concurrency",
    "explain": "explain",
}


def result_path(prefix, label, ext="csv", *, published=False):
    """Return a pinned result path or the newest matching result, if any."""
    if published:
        timestamp = PUBLISHED_RUNS[EXPERIMENT[prefix]][LABELS.index(label)]
        path = os.path.join(RESULTS, f"{prefix}_{label}_{timestamp}.{ext}")
        if not os.path.isfile(path):
            raise SystemExit(f"Missing published result: {os.path.relpath(path, ROOT)}")
        return path

    pattern = re.compile(rf"{re.escape(prefix)}_{re.escape(label)}_\d{{8}}_\d{{6}}\.{re.escape(ext)}")
    newest = max((name for name in os.listdir(RESULTS) if pattern.fullmatch(name)), default=None)
    return os.path.join(RESULTS, newest) if newest else None

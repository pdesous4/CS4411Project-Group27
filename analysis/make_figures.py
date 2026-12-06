"""
Turn the CSVs in results/ into the report's figures and tables.

    python3 -m venv .venv && .venv/bin/pip install -r analysis/requirements.txt
    .venv/bin/python analysis/make_figures.py --published

Runs on the host (not in Docker). For every result type it uses the newest
file of each data size (label months1 / months3 / months12) and skips sizes
that have not been run yet. Use --published to use the committed December
runs regardless of any newer results.

Output (vector PDF for LaTeX + PNG preview):
  docs-and-reports/final-report/figures/
    fig_overhead_months12      E1  per chart: database time + Superset overhead (IQR whiskers)
    fig_dashboard_breakdown    E1+E2  whole dashboard per size: DB / overhead / cached (IQR whiskers)
    fig_scaling                E1+E2  whole-dashboard time vs. rows
    fig_async                  E3  async - sync vs. query length
    fig_concurrency_latency    E5  dashboard load time vs. users
    fig_concurrency_throughput E5  dashboard loads per second vs. users
    fig_speedup                E2  PostgreSQL / ClickHouse time per chart and size
    tab_overhead.tex, tab_explain.tex, tab_sizes.tex   LaTeX table bodies
"""
import argparse
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

if __package__:
    from .result_inputs import LABELS, RESULTS, ROOT, result_path
else:
    from result_inputs import LABELS, RESULTS, ROOT, result_path
OUT = os.path.join(ROOT, "docs-and-reports", "final-report", "figures")
SIZE = {"months1": "S (1 mo)", "months3": "M (3 mo)", "months12": "L (12 mo)"}
BACKENDS = ["PostgreSQL", "ClickHouse"]

# Validated categorical pair (dataviz validator: CVD dE 24.7, normal dE 33.6)
COLOR = {"PostgreSQL": "#2a78d6", "ClickHouse": "#eb6834"}
OVERHEAD = "#a3a29c"      # neutral: Superset's share, same on both backends
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"
SEQ = {"months1": "#a9c8ee", "months3": "#5f9be0", "months12": "#1b5cab"}  # one hue, light->dark
MODE_STYLE = {"api_cold": ("-", "Superset, cache bypassed"),
              "api_warm": (":", "Superset, cached"),
              "direct": ("--", "Direct SQL (no Superset)")}

SHORT = {"Trip distance distribution (1-mile bins, 30 = 30+)": "Trip distance histogram",
         "Average fare by pickup borough": "Avg fare by borough",
         "Trips by pickup zone": "Per-zone table"}

plt.rcParams.update({
    "font.family": "serif", "font.size": 8.5, "axes.titlesize": 9, "axes.labelsize": 8.5,
    "axes.edgecolor": INK2, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "axes.axisbelow": True,
    "legend.frameon": False, "figure.dpi": 150, "savefig.bbox": "tight",
    "lines.linewidth": 2, "lines.markersize": 5,
})
WIDTH = 5.8  # inches, about \textwidth of the report


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def load(prefix, published):
    """Concatenate the selected files, with a `label` column for each size."""
    frames = []
    for label in LABELS:
        path = result_path(prefix, label, published=published)
        if path:
            df = pd.read_csv(path)
            df["label"] = label
            frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def trips_per_label(published):
    out = {}
    for label in LABELS:
        path = (result_path("env_direct", label, "json", published=published)
                or result_path("env_benchmark", label, "json", published=published))
        if path:
            with open(path) as f:
                rows = json.load(f).get("postgres", {}).get("trips_rows")
            if rows:
                out[label] = rows
    if len(out) < len(LABELS):  # older runs: the benchmark summary has total_trips
        s = load("summary", published)
        for label, g in s.groupby("label"):
            out.setdefault(label, int(g["total_trips"].max()))
    return out


def short(name):
    return SHORT.get(name, name)


def save(fig, name):
    os.makedirs(OUT, exist_ok=True)
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(OUT, f"{name}.{ext}"))
    plt.close(fig)
    print(f"  {name}")


def iqr(series):
    """(25th, 75th) percentile of a series of repetitions."""
    return series.quantile(0.25), series.quantile(0.75)


def whisker(ax, center, lo, hi, horizontal=True):
    """Thin I-shaped whisker from lo to hi at `center` (a bar's position)."""
    kw = dict(color=INK, linewidth=0.9, capsize=2.5, capthick=0.9, fmt="none", zorder=3)
    mid, err = (lo + hi) / 2, [[(hi - lo) / 2], [(hi - lo) / 2]]
    if horizontal:
        ax.errorbar(mid, center, xerr=err, **kw)
    else:
        ax.errorbar(center, mid, yerr=err, **kw)


def fmt_ms(v):
    return f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms"


# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------
def fig_overhead(direct, raw, label="months12"):
    d = direct[direct.label == label]
    r = raw[raw.label == label] if not raw.empty else raw
    if d.empty:
        return
    charts = list(dict.fromkeys(d.chart))
    fig, axes = plt.subplots(1, 2, figsize=(WIDTH, 3.0), sharey=True)
    for ax, backend in zip(axes, BACKENDS):
        b = d[d.backend == backend].set_index("chart").loc[charts]
        y = range(len(charts))[::-1]
        db = b.direct_newconn_median_ms
        over = b.overhead_ms.clip(lower=0)
        ax.barh(y, db, color=COLOR[backend], height=0.62, label="Database")
        ax.barh(y, over, left=db, color=OVERHEAD, height=0.62, label="Superset overhead",
                edgecolor="white", linewidth=1)
        ends = (db + over).copy()
        if not r.empty:
            # spread over the 10 repetitions: API time at the bar's end, direct time
            # at the end of the database segment
            for yi, chart in zip(y, charts):
                rc = r[(r.backend == backend) & (r.chart == chart)]
                for method in ("api", "direct_newconn"):
                    lo, hi = iqr(rc[rc["method"] == method].ms)
                    whisker(ax, yi, lo, hi)
                    ends[chart] = max(ends[chart], hi)
        for yi, total, o in zip(y, ends, b.overhead_ms):
            ax.text(total, yi, f"  {o:+.0f} ms".replace("-", "\u2212"), va="center",
                    fontsize=7, color=INK2)
        ax.set_title(f"{backend}", color=INK, loc="left")
        ax.set_xlabel("Median time per chart (ms)")
        ax.grid(axis="y", visible=False)
        ax.set_xlim(0, ends.max() * 1.3)
    axes[0].set_yticks(list(range(len(charts))[::-1]), [short(c) for c in charts])
    handles, names = axes[0].get_legend_handles_labels()
    fig.legend(handles, names, loc="lower center", ncol=2, fontsize=7.5,
               bbox_to_anchor=(0.5, -0.13))
    fig.suptitle(f"Where a chart's time goes, {SIZE[label]} (panels use different scales)",
                 x=0.01, y=1.05, ha="left", fontsize=9.5, color=INK)
    save(fig, f"fig_overhead_{label}")


def dashboard_totals(direct, summary):
    """Whole-dashboard sums of medians per label and backend."""
    rows = []
    for (label, backend), g in direct.groupby(["label", "backend"]):
        warm = summary[(summary.label == label) & (summary.backend == backend)
                       & (summary["mode"] == "warm")]
        rows.append({"label": label, "backend": backend,
                     "api": g.api_median_ms.sum(), "db": g.direct_newconn_median_ms.sum(),
                     "db_persistent": g.direct_median_ms.sum(),
                     "cached": warm.median_ms.sum() if not warm.empty else float("nan")})
    t = pd.DataFrame(rows)
    if not t.empty:
        t["overhead"] = t.api - t.db
        t["overhead_pct"] = 100 * t.overhead / t.api
    return t


def fig_dashboard_breakdown(totals, raw):
    if totals.empty:
        return
    labels = [lb for lb in LABELS if lb in set(totals.label)]
    fig, axes = plt.subplots(1, 2, figsize=(WIDTH, 2.6))
    for ax, backend in zip(axes, BACKENDS):
        t = totals[totals.backend == backend].set_index("label").reindex(labels)
        x = range(len(labels))
        ax.bar(x, t.db / 1000, color=COLOR[backend], width=0.6, label="Database")
        ax.bar(x, t.overhead.clip(lower=0) / 1000, bottom=t.db / 1000, color=OVERHEAD,
               width=0.6, label="Superset overhead", edgecolor="white", linewidth=1)
        tops = t.api.copy()
        if not raw.empty:
            # spread of the whole-dashboard API time: sum the 8 charts per repetition
            for xi, lb in zip(x, labels):
                rb = raw[(raw.label == lb) & (raw.backend == backend) & (raw["method"] == "api")]
                if rb.empty:
                    continue
                lo, hi = iqr(rb.groupby("rep").ms.sum())
                whisker(ax, xi, lo / 1000, hi / 1000, horizontal=False)
                tops[lb] = max(tops[lb], hi)
        for xi, (top, pct) in enumerate(zip(tops, t.overhead_pct)):
            ax.text(xi, top / 1000, f"{pct:.0f}%\n", ha="center", va="bottom", fontsize=7,
                    color=INK2)
        ax.set_xticks(list(x), [f"{SIZE[lb].split()[0]}\ncached\n{c / 1000:.1f} s" if pd.notna(c)
                                else SIZE[lb] for lb, c in zip(labels, t.cached)], fontsize=7.5)
        ax.set_xlabel("Data size (S 1 mo, M 3 mo, L 12 mo)", fontsize=7.5)
        ax.set_ylabel("Whole dashboard (s)")
        ax.set_title(backend, loc="left", color=INK)
        ax.grid(axis="x", visible=False)
        ax.set_ylim(0, tops.max() / 1000 * 1.25)
    handles, names = axes[0].get_legend_handles_labels()
    fig.legend(handles, names, loc="lower center", ncol=2, fontsize=7.5,
               bbox_to_anchor=(0.5, -0.12))
    fig.suptitle("Loading all 8 charts uncached (sum of medians); % = Superset's share",
                 x=0.01, ha="left", fontsize=9.5, color=INK)
    fig.tight_layout()
    save(fig, "fig_dashboard_breakdown")


def fig_scaling(totals, trips):
    t = totals[totals.label.isin(trips)].copy()
    if t.label.nunique() < 2:
        return
    t["rows"] = t.label.map(trips)
    fig, ax = plt.subplots(figsize=(WIDTH * 0.62, 2.8))
    for backend in BACKENDS:
        b = t[t.backend == backend].sort_values("rows")
        for col, style, name, marker in (("api", "-", "through Superset", "o"),
                                         ("db", "--", "direct SQL", "o"),
                                         ("cached", ":", "cached (Redis)", "s")):
            ax.plot(b.rows, b[col] / 1000, style, color=COLOR[backend], marker=marker,
                    markersize=5 if marker == "o" else 4, label=f"{backend}, {name}")
    ax.legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.02, 1.0), handlelength=3)
    ticks = sorted(t.rows.unique())
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xticks(ticks)
    ax.set_xticklabels([f"{r / 1e6:.1f}M" for r in ticks])
    ax.xaxis.set_minor_locator(plt.NullLocator())
    ax.set_xlabel("Trips in the database")
    ax.set_ylabel("Whole dashboard (s, log)")
    ax.set_title("Dashboard time vs. data size", loc="left", color=INK)
    save(fig, "fig_scaling")


def fig_async(sqllab):
    if sqllab.empty:
        return
    piv = sqllab.pivot_table(index=["label", "backend", "query"], columns="mode",
                             values="median_ms").reset_index()
    piv["extra"] = piv["async"] - piv["sync"]
    fig, ax = plt.subplots(figsize=(WIDTH * 0.62, 2.8))
    ax.axhline(0, color=INK2, linewidth=0.8)
    for backend in BACKENDS:
        b = piv[piv.backend == backend]
        ax.scatter(b["sync"], b.extra, s=22, color=COLOR[backend], label=backend,
                   edgecolor="white", linewidth=0.8)
    ax.set_xscale("log")
    ax.set_xlabel("Synchronous time (ms, log)")
    ax.set_ylabel("Async minus sync (ms)")
    ax.set_title("Cost of running through Celery", loc="left", color=INK)
    ax.legend(fontsize=7.5)
    save(fig, "fig_async")


def fig_concurrency(conc, label="months12"):
    c = conc[conc.label == label]
    if c.empty:
        return
    for metric, ylabel, name, log in (
            ("load_median_ms", "Median dashboard load (s, log)", "latency", True),
            ("throughput_loads_per_s", "Dashboard loads per second", "throughput", False)):
        fig, axes = plt.subplots(1, 2, figsize=(WIDTH, 2.6))
        for ax, backend in zip(axes, BACKENDS):
            b = c[c.backend == backend]
            for mode, (style, mname) in MODE_STYLE.items():
                m = b[b["mode"] == mode].sort_values("users")
                if m.empty:
                    continue
                y = m[metric] / 1000 if metric.endswith("_ms") else m[metric]
                ax.plot(m.users, y, style, color=COLOR[backend], marker="o")
                # stagger the two upper labels so they don't collide
                dy = {"api_cold": 6, "direct": -6, "api_warm": 0}[mode]
                ax.annotate({"api_cold": "Superset", "api_warm": "Superset, cached",
                             "direct": "Direct SQL"}[mode],
                            (m.users.iloc[-1], y.iloc[-1]), xytext=(5, dy),
                            textcoords="offset points", va="center", fontsize=6.5, color=INK2)
                # mark levels where some requests failed (counted in the load time)
                for u, yy, n in zip(m.users, y, m.errors):
                    if n:
                        ax.annotate(f"{n} failed", (u, yy), xytext=(-24, -26),
                                    textcoords="offset points", ha="center", va="center",
                                    fontsize=6, color=INK2,
                                    arrowprops=dict(arrowstyle="-", color=INK2, lw=0.6,
                                                    shrinkA=1, shrinkB=3))
            ax.set_xscale("log", base=2)
            ax.set_xticks(sorted(b.users.unique()), [str(u) for u in sorted(b.users.unique())])
            if log:
                ax.set_yscale("log")
            ax.set_xlabel("Simultaneous users")
            ax.set_ylabel(ylabel)
            ax.set_title(backend, loc="left", color=INK)
            ax.set_xlim(right=ax.get_xlim()[1] * 1.9)
        fig.suptitle(f"Concurrent users, {SIZE[label]}", x=0.01, ha="left", fontsize=9.5,
                     color=INK)
        fig.tight_layout()
        save(fig, f"fig_concurrency_{name}")


def fig_speedup(summary):
    cold = summary[summary["mode"] == "cold"]
    if cold.empty:
        return
    piv = cold.pivot_table(index=["label", "chart"], columns="backend",
                           values="median_ms").reset_index()
    piv["ratio"] = piv.PostgreSQL / piv.ClickHouse
    labels = [lb for lb in LABELS if lb in set(piv.label)]
    charts = list(dict.fromkeys(cold[cold.label == labels[-1]].chart))
    fig, ax = plt.subplots(figsize=(WIDTH, 2.8))
    w = 0.8 / len(labels)
    for i, lb in enumerate(labels):
        p = piv[piv.label == lb].set_index("chart").reindex(charts)
        x = [j + (i - (len(labels) - 1) / 2) * w for j in range(len(charts))]
        ax.bar(x, p.ratio, width=w - 0.03, color=SEQ[lb], label=SIZE[lb])
    ax.axhline(1, color=INK2, linewidth=0.8)
    ax.set_xticks(range(len(charts)), [short(c) for c in charts], rotation=30, ha="right")
    ax.set_ylabel("PostgreSQL time / ClickHouse time")
    ax.set_title("How many times slower PostgreSQL is (through Superset, cache bypassed)",
                 loc="left", color=INK)
    ax.grid(axis="x", visible=False)
    ax.legend(fontsize=7.5)
    save(fig, "fig_speedup")


# ---------------------------------------------------------------------------
# Tables (LaTeX bodies to \input inside a tabular)
# ---------------------------------------------------------------------------
def tex(text):
    """Escape LaTeX special characters in labels (e.g. the % in "Tip % by payment type")."""
    for ch in "%&#_$":
        text = text.replace(ch, "\\" + ch)
    return text


def write_table(name, lines):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, name), "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"  {name}")


def tables(totals, trips, explain):
    if not totals.empty:
        lines = []
        for lb in LABELS:
            for backend in BACKENDS:
                r = totals[(totals.label == lb) & (totals.backend == backend)]
                if r.empty:
                    continue
                r = r.iloc[0]
                lines.append(f"{SIZE[lb]} & {backend} & {r.api / 1000:.2f} & {r.db / 1000:.2f} & "
                             f"{r.overhead / 1000:.2f} & {r.overhead_pct:.1f}\\% & "
                             f"{r.cached:.0f} \\\\")
        write_table("tab_overhead.tex", lines)
    if trips:
        write_table("tab_sizes.tex", [f"{SIZE[lb]} & {trips[lb]:,} \\\\" for lb in LABELS
                                      if lb in trips])
    e = explain[explain.label == "months12"] if not explain.empty else explain
    if not e.empty:
        lines = []
        for _, r in e.iterrows():
            lines.append(f"{tex(short(r.chart))} & {'yes' if r.pg_join_eliminated else 'no'} & "
                         f"{r.pg_execution_ms / 1000:.2f} & {r.ch_duration_ms / 1000:.2f} & "
                         f"{r.ch_read_bytes / 1e6:,.0f} \\\\")
        write_table("tab_explain.tex", lines)


def main():
    parser = argparse.ArgumentParser(description="Regenerate the report figures and tables.")
    parser.add_argument("--published", action="store_true", help="use the committed December runs")
    published = parser.parse_args().published

    print(f"Reading {RESULTS}\nWriting {OUT}")
    direct = load("direct_summary", published)
    summary = load("summary", published)
    raw_direct = load("direct", published)  # one row per repetition, for the whiskers
    sqllab = load("sqllab_summary", published)
    conc = load("concurrency_summary", published)
    explain = load("explain", published)
    trips = trips_per_label(published)
    totals = dashboard_totals(direct, summary) if not direct.empty else pd.DataFrame()

    fig_overhead(direct, raw_direct) if not direct.empty else None
    fig_dashboard_breakdown(totals, raw_direct)
    fig_scaling(totals, trips) if not totals.empty else None
    fig_async(sqllab)
    fig_concurrency(conc) if not conc.empty else None
    fig_speedup(summary) if not summary.empty else None
    tables(totals, trips, explain)


if __name__ == "__main__":
    main()

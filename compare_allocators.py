#!/usr/bin/env python3
"""Compare three sequential allocator benchmark runs on one RSS timeline."""

import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median

from plot_rss import MIB, PlotRun, draw, read_points


MODES = (
    ("system", "System allocator", "system", None),
    ("jemalloc-default", "jemalloc defaults", "jemalloc", None),
    ("jemalloc-retain-false", "jemalloc", "jemalloc", False),
)
CORPUS_FIELDS = (
    "root", "head", "platform", "files", "header_language",
    "parser_interval_ms", "python_interval_ms",
)


def read_json(path):
    return json.loads(path.read_text())


def read_run(directory, mode):
    name, label, allocator, retain = mode
    run_dir = directory / name
    info = read_json(directory / f"{name}-allocator.json")
    if info.get("allocator") != allocator:
        raise ValueError(f"{name} allocator configuration differs from the expected value")
    if allocator == "jemalloc":
        effective_retain = info.get("retain")
        if not isinstance(effective_retain, bool) or (retain is not None and effective_retain != retain):
            raise ValueError(f"{name} retain configuration differs from the expected value")
        label += f" · retain:{str(effective_retain).lower()}"
    summary = read_json(run_dir / "summary.json")
    with (run_dir / "files.csv").open(newline="", encoding="utf-8", errors="surrogateescape") as source:
        files = list(csv.DictReader(source))
    if len(files) != summary["files"] or summary["failed"]:
        raise ValueError(f"{name} did not complete successfully")
    return run_dir, label, info, summary, files


def compare(directory):
    runs = [read_run(directory, mode) for mode in MODES]
    system_summary = runs[0][3]
    if any(summary.get(key) != system_summary.get(key) for _, _, _, summary, _ in runs
           for key in CORPUS_FIELDS):
        raise ValueError("runs must have matching corpus and sampling settings")
    if runs[1][2]["version"] != runs[2][2]["version"]:
        raise ValueError("the jemalloc runs use different versions")

    keys = ("file_id", "path", "language", "exit_code")
    paired_path = directory / "per-file-peaks.csv"
    with paired_path.open("w", newline="", encoding="utf-8", errors="surrogateescape") as stream:
        writer = csv.writer(stream)
        writer.writerow((*keys, *(f"{mode[0]}_peak_rss_bytes" for mode in MODES)))
        for group in zip(*(files for _, _, _, _, files in runs), strict=True):
            identity = tuple(group[0][key] for key in keys)
            if any(tuple(row[key] for key in keys) != identity for row in group):
                raise ValueError(f"run files or parse results differ for {identity[1]}")
            writer.writerow((*identity, *(row["peak_rss_bytes"] for row in group)))

    total_time = 0.0
    plot_runs = []
    stats = []
    for run_dir, label, info, summary, files in runs:
        duration = summary["elapsed_s"]
        points = read_points(run_dir, 0.0, duration)
        aligned = [[(elapsed + total_time, rss) for elapsed, rss in series]
                   for series in points]
        plot_runs.append(PlotRun(total_time, total_time + duration, label, *aligned))
        total_time += duration
        peaks = sorted(int(row["peak_rss_bytes"]) for row in files)
        stats.append({
            "run": run_dir.name, **info, "elapsed_s": duration, "files": len(files),
            "syntax_recovery": summary["recovered"],
            "median_parser_peak_rss_mib": median(peaks) / MIB,
            "p95_parser_peak_rss_mib": peaks[math.ceil(0.95 * len(peaks)) - 1] / MIB,
            "p99_parser_peak_rss_mib": peaks[math.ceil(0.99 * len(peaks)) - 1] / MIB,
            "max_parser_peak_rss_mib": peaks[-1] / MIB,
            "max_parser_peak_path": summary["max_parser_peak_path"],
            "max_sampled_python_rss_mib": summary["python_peak_sampled_rss_bytes"] / MIB,
        })
    subtitle = f"{system_summary['files']:,} files per run"
    if system_summary.get("head"):
        subtitle += f" · {system_summary['head'][:12]}"
    subtitle += " · one parser process at a time"
    draw(plot_runs, subtitle, directory / "rss-comparison.svg", linear=True)
    stats_json = json.dumps(stats, indent=2) + "\n"
    (directory / "comparison.json").write_text(stats_json)
    print(stats_json, end="")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    try:
        compare(args.directory)
    except (OSError, ValueError) as error:
        cli.error(str(error))

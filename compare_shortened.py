#!/usr/bin/env python3
"""Compare complete LLVM benchmark runs on original and shortened inputs."""

import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median

from plot_rss import MIB, PlotRun, draw, read_points, render


MATCH_KEYS = ("root", "head", "platform", "header_language", "files",
              "parser_interval_ms", "python_interval_ms")
ROW_KEYS = ("file_id", "path", "language")


def read_json(path):
    return json.loads(path.read_text())


def read_files(directory):
    with (directory / "files.csv").open(newline="", encoding="utf-8", errors="surrogateescape") as stream:
        return list(csv.DictReader(stream))


def elapsed(row):
    return float(row["end_s"]) - float(row["start_s"])


def peak(row):
    return int(row["peak_rss_bytes"])


def run_metrics(summary, rows):
    peaks = sorted(map(peak, rows))
    return {
        "elapsed_s": summary["elapsed_s"],
        "median_parser_peak_rss_mib": median(peaks) / MIB,
        "p95_parser_peak_rss_mib": peaks[math.ceil(0.95 * len(peaks)) - 1] / MIB,
        "p99_parser_peak_rss_mib": peaks[math.ceil(0.99 * len(peaks)) - 1] / MIB,
        "max_parser_peak_rss_mib": peaks[-1] / MIB,
        "max_parser_peak_path": max(rows, key=peak)["path"],
        "python_peak_sampled_rss_mib": summary["python_peak_sampled_rss_bytes"] / MIB,
        "parser_peaks_at_least_45_mib": sum(n >= 45 * MIB for n in peaks),
        "recovered": summary["recovered"],
        "failed": summary["failed"],
    }


def compare(original, shortened):
    before_summary = read_json(original / "summary.json")
    after_summary = read_json(shortened / "summary.json")
    for key in MATCH_KEYS:
        if before_summary.get(key) != after_summary.get(key):
            raise ValueError(f"benchmark settings differ for {key}")
    stage = read_json(shortened / "preprocessing.json")
    changed = {row["path"]: row for row in stage}
    if changed.keys() != set(after_summary["replacement_files"]):
        raise ValueError("staged files differ from the benchmark replacement list")
    before = read_files(original)
    after = read_files(shortened)
    if len(before) != len(after) or len(before) != after_summary["files"]:
        raise ValueError("file count does not match the summaries")
    pairs = list(zip(before, after, strict=True))
    if any(any(a[key] != b[key] for key in ROW_KEYS) for a, b in pairs):
        raise ValueError("benchmarks used different files, order, or grammars")

    per_file = shortened / "paired-files.csv"
    with per_file.open("w", newline="", encoding="utf-8", errors="surrogateescape") as stream:
        writer = csv.writer(stream)
        writer.writerow((*ROW_KEYS, "shortened", "original_parser_elapsed_s",
                         "shortened_parser_elapsed_s", "original_peak_rss_bytes",
                         "shortened_peak_rss_bytes", "original_exit_code", "shortened_exit_code"))
        for a, b in pairs:
            writer.writerow((*(b[key] for key in ROW_KEYS), b["path"] in changed,
                             f"{elapsed(a):.9f}", f"{elapsed(b):.9f}", peak(a), peak(b),
                             a["exit_code"], b["exit_code"]))

    short_pairs = [(a, b) for a, b in pairs if b["path"] in changed]
    comparison = {
        "files_per_run": len(pairs),
        "original": run_metrics(before_summary, before),
        "shortened": run_metrics(after_summary, after),
        "file_exit_code_changes": sum(a["exit_code"] != b["exit_code"] for a, b in pairs),
        "preprocessor_child_wall_s": sum(row["wall_s"] for row in stage),
        "preprocessor_max_child_peak_rss_mib": max(peak(row) for row in stage) / MIB,
        "original_parser_wall_s_for_replaced_files": sum(elapsed(a) for a, _ in short_pairs),
        "shortened_parser_wall_s_for_replaced_files": sum(elapsed(b) for _, b in short_pairs),
        "replacements": [
            {"path": b["path"], "original_bytes": changed[b["path"]]["source_bytes"],
             "shortened_bytes": changed[b["path"]]["output_bytes"],
             "original_peak_rss_mib": peak(a) / MIB, "shortened_peak_rss_mib": peak(b) / MIB}
            for a, b in short_pairs
        ],
    }
    if after_summary.get("head"):
        comparison["head"] = after_summary["head"]
    (shortened / "comparison.json").write_text(json.dumps(comparison, indent=2) + "\n")

    original_end = before_summary["elapsed_s"]
    shortened_end = after_summary["elapsed_s"]
    original_plot = PlotRun(0.0, original_end, "Original LLVM checkout",
                            *read_points(original, 0.0, original_end))
    shifted = [[(t + original_end, rss) for t, rss in points]
               for points in read_points(shortened, 0.0, shortened_end)]
    after_plot = PlotRun(original_end, original_end + shortened_end,
                         "LLVM with generated tables shortened", *shifted)
    subtitle = f"{len(pairs):,} files per run"
    if after_summary.get("head"):
        subtitle += f" · {after_summary['head'][:12]}"
    subtitle += f" · {len(changed)} shortened copies"
    draw([original_plot, after_plot], subtitle,
         shortened / "rss-comparison.svg", linear=True,
         title="Tree-sitter RSS before and after shortening generated LLVM tables")
    original_peaks = [(float(a["end_s"]), peak(a)) for a, _ in pairs if peak(a)]
    shortened_peaks = [(float(a["end_s"]), peak(b)) for a, b in pairs if peak(b)]
    overlay = [
        PlotRun(0.0, original_end, "Original source", [], original_peaks),
        PlotRun(0.0, original_end, "Shortened tables", [], shortened_peaks),
    ]
    draw(overlay, subtitle + " · paired by source file", shortened / "rss-overlay.svg",
         linear=True, title="Parser peak RSS with and without shortened tables", overlay=True)
    render(shortened, shortened / "rss-linear.svg", linear=True)
    print(json.dumps(comparison, indent=2))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("original", type=Path)
    cli.add_argument("shortened", type=Path)
    args = cli.parse_args()
    try:
        compare(args.original, args.shortened)
    except (OSError, ValueError) as error:
        cli.error(str(error))

#!/usr/bin/env python3
"""Run one native Tree-sitter process per file and measure its RSS."""

import argparse
import csv
import ctypes
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
from tempfile import mkdtemp
import time

HERE = Path(__file__).resolve().parent
MIB = 1024 ** 2
DEFAULT_MALLOC_CONF = "dirty_decay_ms:0,muzzy_decay_ms:0"
CPP_EXTENSIONS = set(
    ".C .H .cc .cp .cpp .cxx .c++ .hh .hp .hpp .hxx .h++ .ipp .inl .tcc "
    ".tpp .ixx .cppm .ccm .cxxm .c++m .mpp .inc .def".split()
)


def default_binary():
    build = HERE / "build"
    selection = build / "benchmark-parser.txt"
    if selection.is_file():
        names = (selection.read_text(encoding="utf-8").strip(),)
    else:
        names = ("ts_parse_jemalloc", "ts_parse")
    for name in names:
        for directory in (build, build / "Release"):
            candidate = directory / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    return build / names[0]


def parser_environment():
    environment = os.environ.copy()
    config = environment.setdefault("MALLOC_CONF", DEFAULT_MALLOC_CONF)
    # jemalloc's symbol prefix also changes the name of its environment variable.
    environment["TS_JE_MALLOC_CONF"] = ",".join(
        filter(None, (config, environment.get("TS_JE_MALLOC_CONF")))
    )
    return environment


def linux_peak_report(report):
    value = report.strip()
    if not value.isdigit():
        raise ValueError("expected a Linux parser VmHWM report in bytes")
    return int(value)


class MacRusage(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "user_time", "system_time", "package_idle_wakeups", "interrupt_wakeups",
            "pageins", "wired_size", "resident_size", "physical_footprint",
            "start_time", "exit_time",
        )
    ]


def rss_reader():
    if sys.platform == "darwin":
        proc = ctypes.CDLL("/usr/lib/libSystem.B.dylib").proc_pid_rusage
        proc.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.POINTER(MacRusage))
        proc.restype = ctypes.c_int
        info = MacRusage()

        def read(pid):
            if proc(pid, 0, ctypes.byref(info)) == 0 and info.resident_size:
                return info.resident_size
            return None

        return read

    if sys.platform == "linux":
        def read(pid):
            try:
                with open(f"/proc/{pid}/status", "rb") as status:
                    for line in status:
                        if line.startswith(b"VmRSS:"):
                            return int(line.split()[1]) * 1024
            except (FileNotFoundError, ProcessLookupError):
                pass
            return None

        return read

    raise SystemExit("RSS sampling requires macOS or Linux")


def source_files(root, header_language, excluded_dirs=()):
    excluded = set(excluded_dirs)
    files = []

    def walk_error(error):
        raise error

    for directory, subdirs, names in os.walk(root, onerror=walk_error, followlinks=False):
        directory = Path(directory)
        subdirs[:] = [name for name in subdirs
                      if name not in {".git", ".hg", ".svn"} and directory / name not in excluded]
        for name in names:
            suffix = os.path.splitext(name)[1]
            if suffix == ".c":
                language = "c"
            elif suffix.lower() == ".h" and suffix != ".H":
                language = header_language
            elif suffix in CPP_EXTENSIONS or suffix.lower() in CPP_EXTENSIONS:
                language = "cpp"
            else:
                continue
            path = directory / name
            try:
                if stat.S_ISREG(path.lstat().st_mode):
                    files.append((path.relative_to(root).as_posix(), language))
            except FileNotFoundError:
                continue
    return sorted(files)


class Timeline:
    def __init__(self, writer, read_rss, interval):
        self.writer = writer
        self.read_rss = read_rss
        self.interval = interval
        self.start = time.perf_counter()
        self.parent = os.getpid()
        self.parent_peak = 0
        self.next_parent_sample = 0

    def elapsed(self):
        return time.perf_counter() - self.start

    def sample(self, pid, process, file_id):
        rss = self.read_rss(pid)
        now = self.elapsed()
        if rss is not None:
            self.writer.writerow((f"{now:.9f}", pid, process, file_id, rss))
        return now, rss or 0

    def sample_parent(self, force=False):
        if force or self.elapsed() >= self.next_parent_sample:
            now, rss = self.sample(self.parent, "python", "")
            self.parent_peak = max(self.parent_peak, rss)
            self.next_parent_sample = now + max(self.interval, 0.020)


def parse_file(binary, source, file_id, name, language, timeline, rss_limit, progress_label,
               environment):
    linux = sys.platform == "linux"
    argv = [binary, language, str(source)]
    if linux:
        argv.append("--peak-rss")
    # The pipe wakes the sampler on worker exit, and also carries the Linux
    # parser's own VmHWM report.
    read_fd, write_fd = os.pipe()
    pid = None
    start = timeline.elapsed()
    try:
        pid = os.posix_spawn(
            binary, argv, environment,
            file_actions=[(os.POSIX_SPAWN_DUP2, write_fd, 1)],
        )
    finally:
        os.close(write_fd)
        if pid is None:
            os.close(read_fd)

    sample_count = 0
    sample_peak = 0
    report = bytearray()
    alerted = False
    try:
        while True:
            timeline.sample_parent()
            _, rss = timeline.sample(pid, "parser", file_id)
            sample_count += bool(rss)
            sample_peak = max(sample_peak, rss)
            if rss_limit is not None and not alerted and rss > rss_limit:
                alerted = True
                print(f"  LIVE OVER  {rss / MIB:.2f} MiB  {progress_label}", flush=True)
            if select.select([read_fd], [], [], timeline.interval)[0]:
                if not linux:
                    break
                part = os.read(read_fd, 128)
                if not part:
                    break
                report.extend(part)
                if len(report) > 128:
                    raise ValueError("Linux parser produced an invalid peak RSS report")
        _, status, usage = os.wait4(pid, 0)
    except BaseException:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == 0:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        raise
    finally:
        os.close(read_fd)
    end = timeline.elapsed()
    exit_code = os.waitstatus_to_exitcode(status)
    if not linux:
        peak = usage.ru_maxrss
    elif exit_code in (0, 2):
        peak = linux_peak_report(report)
    else:
        peak = sample_peak
    return (file_id, pid, name, language, f"{start:.9f}", f"{end:.9f}",
            exit_code, peak, sample_count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=HERE.parent / "llvm-project")
    parser.add_argument("--binary", type=Path,
                        help="parser executable (default: prefer the jemalloc build when available)")
    parser.add_argument("--out", type=Path,
                        help="new output directory (default: a fresh run directory under results/)")
    parser.add_argument("--interval-ms", type=float, default=2.0)
    parser.add_argument("--header-language", choices=("c", "cpp"), default="cpp")
    parser.add_argument("--limit", type=int, help="only process the first N matched files")
    parser.add_argument("--exclude-dir", type=Path, action="append", default=[],
                        help="skip this directory relative to --root (repeatable)")
    parser.add_argument("--revision", help="optional revision label for the result metadata")
    parser.add_argument("--overlay", type=Path,
                        help="directory of replacement inputs at their original relative paths")
    parser.add_argument("--rss-limit-mib", type=float,
                        help="report each file against this parser peak RSS threshold in MiB")
    parser.add_argument("--stop-after-over-limit", type=int,
                        help="stop after this many completed files exceed --rss-limit-mib")
    args = parser.parse_args()
    if not 0 < args.interval_ms < float("inf") or (args.limit is not None and args.limit < 1):
        parser.error("sample interval and any file limit must be positive")
    if args.rss_limit_mib is not None and not 0 < args.rss_limit_mib * MIB < float("inf"):
        parser.error("--rss-limit-mib must be finite and positive")
    if args.stop_after_over_limit is not None and (
        args.rss_limit_mib is None or args.stop_after_over_limit < 1
    ):
        parser.error("--stop-after-over-limit requires a positive count and --rss-limit-mib")
    rss_limit = args.rss_limit_mib * MIB if args.rss_limit_mib is not None else None

    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"source directory does not exist: {root}")
    excluded_dirs = {args.out.resolve()} if args.out is not None else set()
    overlay = args.overlay.resolve() if args.overlay is not None else None
    if overlay is not None:
        if not overlay.is_dir() or overlay == root:
            parser.error("--overlay must be a directory separate from --root")
        excluded_dirs.add(overlay)
    for entry in args.exclude_dir:
        excluded = (root / entry).resolve()
        if entry.is_absolute() or not excluded.is_relative_to(root) or excluded == root:
            parser.error(f"--exclude-dir must name a subdirectory of --root: {entry}")
        excluded_dirs.add(excluded)
    binary = str((args.binary if args.binary is not None else default_binary()).resolve())
    if not os.path.isfile(binary) or not os.access(binary, os.X_OK):
        parser.error(f"native parser is missing or is not executable: {binary}")
    read_rss = rss_reader()
    environment = parser_environment()
    if sys.platform == "linux":
        try:
            report = subprocess.check_output([binary, "--peak-rss"], env=environment,
                                             stderr=subprocess.PIPE)
            linux_peak_report(report)
        except subprocess.CalledProcessError as error:
            details = error.stderr.decode(errors="replace").strip()
            parser.error(f"could not query parser VmHWM. Rebuild the parser if it lacks --peak-rss. {details}")
        except (ValueError, OSError) as error:
            parser.error(f"could not query parser VmHWM: {error}")
    if read_rss(os.getpid()) is None:
        parser.error("could not read the Python process RSS")
    try:
        files = source_files(root, args.header_language, excluded_dirs)
    except OSError as error:
        parser.error(str(error))
    replacements = {}
    if overlay is not None:
        for path in overlay.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                continue
            name = path.relative_to(overlay).as_posix()
            if path.is_symlink() or not path.is_file():
                parser.error(f"overlay entry must be a regular file: {name}")
            replacements[name] = path
        if not replacements:
            parser.error("overlay contains no replacement files")
        matched = {name for name, _ in files if name in replacements}
        if unmatched := replacements.keys() - matched:
            parser.error(f"overlay entry must replace a discovered source file: {min(unmatched)}")
    files = files[:args.limit]
    if not files:
        parser.error(f"no matching source files in {root}")
    try:
        if args.out is None:
            results_root = HERE / "results"
            results_root.mkdir(exist_ok=True)
            args.out = Path(mkdtemp(prefix="run-", dir=results_root))
        else:
            args.out.mkdir(parents=True)
    except OSError as error:
        parser.error(f"could not create the result directory: {error}")

    print(f"Parsing {len(files):,} files from {root}, one process at a time", flush=True)
    print(f"Parser: {binary}", flush=True)
    print(f"Results: {args.out.resolve()}", flush=True)
    recovered = failures = 0
    completed = over_limit = 0
    interrupted = stopped_for_limit = False
    highest = None
    with (args.out / "rss.csv").open("w", newline="") as samples, (
        args.out / "files.csv"
    ).open("w", newline="", encoding="utf-8", errors="surrogateescape") as results:
        sample_writer = csv.writer(samples)
        sample_writer.writerow(("elapsed_s", "pid", "process", "file_id", "rss_bytes"))
        result_writer = csv.writer(results)
        result_writer.writerow(("file_id", "pid", "path", "language", "start_s", "end_s",
                                "exit_code", "peak_rss_bytes", "live_sample_count"))
        timeline = Timeline(sample_writer, read_rss, args.interval_ms / 1000)
        timeline.sample_parent(force=True)
        for file_id, (name, language) in enumerate(files, 1):
            source = replacements.get(name) or root / name
            progress_label = f"[{file_id:,}/{len(files):,}] {name}"
            try:
                result = parse_file(binary, source, file_id, name, language, timeline, rss_limit,
                                    progress_label, environment)
            except ValueError as error:
                parser.error(f"{progress_label}: {error}")
            except KeyboardInterrupt:
                interrupted = True
                print("Interrupted. Saving completed-file results.", file=sys.stderr)
                break
            result_writer.writerow(result)
            completed += 1
            exit_code, peak, _ = result[-3:]
            if highest is None or peak > highest[-2]:
                highest = result
            if exit_code == 2:
                recovered += 1
            elif exit_code != 0:
                failures += 1
                print(f"{progress_label}: parser exited {exit_code}", file=sys.stderr)
            if rss_limit is not None:
                exceeds = peak > rss_limit
                over_limit += exceeds
                status = "OVER" if exceeds else "OK"
                results.flush()
                print(f"{status:<4}  {peak / MIB:7.2f} MiB  "
                      f"[{over_limit:,} over]  {progress_label}", flush=True)
                if exceeds and over_limit == args.stop_after_over_limit:
                    stopped_for_limit = True
                    break
            elif file_id % 1000 == 0:
                samples.flush()
                results.flush()
                print(f"{file_id:,}/{len(files):,}  {timeline.elapsed():.1f}s", flush=True)
        timeline.sample_parent(force=True)
        elapsed = timeline.elapsed()

    summary = {
        "root": str(root), "platform": sys.platform, "binary": binary,
        "header_language": args.header_language, "parser_interval_ms": args.interval_ms,
        "python_interval_ms": max(20, args.interval_ms),
        "files": completed, "recovered": recovered, "failed": failures,
        "clean": completed - recovered - failures, "elapsed_s": elapsed,
        "python_peak_sampled_rss_bytes": timeline.parent_peak,
        "max_parser_peak_rss_bytes": highest[-2] if highest else 0,
        "max_parser_peak_path": highest[2] if highest else None,
        "parser_peak_source": "procfs VmHWM" if sys.platform == "linux" else "wait4 ru_maxrss",
    }
    if args.revision:
        summary["head"] = args.revision
    if overlay is not None:
        summary["replacement_files"] = sorted(name for name, _ in files[:completed]
                                              if name in replacements)
    if rss_limit is not None:
        summary["rss_limit_mib"] = args.rss_limit_mib
        summary["files_over_rss_limit"] = over_limit
    if interrupted or stopped_for_limit:
        summary["files_planned"] = len(files)
        summary["stopped"] = "interrupted" if interrupted else "rss_limit"
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2), flush=True)

    from plot_rss import render
    if completed:
        render(args.out)
    return 130 if interrupted else 3 if stopped_for_limit else bool(failures)


if __name__ == "__main__":
    sys.exit(main())

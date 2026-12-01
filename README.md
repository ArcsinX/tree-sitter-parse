# Sequential Tree-sitter RSS benchmark

`benchmark.py` starts a fresh native C executable for each selected C or C++
file. The executable reads the file, creates a Tree-sitter syntax tree,
checks the root for syntax errors, frees the tree and exits. The Python
driver waits for and reaps that child before starting the next file.

## LLVM results

The run on LLVM commit `204998565305` processed 75,849 files in 221.7 seconds.
The largest parser peak was 344.47 MiB. Filtering out the eight files with
parser peak RSS of at least 45 MiB left 75,841 files and a maximum parser
peak of 39.25 MiB.

- [Full RSS timeline, linear axis (PNG)](results/rss-linear.png)
- [Filtered RSS timeline, linear axis (PNG)](results/below-45-mib/rss.png)
- [Excluded files, on-disk sizes, and peak RSS (CSV)](results/below-45-mib/excluded-files.csv)

## Build and run

Building the native parser requires CMake 3.18+ and a C11 compiler. The
project bundles the pinned Tree-sitter runtime and generated C and C++
grammars in `vendor/`. CMake verifies the archives, extracts them into the
build directory, and compiles them into the executable. The build works
offline from a source checkout or a source ZIP.

On native macOS and Linux builds, CMake also builds the bundled jemalloc
5.4.0 source with GNU Make and links it into `ts_parse_jemalloc`. Use
`-DTS_WITH_JEMALLOC=OFF` for a system-allocator-only build.

The RSS benchmark and plotting scripts use Python 3.10+ with its standard
library. RSS measurement runs on macOS and Linux, including WSL.

```sh
cmake -S . -B build
cmake --build build --config Release --parallel 1
python3 benchmark.py --root /path/to/source --out results-repeat
```

The source directory defaults to `../llvm-project`. The benchmark uses the
parser selected by CMake in `build/`: `ts_parse_jemalloc` when enabled and
`ts_parse` for the system allocator. It also checks `build/Release/` for
multi-config builds. Use `--binary` to select an executable explicitly.
Each run prints the selected binary and
creates a fresh folder under `results/`. Use `--out` to choose a new output
directory explicitly, or `--limit 100` for a short run.

Without `--overlay`, the parser reads the original paths directly and the
benchmark writes only its reports to the output directory.

To print an individual syntax tree:

```sh
build/ts_parse cpp ../llvm-project/llvm/lib/Support/CommandLine.cpp --tree
```

On native Windows, a Visual Studio C compiler builds the standalone parser
with the system allocator.
Run these commands from a Visual Studio Developer PowerShell:

```powershell
cmake -S . -B build
cmake --build build --config Release --parallel 1
.\build\Release\ts_parse.exe cpp C:\path\to\source.cpp --tree
```

For RSS measurement with bundled jemalloc on Windows, build and run inside
WSL.

Exit code 0 means the tree has no syntax errors, 2 means the tree contains
recovery nodes or missing syntax, and 1 means parsing or reading the file
failed. Recovery is expected for some LLVM test inputs, macro-dependent code,
and source fragments. Parsing uses the original text and does not run a
preprocessor or resolve includes.

## File selection

The benchmark recursively discovers regular, non-symlink files in any
directory, including untracked files and source archives extracted outside a
repository. It skips version-control metadata directories and the output
directory. Files are sorted by their relative paths before parsing.
Use repeatable `--exclude-dir` options to skip build or generated directories:

```sh
python3 benchmark.py --root ../llvm-project --exclude-dir build --exclude-dir tmp --out results-repeat
```

Use `--revision LABEL` to record an optional source revision in the summary.
The original published LLVM measurements used Git's tracked-file list.

### Watch a parser RSS threshold

```sh
python3 benchmark.py --root /path/to/source --rss-limit-mib 50
```

The driver prints `OK` or `OVER` with each completed file's peak parser
RSS. A sampled crossing also prints `LIVE OVER` while parsing. The
threshold is a measurement target. `--stop-after-over-limit 5` stops the run
after that many completed files exceed the threshold and exits with status
3. Ctrl-C also saves the completed-file results. To raise the threshold,
start another run with a higher value.

Lowercase `.c` selects the C grammar. Ambiguous `.h` headers default to C++;
use `--header-language c` to select C for those headers. The other supported
suffixes, including `.C`, `.H`, `.inc` and `.def`, use C++.
See `CPP_EXTENSIONS` in `benchmark.py` for the full list.

## Reading the results

| File | Contents |
| --- | --- |
| `rss.svg` | One elapsed-time axis and a logarithmic RSS axis in MiB. The chart shows live parser samples, each child's lifetime peak at its exit time, and a dashed line for the median of those peaks. |
| `rss.csv` | Timestamped RSS in bytes, PID, process type and file ID. |
| `files.csv` | File ID, PID, path, grammar, start and end on the same clock, exit status, OS-reported lifetime peak RSS in bytes, and live sample count. File IDs distinguish processes even when the OS reuses PIDs. |
| `summary.json` | Timings, file counts, maximum RSS, and the optional revision label. |

The clock starts after file discovery and stops before plotting. The driver
requests child RSS samples every 2 ms and samples its own RSS every 20 ms
during the parse loop by default. Scheduling and process lifetime affect sample
spacing. On macOS the driver reads RSS via `proc_pid_rusage` and on Linux it
reads `VmRSS` from procfs. It collects the kernel's lifetime high-water mark
with `wait4` on macOS. On Linux the parser reports `VmHWM` from its own
`/proc/self/status` before exit, which measures the parser's executable
image independently of the Python launcher's pre-exec high-water mark.
Rebuild the parser before running the updated Linux benchmark. If a Linux
parser exits before reporting, its CSV row contains the largest live sample
available. A peak plotted at exit does not identify the instant it occurred.
Python's reported maximum is the maximum of its live samples.

To redraw a small time window after finding a file's start and end in
`files.csv`:

```sh
python3 plot_rss.py results --from-s 0 --to-s 0.1 --output build/rss-detail.svg
```

To reproduce the linear plots and the exclusion list from a fresh run:

```sh
python3 plot_rss.py results-repeat --linear --output results-repeat/rss-linear.svg
python3 filter_results.py results-repeat results-repeat-filtered --at-least-mib 45
python3 plot_rss.py results-repeat-filtered --linear --output results-repeat-filtered/rss.svg
```

The filter preserves the original elapsed times and Python RSS samples. It
reads excluded file sizes from the benchmark checkout. Use `--source-root`
if that checkout has moved.

## Compare jemalloc with the system allocator

The `ts_parse_jemalloc` binary routes the source buffer and
Tree-sitter allocations through jemalloc. The Python driver continues to use
its normal allocator. The comparison uses jemalloc 5.4.0 built with a symbol
prefix so its runtime settings are isolated from other allocators. CMake
builds it from the pinned source archive in `vendor/`.

```sh
cmake -S . -B build -DTS_WITH_JEMALLOC=ON
cmake --build build --config Release --parallel 1
build/ts_parse_jemalloc --allocator-info
```

The bundled allocator defaults to zero dirty and muzzy decay. The Python
driver sets `MALLOC_CONF=dirty_decay_ms:0,muzzy_decay_ms:0` for its parser
children unless `MALLOC_CONF` is already set. It forwards that configuration
to the prefixed jemalloc environment variable. `--allocator-info` reports
the effective values in the executable.

Run the three configurations sequentially against the same checkout. This
build uses `TS_JE_MALLOC_CONF` for runtime settings. Its effective default is
`retain:true` on the tested arm64 macOS host.

```sh
mkdir -p allocator-runs
unset MALLOC_CONF TS_JE_MALLOC_CONF

build/ts_parse --allocator-info > allocator-runs/system-allocator.json
python3 benchmark.py --binary build/ts_parse --out allocator-runs/system

build/ts_parse_jemalloc --allocator-info > allocator-runs/jemalloc-default-allocator.json
python3 benchmark.py --binary build/ts_parse_jemalloc --out allocator-runs/jemalloc-default

export TS_JE_MALLOC_CONF=retain:false
build/ts_parse_jemalloc --allocator-info > allocator-runs/jemalloc-retain-false-allocator.json
python3 benchmark.py --binary build/ts_parse_jemalloc --out allocator-runs/jemalloc-retain-false
unset TS_JE_MALLOC_CONF

python3 compare_allocators.py allocator-runs
```

`rss-comparison.svg` places the three runs end to end on one linear RSS
timeline, omitting setup time. `per-file-peaks.csv` pairs the three lifetime
peaks by file. Each run directory contains its timestamped live samples and
per-process results.

## Shorten generated tables for structural parsing

Six of the eight files above 45 MiB contained large generated tables. The
largest, `udivmodti4_test.c`, contains 65,280 test vectors and produced
3.59 million Tree-sitter nodes. Keeping one vector reduced the tree to
555 nodes, parser peak RSS from 344.48 MiB to 2.56 MiB, and total wall time
from 1.37 s to 0.27 s including preprocessing. The two unchanged controls,
`typed_cpp.h` and `X86ISelLowering.cpp`, stayed at 80.33 and 66.34 MiB.

![Peak RSS before and after shortening generated LLVM tables](results/preprocessing/rss-comparison.png)

[Full-run RSS overlay](results/shortened-full/rss-overlay.png) pairs each file's original and shortened parser RSS on the original run's elapsed-time axis. Each line retains the largest measured peak in each display bin.

The chart shows medians from the [40 measured trials](results/preprocessing/trials.csv).
The [per-file summary](results/preprocessing/summary.json) includes the
table names, their entry counts, and timings before and after shortening.

`benchmark_preprocess.py` repeats the eight highest-RSS cases from the
45 MiB outlier list. Each trial runs the parser on the original and on a
temporary shortened copy, one process at a time, using the system allocator
by default. The two implementation files without a selected table are
measured twice as unchanged controls.

```sh
cmake --build build --parallel 1
python3 benchmark_preprocess.py --out results-preprocessing
python3 plot_preprocess.py results-preprocessing/summary.json results-preprocessing/rss-comparison.svg
```

`summary.json` contains per-file medians. `trials.csv` includes input sizes,
syntax tree node counts, time inside Tree-sitter, process wall time, and peak
RSS for the parser and the separate preprocessing process. Pipeline wall
time includes preprocessing and parsing. Pipeline peak child RSS is the
larger of the two child peaks in each sequential trial.

To shorten a single table, explicitly name the array and write a new file.
Repeat `--array` to name multiple arrays. For an include fragment containing
only brace-enclosed string pairs, use `--string-pairs`.

```sh
python3 preprocess_payloads.py \
  ../llvm-project/compiler-rt/test/builtins/Unit/udivmodti4_test.c \
  /tmp/udivmodti4-short.c --array tests
```

The transform keeps a representative entry and preserves line breaks across
the removed region. Later byte offsets change, and the shortened input loses
the omitted entries and their syntax nodes. Use it for structural analysis
that can omit those payloads.

### Run the full benchmark with shortened tables

For another source directory, create a JSON manifest keyed by source paths
relative to `--root`. Select array names or a string-pair include fragment.

```json
{
  "generated/lookup.cpp": {"arrays": ["lookupTable"]},
  "generated/pairs.inc": {"string_pairs": true}
}
```

```sh
python3 benchmark_preprocess.py --root /path/to/source \
  --manifest tables.json --stage shortened-inputs
python3 benchmark.py --root /path/to/source --overlay shortened-inputs \
  --out results-50 --rss-limit-mib 50 --stop-after-over-limit 5
```

The RSS threshold applies to the parser. The staging command reports its
own RSS separately and keeps the originals in the source directory.

Stage the six validated replacements under their relative LLVM paths.
`--overlay` keeps the original file order and grammar selection and uses
the staged copy only for a matching path.

```sh
python3 benchmark.py --out results-original
table_stage=$(mktemp -d)
python3 benchmark_preprocess.py --stage "$table_stage/overlay" > "$table_stage/preprocessing.json"
python3 benchmark.py --overlay "$table_stage/overlay" --out results-shortened
cp "$table_stage/preprocessing.json" results-shortened/preprocessing.json
python3 compare_shortened.py results-original results-shortened
```

`rss-linear.svg` shows the shortened run on its own linear axis.
`rss-comparison.svg` shows both complete runs on the same scale.
`rss-overlay.svg` overlays the two peak RSS measurements for each file
at that file's completion point in the original run.
`paired-files.csv` matches process time and peak RSS by source file.
Staging occurs before the parser timeline. Its process time and peak RSS
are recorded in `preprocessing.json`.

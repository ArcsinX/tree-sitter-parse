#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <tree_sitter/api.h>

#ifdef _WIN32
#include <io.h>
#include <wchar.h>
#include <windows.h>

typedef wchar_t Arg;
typedef struct _stat64 SourceStat;
#define ENTRY_POINT wmain
#define ARG(text) L##text
#define ARG_FORMAT "%ls"
#define arg_compare wcscmp
#define open_source(path) _wfopen(path, L"rb")
#define stat_source(file, info) _fstat64(_fileno(file), info)
#define is_regular(mode) (((mode) & _S_IFMT) == _S_IFREG)
#define path_error _wperror
#else
typedef char Arg;
typedef struct stat SourceStat;
#define ENTRY_POINT main
#define ARG(text) text
#define ARG_FORMAT "%s"
#define arg_compare strcmp
#define open_source(path) fopen(path, "rb")
#define stat_source(file, info) fstat(fileno(file), info)
#define is_regular(mode) S_ISREG(mode)
#define path_error perror
#endif

#ifdef TS_USE_JEMALLOC
// Use the configured jemalloc symbols for this file's allocations.
#include <sys/types.h>
#define JEMALLOC_MANGLE
#include <jemalloc/jemalloc.h>
#endif

const TSLanguage *tree_sitter_c(void);
const TSLanguage *tree_sitter_cpp(void);

enum { PARSED = 0, FAILED = 1, RECOVERED = 2 };

static char *read_source(const Arg *path, uint32_t *length) {
    FILE *file = open_source(path);
    if (!file) {
        path_error(path);
        return NULL;
    }
    SourceStat info;
    if (stat_source(file, &info) != 0) {
        path_error(path);
        fclose(file);
        return NULL;
    }
    if (!is_regular(info.st_mode) || info.st_size < 0 ||
        (uintmax_t)info.st_size > UINT32_MAX) {
        fprintf(stderr, ARG_FORMAT ": expected a regular file of at most 4 GiB minus one byte\n", path);
        fclose(file);
        return NULL;
    }
    size_t size = (size_t)info.st_size;
    char *source = malloc(size ? size : 1);
    if (!source) {
        perror("malloc");
    } else if (fread(source, 1, size, file) != size || fgetc(file) != EOF || ferror(file)) {
        fprintf(stderr, ARG_FORMAT ": could not read entire file or its size changed\n", path);
        free(source);
        source = NULL;
    }
    fclose(file);
    *length = (uint32_t)size;
    return source;
}

static int print_allocator_info(void) {
#ifdef TS_USE_JEMALLOC
    const char *version;
    bool retain;
    ssize_t dirty_decay_ms, muzzy_decay_ms;
    size_t version_size = sizeof(version);
    size_t retain_size = sizeof(retain);
    size_t dirty_size = sizeof(dirty_decay_ms);
    size_t muzzy_size = sizeof(muzzy_decay_ms);
    if (mallctl("version", &version, &version_size, NULL, 0) != 0 ||
        mallctl("opt.retain", &retain, &retain_size, NULL, 0) != 0 ||
        mallctl("opt.dirty_decay_ms", &dirty_decay_ms, &dirty_size, NULL, 0) != 0 ||
        mallctl("opt.muzzy_decay_ms", &muzzy_decay_ms, &muzzy_size, NULL, 0) != 0) {
        fprintf(stderr, "Could not query jemalloc settings\n");
        return FAILED;
    }
    printf("{\"allocator\":\"jemalloc\",\"version\":\"%s\",\"retain\":%s,"
           "\"dirty_decay_ms\":%jd,\"muzzy_decay_ms\":%jd}\n",
           version, retain ? "true" : "false",
           (intmax_t)dirty_decay_ms, (intmax_t)muzzy_decay_ms);
#else
    puts("{\"allocator\":\"system\"}");
#endif
    return PARSED;
}

static double monotonic_seconds(void) {
#ifdef _WIN32
    LARGE_INTEGER ticks, frequency;
    QueryPerformanceCounter(&ticks);
    QueryPerformanceFrequency(&frequency);
    return (double)ticks.QuadPart / (double)frequency.QuadPart;
#else
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return now.tv_sec + now.tv_nsec / 1e9;
#endif
}

#ifdef __linux__
static bool process_peak_rss(uint64_t *bytes) {
    // The procfs high-water mark belongs to this executable's address space.
    FILE *status = fopen("/proc/self/status", "r");
    if (!status) {
        perror("/proc/self/status");
        return false;
    }
    char line[256];
    uint64_t kib;
    while (fgets(line, sizeof(line), status)) {
        if (sscanf(line, "VmHWM: %" SCNu64, &kib) == 1) {
            fclose(status);
            *bytes = kib * 1024;
            return true;
        }
    }
    fclose(status);
    fprintf(stderr, "Could not read VmHWM from /proc/self/status\n");
    return false;
}

static bool print_peak_rss(void) {
    uint64_t peak;
    return process_peak_rss(&peak) && printf("%" PRIu64 "\n", peak) >= 0 && fflush(stdout) == 0;
}
#endif

int ENTRY_POINT(int argc, Arg **argv) {
    if (argc == 2 && arg_compare(argv[1], ARG("--allocator-info")) == 0)
        return print_allocator_info();
    bool peak_rss = false;
#ifdef __linux__
    if (argc == 2 && arg_compare(argv[1], ARG("--peak-rss")) == 0)
        return print_peak_rss() ? PARSED : FAILED;
    peak_rss = argc == 4 && arg_compare(argv[3], ARG("--peak-rss")) == 0;
#endif
    bool stats = argc == 4 && arg_compare(argv[3], ARG("--stats")) == 0;
    bool print_tree = argc == 4 && arg_compare(argv[3], ARG("--tree")) == 0;
    if ((argc != 3 && argc != 4) ||
        (arg_compare(argv[1], ARG("c")) != 0 && arg_compare(argv[1], ARG("cpp")) != 0) ||
        (argc == 4 && !print_tree && !stats && !peak_rss)) {
        fprintf(stderr, "Usage: " ARG_FORMAT " {c|cpp} FILE [--tree|--stats] or "
                        ARG_FORMAT " --allocator-info\n",
                argv[0], argv[0]);
        return FAILED;
    }
#ifdef TS_USE_JEMALLOC
    ts_set_allocator(malloc, calloc, realloc, free);
#endif
    uint32_t length;
    char *source = read_source(argv[2], &length);
    if (!source)
        return FAILED;

    TSParser *parser = ts_parser_new();
    const TSLanguage *language = arg_compare(argv[1], ARG("c")) == 0 ?
                                 tree_sitter_c() : tree_sitter_cpp();
    if (!ts_parser_set_language(parser, language)) {
        fprintf(stderr, "Tree-sitter rejected the grammar ABI\n");
        ts_parser_delete(parser);
        free(source);
        return FAILED;
    }
    double start = stats ? monotonic_seconds() : 0;
    TSTree *tree = ts_parser_parse_string(parser, NULL, source, length);
    double elapsed = stats ? monotonic_seconds() - start : 0;
    int result = FAILED;
    uint32_t nodes = 0;
    if (tree) {
        TSNode root = ts_tree_root_node(tree);
        result = ts_node_has_error(root) ? RECOVERED : PARSED;
        if (stats) {
            nodes = ts_node_descendant_count(root);
        } else if (print_tree) {
            char *expression = ts_node_string(root);
            if (!expression || puts(expression) == EOF || fflush(stdout) != 0)
                result = FAILED;
            free(expression);
        }
        ts_tree_delete(tree);
    } else {
        fprintf(stderr, ARG_FORMAT ": Tree-sitter did not return a syntax tree\n", argv[2]);
    }
    ts_parser_delete(parser);
    free(source);
    if (result == FAILED)
        return result;
#ifdef __linux__
    if (peak_rss && !print_peak_rss())
        return FAILED;
    if (stats) {
        uint64_t peak;
        if (!process_peak_rss(&peak))
            return FAILED;
        printf("{\"parse_s\":%.9f,\"nodes\":%" PRIu32 ",\"peak_rss_bytes\":%" PRIu64 "}\n",
               elapsed, nodes, peak);
    }
#else
    if (stats)
        printf("{\"parse_s\":%.9f,\"nodes\":%" PRIu32 "}\n", elapsed, nodes);
#endif
    return result;
}

# Bundled source dependencies

CMake compiles the C sources in these unmodified source archives.

| Package | Version | Source | License |
| --- | --- | --- | --- |
| Tree-sitter runtime | 0.25.10 | [crates.io](https://crates.io/crates/tree-sitter/0.25.10) | [MIT](tree-sitter.LICENSE) |
| C grammar | 0.24.2 | [crates.io](https://crates.io/crates/tree-sitter-c/0.24.2) | [MIT](tree-sitter-c.LICENSE) |
| C++ grammar | 0.23.4 | [crates.io](https://crates.io/crates/tree-sitter-cpp/0.23.4) | [MIT](tree-sitter-cpp.LICENSE) |
| jemalloc | 5.4.0 | [GitHub release](https://github.com/jemalloc/jemalloc/releases/tag/5.4.0) | [BSD-2-Clause](jemalloc.LICENSE) |

The top-level CMake configuration pins the archive checksums. The runtime
archive also contains the bundled Unicode library's license.

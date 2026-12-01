cmake_minimum_required(VERSION 3.18)
project(tree_sitter_parse LANGUAGES C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

function(unpack_crate name version sha256 marker output)
    set(package "${name}-${version}")
    set(archive "${CMAKE_CURRENT_SOURCE_DIR}/vendor/${package}.crate")
    set(destination "${CMAKE_CURRENT_BINARY_DIR}/bundled")
    set(source "${destination}/${package}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${archive}")
    file(SHA256 "${archive}" actual_sha256)
    if(NOT actual_sha256 STREQUAL sha256)
        message(FATAL_ERROR "Checksum mismatch for ${archive}")
    endif()
    if(NOT EXISTS "${source}/${marker}")
        file(ARCHIVE_EXTRACT INPUT "${archive}" DESTINATION "${destination}")
    endif()
    set(${output} "${source}" PARENT_SCOPE)
endfunction()

unpack_crate(tree-sitter 0.25.10
    78f873475d258561b06f1c595d93308a7ed124d9977cb26b148c2084a4a3cc87 src/lib.c runtime)
unpack_crate(tree-sitter-c 0.24.2
    a9b2eb57a55fed6b00812912e730b7a275cf4fe98bfd6a5d76263d4438371728 src/parser.c c_grammar)
unpack_crate(tree-sitter-cpp 0.23.4
    df2196ea9d47b4ab4a31b9297eaa5a5d19a0b121dceb9f118f6790ad0ab94743 src/parser.c cpp_grammar)

add_library(ts_runtime STATIC "${runtime}/src/lib.c")
target_include_directories(ts_runtime PUBLIC "${runtime}/include" PRIVATE "${runtime}/src")
target_compile_definitions(ts_runtime PRIVATE _DEFAULT_SOURCE _DARWIN_C_SOURCE)

add_library(ts_c STATIC "${c_grammar}/src/parser.c")
target_include_directories(ts_c PRIVATE "${c_grammar}/src")

add_library(ts_cpp STATIC "${cpp_grammar}/src/parser.c" "${cpp_grammar}/src/scanner.c")
target_include_directories(ts_cpp PRIVATE "${cpp_grammar}/src")

add_executable(ts_parse parser.c)
target_link_libraries(ts_parse PRIVATE ts_runtime ts_c ts_cpp)
if(MINGW)
    target_link_options(ts_parse PRIVATE -municode)
endif()

set(jemalloc_default OFF)
if((APPLE OR CMAKE_SYSTEM_NAME STREQUAL "Linux") AND NOT CMAKE_CROSSCOMPILING)
    set(jemalloc_default ON)
endif()
option(TS_WITH_JEMALLOC "Build and link the bundled jemalloc allocator" ${jemalloc_default})
set(benchmark_parser ts_parse)
if(TS_WITH_JEMALLOC)
    if(NOT APPLE AND NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
        message(FATAL_ERROR "The bundled jemalloc build requires macOS or Linux (including WSL)")
    endif()
    include(ExternalProject)
    if(POLICY CMP0135)
        cmake_policy(SET CMP0135 NEW)
    endif()
    find_program(JEMALLOC_MAKE NAMES gmake make REQUIRED)
    find_package(Threads REQUIRED)

    set(jemalloc_build "${CMAKE_CURRENT_BINARY_DIR}/bundled/jemalloc-build")
    set(jemalloc_library "${jemalloc_build}/lib/libjemalloc.a")
    set(jemalloc_cc "${CMAKE_C_COMPILER}")
    if(CMAKE_C_COMPILER_ARG1)
        string(APPEND jemalloc_cc " ${CMAKE_C_COMPILER_ARG1}")
    endif()
    set(jemalloc_env "CC=${jemalloc_cc}" "AR=${CMAKE_AR}" "RANLIB=${CMAKE_RANLIB}")
    if(APPLE)
        if(CMAKE_OSX_SYSROOT)
            list(APPEND jemalloc_env "SDKROOT=${CMAKE_OSX_SYSROOT}")
        endif()
        if(CMAKE_OSX_DEPLOYMENT_TARGET)
            list(APPEND jemalloc_env "MACOSX_DEPLOYMENT_TARGET=${CMAKE_OSX_DEPLOYMENT_TARGET}")
        endif()
        if(CMAKE_OSX_ARCHITECTURES)
            string(REPLACE ";" " -arch " jemalloc_archs "${CMAKE_OSX_ARCHITECTURES}")
            list(APPEND jemalloc_env "CFLAGS=-arch ${jemalloc_archs} -O3")
        endif()
    endif()
    ExternalProject_Add(bundled_jemalloc
        URL "${CMAKE_CURRENT_SOURCE_DIR}/vendor/jemalloc-5.4.0.tar.bz2"
        URL_HASH SHA256=200776fac271093e7c2f21edd6d62657ecd2be578d9328633f2a86bfa6ef4f1d
        PREFIX "${CMAKE_CURRENT_BINARY_DIR}/bundled/jemalloc"
        BINARY_DIR "${jemalloc_build}"
        CONFIGURE_COMMAND "${CMAKE_COMMAND}" -E env ${jemalloc_env}
            <SOURCE_DIR>/configure --disable-shared --disable-cxx --disable-zone-allocator
            --with-jemalloc-prefix=ts_je_ --with-malloc-conf=dirty_decay_ms:0,muzzy_decay_ms:0
        BUILD_COMMAND "${JEMALLOC_MAKE}" -j1 lib/libjemalloc.a
        BUILD_BYPRODUCTS "${jemalloc_library}"
        INSTALL_COMMAND ""
        LOG_CONFIGURE ON
        LOG_BUILD ON
    )
    add_executable(ts_parse_jemalloc parser.c)
    add_dependencies(ts_parse_jemalloc bundled_jemalloc)
    target_compile_definitions(ts_parse_jemalloc PRIVATE TS_USE_JEMALLOC)
    target_include_directories(ts_parse_jemalloc PRIVATE "${jemalloc_build}/include")
    target_link_libraries(ts_parse_jemalloc PRIVATE ts_runtime ts_c ts_cpp
        "${jemalloc_library}" Threads::Threads ${CMAKE_DL_LIBS})
    set(benchmark_parser ts_parse_jemalloc)
endif()
file(GENERATE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/benchmark-parser.txt"
    CONTENT "${benchmark_parser}\n")

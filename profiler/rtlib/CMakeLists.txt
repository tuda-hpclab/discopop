# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

#include_directories(
#    ../share/include
#    )

# Runtime library sources and build flags.
#
# Split in two because the benchmark variants below recompile one half and reuse the other. The
# callback half is every translation unit whose generated code depends on callback_body_enabled(),
# i.e. everything that includes callback_scope.hpp; the shared half compiles to the same objects
# in every variant. Keep a new source on the right side of that line: a callback file that ends up
# in the shared list would silently be built once and shared by all variants.
set(DiscoPoP_CALLBACK_SOURCES
        injected_functions/dp_alloca.cpp
        injected_functions/dp_call.cpp
        injected_functions/dp_decl.cpp
        injected_functions/dp_delete.cpp
        injected_functions/dp_func_entry.cpp
        injected_functions/dp_func_exit.cpp
        injected_functions/dp_incr_taken_branch_counter.cpp
        injected_functions/dp_landing_pad.cpp
        injected_functions/dp_loop_entry.cpp
        injected_functions/dp_loop_exit.cpp
        injected_functions/dp_loop_incr.cpp
        injected_functions/dp_new.cpp
        injected_functions/dp_read.cpp
        injected_functions/dp_read_range.cpp
        injected_functions/dp_report_bb.cpp
        injected_functions/dp_report_bb_pair.cpp
        injected_functions/dp_write.cpp
        injected_functions/dp_write_range.cpp

        lifecycle/runtime_shutdown.cpp
        )

set(DiscoPoP_SHARED_SOURCES
        output_paths.cpp
        runtimeFunctions.cpp
        dependency_analysis.cpp
        dependency_output.cpp
        access_queue_workers.cpp
        runtimeFunctionsGlobals.cpp
        memory/Signature.cpp


        injected_functions/dp_add_bb_deps.cpp
        injected_functions/dp_finalize.cpp
        injected_functions/dp_loop_output.cpp
        injected_functions/dp_taken_branch_counter_output.cpp

        hybrid_analysis/bb_deps.cpp

        lifecycle/runtime_startup.cpp

        static_callstate_transitions/CallState.cpp
        static_callstate_transitions/CallStateGraph.cpp
        static_callstate_transitions/utils.cpp
        )

set(DiscoPoP_SOURCES ${DiscoPoP_SHARED_SOURCES} ${DiscoPoP_CALLBACK_SOURCES})

# What every library built from the runtime sources needs: DiscoPoP_RT, and the variants for the benchmarks below.
# The flags are the runtime's own, they do not depend on how LLVM was built; the C++ standard comes from
# CMAKE_CXX_STANDARD, without the compiler's extensions.
function(dp_configure_runtime_target target)
        target_link_libraries(${target} PUBLIC DiscoPoP_RT_Includes Threads::Threads PRIVATE DiscoPoP_Boost DiscoPoP_Warnings)
        # initial-exec: the runtime is linked into the program (or a library the program loads at startup), so its
        # thread-locals (inside_runtime, stack_frames, ...) are reached by one load through the thread pointer. The
        # default for -fPIC code, general-dynamic, calls __tls_get_addr; the linker relaxes that call in a program,
        # but the stack frame set up around it stays in the fast path of every callback reading a thread-local.
        target_compile_options(${target} PRIVATE -fno-rtti -ftls-model=initial-exec)
        set_target_properties(${target} PROPERTIES POSITION_INDEPENDENT_CODE ON CXX_EXTENSIONS OFF)
        # the runtime is optimized in builds without optimization flags of their own, too
        if(NOT CMAKE_BUILD_TYPE OR CMAKE_BUILD_TYPE STREQUAL "Debug")
                target_compile_options(${target} PRIVATE -O2)
        endif()
endfunction()

# add_custom_target(DiscoPoP)

add_library(DiscoPoP_RT STATIC
        ${DiscoPoP_SOURCES})

# The include roots of the runtime: its sources, the headers shared with the pass (timer.hpp, debug_print.hpp)
# and the third party headers are included relative to these, never through "../". PUBLIC through the link
# below, so that the unit tests and benchmarks compiling against the runtime use the same names.
add_library(DiscoPoP_RT_Includes INTERFACE)
target_include_directories(DiscoPoP_RT_Includes INTERFACE
        ${CMAKE_CURRENT_SOURCE_DIR}
        ${CMAKE_CURRENT_SOURCE_DIR}/../share/include
        )
# SYSTEM: the warnings of the third party code are not ours to fix
target_include_directories(DiscoPoP_RT_Includes SYSTEM INTERFACE
        ${CMAKE_CURRENT_SOURCE_DIR}/../third_party
        )

# Boost comes with DiscoPoP_Boost; it is set up in profiler/CMakeLists.txt
dp_configure_runtime_target(DiscoPoP_RT)

# DP_SANITIZER_FLAGS is set by the top-level profiler CMakeLists (DP_SANITIZERS).
# PUBLIC: targets linking DiscoPoP_RT (e.g. DiscoPoP_UT) get instrumented and
# linked against the sanitizer runtime, too.
if(DP_SANITIZER_FLAGS)
        target_compile_options(DiscoPoP_RT PUBLIC ${DP_SANITIZER_FLAGS})
        target_link_options(DiscoPoP_RT PUBLIC ${DP_SANITIZER_FLAGS})
endif()

# The runtime again, once with none of the callback bodies and once per callback with only that
# one (see callback_body_enabled() in callback_scope.hpp). Together they take the cost of
# instrumentation apart: what the added calls cost by themselves, and what each callback's body
# adds on top of them.
#
# Built here rather than next to the benchmarks that use them, because dp_configure_runtime_target() above
# sets the flags of the runtime and libraries that are compared have to be compiled identically.
# None of them is installed or linked by anything the profiler ships: they export the same callbacks
# as DiscoPoP_RT, so an instrumented program linked against one of them would profile partially or
# not at all. Instrumented programs link them as lib<variant>.a (dp_add_linked_archive below).
if(DP_BUILD_UNITTESTS STREQUAL "1")
        # the half that does not depend on which callbacks are switched on, compiled once and
        # reused by every variant -- which is what keeps the extra runtime libraries cheap
        add_library(DiscoPoP_RT_BenchmarkShared OBJECT ${DiscoPoP_SHARED_SOURCES})
        dp_configure_runtime_target(DiscoPoP_RT_BenchmarkShared)

        # the CallbackId enumerators from callback_scope.hpp. The library name carries the
        # enumerator so that a driver can go from one to the other without a table.
        set(DiscoPoP_RT_BENCHMARK_CALLBACKS
                ALLOCA CALL DECL DELETE FUNC_ENTRY FUNC_EXIT INCR_TAKEN_BRANCH_COUNTER
                LANDING_PAD LOOP_ENTRY LOOP_EXIT LOOP_INCR NEW READ REPORT_BB REPORT_BB_PAIR WRITE)

        add_library(DiscoPoP_RT_EmptyCallbacks STATIC
                ${DiscoPoP_CALLBACK_SOURCES}
                $<TARGET_OBJECTS:DiscoPoP_RT_BenchmarkShared>)
        target_compile_definitions(DiscoPoP_RT_EmptyCallbacks PUBLIC DP_BENCHMARK_EMPTY_CALLBACKS)
        set(DiscoPoP_RT_BENCHMARK_TARGETS DiscoPoP_RT_BenchmarkShared DiscoPoP_RT_EmptyCallbacks)

        foreach(dp_callback IN LISTS DiscoPoP_RT_BENCHMARK_CALLBACKS)
                add_library(DiscoPoP_RT_Only_${dp_callback} STATIC
                        ${DiscoPoP_CALLBACK_SOURCES}
                        $<TARGET_OBJECTS:DiscoPoP_RT_BenchmarkShared>)
                target_compile_definitions(DiscoPoP_RT_Only_${dp_callback} PUBLIC
                        DP_BENCHMARK_ONLY_CALLBACK=${dp_callback})
                list(APPEND DiscoPoP_RT_BENCHMARK_TARGETS DiscoPoP_RT_Only_${dp_callback})
        endforeach()

        foreach(dp_variant IN LISTS DiscoPoP_RT_BENCHMARK_TARGETS)
                dp_configure_runtime_target(${dp_variant})
                # kept out of compile_commands.json: they compile the sources of DiscoPoP_RT again with
                # other definitions, and clangd would otherwise pick one of them for a file of the runtime
                set_target_properties(${dp_variant} PROPERTIES EXPORT_COMPILE_COMMANDS OFF)
        endforeach()

        # one target to ask for all of them, so a driver does not have to know the list
        add_custom_target(DiscoPoP_RT_BenchmarkVariants DEPENDS ${DiscoPoP_RT_BENCHMARK_TARGETS})
endif()

# forward compiler flags
if(DEFINED DP_PTHREAD_COMPATIBILITY_MODE)
        if(NOT ${DP_PTHREAD_COMPATIBILITY_MODE} EQUAL 0)
                target_compile_definitions(DiscoPoP_RT PUBLIC DP_PTHREAD_COMPATIBILITY_MODE=${DP_PTHREAD_COMPATIBILITY_MODE})
                message(STATUS "WARNING: DiscoPoP configuration: DP_PTHREAD_COMPATIBILITY_MODE enabled. Reduces profiling speed.")
        endif()
endif()

if(DEFINED DP_RTLIB_VERBOSE)
        if(NOT ${DP_RTLIB_VERBOSE} EQUAL 0)
                target_compile_definitions(DiscoPoP_RT PUBLIC DP_RTLIB_VERBOSE=${DP_RTLIB_VERBOSE})
        endif()
endif()

if(DEFINED DP_DEBUG)
        if(NOT ${DP_DEBUG} EQUAL 0)
                target_compile_definitions(DiscoPoP_RT PUBLIC DP_DEBUG=${DP_DEBUG})
                message(STATUS "WARNING: DiscoPoP configuration: DP_DEBUG enabled. Debug setting. Reduces profiling speed.")
        endif()
endif()

if(DEFINED DP_NUM_WORKERS)
        target_compile_definitions(DiscoPoP_RT PUBLIC DP_NUM_WORKERS=${DP_NUM_WORKERS})
endif()

# the frame stack of the runtime (memory/StackFrames.hpp): stack memory per frame instance and the attribution of library
# accesses; OFF keeps only the last call per thread (FramelessStackFrames)
option(DP_STACK_FRAMES "Track the stack frames of instrumented functions in the runtime library" ON)
if(NOT DP_STACK_FRAMES)
        target_compile_definitions(DiscoPoP_RT PUBLIC DP_STACK_FRAMES=0)
        message(STATUS "WARNING: DiscoPoP configuration: DP_STACK_FRAMES disabled. Stack memory is analyzed per address, library accesses are attributed approximately.")
endif()

# whether the archives linked into instrumented programs export the callbacks only (dp_add_linked_archive below). OFF
# (default on macOS, whose linker has no ld -r / objcopy pair of this kind): the runtime shares inline functions and
# template instantiations with the program, and every callback marks its thread as inside the runtime (inside_runtime in
# runtimeFunctionsGlobals.hpp), which costs time in each of them
if(APPLE)
        set(DP_PRIVATE_RUNTIME_SYMBOLS_DEFAULT OFF)
else()
        set(DP_PRIVATE_RUNTIME_SYMBOLS_DEFAULT ON)
endif()
option(DP_PRIVATE_RUNTIME_SYMBOLS "Link the runtime library into programs with the callbacks as its only global symbols"
        ${DP_PRIVATE_RUNTIME_SYMBOLS_DEFAULT})
if(DP_PRIVATE_RUNTIME_SYMBOLS)
        if(NOT CMAKE_LINKER OR NOT CMAKE_OBJCOPY)
                message(FATAL_ERROR "DP_PRIVATE_RUNTIME_SYMBOLS needs a linker (ld -r) and objcopy, found: CMAKE_LINKER='${CMAKE_LINKER}', CMAKE_OBJCOPY='${CMAKE_OBJCOPY}'. Install binutils or configure with -DDP_PRIVATE_RUNTIME_SYMBOLS=OFF.")
        endif()
else()
        target_compile_definitions(DiscoPoP_RT PUBLIC DP_PRIVATE_RUNTIME_SYMBOLS=0)
        message(STATUS "WARNING: DiscoPoP configuration: DP_PRIVATE_RUNTIME_SYMBOLS disabled. Every callback marks its thread as inside the runtime. Reduces profiling speed.")
endif()

if(DEFINED DP_INTERNAL_TIMER)
        if(NOT ${DP_INTERNAL_TIMER} EQUAL 0)
                target_compile_definitions(DiscoPoP_RT PUBLIC DP_INTERNAL_TIMER=${DP_INTERNAL_TIMER})
                message(STATUS "WARNING: DiscoPoP configuration: DP_INTERNAL_TIMER enabled. Debug setting. Reduces profiling speed.")
        endif()
endif()

# end of compiler flags

# The benchmark variants have to see exactly the configuration above, or their measurements would
# describe a runtime nobody builds. Copied off the target rather than repeated, so that an option
# added to the list above cannot be forgotten here.
if(DiscoPoP_RT_BENCHMARK_TARGETS)
        get_target_property(DiscoPoP_RT_FORWARDED_DEFINITIONS DiscoPoP_RT INTERFACE_COMPILE_DEFINITIONS)
        if(DiscoPoP_RT_FORWARDED_DEFINITIONS)
                foreach(dp_variant IN LISTS DiscoPoP_RT_BENCHMARK_TARGETS)
                        target_compile_definitions(${dp_variant} PUBLIC ${DiscoPoP_RT_FORWARDED_DEFINITIONS})
                endforeach()
        endif()
        # the sanitizer flags (DP_SANITIZERS) as well, so that a sanitized build does not compare
        # instrumented with uninstrumented libraries
        get_target_property(DiscoPoP_RT_FORWARDED_OPTIONS DiscoPoP_RT INTERFACE_COMPILE_OPTIONS)
        get_target_property(DiscoPoP_RT_FORWARDED_LINK_OPTIONS DiscoPoP_RT INTERFACE_LINK_OPTIONS)
        foreach(dp_variant IN LISTS DiscoPoP_RT_BENCHMARK_TARGETS)
                if(DiscoPoP_RT_FORWARDED_OPTIONS)
                        target_compile_options(${dp_variant} PUBLIC ${DiscoPoP_RT_FORWARDED_OPTIONS})
                endif()
                if(DiscoPoP_RT_FORWARDED_LINK_OPTIONS)
                        target_link_options(${dp_variant} PUBLIC ${DiscoPoP_RT_FORWARDED_LINK_OPTIONS})
                endif()
        endforeach()
endif()

# The archives linked into instrumented programs: libDiscoPoP_RT.a, the one the profiler ships, and the benchmark
# variants. With DP_PRIVATE_RUNTIME_SYMBOLS, each is one object file whose only global symbols are the callbacks
# (__dp_*): every other symbol, in particular the runtime's copies of inline functions and template instantiations
# (std::vector<unsigned>::_M_default_append, ...), is local. The linker can then no longer resolve the runtime's calls to
# the program's instrumented copies of them, whose callbacks would reach the runtime from within itself, nor the
# program's calls to the runtime's uninstrumented copies, whose accesses would be lost. The CMake targets (DiscoPoP_RT,
# ...) stay plain archives (lib<target>_internal.a): the unit tests and the callback benchmark use the runtime's
# internal symbols and are not instrumented.
#   ld -r            merges the archive into one object; it keeps one copy of each COMDAT group (linkonce_odr)
#   objcopy          makes all symbols but __dp_* local and dissolves the COMDAT groups, as the final link would
#                    otherwise still drop the runtime's group in favor of the program's group of the same name;
#                    ___asan_globals_registered stays global (DP_SANITIZERS=address): the flag of the program and the
#                    runtime must be one, as every module constructor registers the globals of the whole binary
#                    unless it is set, a second flag registers each global twice (ASan reports an odr-violation)
# DP_RUNTIME_MERGE_LINK_OPTIONS: further options of the ld -r step, e.g. --wrap=__dp_finalize for the leak check
# (scripts/dev/check_profiler_leaks.sh): the final link only wraps undefined references, and the runtime's own
# call of __dp_finalize at exit is resolved within the merged object
set(DP_RUNTIME_MERGE_LINK_OPTIONS "" CACHE STRING "Further options of the ld -r step that merges the runtime library (;-separated)")
mark_as_advanced(DP_RUNTIME_MERGE_LINK_OPTIONS)
function(dp_add_linked_archive target)
        set_target_properties(${target} PROPERTIES OUTPUT_NAME ${target}_internal)
        set(archive ${CMAKE_CURRENT_BINARY_DIR}/lib${target}.a)
        if(DP_PRIVATE_RUNTIME_SYMBOLS)
                set(object ${CMAKE_CURRENT_BINARY_DIR}/${target}_private.o)
                add_custom_command(OUTPUT ${archive}
                        COMMAND ${CMAKE_LINKER} -r --whole-archive ${DP_RUNTIME_MERGE_LINK_OPTIONS} $<TARGET_FILE:${target}> -o ${object}.merged
                        COMMAND ${CMAKE_OBJCOPY} --wildcard --keep-global-symbol=__dp_*
                                --keep-global-symbol=___asan_globals_registered --remove-section=.group
                                ${object}.merged ${object}
                        COMMAND ${CMAKE_COMMAND} -E rm -f ${archive} ${object}.merged
                        COMMAND ${CMAKE_AR} qc ${archive} ${object}
                        COMMAND ${CMAKE_RANLIB} ${archive}
                        DEPENDS ${target}
                        COMMENT "Making the symbols of lib${target}.a private except the callbacks"
                        VERBATIM)
        else()
                add_custom_command(OUTPUT ${archive}
                        COMMAND ${CMAKE_COMMAND} -E copy $<TARGET_FILE:${target}> ${archive}
                        DEPENDS ${target}
                        VERBATIM)
        endif()
        add_custom_target(${target}_Linked ${ARGN} DEPENDS ${archive})
endfunction()

dp_add_linked_archive(DiscoPoP_RT ALL)
if(DiscoPoP_RT_BENCHMARK_TARGETS)
        add_dependencies(DiscoPoP_RT_BenchmarkVariants DiscoPoP_RT_Linked)
        foreach(dp_variant IN LISTS DiscoPoP_RT_BENCHMARK_TARGETS)
                get_target_property(dp_variant_type ${dp_variant} TYPE)
                if(dp_variant_type STREQUAL "STATIC_LIBRARY")
                        dp_add_linked_archive(${dp_variant})
                        add_dependencies(DiscoPoP_RT_BenchmarkVariants ${dp_variant}_Linked)
                endif()
        endforeach()
endif()

install(FILES ${CMAKE_CURRENT_BINARY_DIR}/libDiscoPoP_RT.a DESTINATION discopop-profiler.libs)

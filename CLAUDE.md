<!--
 /*
 * This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
 *
 * Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
 *
 * This software may be modified and distributed under the terms of
 * the 3-Clause BSD License. See the LICENSE file in the package base
 * directory for details.
 *
 */
 -->

# Development Guidelines
This document contains critical information about working with this codebase. Follow these guidelines precisely.

# Code Structure
- The code for the static analysis step of the profiler is located in the folder `DiscoPoP`
- The code for the runtime library of the profiler is located in the folders `rtlib` and `share`
- The code for the pattern analysis is located in the folder `discopop_explorer`
- Utilities for the pattern analysis as well as further tools are located in the folder `discopop_library`
- The projects wiki page is defined in the folder`docs`
- The code for the graphical user interface is located in the folder `GUI`
- The ProjectManager GUI exists twice while it is ported from Tk to Qt: `ProjectManager/gui` (Tk, `discopop_project_manager --gui --gui-toolkit tk`, frozen to bug fixes) and `ProjectManager/qt_gui` (PySide6, the default); both keep their logic in `ProjectManager/services` and draw their charts with `ProjectManager/plots`, which import no GUI toolkit (checked by `qt_gui/test_toolkit_imports.py`, which also checks that `qt_gui` imports no tkinter and the command line neither toolkit): panels read their widgets into frozen requests (`services/requests.py`) on the main thread, background work runs on `JobRunner` (one subprocess, typed events, per-job cancel policy) or `WorkRunner` (a function reporting through a `WorkContext`) and is delivered back to the main thread by `gui/job_adapter.py` resp. `qt_gui/job_adapter.py`; panels tell each other about changes through `ProjectState` events (`services/project_state.py`, wiring in `ConfigManagerApp._subscribe_panels_to_project_state` resp. in the panels' constructors and `qt_gui/main_window.py`)
  - the Qt main window shows the panels as the stages of a workflow sidebar (`qt_gui/workflow_nav.py`; done / stale / not run / locked from `services/workflow_status.py`, toolkit-free), the configuration selector (`panels/config_list_panel.py`) in a header bar and the consoles of all panels in one collapsible output pane below them (`qt_gui/output_pane.py`): a panel creates its console with `Panel.make_console()`, returns it from `output_console()` and emits `output_requested` when a job starts
  - the shared look is in `qt_gui/widgets.py`: every panel starts with a `PanelHeader` (title, description, `StatusChip`, actions; the primary action is a `RunStopButton`, rare / destructive actions go into an `overflow_button` menu), settings are `FormSection` cards (hint below the field) with rarely changed ones in a `CollapsibleSection("Advanced")`; the style sheet uses palette roles, so no fixed colors besides the `widgets` constants (the dark desktop scheme must keep working); suggestions are shown with `qt_gui/suggestion_table.py` (data from `services/suggestions.py`)
  - Qt panels (`qt_gui/panels/*.py`) derive from `qt_gui/panel.Panel`, get collaborators as constructor callbacks (never reach into another panel) and switch / enable / retitle tabs through `TabHost` (the main window); modal dialogs only through the module `qt_gui/dialogs.py` (`dialogs.show_error(...)`, never imported by name); a visualized pattern detection runs `discopop_explorer --visualize` as a subprocess with its own window (the Tk GUI runs it in-process)
  - the Qt panels are tested with pytest-qt on the offscreen platform (`qt_gui/**/test_*.py`, marker `qt`, part of the unit tests): `qt_gui/conftest.py` replaces the dialogs by a recorder (`dialog_answers` fixture; a question without a queued answer fails the test), fails a test that opens a modal `exec()` and deletes the windows a test left behind; register every parentless widget with `qtbot.addWidget` (a parentless widget destroyed after the QApplication corrupts the heap at exit); `QT_QPA_PLATFORM=xcb` runs them on a display
  - the Tk panel flows are tested headlessly with mock widgets (`gui/mixins/test_execution_flow.py`, `test_job_panels.py`)

# Code Style
- verify the type correctness of python code
- verify correctness of code using the unit tests (pytest)
- verify correctness of modifications to the profiler using the unit tests and the profiler tests

# Tools
## Setup
### Setup venv
- in case the `venv` is not set up, execute `python3 -m venv venv` to create a new virtual environment
- always use the `venv` located in the project root directory; if it is not already activated, activate it via `source venv/bin/activate` before running any Python commands

### Code navigation (clangd)
- every CMake configuration of the root `CMakeLists.txt` writes `compile_commands.json` into its build directory (all targets except the runtime benchmark variants, which compile the runtime sources again with other definitions); `-DCMAKE_EXPORT_COMPILE_COMMANDS=OFF` turns it off
- clangd finds `build/compile_commands.json` itself; for another build directory link it into the repository root once: `ln -s build_tests/compile_commands.json .` (gitignored)
- the checked-in `.clangd` removes `-fno-lifetime-dse`, which LLVM's CMake adds for GCC and clang rejects; it is the only editor configuration, keep it editor-independent (no `.vscode` settings)
- to check that a source file parses with its database entry: `clangd-21 --check=<file>`

## Type checking
### Python
- install prerequisites via `venv/bin/pip install -r requirements-dev.txt` (pins the mypy version CI uses; a different version can report different errors)
- to execute type checking of python files use the following command as the basis: `venv/bin/python -m mypy --config-file=mypy.ini -p`
- to type check everything CI checks (`files` in `mypy.ini`: `discopop_explorer`, `discopop_library`, `discopop_gui`, `mcp_server`, `test/leak_check`, `test/instrumentation` and the benchmark drivers in `benchmark/pass_overhead` and `benchmark/injected_functions`), run `venv/bin/python -m mypy --config-file=mypy.ini` without further arguments

## Formatting
### Python
- install prerequisites via `venv/bin/pip install -r requirements-dev.txt` (pins the black version CI uses)
- CI checks the formatting of these paths only: `explorer library hotspot_detection/discopop_hotspot_analyzer hotspot_detection/discopop_hotspot_cc hotspot_detection/discopop_hotspot_cxx GUI mcp_server test/leak_check benchmark/pass_overhead benchmark/injected_functions benchmark/compare test/instrumentation`
- to execute the formatting check, use `venv/bin/python -m black -l 120 --check <paths>` with the paths above
- to execute automatic formatting, use `venv/bin/python -m black -l 120 <paths>`, restricted to the paths you changed; never run black on `.`, as it would reformat many unrelated, unchecked files

## Linting
### Python
- ruff (pinned in `requirements-dev.txt`, configured in the `[tool.ruff]` tables of the root `pyproject.toml`) checks pycodestyle (E, W), pyflakes (F), and the naming rules N804 and N806; the other pep8-naming rules stay off on purpose, as they would rename public modules, functions, arguments and classes (imported across packages, CLI entry points, `module.Class` paths stored in jsonpickle data)
- CI checks the whole repository (unlike black, ruff has no findings outside the paths above): `venv/bin/python -m ruff check`
- `ruff check --fix` is safe for unused imports and whitespace, but review the diff: do not remove imports, variables or code that only commented-out code uses (mark with `# noqa: F401` / `F841` and a reason instead), and do not rename public names to satisfy a naming rule
- the E501 line limit equals black's (120); black does not wrap comments, docstrings or long string literals, so wrap those by hand (implicit string concatenation); lines of commented-out code get `# noqa: E501`

## Testing
### Install python packages
- to install python packages, execute `venv/bin/pip install . ./profiler ./explorer ./library ./GUI ./hotspot_detection ./mcp_server` from the root directory of the project; pass all packages in one command, as the packages require each other's versions of the checkout
- **Important:** The profiler module must be installed without the `-e` (editable) flag. Use `pip install ./profiler`, not `pip install -e ./profiler`. Editable mode breaks the relative paths required by `CXX_wrapper.sh` to locate compiled artifacts like `LLVMDiscoPoP.so`.
### Python end-to-end tests
- bare `venv/bin/python -m pytest` runs them too (`test/end_to_end` is in `testpaths`); `test/end_to_end/conftest.py` marks them `e2e` (`pytest -m "not e2e"` runs the unit tests only), puts the interpreter's `bin` directory on `PATH` and skips them, except the profiler independent MCP server tests, when `discopop_cc`, `discopop_cxx`, `discopop_explorer` or `make` is missing
- to execute only the python end-to-end tests, use `venv/bin/python -m pytest -v test/end_to_end`
- they are independent of each other and run in parallel with pytest-xdist (`requirements-dev.txt`): `venv/bin/python -m pytest -n auto --dist loadgroup test/end_to_end` (~25 s instead of ~75 s on 8 cores); `--dist loadgroup` keeps the tests of a class, and the tests of a module that use a module scoped fixture, on one worker (`xdist_group`, set by `test/conftest.py` in a `tryfirst` hook: xdist reads the markers in its own collection hook), so its program is built and explored once (otherwise every worker computes the module fixture again, e.g. the up to 4 GiB explorer run of `task_omp_strassen` on ~9 workers, which ran the CI hosts out of memory); the step "Python end-to-end tests" of the CI job `python_tests` runs this with `-v`; the CI passes `-n "$DP_TEST_WORKERS"` (workflow `env`, 4: two runners share the host) instead of `-n auto`, as one worker per core ran a 48 thread / 64 GB host out of memory; `test/profiler` bounds its profiling threads by the same variable
- the standard detection tests are data, not code: every directory below `test/end_to_end/cases` with an `expected.toml` is one test of `test/end_to_end/test_cases.py` (id = path below `cases`); it holds the program in `src/` (Makefile building `prog` with `$CC`/`$CXX`) and the expected patterns, the schema is documented in the docstring of `test_cases.py`
- add a detection test by adding such a directory; known failures get `xfail = "<reason>"` (strict: a passing case is reported), cases whose result varies between runs `flaky = "<reason>"` (not strict)
- the pipeline (`test/end_to_end/pipeline.py`) runs in a temporary copy of `src/`, never in the source tree; a failing build/profiling/explorer stage is reported as an ERROR, a mismatch as a FAILED test listing all differences
- tests that check more than the detected patterns (profiler output, collapse details) live in `test/end_to_end/<topic>/test_<topic>.py` next to their programs and derive from `pipeline.PipelineTestCase` (`SRC_DIR`, optional `ENABLE_PATTERNS`/`RUN_ARGS`): one build and profiling run per class, in a temporary directory, exposing `profiler_dir` and `test_output`
- `test_cases.py` uses pytest parametrization, so `python -m unittest` does not run these cases; the `test_<topic>.py` modules are `unittest.TestCase`s and run under both
- the `gold_std/` directories (expected dependencies) are not checked by any test at the moment

### MCP server end-to-end tests
- `test/end_to_end/mcp_server` drives the MCP server as a client does: it starts `python -m mcp_server.server` from the repository root (so the server code of the checkout is tested) as a stdio subprocess and calls it with the MCP SDK client
- run only them via `venv/bin/python -m pytest test/end_to_end/mcp_server`; they are also part of the end-to-end command above and of the bare `pytest` run
- `test_stdio_server.py` (protocol, tool listing, setup tools, error paths) and `test_daemon_proxy.py` (stdio proxy forwarding to a `--daemon`) need no profiler; `test_workflows.py` (pipeline, suggestions, run_configuration, failure paths, cancellation) runs the real pipeline on `src/code.cpp` and is skipped when `discopop_cc`/`discopop_cxx` are not installed
- every server gets a free `--daemon-port`, so a developer's daemon on the default port never takes over the calls; known server bugs are marked `unittest.expectedFailure` with a comment naming the cause

### Python unit tests (all)
- to run all Python unit tests at once, from the repository root: `venv/bin/python -m pytest`
- this collects `explorer/discopop_explorer`, `library/discopop_library`, `mcp_server`, `hotspot_detection`, `test/project_manager`, `test/leak_check`, `benchmark/compare`, `test/end_to_end`, `test/profiler` and `test/instrumentation`, as configured in `[tool.pytest.ini_options]` of the root `pyproject.toml`; the step "Python unit tests" of the CI job `python_tests` runs this with `-n "$DP_TEST_WORKERS" -m "not e2e and not profiler"` (pytest-xdist), since the end-to-end and profiler tests have steps of their own
- the configuration sets `--import-mode=importlib` and puts the source trees on `pythonpath`: with the default import mode, collecting several package roots in one run aborts with an import file mismatch against the copies installed in site-packages

### Python unit tests (discopop_library)
- `discopop_library` (`library/discopop_library`) has pytest-based unit tests colocated with the source as `test_*.py` files
- to run them, from the repository root: `venv/bin/python -m pytest library/discopop_library`

### Python unit tests (mcp_server, hotspot_detection)
- `mcp_server` and `hotspot_detection` have pytest-based unit tests colocated with the source as `test_*.py` files
- to run them, from the repository root: `venv/bin/python -m pytest mcp_server` and `venv/bin/python -m pytest hotspot_detection`

### Profiler tests (pytest)
- `test/instrumentation` asserts on the callbacks the LLVM pass inserts, `test/profiler/{RAW,WAR,WAW,NONE}` on the dependencies a profiling run reports (`test/profiler/test_dependencies.py`: one test class per category, `TestRAW::test_dependencies[raw_52]` per case directory with `test.cpp`, `Makefile` and `expected.toml`; a class-scoped fixture profiles the selected cases of a class in parallel in temporary copies, so `-k raw_52` builds only that case; see `test/profiler/README.md`); both drive `discopop_cxx`, i.e. the *installed* profiler: reinstall it (`venv/bin/python -m pip install ./profiler`) after changing `profiler/`, otherwise they test the old pass
- they are part of the bare `pytest` run with the marker `profiler` (set by `test/conftest.py`, which also puts the interpreter's `bin` directory on `PATH`, so the venv need not be activated, and skips them without the installed profiler)
- to run only them: `venv/bin/python -m pytest -n auto --dist loadgroup test/instrumentation test/profiler` (~15 s on 8 cores); the CI job `python_tests` runs both directories this way (steps "Instrumentation tests" and "Profiler gold standard tests") on every matrix entry
- `pytest -m "not e2e and not profiler"` runs the unit tests only; the step "Python unit tests" of the CI job `python_tests` runs exactly this (in parallel, `-n "$DP_TEST_WORKERS"`)
- `test/wip_end_to_end` is work in progress and opt-in: it only runs with `DP_RUN_WIP_TESTS=1` (`DP_RUN_WIP_TESTS=1 venv/bin/python -m pytest test/wip_end_to_end`); CI does not run it
- all suites are run with pytest; many tests are still written as `unittest.TestCase` classes, which pytest runs unchanged. Write new tests in pytest style
- test data (inputs too large to write inline, e.g. excerpts of a real `patterns.json`) is data, not code: put it as JSON into a `testdata/` directory next to the tests and load it in a pytest fixture in the `conftest.py` of that directory (e.g. `mcp_server/tools/testdata`, `mcp_server/tools/conftest.py`); it is not packaged (`include-package-data = false`) and needs no license tag (`scripts/dev/check-license.sh` skips `testdata/`)
- `verbosity_subtests = "0"` (root `pyproject.toml`) hides passing subtests even with `-v`; `-o verbosity_subtests=1` lists them

### Python unit tests (discopop_explorer)
- the `discopop_explorer` package (`explorer/discopop_explorer`) has pytest-based unit tests colocated with the source as `test_*.py` files (e.g. `explorer/discopop_explorer/utilities/ASTUtils/test_ASTQueries.py`, `explorer/discopop_explorer/test_utils.py`, `explorer/discopop_explorer/pattern_detectors/test_do_all_detector.py`)
- install prerequisites via `venv/bin/pip install -r requirements-dev.txt pytest-cov`
- to run all of them, from the repository root: `venv/bin/python -m pytest explorer/discopop_explorer`
- to run a single file: `venv/bin/python -m pytest explorer/discopop_explorer/test_utils.py -v`
- to run tests matching a name substring: `venv/bin/python -m pytest explorer/discopop_explorer -k "detect_do_all"`
- `explorer/discopop_explorer/conftest.py` provides shared fixtures for building small in-memory graphs without running the full profiler pipeline; extend these rather than re-deriving graph setup per test file:
  - `make_node`/`build_pet_graph`: build a `PEGraphX` directly from hand-picked `CUNode`/`FunctionNode`/`LoopNode` instances and edges, bypassing `PEGraphX.from_parsed_input`'s XML/dependency parsing
  - `build_task_graph`/`make_tg_node`: build a `TaskGraph` (bypassing its profiler-file-dependent `__init__`) plus `TGNode`s, for testing `TaskGraph`/`Context`-based code (e.g. `new_do_all_detector.py`)
  - `isolated_pattern_id_cwd`: isolates the `next_free_pattern_id.txt` file that `PatternInfo` subclasses (e.g. `DoAllInfo`, `ReductionInfo`) allocate ids from into a temp directory, so tests don't touch/lock files in the repo root
- **Note:** these unit tests do not cover code paths that are only exercised by the end-to-end tests (`test/end_to_end`), since those invoke `discopop_explorer` as a subprocess rather than in-process

### Coverage report (discopop_explorer)
- to generate a coverage report, run from the repository root:
  `venv/bin/python -m pytest explorer/discopop_explorer --cov=discopop_explorer --cov-report=term-missing --cov-report=html:htmlcov --cov-report=xml:coverage.xml --cov-config=<(echo -e "[run]\nomit =\n    */test_*.py\n")`
- this excludes the test files themselves from the coverage count and produces:
  - a terminal summary with missing line ranges per file
  - an HTML report at `htmlcov/index.html`
  - a Cobertura-style `coverage.xml`
- the coverage numbers reflect unit-test coverage only (see note above)

### C++
#### Profiler
- there are two GoogleTest binaries, both only reachable via the root `CMakeLists.txt`, not via `pip install ./profiler`: `DiscoPoP_UT` (runtime library, `test/unit_tests`) and `DiscoPoP_Pass_UT` (LLVM pass, `test/pass_unit_tests`)
- to execute them, configure and build from the repository root with `cmake -S . -B build_tests -DCMAKE_BUILD_TYPE=Release -DDP_BUILD_UNITTESTS=1`, then `cmake --build build_tests --target DiscoPoP_UT DiscoPoP_Pass_UT -j "$(nproc)"`, then run `build_tests/test/unit_tests/DiscoPoP_UT` and `build_tests/test/pass_unit_tests/DiscoPoP_Pass_UT`; the CI matrix job `profiler_unit_tests` runs both on every matrix entry
- the end-to-end profiler dependency-detection tests (`test/profiler/{RAW,WAR,WAW,NONE}`) are separate and run via `venv/bin/python -m pytest test/profiler` from the repository root (see "Profiler tests")

#### Compile time options of the runtime library (profiler)
- most of the runtime library is configured by `-DDP_...` options (`profiler/rtlib/CMakeLists.txt`), which switch code in and out with `#if`; the default build compiles only one variant, so code behind a disabled option is not checked
- `scripts/dev/check_rtlib_options.sh [build base dir] [configuration]` builds `DiscoPoP_RT` once per set of options (build dirs `build_options/<name>`, gitignored; ~80 s on 8 cores) and fails if one does not compile; a new option belongs into its list.
- it only compiles: the unit tests hang with `-DDP_NUM_WORKERS=0` (the access queue integration tests expect workers)
- CI runs it as a step of the job `profiler_unit_tests`, in the primary environment (LLVM 21) only: the runtime library does not depend on LLVM

#### Headers of the profiler
- every header below `profiler/rtlib`, `profiler/DiscoPoP` and `profiler/share/include` has to compile on its own, i.e. include what it uses; no header may contain a `using namespace` directive (source files may)
- `scripts/dev/check_headers.py [build dir]` (default `build_tests`, configured as for the unit tests) compiles each header as a translation unit of its own with the flags of its target taken from `compile_commands.json`, and fails if one does not; a new header is picked up by `git ls-files`
- CI runs it as a step of the job `profiler_unit_tests`

#### Code style of the profiler (Google C++ Style Guide)
- the profiler's C++ code (`profiler/DiscoPoP`, `profiler/rtlib`, `profiler/share`) follows the Google C++ Style Guide with 120 columns: `profiler/.clang-format`, `profiler/CPPLINT.cfg` and `profiler/.clang-tidy` (naming included) configure it; the tools are pinned in `requirements-dev.txt`
- `scripts/dev/check_cpp_style.sh [build dir]` runs clang-format (dry run), cpplint and clang-tidy (on the compile commands of `build_tests`, configured as for the unit tests) and fails on any finding; CI does not run it yet
- names looked up by string must keep their spelling: the injected callbacks `__dp_*` (and the `FunctionType`s the pass builds for them must match their signatures) and the methods LLVM's pass manager detects (`run`, `isRequired`, `name`)

#### LLVM versions (profiler)
- the pass supports LLVM 19-22; code that must differ between the versions is not written as `#if LLVM_VERSION_MAJOR` at the call site: `profiler/DiscoPoP/llvm_compat.hpp` wraps what is not available in all of them (`llvmcompat::NextInstruction`, `llvmcompat::InsertAfter`), and instructions are created before an iterator (`->getIterator()`), which every supported version accepts
- the remaining version checks are the `PassPlugin.h` include path and the pipeline callback signature in `RegisterPass.cpp`; a new difference belongs into `llvm_compat.hpp`

#### AST export of the instrumentation wrappers (profiler)
- the explorer only queries the nodes of the files in `FileMapping.txt` (and never type nodes) of `ast_dump.json`, but clang's complete JSON dump is tens of GB per translation unit of a template heavy project; `CC_wrapper.sh` / `CXX_wrapper.sh` call `dp_dump_ast` (`profiler/scripts/dump_ast.sh`), which writes the reduced AST
- preferred: the clang plugin `profiler/ast_export/ast_export.cpp` (built as `DiscoPoPASTExport-<clang major>.so` next to `LLVMDiscoPoP.so` if the Clang development files are found, `DP_AST_EXPORT=ON|OFF|REQUIRED`; the name carries the version so only the matching clang loads it) writes the declarations of the mapped files with clang's own `JSONDumper`; `profiler/scripts/filter_ast_dump.py` then prunes type nodes. Fallback (no plugin, plugin fails, or `DP_AST_NO_PLUGIN=1`): clang's complete dump piped through `filter_ast_dump.py`, which streams (memory independent of the dump and of any declaration)
- `filter_ast_dump.py` and the plugin must agree on what is kept: change both (`test/scripts` tests the filter, `test/end_to_end/ast_export` compares the plugin with the filtered dump and tests the fallbacks; the latter skips without the plugin)
- what is project code is decided once, by `dputil::IsInProjectRoot` (`profiler/share/lib/DPUtils.cpp`): below `DP_PROJECT_ROOT_DIR` or one of the directories of `DP_PROJECT_INCLUDE_DIRS` (project code outside the root) but in none of the directories of `DP_PROJECT_EXCLUDE_DIRS` (both lists `:` separated, absolute or relative to the root), each compared in both spellings (as given and with symbolic links resolved: a checkout reached through a link is named either way); the plugin (`include=` / `exclude=` arguments, filled by `dump_ast.sh`), `filter_ast_dump.py` (reads the variables) and the hotspot pass (`hotspot_detection/HotspotDetection`, its own copy of the rule) apply the same rule, the AST export also without `FileMapping.txt`; tests: `test/instrumentation/test_project_exclude_dirs.py`, `test_project_root_symlink.py`, `test/scripts`, `test/end_to_end/ast_export`
- library code (all code outside the project with debug info, incl. `DP_PROJECT_EXCLUDE_DIRS`; off with `DP_LIBRARY_ACCESSES=off`, `dputil::LibraryAccessesEnabled`) is instrumented for loads/stores only (`DiscoPoP::IsLibraryFunction`, `InstrumentLibraryAccesses`: instruction id 0 = `kLibraryAccessInstructionId`, no own locals, memcpy/memmove/memset as ranges via `__dp_read_range`/`__dp_write_range`, stepped by their alignment (stores are recorded at their first byte only), `noinline` except for `available_externally`); the runtime attributes these accesses to the last `__dp_call` of the innermost project frame, drops library stack memory and names project locals after their `__dp_alloca` (`StackFrames::LibraryAccessAttribution` / `VariableAt`); the explorer treats variables advanced on a loop's header line and written nowhere else in the loop as loop variables (`TaskGraph.__header_controlled_variables`, iterators); tests: `test/instrumentation/test_library_accesses.py`, `test/end_to_end/cases/library_access`, `test/unit_tests/memory/stack_frames`
- the project manager stores the excluded directories per project in `.discopop/project/excluded_directories.json` (`ProjectManager/services/excluded_directories.py`), edited as a folder tree with check boxes in the Qt *Project Setup* stage (`qt_gui/excluded_directories.py`; the Tk GUI has no editor for it), and passes them to every build in `configurations/execution.py`
- the plugin is only compiled against clang 22 locally; it uses `JSONDumper`, `SourceManager::getFileEntryRefForID` and `PluginASTAction`, check these when supporting another clang version

#### Build configuration of the profiler
- everything is built as C++20 (`CMAKE_CXX_STANDARD`, set in the root `CMakeLists.txt` and `profiler/CMakeLists.txt`); the runtime library without compiler extensions
- compiler flags, include directories and definitions belong to targets, not to directories: `DiscoPoP_LLVM` (LLVM headers and definitions), `DiscoPoP_Boost`, `DiscoPoP_Warnings` (`-Wall -Wextra`, applied to the pass and the runtime) and `DiscoPoP_RT_Includes` (include roots of the runtime) are defined in `profiler/CMakeLists.txt` and `profiler/rtlib/CMakeLists.txt`; a library built from the runtime sources is set up by `dp_configure_runtime_target()`
- LLVM's own flags (`HandleLLVMOptions`) apply to the pass directory only; the runtime must not depend on how LLVM was built (it uses exceptions, for example). The LLVM and third party headers are `SYSTEM`, so their warnings are not reported
- the profiler's code compiles without warnings with gcc and clang; the deprecation warnings of the LLVM API (`CreateGlobalStringPtr`, `getUnqual`, ...) are the exception, they point at what LLVM 22 removes

#### Sanitizers (profiler)
- the CMake option `DP_SANITIZERS` (value for `-fsanitize=`, e.g. `address,undefined` or `thread`) instruments the runtime library `DiscoPoP_RT` and everything linking it, i.e. `DiscoPoP_UT`; the LLVM pass plugin is not sanitized (it runs inside an uninstrumented clang)
- to build and run `DiscoPoP_UT` with ASan+UBSan(+LSan) resp. TSan, from the repository root: `scripts/dev/run_profiler_sanitizers.sh address,undefined` resp. `scripts/dev/run_profiler_sanitizers.sh thread` (build dirs `build_asan` / `build_tsan`, gitignored; ~30 s each); two steps of the CI job "Runtime checks" (`runtime_checks`) run exactly this; it covers only what the unit tests exercise (no LLVM pass, no instrumented programs)
- the script sets the `*SAN_OPTIONS` (halt on error, suppression files); any finding fails the run
- TSan needs ASLR disabled on kernels with high mmap entropy (`FATAL: ThreadSanitizer: unexpected memory mapping`); the script runs it via `setarch "$(uname -m)" -R`, which in Docker needs `--security-opt seccomp=unconfined`
- accepted leaks / races go into `test/unit_tests/sanitizers/{lsan,tsan}.supp`, one comment per entry explaining why; prefer fixing the code or the test

#### Leak check of instrumented programs (profiler)
- `scripts/dev/check_profiler_leaks.sh` compiles the programs in `test/leak_check/programs` with the DiscoPoP pass, links them against an ASan/LSan runtime and evaluates the leaks of the runtime library (`test/leak_check/evaluate_leaks.py`): before and after the runtime's shutdown, against `test/leak_check/known_leaks.txt`, and short against long runs (growth); it only looks for leaks
- a step of the CI job "Runtime checks" (`runtime_checks`) runs it with `--skip-unit-tests`, since the sanitized unit tests are steps of their own (see above)

#### Coverage (runtime library)
- `scripts/dev/run_rtlib_coverage.sh` builds `DiscoPoP_UT` with clang source based coverage (build dir `build_coverage`), runs it and reports line / function / branch coverage of `profiler/rtlib` (llvm-cov and llvm-profdata of clang's major version are required, e.g. the `llvm-19` package)
- `--min-line-coverage <n>` fails below n percent lines, `--markdown-out <file>` / `--html-out <dir>` write reports; test failures do not stop the report
- a step of the CI job `runtime_checks` runs it with a floor of 90% lines; the step is `continue-on-error`, i.e. not enforced yet

### Execute example
You can execute a full example by following the steps below. The example should not raise any errors. Warnings may arise during different parts of the process and can be tolerated.
- setup venv
- install python packages
- clean example via `rm -rf example/a.out example/.discopop`
- execute static analysis and instrumentation via `cd example && ../venv/bin/discopop_cxx example.cpp -o a.out`
- execute profiling via `cd example && ./a.out`
- execute pattern analysis via `cd example/.discopop && ../../venv/bin/discopop_explorer`
- check for existing parallelization suggestions by checking for created patch files in example/.discopop/patch_generator

### Measured execution time
- by default, a configuration's runtime is the wall clock time of its `execute.sh`; a program printing its own timing can have that value measured instead (see `docs/tools/Project_manager.md`, section "Measured runtime")
- the setting is stored per configuration in `.discopop/project/configs/<config>/execution_time.json` and edited in the GUI under Editor -> execute.sh; `--execution-time-regex` (on both `discopop_project_manager` and `discopop_auto_tuner`) overrides it for one run
- the extraction lives in `library/discopop_library/ProjectManager/configurations/execution_time.py`; only `execute.sh` call sites pass a pattern, so `compile.sh` / `validate.sh` keep their wall clock times
- `execution_results.json` entries carry `wall_clock_time` and `time_source` next to `time`; `time` always holds the measurement of interest, so reports, plots, the auto-tuner and the benchmark harnesses need no change

### Finding `.discopop` without `DOT_DISCOPOP` (profiler)
- an explicit `DOT_DISCOPOP` always wins (the project manager, the MCP server and the tests set it); if it is unset or empty, the nearest directory named `.discopop` of the current directory and its parents (symbolic links resolved; for a build outside the project, of the directory of the source file) is used, and `DP_PROJECT_ROOT_DIR`, if unset, becomes the directory holding it; without one, the old default (`.discopop` in the current directory, `/`) with a warning
- the rule exists three times and must agree: `dp_environment.sh` (shell, sourced by `CC_wrapper.sh` / `CXX_wrapper.sh`, exports the result before the compiler runs; the hotspot detection package has a copy), `dputil::FindDotDiscopop` / `DiscoverDotDiscopop` (`profiler/share/lib/DPUtils.cpp`, applied by `DoInitialization` for a compilation without the wrapper) and `findDotDiscopop` in `hotspot_detection/HotspotDetection/HotspotDetection.cpp`; a `.discopop` without `project/` is still the nearest, a farther one with `project/` is reported in a warning
- the pass records the absolute directory in every module it instruments (constant `__dp_dot_discopop_default`, `profiler/share/include/dot_discopop_default.hpp`, `linkonce_odr`, in `llvm.used`; the hotspot pass does the same); the runtime (`rtlib/lifecycle/runtime_startup.cpp`, `hotspot_detection/rtlib/rtlib.c`) uses it when `DOT_DISCOPOP` is unset when the program starts, so a program writes to the `.discopop` it was compiled for from any directory
- tests: `test/pass_unit_tests/utils/dputil/test_dot_discopop.cpp`, `test/end_to_end/dot_discopop_discovery` (a build in `build/`, CMake, a build outside the project, overrides, leftovers, the hotspot detection)

### Project environment (project directories)
- every script run of the project manager gets its environment from `build_environment` in `library/discopop_library/ProjectManager/configurations/project_environment.py`: `DP_PROJECT_ROOT_DIR` (the possibly copied project root), `DOT_DISCOPOP` (always `<run root>/.discopop`, absolute; the settings files must not set these two), `DP_PROJECT_EXCLUDE_DIRS` (from `.discopop/project/excluded_directories.json`, `services/excluded_directories.py`, relative to the root, passed as absolute paths in the run root) and `DP_PROJECT_INCLUDE_DIRS` (directories outside the root, `included_directories.json`, `services/included_directories.py`; not copied for the runs); `--project-exclude-dirs` / `--project-include-dirs` override the lists for one invocation
- `configurations/instrumentation_checks.py` checks dp/hd runs after the script: a build writing into a `.discopop` other than `$DOT_DISCOPOP` and a profiling run without results fail, a build without a `FileMapping.txt` entry in the project warns; the lists of instrumented data are recorded in `.discopop/instrumented_project_directories.json` (stale data warnings in the Qt GUI; for MCP, the mtimes of the two list files count like a source)
- the Qt GUI edits both lists in the *Project Setup* stage (`qt_gui/excluded_directories.py` tree, `qt_gui/included_directories.py` list, saved at once, event `ProjectDirectoriesChanged`) and in a step of the wizard; data instrumented with other lists marks *Profiling* / *Hotspots* stale (`services/workflow_status.py`) and warns in the chips of *Profiling*, *Hotspots* and *Pattern Detection*
- see `docs/tools/Project_manager.md`, sections "Project directories" and "Checks of instrumented builds and runs"
- call path pruning (`services/callpath_pruning.py`, setting `.discopop/project/callpath_pruning.json`, off by default, Qt *Build* stage section `qt_gui/callpath_pruning_section.py` below *Shared build*): `execute_configuration` gives a `dp` compilation the `DP_CALLPATH_*` variables only for *current* hotspot results (hot region, same project directories, sources unchanged) and removes foreign values; `ensure_build` computes the environment once for the fingerprint (`callpath_pruning` part of `dp` builds) and the compilation; the state is recorded in `instrumented_project_directories.json` (stale *Profiling*, MCP `newest_source_mtime`); the console says (WARNING / NOTE) when pruning is possible but off or took place; tests: `services/test_callpath_pruning.py`, `qt_gui/test_callpath_pruning_section.py`, `configurations/test_execution_callpath_pruning.py`, `test_builds.py`
- thread count of compile scripts: `compile*` scripts get no `OMP_NUM_THREADS` from `execute_configuration` unless the project setting `.discopop/project/build_thread_count.json` (`services/build_thread_count.py`, off by default, `--build-thread-count` / `--no-build-thread-count`, Qt *Build* stage section `qt_gui/build_thread_count_section.py`) asks for it (`nproc` honors it, so `make -j $(nproc)` would use the run's thread count); `execute.sh` / `validate.sh` always get it; not part of the fingerprint; tests: `services/test_build_thread_count.py`, `configurations/test_execution_build_thread_count.py`, `qt_gui/test_build_thread_count_section.py`
- OpenMP flags of instrumented compilations (`dp` / `hd`): the compiler wrappers (`profiler/scripts/{CC,CXX,MPI_*,LINKER}_wrapper.sh` and `hotspot_detection/scripts/{CC,CXX,LINKER}_wrapper.sh`) source `dp_openmp.sh` (two copies that must agree, tested), which keeps `-fopenmp` & co. and warns once per build by default and removes them with `DP_STRIP_OPENMP=1`; the result `DP_ARGS` replaces `"$@"` for the compiler call and the AST dump alike; the first sighting is recorded in `.discopop/openmp_flags_seen.json`; the project manager (`services/openmp_handling.py`, setting `.discopop/project/openmp_handling.json`, `--strip-openmp` / `--no-strip-openmp`, Qt *Project Setup* section `qt_gui/openmp_section.py`) passes `DP_STRIP_OPENMP` / `DP_OPENMP_QUIET` to every instrumented compilation (a foreign value is removed with a warning), words the warning with the GUI / CLI hints itself, makes the setting the part `openmp` of the build fingerprint (only while stripping; not acceptable via `accept_build`) and records it in `instrumented_project_directories.json` (stale *Profiling*); tests: `test/scripts/test_dp_openmp.py`, `services/test_openmp_handling.py`, `configurations/test_execution_openmp.py`, `qt_gui/test_openmp_section.py`, `test_builds.py`

### Builds and runs of configurations (project manager)
- compiling and running are separate phases: without `--inplace`, a configuration is compiled in a *build* (`configurations/builds.py`: a copy of the project in `<project>_discopop_builds/<configuration>_<mode>[_s<hash of the suggestions>]`, manifest in `.discopop/project/builds/<id>.json`) that later runs execute in; `configurations/building.py` (`ensure_build`, `build_lock`) compiles only if there is no current build (policy `auto`; `--rebuild`, `--reuse-build`, `--build-only`), `configurations/running.py` (`execute_in_build`) runs `execute.sh` in it
- a build is current while its fingerprint matches: project files (git: what is not ignored; otherwise all files outside `.discopop` / `.git`; path, size, mtime), the configuration directory except `execute.sh` / `validate.sh` / `execution_time.json`, the compile script, the settings of the mode, the project directories, the patches (builds with suggestions), the profiler's libraries and the compilers; anything that changes what a compilation produces has to be part of `compute_fingerprint_parts`
- copies (builds, autotuner candidates) leave out configured build directories and the paths of `.discopop/project/copy_exclude.json` (`configurations/copy_exclusions.py`, one rule `build_directory_kind` for the copy and the fingerprint; `services/copy_exclude.py`): a copied CMake build directory belongs to the project's path; the same paths do not count in the fingerprint (`builds.counted_entries`), a non-empty list is the part `copy_exclude`
- one kept tree per configuration, mode and role (`builds.tree_key`, `kept_tree_path_of`, shared lock `build_lock_path_of`) holds the build of one suggestion set at a time; manifests stay per set (`_s<hash>` ids, so runs and `activate_run` are unchanged), building another set forgets the other manifests of the tree (`forget_build`), and `build_status` reports a build whose tree holds another set as stale (part `tree`, not acceptable); suggestions are applied in a scratch `.discopop` with copies of their targets (`building._apply_in_scratch`); builds with `allow_patching_outside_project` keep a copy of their own
- a kept tree is updated in place: `ensure_build` (`configurations/tree_sync.py`: changed files written with a new mtime, files the project lost deleted, all other outputs removed, `.discopop` copied anew via `copying.copy_dot_discopop`), so a full `compile.sh` still runs as in a fresh copy; the tree's state (`TreeState`: `clean`/`syncing`/`building`/`dirty`/`failed`) is in `.discopop/project/builds/trees/<build id>.json`, no state or `syncing` (interrupted sync) means a fresh copy, every other state a sync in place; `invalidate_build` marks it `dirty`
- `compile_incremental.sh` (`compile_script.resolve_incremental_compile_script_path`, modes `seq`/`par`, `builds.incremental_compile_script_of`) continues a kept tree in state `clean` or `failed` whose last compilation had the same environment parts (`TreeState.environment` = `builds.environment_fingerprint`): the sync keeps the outputs; a failing script or one that changed no output although sources changed (`building.output_snapshot`) falls back to `clean_outputs` + `compile.sh`, unless the script already succeeded in this environment (`TreeState.incremental_environment`) and the last build was `clean` (`proven_incremental`: the failure is reported as an error in the code); scripts get `DP_BUILD_KIND`, manifests and results record `build_kind`; tree states: `syncing`/no state = copy anew, `building`/`dirty` (interrupted, killed or timed out compilation, validation build) = sync but full build, `clean` and `failed` (compile error, return code 1-123, `building._is_compile_error`) = may be incremental
- the autotuner compiles `seq`/`par` candidates in the kept tree (`CodeConfiguration.uses_kept_build_trees`, `kept_key`): `create_copy` copies nothing, `apply_suggestions` only checks (`building.check_suggestions`), `execute` holds `build_lock` across `ensure_build` + run, `deleteFolder` keeps the tree; the evolutionary search skips its compile pool for them and runs them in `nearest_neighbour_order`; `--no-kept-build-trees`, `--skip-cleanup` and `hd` candidates use copies
- `execute.sh` / `validate.sh` are copied from the project into the tree before every run (`refresh_run_scripts`); a validation build (`compile_validate.sh`) changes the tree and invalidates the build (`invalidate_build`)
- a `dp` / `hd` run gets a `.discopop` of its own (`configurations/runs.py`: `<build trees directory>/<build id>.runs/<run id>`, static data of the build linked or copied, never the result files an instrumented program writes (`_RESULT_FILES`: configure tests may have left them in the build), `DOT_DISCOPOP` of the script, no profiler change); `activate_run` (`--activate-run`) puts a run into the project's `.discopop` with the tree's paths replaced by the project's (`FileMapping.txt`, `ast_dump.json`, ...) and refuses runs of builds with suggestions or whose file ids contradict the data of the other kind that stays (the swap is all or nothing, under a lock)
- builds and runs are never deleted automatically (`--delete-builds`, `--delete-runs`, the Qt *Build* stage (`qt_gui/panels/build_panel.py`: compile only, per mode, with the table of builds) the table of runs (list, delete) in the *Profiling* stage, and the choice of the run the pattern detection is based on (`--activate-run`) only in the *Pattern Detection* stage, which also names that run (`build_overview.profiling_basis_text`), `services/build_overview.py`); the MCP server's `gather_data` (`mcp_server/tools/gather_data.py`: `<configuration>_hd` / `_dp` builds, the hotspot runs of all `hotspot_config_names` are put into the project together by `activate_runs`, a `warning` with the numbers and the storage of builds and runs (`services/build_overview.storage_warning`) once builds beyond those or older runs exist) uses builds; the Qt Hotspots stage (`services/hotspot_session.py`) uses them too: it runs in the hd build that serves the configuration (one with the same compile script, else `<configuration>_hd`; `ensure_build`, `execute_in_build`), and `services/hotspot_import.py` stores each run in the one id space of `.discopop/hotspot_detection/private` / `FileMapping.txt` (project paths, next region / file ids, next `hotspot_result_<N>.txt`), so the sidecar log, the analysis and the MCP server read what they always did; `--inplace`, the autotuner's `hd` candidates and those of `--no-kept-build-trees` / `--skip-cleanup` (copies of their own; its other `seq`/`par` candidates use the kept trees, see above) and the MCP `run_configuration` (compile in the project) do not
- tests: `configurations/test_builds.py`, `test_runs.py`, `qt_gui/test_build_controls.py`; see `docs/tools/Project_manager.md`, section "Builds"

### Excecute CI Pipeline locally
To execute the CI pipeline locally, use the following command from the root folder: `scripts/dev/run_ci_locally.sh`.
- a single matrix entry can be selected with act's `--matrix` filter on its `id`, e.g. `scripts/dev/run_ci_locally.sh --matrix id:ubuntu-24-04-llvm-20`
- locally, the images stay in the local docker store and the cache actions are skipped (the containers have no node), so everything is built

### Prepared CI environments
- the jobs do not install their prerequisites themselves: `create_matrix` defines one environment (base image + apt install command) per matrix entry plus one without a venv (the tools image) for `runtime_checks`; `create_matrix` looks up which of these images exist in `ghcr.io/<owner>/discopop-ci`, and `prepare_images` (a GitHub-hosted runner) builds and pushes only the missing ones, so it is usually skipped; the tag is a hash of the base image, the install command and `IMAGE_REVISION` (bump it in `create_matrix` to rebuild all images, e.g. for newer packages)
- the `benchmarks` job runs in the environment of the LLVM 21 matrix entry (`primary_image`), which both configurations contain, and restores its venv; `static_checks` needs no image (only black and ruff, pinned in `requirements-dev.txt`)
- the built code is not part of the images: `python_tests` restores or builds a venv with all DiscoPoP packages (installed without `-e`; editable installs are a developer convenience) per environment and saves it with `actions/cache` (composite action `.github/actions/prepared-venv`), keyed by the image and a hash of the package sources and `requirements-dev.txt`; the profiler wheel is cached separately, keyed by `profiler/` only, so a change of the Python sources does not rebuild the profiler. The `benchmarks` job restores the venv of the primary environment
- changing an install command means changing it in `create_matrix` only
- runners: the jobs that only decide, evaluate or lint (`create_matrix`, `prepare_images`, `static_checks`, `checks_successful`) run on GitHub-hosted runners (`ubuntu-latest`) and start at once; everything that builds or runs DiscoPoP runs on the self-hosted runners, where every job and every stage (`needs`) costs a wait for a free runner in busy times: prefer a step in an existing job over a new job

### Supported versions and CI matrix
- LLVM/clang 19-22 (accepted by `profiler/CMakeLists.txt` and `profiler/hatch_build.py`), Python >= 3.11 (`requires-python` of every package)
- the CI runs on pushes to master, on every pull request and on manual runs (`workflow_dispatch`); a commit is tested once, so a feature branch is tested through its pull request (also the pull requests of a stack, whose target is another feature branch) and a branch without one by a manual run; the full matrix only runs when merging into master (pushes to it, and pull requests targeting it); every other pull request and manual run is "reduced": the matrix only tests debian 13 / LLVM 21, and only the environments that run needs are prepared. The jobs outside the matrix run in both cases
- the `benchmarks` job only runs in a full run and on manual runs (output `benchmarks` of `create_matrix`); `checks_successful` accepts the skipped benchmark of a reduced run
- a job runs only if the changes can affect it: `create_matrix` (step "Find out which jobs the changes affect", function `irrelevant`) lists per job the paths that cannot (documentation (`docs/`, `design/`, READMEs; not every `.md`: the code loads some) for all; the Python packages besides the profiler and their tests for the profiler jobs, i.e. `profiler_unit_tests`, `runtime_checks`, `benchmarks` and the steps for `test/instrumentation` / `test/profiler` of `python_tests`), any other path runs the job; the changes are those of the pull request (against the merge base) resp. of a push to master; manual and local runs, a diff the API cannot list completely and a failure of the step run everything (outputs `run_<job>`, tested `!= 'false'`); `checks_successful` accepts these skips and names them; a new directory that the profiler jobs do not depend on belongs into `irrelevant`; a skipped benchmark replaces an earlier benchmark comment by a note (job `benchmark_note`), and the `benchmark-breakdown` label does not run it: use a manual run
- a push to master whose tree a pull request run tested with the full matrix already (the merge of a pull request that was up to date with master) is not tested again: `create_matrix` finds that run (step "Find out whether a pull request run tested this tree already", output `tested_by`), the checks are skipped and `checks_successful` names the run (only `warm_caches` saves the venv and profiler wheel caches of master, which the pull requests into it restore); if the lookup fails, the push is tested
- the tests of a matrix entry are split into the jobs `python_tests` (steps for mypy, the unit tests, `test/instrumentation`, `test/profiler` and `test/end_to_end`; every step runs, so a run reports all failing kinds) and `profiler_unit_tests` (`DiscoPoP_UT`, `DiscoPoP_Pass_UT`); `static_checks` (license tags, black, ruff, `scripts/dev/release.py check`) does not depend on the platform and runs once
- `runtime_checks` (tools image: ASan+UBSan and TSan unit tests, leak check of instrumented programs, coverage; every step runs) runs next to them; the `benchmarks` job starts once all of these jobs have succeeded
- `checks_successful` covers the matrix entries of the run, i.e. LLVM 21 in a reduced, all entries in a full run; its log names the configuration
- the matrix created by the `create_matrix` job in `.github/workflows/ci.yml` covers each of these once instead of the full cross product: ubuntu 24.04 / LLVM 19 / Python 3.11 (deadsnakes PPA), ubuntu 24.04 / LLVM 20 / Python 3.12, debian 13 / LLVM 21 (apt.llvm.org) / Python 3.13, debian 13 / LLVM 22 / Python 3.13
- when changing the supported range, update the matrix, `requires-python`, the black `target-version` in the root `pyproject.toml` and `docs/setup/discopop.md` together

### Published packages (PyPI)
- `.github/workflows/published_packages.yml` tests the published packages instead of the checkout: on a GitHub-hosted Ubuntu 24.04 with the apt packages of `docs/setup/discopop.md`, `scripts/dev/check_published_installation.py --channel stable|pre-release` installs `discopop` from PyPI into a new venv with the command of the installation guide (`pip install discopop` resp. `pip install --pre discopop`, which also takes pre-releases of third-party dependencies), and checks `pip check`, that every DiscoPoP package is installed at least in the newest version of its channel, that every command starts (`--help`, except the compiler wrappers) and that the example (`example/`) is instrumented, profiled and explored with at least one suggestion; only `example/` is taken from the checkout
- a release that cannot pass is listed in `KNOWN_FAILURES` of the script (channel, version of `discopop`, reason): its failures become warnings and the job succeeds; the entry stops applying once a newer release of the channel is published. At the moment: stable 5.0.2, the monolithic release before the split, whose sdist does not build
- it runs at the end of the workflow "Release" (`workflow_call`, when it published a package), on pull requests changing the workflow, the script or `example/`, and manually; it is not part of `ci.yml`, as its result does not depend on the commit and a broken release would fail every pull request
- the docs (`README.md`, `docs/getting_started.md`, `docs/setup/discopop.md`) show the install commands of both channels side by side (stable `pip install discopop`, pre-release `pip install --pre discopop`), which are the commands this check runs; their warning that `pip install discopop` installs the outdated 5.0.2 goes with the first stable release of the split packages

### Releases
- a release is a change of `VERSION` files merged into master; no tags are set by hand: `.github/workflows/release.yml` runs after a successful CI run of a push to master (`workflow_run`; manually on master to repeat a failed one, only if the CI of the push of that commit succeeded), publishes every package whose `VERSION` is not on PyPI (`scripts/dev/release.py plan`) in the order of `PACKAGES` there (every package after the DiscoPoP packages it requires; `discopop` last), builds all of them before the first upload (profiler and hotspot detection as sdist only), tags the tested commit right after each upload (`continue-on-error`, a last step fails on a missing tag; `scripts/dev/tag_release.sh`: `<prefix>_v<version>`, `v<version>` for `discopop`) and calls `published_packages.yml`
- the version alone decides stable or pre-release; the draft GitHub release is commented out in `release.yml`; PyPI lists `release.yml` (environment `pypi`) as trusted publisher of every package
- `scripts/dev/release.py check` (step of `static_checks`; tests in `test/scripts/test_release.py`) fails if a requirement between the packages excludes the `VERSION` of the checkout, if `discopop` does not require every package, or if a package with a final version names a pre-release in a requirement on a DiscoPoP package; a new package belongs into `PACKAGES` (and the build / upload steps of `release.yml`)

## Benchmarks
### Runtime library micro-benchmarks
- Google Benchmark micro-benchmarks for the runtime library data structures live in `benchmark/`
- they are built through the root `CMakeLists.txt`: `cmake -S . -B build_tests -DCMAKE_BUILD_TYPE=Release -DDP_BUILD_UNITTESTS=1`, then `cmake --build build_tests --target DiscoPoP_BM -j "$(nproc)"`, then run `build_tests/benchmark/DiscoPoP_BM`

### Runtime library benchmark variants
- `profiler/rtlib/CMakeLists.txt` builds the runtime 18 times when `DP_BUILD_UNITTESTS=1`: the shipped `DiscoPoP_RT`, plus `DiscoPoP_RT_EmptyCallbacks` (no callback body at all) and one `DiscoPoP_RT_Only_<CALLBACK>` per callback (only that body)
- the switch is `CallbackBodyEnabled(CallbackId)` in `profiler/rtlib/callback_scope.hpp`, driven by `DP_BENCHMARK_EMPTY_CALLBACKS` and `DP_BENCHMARK_ONLY_CALLBACK=<enumerator>`; it is a compile-time constant, so a body that is off is gone from the generated code rather than skipped over
- build them all with `cmake --build build_tests --target DiscoPoP_RT_BenchmarkVariants`; they are not installed and must never be linked into a profiled program
- the shared half of the runtime is compiled once into `DiscoPoP_RT_BenchmarkShared` and reused; `DiscoPoP_CALLBACK_SOURCES` in that CMakeLists lists the files whose code depends on the switch (everything including `callback_scope.hpp`) — a new callback file belongs there, not in `DiscoPoP_SHARED_SOURCES`

### Injected callback benchmark
- `benchmark/injected_functions` measures what each callback the LLVM pass injects costs, split into the call the pass adds and the body the runtime executes inside it
- to run it: `venv/bin/python benchmark/injected_functions/run_callback_benchmark.py`; it configures, builds `DiscoPoP_BM_Callbacks` and `DiscoPoP_BM_Callbacks_Empty`, runs both and subtracts them per callback
- `--no-build`, `--filter <regex>`, `--repetitions <n>` and `--min-time <s>` shorten the run while iterating; `--json-out` / `--markdown-out` write machine readable results
- it fails when a binary does not build or run, when the runtime does not come up, or when the two runs no longer agree on the set of benchmarks; the times are reported, never enforced
- the binaries need `DOT_DISCOPOP` to point at a directory containing a `profiler/` subdirectory when run by hand -- the runtime opens its result files before `main`; the driver supplies one
- see `benchmark/injected_functions/README.md` for what is and is not covered, and for how to add a callback
- a step of the CI job `benchmarks` runs it where the benchmarks run (see "Supported versions and CI matrix"), compared with the previous version (see "Benchmark comparison in CI"); the `--callback-breakdown` of the pass overhead benchmark only on request; the step is `continue-on-error`, so it never fails `checks_successful`

### Pass overhead benchmark
- `benchmark/pass_overhead` compiles the test programs in `benchmark/pass_overhead/programs` twice -- once plain, once with the LLVM pass from `profiler/DiscoPoP` plus the linked runtime library -- and reports compile time, run time and binary size side by side
- it needs the profiler installed without `-e`: `venv/bin/pip install -r requirements-dev.txt ./profiler`
- to run it: `venv/bin/python benchmark/pass_overhead/run_pass_benchmark.py`
- `--filter <substring>` and `--repetitions <n>` shorten the run while iterating; `--json-out` / `--markdown-out` write machine readable results
- it fails when a program does not build or run, or when the instrumented binary stops reproducing the baseline output; timings only fail the run if `--max-compile-factor` / `--max-run-factor` are given
- a step of the CI job `benchmarks` runs it (without timing limits) and fails the job, which is part of `checks_successful`: a program that no longer builds, runs or reproduces its output fails the pipeline
- adding a program means dropping a `.cpp` file with a `// BENCHMARK: <description>` comment into `benchmark/pass_overhead/programs`; see `benchmark/pass_overhead/README.md`
- `--callback-breakdown` additionally builds every program against each runtime variant above, which attributes the whole-program overhead to the individual callbacks; it needs the variants built and links *every* instrumented configuration from `--variants-dir` so they all come from one build
- the breakdown rows do not add up to the total: a body running on its own never saturates the access queue, so the main thread never waits for the workers the way it does in a real profiling run. Read it as a ranking, not as a decomposition

### Benchmark comparison in CI
- the pass overhead and the callback benchmark (steps of the job `benchmarks`) measure the version under test and the version before it (a pull request: the tip of its target branch; a push: the state before the push; determined in `create_matrix`) on the same runner, interleaved round by round; they run last and one after the other, so no other job of the run competes for the machine
- the version before is prepared by the composite action `.github/actions/base-version`: a checkout in `base/` and its profiler in `venv_base` (the wheel is cached like the one of the version under test, `.github/actions/profiler-wheel`); the drivers of the version under test are used for both, so only the profiler (and the sources of the callback benchmark) come from the older version. A version that cannot be prepared or measured is left out, and the report says why
- the last steps of the job `benchmarks` turn the results (artifact `benchmark-results`) into a comment on the pull request (updated by every run), the job summary and the artifact `benchmark-report` (self-contained HTML with charts, plus the comparison as JSON)
- a change is flagged (⚠️ regression / ✅ improvement) when it exceeds 10% and, where measured repeatedly, is significant (two-sided Mann-Whitney U test, p < 0.05); callback changes below 0.25 ns are never flagged. Flags never fail the CI; a regression is for the reviewer to judge
- the callback breakdown takes long and only runs on request: the pull request label `benchmark-breakdown` (`.github/workflows/benchmark_breakdown.yml` re-runs the job `benchmarks` of the latest CI run, which reads the labels when it runs; every further run includes it while the label is set) or the input `callback_breakdown` of a manual run
- the code lives in `benchmark/compare`: `run_ab_benchmarks.py` measures both versions, `compare_benchmarks.py` writes the reports, the package `benchmark_compare` holds statistics, loading and formatting (standard library only, unit tests colocated as `test_*.py`, part of the bare `pytest` run); see `benchmark/compare/README.md`

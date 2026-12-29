# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

import logging
import os
import platform
import json
import re
import shutil
import signal
import subprocess
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from filelock import FileLock

from discopop_library.PatchApplicator.PatchApplicationResult import PatchApplicationResult, read_application_result
from discopop_library.ProjectManager.ProjectManagerArguments import ProjectManagerArguments
from discopop_library.ProjectManager.configurations.execution_time import (
    TIME_SOURCE_CONSOLE,
    TIME_SOURCE_FALLBACK,
    TIME_SOURCE_WALL_CLOCK,
    extract_execution_time,
)
from discopop_library.ProjectManager.configurations.instrumentation_checks import (
    DP_SETTINGS,
    HD_SETTINGS,
    CheckResult,
    Snapshot,
    check_build,
    check_profiling_run,
    take_snapshot,
)
from discopop_library.ProjectManager.configurations.project_environment import (
    DOT_DISCOPOP_VARIABLE,
    ProjectDirectories,
    build_environment,
    describe_project_variables,
    ignored_settings_warning,
    project_directories_of,
    record_instrumented_directories,
)
from discopop_library.ProjectManager.services import build_thread_count, callpath_pruning, openmp_handling
from discopop_library.ProjectManager.configurations.repetitions import (
    SINGLE_MEASUREMENT,
    TIME_AGGREGATE_FAILED_RUN,
    TIME_AGGREGATE_MEDIAN,
    TIME_AGGREGATE_NOT_MEASURED,
    select_representative,
    validate_repetitions,
)

PATH = str

# Return code stored for a run that was never started because the requested
# parallelization suggestions could not be applied. It is deliberately not 0: such a
# record carries no measurement, and treating it as a successful run would report the
# unmodified sequential code as a parallel configuration without a speedup.
NOT_EXECUTED_RETURN_CODE = -1
# the exit status of coreutils' ``timeout`` when it stopped the command
TIMEOUT_EXIT_CODE = 124

logger = logging.getLogger("ConfigurationManager")


# Resolution of a recorded wall clock time, in decimal places of a second.
WALL_CLOCK_DECIMALS = 6


def _resolve_compiler(cmd: str, search_path: str) -> str:
    """Resolve an unversioned clang/clang++ to an installed versioned binary.

    Settings default CC/CXX to the unversioned ``clang``/``clang++`` names, but
    many distributions only ship versioned binaries (e.g. ``clang-21``) with no
    bare ``clang`` symlink. If ``cmd`` already resolves on ``search_path`` it is
    returned unchanged; if it is a bare ``clang``/``clang++`` that does not
    resolve, fall back to the highest ``clang-<N>``/``clang++-<N>`` found on
    ``search_path``. Anything else is returned unchanged so the build fails with
    its own error rather than being silently rewritten.
    """
    if shutil.which(cmd, path=search_path):
        return cmd
    if cmd not in ("clang", "clang++"):
        return cmd
    pattern = re.compile(re.escape(cmd) + r"-(\d+)$")
    best: Optional[Tuple[int, str]] = None
    for directory in (search_path or "").split(os.pathsep):
        if not directory or not os.path.isdir(directory):
            continue
        try:
            entries = os.listdir(directory)
        except OSError:
            continue
        for name in entries:
            match = pattern.match(name)
            if match and shutil.which(name, path=search_path):
                version = int(match.group(1))
                if best is None or version > best[0]:
                    best = (version, name)
    return best[1] if best else cmd


class _RunOutcome(NamedTuple):
    """What one run of a script produced, before it is written to the results file.

    ``time`` is the measurement of interest -- the wall clock time, or what the
    program reported about itself when asked for -- and ``wall_clock_time`` is
    always the real duration of the process. The two coincide unless an
    execution time was read from the output.
    """

    returncode: int
    time: float
    wall_clock_time: float
    time_source: str
    stdout: str
    stderr: str
    timeout_expired: bool


def _communicate_streaming(p: "subprocess.Popen[bytes]", output_callback: Callable[[str], None]) -> Tuple[bytes, bytes]:
    """Like ``p.communicate()``, but pass every line of stdout and stderr to ``output_callback`` as it appears."""
    import threading

    collected: Dict[str, List[bytes]] = {"stdout": [], "stderr": []}
    lock = threading.Lock()

    def pump(name: str, pipe: Any) -> None:
        for line in iter(pipe.readline, b""):
            collected[name].append(line)
            try:
                with lock:
                    output_callback(line.decode("utf-8", errors="replace"))
            except Exception as error:  # a failing display must not stop the build
                logger.debug("output callback failed: " + str(error))
        pipe.close()

    threads = [
        threading.Thread(target=pump, args=("stdout", p.stdout), daemon=True),
        threading.Thread(target=pump, args=("stderr", p.stderr), daemon=True),
    ]
    for thread in threads:
        thread.start()
    p.wait()
    for thread in threads:
        thread.join()
    return b"".join(collected["stdout"]), b"".join(collected["stderr"])


def _stop_timed(process: "subprocess.Popen[bytes]") -> None:
    """End a script started through coreutils' ``timeout`` and the programs it runs. ``timeout`` puts itself and them
    into a process group of their own, so a Ctrl-C (which a terminal sends to the group of this process) does not reach
    them; it passes a SIGTERM on to its group."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        try:
            # its group has its process id; there is none if the signal came before it was created
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            process.kill()
        process.wait()


def _run_once(
    script_path: PATH,
    project_copy_root_path: PATH,
    my_env: Dict[str, str],
    thread_count: int,
    timeout: Optional[float],
    execution_time_regex: Optional[str],
    process_started_callback: Optional[Callable[["subprocess.Popen[bytes]"], None]],
    output_callback: Optional[Callable[[str], None]] = None,
) -> _RunOutcome:
    """Run the script once and report what it took.

    Split out of :func:`execute_configuration` so that a measurement can be
    repeated (see
    :mod:`discopop_library.ProjectManager.configurations.repetitions`) without
    redoing everything around it: the project copy, the environment and the
    settings are prepared once and every repetition runs against them.
    """
    timeout_expired = False
    stdout = b""
    stderr = b""
    start = time.perf_counter()
    try:
        if timeout is None:
            cmd = f"/bin/bash {str(script_path)}"
        else:
            cmd = f"timeout {str(timeout)} /bin/bash {str(script_path)}"
        p = subprocess.Popen(
            cmd,
            cwd=project_copy_root_path,
            executable="/bin/bash",
            shell=True,
            stderr=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=my_env,
        )

        if process_started_callback is not None:
            process_started_callback(p)

        if output_callback is None:
            stdout, stderr = p.communicate()
        else:
            stdout, stderr = _communicate_streaming(p, output_callback)

    except subprocess.TimeoutExpired:
        timeout_expired = True
        os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        print("KILLED PROCESS: ", p.pid)
    except KeyboardInterrupt:
        if timeout is not None:
            _stop_timed(p)
        raise

    # The limit is enforced by coreutils' ``timeout``, which ends the script and exits with 124; the Python side never
    # sees a TimeoutExpired. A script exiting with 124 by itself is indistinguishable from it, which is acceptable: it
    # failed either way.
    if timeout is not None and p.returncode == TIMEOUT_EXIT_CODE:
        timeout_expired = True
        logger.warning(
            os.path.basename(script_path) + " was stopped after the timeout of " + str(timeout) + " s expired."
        )

    # Microseconds, not milliseconds: a run shorter than half a millisecond used to
    # be recorded as 0.0s, which every consumer reads as "no measurement" (and a
    # speedup over it is a division by zero).
    elapsed = round((time.perf_counter() - start), WALL_CLOCK_DECIMALS)

    # A program reporting its own execution time excludes what is of no interest
    # (setup, teardown, reading and writing files); prefer that value, but never
    # silently: a run whose pattern found nothing is reported as falling back to
    # the wall clock time, so a measurement is never mistaken for the other kind.
    wall_clock_time = elapsed
    time_source = TIME_SOURCE_WALL_CLOCK
    if execution_time_regex is not None and not timeout_expired:
        reported_time = extract_execution_time(
            stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace"), execution_time_regex
        )
        if reported_time is None:
            time_source = TIME_SOURCE_FALLBACK
            logger.warning(
                "Falling back to the wall clock time of "
                + os.path.basename(script_path)
                + ": its output did not report an execution time."
            )
        else:
            # Taken as printed: the program chose its own resolution, and rounding it
            # here turned sub-millisecond runs into 0.0s.
            elapsed = reported_time
            time_source = TIME_SOURCE_CONSOLE
            logger.debug("-> execution time reported by the program: " + str(elapsed) + "s")

    # what a script printed before its timeout expired tells how far it got: kept
    decoded_stdout = stdout.decode("utf-8", errors="replace")
    decoded_stderr = stderr.decode("utf-8", errors="replace")

    logger.debug("-> return code: " + str(p.returncode))
    logger.debug("-> thread count: " + str(thread_count))
    logger.debug("-> stdout:\n" + decoded_stdout)
    logger.debug("-> stderr:\n" + decoded_stderr)
    logger.debug("-> elapsed time: " + str(elapsed) + "s")

    return _RunOutcome(
        returncode=p.returncode,
        time=elapsed,
        wall_clock_time=wall_clock_time,
        time_source=time_source,
        stdout=decoded_stdout,
        stderr=decoded_stderr,
        timeout_expired=timeout_expired,
    )


def _path_in_copy(path: PATH, project_root: PATH, project_copy_root_path: PATH) -> PATH:
    """The path ``path`` below ``project_root`` has in the copy of the project; other paths are left alone."""
    absolute_path = os.path.abspath(path)
    absolute_root = os.path.abspath(project_root)
    if os.path.commonpath([absolute_path, absolute_root]) != absolute_root:
        return path
    return os.path.join(project_copy_root_path, os.path.relpath(absolute_path, absolute_root))


def project_directories_of_arguments(arguments: ProjectManagerArguments) -> ProjectDirectories:
    """The project directories of the runs of ``arguments``: the stored ones, each list replaced by the one given on
    the command line (``--project-include-dirs`` / ``--project-exclude-dirs``)."""
    return project_directories_of(
        arguments.project_dir, arguments.project_root, arguments.project_include_dirs, arguments.project_exclude_dirs
    )


# The settings files of the instrumented modes, and the modes' names.
_INSTRUMENTED_MODES = {DP_SETTINGS: "dp", HD_SETTINGS: "hd"}

# What makes a script that succeeded fail its instrumentation checks.
INSTRUMENTATION_CHECK_FAILED_RETURN_CODE = 1


def _apply_instrumentation_checks(outcome: _RunOutcome, checks: CheckResult) -> _RunOutcome:
    """``outcome`` with the messages of ``checks`` appended to its stderr; a failed check fails it."""
    messages = checks.messages()
    if not messages:
        return outcome
    for message in messages:
        if message.startswith("NOTE: "):
            logger.info(message)
        else:
            logger.warning(message)
    stderr = outcome.stderr + ("\n" if outcome.stderr and not outcome.stderr.endswith("\n") else "")
    stderr += "\n".join("DiscoPoP " + message for message in messages) + "\n"
    returncode = outcome.returncode
    if checks.errors and returncode == 0:
        returncode = INSTRUMENTATION_CHECK_FAILED_RETURN_CODE
    return outcome._replace(stderr=stderr, returncode=returncode)


def execute_configuration(
    arguments: ProjectManagerArguments,
    project_copy_root_path: PATH,
    config_path: PATH,
    settings_path: PATH,
    script_path: PATH,
    thread_count: int,
    timeout: Optional[float] = None,
    process_started_callback: Optional[Callable[["subprocess.Popen[bytes]"], None]] = None,
    execution_time_regex: Optional[str] = None,
    measurement: Optional[Dict[str, Any]] = None,
    repetitions: int = SINGLE_MEASUREMENT,
    should_abort: Optional[Callable[[], bool]] = None,
    store_result: bool = True,
    dot_discopop: Optional[PATH] = None,
    result_annotations: Optional[Dict[str, Any]] = None,
    output_callback: Optional[Callable[[str], None]] = None,
    callpath_pruning_environment: Optional[Dict[str, str]] = None,
    extra_environment: Optional[Dict[str, str]] = None,
) -> Optional[Tuple[int, float, str, str]]:
    """Run one script of a configuration and record what it took.

    ``execution_time_regex``, when given, is searched for in the script's output
    and the value it finds is reported as the elapsed time in place of the
    measured wall clock time -- see
    :mod:`discopop_library.ProjectManager.configurations.execution_time`. Callers
    pass it only for ``execute.sh``: ``compile.sh`` and ``validate.sh`` run
    through this function too, but produce no measurement. The wall clock time is
    recorded alongside either way, and remains the reported time whenever the
    pattern finds nothing.

    ``repetitions`` runs the script that many times and reports the median of
    the measured times -- see
    :mod:`discopop_library.ProjectManager.configurations.repetitions`, which also
    explains why one of the runs is singled out rather than each field averaged
    separately. Callers pass it for ``execute.sh`` alone, for the same reason
    they pass ``execution_time_regex`` there alone: the other scripts produce no
    measurement, so repeating them would only cost time. Everything but the run
    itself -- the project copy, the environment, the settings -- is prepared once
    and shared by every repetition.

    ``measurement``, if given, is updated with the record written to
    ``execution_results.json``. A caller needing more than the reported time --
    the autotuner derives its per-candidate timeout from ``wall_clock_time``,
    which has to bound the whole process -- reads it from there rather than from
    the return value, whose shape many callers depend on.

    ``store_result=False`` runs the script without recording it in
    ``execution_results.json`` (and leaves ``measurement`` alone): a test
    compilation of the GUI belongs to no configuration and measures nothing.

    ``dot_discopop`` replaces the ``.discopop`` directory of the run root as ``DOT_DISCOPOP`` of the script, which
    is where an instrumented program reads its static data from and writes its results to (see
    :mod:`discopop_library.ProjectManager.configurations.runs`). ``result_annotations`` are stored with the record
    in ``execution_results.json`` (which build and run it belongs to); they take no part in telling records apart.

    ``output_callback`` receives the output of the script (stdout and stderr, line by line) while it runs.

    ``extra_environment`` is added to the environment of the script last (``DP_BUILD_KIND`` of a build).

    ``callpath_pruning_environment`` is the call path pruning a ``dp`` compilation gets (the variables of
    :func:`callpath_pruning.environment`); the builds compute it once for their fingerprint and the compilation. If
    not given, it is computed.
    """
    # Checked before anything else is done, so that an invalid request fails early.
    repetition_error = validate_repetitions(repetitions)
    if repetition_error is not None:
        raise ValueError("repetitions: " + repetition_error)

    # check prerequisites
    if not os.path.exists(settings_path):
        return None

    config_name = os.path.basename(config_path)
    settings_name = os.path.basename(settings_path)
    script_name = os.path.basename(script_path)

    config_path = _path_in_copy(config_path, arguments.project_root, project_copy_root_path)
    settings_path = _path_in_copy(settings_path, arguments.project_root, project_copy_root_path)
    script_path = _path_in_copy(script_path, arguments.project_root, project_copy_root_path)
    project_copy_dp_path = os.path.join(project_copy_root_path, ".discopop")

    # get applied suggestions
    applied_suggestions = read_applied_suggestions(project_copy_dp_path)
    # ... and whether all *requested* suggestions actually made it into the code
    application_result = read_application_result(os.path.join(project_copy_dp_path, "patch_applicator"))

    # load environment settings
    logger.debug(
        "executing configuration: "
        + str(os.path.basename(config_path))
        + " --- "
        + str(os.path.basename(script_path))
        + " --- "
        + str(os.path.basename(settings_path))
    )
    with open(settings_path, "r") as f:
        settings = json.load(f)
    logger.debug("-> settings:\n" + str(settings))

    # prepare environment variables
    # The process-wide working directory is deliberately left alone: this function runs in
    # worker threads, and os.chdir would change the directory of every other thread.
    # The script is started with cwd=project_copy_root_path instead (see _run_once).
    # what is project code (the included and excluded directories of the Project Setup stage): the excluded ones
    # become absolute paths in the copy; entries set in the settings are kept
    project_directories = project_directories_of_arguments(arguments)
    my_env: Dict[str, str] = build_environment(
        os.environ, settings, project_directories, project_copy_root_path, arguments.project_root
    )
    logger.info(describe_project_variables(my_env))
    # call path pruning of the profiler build (only the instrumented compilation of the profiling mode reads it). The
    # project's setting is the only source: variables from the environment or the settings file are removed
    pruning_environment: Dict[str, str] = {}
    pruning_warnings: List[str] = []
    prunes_call_paths = settings_name == DP_SETTINGS and script_name.startswith("compile")
    if prunes_call_paths:
        ignored = [name for name in callpath_pruning.VARIABLES if name in my_env]
        for name in ignored:
            del my_env[name]
        if ignored:
            pruning_warnings.append(
                ", ".join(ignored)
                + " set in the environment or the settings file is ignored: call path pruning is configured in the "
                'project (GUI: Build stage, "Call path pruning").'
            )
        if callpath_pruning_environment is None:
            callpath_pruning_environment = callpath_pruning.environment(arguments, config_name)
        pruning_environment = dict(callpath_pruning_environment)
        my_env.update(pruning_environment)
        for text in (
            callpath_pruning.inactive_warning(arguments, config_name),
            callpath_pruning.no_hotspots_warning(arguments, config_name),
        ):
            if text is not None:
                pruning_warnings.append(text)
    # OpenMP flags of an instrumented compilation: kept with a warning unless the project says otherwise. The
    # project's setting is the only source, as for the pruning
    openmp_warnings: List[str] = []
    instrumented_compilation = settings_name in _INSTRUMENTED_MODES and script_name.startswith("compile")
    if instrumented_compilation:
        ignored_openmp = tuple(name for name in openmp_handling.VARIABLES if name in my_env)
        for name in ignored_openmp:
            del my_env[name]
        text = openmp_handling.ignored_variables_warning(ignored_openmp)
        if text is not None:
            openmp_warnings.append(text)
        my_env.update(openmp_handling.environment(arguments))
    # nproc honors OMP_NUM_THREADS: a compile script only gets the thread count of the run if the project says so,
    # otherwise `make -j $(nproc)` of a par:8 build would run 8 jobs. A value of the environment or the settings file
    # is left alone
    if not script_name.startswith("compile") or build_thread_count.passes_thread_count_to_builds(arguments):
        my_env["OMP_NUM_THREADS"] = str(thread_count)
    if dot_discopop is not None:
        my_env[DOT_DISCOPOP_VARIABLE] = os.path.abspath(dot_discopop)

    # Ensure the PATH includes the directory where discopop tools are found
    import sys

    venv_bin = os.path.dirname(sys.executable)
    if venv_bin not in my_env.get("PATH", ""):
        my_env["PATH"] = venv_bin + os.pathsep + my_env.get("PATH", "")

    # Resolve unversioned clang/clang++ to an installed versioned binary when no
    # bare clang is on PATH (common on distros shipping only clang-<N>). Done
    # after PATH is finalized so the venv bin is included in the search.
    for compiler_key in ("CC", "CXX"):
        original = my_env.get(compiler_key, "")
        if not original:
            continue
        resolved = _resolve_compiler(original, my_env.get("PATH", ""))
        if resolved != original:
            logger.info("Resolved %s=%s to %s (no bare %s on PATH)", compiler_key, original, resolved, original)
            my_env[compiler_key] = resolved

    # set by the caller last (DP_BUILD_KIND of a build, configurations/building.py)
    my_env.update(extra_environment or {})

    # print("MYENV:")
    # for key in my_env:
    #    print("--> ", key, " : ", my_env[key])

    # Only the instrumented modes are checked; the others need no marker in .discopop.
    snapshot = (
        take_snapshot(my_env[DOT_DISCOPOP_VARIABLE])
        if settings_name in _INSTRUMENTED_MODES
        else Snapshot(started=time.time())
    )
    if instrumented_compilation:
        # the wrappers only report the first sighting of a build: forget the one of an earlier compilation
        openmp_handling.clear_flags_seen(my_env[DOT_DISCOPOP_VARIABLE])
    outcomes: List[_RunOutcome] = []
    for repetition in range(repetitions):
        if repetitions > 1:
            logger.debug("-> repetition " + str(repetition + 1) + " of " + str(repetitions))
        outcome = _run_once(
            script_path,
            project_copy_root_path,
            my_env,
            thread_count,
            timeout,
            execution_time_regex,
            process_started_callback,
            output_callback,
        )
        outcomes.append(outcome)
        # Asked between repetitions so that stopping a repeated run does not have
        # to wait for the remaining ones. Terminating the running process is the
        # caller's business (process_started_callback hands it over); this only
        # keeps the loop from starting another.
        if should_abort is not None and should_abort():
            logger.debug("-> stopping after " + str(repetition + 1) + " repetitions: aborted by the caller.")
            break
        # Repetitions exist to average the noise out of a *working* run. A
        # configuration that failed or ran into its timeout will do so again, so
        # running it another four times would only cost time -- and the entry
        # recorded below has to be that failure in either case.
        if outcome.returncode != 0 or outcome.timeout_expired:
            if repetition + 1 < repetitions:
                logger.debug(
                    "-> stopping after "
                    + str(repetition + 1)
                    + " of "
                    + str(repetitions)
                    + " repetitions: the run did not succeed."
                )
            break

    # What the median is taken over; narrowed below when a pattern was given and
    # only some repetitions matched it.
    usable = outcomes
    if outcomes[-1].returncode != 0 or outcomes[-1].timeout_expired:
        # The run that failed is what has to be reported: a median taken among the
        # repetitions that did succeed would describe the configuration as working.
        # Its time is that one run's, so it is not labelled as an aggregate either.
        representative = outcomes[-1]
        time_aggregate = TIME_AGGREGATE_FAILED_RUN
    else:
        # A repetition whose output did not report a time was measured by the wall
        # clock instead, which systematically includes the setup, teardown and file
        # I/O the pattern exists to exclude. Taking a median across the two would
        # let those runs bias the result upward -- and a program that only
        # intermittently prints its timing is exactly the flaky case repetitions are
        # meant to help with -- so they are left out of the choice. Unless none
        # reported a time at all: the wall clock times are then all there is, and
        # their median is what the run would have reported anyway.
        usable = [outcome for outcome in outcomes if outcome.time_source != TIME_SOURCE_FALLBACK]
        if usable and len(usable) < len(outcomes):
            logger.warning(
                str(len(outcomes) - len(usable))
                + " of "
                + str(len(outcomes))
                + " repetitions of "
                + os.path.basename(script_path)
                + " did not report an execution time; their wall clock times are excluded from the median."
            )
        if not usable:
            usable = outcomes
        representative = usable[select_representative([outcome.time for outcome in usable])]
        time_aggregate = TIME_AGGREGATE_MEDIAN
    if len(usable) > 1 and time_aggregate == TIME_AGGREGATE_MEDIAN:
        logger.debug(
            "-> reported time: "
            + str(representative.time)
            + "s ("
            + TIME_AGGREGATE_MEDIAN
            + " of "
            + str([outcome.time for outcome in usable])
            + ")"
        )

    # An instrumented build or run can succeed without producing what DiscoPoP needs; see instrumentation_checks.
    checks = CheckResult()
    if representative.returncode == 0 and not representative.timeout_expired:
        if script_name.startswith("compile"):
            checks = check_build(
                snapshot,
                settings_name,
                project_copy_root_path,
                my_env[DOT_DISCOPOP_VARIABLE],
                project_directories.included,
            )
            mode = _INSTRUMENTED_MODES.get(settings_name)
            if mode is not None and not checks.errors:
                record_instrumented_directories(my_env[DOT_DISCOPOP_VARIABLE], mode, project_directories)
                openmp_handling.record_state(
                    my_env[DOT_DISCOPOP_VARIABLE], mode, my_env.get(openmp_handling.STRIP_VARIABLE) == "1"
                )
                if mode == "dp":
                    callpath_pruning.record_state(
                        my_env[DOT_DISCOPOP_VARIABLE],
                        callpath_pruning.state_of(pruning_environment, arguments.dot_dp),
                    )
        elif script_name == "execute.sh":
            checks = check_profiling_run(snapshot, settings_name, my_env[DOT_DISCOPOP_VARIABLE])
    checks.warnings.extend(pruning_warnings)
    checks.warnings.extend(openmp_warnings)
    if instrumented_compilation and representative.returncode == 0 and not representative.timeout_expired:
        openmp_warning, openmp_note = openmp_handling.outcome_message(my_env[DOT_DISCOPOP_VARIABLE])
        if openmp_warning is not None:
            checks.warnings.append(openmp_warning)
        if openmp_note is not None:
            checks.notes.append(openmp_note)
    if (
        callpath_pruning.HOTSPOTS_VARIABLE in pruning_environment
        and script_name.startswith("compile")
        and representative.returncode == 0
        and not representative.timeout_expired
    ):
        checks.notes.append(
            callpath_pruning.pruning_note(
                pruning_environment[callpath_pruning.HOTSPOTS_VARIABLE],
                representative.stdout + "\n" + representative.stderr,
            )
        )
    warning = ignored_settings_warning(settings, settings_name)
    if warning is not None:
        checks.warnings.append(warning)
    representative = _apply_instrumentation_checks(representative, checks)
    if checks.errors and time_aggregate != TIME_AGGREGATE_FAILED_RUN:
        time_aggregate = TIME_AGGREGATE_FAILED_RUN

    if not store_result:
        return (
            representative.returncode,
            representative.time,
            representative.stdout,
            representative.stderr,
        )

    # save execution results
    stored = _store_execution_result(
        arguments,
        config_name,
        script_name,
        settings_name,
        applied_suggestions,
        application_result,
        {
            "code": representative.returncode,
            "stdout": representative.stdout,
            "stderr": representative.stderr,
            "timeout_expired": representative.timeout_expired,
            "time": representative.time,
            "wall_clock_time": representative.wall_clock_time,
            "time_source": representative.time_source,
            "thread_count": thread_count,
            "executed": True,
            **(result_annotations or {}),
            "repetitions": len(outcomes),
            "repetition_times": [outcome.time for outcome in outcomes],
            "repetition_wall_clock_times": [outcome.wall_clock_time for outcome in outcomes],
            # How each repetition's time came about, so a reader can tell which of
            # them the median was taken over: a "wall_clock_fallback" entry is
            # recorded but excluded from the choice above.
            "repetition_time_sources": [outcome.time_source for outcome in outcomes],
            "time_aggregate": time_aggregate,
            # what was project code in this run (included directories absolute, excluded ones relative to the
            # project root)
            "project_directories": {
                "included": list(project_directories.included),
                "excluded": list(project_directories.excluded),
            },
        },
    )
    if measurement is not None:
        measurement.update(stored)

    return (
        representative.returncode,
        representative.time,
        representative.stdout,
        representative.stderr,
    )


def read_applied_suggestions(dot_discopop_path: PATH) -> List[int]:
    """The suggestion ids the patch applicator actually put into the code."""
    applied_suggestions_file = os.path.join(dot_discopop_path, "patch_applicator", "applied_suggestions.json")
    if not os.path.exists(applied_suggestions_file):
        return []
    try:
        with open(applied_suggestions_file, "r") as f:
            applied: List[int] = json.load(f)["applied"]
            return applied
    except (OSError, json.JSONDecodeError, KeyError):
        return []


def _execution_label(arguments: ProjectManagerArguments) -> str:
    label: str = "" + arguments.label_prefix
    if arguments.apply_suggestions == "auto":
        label += "auto"
    if arguments.apply_suggestions == "prm":
        label += "prm"
    return label


def _store_execution_result(
    arguments: ProjectManagerArguments,
    config_name: str,
    script_name: str,
    settings_name: str,
    applied_suggestions: List[int],
    application_result: Optional[PatchApplicationResult],
    measurement: Dict[str, Any],
) -> Dict[str, Any]:
    """Record one entry: in ``execution_results.json`` or, if ``arguments.execution_records`` names a file, there, for
    :func:`merge_execution_records`.

    ``requested_suggestions`` / ``failed_suggestions`` /
    ``suggestion_application_failed`` are stored next to the measurement so every
    consumer (Report tab, PDF/CSV reports) can tell a genuine measurement apart from
    a run of unmodified code. They are also part of the duplicate key: otherwise a
    failed application -- whose ``applied_suggestions`` is empty -- would overwrite
    the configuration's real no-suggestion baseline entry.
    """
    requested_suggestions = [int(s) for s in application_result.requested] if application_result is not None else []
    failed_suggestions = [int(s) for s in application_result.unapplied] if application_result is not None else []
    result_dict: Dict[str, Any] = {
        "applied_suggestions": applied_suggestions,
        "requested_suggestions": requested_suggestions,
        "failed_suggestions": failed_suggestions,
        "suggestion_application_failed": bool(failed_suggestions),
        "label": _execution_label(arguments),
    }
    result_dict.update(measurement)
    if arguments.execution_records is not None:
        result_dict["host"] = platform.node()
        with open(arguments.execution_records, "a") as f:
            f.write(json.dumps([config_name, script_name, settings_name, result_dict]) + "\n")
    else:
        _merge_execution_results(arguments, [(config_name, script_name, settings_name, result_dict)])
    return result_dict


def merge_execution_records(
    arguments: ProjectManagerArguments, records: Sequence[PATH], directory: Optional[PATH] = None
) -> None:
    """Add the entries of the files ``records``, written by processes on other machines (ProjectManagerArguments.
    execution_records), to ``execution_results.json`` of the project or, for another machine, in ``directory``."""
    entries: List[Tuple[str, str, str, Dict[str, Any]]] = []
    for path in records:
        with open(path, "r") as f:
            for line in f:
                try:
                    config_name, script_name, settings_name, entry = json.loads(line)
                except ValueError:
                    continue  # its writer was killed
                entries.append((config_name, script_name, settings_name, entry))
    if entries:
        _merge_execution_results(arguments, entries, directory)


def _merge_execution_results(
    arguments: ProjectManagerArguments,
    entries: Sequence[Tuple[str, str, str, Dict[str, Any]]],
    directory: Optional[PATH] = None,
) -> None:
    """Append ``entries`` (configuration, script, settings, entry) to ``execution_results.json``; each replaces an
    equivalent one."""
    execution_results_path = os.path.join(directory or arguments.project_dir, "execution_results.json")
    with FileLock(execution_results_path + ".lock"):
        execution_results: Dict[str, Any] = dict()
        if os.path.exists(execution_results_path):
            with open(execution_results_path, "r") as f:
                execution_results = json.load(f)

        for config_name, script_name, settings_name, new in entries:
            known = (
                execution_results.setdefault(config_name, {}).setdefault(script_name, {}).setdefault(settings_name, [])
            )
            # check for duplicates and overwrite them
            known[:] = [
                entry
                for entry in known
                if entry["applied_suggestions"] != new["applied_suggestions"]
                or entry.get("requested_suggestions", []) != new["requested_suggestions"]
                or entry["thread_count"] != new["thread_count"]
                or entry["label"] != new["label"]
            ]
            known.append(new)

        # overwrite the execution results file in one step: the process may be killed (a worker of the autotuner), and
        # others may copy the file
        temporary = execution_results_path + ".tmp"
        with open(temporary, "w") as f:
            json.dump(execution_results, f, sort_keys=True, indent=4)
        os.replace(temporary, execution_results_path)


def record_skipped_execution(
    arguments: ProjectManagerArguments,
    project_copy_root_path: PATH,
    config_path: PATH,
    settings_path: PATH,
    script_path: PATH,
    thread_count: int,
    application_result: PatchApplicationResult,
) -> Dict[str, Any]:
    """Record that a run was skipped because its suggestions could not be applied.

    Compiling and executing the copy would measure the *original* code, so the run is
    not started at all. A placeholder entry is written nonetheless: without it the
    case would be invisible in the Report tab and could not be told apart from a
    configuration that was never requested.
    """
    project_copy_dp_path = os.path.join(project_copy_root_path, ".discopop")
    return _store_execution_result(
        arguments,
        os.path.basename(config_path),
        os.path.basename(script_path),
        os.path.basename(settings_path),
        read_applied_suggestions(project_copy_dp_path),
        application_result,
        {
            "code": NOT_EXECUTED_RETURN_CODE,
            "stdout": "",
            "stderr": application_result.summary(),
            "timeout_expired": False,
            "time": 0.0,
            "wall_clock_time": 0.0,
            "time_source": TIME_SOURCE_WALL_CLOCK,
            "thread_count": thread_count,
            "executed": False,
            # Empty rather than a list holding the placeholder 0.0: the run never
            # happened, so there is no measurement to put in it.
            "repetitions": 0,
            "repetition_times": [],
            "repetition_wall_clock_times": [],
            "repetition_time_sources": [],
            "time_aggregate": TIME_AGGREGATE_NOT_MEASURED,
        },
    )

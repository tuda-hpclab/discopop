# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The job files of the autotuner's Slurm jobs, and the header the user can give them (account, partition, module load).

The user writes ordinary lines of a job file, once for the *measurement jobs* and, if they shall differ, the lines to
add or replace for the *build jobs*. They are stored for the project (``.discopop/project/slurm``) or as the user's
default (``~/.discopop_config/slurm``); the header of a project replaces the default completely. Strongest first: what
the tuner relies on, the options of the command line, the header, the defaults of the tuner. Imports nothing heavy: the
GUI shows and edits the header with this module.
"""

import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

HEADER_FILE = "header.sh"
BUILD_HEADER_FILE = "header_build.sh"
FROM_PROJECT = "project"
FROM_DEFAULT = "default"

# unless the header or the options say otherwise
JOB_NAME = "discopop_autotuner"

_LONG_NAMES = {
    "a": "array",
    "A": "account",
    "b": "begin",
    "c": "cpus-per-task",
    "C": "constraint",
    "d": "dependency",
    "D": "chdir",
    "e": "error",
    "G": "gpus",
    "J": "job-name",
    "L": "licenses",
    "M": "clusters",
    "n": "ntasks",
    "N": "nodes",
    "o": "output",
    "p": "partition",
    "q": "qos",
    "Q": "quiet",
    "s": "oversubscribe",
    "t": "time",
    "w": "nodelist",
    "W": "wait",
    "x": "exclude",
}
_MEMORY = ("mem", "mem-per-cpu", "mem-per-gpu")
_FORBIDDEN = {
    "array": "the tuner decides how many Slurm jobs there are",
    "wait": "the tuner waits by itself",
    "wrap": "the tuner starts its own program",
    "test-only": "nothing would be executed",
}
# what the tuner sets itself, so that these lines say nothing new
_IMPLIED = ("no-requeue", "parsable", "quiet")


@dataclass(frozen=True)
class SlurmHeader:
    measurement: str = ""
    # added to the lines above for the build jobs, where the same option replaces them; None: the same header
    build: Optional[str] = None

    @property
    def empty(self) -> bool:
        return not self.measurement.strip() and not (self.build or "").strip()


# ── storage ──────────────────────────────────────────────────────────────────


def project_header_directory(project_dir: str) -> str:
    """``project_dir`` is ``.discopop/project``."""
    return os.path.join(project_dir, "slurm")


def default_header_directory() -> str:
    return os.path.join(os.path.expanduser("~"), ".discopop_config", "slurm")


def read_header(directory: str) -> Optional[SlurmHeader]:
    """None if there is none; raises OSError / ValueError if it cannot be read: jobs without it would go wrong."""
    texts: List[Optional[str]] = []
    for name in (HEADER_FILE, BUILD_HEADER_FILE):
        path = os.path.join(directory, name)
        texts.append(read_text(path) if os.path.exists(path) else None)
    return None if texts == [None, None] else SlurmHeader(texts[0] or "", texts[1])


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as file:
        return file.read()


def save_header(directory: str, header: SlurmHeader) -> None:
    os.makedirs(directory, exist_ok=True)
    for name, text in ((HEADER_FILE, header.measurement), (BUILD_HEADER_FILE, header.build)):
        path = os.path.join(directory, name)
        if text is None:
            if os.path.exists(path):
                os.remove(path)
            continue
        with open(path + ".tmp", "w", encoding="utf-8") as file:
            file.write(text if not text or text.endswith("\n") else text + "\n")
        os.replace(path + ".tmp", path)


def with_setup(header: SlurmHeader, setup: str) -> SlurmHeader:
    """With the commands that make the interpreter of a cluster available, which its jobs start."""
    return SlurmHeader(header.measurement.rstrip("\n") + "\n" + setup + "\n", header.build) if setup else header


def delete_header(directory: str) -> None:
    for name in (HEADER_FILE, BUILD_HEADER_FILE):
        if os.path.exists(os.path.join(directory, name)):
            os.remove(os.path.join(directory, name))


def load_header(project_dir: str) -> Tuple[SlurmHeader, str]:
    """The header in use, and where it is from (``FROM_PROJECT``, ``FROM_DEFAULT`` or "")."""
    for source, directory in (
        (FROM_PROJECT, project_header_directory(project_dir)),
        (FROM_DEFAULT, default_header_directory()),
    ):
        header = read_header(directory)
        if header is not None:
            return header, source
    return SlurmHeader(), ""


# ── the lines of a header ────────────────────────────────────────────────────


@dataclass(frozen=True)
class Option:
    # the long name if there is one, without dashes
    name: str
    value: Optional[str]

    def line(self) -> str:
        text = ("--" if len(self.name) > 1 else "-") + self.name
        if self.value is None:
            return "#SBATCH " + text
        value = self.value
        if not re.fullmatch(r"[^\s#\"'\\]+", value):
            value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return "#SBATCH " + text + ("=" if len(self.name) > 1 else " ") + value


@dataclass
class _Lines:
    """What the text of a header says."""

    options: List[Option] = field(default_factory=list)
    commands: List[str] = field(default_factory=list)
    shell: Optional[str] = None
    problems: List[str] = field(default_factory=list)


def parse_options(words: Sequence[str]) -> List[Option]:
    """The options of sbatch in ``words``; raises ValueError for a word that belongs to none."""
    options: List[Option] = []
    rest = list(words)
    while rest:
        word = rest.pop(0)
        if not word.startswith("-") or word in ("-", "--"):
            raise ValueError('"' + word + '" is no option of sbatch')
        value: Optional[str] = None
        if word.startswith("--"):
            name, equals, text = word[2:].partition("=")
            value = text if equals else None
        else:
            name = _LONG_NAMES.get(word[1], word[1])
            value = word[2:] or None
        if value is None and rest and not rest[0].startswith("-"):
            value = rest.pop(0)
        options.append(Option(name, value))
    return options


def _parse(text: str) -> _Lines:
    lines = _Lines()
    for number, line in enumerate(text.splitlines(), start=1):
        if number == 1 and line.startswith("#!"):
            lines.shell = line.strip()
            if "bash" not in line:
                lines.problems.append("line 1: only bash is supported")
        elif re.match(r"#SBATCH(\s|$)", line):
            try:
                lines.options += parse_options(shlex.split(line[len("#SBATCH") :], comments=True))
            except ValueError as error:
                lines.problems.append("line " + str(number) + ": " + str(error))
        else:
            lines.commands.append(line)
    return lines


def _key(name: str) -> str:
    """Options with the same key replace each other."""
    return "mem" if name in _MEMORY else "oversubscribe" if name == "exclusive" else name


def _keys(options: Sequence[Option]) -> List[str]:
    return [_key(option.name) for option in options]


def _without(options: Sequence[Option], replacing: Sequence[Option]) -> List[Option]:
    return [option for option in options if _key(option.name) not in _keys(replacing)]


def header_problems(header: SlurmHeader) -> List[str]:
    """What prevents the use of ``header``, each naming the jobs and the line."""
    problems = []
    for title, text, measured in (
        ("Measurement jobs", header.measurement, True),
        ("Build jobs", header.build or "", False),
    ):
        lines = _parse(text)
        found = list(lines.problems)
        for option in lines.options:
            if option.name in _FORBIDDEN:
                found.append("--" + option.name + " cannot be used: " + _FORBIDDEN[option.name])
            elif option.name == "nodes" and option.value not in ("1", "1-1"):
                found.append("--nodes must be 1: every Slurm job of the tuner works on one node")
            elif option.name == "exclusive" and option.value is not None and measured:
                found.append(
                    "--exclusive="
                    + option.value
                    + " lets some jobs share the node, which would disturb the measurements. The tuner sets --exclusive"
                )
            elif option.name in ("output", "error") and "$" in (option.value or ""):
                found.append("--" + option.name + ": Slurm does not replace variables like $HOME; ~ can be used")
        problems += [title + ", " + problem for problem in found]
    return problems


# ── the job file ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class JobFile:
    text: str
    # what was changed, and what will go wrong
    notes: List[str]
    warnings: List[str]
    # where the output goes: stdout and, if it is separate, stderr
    logs: List[str]


def required_options(exclusive: bool, tasks: int, parallel: int) -> List[Option]:
    """What the tuner relies on."""
    return [
        Option("array", "0-" + str(tasks - 1) + ("%" + str(parallel) if parallel < tasks else "")),
        Option("nodes", "1"),
        *([Option("exclusive", None)] if exclusive else []),
        # started again by Slurm, a job would repeat what it has done; the tuner submits what is missing itself
        Option("no-requeue", None),
    ]


def job_file(
    header: SlurmHeader,
    exclusive: bool,
    given: Sequence[Option],
    required: Sequence[Option],
    root: str,
    log: str,
    command: str,
    expand_home: bool = True,
) -> JobFile:
    """The job file of the measurement jobs (``exclusive``) or build jobs. ``given`` are the options of the command
    line, ``root`` is the project. Not ``expand_home``: the home directory (``~``) is that of another computer."""
    lines = _parse(header.measurement)
    options, commands = lines.options, lines.commands
    notes: List[str] = []
    warnings: List[str] = []
    if not exclusive:
        extra = _parse(header.build or "")
        for option in [option for option in options if _claims_the_node(option)]:
            options.remove(option)
            if not any(option.name == other.name for other in extra.options):
                notes.append(option.line()[len("#SBATCH ") :] + " is left out: build jobs share their nodes.")
        options = _without(options, extra.options) + extra.options
        commands = commands + extra.commands
    if "requeue" in [option.name for option in options]:
        notes.append("--requeue is left out: the tuner submits what is missing itself.")
    # an exclusive build job was asked for with the build header; for a run, it is among the required options
    options = [option for option in options if option.name not in (*_IMPLIED, "requeue")]
    options = _without(_without(options, given), required)

    known = [*options, *given]
    defaults = [Option("job-name", JOB_NAME), Option("output", log)]
    if exclusive:
        # --exclusive gives all CPUs of the node, but not its memory
        defaults.append(Option("mem", "0"))
    directory = next((option.value for option in options if option.name == "chdir" and option.value), "")
    # with the logs of the tuner: not in the project itself, where new files make its builds out of date, nor elsewhere
    # in .discopop, which is copied for the candidates
    directory = directory or os.path.join(root, ".discopop", "project", "builds", "slurm")
    options = [_with_absolute_path(option, directory, expand_home) for option in options]
    paths = {option.name: option.value for option in [*defaults, *options, *given] if option.value is not None}
    logs = [paths[name] for name in ("output", "error") if name in paths]
    for path in logs:
        if path in (log, "/dev/null"):
            continue
        if not re.search(r"%\d*j", path) and not (re.search(r"%\d*A", path) and re.search(r"%\d*a", path)):
            warnings.append(path + ": without %A and %a in the name, the Slurm jobs overwrite each other's output.")
        if "%" in os.path.dirname(path):
            warnings.append(path + ": Slurm does not create this folder. Without it, the Slurm jobs fail.")
        if path.startswith(root + os.sep) and not path.startswith(os.path.join(root, ".discopop") + os.sep):
            warnings.append(path + ": is in the project, whose builds are out of date with every new file.")
    text = "\n".join(
        [
            lines.shell or "#!/bin/bash",
            "# set by DiscoPoP",
            *(option.line() for option in [*required, *_without(defaults, known)]),
            *(["# header"] if options else []),
            *(option.line() for option in options),
            "",
            *_trimmed(commands),
            command,
            "",
        ]
    )
    return JobFile(text, notes, warnings, logs)


def _claims_the_node(option: Option) -> bool:
    """Whether it asks for as much as a measurement needs, which would keep others off the node of a build job."""
    if option.name == "mem":
        return re.fullmatch(r"0+[KMGT]?", option.value or "") is not None
    return option.name in ("exclusive", "cpus-per-task", "ntasks", "ntasks-per-node")


def _with_absolute_path(option: Option, directory: str, expand_home: bool) -> Option:
    """Slurm would refer a relative path to the directory the tuner was started in, and does not know ``~``."""
    if option.name not in ("output", "error") or not option.value:
        return option
    if option.value.startswith("~") and not expand_home:
        return option
    return Option(option.name, os.path.join(directory, os.path.expanduser(option.value)))


def _trimmed(commands: Sequence[str]) -> List[str]:
    text = "\n".join(commands).strip("\n")
    return [text, ""] if text.strip() else []


def log_folder(path: str) -> str:
    """The part of the folder of ``path`` that does not depend on the Slurm job; "" if there is none."""
    folder = os.path.dirname(path)
    return os.path.dirname(folder[: folder.index("%")]) if "%" in folder else folder


def summary(header: SlurmHeader) -> str:
    """What identifies the header, for one line."""
    values: Dict[str, Optional[str]] = {option.name: option.value for option in _parse(header.measurement).options}
    named = [str(values[name]) for name in ("account", "partition", "time") if values.get(name)]
    others = len(values) - len(named)
    if others:
        named.append(str(others) + (" more" if named else "") + (" option" if others == 1 else " options"))
    if not named:
        named.append("commands only" if not header.empty else "empty")
    return " · ".join(named)

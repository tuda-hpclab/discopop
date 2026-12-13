# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.


"""The runtime library linked into instrumented programs exports the callbacks only.

Every other symbol of ``libDiscoPoP_RT.a`` is local (``DP_PRIVATE_RUNTIME_SYMBOLS``, profiler/rtlib/CMakeLists.txt), in
particular the runtime's copies of inline functions and template instantiations of the standard library. Otherwise the
linker keeps one copy for the program and the runtime: the runtime could run the program's instrumented copy, and the
program the runtime's uninstrumented one. The behavior is tested by ``test/profiler/NONE/none_06``.
"""

import importlib.metadata
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def installed_runtime_library() -> Path:
    try:
        distribution = importlib.metadata.distribution("discopop-profiler")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("the profiler is not installed")
    library = Path(str(distribution.locate_file("discopop-profiler.libs/libDiscoPoP_RT.a")))
    if not library.is_file():
        pytest.skip(f"{library} does not exist")
    return library


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="DP_PRIVATE_RUNTIME_SYMBOLS is OFF on macOS")
@pytest.mark.skipif(shutil.which("nm") is None, reason="nm is not installed")
def test_the_runtime_library_exports_the_callbacks_only() -> None:
    output = subprocess.run(
        ["nm", "-g", "--defined-only", str(installed_runtime_library())], capture_output=True, text=True, check=True
    ).stdout
    # lines "<address> <type> <name>"; archive member headers and empty lines have fewer fields
    exported = [fields[2] for fields in (line.split() for line in output.splitlines()) if len(fields) == 3]

    assert "__dp_init" in exported
    assert [name for name in exported if not name.startswith("__dp_")] == []

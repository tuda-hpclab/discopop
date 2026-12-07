# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""Absolute deadlines for the steps of a configuration run.

A caller with a hard time budget (the autotuner's ``--time-budget``) cannot hand every step a fixed timeout: the steps
of one run (build, execution, validation build, validation) follow one another, and each may only use what the earlier
ones left. Steps therefore receive the absolute deadline (``time.time()``) and derive their timeout when they start.
"""

import time
from typing import Optional, Tuple

# a step that starts after its deadline still gets a (tiny) timeout, so that it is stopped at once
MINIMUM_TIMEOUT_S = 0.001


def limited_timeout(
    timeout: Optional[float], deadline: Optional[float], divisor: int = 1
) -> Tuple[Optional[float], bool]:
    """The timeout of a step that must end before ``deadline``, and whether the deadline is what limits it.

    ``timeout`` is the step's own limit (None: none). ``divisor`` splits what is left between repeated executions of
    the step. Without a deadline the result is ``(timeout, False)``. A step stopped by a limit that is reported as
    deadline-bound did not fail on its own: the caller must not treat it as a verdict about what it ran.
    """
    if deadline is None:
        return timeout, False
    remaining = max((deadline - time.time()) / max(1, divisor), MINIMUM_TIMEOUT_S)
    if timeout is None or remaining <= timeout:
        return remaining, True
    return timeout, False

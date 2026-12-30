# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from multiprocessing import Pool
from typing import Any, Callable, List, Sequence, Tuple

import tqdm  # type: ignore

# Off: the searches run in this process. Before turning it on, the class attributes of Experiment (substitutions, ...)
# have to become instance attributes: they are not pickled, so workers which are not forked (the default since
# Python 3.14) do not know the values of the symbols.
USE_WORKER_PROCESSES: bool = False


def run_tasks(
    function: Callable[[Any], Any],
    parameters: Sequence[Any],
    initializer: Callable[..., None],
    initargs: Tuple[Any, ...],
    show_progress: bool = True,
) -> List[Any]:
    """The results of function for all parameters, in any order. initializer sets the globals function reads."""
    if USE_WORKER_PROCESSES:
        with Pool(initializer=initializer, initargs=initargs) as pool:
            return list(
                tqdm.tqdm(pool.imap_unordered(function, parameters), total=len(parameters), disable=not show_progress)
            )
    initializer(*initargs)
    return [function(parameter) for parameter in tqdm.tqdm(parameters, disable=not show_progress)]

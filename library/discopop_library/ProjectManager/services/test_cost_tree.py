# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.
from typing import Any, Dict, List

import numpy
import pytest

from discopop_library.ProjectManager.plots.cost_chart import format_time, get_thread_counts
from discopop_library.ProjectManager.services.cost_tree import CostTree, read_cost_tree


def _option(option: int, speedup: float = 4.0, overhead: float = 10.0, collapsed: Any = ()) -> Dict[str, Any]:
    return {
        "id": option,
        "suggestion": option + 100,
        "label": "do_all",
        "type": "do_all",
        "speedup": speedup,
        "overhead": overhead,
        "collapsed_loops": list(collapsed),
    }


def _loop(name: str, iterations: int, *options: Dict[str, Any]) -> Dict[str, Any]:
    return {"kind": "loop", "name": name, "iterations": iterations, "options": list(options)}


def make_data() -> Dict[str, Any]:
    """main calls work twice: directly, and in the loop 2 (10 iterations). work contains the nest of the loops 4 (100
    iterations) and 5 (8 iterations of 1 us)."""
    return {
        "main": 1,
        "nodes": {
            "1": {"kind": "function", "name": "main"},
            "2": _loop("a.cpp:2", 10, _option(20)),
            "3": {"kind": "function", "name": "work"},
            "4": _loop("a.cpp:4", 100, _option(40), _option(41, collapsed=[5])),
            "5": _loop("a.cpp:5", 8, _option(50)),
        },
        "definitions": {
            "p1": [[50.0], [1.0, "p3"], [1.0, "n2", "m2", "p2"]],
            "s1": [[1.0, "s3"], [1.0, "o2"], [1.0, "n2", "s2"]],
            "p2": [[1.0, "p3"]],
            "s2": [[1.0, "s3"]],
            "p3": [[1.0, "n4", "m4", "p4"]],
            "s3": [[1.0, "o4"], [1.0, "n4", "s4"]],
            "p4": [[2.0], [1.0, "n5", "m5", "p5"]],
            "s4": [[1.0, "o5"]],
            "p5": [[1.0]],
            "s5": [],
        },
        "selection": [40],
        "threads": 4,
        "parallel_loop_models": {},
    }


def make_models(max_threads: int = 8) -> Dict[str, Any]:
    """The overhead: 0.5 us * workload * iterations + threads, with 2 us per unit of workload."""
    terms = [[0.5, [[0, 0], [1, 0], [1, 0]]], [1.0, [[1, 0], [0, 0], [0, 0]]]]
    return {"do_all": {"terms": terms, "time_per_workload": 2.0, "max_threads": max_threads}}


WORK = 100 * (2 + 8)
NO_MODELS: Dict[str, Any] = {"threads": 4, "parallel_loop_models": {}}


@pytest.mark.parametrize(
    "options, iterations, expected",
    [
        ((), {}, 50 + 11 * WORK),
        ((), {2: 20}, 50 + 21 * WORK),
        ((40,), {}, 50 + 11 * (WORK / 4 + 10)),
        # the overhead of an inner loop accrues in every iteration of the outer one
        ((50,), {}, 50 + 11 * 100 * (2 + 2 + 10)),
        # the outer loop runs the iterations of both, also the changed ones
        ((41,), {}, 50 + 11 * (800 * 3 / 4 + 10)),
        ((41,), {5: 4}, 50 + 11 * (400 * 3 / 4 + 10)),
        # not all threads get an iteration
        ((40,), {4: 3}, 50 + 11 * (3 * 10 / 3 + 10)),
        ((40,), {4: 1}, 50 + 11 * (10 + 10)),
        ((41,), {4: 1, 5: 2}, 50 + 11 * (2 * (2 + 1) / 2 + 10)),
    ],
)
def test_the_time_of_the_program(options: Any, iterations: Dict[int, int], expected: float) -> None:
    tree = CostTree(make_data())
    assert tree.get_total(tree.evaluate(options, iterations)) == pytest.approx(expected)


def test_many_iteration_counts_at_once() -> None:
    tree = CostTree(make_data())
    totals = tree.get_total(tree.evaluate((), {2: numpy.array([1, 10])}))
    assert list(totals) == [50 + 2 * WORK, 50 + 11 * WORK]


def test_the_children_and_the_own_code_make_up_a_row() -> None:
    tree = CostTree(make_data())
    versions = [tree.evaluate((), {}), tree.evaluate((40,), {})]
    root = tree.get_root(versions)
    loop, work = tree.get_children(root, versions)

    assert (loop.node, work.node) == (2, 3)
    assert loop.costs == pytest.approx((10 * WORK, 10 * (WORK / 4 + 10)))
    assert work.costs == pytest.approx((WORK, WORK / 4 + 10))
    # the same function costs ten times as much inside of the loop
    [inner_work] = tree.get_children(loop, versions)
    assert inner_work.node == 3 and inner_work.costs == pytest.approx(loop.costs)
    [nest] = tree.get_children(inner_work, versions)
    assert nest.costs == pytest.approx(loop.costs)
    [innermost] = tree.get_children(nest, versions)
    assert innermost.costs == pytest.approx((10 * 100 * 8, 10 * 100 * 8 / 4))


def test_parts_without_costs_are_left_out() -> None:
    data = make_data()
    data["definitions"]["p5"] = []
    tree = CostTree(data)
    versions = [tree.evaluate((), {})]
    [nest] = tree.get_children(tree.get_children(tree.get_root(versions), versions)[1], versions)
    assert tree.get_children(nest, versions) == []


def test_find() -> None:
    tree = CostTree(make_data())
    assert tree.find("CPP:5") == [[1, 3, 4, 5]]
    assert tree.find("a.cpp") == [[1, 2], [1, 3, 4], [1, 3, 4, 5]]
    assert tree.find("nothing") == []


def test_the_most_important_loop() -> None:
    tree = CostTree(make_data())
    assert tree.get_most_important_loop((40,)) == 4
    assert tree.get_most_important_loop((20, 50)) == 2
    assert tree.get_most_important_loop(()) == 4  # all executions of the nest


def test_nested_parallel_loops_are_found_across_calls() -> None:
    tree = CostTree(make_data())
    assert tree.get_nested((40,)) == []
    assert tree.get_nested((20, 50)) == [(2, 5)]


def test_a_deep_call_graph_with_shared_functions() -> None:
    """Every function calls the next one from two loops: 2^n paths, which neither the evaluation nor the search may
    follow. Longer than the recursion limit."""
    depth = 1200
    nodes: Dict[str, Any] = {}
    definitions: Dict[str, List[Any]] = {}
    for i in range(depth):
        function, first, second, callee = 3 * i, 3 * i + 1, 3 * i + 2, 3 * i + 3
        nodes[str(function)] = {"kind": "function", "name": f"f{i}"}
        definitions[f"p{function}"] = [[1.0]]
        if i < depth - 1:
            definitions[f"p{function}"] = [[0.5, f"n{loop}", f"m{loop}", f"p{loop}"] for loop in (first, second)]
            for loop in (first, second):
                nodes[str(loop)] = _loop(f"a.cpp:{loop}", 1)
                definitions[f"p{loop}"] = [[1.0, f"p{callee}"]]
    tree = CostTree({"main": 0, "nodes": nodes, "definitions": definitions, "selection": []} | NO_MODELS)
    versions = [tree.evaluate((), {})]
    assert tree.get_total(versions[0]) == pytest.approx(1.0)
    assert len(tree.find(f"f{depth - 1}")[0]) == 2 * depth - 1
    assert len(tree.get_children(tree.get_root(versions), versions)) == 2


@pytest.mark.parametrize("content", [None, "{", "{}", '{"main": 1, "nodes": {"1": {}}, "definitions": {}}'])
def test_missing_or_damaged_files(tmp_path: Any, content: Any) -> None:
    if content is not None:
        (tmp_path / "optimizer").mkdir()
        (tmp_path / "optimizer" / "cost_tree.json").write_text(content)
    assert read_cost_tree(str(tmp_path)) is None


def test_format_time() -> None:
    assert [format_time(t) for t in (0.5, 1500, 2.5e6)] == ["0.5 µs", "1.5 ms", "2.5 s"]


def test_the_thread_counts_of_the_plot() -> None:
    assert get_thread_counts(8, 4) == list(range(1, 9))
    counts = get_thread_counts(256, 100)
    assert len(counts) <= 33 and {1, 100, 256} <= set(counts) and counts == sorted(counts)


def test_an_overhead_which_depends_on_the_loop() -> None:
    """The loop 4 takes 10 us per iteration."""
    tree = CostTree({**make_data(), "parallel_loop_models": make_models()})

    for count in (100, 300):
        work = 10 * count
        assert tree.get_total(tree.evaluate((40,), {4: count})) == 50 + 11 * (work / 4 + 0.5 * work / 2 + 4)
    # the parallel inner loop changes the time of an iteration: 2 + 8 / 4 + 10 us, 10 of which are sequential
    assert tree.evaluate((40, 50), {})["o4"] == 0.5 * 4 / 2 * 100 + 4


def test_many_thread_counts_at_once() -> None:
    tree = CostTree({**make_data(), "parallel_loop_models": make_models()})
    assert tree.max_threads == 8

    threads = numpy.array([1, 2, 4, 8])
    totals = tree.get_total(tree.evaluate((40,), {4: 4}, threads))
    # 4 iterations keep 4 threads busy, but the others cost time too
    assert list(totals) == [50 + 11 * (40 / used + 10 + n) for n, used in ((1, 1), (2, 2), (4, 4), (8, 4))]
    assert totals[2] == tree.get_total(tree.evaluate((40,), {4: 4}))


def test_models_which_do_not_describe_all_threads_or_loops() -> None:
    tree = CostTree(make_data())
    assert tree.max_threads is None
    before = tree.get_total(tree.evaluate((40,), {}))
    tree.set_models(make_models(max_threads=2))
    assert tree.max_threads is None and tree.get_total(tree.evaluate((40,), {})) == before
    tree.set_models(make_models())
    assert tree.max_threads == 8 and tree.get_total(tree.evaluate((40,), {})) != before

    data = make_data()
    data["nodes"]["5"]["options"][0]["type"] = "reduction"
    assert CostTree({**data, "parallel_loop_models": make_models()}).max_threads is None

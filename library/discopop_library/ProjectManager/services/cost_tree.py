# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

"""The cost functions of a program as a tree of its functions and loops, evaluated for changed iteration counts and
parallel loops.

The optimizer writes them to ``<dot_dp>/optimizer/cost_tree.json``; the format is described in
``discopop_optimizer/optimization/cost_tree.py``. A function called from several places is stored once, the tree is
created on demand. No GUI toolkit is imported.
"""

import json
import os
from dataclasses import dataclass
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy

from discopop_library.ProjectManager.plots import demangle
from discopop_library.discopop_optimizer.Microbench.parallel_loop_model import ParallelLoopModel

np: Any = numpy  # its type stubs are incomplete

Values = Dict[str, Any]  # of the symbols: floats, or arrays if an iteration count is an array


@dataclass(frozen=True)
class LoopOption:
    """A parallel version of a loop."""

    id: int
    suggestion: str
    label: str  # e.g. "do_all collapse(2)"
    type: str  # do_all or reduction
    speedup: float  # with the threads of the prediction
    overhead: float  # us
    collapsed_loops: Tuple[int, ...]


@dataclass(frozen=True)
class CostNode:
    """A function or a loop."""

    id: int
    name: str
    is_loop: bool
    iterations: int = 0  # of the profiled run, per execution of the loop
    options: Tuple[LoopOption, ...] = ()


@dataclass(frozen=True)
class CostRow:
    """A node at one position of the tree, for one or more sets of values."""

    node: int
    costs: Tuple[float, ...]  # its share of the time of the program in us, per set of values
    # what a parallelizable and a sequential us of the node cost at this position, per set of values
    weights: Tuple[Tuple[float, float], ...]


class CostTree:
    def __init__(self, data: Dict[str, Any]) -> None:
        self.main = int(data["main"])
        self.threads = int(data["threads"])
        # by the type of the options; without a model, their speedup and overhead are only known for these threads
        self.models: Dict[str, ParallelLoopModel] = {}
        self.set_models(data["parallel_loop_models"])
        self.selection = frozenset(int(option) for option in data["selection"])
        self.nodes: Dict[int, CostNode] = {}
        self.loop_by_option: Dict[int, int] = {}
        self._options: Dict[int, LoopOption] = {}
        for key, entry in data["nodes"].items():
            options = tuple(
                LoopOption(
                    int(o["id"]),
                    str(o["suggestion"]),
                    str(o["label"]),
                    str(o["type"]),
                    float(o["speedup"]),
                    float(o["overhead"]),
                    tuple(int(loop) for loop in o["collapsed_loops"]),
                )
                for o in entry.get("options", [])
            )
            node = CostNode(
                int(key), str(entry["name"]), entry["kind"] == "loop", int(entry.get("iterations", 0)), options
            )
            self.nodes[node.id] = node
            for option in options:
                self.loop_by_option[option.id] = node.id
                self._options[option.id] = option
        self._definitions: Dict[str, List[Tuple[float, Tuple[str, ...]]]] = {
            name: [(float(term[0]), tuple(term[1:])) for term in terms] for name, terms in data["definitions"].items()
        }
        self._order = self._sort_definitions()
        self._children: Dict[int, List[int]] = {node: [] for node in self.nodes}
        for name, terms in self._definitions.items():
            for _, factors in terms:
                child = _get_child(factors)
                if child is not None and child not in self._children[int(name[1:])]:
                    self._children[int(name[1:])].append(child)

    def set_models(self, models: Dict[str, Any]) -> None:
        """``models``: as in the file; those which were not measured with enough threads are ignored."""
        loaded = {kind: ParallelLoopModel.from_json(model) for kind, model in models.items()}
        self.models = {kind: model for kind, model in loaded.items() if self.threads <= model.max_threads}

    @property
    def max_threads(self) -> Optional[int]:
        """The costs can be evaluated for up to this number of threads, None: only for the ones of the prediction."""
        types = {option.type for option in self._options.values()}
        if not types or not types <= set(self.models):
            return None
        return min(self.models[kind].max_threads for kind in types)

    def _sort_definitions(self) -> List[str]:
        """Every definition after those it refers to. The overhead of a loop can depend on the costs inside of it."""
        order: Dict[str, None] = {}
        references = {name: [f for _, factors in terms for f in factors] for name, terms in self._definitions.items()}
        references.update({f"o{node.id}": [f"p{node.id}"] for node in self.nodes.values() if node.is_loop})
        stack = [(name, False) for name in references]
        while stack:
            name, is_prepared = stack.pop()
            if is_prepared:
                order[name] = None
            elif name not in order:
                stack.append((name, True))
                stack += [(f, False) for f in references[name] if f in references and f not in order]
        return list(order)

    def evaluate(self, options: Collection[int], iterations: Mapping[int, Any], threads: Any = None) -> Values:
        """``options``: the parallel loops; ``iterations``: the changed iteration counts; ``threads``: by default those
        of the prediction. With an array as a count or as the threads, :meth:`get_total` returns the costs for each of
        its values."""
        threads = self.threads if threads is None else threads
        values: Values = {}
        for node in self.nodes.values():
            if node.is_loop:
                values[f"n{node.id}"] = iterations.get(node.id, node.iterations)
                values[f"m{node.id}"], values[f"o{node.id}"] = 1.0, 0.0
        models: Dict[str, ParallelLoopModel] = {}
        for option_id in options:
            option, loop = self._options[option_id], self.loop_by_option[option_id]
            if option.type in self.models:
                models[f"o{loop}"] = self.models[option.type]
            else:
                values[f"o{loop}"] = option.overhead
            for collapsed in option.collapsed_loops:
                values[f"n{loop}"] = values[f"n{loop}"] * values[f"n{collapsed}"]
                values[f"n{collapsed}"] = 1
            speedup = threads if option.type in self.models else option.speedup
            values[f"m{loop}"] = 1 / np.maximum(1, np.minimum(speedup, values[f"n{loop}"]))
        for name in self._order:
            if name in self._definitions:
                values[name] = sum((_multiply(term, values) for term in self._definitions[name]), 0.0)
            elif name in models:
                time, count = values.get("p" + name[1:], 0.0), values["n" + name[1:]]
                values[name] = models[name].get_overhead(threads, time, count)
        return values

    def has_children(self, node: int) -> bool:
        return bool(self._children[node])

    def get_option(self, option: int) -> LoopOption:
        return self._options[option]

    def get_total(self, values: Values) -> Any:
        """The time of the program in us."""
        return values.get(f"p{self.main}", 0.0) + values.get(f"s{self.main}", 0.0)

    def get_root(self, versions: Sequence[Values]) -> CostRow:
        return CostRow(self.main, tuple(self.get_total(v) for v in versions), tuple((1.0, 1.0) for _ in versions))

    def get_children(self, row: CostRow, versions: Sequence[Values]) -> List[CostRow]:
        """The loops and called functions directly inside of the row, the most expensive first. The rest of its costs
        is its own."""
        children = self._children[row.node]
        costs = {child: [0.0] * len(versions) for child in children}
        weights = {child: [[0.0, 0.0] for _ in versions] for child in children}
        for index, values in enumerate(versions):
            for kind, weight in zip("ps", row.weights[index]):
                for term in self._definitions.get(f"{kind}{row.node}", []):
                    child = _get_child(term[1])
                    if child is None:
                        continue
                    costs[child][index] += weight * _multiply(term, values)
                    for position, child_kind in enumerate("ps"):
                        name = f"{child_kind}{child}"
                        if name in term[1]:
                            rest = tuple(factor for factor in term[1] if factor != name)
                            weights[child][index][position] += weight * _multiply((term[0], rest), values)
        rows = [
            CostRow(child, tuple(costs[child]), tuple((p, s) for p, s in weights[child]))
            for child in children
            if any(costs[child])
        ]
        return sorted(rows, key=lambda r: (-max(r.costs), r.node))

    def find(self, text: str) -> List[List[int]]:
        """The nodes whose names contain ``text``, each with one of the shortest paths from the main function
        to it."""
        return [path for node, path in self._get_paths().items() if text.lower() in self.nodes[node].name.lower()]

    def get_most_important_loop(self, options: Collection[int]) -> Optional[int]:
        """The most expensive one of the loops with these options, of those with any, or of all loops."""
        loops = [node for node in self._get_paths() if self.nodes[node].is_loop]
        active = {self.loop_by_option[option] for option in options}
        total = self.get_total(self.evaluate((), {}))
        for candidates in ([n for n in loops if n in active], [n for n in loops if self.nodes[n].options], loops):
            if candidates:
                return max(candidates, key=lambda n: float(total - self.get_total(self.evaluate((), {n: 0}))))
        return None

    def _get_paths(self) -> Dict[int, List[int]]:
        predecessor: Dict[int, Optional[int]] = {self.main: None}
        queue = [self.main]
        for node in queue:
            for child in self._children[node]:
                if child not in predecessor:
                    predecessor[child] = node
                    queue.append(child)
        paths: Dict[int, List[int]] = {}
        for node in queue:
            parent = predecessor[node]
            paths[node] = ([] if parent is None else paths[parent]) + [node]
        return paths

    def get_nested(self, options: Collection[int]) -> List[Tuple[int, int]]:
        """The pairs of parallel loops, one of which is executed inside of the other (outer, inner)."""
        parallel = {self.loop_by_option[option] for option in options}
        pairs = []
        for loop in sorted(parallel):
            inside: Set[int] = set()
            queue = list(self._children[loop])
            while queue:
                node = queue.pop()
                if node not in inside:
                    inside.add(node)
                    queue += self._children[node]
            pairs += [(loop, inner) for inner in sorted(inside & parallel)]
        return pairs


def _get_child(factors: Sequence[str]) -> Optional[int]:
    """The loop or function a term belongs to, None for the own costs of a node."""
    return next((int(factor[1:]) for factor in factors if factor[0] in "pso"), None)


def _multiply(term: Tuple[float, Tuple[str, ...]], values: Values) -> Any:
    result: Any = term[0]
    for factor in term[1]:
        result = result * values[factor]
    return result


def cost_tree_path(dot_dp: str) -> str:
    return os.path.join(dot_dp, "optimizer", "cost_tree.json")


def read_cost_tree(dot_dp: str) -> Optional[CostTree]:
    """None if there is none (predicted by an older version), or it is damaged."""
    try:
        with open(cost_tree_path(dot_dp), "r") as f:
            data = json.load(f)
        functions = [node for node in data["nodes"].values() if node["kind"] == "function"]
        demangle.prefetch(node["name"] for node in functions)
        for node in functions:
            node["name"] = demangle.demangle(node["name"])
        return CostTree(data)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None

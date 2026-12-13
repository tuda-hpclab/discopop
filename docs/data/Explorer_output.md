---
layout: default
title: Explorer output
parent: Data
nav_order: 3
---

# Explorer output

The [explorer](../tools/Explorer.md) reads `.discopop/profiler` and writes its results to `.discopop/explorer/`. It removes the directory at the start of a run. Relative paths of the options below refer to the `.discopop` directory the explorer runs in.

```text
.discopop/
├── explorer/
│   ├── patterns.json
│   ├── pattern_decisions.json
│   ├── detection_result_dump.json
│   ├── suggestion_extents.json
│   └── side_effects.json.gz
├── patch_generator/<pattern id>/<n>.patch
├── patch_applicator/applied_suggestions.json
├── line_mapping.json
└── next_free_pattern_id.txt
```

## patterns.json

`explorer/patterns.json` (option `--json`) contains the detected patterns. It has the keys `version`, `patterns` and `enabled_patterns`; `patterns` maps a pattern type to a list of patterns. Only the detectors that ran appear: `do_all`, `reduction` and `task` by default (`--enable-patterns reduction,doall,task`), plus the always present, usually empty lists `optimizer_output` and `merged_pattern`. `enabled_patterns` lists the pattern types the detection was asked for, in the order `reduction`, `doall`, `task`, ... (e.g. `["reduction", "doall", "task"]`); the [MCP server](../tools/MCP_server.md) uses it to find out whether a result has to be detected again.

```json
{
  "version": "CURRENTLY INVALID!",
  "patterns": {
    "optimizer_output": [],
    "merged_pattern": [],
    "do_all": [ { "pattern_id": 0, "node_id": "1:7", "start_line": "1:20", "...": "..." } ],
    "reduction": [ { "pattern_id": 1, "node_id": "1:12", "start_line": "1:24", "...": "..." } ],
    "task": []
  },
  "enabled_patterns": ["reduction", "doall", "task"]
}
```

The `version` field is not maintained at the moment and always contains the text `CURRENTLY INVALID!`. The fields of the patterns are described on the pages [Parallel patterns](Parallel_patterns/Patterns.md), [Do-All](Parallel_patterns/doall.md) and [Reduction](Parallel_patterns/reduction.md). The `task` list holds, per [task group](Parallel_patterns/tasks.md), one entry of `type` `TASK` per task and one of `type` `PARALLELREGION`; the fields `task_dependences` and `after_dependences` (region) and `shared`, `private`, `first_private` (task) describe the data flow of the group and are documented there.

## pattern_decisions.json

`explorer/pattern_decisions.json` (option `--pattern-decisions`; without a value nothing is recorded) lists which regions the detectors examined and what they decided. For the example:

```json
{
 "format_version": 1,
 "detectors": { "doall_reduction": ["doall", "reduction"] },
 "decisions": [
  {
   "detector": "doall_reduction",
   "pattern_types": ["doall", "reduction"],
   "region": { "node_id": "1:7", "file_id": 1, "start_line": 20, "end_line": 22, "kind": "loop" },
   "outcome": "accepted",
   "patterns": [ { "type": "doall", "pattern_id": 0 } ],
   "reasons": []
  }
 ]
}
```

For a rejected region, `outcome` says so and `reasons` explains why. A do-all loop is rejected at the first dependency between its iterations that is found; with `--all-blocking-dependencies`, `reasons` lists all of them.
<!-- UNVERIFIED: exact outcome values and reason texts of rejected regions (not produced by the example) -->

## unsure_suggestions.json

`explorer/unsure_suggestions.json` (option `--unsure-suggestions`) lists the loops that were rejected only because of a few dependencies between their iterations. Each entry has the fields of a do-all or reduction pattern of `patterns.json`, the `type` it would have, and its `blockers`: the dependencies, grouped by type, source line, sink line and origin, with the variables and memory regions involved (`accesses`). For a source or sink line outside the loop, `source_calls` / `sink_calls` give the shortest chain of calls from the loop to the function holding it, in the static call graph of the PET (calls to functions of other translation units linked to their definitions by name): a list of `{line, function, definition}`, i.e. the line of the call, the called function (demangled if a `c++filt` is found) and the line its definition starts at (the first line of its body), from the call inside the loop to the function holding the line; `null` if no chain of at most 8 calls is known. A line inside the loop has neither field. `region` is the code the loop covers (`file_id`, `start_line`, `end_line`, `kind`), as in `pattern_decisions.json`: unlike `end_line`, which is that of the loop's entry CU, it ends at the last line of the loop. These loops are **not** parallelization suggestions, and their pattern ids are allocated after those of all suggestions. They are checked by the [blocker resolution](../tools/Blocker_resolution.md).

## detection_result_dump.json

`explorer/detection_result_dump.json` (option `--dump-detection-result`) is a jsonpickle dump of the whole detection result, including the program execution graph. It is large and meant for tools that reload the result, not for reading.

Most of the dump can be the callpath tree of the program execution graph (`callpath_tree`, every callpath state the profiler recorded in `stateID_to_callpath_mapping.txt`; for a large unpruned profile 17.9 of 18.3 GB, ~160 GB of memory when decoded). Only the task detection uses it, while the explorer runs. The [autotuner](../tools/Autotuner.md) and the extraction of the suggestion extents of an older dump (see below) therefore load the dump without it (`discopop_library.result_classes.loading.load_detection_result`): the file is streamed and only the rest is decoded, and the loaded graph fails on any use of the tree. If the tree cannot be cut out safely, the whole file is decoded as before, with a warning.

## suggestion_extents.json

`explorer/suggestion_extents.json` is written next to the detection result dump, whenever the dump is written. It holds the source range of every suggestion (`extents`: pattern id -> `[file id, first line, last line, function, exclusive callees, iterations]`; a suggestion on a loop reaches to the end of the loop). `function` is the key (`file:line` of the first line) of the function containing the suggestion; `exclusive callees` are the functions that are reached from the suggestion's region through calls and only through them (not from `main`, or from the program's other entry points, once the calls inside the region are removed), so a suggestion in such a function is part of the region; `iterations` is the average iteration count of the loop of a do-all or reduction suggestion (null otherwise). The counts come from the dependence profiling input, which is usually the smallest configuration: a loop whose trip count grows with the input is under-counted when profiled on a small input, which lowers its ceiling and the size and modification time of the dump it was made from (`dump`), so that a reader can tell whether it is current. The Amdahl ceilings of the [project manager](../tools/Project_manager.md) and the [GUI](../tools/GUI.md) are computed from it and `hotspot_detection/Hotspots.json` without decoding the dump. A file of format 1 (three numbers per suggestion, an older explorer) is still read; the ceilings then neither see nesting through calls nor cap loops by their iteration count. For a dump of an older explorer, `python -m discopop_library.Amdahl.regions --extract-extents <.discopop directory>` writes it.

```json
{"format": 2, "dump": {"size": 1240552796, "mtime_ns": 1795186958053583856}, "extents": {"0": [148, 49, 50, "148:40", ["148:300"], 11]}}
```

## side_effects.json.gz

`explorer/side_effects.json.gz` is a gzip-compressed JSON export of the functions, their parameters and local variables, the dependencies with their callpath contexts, and the calls that were executed. The [MCP server](../tools/MCP_server.md) reads it to answer `get_side_effects`. The file starts with `"format_version": 1`; the explorer writes it with every run and removes a stale file if the export fails.

## Patches

For every pattern the explorer runs the [patch generator](../tools/Patch_generator.md), which writes `patch_generator/<pattern id>/<n>.patch` (a unified diff against the source files named in `FileMapping.txt`):

```diff
@@ -21,6 +21,7 @@
     Arr[i] = i % 13;
   }

+  #pragma omp parallel for firstprivate(N) reduction(+:sum)
   for (int i = 0; i < N; i++) {
     sum += Arr[i];
   }
```

The [patch applicator](../tools/Patch_applicator.md) records the patches it applied in `patch_applicator/applied_suggestions.json`; before the first application the list is empty:

```json
{"applied": []}
```

## next_free_pattern_id.txt

The explorer takes pattern ids from `next_free_pattern_id.txt` (a plain number, protected by `next_free_pattern_id.txt.lock`) in its working directory, which is the `.discopop` directory. After the example run it contains `2`. `line_mapping.json` is described on the [File mapping](Filemapping.md) page.

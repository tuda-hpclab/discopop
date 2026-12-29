---
layout: default
title: Blocker resolution
parent: Tools
nav_order: 9
---

# Blocker resolution
## Executable
`discopop_blocker_resolution`

## Purpose
Some loops are almost parallelizable: a few dependencies between their iterations, the *blockers*, keep DiscoPoP from suggesting them. Whether these dependencies matter depends on what the program is meant to do, which no analysis of the profile can decide. Examples are a random number generator whose sequence only has to be statistically equivalent, or requests appended to a list whose order does not matter.

The blocker resolution turns such loops into new candidates for parallelization. It hands each one to an LLM agent working in a throwaway copy of the project, which decides, from the code, whether each blocker can be resolved, for example by a clause the suggested directive lacks, and so whether the loop may run in parallel. If so, it changes the code in its copy, including the loop's OpenMP directive, and names the assumption this rests on; DiscoPoP computes the patch from these changes. It is conservative by design: rejection is the default, and an approval has to justify every blocker with code.

**An approved suggestion is not a DiscoPoP suggestion.** It rests on the agent's judgment, not on measured data. It is stored apart from DiscoPoP's suggestions, together with its assumption, and is put into use when the run ends unless you withdraw it (see below). The design is described in `design/blocker_resolution.md`.

## Required input
- `explorer/unsure_suggestions.json`, written by `discopop_explorer --unsure-suggestions` (see [Explorer](Explorer.md)).
- `FileMapping.txt`.
- Optionally, `Detected hotspots` (`hotspot_detection/Hotspots.json`), which let cold suggestions be skipped.
- A command line coding agent on `PATH`: [opencode](https://opencode.ai) or [claude](https://claude.com/claude-code). The connection is configured as for [patch repair](Patch_repair.md#choosing-a-model), and the configuration file is shared with it; the GUI edits it under *Settings > LLM connections…* and *Settings > LLM backends…*.

## How it works

### Modes

How far the results of an approval may differ from the sequential program, and what it may assume, is decided by the modes selected with `--modes`. Without it, a run uses the project's default modes (GUI: *Settings > Blocker resolution modes*, stored in `.discopop/project/blocker_resolution_modes.json`), otherwise DiscoPoP's: `accurate,rounding,relaxed` (`optimistic` is opt-in). Every loop is checked in the widest selected mode; each mode allows what the stricter ones allow:

| Mode | Allowed result differences |
|------|----------------------------|
| `accurate` | none: identical results |
| `rounding` (default) | `rounding`: floating-point operations in another order |
| `relaxed` | also `random` (other random numbers of the same distributions, e.g. one generator per iteration instead of one shared one), `order` (another order of elements or output that the results do not depend on) and `ties` (another choice among candidates the program's comparison treats as equal); and changes outside the blockers (below) |
| `optimistic` | as `relaxed`, and an approval may rest on assumptions the code does not prove (below) |

**Changes outside the blockers.** In every mode the agent changes only what the parallel loop needs, and a change outside the loop body belongs to the justification of the blocker it resolves. The blockers come from one profiled run, though, and a loop can need more than they show: a function it calls may share state, or generators may be seeded on one thread only (both found on relearn, whose original resolves them with OpenMP code outside the loop). In `relaxed` mode the agent may also change code that no listed blocker covers, in the functions the loop calls or before or after the loop, if it lists every such change in its answer (`"changes"`: reason and `path:line` evidence) and shows that the rest of the program keeps its results; the reviewer checks the effect on every caller. In the other modes such changes are sent back. An approval with such changes is a `relaxed` approval, even if its results are identical; `results.json` records them (`changes`, `changes_outside_blockers`), and so does the marker of a published one. The size of such a change is no reason to reject; the prompt says so.

**Unproven assumptions (`optimistic`).** In the other modes an approval must show every point from the code, and an assumption the code does not prove means a rejection. In `optimistic` mode the agent may instead approve under an assumption about the program, its inputs or its environment, if the parallel loop is correct whenever it holds and nothing in the code contradicts it; it lists every such assumption in its answer (`"unproven_assumptions"`: assumption and `path:line` evidence), and the reviewer checks that the code contradicts none of them and that the approval relies on no other. The prompts name no example of such an assumption: the agent finds them itself. In the other modes a non-empty list is sent back. An approval with such assumptions is an `optimistic` approval, whatever its declared differences; `results.json`, `approved.json` and the marker record them (`unproven_assumptions`), and the GUI shows them in the details and the tool tip. The mode trades certainty for more candidates: wrong approvals are expected, and are left to the validation of the results (the autotuner's `validate.sh`, the user). Without a `validate.sh`, an optimistic approval is only checked for its exit code.

The prompts state the rule of the mode (placeholders `{allowed_differences}`, `{result_differences_format}`, `{change_scope}` and `{proof_rule}`; a project's own template without them keeps its own rule, and the run warns). Every approval declares its differences; the strictest mode they fit in is the approval's *mode*, which `results.json`, `approved.json`, the marker of a published approval, the GUI and the autotuner show and filter by. `relaxed` is for programs whose results are judged statistically or as sets, such as stochastic simulations: whether a different random sequence is acceptable cannot be read from the code, so the user decides it by choosing the mode. A run in `relaxed` mode needs a `validate.sh` that does not compare the results exactly; without one, the autotuner's "valid" only means that the program exited with code 0. `--reject-rounding` is the same as `--mode accurate`.

**Hot loops climb the modes.** A loop of hotspot type `YES` is worth more agent calls, and an approval with identical results is worth more than one that changes them. So a `YES` loop is checked in each selected mode, from the strictest one, until one approves (a failure without a usable answer ends the climb): with the default, first `accurate`, then `rounding`, then `relaxed`. A mode that is not selected is left out of the climb (e.g. `--modes accurate,relaxed,optimistic` skips `rounding`). The other loops are checked in the widest selected mode only. `--no-escalate-yes` turns this off; without hotspot results every loop counts as `YES`, so nothing climbs then. `results.json` records every mode tried (`levels`: mode, state, reason, calls), and the transcripts of each mode are kept in `transcripts/<id>/<mode>/`.
**The hotspot filter.** Every check costs agent calls, which a loop that hardly contributes to the runtime is not worth. As in [patch repair](Patch_repair.md#controlling-the-cost), a suggestion is classified `YES`, `MAYBE` or `NO` by the hotspot loops starting within the lines of its pattern (`start_line` to `end_line` as the explorer wrote them; `YES` is matched first, then `NO`, then `MAYBE`), with the rule patch repair applies to DiscoPoP's suggestions. Only the types of `--hotspot-types` (default `yes,maybe`) are checked; the others are skipped, printed (`Skipped N cold suggestion(s), ...`) and listed in `results.json` (`skipped_by_hotspot`, with their type). Without hotspot results every suggestion counts as `YES` and nothing is skipped; with hotspot results, a suggestion no hotspot loop matches is checked (`unknown`), as there is nothing to filter it by. Ids given with `-s` are checked whatever their type. `--max-suggestions` counts the checked suggestions only.

**Instances of one loop are checked once.** The explorer reports a loop once per instance (template instances, a function inlined into several callers); the instances differ only in data no prompt shows. Suggestions the agent would be shown alike (same loop, pattern, directive and data sharing clauses, and the same blockers in the same order: type, lines, origin, variables) are checked once: the first of them is checked, the others get its outcome and patch without agent calls. `results.json` names the checked one in `checked_with`, the transcripts are only in its directory, and the GUI shows them for every suggestion of the group. Suggestions that differ in any of these, e.g. an instance with another blocker, are checked apart.

1. **The workspace.** Each attempt gets a fresh copy of the project: the files git knows of, or, outside a git repository, every file outside `.discopop` and `.git`. Files matching the project's fingerprint ignore patterns (`.discopop/project/fingerprint_ignore.json`, e.g. a build directory inside the project) are not copied. Every source file with a file id inside the project root is copied, also one git ignores or an ignore pattern names. The agent reads and changes files only there. Its tools are restricted on its command line: reading and editing files in the copy, no commands, no web access. For `claude` these are `--tools`, `--restricted`, `--strict-mcp-config` and `--permission-mode acceptEdits`; for `opencode`, permissions given in `OPENCODE_CONFIG_CONTENT`, without `--auto` (not yet verified against a real run). After every agent call, the project's own files are compared with their state before the run; if one changed, the run is aborted.
2. **The facts.** The agent gets a description of the suggestion as the MCP server gives it: the location, and the directive DiscoPoP would suggest without the blockers, whose data sharing ignores them. It also gets each blocker in words: which statement depends on which other statement in an earlier iteration, the data involved (as named in the compiled program, so possibly mangled or compiler generated), and whether it was observed during profiling or reported by the static analysis. For a statement outside the loop, it also gets the chain of calls through which the loop reaches it (each call with its line and the called function with the line its definition starts at), or that DiscoPoP knows none: the shortest one in DiscoPoP's static call graph, of at most 8 calls (written by the explorer, `source_calls` / `sink_calls` in `unsure_suggestions.json`; results of an older explorer have none). It names the functions whose side effects are worth querying, but not every function the loop calls: the calls without a blocker raised no dependency between iterations. The loop and the code around every blocker come with line numbers. The prompt states problems only and never proposes a fix. The excerpts are incomplete, so the agent must open, for every blocker, the declarations of the data involved, the functions called on its lines and the code after the loop that uses the data. The check records which files it opened (from the tool calls its backend reports): only reading (`Read`, `View`) and editing (`Edit`, `MultiEdit`, which need the file read before) count; `Write`, searches, DiscoPoP's MCP tools and calls the backend reports as failed do not. An approval without the files holding the blockers' lines is sent back, and every result records `read_blocker_files` (`null` if the backend reports no tool calls). This shows that the files were opened, not that the declarations were read. A suggestion with a blocker whose line is in no file of the copy (outside the project root or without a file id) is rejected without asking the agent, as its reading could not be checked.
   **DiscoPoP's data.** If `discopop_mcp_server` is found (as a command, else as the module `mcp_server.server` of the running Python) and supports `--tools readonly --project`, the agents also get two of its tools: `get_side_effects` (what a function reads and writes, including through its callees) and `explain_parallelization` (why DiscoPoP did or did not parallelize lines, with the dependencies). The server runs with `--tools readonly --project <project root>`, so it changes nothing (it writes no log either), works only on this project and never forwards to a daemon; it reads `<project root>/.discopop`, so if the data of the check is elsewhere (`--dot-dp-path` not the `.discopop` of `--project-root`), the agents work without it. The tools take a `file_path` relative to the project root; for `claude` only these two tools are allowed (`--allowedTools`), with `--strict-mcp-config` as before. The answers describe the profiled runs: evidence, not proof. `--no-discopop-tools` switches this off; `results.json` records it (`discopop_tools`: `on`, `off`, `unavailable`, or `failed` once the backend reported that the server did not start; only `claude` reports this).
3. **The verdict.** The agent answers `approved`, `rejected` or `unsure`. A rejection, and `unsure`, are final. Correct means the same results as the sequential program in exact arithmetic, for every input, except for the differences the mode allows (see [Modes](#modes)); lost updates and data races are never allowed. An approval must give a justification with `path:line` evidence for every blocker, state its assumption, and declare `result_differences`: `none` (identical results) or the kinds of differences that apply. An approval that declares a kind the mode does not allow is rejected. The changes in the copy must touch only source files with a file id, and the line holding the loop's `for` must then be directly preceded by a `parallel for` directive, with the loop's header unchanged (all its lines, if it spans several: the explorer's start line of such a loop can be a later line of the header). The agent changes only what the parallel loop needs; a change outside the loop body belongs to the justification of the blocker it resolves, and a changed file that holds neither the loop nor a blocker's line must be cited in some justification's evidence. The reviewer disagrees with changes that are not needed or not explained. Rejections need no evidence: they are always taken as they are. The agent and the reviewer judge correctness only: whether parallelizing pays off is measured later (e.g. by the autotuner) with production inputs, which are much larger than the profiled run, so a small loop body or a larger correct rewrite is no reason to reject. Otherwise the problem is sent back for another turn in the same copy. DiscoPoP computes the patch from the changes: a changed file is matched to the project file of the same relative path (with symbolic links resolved), and its new content is diffed against that file, so the patch names the project's files, never the copy. Source files outside the project root are not part of the copy. The check never writes into the project, not even temporarily.
4. **The review.** A second agent call with a fresh conversation, in a read-only copy with the changes applied, checks the approval under the same rules. If it disagrees, or its answer cannot be read, the suggestion is rejected. `--no-review` switches the review off.
5. **Verification.** Building and running an approved suggestion (`--verify build|run`) is not implemented yet. Approvals are recorded with the verification level `static`.

## Output
In `.discopop/blocker_resolution/`:

| File | Content |
|---|---|
| `results.json` | Every checked suggestion: state (`approved`, `rejected`, `failed`), the agent's verdict and reason, the assumption, the justifications, the declared result differences, the approval's mode (`mode`), the mode of the check that decided (`checked_mode`), every mode tried (`levels`), the review, the verification level, the number of agent calls (of all modes tried) and its hotspot type (`hotspot_type`: `yes`, `maybe`, `no`, `unknown`). The settings of the run are recorded too, among them `run_mode` (`--mode`), `escalate_yes` and `agent_jobs`. `skipped_by_hotspot` lists the suggestions the last run skipped by the hotspot filter (`pattern_id`, `hotspot_type`). `checked_with` names the suggestion whose check judged this one too (another instance of the same loop; its own `calls` are 0). |
| `approved.json` | The approved suggestions with their assumptions and declared result differences, the record of the run. The suggestions in use are those published to `patch_generator/` (see below). |
| `approved/<id>/<file id>.patch` | The approved patches, computed from the agent's changes. |
| `transcripts/<id>/` | Every prompt and answer (of a loop checked in several modes, in a directory per mode); per agent call also the backend's event stream (`*_events.jsonl`) and the tool calls taken from it (`*_tools.txt`: which files the agent read, what it searched for, what it changed). `results.json` counts them per suggestion (`tool_calls`). |
| `progress.jsonl` | One line per event: `skipped_by_hotspot` (if any were skipped), `start`, then `check` and `done` per suggestion, `end` or `aborted`. The events of suggestions checked at the same time are interleaved. |

`failed` means that no usable answer was obtained (agent unreachable, or no answer that could be read within the attempt budget). It is not an approval either.

### Parallel checks

A check waits for the model almost all the time, so several suggestions are checked at the same time (`--agent-jobs`, 4 by default). The steps of one suggestion (modes, follow-up turns, review) stay in order, and each check has its own copy of the project, conversations and transcripts, so the number of agents changes the duration of a run, not what an agent is asked. The number of calls stays the same too, but they are spent in less time: a run reaches the rate limits of the model sooner. A call without an answer is repeated after 5 seconds, the next one after 10. Each agent is a process of its own (a few hundred MB for `claude`). A self-hosted model gains only as far as its server answers requests at the same time.

If the run is stopped, or an agent changed the project, the running agents are stopped and their suggestions get no result; those already checked keep theirs.

The results belong to one run of the explorer. After the explorer has run again, the next check discards them, since the ids may now name other loops.

## Using approved suggestions
Only published approvals are used by the other tools. Every run publishes its approvals when it ends, with or without a review (see below); only the user takes them back; they can also be published, or taken back, by hand. Publishing copies them to where the other tools look for patches:

```bash
discopop_blocker_resolution --publish-approved          # all approvals of the last run
discopop_blocker_resolution --publish-approved -s 12,15 # only these
discopop_blocker_resolution --withdraw-published        # take them back (all, or those of -s)
```

By default a run puts its own approvals into use when it ends (as `--publish-approved` does); `--no-use-approved` leaves them unused, `--withdraw-published` takes them back. `--publish-approved` copies the patches of the approved suggestions to `patch_generator/<id>/` and writes a marker, `agent_approved.json`, with the assumption the approval rests on, its declared result differences and its mode. The patch applicator, patch repair and the GUI then treat them as suggestions, and the autotuner searches them too (`discopop_auto_tuner --no-agent-approved` leaves them out, `--agent-approved-modes accurate,rounding` those of other modes). In the GUI, *Pattern Detection* lists them marked *agent-approved* (id and type in orange italics, the type with the mode, e.g. *doall (agent-approved, rounding)*, counted in the status chip; the origin filter of the suggestion tables shows DiscoPoP's suggestions, the approvals or those of one mode), and *Autotuning* and *Execute* offer them like DiscoPoP's own suggestions. A directory the patch generator wrote is never replaced, and approvals of an earlier explorer run are not published (check them again). `--withdraw-published` removes only directories with the marker. Neither option checks anything.

In the GUI, the *Blocker Resolution* stage runs the blocker resolution and shows its results; **Use approved suggestions** and **Withdraw** do the same as these options (see [GUI](GUI.md#blocker-resolution)).

## Example
```bash
cd .discopop
discopop_explorer --unsure-suggestions
discopop_blocker_resolution --backend opencode --model <provider/model>
```

## Options

| Option | Default | Description |
|--------|---------|-------------|
| `--dot-dp-path <path>` | current directory | The `.discopop` directory. |
| `--project-root <path>` | the directory holding `.discopop` | The project the agent gets a copy of. |
| `-s`, `--suggestions <ids>` | all | Comma separated ids of the unsure suggestions to check, whatever their hotspot type. |
| `-ht`, `--hotspot-types <types>` | `yes,maybe` | Hotspot types to check (`yes`, `maybe`, `no`), as for patch repair; the others are skipped. Without hotspot results every suggestion counts as `yes`. |
| `--max-suggestions <n>` | 0 (no limit) | Check at most this many (of those the hotspot filter leaves). |
| `--prompts <n>` | 2 | Independent attempts per suggestion, each with a new conversation and a fresh copy of the project. |
| `--retries <n>` | 2 | Follow-up turns within one attempt for answers that cannot be used. |
| `--agent-error-retries <n>` | 2 | Calls without an answer allowed per suggestion; they do not use up the attempts. |
| `--agent-jobs <n>` | 4 | Check this many suggestions at the same time, each with one agent at a time (see [Parallel checks](#parallel-checks)); 0: all, 1: one after another. |
| `--no-review` | review on | Do not have approvals reviewed. |
| `--modes <modes>` | the project's default modes, otherwise `accurate,rounding,relaxed` | The modes to check in, comma separated, of `accurate`, `rounding`, `relaxed` and `optimistic` (see [Modes](#modes)): every loop is checked in the widest one, the hot loops climb through the selected ones. |
| `--mode <mode>` | | Short for `--modes` with this mode and every stricter one. |
| `--no-escalate-yes` | climb on | Check the loops of hotspot type `YES` in the widest selected mode only, not in each selected mode first. |
| `--reject-rounding` | | The same as `--modes accurate`. |
| `--no-discopop-tools` | on, if `discopop_mcp_server` is found | Do not give the agents DiscoPoP's data through the MCP server. |
| `--prompt-dir <path>` | `.discopop/project/prompts/blocker_resolution` | The project's own prompt templates (`check.md`, `review.md`, `retry.md`); a template not found there is the shipped one. The GUI edits them under Settings > Blocker resolution prompts. `results.json` records per template whether the project's version was used, and a fingerprint of it. |
| `--no-use-approved` | off | Do not publish the approvals of this run when it ends. By default they are put into use; each carries its assumption in `agent_approved.json`. |
| `--publish-approved` | | Check nothing; make the approvals (all, or those of `-s`) usable by the other tools (see above). |
| `--withdraw-published` | | Check nothing; remove published approvals again (all, or those of `-s`). |
| `--verify none` | `none` | `build` and `run` are not implemented yet. |
| `--connection`, `--backend`, `--model`, `--llm-config` | | The agent, as for [patch repair](Patch_repair.md). |
| `--agent-timeout <s>` | 600 | Seconds per agent call. |
| `--log`, `--write-log` | `WARNING` | Logging. |

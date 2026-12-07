/*
 * This file is part of the DiscoPoP software
 * (http://www.discopop.tu-darmstadt.de)
 *
 * Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
 *
 * This software may be modified and distributed under the terms of
 * the 3-Clause BSD License. See the LICENSE file in the package base
 * directory for details.
 *
 */

#include "CallStateGraph.hpp"

#include <algorithm>
#include <climits>
#include <cstdlib>
#include <chrono>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "output_paths.hpp"

namespace {

// The parser drops whatever it cannot make sense of -- a line short of a field is skipped below. A
// field that is not a number is the same kind of damage, and both input files are written with
// ios_base::app, so a truncated or left over line is exactly what it looks like. It must not throw:
// this constructor runs from __dp_init, where an escaping exception takes the instrumented program
// down before it has started.
bool ParseId(const std::string& text, std::int32_t& result) {
  try {
    std::size_t consumed = 0;
    result = std::stoi(text, &consumed);
    return consumed > 0;
  } catch (const std::logic_error&) {
    return false;
  }
}

}  // namespace

CallStateGraph::CallStateGraph() {
#ifdef DP_RTLIB_VERBOSE
  const auto start_time = std::chrono::high_resolution_clock::now();
#endif
  // open input file
  const std::string tmp_2 = dp::ProfilerOutputPath("callpath_state_transitions.txt");
  // create graph by parsing the file line by line
  std::ifstream file(tmp_2);
  if (!file) {
    std::cerr << "DiscoPoP: could not open " << tmp_2 << ". Reported call states will be incorrect!\n";
  }
  std::string line;
  while (std::getline(file, line)) {
    // process line
    if (line.empty() || line[0] == '#') {
      // ignore empty and comment lines
      continue;
    }
    // get source id
    std::size_t pos = line.find(' ');
    if (pos == std::string::npos) {
      continue;
    }
    const std::string source_callstate_id_str = line.substr(0, pos);
    line = line.substr(pos + 1);
    // get trigger instruction
    pos = line.find(' ');
    if (pos == std::string::npos) {
      continue;
    }
    const std::string trigger_instruction_id_str = line.substr(0, pos);
    line = line.substr(pos + 1);
    // get target id
    const std::string target_callstate_id_str = line;
    // register transition in CallStateGraph
    std::int32_t source_callstate_id = 0;
    std::int32_t trigger_instruction_id = 0;
    std::int32_t target_callstate_id = 0;
    if (!ParseId(source_callstate_id_str, source_callstate_id) ||
        !ParseId(trigger_instruction_id_str, trigger_instruction_id) ||
        !ParseId(target_callstate_id_str, target_callstate_id)) {
      continue;
    }
    RegisterTransition(source_callstate_id, trigger_instruction_id, target_callstate_id);
  }
  // Transitions triggered by the dummy "return" instruction id are stored separately and without
  // that id (see static_callpaths::save_path_state_transitions). Without them no function return updates
  // the call state, so a missing file must not pass silently.
  const std::string tmp_3 = dp::ProfilerOutputPath("callpath_state_return_targets.txt");
  std::ifstream return_targets_file(tmp_3);
  if (!return_targets_file) {
    std::cerr << "DiscoPoP: could not open " << tmp_3 << ". Reported call states will be incorrect!\n";
  }
  while (std::getline(return_targets_file, line)) {
    if (line.empty() || line[0] == '#') {
      continue;
    }
    const std::size_t pos = line.find(' ');
    if (pos == std::string::npos) {
      continue;
    }
    const std::string source_callstate_id_str = line.substr(0, pos);
    const std::string target_callstate_id_str = line.substr(pos + 1);
    std::int32_t source_callstate_id = 0;
    std::int32_t target_callstate_id = 0;
    if (!ParseId(source_callstate_id_str, source_callstate_id) ||
        !ParseId(target_callstate_id_str, target_callstate_id)) {
      continue;
    }
    RegisterImplicitReturnTransition(source_callstate_id, target_callstate_id);
  }
  ReadFunctionEntries(dp::ProfilerOutputPath("callpath_function_entries.txt"));
  InitializeRuntimeStates(dp::ProfilerOutputPath("DP_CallpathStateIDCounter.txt"));
#ifdef DP_RTLIB_VERBOSE
  // The instrumented program writes its own output to this stream, so a measurement of the runtime's
  // own startup does not belong there unconditionally. It stays behind the switch the rest of the
  // runtime keeps its diagnostics behind.
  const auto end_time = std::chrono::high_resolution_clock::now();
  const auto duration = std::chrono::duration_cast<std::chrono::milliseconds>(end_time - start_time);
  std::cout << "[CallStateGraph()]: " << (static_cast<double>(duration.count()) / 1000.0) << "s" << std::endl;
#endif
}

// Reads callpath_function_entries.txt (see static_callpaths::save_function_entries), lines:
//   S <state_id> <function_entry_instruction_id>   the state is the entry state of a function instance
//   E <function_entry_instruction_id> <state_id>   the root entry state of the function
// Without it, functions are entered only through call transitions of their own translation unit.
void CallStateGraph::ReadFunctionEntries(const std::string& path) {
  std::ifstream file(path);
  if (!file) {
    std::cerr << "DiscoPoP: could not open " << path << ". Reported call states will be incorrect!\n";
    return;
  }
  // the "D" states, kept only if a module has the function's code (an "N" line, in any order): the other ones (calls
  // of library code) are never entered, and a program has many of them
  std::vector<std::pair<std::int32_t, std::string>> declared;
  std::string kind;
  std::int32_t first;
  std::string second_text;
  std::int32_t second;
  std::string line;
  while (std::getline(file, line)) {
    if (line.empty() || line[0] == '#') {
      continue;
    }
    std::istringstream fields(line);
    if (!(fields >> kind >> first >> second_text)) {
      continue;
    }
    if (kind == "N") {
      RegisterFunctionName(first, second_text);
    } else if (kind == "D") {
      declared.emplace_back(first, second_text);
    } else if (!ParseId(second_text, second)) {
      continue;
    } else if (kind == "S") {
      RegisterStateFunction(first, second);
    } else if (kind == "E") {
      RegisterFunctionEntryState(first, second);
    }
  }
  for (const auto& [state_id, function_name] : declared) {
    const auto name = function_names_.find(function_name);
    if (name != function_names_.end()) {
      GetOrRegisterNode(state_id)->SetDeclaredFunction(name->second);
    }
  }
}

std::int32_t CallStateGraph::FunctionNameIndex(const std::string& name) {
  const auto inserted = function_names_.emplace(name, static_cast<std::int32_t>(function_names_.size()) + 1);
  return inserted.first->second;
}

void CallStateGraph::RegisterDeclaredFunction(std::int32_t call_state_id, const std::string& function_name) {
  GetOrRegisterNode(call_state_id)->SetDeclaredFunction(FunctionNameIndex(function_name));
}

void CallStateGraph::RegisterFunctionName(std::int32_t function_entry_id, const std::string& function_name) {
  entry_function_names_[function_entry_id] = FunctionNameIndex(function_name);
}

bool CallStateGraph::DeclaresFunction(const CallState* state, std::int32_t function_entry_id) const {
  if (state == nullptr || state->GetDeclaredFunction() == 0) {
    return false;
  }
  const auto name = entry_function_names_.find(function_entry_id);
  return name != entry_function_names_.end() && name->second == state->GetDeclaredFunction();
}

// The ids of the states created at runtime follow those of the static states of all modules: the pass counts them
// in DP_CallpathStateIDCounter.txt (the next free id), which also covers states without transitions, which the
// graph does not know. DP_MAX_RUNTIME_CALLPATH_STATES bounds their number (and so their memory, about 100 bytes
// each): calls beyond it are entered at the root entry state of their function, as without these states.
void CallStateGraph::InitializeRuntimeStates(const std::string& counter_path) {
  std::ifstream counter(counter_path);
  std::string text;
  std::int32_t counted = 0;
  if (counter >> text && ParseId(text, counted) && counted > 0) {
    next_state_id_ = counted;
  }
  max_runtime_states_ = kDefaultMaxRuntimeStates;
  const char* limit = std::getenv("DP_MAX_RUNTIME_CALLPATH_STATES");
  std::int32_t parsed = 0;
  if (limit != nullptr && ParseId(limit, parsed) && parsed >= 0) {
    max_runtime_states_ = static_cast<std::size_t>(parsed);
  }
}

bool CallStateGraph::RuntimeStatesExhausted() {
  if (runtime_states_.size() < max_runtime_states_ && next_state_id_ < INT32_MAX) {
    return false;
  }
  if (!limit_reported_) {
    limit_reported_ = true;
    std::cerr << "DiscoPoP: " << runtime_states_.size()
              << " callpath states were created at runtime, the limit (DP_MAX_RUNTIME_CALLPATH_STATES). Further "
                 "calls without a call transition are not tied to the state of their call.\n";
  }
  return true;
}

CallState* CallStateGraph::NewRuntimeState(std::int32_t base, std::int32_t static_state, bool include_root) {
  if (runtime_states_.empty()) {
    // after the states registered so far, also those registered after the graph was read
    next_state_id_ = static_cast<std::int32_t>(
        std::min<std::size_t>(std::max(StateIdBound(), static_cast<std::size_t>(next_state_id_)), INT32_MAX));
  }
  CallState* state = new CallState(next_state_id_++);
  node_map_[state->GetId()] = state;
  runtime_states_.push_back({state, base, static_state, include_root});
  return state;
}

namespace {
std::uint64_t PairKey(std::int32_t first, std::int32_t second) {
  return (static_cast<std::uint64_t>(static_cast<std::uint32_t>(first)) << 32) | static_cast<std::uint32_t>(second);
}
}  // namespace

CallState* CallStateGraph::Resolve(CallState* anchor, CallState* static_state) {
  if (anchor == nullptr || static_state == nullptr) {
    return static_state;
  }
  if (static_state == anchor->GetTemplate()) {
    return anchor;
  }
  const std::uint64_t key = PairKey(anchor->GetId(), static_state->GetId());
  const auto found = grafted_states_.find(key);
  if (found != grafted_states_.end()) {
    return found->second;
  }
  if (RuntimeStatesExhausted()) {
    return nullptr;
  }
  CallState* state = NewRuntimeState(anchor->GetId(), static_state->GetId(), false);
  state->MakeGrafted(static_state, anchor);
  grafted_states_.emplace(key, state);
  return state;
}

CallState* CallStateGraph::TransitionTarget(CallState* state, std::int32_t instruction_id) {
  CallState* target = state->GetTransitionTarget(instruction_id);
  if (state->GetTemplate() == nullptr) {
    // a static state: its transitions, a fall-through of the target followed
    if (target != nullptr && target->GetFallthroughTransitionTarget() != nullptr) {
      target = target->GetFallthroughTransitionTarget();
    }
    return target;
  }
  if (target != nullptr) {
    return target;  // resolved before, fall-through included
  }
  CallState* static_target = state->GetTemplate()->GetTransitionTarget(instruction_id);
  if (static_target == nullptr) {
    return nullptr;
  }
  if (static_target->GetFallthroughTransitionTarget() != nullptr) {
    static_target = static_target->GetFallthroughTransitionTarget();
  }
  target = Resolve(state->GetAnchor(), static_target);
  // remembered in the state's own transitions; the triggers 0 and 1 are kept as pointers there, not looked up
  if (target != nullptr && instruction_id != CallState::kFallthroughTrigger &&
      instruction_id != CallState::kReturnTrigger) {
    state->RegisterTransition(instruction_id, target);
  }
  return target;
}

CallState* CallStateGraph::Graft(CallState* caller, CallState* call_target, CallState* root,
                                 std::int32_t function_entry_id) {
  // an instance of the function that is still active: its state again, as for recursion in a module
  for (CallState* anchor = caller->GetAnchor(); anchor != nullptr; anchor = anchor->GetContextAnchor()) {
    if (anchor->GetTemplate() == root) {
      return anchor;
    }
  }
  // the call leads to the state that stands for the function in the caller's module: it becomes the function's
  // root entry state in this context, which keeps the callpath the same as for a call in one module
  if (call_target != nullptr && DeclaresFunction(call_target, function_entry_id)) {
    if (call_target->GetAnchor() == call_target && call_target->GetTemplate() == root) {
      return call_target;
    }
    const bool static_state = call_target->GetTemplate() == nullptr;
    const bool unused_runtime_state = !static_state && call_target->GetAnchor() != call_target;
    if ((static_state || unused_runtime_state) && !call_target->HasTransitionsBesidesReturn()) {
      call_target->MakeAnchor(root, call_target->GetAnchor());
      return call_target;
    }
  }
  // else: a new state below the call (or below the caller, if the call has no transition) stands for the root
  CallState* context = call_target != nullptr ? call_target : caller;
  const std::uint64_t key = PairKey(context->GetId(), root->GetId());
  const auto found = anchors_.find(key);
  if (found != anchors_.end()) {
    return found->second;
  }
  if (RuntimeStatesExhausted()) {
    return nullptr;
  }
  CallState* anchor = NewRuntimeState(context->GetId(), root->GetId(), true);
  anchor->MakeAnchor(root, context->GetAnchor());
  anchor->SetFunctionEntryId(function_entry_id);
  anchors_.emplace(key, anchor);
  return anchor;
}

// callpath_runtime_states.txt: the states created at runtime, one line "<state id> <base state id> <static state id>
// <include root>": the callpath of the state is that of the base state, followed by the callpath of the static state
// from the root entry state of its function on (the root's label left out if include root is 0). Written by every
// profiling run, so a run without such states leaves no stale ones behind.
void CallStateGraph::WriteRuntimeStates(const std::string& path) const {
  std::ofstream file(path, std::ios::out | std::ios::trunc);
  file << "# Format: <state_id> <base_state_id> <static_state_id> <include_root 0|1>\n";
  for (const auto& entry : runtime_states_) {
    file << entry.state->GetId() << " " << entry.base << " " << entry.static_state << " "
         << (entry.include_root ? 1 : 0) << "\n";
  }
}

void CallStateGraph::RegisterStateFunction(std::int32_t call_state_id, std::int32_t function_entry_id) {
  GetOrRegisterNode(call_state_id)->SetFunctionEntryId(function_entry_id);
}

void CallStateGraph::RegisterFunctionEntryState(std::int32_t function_entry_id, std::int32_t call_state_id) {
  CallState* state = GetOrRegisterNode(call_state_id);
  state->SetFunctionEntryId(function_entry_id);
  if (function_entry_id < 0) {
    return;  // no instruction has a negative id
  }
  const auto index = static_cast<std::size_t>(function_entry_id);
  if (index >= function_entry_states_.size()) {
    function_entry_states_.resize(index + 1, nullptr);
  }
  function_entry_states_[index] = state;
}

CallState* CallStateGraph::GetFunctionEntryState(std::int32_t function_entry_id) {
  const auto index = static_cast<std::size_t>(function_entry_id);
  if (function_entry_id < 0 || index >= function_entry_states_.size()) {
    return nullptr;
  }
  return function_entry_states_[index];
}

CallStateGraph::~CallStateGraph() {
#ifdef DP_RTLIB_VERBOSE
  const auto start_time = std::chrono::high_resolution_clock::now();
#endif
  // delete nodes
  for (auto pair : node_map_) {
    delete pair.second;
  }
#ifdef DP_RTLIB_VERBOSE
  const auto end_time = std::chrono::high_resolution_clock::now();
  const auto duration = std::chrono::duration_cast<std::chrono::milliseconds>(end_time - start_time);
  std::cout << "[~CallStateGraph()]: " << (static_cast<double>(duration.count()) / 1000.0) << "s" << std::endl;
#endif
}

std::size_t CallStateGraph::StateIdBound() const {
  std::size_t bound = 0;
  for (const auto& node : node_map_) {
    if (node.first >= 0) {
      bound = std::max(bound, static_cast<std::size_t>(node.first) + 1);
    }
  }
  return bound;
}

CallState* CallStateGraph::GetOrRegisterNode(std::int32_t call_state_id) {
  if (node_map_.find(call_state_id) == node_map_.end()) {
    CallState* node = new CallState(call_state_id);
    node_map_[call_state_id] = node;
    return node;
  }
  return node_map_[call_state_id];
}

void CallStateGraph::RegisterTransition(std::int32_t source_call_state_id, std::int32_t trigger_instruction,
                                        std::int32_t target_call_state_id) {
  CallState* source = GetOrRegisterNode(source_call_state_id);
  CallState* target = GetOrRegisterNode(target_call_state_id);
  source->RegisterTransition(trigger_instruction, target);
}

void CallStateGraph::RegisterImplicitReturnTransition(std::int32_t source_call_state_id,
                                                      std::int32_t target_call_state_id) {
  CallState* source = GetOrRegisterNode(source_call_state_id);
  CallState* target = GetOrRegisterNode(target_call_state_id);
  source->RegisterImplicitReturnTransition(target);
}

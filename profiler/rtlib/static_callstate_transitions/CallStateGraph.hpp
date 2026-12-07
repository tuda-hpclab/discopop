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
#pragma once
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <string>
#include <unordered_map>
#include <vector>

#include "CallState.hpp"

class CallStateGraph {
 private:
  std::unordered_map<std::int32_t, CallState*> node_map_;
  // function entry instruction id -> state of the function's own root call path (the function
  // without callers in its translation unit), used when a function is entered without a
  // matching call transition (call from another translation unit, indirect call, callback)
  // indexed by the function entry id (instruction ids are counted densely over the program), nullptr if none
  std::vector<CallState*> function_entry_states_;
  // function name -> 1 + its index; function entry id -> 1 + the index of its name ("N" lines)
  std::unordered_map<std::string, std::int32_t> function_names_;
  std::unordered_map<std::int32_t, std::int32_t> entry_function_names_;

  // the states created at runtime, see Graft and Resolve
  struct RuntimeState {
    CallState* state;
    // its callpath: that of base, followed by the callpath of static_state below the root entry state of its
    // function, the root's own label included or not
    std::int32_t base;
    std::int32_t static_state;
    bool include_root;
  };
  std::vector<RuntimeState> runtime_states_;
  // (anchor id, static state id) -> state below the anchor; (context state id, root state id) -> anchor
  std::unordered_map<std::uint64_t, CallState*> grafted_states_;
  std::unordered_map<std::uint64_t, CallState*> anchors_;
  std::int32_t next_state_id_ = 0;
  std::size_t max_runtime_states_ = kDefaultMaxRuntimeStates;
  bool limit_reported_ = false;

  void ReadFunctionEntries(const std::string& path);
  void InitializeRuntimeStates(const std::string& counter_path);
  std::int32_t FunctionNameIndex(const std::string& name);
  CallState* NewRuntimeState(std::int32_t base, std::int32_t static_state, bool include_root);
  bool RuntimeStatesExhausted();

 public:
  static constexpr std::size_t kDefaultMaxRuntimeStates = std::size_t{4} << 20;
  CallStateGraph();
  ~CallStateGraph();
  CallState* GetOrRegisterNode(std::int32_t call_state_id);
  void RegisterTransition(std::int32_t source_call_state_id, std::int32_t trigger_instruction,
                          std::int32_t target_call_state_id);
  void RegisterImplicitReturnTransition(std::int32_t source_call_state_id, std::int32_t target_call_state_id);
  // marks the state as the entry state of an instance of the function with the given entry id
  void RegisterStateFunction(std::int32_t call_state_id, std::int32_t function_entry_id);
  // registers the root entry state of the function with the given entry id
  void RegisterFunctionEntryState(std::int32_t function_entry_id, std::int32_t call_state_id);
  // the root entry state of the function, or nullptr if it has none
  CallState* GetFunctionEntryState(std::int32_t function_entry_id);
  // one more than the highest id of a registered state (0 without states)
  std::size_t StateIdBound() const;

  // ties the state to the function of the given name: it stands for that function in a module without its code
  void RegisterDeclaredFunction(std::int32_t call_state_id, const std::string& function_name);
  // ties the function entry id to the function of the given name
  void RegisterFunctionName(std::int32_t function_entry_id, const std::string& function_name);
  // true if the state stands for the function with the given entry id in a module without its code
  bool DeclaresFunction(const CallState* state, std::int32_t function_entry_id) const;

  // The state of the entered function with the entry id, whose root entry state is root, when the call (made in
  // the state caller, whose transition led to call_target or nowhere) has no transition into the function: a
  // state below the call that follows root's transitions. call_target itself if it stands for the function (a
  // call into another module), else a new state below it (or below caller). A state of an instance of the
  // function that is still active (recursion) is entered again. nullptr once max_runtime_states are in use.
  CallState* Graft(CallState* caller, CallState* call_target, CallState* root, std::int32_t function_entry_id);
  // the state below anchor that follows the static state (anchor itself for the root it stands for)
  CallState* Resolve(CallState* anchor, CallState* static_state);
  // the transition target of the state, of a state created at runtime too; fall-through transitions included
  CallState* TransitionTarget(CallState* state, std::int32_t instruction_id);
  std::size_t RuntimeStateCount() const { return runtime_states_.size(); }
  // writes the states created at runtime to callpath_runtime_states.txt, see there
  void WriteRuntimeStates(const std::string& path) const;
};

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

#include <algorithm>
#include <cstdint>
#include <iostream>
#include <memory>
#include <stack>
#include <string>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <vector>

#include "DiscoPoP.hpp"
#include "static_analysis/hotspot_relevance.hpp"

namespace static_callpaths {

// The .dot files written below are debugging aids: nothing in the toolchain reads them back,
// and for deep call graphs they are by far the largest artifacts the pass produces (tens of MB
// per translation unit). They are therefore only written on request.
static bool WriteCallpathDotFiles() { return std::getenv("DP_WRITE_CALLPATH_DOT") != nullptr; }

using CallpathStateId = std::int32_t;
using InstructionId = std::int32_t;

void ProcessEnumeratePathsStack(
    std::atomic<uint16_t>* active_threads, StaticCallPathTree* call_path_tree,
    std::stack<std::tuple<StaticCallPathTreeNode*, InstructionId, StaticCallPathTreeNode*>>* new_stack,
    std::mutex* new_stack_mtx, const HotspotRelevance* relevance) {
  bool initial_iteration = true;
  std::vector<StaticCallPathTreeNode*> nodes_added_by_thread;
  while (active_threads->load() != 0) {
    // at least one thread is not finished

    if (initial_iteration) {
      // thread is already active
      initial_iteration = false;
    } else {
      // mark this thread as active
      active_threads->fetch_add(1);
    }

    while (!new_stack->empty()) {
      // try fetch tuple
      std::tuple<StaticCallPathTreeNode*, InstructionId, StaticCallPathTreeNode*> new_current_tuple;
      bool fetched_element = false;
      {
        const std::lock_guard<std::mutex> lg(*new_stack_mtx);
        if (!new_stack->empty()) {
          new_current_tuple = new_stack->top();
          new_stack->pop();
          fetched_element = true;
        }
      }

      if (!fetched_element) {
        // no element fetched. try again.
        break;
      }

      // successfully fetched element. process.

      auto predecessor_path = std::get<0>(new_current_tuple);
      auto transition_instruction = std::get<1>(new_current_tuple);
      auto new_current_path = std::get<2>(new_current_tuple);

      // register current path
      auto current_state_id = new_current_path->path_id;
      // register transition
      predecessor_path->RegisterTransition(transition_instruction, current_state_id);

      // enqueue successors
      std::vector<std::tuple<StaticCallPathTreeNode*, std::int32_t, StaticCallPathTreeNode*>> new_elements_buffer;

      // The ancestor chain of new_current_path is identical for every successor,
      // so map base_node -> closest ancestor path node once, then look up per successor.
      std::unordered_map<StaticCalltreeNode*, StaticCallPathTreeNode*> ancestor_by_base;
      for (StaticCallPathTreeNode* current = new_current_path; current->base_node != nullptr;
           current = current->prefix) {
        // keep the first (closest to new_current_path) match
        ancestor_by_base.emplace(current->base_node, current);
      }

      for (const auto& succ_pair : new_current_path->base_node->successors) {
        std::int32_t trigger_instruction_id = succ_pair.first;
        for (auto succ : succ_pair.second) {
          // check for cycles: succ already present on the path -> cycle
          auto cycle_it = ancestor_by_base.find(succ);
          if (cycle_it != ancestor_by_base.end()) {
            // register transition
            new_current_path->RegisterTransition(trigger_instruction_id, cycle_it->second->path_id);
            continue;
          }
          // fold calls into functions that cannot lead to a hot function into the caller's state, unless the path
          // is still close to a hot function (the callee then runs in the caller's state at runtime)
          std::int32_t hot_budget = 0;
          if (relevance != nullptr) {
            const std::int32_t own_budget = relevance->HotBudget(succ);
            hot_budget = own_budget >= 0 ? own_budget : std::max(0, new_current_path->hot_budget - 1);
            if (!relevance->IsRelevant(succ) && new_current_path->hot_budget <= 0) {
              continue;
            }
          }
          // new stack element
          auto new_path = new_current_path->GetOrRegisterSuccessor(succ);
          new_path->hot_budget = hot_budget;
          nodes_added_by_thread.push_back(new_path);
          new_elements_buffer.push_back(std::make_tuple(new_current_path, trigger_instruction_id, new_path));
        }
      }
      // push prepared elements to stack
      {
        const std::lock_guard<std::mutex> lg(*new_stack_mtx);
        for (auto elem : new_elements_buffer) {
          new_stack->push(elem);
        }
      }
    }

    // mark thread as finished
    active_threads->fetch_sub(1);
    usleep(100);
  }

  // register nodes added by the thread for later use
  {
    const std::lock_guard<std::mutex> lg(call_path_tree->all_nodes_mtx);
    for (auto elem : nodes_added_by_thread) {
      call_path_tree->RegisterNodeInAllNodes(elem);
    }
  }
}

// create a complete list of callpaths and intermediate states based on the static call tree of the module
// and assign unique identifiers to every state
StaticCallPathTree* EnumeratePaths(
    StaticCalltree& calltree,
    [[maybe_unused]] std::unordered_map<std::int32_t, std::unordered_map<std::int32_t, std::int32_t>>*
        state_transitions,
    [[maybe_unused]] std::unordered_map<std::int32_t, std::unordered_map<std::int32_t, std::int32_t>>*
        inverse_state_transitions) {
  // start ids from start_path_id (no collisions between modules)
  StaticCallPathTree* call_path_tree = new StaticCallPathTree();

  // path id 0 is reserved for debugging and initialization purposes
  // select entry nodes
  const std::unique_ptr<HotspotRelevance> relevance = HotspotRelevance::FromEnvironment(calltree);
  std::vector<StaticCalltreeNode*> entry_nodes;
  for (auto pair : calltree.function_map) {
    // functions that cannot lead to a hot function are not entered at their root state either (main always is)
    if (relevance != nullptr && pair.first != "main" && !relevance->IsRelevant(pair.second)) {
      continue;
    }
    // functions without callers in this module, including those with loops (whose loop iteration
    // states lead back to the function node). They can be called from other modules, indirectly,
    // or by library code, and are entered at their root state then (see save_function_entries).
    if (pair.second->IsUncalledFunction()) {
      entry_nodes.push_back(pair.second);
    } else {
      // ensure, that main is always an entry state
      if (pair.first == "main") {
        entry_nodes.push_back(pair.second);
      }
    }
  }
  // traverse the static calltree to build the paths
  std::stack<std::tuple<StaticCallPathTreeNode*, InstructionId, StaticCallPathTreeNode*>> new_stack;
  // -> initialize
  for (auto node_ptr : entry_nodes) {
    // new stack
    auto new_node = call_path_tree->root->GetOrRegisterSuccessor(node_ptr);
    if (relevance != nullptr) {
      new_node->hot_budget = std::max(0, relevance->HotBudget(node_ptr));
    }
    new_stack.push(std::make_tuple(call_path_tree->root, 0, new_node));
    call_path_tree->RegisterNodeInAllNodes(new_node);
  }
  // -> process stack concurrently

  unsigned int worker_count = 1;  // std::thread::hardware_concurrency();
  if (worker_count == 0) {
    worker_count = 1;  // fallback, if concurrency could not be determined.
  }
  std::atomic<uint16_t> active_threads(worker_count);
  std::mutex new_stack_mtx;

  std::vector<std::thread> workers;
  for (unsigned int i = 0; i < worker_count; ++i) {
    workers.push_back(std::thread(ProcessEnumeratePathsStack, &active_threads, call_path_tree, &new_stack,
                                  &new_stack_mtx, relevance.get()));
  }

  // join workers, wait for enumeration to be finished
  for (auto& worker : workers) {
    worker.join();
  }

  if (relevance != nullptr) {
    std::cout << "Enumerated " << call_path_tree->all_nodes.size() << " call path states with hotspot pruning\n";
  }
  return call_path_tree;
}

// save the id of the initial state id to file
void SaveInitialPath(StaticCallPathTree* call_path_tree_ptr) {
  std::cout << "saving initial path..\n";

  // prepare saving the initial callpathStateID
  profiler_files::FileLock file_lock("initial_stateID.txt");
  std::ofstream file = profiler_files::Open("initial_stateID.txt");

  // find candidates for initial path
  const std::vector<StaticCallPathTreeNode*> candidates = call_path_tree_ptr->root->successors;

  // write file
  for (auto candidate : candidates) {
    auto label = candidate->base_node->GetLabel();
    // the label of a function node is the function's name. Only main itself is the entry point,
    // not every function whose (mangled) name contains "main", e.g. a parameter of type "Domain"
    if (label == "main") {
      std::cout << "CANDIDATE: " << label << "\n";
      // save path id to file
      file << std::to_string(candidate->path_id) << "\n";
      std::cout << "FOUND A MAIN PATH!\n";
      break;
    }
  }
  file.close();
  std::cout << "Done saving initial path..\n";
}

void SaveEnumeratedPaths(StaticCallPathTree* call_path_tree_ptr) {
  std::cout << "saving enumerated paths..\n";
  // prepare saving the mapping from callpath to callpathStateID for reference
  profiler_files::FileLock state_id_to_callpath_lock("stateID_to_callpath_mapping.txt");
  std::ofstream state_id_to_callpath_file = profiler_files::Open("stateID_to_callpath_mapping.txt");
  // write file
  std::string global_buffer = "";
  for (auto path : call_path_tree_ptr->all_nodes) {
    /*
        Note: 12.02.2026: removing the states leads to holes in the data dependency information.
        These states could allow the detection of dependencies originating from the function argument initialization.

        // filter out paths ending with call instructions
        if(path->base_node != nullptr){
          if(path->base_node->get_type() == 1){
            // type is call instruction
            continue;
          }
        }
    */
    // root node uses itself as parent
    std::uint32_t parent_id = path->path_id;
    if (path->prefix != nullptr) {
      parent_id = path->prefix->path_id;
    }

    std::string node_label = "ROOT";
    if (path->base_node != nullptr) {
      node_label = path->base_node->GetLabel();
    }

    // new format: <NodeID> <ParentID> <Label>
    const std::string path_buffer =
        std::to_string(path->path_id) + " " + std::to_string(parent_id) + " " + node_label + "\n";
    global_buffer += path_buffer;
  }
  state_id_to_callpath_file << global_buffer;
  state_id_to_callpath_file.close();
  std::cout << "Done saving enumerated path..\n";
}

void SavePathStateTransitions(StaticCallPathTree* call_path_tree_ptr) {
  std::cout << "saving path state transitions..\n";
  // prepare saving the callpathState transitions
  profiler_files::FileLock callpath_state_transitions_lock("callpath_state_transitions.txt");
  std::ofstream callpath_state_transitions_file = profiler_files::Open("callpath_state_transitions.txt");
  // write file
  callpath_state_transitions_file << "# Format: <source_state_id> <instruction_id> <target_state_id>\n";

  std::string global_buffer = "";
  std::string return_targets_buffer = "# Format: <source_state_id> <target_state_id>\n";
  for (auto path : call_path_tree_ptr->all_nodes) {
    for (auto transition_pair : path->state_transitions) {
      if (transition_pair.first == 1) {
        continue;
      }
      const std::string transition_buffer = "" + std::to_string(path->path_id) + " " +
                                            std::to_string(transition_pair.first) + " " +
                                            std::to_string(transition_pair.second) + "\n";
      global_buffer += transition_buffer;
    }
  }
  for (auto path : call_path_tree_ptr->all_nodes) {
    for (auto transition_pair : path->state_transitions) {
      if (transition_pair.first == 1) {
        return_targets_buffer += std::to_string(path->path_id) + " " + std::to_string(transition_pair.second) + "\n";
      }
    }
  }
  callpath_state_transitions_file << global_buffer;
  callpath_state_transitions_file.close();

  profiler_files::FileLock callpath_state_return_targets_lock("callpath_state_return_targets.txt");
  std::ofstream callpath_state_return_targets_file = profiler_files::Open("callpath_state_return_targets.txt");
  callpath_state_return_targets_file << return_targets_buffer;
  callpath_state_return_targets_file.close();

  if (WriteCallpathDotFiles()) {
    // prepare saving the callpathState transitions as DOT file
    profiler_files::FileLock callpath_state_transitions_dot_lock("callpath_state_transitions.dot");
    std::ofstream callpath_state_transitions_dot = profiler_files::Open("callpath_state_transitions.dot");
    // write file
    callpath_state_transitions_dot << "diGraph G {\n";

    global_buffer = "";  // reuse old global buffer
    for (auto path : call_path_tree_ptr->all_nodes) {
      for (auto transition_pair : path->state_transitions) {
        if (transition_pair.first == 1) {
          continue;
        }
        const std::string transition_buffer = "  " + std::to_string(path->path_id) + " -> " +
                                              std::to_string(transition_pair.second) +
                                              " [label = " + std::to_string(transition_pair.first) + "];\n";
        global_buffer += transition_buffer;
      }
    }
    callpath_state_transitions_dot << global_buffer;

    callpath_state_transitions_dot << "}\n";
    callpath_state_transitions_dot.close();
  }

  std::cout << "Done saving path state transitions..\n";
}

// Saves which states are entry states of function instances, and the root entry state of each
// function without callers in this module, to callpath_function_entries.txt. Functions are
// identified by the instruction id of their __dp_func_entry call. The runtime library follows a
// call's transition into a function only if it leads to an entry state of the entered function,
// and else enters the function's root entry state below the state of the call (see
// EnterFunctionForCallstate).
// The names tie a call into another module to the function it enters: N names the function of a
// root entry state, D the function a state of a function without instrumentation in this module
// stands for (a function of another module, or of library code). Names are mangled, without spaces.
void SaveFunctionEntries(StaticCallPathTree* call_path_tree_ptr) {
  profiler_files::FileLock file_lock("callpath_function_entries.txt");
  std::ofstream file = profiler_files::Open("callpath_function_entries.txt");
  file << "# Format: S <state_id> <function_entry_instruction_id> | E <function_entry_instruction_id> <root_state_id>"
          " | N <function_entry_instruction_id> <function name> | D <state_id> <function name>\n";
  std::string buffer;
  for (auto path_node : call_path_tree_ptr->all_nodes) {
    if (path_node->base_node == nullptr || path_node->base_node->GetType()) {
      continue;
    }
    std::int32_t function_entry_id = path_node->base_node->function_entry_instruction_id;
    if (function_entry_id == 0) {
      // not for the callbacks of the profiler and the intrinsics: no module has their code
      const std::string& label = path_node->base_node->GetLabel();
      if (!path_node->base_node->is_loopstate && label.rfind("__dp_", 0) != 0 && label.rfind("llvm.", 0) != 0) {
        buffer += "D " + std::to_string(path_node->path_id) + " " + label + "\n";
      }
      continue;
    }
    buffer += "S " + std::to_string(path_node->path_id) + " " + std::to_string(function_entry_id) + "\n";
    if (path_node->prefix == call_path_tree_ptr->root) {
      buffer += "E " + std::to_string(function_entry_id) + " " + std::to_string(path_node->path_id) + "\n";
      buffer += "N " + std::to_string(function_entry_id) + " " + path_node->base_node->GetLabel() + "\n";
    }
  }
  file << buffer;
  file.close();
}

void SaveStaticCalltreeToDot(StaticCalltree* calltree) {
  if (!WriteCallpathDotFiles()) {
    return;
  }
  std::cout << "saving path state transitions to dot..\n";
  // prepare saving the calltree as DOT file
  profiler_files::FileLock calltree_dot_lock("static_calltree.dot");
  std::ofstream calltree_dot_file = profiler_files::Open("static_calltree.dot");
  // write file
  calltree_dot_file << calltree->ToDotString() << "\n";
  calltree_dot_file.close();
  std::cout << "Done saving path state transitions to dot..\n";
}

// adds the state transition edges corresponding to returning from a function.
// for completeness and fail-safety, this edge is added to every state in a function, i.e., returning is possible from
// every state
void AddFunctionExitEdgesToTransitions(StaticCallPathTree* call_path_tree_ptr) {
  // for each path in paths
  // rfind first call instruction
  // create prefix path, ending just before found call instruction
  // find state id for the prefix path
  // register edge transition from path to prefix path with trigger instruction "1" (i.e. leaving function)
  for (auto path : call_path_tree_ptr->all_nodes) {
    // rfind first call instruction

    const StaticCallPathTreeNode* last_call_prefix = nullptr;
    auto current = path;
    while (current->base_node != nullptr) {
      if (current->base_node->GetType() == true) {
        // base node is a call instruction
        last_call_prefix = current->prefix;
        break;
      }
      current = current->prefix;
    }
    if (last_call_prefix == nullptr) {
      // no call found
      continue;
    }

    // find state id for prefix path
    auto prefix_path_state_id = last_call_prefix->path_id;

    // register transition edge from path to prefix path with trigger instruction "1" (i.e. leaving function)
    path->RegisterTransition(1, prefix_path_state_id);
  }
}

}  // namespace static_callpaths

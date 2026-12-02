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
#include <mutex>
#include <optional>
#include <type_traits>

#include "debug_print.hpp"
#include "runtimeFunctionsGlobals.hpp"
#include "timer.hpp"

namespace dp {

// The callbacks the LLVM pass injects, one enumerator each.
//
// Separate from TimerRegion although every enumerator below has one of that name as well:
// TimerRegion drives the DP_INTERNAL_TIMER report and covers the runtime's own regions too.
// Tying the benchmark builds to it would mean changing that report to change what can be
// measured.
//
// The enumerators keep the spelling of the callbacks instead of kCamelCase: profiler/rtlib/CMakeLists.txt
// names the benchmark runtime variants after them (DiscoPoP_RT_Only_<ENUMERATOR>) and passes them as
// DP_BENCHMARK_ONLY_CALLBACK, and the benchmark drivers use those names.
// NOLINTBEGIN(readability-identifier-naming)
enum class CallbackId {
  ALLOCA,
  CALL,
  DECL,
  DELETE,
  FUNC_ENTRY,
  FUNC_EXIT,
  INCR_TAKEN_BRANCH_COUNTER,
  LANDING_PAD,
  LOOP_ENTRY,
  LOOP_EXIT,
  LOOP_INCR,
  NEW,
  READ,
  REPORT_BB,
  REPORT_BB_PAIR,
  WRITE,
};
// NOLINTEND(readability-identifier-naming)

// The TimerRegion a callback is timed as: the region of the same name. The switch names every
// enumerator, so -Wswitch reports a callback without a region.
constexpr TimerRegion TimerRegionOf(CallbackId callback) {
  switch (callback) {
    case CallbackId::ALLOCA:
      return TimerRegion::kAlloca;
    case CallbackId::CALL:
      return TimerRegion::kCall;
    case CallbackId::DECL:
      return TimerRegion::kDecl;
    case CallbackId::DELETE:
      return TimerRegion::kDelete;
    case CallbackId::FUNC_ENTRY:
      return TimerRegion::kFuncEntry;
    case CallbackId::FUNC_EXIT:
      return TimerRegion::kFuncExit;
    case CallbackId::INCR_TAKEN_BRANCH_COUNTER:
      return TimerRegion::kIncrTakenBranchCounter;
    case CallbackId::LANDING_PAD:
      return TimerRegion::kLandingPad;
    case CallbackId::LOOP_ENTRY:
      return TimerRegion::kLoopEntry;
    case CallbackId::LOOP_EXIT:
      return TimerRegion::kLoopExit;
    case CallbackId::LOOP_INCR:
      return TimerRegion::kLoopIncr;
    case CallbackId::NEW:
      return TimerRegion::kNew;
    case CallbackId::READ:
      return TimerRegion::kRead;
    case CallbackId::REPORT_BB:
      return TimerRegion::kReportBb;
    case CallbackId::REPORT_BB_PAIR:
      return TimerRegion::kReportBbPair;
    case CallbackId::WRITE:
      return TimerRegion::kWrite;
  }
  return TimerRegion::kSizeDontUse;
}

// TimerRegionOf as a constant, so that a callback does not pay for the mapping at run time.
// (google-readability-casting mistakes the substituted enum template argument for a C-style cast.)
template <CallbackId Callback>
inline constexpr TimerRegion kTimerRegionOf = TimerRegionOf(Callback);  // NOLINT(google-readability-casting)

// Whether one callback carries out its own work, or returns as soon as it has been entered.
//
// A benchmark build -- and nothing else -- narrows this down. DP_BENCHMARK_EMPTY_CALLBACKS turns
// every body off, which leaves what an instrumented program pays for the added calls alone.
// DP_BENCHMARK_ONLY_CALLBACK=<enumerator> turns exactly one back on, which attributes the rest of
// the cost to the one callback it names. See benchmark/injected_functions and
// benchmark/pass_overhead.
//
// Deliberately a constant rather than a flag: the body has to be gone from the generated code,
// not skipped over at runtime, or the measurement would include the branch that skips it.
constexpr bool CallbackBodyEnabled([[maybe_unused]] CallbackId callback) noexcept {
#if defined(DP_BENCHMARK_ONLY_CALLBACK)
  return callback == CallbackId::DP_BENCHMARK_ONLY_CALLBACK;
#elif defined(DP_BENCHMARK_EMPTY_CALLBACKS)
  return false;
#else
  return true;
#endif
}

// A region of the runtime that is announced in the verbose build and measured in the timing
// build, and that is neither a callback nor takes a lock. Used for the individual output steps
// of __dp_finalize, which run with the lock already held.
//
// Which of the two members exists depends on DP_RTLIB_VERBOSE and DP_INTERNAL_TIMER. With
// neither, the class is empty and the object is gone after inlining.
template <std::size_t N>
class TimedSection {
 public:
  explicit TimedSection([[maybe_unused]] TimerRegion region, [[maybe_unused]] const char (&name)[N]) {
#ifdef DP_RTLIB_VERBOSE
    trace.emplace(name);
#endif
#ifdef DP_INTERNAL_TIMER
    timer.emplace(timers, region);
#endif
  }

  TimedSection(const TimedSection&) = delete;
  TimedSection& operator=(const TimedSection&) = delete;

 private:
  // Declared trace before timer and therefore destroyed the other way round, so the measurement
  // ends before the region reports that it has been left.
#ifdef DP_RTLIB_VERBOSE
  std::optional<DebugPrint<N>> trace;
#endif
#ifdef DP_INTERNAL_TIMER
  std::optional<Timer> timer;
#endif
};

// Everything an instrumented callback does before its own work: decide whether the runtime is
// running at all, take the pthread compatibility lock, trace the call and time it.
//
// Spelling that out per callback meant twelve lines in front of every one of them, nine of which
// were #ifdef noise; it also meant the three configurations were only ever exercised where
// someone had remembered to repeat the pattern correctly, which is how __dp_finalize came to
// announce itself as __dp_loop_exit and __dp_func_exit came to start its timer twice.
//
// In the default configuration -- none of the three options defined -- what is left is a bool and
// a comparison, which is what the hand written guard compiled to as well.
template <std::size_t N>
class CallbackScope {
 public:
  CallbackScope([[maybe_unused]] TimerRegion region, CallbackId callback, [[maybe_unused]] const char (&name)[N])
      : active_(CallbackBodyEnabled(callback) && ProfilingActive() && !inside_runtime), mark_(active_) {
    if (!active_) {
      // Deliberately before everything else: a callback that is about to return without doing
      // anything must not take the lock, announce itself or produce a timing sample.
      return;
    }
#ifdef DP_PTHREAD_COMPATIBILITY_MODE
    lock = std::unique_lock<std::mutex>(pthread_compatibility_mutex);
#endif
#ifdef DP_RTLIB_VERBOSE
    trace.emplace(name);
#endif
#ifdef DP_INTERNAL_TIMER
    timer.emplace(timers, region);
#endif
  }

  CallbackScope(const CallbackScope&) = delete;
  CallbackScope& operator=(const CallbackScope&) = delete;

  // Whether the callback may go on. Callbacks return early when this is false.
  explicit operator bool() const noexcept { return active_; }

  // For the callbacks that call back into instrumented code in the middle of their work and
  // therefore have to let go of the lock first. Without DP_PTHREAD_COMPATIBILITY_MODE both are
  // empty. Whatever is still held is released when the scope is destroyed, which the hand
  // written lock()/unlock() pairs did not manage.
  void Unlock() {
#ifdef DP_PTHREAD_COMPATIBILITY_MODE
    if (lock.owns_lock()) {
      lock.unlock();
    }
#endif
  }

  void Relock() {
#ifdef DP_PTHREAD_COMPATIBILITY_MODE
    if (!lock.owns_lock()) {
      lock.lock();
    }
#endif
  }

 private:
  // Declared lock, trace, timer and therefore destroyed in the opposite order, so the timer still
  // stops before the lock is released, exactly as the hand written sequence did; mark_ goes last.
  bool active_;
  // Marks the thread as inside the runtime (inside_runtime) from before the lock is taken until after it is released
  // and the timer and the trace are gone, as each of them may reach instrumented code. An active scope is never
  // nested in another one, so the thread was outside the runtime before. Not needed with DP_PRIVATE_RUNTIME_SYMBOLS:
  // then a callback reaches no instrumented code (see inside_runtime).
  struct InsideRuntimeMark {
    explicit InsideRuntimeMark(bool active) noexcept : active(active) {
      if (active) {
        inside_runtime = true;
      }
    }
    ~InsideRuntimeMark() {
      if (active) {
        inside_runtime = false;
      }
    }
    InsideRuntimeMark(const InsideRuntimeMark&) = delete;
    InsideRuntimeMark& operator=(const InsideRuntimeMark&) = delete;
    bool active;
  };
  struct NoMark {
    explicit NoMark(bool /*active*/) noexcept {}
  };
  [[no_unique_address]] std::conditional_t<DP_PRIVATE_RUNTIME_SYMBOLS, NoMark, InsideRuntimeMark> mark_;
#ifdef DP_PTHREAD_COMPATIBILITY_MODE
  std::unique_lock<std::mutex> lock;
#endif
#ifdef DP_RTLIB_VERBOSE
  std::optional<DebugPrint<N>> trace;
#endif
#ifdef DP_INTERNAL_TIMER
  std::optional<Timer> timer;
#endif
};

}  // namespace dp

// The preamble of an instrumented callback. `callback` is the bare CallbackId enumerator; the
// TimerRegion follows from it (kTimerRegionOf) -- so a callback cannot end up timed as one region
// and switched by another. The name the verbose build reports comes from __func__ and therefore cannot
// drift away from the function it belongs to either. Declares `dp_scope`, which callbacks that
// release the lock in the middle of their work address by that name.
#define DP_CALLBACK_SCOPE(callback)                                                                                \
  auto dp_scope =                                                                                                  \
      ::dp::CallbackScope(::dp::kTimerRegionOf<::dp::CallbackId::callback>, ::dp::CallbackId::callback, __func__); \
  if (!dp_scope) {                                                                                                 \
    return;                                                                                                        \
  }                                                                                                                \
  static_cast<void>(dp_scope)

// The preamble of an instrumented callback that neither takes the lock nor is traced or timed,
// and therefore has no CallbackScope to ask -- and, having no TimerRegion either, names only a
// CallbackId. It answers the same two questions: is the runtime running, and does this build
// execute this callback's body.
#define DP_CALLBACK_GUARD(callback)                                                                                 \
  if (!::dp::CallbackBodyEnabled(::dp::CallbackId::callback) || !::dp::ProfilingActive() || ::dp::inside_runtime) { \
    return;                                                                                                         \
  }                                                                                                                 \
  static_cast<void>(0)

// A traced and timed section that is not a callback: no state check, no lock. See TimedSection.
#define DP_TIMED_SECTION(region, name) \
  [[maybe_unused]] const auto dp_section = ::dp::TimedSection(TimerRegion::region, name)

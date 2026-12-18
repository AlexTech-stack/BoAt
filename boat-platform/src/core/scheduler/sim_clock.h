// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <atomic>
#include <cstdint>

namespace boat::core {

/* The simulation tick counter.
 *
 * Only TickScheduler writes it, under its tick_mutex_. It is read without that
 * lock from gRPC handlers (simulation state and watch, metrics, trace), which
 * is why the counter is atomic: those readers need a value that is not torn,
 * not one that is consistent with the rest of the tick pipeline. */
class SimClock {
 public:
  explicit SimClock(std::uint64_t seed = 0) : seed_(seed), tick_(0) {}

  void Step(std::uint64_t delta = 1) { tick_.fetch_add(delta, std::memory_order_release); }
  /* Rewind to tick 0, keeping the seed. Goes through TickScheduler::Reset(),
     which serialises this against the tick pipeline -- calling it directly
     while a simulation is ticking makes a tick in flight land on the fresh
     clock. */
  void Reset() { tick_.store(0, std::memory_order_release); }
  [[nodiscard]] std::uint64_t tick() const { return tick_.load(std::memory_order_acquire); }
  [[nodiscard]] std::uint64_t seed() const { return seed_; }

 private:
  std::uint64_t seed_;
  std::atomic<std::uint64_t> tick_;
};

}  // namespace boat::core

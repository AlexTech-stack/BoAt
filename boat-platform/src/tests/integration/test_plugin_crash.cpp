// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

/* Plugin crash attribution (issue #19), end to end: each case spawns a process
   that loads the crash_plugin fixture with the gateway's fatal-signal handler
   installed, lets it crash, and checks what it said before dying and how it
   died. Attribution, not containment -- every one of these processes still
   dies, which is the point the exit-status assertions make.

   Headless: no vcan, no hardware, no HIL. The boat_gateway cases run the real
   binary with no interfaces configured, on a free port, in a scratch
   directory. */

#include <catch2/catch_test_macros.hpp>

#include <signal.h>
#include <sys/wait.h>

#include <string>
#include <vector>

#include "support/child_process.h"

using boat::testing::Child;
using boat::testing::FreeTcpPort;
using boat::testing::ScratchDir;

#ifndef CRASH_PLUGIN_SO
#error "CRASH_PLUGIN_SO must point at the crash_plugin fixture"
#endif
#ifndef CRASH_HOST_BIN
#error "CRASH_HOST_BIN must point at boat_crash_host"
#endif

namespace {

const std::string kSo = CRASH_PLUGIN_SO;

struct Outcome {
  std::string output;
  int status = 0;
  bool timed_out = false;
};

Outcome RunHost(const std::string& config, const std::string& action) {
  Child child;
  REQUIRE(child.Spawn({CRASH_HOST_BIN, kSo, config, action}));
  child.ReadToEnd(60000);
  Outcome o;
  o.status = child.Wait(10000, &o.timed_out);
  o.output = child.output();
  return o;
}

void RequireDiedBy(const Outcome& o, int sig) {
  INFO("output:\n" << o.output);
  REQUIRE_FALSE(o.timed_out);
  REQUIRE_FALSE((WIFEXITED(o.status) && WEXITSTATUS(o.status) == 0));
  if (!BOAT_UNDER_SANITIZER) {
    // Chained and re-raised: the process dies by the original signal, so
    // exit status and core dumps are what they were before attribution.
    REQUIRE(WIFSIGNALED(o.status));
    REQUIRE(WTERMSIG(o.status) == sig);
  }
}

bool Has(const Outcome& o, const std::string& s) { return o.output.find(s) != std::string::npos; }

std::string PluginLine(const std::string& key) {
  return "plugin '" + kSo + "' (key '" + key + "')";
}

}  // namespace

TEST_CASE("A segfault in on_tick is attributed to the plugin by its pc",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"segv_on_tick"})", "tick");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] FATAL: signal 11 (SIGSEGV)"));
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via=pc"));
  CHECK(Has(o, "thread was inside on_tick of " + PluginLine(kSo)));
  CHECK_FALSE(Has(o, "not attributed"));
  RequireDiedBy(o, SIGSEGV);
}

TEST_CASE("abort() in on_tick is attributed although its pc is in libc",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"abort_on_tick"})", "tick");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "(SIGABRT)"));
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via="));
  CHECK(Has(o, "faulting pc is outside the plugin"));
  CHECK(Has(o, "thread was inside on_tick of " + PluginLine(kSo)));
  RequireDiedBy(o, SIGABRT);
}

TEST_CASE("An exception escaping on_tick is attributed to the plugin",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"throw_on_tick"})", "tick");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "(SIGABRT)"));
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via="));
  CHECK(Has(o, "thread was inside on_tick of " + PluginLine(kSo)));
  RequireDiedBy(o, SIGABRT);
}

TEST_CASE("A crash inside initialize() is attributed to the plugin being loaded",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"abort_in_initialize"})", "load");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via="));
  CHECK(Has(o, "thread was inside load of " + PluginLine(kSo)));
  RequireDiedBy(o, SIGABRT);
}

TEST_CASE("A segfault in on_frame is attributed to the plugin",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"segv_on_frame"})", "frame");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via=pc"));
  CHECK(Has(o, "thread was inside on_frame of " + PluginLine(kSo)));
  RequireDiedBy(o, SIGSEGV);
}

TEST_CASE("A segfault on a plugin-owned thread is attributed by pc alone",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"segv_on_own_thread"})", "tick");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via=pc"));
  // The host never called into the plugin on that thread.
  CHECK_FALSE(Has(o, "thread was inside"));
  RequireDiedBy(o, SIGSEGV);
}

TEST_CASE("A fault in host code reached from a plugin callback names the plugin",
          "[integration][plugin_crash]") {
  // The plugin hands the host's frame publisher a garbage payload pointer:
  // the fault is in host code, with the plugin's on_tick on the stack.
  const auto o = RunHost(R"({"mode":"bad_publish_on_tick"})", "tick");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via="));
  CHECK_FALSE(Has(o, " via=pc"));
  CHECK(Has(o, "faulting pc is outside the plugin"));
  CHECK(Has(o, "thread was inside on_tick of " + PluginLine(kSo)));
  RequireDiedBy(o, SIGSEGV);
}

TEST_CASE("raise(SIGSEGV) from a plugin is attributed and still kills by SIGSEGV",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"raise_on_tick"})", "tick");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via="));
  CHECK(Has(o, "thread was inside on_tick of " + PluginLine(kSo)));
  RequireDiedBy(o, SIGSEGV);
}

TEST_CASE("A stack overflow in on_tick is attributed via the alternate stack",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"recurse_on_tick"})", "tick");
  INFO("output:\n" << o.output);
  if (!BOAT_UNDER_SANITIZER) {
    CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via=pc"));
  }
  RequireDiedBy(o, SIGSEGV);
}

TEST_CASE("The callback marker distinguishes instances sharing one .so",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"abort_on_tick","iface":"vcan7"})", "tick");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "thread was inside on_tick of " + PluginLine(kSo + "?iface=vcan7")));
  RequireDiedBy(o, SIGABRT);
}

TEST_CASE("A fault with no plugin involved is reported as unattributed",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"none"})", "host_segv");
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] FATAL: not attributed to any loaded plugin"));
  CHECK_FALSE(Has(o, " via="));
  CHECK_FALSE(Has(o, "thread was inside"));
  RequireDiedBy(o, SIGSEGV);
}

TEST_CASE("A plugin that does not crash leaves no FATAL output",
          "[integration][plugin_crash]") {
  const auto o = RunHost(R"({"mode":"none"})", "tick");
  INFO("output:\n" << o.output);
  REQUIRE_FALSE(o.timed_out);
  CHECK(Has(o, "[crash_host] completed"));
  CHECK_FALSE(Has(o, "FATAL"));
  REQUIRE(WIFEXITED(o.status));
  REQUIRE(WEXITSTATUS(o.status) == 0);
}

#ifdef BOAT_GATEWAY_BIN

namespace {

std::vector<std::string> GatewayEnv(const std::string& plugin_config, int port) {
  return {
      "BOAT_CAN_INTERFACES=",  // empty: no CAN interfaces (unset means vcan0)
      "BOAT_ETH_INTERFACES",
      "BOAT_NODE_PLUGINS=" + kSo + "?" + plugin_config,
      "BOAT_GRPC_PORT=" + std::to_string(port),
      // Inherited settings that would change or break the run.
      "BOAT_TLS_CERT", "BOAT_TLS_KEY", "BOAT_TLS_CLIENT_CA", "BOAT_CONFIG_DUMP",
      "BOAT_NODE_TICK_US", "BOAT_NODE_TICK_MS", "BOAT_TIME_SOURCE",
  };
}

}  // namespace

TEST_CASE("boat_gateway names the plugin that aborted it",
          "[integration][plugin_crash]") {
  ScratchDir dir;
  Child gateway;
  // ~5 s of 1 ms ticks: late enough that the gRPC server is up, so this is
  // the whole gateway going down -- server, clients and all -- not a
  // startup failure.
  REQUIRE(gateway.Spawn({BOAT_GATEWAY_BIN},
                        GatewayEnv(R"({"mode":"abort_on_tick","after_ticks":5000})",
                                   FreeTcpPort()),
                        dir.path));
  gateway.ReadToEnd(60000);  // inside the 120 s debug-preset ctest timeout
  Outcome o;
  o.status = gateway.Wait(10000, &o.timed_out);
  o.output = gateway.output();
  INFO("output:\n" << o.output);
  CHECK(Has(o, "[Gateway] Loaded plugin '" + kSo + "'"));
  CHECK(Has(o, "gRPC server listening"));
  CHECK(Has(o, "[Gateway] FATAL: " + PluginLine(kSo) + " via="));
  CHECK(Has(o, "thread was inside on_tick of " + PluginLine(kSo)));
  RequireDiedBy(o, SIGABRT);
}

TEST_CASE("boat_gateway still shuts down cleanly on SIGTERM",
          "[integration][plugin_crash]") {
  ScratchDir dir;
  Child gateway;
  REQUIRE(gateway.Spawn({BOAT_GATEWAY_BIN},
                        GatewayEnv(R"({"mode":"none"})", FreeTcpPort()), dir.path));
  const bool listening = gateway.ReadUntil("gRPC server listening", 60000);
  INFO("output:\n" << gateway.output());
  REQUIRE(listening);
  gateway.Signal(SIGTERM);
  gateway.ReadToEnd(30000);
  bool timed_out = false;
  const int status = gateway.Wait(10000, &timed_out);
  INFO("output:\n" << gateway.output());
  REQUIRE_FALSE(timed_out);
  CHECK(gateway.output().find("FATAL") == std::string::npos);
  if (!BOAT_UNDER_SANITIZER) {
    REQUIRE(WIFEXITED(status));
    REQUIRE(WEXITSTATUS(status) == 0);
  }
}

#endif  // BOAT_GATEWAY_BIN

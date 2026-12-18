// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

/* boat_gateway must stop when asked to, also with clients connected (#133). It
   used to wait for every stream to end, which a connected client never does,
   and kept ticking its plugins meanwhile. */

#include <catch2/catch_test_macros.hpp>

#include <signal.h>
#include <sys/wait.h>

#include <chrono>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <grpcpp/grpcpp.h>

#include "boat/v1/metrics.grpc.pb.h"
#include "support/child_process.h"

using boat::testing::Child;
using boat::testing::FreeTcpPort;
using boat::testing::ScratchDir;

namespace {

using Clock = std::chrono::steady_clock;

/* A gateway without interfaces, with one client reading a metrics stream. */
struct GatewayWithClient {
  ScratchDir dir;
  Child gateway;
  grpc::ClientContext context;
  std::unique_ptr<boat::v1::MetricsService::Stub> stub;
  std::unique_ptr<grpc::ClientReader<boat::v1::MetricPoint>> stream;
  std::thread reader;

  GatewayWithClient() {
    const std::string port = std::to_string(FreeTcpPort());
    REQUIRE(gateway.Spawn({BOAT_GATEWAY_BIN},
                          {"BOAT_CAN_INTERFACES=", "BOAT_ETH_INTERFACES", "BOAT_NODE_PLUGINS",
                           "BOAT_GRPC_PORT=" + port, "BOAT_TLS_CERT", "BOAT_TLS_KEY",
                           "BOAT_TLS_CLIENT_CA", "BOAT_CONFIG_DUMP"},
                          dir.path));
    REQUIRE(gateway.ReadUntil("gRPC server listening", 60000));
    stub = boat::v1::MetricsService::NewStub(
        grpc::CreateChannel("127.0.0.1:" + port, grpc::InsecureChannelCredentials()));
    stream = stub->StreamMetrics(&context, {});
    boat::v1::MetricPoint point;
    REQUIRE(stream->Read(&point));  // the stream is established
    reader = std::thread([this] {
      boat::v1::MetricPoint next;
      while (stream->Read(&next)) {
      }
    });
  }

  ~GatewayWithClient() {
    context.TryCancel();
    if (reader.joinable()) reader.join();
  }

  int WaitForExit() {
    gateway.ReadToEnd(20000);
    bool timed_out = false;
    const int status = gateway.Wait(1000, &timed_out);
    INFO("output:\n" << gateway.output());
    REQUIRE_FALSE(timed_out);
    return status;
  }
};

}  // namespace

TEST_CASE("boat_gateway stops within 5 s while a client is streaming", "[integration][shutdown]") {
  for (const int sig : {SIGTERM, SIGINT}) {
    GatewayWithClient run;
    const auto start = Clock::now();
    run.gateway.Signal(sig);
    const int status = run.WaitForExit();
    INFO("signal " << sig << ", output:\n" << run.gateway.output());
    const auto duration = Clock::now() - start;
    CHECK(run.gateway.output().find("Shutting down") != std::string::npos);
    if (!BOAT_UNDER_SANITIZER) {
      CHECK(duration < std::chrono::seconds(5));
      REQUIRE(WIFEXITED(status));
      CHECK(WEXITSTATUS(status) == 0);
    }
  }
}

TEST_CASE("A second Ctrl+C ends boat_gateway at once", "[integration][shutdown]") {
  GatewayWithClient run;
  run.gateway.Signal(SIGINT);
  REQUIRE(run.gateway.ReadUntil("Shutting down", 5000));
  const auto start = Clock::now();
  run.gateway.Signal(SIGINT);
  const int status = run.WaitForExit();
  // TSan sleeps for atexit_sleep_ms (default 1 s) inside _exit() itself, so
  // the time says nothing there. The exit code still proves which path ran:
  // a normal shutdown exits 0.
  if (!BOAT_UNDER_SANITIZER) {
    CHECK(Clock::now() - start < std::chrono::seconds(1));
  }
  REQUIRE(WIFEXITED(status));
  CHECK(WEXITSTATUS(status) == 128 + SIGINT);
}

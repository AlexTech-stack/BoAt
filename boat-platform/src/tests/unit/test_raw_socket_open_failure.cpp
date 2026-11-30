// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

// A raw: Ethernet interface that fails to open must say *why* in a form the
// user can act on -- the old message ("check permissions / interface name")
// never named CAP_NET_RAW or setcap, and a rebuild silently drops the cap.

#include <catch2/catch_test_macros.hpp>

#include <cerrno>
#include <string>

#include "ethernet/raw_socket_ethernet_driver.h"

using boat::hil::DescribeRawOpenFailure;
using boat::hil::RawSocketEthernetDriver;

static bool Contains(const std::string& s, const std::string& needle) {
  return s.find(needle) != std::string::npos;
}

TEST_CASE("Raw Ethernet EPERM names CAP_NET_RAW and the setcap command",
          "[ethernet][raw]") {
  const std::string msg = DescribeRawOpenFailure("veth0", EPERM, "/opt/boat/boat_gateway");
  CHECK(Contains(msg, "'veth0'"));
  CHECK(Contains(msg, "CAP_NET_RAW"));
  CHECK(Contains(msg, "sudo setcap cap_net_raw+ep /opt/boat/boat_gateway"));
  CHECK(Contains(msg, "rebuilding"));
  CHECK(Contains(msg, "--target setcap"));

  // EACCES is treated the same way.
  CHECK(Contains(DescribeRawOpenFailure("veth0", EACCES, "/x"), "CAP_NET_RAW"));
}

TEST_CASE("Raw Ethernet failure message without a binary path stays path-free",
          "[ethernet][raw]") {
  // The effective config gets this form: it must not carry a host-specific path.
  const std::string msg = DescribeRawOpenFailure("veth0", EPERM, "");
  CHECK(Contains(msg, "sudo setcap cap_net_raw+ep <gateway binary>"));
}

TEST_CASE("Raw Ethernet ENODEV and other errors are described", "[ethernet][raw]") {
  const std::string nodev = DescribeRawOpenFailure("nosuch0", ENODEV, "/x");
  CHECK(Contains(nodev, "does not exist"));
  CHECK_FALSE(Contains(nodev, "CAP_NET_RAW"));

  const std::string other = DescribeRawOpenFailure("eth0", EBUSY, "/x");
  CHECK(Contains(other, "failed to open"));
  CHECK_FALSE(Contains(other, "CAP_NET_RAW"));

  CHECK(Contains(DescribeRawOpenFailure("eth0", 0, "/x"), "unknown error"));
}

TEST_CASE("Raw Ethernet Open() failure records a non-zero errno", "[ethernet][raw]") {
  // Without CAP_NET_RAW socket() fails with EPERM; with it, the bogus name
  // fails SIOCGIFINDEX with ENODEV. Either way Open() fails and says why.
  RawSocketEthernetDriver driver("boat_nosuch_if");
  CHECK(driver.open_errno() == 0);
  REQUIRE_FALSE(driver.Open());
  const int err = driver.open_errno();
  CHECK((err == EPERM || err == EACCES || err == ENODEV));
}

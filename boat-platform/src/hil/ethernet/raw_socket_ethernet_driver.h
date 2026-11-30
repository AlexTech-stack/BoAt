// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <atomic>
#include <string>

#include "ethernet/ethernet_frame.h"

namespace boat::hil {

/* Physical Ethernet driver using AF_PACKET / SOCK_RAW (Linux only).
 *
 * Binds to a named network interface (e.g. "eth0") and captures all frames
 * regardless of ethertype.  Outgoing frames are suppressed via
 * PACKET_IGNORE_OUTGOING so the registry's direct DispatchRx path handles
 * loopback to gRPC subscribers — matching the same design used by
 * VirtualEthernetDriver and SocketCanDriver.
 *
 * Requires CAP_NET_RAW or running as root.
 */
class RawSocketEthernetDriver : public IEthernetDriver {
 public:
  explicit RawSocketEthernetDriver(std::string iface);

  bool Open()  override;
  void Close() override;
  bool ReadFrame(EthernetFrame& out)          override;
  bool WriteFrame(const EthernetFrame& frame) override;

  const std::string& iface() const { return iface_; }

  /* errno of the step that made the last Open() fail (0 if it never failed).
   * EPERM/EACCES from socket() means the process lacks CAP_NET_RAW. */
  int open_errno() const { return open_errno_; }

 private:
  std::string       iface_;
  int               sock_{-1};
  int               if_index_{-1};
  std::uint8_t      iface_mac_[6]{};
  bool              iface_mac_valid_{false};
  int               open_errno_{0};
  std::atomic<bool> open_{false};
};

/* One-line, actionable explanation of a failed Open(), for the gateway's
 * startup log. EPERM/EACCES names CAP_NET_RAW and the exact setcap command for
 * `exe_path` (the binary to grant it to; empty -> "<gateway binary>"), and
 * says that a rebuild drops the capability. ENODEV says the interface does not
 * exist. Anything else falls back to strerror(). */
std::string DescribeRawOpenFailure(const std::string& iface, int err,
                                   const std::string& exe_path);

}  // namespace boat::hil

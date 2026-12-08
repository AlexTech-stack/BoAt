// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

#include "frame_service_impl.h"

#include <algorithm>
#include <chrono>
#include <cstring>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "can_bus_registry.h"
#include "core/frame.h"
#include "ethernet_bus_registry.h"
#include "frame_sink.h"
#include "subscriber_queue.h"

namespace boat::gateway {
namespace {

/* ── Proto → core::Frame conversion ─────────────────────────────────── */

static boat::core::Frame ProtoToFrame(const boat::v1::Frame& pf) {
  using boat::core::Frame;

  std::string iface = pf.iface();
  std::vector<uint8_t> payload(pf.payload().begin(), pf.payload().end());

  switch (pf.bus_type()) {
    case boat::v1::Frame::CAN:
    case boat::v1::Frame::CANFD: {
      const auto& cm = pf.can();
      const bool is_rtr = (cm.flags() & boat::hil::kCanFlagRtr) != 0;
      return Frame::FromCan(std::move(iface), cm.can_id(),
                            static_cast<uint8_t>(cm.dlc()),
                            static_cast<uint8_t>(cm.flags()),
                            std::move(payload),
                            pf.bus_type() == boat::v1::Frame::CANFD,
                            /*preserve_dlc=*/is_rtr);
    }
    case boat::v1::Frame::ETHERNET: {
      const auto& em = pf.eth();
      // Zero-fill first: a short/missing MAC must not put stack bytes on the
      // wire (and dst_mac=zero is the documented "broadcast" request).
      uint8_t dm[6]{}, sm[6]{};
      std::memcpy(dm, em.dst_mac().data(), std::min(em.dst_mac().size(), 6UL));
      std::memcpy(sm, em.src_mac().data(), std::min(em.src_mac().size(), 6UL));
      const uint8_t* sip = em.src_ip().empty() ? nullptr
                            : reinterpret_cast<const uint8_t*>(em.src_ip().data());
      const uint8_t* dip = em.dst_ip().empty() ? nullptr
                            : reinterpret_cast<const uint8_t*>(em.dst_ip().data());
      return Frame::FromEthernet(std::move(iface), dm, sm,
                                 static_cast<uint16_t>(em.ethertype()),
                                 static_cast<uint16_t>(em.vlan_id()),
                                 sip, static_cast<uint8_t>(em.ip_version()), dip,
                                 std::move(payload));
    }
    case boat::v1::Frame::TCP: {
      const auto& tm = pf.tcp();
      const uint8_t* sip = tm.src_ip().empty() ? nullptr
                            : reinterpret_cast<const uint8_t*>(tm.src_ip().data());
      const uint8_t* dip = tm.dst_ip().empty() ? nullptr
                            : reinterpret_cast<const uint8_t*>(tm.dst_ip().data());
      return Frame::FromTcp(std::move(iface), sip,
                            static_cast<uint8_t>(tm.ip_version()), dip,
                            static_cast<uint16_t>(tm.src_port()),
                            static_cast<uint16_t>(tm.dst_port()),
                            tm.conn_id(), std::move(payload));
    }
    case boat::v1::Frame::PDU: {
      const auto& pm = pf.pdu();
      return Frame::FromPdu(std::move(iface), pm.pdu_id(), std::move(payload));
    }
    default:
      return Frame{};
  }
}

/* ── core::Frame → Proto conversion ─────────────────────────────────── */

static void FrameToProto(const boat::core::Frame& f, boat::v1::Frame* proto) {
  proto->set_bus_type(static_cast<boat::v1::Frame::BusType>(f.bus_type()));
  proto->set_iface(f.iface());
  proto->set_timestamp_ns(f.timestamp_ns());
  proto->set_payload(f.payload().data(), f.payload().size());

  switch (f.bus_type()) {
    case boat::core::Frame::BusType::kCan:
    case boat::core::Frame::BusType::kCanFd: {
      auto* cm = proto->mutable_can();
      cm->set_can_id(f.can_meta().can_id);
      cm->set_dlc(f.can_meta().dlc);
      cm->set_flags(f.can_meta().flags);
      break;
    }
    case boat::core::Frame::BusType::kEthernet: {
      auto* em = proto->mutable_eth();
      em->set_dst_mac(f.eth_meta().dst_mac, 6);
      em->set_src_mac(f.eth_meta().src_mac, 6);
      em->set_ethertype(f.eth_meta().ethertype);
      em->set_vlan_id(f.eth_meta().vlan_id);
      em->set_ip_version(f.eth_meta().ip_version);
      em->set_flags(f.eth_meta().flags);
      if (f.eth_meta().ip_version == 4) {
        em->set_src_ip(f.eth_meta().src_ip, 4);
        em->set_dst_ip(f.eth_meta().dst_ip, 4);
      } else if (f.eth_meta().ip_version == 6) {
        em->set_src_ip(f.eth_meta().src_ip, 16);
        em->set_dst_ip(f.eth_meta().dst_ip, 16);
      }
      break;
    }
    case boat::core::Frame::BusType::kTcp: {
      auto* tm = proto->mutable_tcp();
      tm->set_ip_version(f.tcp_meta().ip_version);
      tm->set_src_port(f.tcp_meta().src_port);
      tm->set_dst_port(f.tcp_meta().dst_port);
      tm->set_conn_id(f.tcp_meta().conn_id);
      if (f.tcp_meta().ip_version == 4) {
        tm->set_src_ip(f.tcp_meta().src_ip, 4);
        tm->set_dst_ip(f.tcp_meta().dst_ip, 4);
      } else if (f.tcp_meta().ip_version == 6) {
        tm->set_src_ip(f.tcp_meta().src_ip, 16);
        tm->set_dst_ip(f.tcp_meta().dst_ip, 16);
      }
      break;
    }
    case boat::core::Frame::BusType::kPdu: {
      auto* pm = proto->mutable_pdu();
      pm->set_pdu_id(f.pdu_meta().pdu_id);
      break;
    }
    default:
      break;
  }
}

/* ── Shared subscription plumbing ───────────────────────────────────── */

/* RX callbacks registered for the lifetime of one streaming RPC.
   Unsubscribes on destruction, so callbacks can never outlive the stream
   they write to. */
class FrameSubscription {
 public:
  FrameSubscription(GatewayContext& ctx,
                    const boat::v1::SubscribeFramesRequest& request,
                    std::function<void(const boat::v1::Frame&)> emit)
      : ctx_(ctx) {
    bool want_can = true;
    bool want_eth = true;
    if (!request.bus_types().empty()) {
      want_can = false;
      want_eth = false;
      for (auto bt : request.bus_types()) {
        if (bt == boat::v1::Frame::CAN || bt == boat::v1::Frame::CANFD) want_can = true;
        if (bt == boat::v1::Frame::ETHERNET) want_eth = true;
      }
    }

    // An empty filter means every interface, matching SubscribeFramesRequest.
    const std::string iface_filter = request.iface_filter();
    auto forward = [emit = std::move(emit), iface_filter](const boat::core::Frame& f) {
      if (!iface_filter.empty() && f.iface() != iface_filter) return;
      boat::v1::Frame proto;
      FrameToProto(f, &proto);
      emit(proto);
    };

    if (want_can) can_.push_back(ctx_.can_bus_registry.SubscribeFrame(forward));
    if (want_eth) eth_.push_back(ctx_.ethernet_bus_registry.SubscribeFrame(forward));
  }

  ~FrameSubscription() {
    for (auto id : can_) ctx_.can_bus_registry.UnsubscribeFrame(id);
    for (auto id : eth_) ctx_.ethernet_bus_registry.UnsubscribeFrame(id);
  }

  FrameSubscription(const FrameSubscription&)            = delete;
  FrameSubscription& operator=(const FrameSubscription&) = delete;

 private:
  GatewayContext& ctx_;
  std::vector<boat::hil::CanBusRegistry::RxCallbackId>      can_;
  std::vector<boat::hil::EthernetBusRegistry::RxCallbackId> eth_;
};

/* Transmit one client-supplied frame. Shared by SendFrame and StreamFrames so
   both apply identical interface validation and take the same FrameSink path. */
static grpc::Status PublishFrame(GatewayContext& ctx, const boat::v1::Frame& pf) {
  // Validate the wire shape before ProtoToFrame clamps anything. Otherwise a
  // CAN(FD) request whose DLC disagrees with its payload would silently become
  // a shorter frame, which is exactly the success-on-data-loss failure #75
  // is about.
  if (pf.bus_type() == boat::v1::Frame::CAN || pf.bus_type() == boat::v1::Frame::CANFD) {
    const auto& cm = pf.can();
    const bool is_fd = pf.bus_type() == boat::v1::Frame::CANFD;
    const bool is_rtr = (cm.flags() & boat::hil::kCanFlagRtr) != 0;
    const std::size_t payload_len = pf.payload().size();
    if (cm.dlc() > 64 || cm.can_id() > 0x1FFFFFFF) {
      return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT,
                          "CAN DLC must be 0..64 and CAN ID must fit 29 bits");
    }
    if (is_rtr) {
      if (is_fd || cm.dlc() > 8 || payload_len != 0) {
        return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT,
                            "RTR is classic-CAN-only, limited to DLC 8, and carries no payload");
      }
    } else {
      if (cm.dlc() != payload_len) {
        return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT,
                            "CAN DLC must equal the payload length");
      }
      if (!is_fd && payload_len > 8) {
        return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT,
                            "classic CAN payload cannot exceed 8 bytes; use CANFD");
      }
    }
  } else if (pf.bus_type() == boat::v1::Frame::ETHERNET) {
    const auto& em = pf.eth();
    const auto& sip = em.src_ip();
    const auto& dip = em.dst_ip();
    // Validate each supplied address on its own: the two sides are independent
    // metadata, and a caller that only knows the destination (the CLI's
    // --dst-ip, without a --src-ip) is legitimate. Requiring both together
    // rejected such a frame even though ProtoToFrame handles a missing side.
    const uint8_t version = em.ip_version();
    const auto valid_ip = [version](const std::string& ip) {
      if (ip.empty()) return true;
      return (version == 4 && ip.size() == 4) ||
             (version == 6 && ip.size() == 16);
    };
    if (!valid_ip(sip) || !valid_ip(dip)) {
      return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT,
                          "Ethernet IP fields must be 4 bytes for IPv4 or "
                          "16 bytes for IPv6, matching ip_version");
    }
  }

  auto frame = ProtoToFrame(pf);

  switch (frame.bus_type()) {
    case boat::core::Frame::BusType::kCan:
    case boat::core::Frame::BusType::kCanFd:
      if (frame.iface().empty() || !ctx.can_bus_registry.Has(frame.iface())) {
        return grpc::Status(grpc::NOT_FOUND, "CAN interface not found");
      }
      if (!ctx.frame_sink.Publish(frame)) {
        return grpc::Status(grpc::StatusCode::UNAVAILABLE,
                            "CAN transmit failed (driver rejected or timed out)");
      }
      return grpc::Status::OK;

    case boat::core::Frame::BusType::kEthernet: {
      if (frame.iface().empty() || !ctx.ethernet_bus_registry.Has(frame.iface())) {
        return grpc::Status(grpc::NOT_FOUND, "Ethernet interface not found");
      }
      if (!ctx.frame_sink.Publish(frame)) {
        return grpc::Status(grpc::StatusCode::UNAVAILABLE,
                            "Ethernet transmit failed (driver rejected or timed out)");
      }
      return grpc::Status::OK;
    }

    case boat::core::Frame::BusType::kPdu: {
      // PDU frames are not a wire bus — dispatch to the plugin frame bus so the
      // pdu_router plugin (if loaded) routes them onto their configured transport.
      BoatFrame abi{};
      frame.ToAbi(&abi);
      ctx.plugin_manager.DispatchFrame(abi);
      return grpc::Status::OK;
    }

    case boat::core::Frame::BusType::kTcp:
      // TCP is a stateful conversation, not a fire-and-forget frame: it is driven
      // through the TCP plugin's own connection API, not raw frame transmission.
      return grpc::Status(
          grpc::StatusCode::UNIMPLEMENTED,
          "TCP is connection-oriented; use the TCP plugin, not FrameService.SendFrame");

    default:
      return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT, "unknown bus type");
  }
}

}  // namespace

FrameServiceImpl::FrameServiceImpl(GatewayContext& ctx) : ctx_(ctx) {}

grpc::Status FrameServiceImpl::SendFrame(grpc::ServerContext*,
                                         const boat::v1::SendFrameRequest* request,
                                         boat::v1::SendFrameResponse* response) {
  // An unrecognised bus type has always been reported in-band as accepted=false
  // rather than as an RPC error; keep that contract for existing callers. Only
  // that case is masked: any other INVALID_ARGUMENT (malformed CAN shape or IP
  // metadata) now reaches the caller as an RPC error, so the CLI shows the
  // actual reason instead of a generic "unrecognized bus type or no handler".
  switch (request->frame().bus_type()) {
    case boat::v1::Frame::CAN:
    case boat::v1::Frame::CANFD:
    case boat::v1::Frame::ETHERNET:
    case boat::v1::Frame::TCP:
    case boat::v1::Frame::PDU:
      break;
    default:
      response->set_accepted(false);
      return grpc::Status::OK;
  }

  const grpc::Status status = PublishFrame(ctx_, request->frame());
  if (!status.ok()) return status;

  response->set_accepted(true);
  return grpc::Status::OK;
}

grpc::Status FrameServiceImpl::SubscribeFrames(
    grpc::ServerContext* context,
    const boat::v1::SubscribeFramesRequest* request,
    grpc::ServerWriter<boat::v1::Frame>* writer) {

  // An unknown interface fails rather than yielding an empty stream. Without
  // this a typo'd iface is indistinguishable from a quiet bus: the caller waits
  // out its timeout and reports "no frame" instead of "no such interface".
  // SendFrame already validates, so this also makes FrameService consistent
  // with itself.
  const std::string& iface_filter = request->iface_filter();
  if (!iface_filter.empty() && !ctx_.can_bus_registry.Has(iface_filter) &&
      !ctx_.ethernet_bus_registry.Has(iface_filter)) {
    return grpc::Status(grpc::StatusCode::NOT_FOUND,
                        "interface not registered: " + iface_filter);
  }

  /* Callbacks run on the bus-dispatch threads and only enqueue; this handler
     is the sole writer to `writer`. That is what makes teardown safe:
     UnsubscribeFrame does not wait for an in-flight callback (the registry
     snapshots its subscribers and invokes them after releasing the lock), so a
     callback writing through a stack local after this handler returned was a
     use-after-free -- see subscriber_queue.h. The queue is bounded; a client
     that cannot keep up loses the oldest frames and the count is exposed as
     grpc.frames.subscribe.dropped. */
  auto shared = MakeSubscriberQueue<boat::v1::Frame>(
      &ctx_.stream_drops, stream_metrics::kFramesSubscribe,
      ctx_.stream_queue_capacity);
  const auto close_queue = [shared] {
    std::lock_guard<std::mutex> lock(shared->mutex);
    shared->closed = true;
  };
  FrameSubscription subscription(ctx_, *request, [shared](const boat::v1::Frame& proto) {
    std::size_t dropped = 0;
    {
      std::lock_guard<std::mutex> lock(shared->mutex);
      if (shared->closed) return;
      dropped = shared->Push(proto);
    }
    shared->ReportDrop(dropped);
    shared->cv.notify_one();
  });

  while (!context->IsCancelled()) {
    std::deque<boat::v1::Frame> pending;
    {
      std::unique_lock<std::mutex> lock(shared->mutex);
      shared->cv.wait_for(lock, std::chrono::milliseconds(50),
                          [&shared] { return !shared->queue.empty(); });
      pending.swap(shared->queue);
    }
    for (const auto& frame : pending) {
      if (!writer->Write(frame)) {
        close_queue();
        return grpc::Status::OK;
      }
    }
  }

  close_queue();
  return grpc::Status::OK;
}

grpc::Status FrameServiceImpl::ListInterfaces(
    grpc::ServerContext*,
    const boat::v1::ListInterfacesRequest* request,
    boat::v1::ListInterfacesResponse* response) {

  bool want_can = true;
  bool want_eth = true;
  if (!request->bus_types().empty()) {
    want_can = false;
    want_eth = false;
    for (auto bt : request->bus_types()) {
      if (bt == boat::v1::Frame::CAN || bt == boat::v1::Frame::CANFD) want_can = true;
      if (bt == boat::v1::Frame::ETHERNET) want_eth = true;
    }
  }

  if (want_can) {
    for (const auto& iface : ctx_.can_bus_registry.Interfaces()) {
      const auto& info = ctx_.can_bus_registry.GetInterfaceInfo(iface);
      auto* proto = response->add_interfaces();
      proto->set_iface(iface);
      proto->set_bus_type(boat::v1::Frame::CAN);
      proto->set_driver(info.driver_name);
      proto->set_state(info.state);
      proto->set_fd_support(info.fd_support);
      proto->set_bitrate(info.bitrate);
    }
  }

  if (want_eth) {
    // Only the name: the Ethernet registry carries no driver/state/bitrate
    // metadata, which is why ListEthernetInterfacesResponse was a bare string
    // list. The bus_type field is what tells a caller the blanks are "not
    // applicable" rather than "unknown".
    for (const auto& iface : ctx_.ethernet_bus_registry.Interfaces()) {
      auto* proto = response->add_interfaces();
      proto->set_iface(iface);
      proto->set_bus_type(boat::v1::Frame::ETHERNET);
    }
  }

  return grpc::Status::OK;
}

grpc::Status FrameServiceImpl::StreamFrames(
    grpc::ServerContext* context,
    grpc::ServerReaderWriter<boat::v1::Frame, boat::v1::StreamFramesRequest>* stream) {

  auto shared = MakeSubscriberQueue<boat::v1::Frame>(
      &ctx_.stream_drops, stream_metrics::kFramesStream,
      ctx_.stream_queue_capacity);

  /* One dedicated writer thread owns every Write on this stream; the handler
     thread below blocks in Read. Writes must not come from the bus-dispatch
     threads: on teardown UnsubscribeFrame does not wait for an in-flight
     callback, so a dispatch-thread Write after this handler returned would use
     a dead stream. The writer drains the heap-owned queue and is joined before
     any return -- see subscriber_queue.h. */
  std::thread writer_thread([shared, stream, context] {
    while (!context->IsCancelled()) {
      std::deque<boat::v1::Frame> pending;
      {
        std::unique_lock<std::mutex> lock(shared->mutex);
        shared->cv.wait_for(lock, std::chrono::milliseconds(50), [&shared] {
          return !shared->queue.empty() || shared->closed;
        });
        if (shared->queue.empty() && shared->closed) break;
        pending.swap(shared->queue);
      }
      for (const auto& frame : pending) {
        if (!stream->Write(frame)) return;
      }
    }
  });
  struct WriterGuard {
    std::shared_ptr<SubscriberQueue<boat::v1::Frame>> queue;
    std::thread& thread;
    ~WriterGuard() {
      {
        std::lock_guard<std::mutex> lock(queue->mutex);
        queue->closed = true;
      }
      queue->cv.notify_all();
      if (thread.joinable()) thread.join();
    }
  } writer_guard{shared, writer_thread};

  auto emit = [shared](const boat::v1::Frame& proto) {
    std::size_t dropped = 0;
    {
      std::lock_guard<std::mutex> lock(shared->mutex);
      if (shared->closed) return;
      dropped = shared->Push(proto);
    }
    shared->ReportDrop(dropped);
    shared->cv.notify_one();
  };

  // Created on demand: a client that only pushes frames never subscribes, and
  // resubscribing replaces the previous registration.
  std::unique_ptr<FrameSubscription> subscription;

  boat::v1::StreamFramesRequest message;
  while (stream->Read(&message)) {
    switch (message.kind_case()) {
      case boat::v1::StreamFramesRequest::kSubscribe:
        subscription.reset();
        subscription =
            std::make_unique<FrameSubscription>(ctx_, message.subscribe(), emit);
        break;

      case boat::v1::StreamFramesRequest::kFrame: {
        const grpc::Status status = PublishFrame(ctx_, message.frame());
        if (!status.ok()) {
          // Fail the call rather than dropping: the target interface is fixed
          // for a bridge session, so this is a misconfiguration, and a silently
          // discarded frame on a vehicle bus is worse than a broken stream.
          return status;
        }
        break;
      }

      default:
        return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT,
                            "StreamFramesRequest must set subscribe or frame");
    }
  }

  // The client half-closed but may still be reading: keep the subscription alive
  // until the call is actually cancelled.
  while (!context->IsCancelled()) {
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
  }

  return grpc::Status::OK;
}

}  // namespace boat::gateway

// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

#include <atomic>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <memory>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <arpa/inet.h>
#include <linux/capability.h>
#include <netinet/in.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <grpc/impl/channel_arg_names.h>
#include <grpcpp/grpcpp.h>

#include "bus_service_impl.h"
#include "can_bus_registry.h"
#include "tick_authority.h"
#include "debug_service_impl.h"
#include "ethernet_bus_registry.h"
#include "frame_service_impl.h"
#include "rpc_audit_interceptor.h"
#include "rpc_audit_log.h"
#include "fault_service_impl.h"
#include "frame_sink.h"
#include "effective_config.h"
#include "gateway_context.h"
#include "hil/virtual/virtual_can_driver.h"
#include "hil/can/physical_can_driver.h"
#include "hil/ethernet/virtual_ethernet_driver.h"
#include "hil/ethernet/raw_socket_ethernet_driver.h"
#include "pdu/pdu_types.h"
#include "pdu/tick_timer.h"
#include "pdu_service_impl.h"
#include "can_tp_service_impl.h"
#include "node_plugin_service_impl.h"
#include "metrics_service_impl.h"
#include "plugin/crash_attribution.h"
#include "plugin/plugin_manager.h"
#include "plugin_service_impl.h"
#include "replay_engine/replay_engine.h"
#include "replay_service_impl.h"
#include "scenario/scenario_loader.h"
#include "scenario_service_impl.h"
#include "simulation/simulation_context.h"
#include "signal/signal_bus.h"
#include "signal_service_impl.h"
#include "simulation_service_impl.h"
#include "event_store/async_event_store.h"
#include "event_store/event_store.h"
#include "trace_store/trace_store.h"
#include "trace_service_impl.h"

namespace {
std::shared_ptr<grpc::Server> g_server;
std::atomic<bool> g_shutdown_requested{false};
std::atomic<bool> g_shutdown_started{false};
// How long running RPCs may take to finish after a shutdown request. Streams
// never finish by themselves, so with a connected client this is also how long
// the shutdown takes. Launcher and test harness send SIGKILL after 5 s.
constexpr std::chrono::seconds kShutdownGrace{2};
constexpr std::uint64_t kGatewayDeterminismSeed = 777;

std::array<std::uint8_t, 6> ReadInterfaceMac(const std::string& iface) {
  std::array<std::uint8_t, 6> mac{};
  std::ifstream f("/sys/class/net/" + iface + "/address");
  if (!f.is_open()) {
    mac[5] = 0x01;
    return mac;
  }
  std::string line;
  std::getline(f, line);
  if (line.size() < 17) {
    mac[5] = 0x01;
    return mac;
  }
  for (int i = 0; i < 6; ++i) {
    mac[i] = static_cast<std::uint8_t>(
        std::stoul(line.substr(i * 3, 2), nullptr, 16));
  }
  return mac;
}

std::string ReadFileOrEmpty(const std::string& path) {
  std::ifstream f(path, std::ios::binary);
  if (!f.is_open()) return {};
  std::ostringstream ss;
  ss << f.rdbuf();
  return ss.str();
}

/* Server credentials for the gRPC port.
 *
 * TLS is opt-in: set BOAT_TLS_CERT and BOAT_TLS_KEY to PEM paths to enable it.
 * With neither set the gateway keeps its historical plaintext behaviour, so
 * existing SDK, CLI and UI clients are unaffected until a deployment opts in.
 *
 * This is server-side TLS only — it encrypts the channel but authenticates
 * nobody. Any client that can reach the port can still transmit frames onto
 * whatever buses the gateway has open.
 *
 * Note gRPC verifies the certificate against the name the client dialled, so a
 * certificate for a gateway reached by address needs an IP SAN, not just a CN.
 */
std::shared_ptr<grpc::ServerCredentials> MakeServerCredentials(
    boat::gateway::EffectiveConfig* cfg) {
  const char* cert_path = std::getenv("BOAT_TLS_CERT");
  const char* key_path  = std::getenv("BOAT_TLS_KEY");

  if (cert_path == nullptr && key_path == nullptr) {
    if (cfg != nullptr) {
      // Worth stating positively in the artifact: "no TLS" is a security
      // property of the run, not an absence of configuration.
      cfg->warnings.push_back(
          "TLS not configured; gRPC is serving in the clear on all interfaces");
    }
    return grpc::InsecureServerCredentials();
  }
  if (cert_path == nullptr || key_path == nullptr) {
    std::fprintf(stderr,
                 "[tls] BOAT_TLS_CERT and BOAT_TLS_KEY must be set together; "
                 "refusing to start\n");
    std::exit(1);
  }

  if (cfg != nullptr) {
    cfg->tls_enabled = true;
    cfg->tls_cert_path = cert_path;
    cfg->tls_key_path = key_path;
  }
  const std::string cert = ReadFileOrEmpty(cert_path);
  const std::string key  = ReadFileOrEmpty(key_path);
  if (cert.empty() || key.empty()) {
    std::fprintf(stderr, "[tls] cannot read certificate '%s' or key '%s'\n",
                 cert_path, key_path);
    std::exit(1);
  }

  grpc::SslServerCredentialsOptions options;
  options.pem_key_cert_pairs.push_back({key, cert});

  // Optional client authentication: with a CA set, clients must present a
  // certificate it signed.
  if (const char* client_ca_path = std::getenv("BOAT_TLS_CLIENT_CA")) {
    const std::string client_ca = ReadFileOrEmpty(client_ca_path);
    if (client_ca.empty()) {
      std::fprintf(stderr, "[tls] cannot read client CA '%s'\n", client_ca_path);
      std::exit(1);
    }
    options.pem_root_certs = client_ca;
    options.client_certificate_request =
        GRPC_SSL_REQUEST_AND_REQUIRE_CLIENT_CERTIFICATE_AND_VERIFY;
    std::fprintf(stderr, "[tls] enabled with required client certificates\n");
    if (cfg != nullptr) {
      cfg->mtls_required = true;
      cfg->tls_client_ca_path = client_ca_path;
    }
  } else {
    std::fprintf(stderr, "[tls] enabled (server-side only, clients unauthenticated)\n");
  }

  return grpc::SslServerCredentials(options);
}

/* gRPC listen port. BOAT_GRPC_PORT overrides the historical fixed 50051, so
 * multiple gateway instances can coexist on one host (each on its own port) --
 * see backlog/gateway_backlog.md's "duplicate gateway on one port" item.
 * Invalid/out-of-range values fall back to the default rather than starting
 * on an unintended port silently. */
int ResolveGrpcPort(boat::gateway::EffectiveConfig* cfg) {
  constexpr int kDefaultPort = 50051;
  const char* env = std::getenv("BOAT_GRPC_PORT");
  if (env == nullptr || env[0] == '\0') return kDefaultPort;

  char* end = nullptr;
  const long parsed = std::strtol(env, &end, 10);
  if (end == env || *end != '\0' || parsed <= 0 || parsed > 65535) {
    std::fprintf(stderr,
                 "[Gateway] BOAT_GRPC_PORT='%s' is not a valid port (1-65535); "
                 "using default %d\n",
                 env, kDefaultPort);
    if (cfg != nullptr) {
      cfg->warnings.push_back(std::string("BOAT_GRPC_PORT='") + env +
                              "' is not a valid port (1-65535); used default");
    }
    return kDefaultPort;
  }
  return static_cast<int>(parsed);
}

/* Bounds the AsyncEventStore writer queue. A malformed value is reported and
 * falls back to the default instead of silently changing how much event
 * history survives a slow disk. */
void ResolveEventStoreOptions(boat::gateway::EffectiveConfig* cfg,
                              boat::store::AsyncEventStore::Options* options) {
  constexpr std::size_t kMaxQueueCapacity = 1'000'000;
  options->queue_capacity =
      static_cast<std::size_t>(boat::store::AsyncEventStore::Options{}.queue_capacity);
  if (cfg != nullptr) {
    cfg->event_store_queue_capacity = options->queue_capacity;
    cfg->event_store_queue_capacity_resolved_from = "default";
  }

  const char* env = std::getenv("BOAT_EVENT_STORE_QUEUE_CAPACITY");
  if (env == nullptr || env[0] == '\0') return;

  errno = 0;
  char* end = nullptr;
  const long long parsed = std::strtoll(env, &end, 10);
  if (errno != 0 || end == env || *end != '\0' || parsed <= 0 ||
      parsed > static_cast<long long>(kMaxQueueCapacity)) {
    std::fprintf(stderr,
                 "[Gateway] BOAT_EVENT_STORE_QUEUE_CAPACITY='%s' is not a "
                 "positive integer <= %zu; using default %zu\n",
                 env, kMaxQueueCapacity, options->queue_capacity);
    if (cfg != nullptr) {
      cfg->warnings.push_back(
          std::string("BOAT_EVENT_STORE_QUEUE_CAPACITY='") + env +
          "' is not a positive integer <= " +
          std::to_string(kMaxQueueCapacity) + "; used default");
    }
    return;
  }

  options->queue_capacity = static_cast<std::size_t>(parsed);
  if (cfg != nullptr) {
    cfg->event_store_queue_capacity = options->queue_capacity;
    cfg->event_store_queue_capacity_resolved_from =
        "BOAT_EVENT_STORE_QUEUE_CAPACITY";
  }
}

/* Refuses to start if something is already listening on `port`.
 *
 * gRPC's server sets SO_REUSEPORT, so AddListeningPort() alone would succeed
 * even with another gateway already bound to the same port -- both would
 * silently share it, and the kernel load-balances client connections between
 * two processes with entirely separate bus registries, plugin instances, and
 * simulation state (see backlog/gateway_backlog.md; this was an observed,
 * hard-to-diagnose bug, not a hypothetical). A plain bind() without
 * SO_REUSEPORT here fails with EADDRINUSE against *any* existing listener on
 * the port, REUSEPORT or not, so this reliably detects the conflict before
 * grpc::ServerBuilder ever gets a chance to silently succeed. There is an
 * unavoidable small TOCTOU race between this probe's close() and the real
 * AddListeningPort() below -- acceptable for the "leftover process from an
 * earlier session" case this guards against, not a security boundary.
 *
 * The probe socket sets SO_REUSEADDR (distinct from SO_REUSEPORT above --
 * this does *not* reopen the door to two live gateways silently sharing a
 * port). Without it, this probe's own bind() could fail against nothing more
 * than a lingering TIME_WAIT entry from a just-closed client connection to a
 * *previous* gateway on this same port -- observed on real hardware blocking
 * a same-port restart for up to ~60s (backlog/gateway_backlog.md) even
 * though nothing was actually listening. SO_REUSEADDR only relaxes the
 * TIME_WAIT case; a genuinely live listener on the port still fails this
 * bind() exactly as before. */
void RefuseIfPortInUse(int port) {
  const int probe_fd = socket(AF_INET, SOCK_STREAM, 0);
  if (probe_fd < 0) return;  // can't probe; let AddListeningPort() be the judge

  const int reuse = 1;
  setsockopt(probe_fd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));

  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = INADDR_ANY;
  addr.sin_port = htons(static_cast<std::uint16_t>(port));

  const bool bind_ok =
      bind(probe_fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0;
  close(probe_fd);

  if (!bind_ok) {
    std::fprintf(stderr,
                 "[Gateway] ERROR: port %d is already in use by another "
                 "process (possibly another boat_gateway) -- refusing to "
                 "start a second instance on the same port. Set "
                 "BOAT_GRPC_PORT to run a second instance alongside it, or "
                 "stop the existing process first.\n",
                 port);
    std::exit(1);
  }
}

void HandleSignal(int signal) {
  // Signal handlers may only call async-signal-safe functions.
  // grpc::Server::Shutdown() acquires internal Abseil mutexes and is not
  // signal-safe -- calling it directly here can land while the main thread
  // is inside Server::Wait() holding that same lock, which Abseil's
  // deadlock detector then aborts on. Just flip a flag; the actual
  // Shutdown()/Stop() calls happen on the dedicated watcher thread in
  // main() below.
  //
  // A second Ctrl+C exits at once. "Second" means after the watcher has seen
  // the first: a terminal and a parent process may both pass on the same one.
  if (signal == SIGINT && g_shutdown_started.load(std::memory_order_relaxed)) {
    _exit(128 + SIGINT);
  }
  g_shutdown_requested.store(true, std::memory_order_relaxed);
}

// Lets the user who started this gateway read /proc/<pid>/environ, which is
// where the Launcher Agent finds the configuration of a gateway it did not
// start (#136). A binary with file capabilities (cap_net_raw for `raw:`
// Ethernet) blocks that in two ways: the process is not dumpable, and the
// kernel compares the reader's capabilities with those of the main thread.
//
// Capabilities are per thread, and the main thread opens no sockets after
// startup. Only its set is dropped -- the raw capset syscall, unlike a libc
// wrapper, affects the calling thread alone. The gRPC, bus and tick threads
// keep theirs, so a plugin loaded later can still open a raw socket.
//
// Call this last, from the main thread: threads it creates afterwards would
// start without the capability.
void MakeReadableForOwnUser() {
  if (geteuid() == 0) return;
  __user_cap_header_struct header{};
  header.version = _LINUX_CAPABILITY_VERSION_3;
  __user_cap_data_struct none[_LINUX_CAPABILITY_U32S_3]{};
  if (syscall(SYS_capset, &header, none) != 0 ||
      prctl(PR_SET_DUMPABLE, 1) != 0) {
    std::fprintf(stderr,
                 "[Gateway] Launcher Agent may not see this gateway's "
                 "configuration: %s\n", std::strerror(errno));
  }
}
}  // namespace

int main() {
  // Resolved once, here, and never re-read from the environment afterwards:
  // every knob below records what it decided so the run can be reproduced
  // from an artifact instead of from whatever the operator remembers
  // exporting. Written out via BOAT_CONFIG_DUMP and served by
  // DebugService.GetEffectiveConfig.
  boat::gateway::EffectiveConfig effective_config;
#ifdef BOAT_VERSION
  effective_config.version = BOAT_VERSION;
#endif

  // Plugin crash attribution (issue #19), installed before any plugin can
  // load. Not containment: a crashing plugin still takes the gateway down,
  // but the gateway names it on stderr first instead of just dying.
  if (!boat::core::crash::InstallFatalSignalHandler()) {
    const char* w =
        "fatal-signal handler could not be installed; a plugin crash will not "
        "be attributed to the plugin that caused it";
    std::fprintf(stderr, "[Gateway] %s\n", w);
    effective_config.warnings.push_back(w);
  }
  effective_config.hil_enabled = [] {
    const char* v = std::getenv("BOAT_HIL_ENABLED");
    return v != nullptr && std::string(v) == "1";
  }();

  // The CAN drivers resolve this themselves in Open() (same helper), so the
  // artifact records exactly what they apply -- including "the kernel capped
  // it below the request", which lands in warnings via the driver's stderr.
  {
    std::string rcvbuf_warning;
    effective_config.can_rcvbuf_bytes =
        boat::hil::SocketCanDriver::RequestedRxBufBytes(&rcvbuf_warning);
    effective_config.can_rcvbuf_resolved_from =
        std::getenv("BOAT_CAN_RCVBUF") != nullptr ? "BOAT_CAN_RCVBUF" : "default";
    if (!rcvbuf_warning.empty()) {
      effective_config.warnings.push_back(rcvbuf_warning);
    }
  }

  boat::gateway::ResolveStreamQueueCapacity(&effective_config);
  boat::store::AsyncEventStore::Options event_store_options;
  ResolveEventStoreOptions(&effective_config, &event_store_options);

  boat::gateway::RpcAuditLog audit_log;
  // Gateway bootstrap uses a fixed seed so startup behavior is deterministic across environments.
  boat::core::SimulationContext sim(kGatewayDeterminismSeed);
  boat::core::SignalBus signal_bus;
  // The async wrapper keeps SQLite off the replay/tick thread. Its bounded
  // queue drops the oldest record when the writer falls behind, and is
  // drained on destruction; see docs/database/database-design.md.
  boat::store::AsyncEventStore event_store(
      std::make_unique<boat::store::SqliteEventStore>("boat_events.db"),
      event_store_options);
  boat::store::FlatFileTraceStore trace_store("boat_traces.db");
  boat::replay::ReplayController replay_controller(trace_store, event_store, sim.event_bus());
  boat::core::ScenarioLoader scenario_loader;

  // Build Ethernet bus registry from BOAT_ETH_INTERFACES (comma-separated).
  // Each entry may be:
  //   name                        → auto-assign multicast addr/port by index
  //   name:mcast_addr:port        → explicit e.g. "veth0:239.255.0.1:51000"
  boat::hil::EthernetBusRegistry eth_registry;
  {
    const char* env = std::getenv("BOAT_ETH_INTERFACES");
    if (env != nullptr) {
      std::istringstream ss(env);
      std::string entry;
      std::size_t index = 0;
      while (std::getline(ss, entry, ',')) {
        if (entry.empty()) continue;
        // Parse "name" or "name:mcast_addr:port"
        // "raw:<ifname>" → physical NIC via AF_PACKET; else virtual multicast.
        if (entry.rfind("raw:", 0) == 0) {
          const std::string name = entry.substr(4);
          auto driver = std::make_unique<boat::hil::RawSocketEthernetDriver>(name);
          // Open here rather than inside Add(): on failure Add() destroys the
          // driver, and with it the errno that says *why* (usually a missing
          // CAP_NET_RAW). Open() is idempotent, so Add() then sees it open.
          const bool driver_open = driver->Open();
          const int open_err = driver->open_errno();
          const bool opened = driver_open && eth_registry.Add(name, std::move(driver));
          effective_config.eth_interfaces.push_back(entry);
          effective_config.eth_interfaces_opened.push_back(opened);
          if (!opened) {
            // stderr names this binary's real path so the setcap line can be
            // pasted as is; the effective config gets the path-free form,
            // because that document must be byte-identical across hosts.
            char exe_buf[4096] = {};
            const ssize_t exe_len = ::readlink("/proc/self/exe", exe_buf, sizeof(exe_buf) - 1);
            const std::string exe = exe_len > 0 ? std::string(exe_buf, exe_len) : std::string();
            std::fprintf(stderr, "[Gateway] ERROR: %s\n",
                         boat::hil::DescribeRawOpenFailure(name, open_err, exe).c_str());
            effective_config.warnings.push_back(
                boat::hil::DescribeRawOpenFailure(name, open_err, ""));
          } else {
            std::fprintf(stderr, "[Gateway] Registered raw Ethernet interface '%s'\n",
                         name.c_str());
          }
        } else {
          std::istringstream es(entry);
          std::string name, mcast, port_str;
          std::getline(es, name, ':');
          std::getline(es, mcast, ':');
          std::getline(es, port_str);
          bool opened = false;
          if (mcast.empty() || port_str.empty()) {
            auto driver = boat::hil::VirtualEthernetDriver::FromIndex(name, index);
            opened = eth_registry.Add(name, std::move(driver));
          } else {
            // stoul() here used to be unguarded, so BOAT_ETH_INTERFACES with a
            // non-numeric port threw std::invalid_argument straight out of
            // main() -- the gateway died with an unhandled exception and no
            // hint which variable was at fault.
            char* end = nullptr;
            const unsigned long port = std::strtoul(port_str.c_str(), &end, 10);
            if (end == port_str.c_str() || *end != '\0' || port == 0 || port > 65535) {
              std::fprintf(stderr,
                           "[Gateway] BOAT_ETH_INTERFACES entry '%s' has an invalid "
                           "port '%s' (1-65535); skipped\n",
                           entry.c_str(), port_str.c_str());
              effective_config.warnings.push_back(
                  "BOAT_ETH_INTERFACES entry '" + entry + "' has an invalid port '" +
                  port_str + "' (1-65535); skipped");
              effective_config.eth_interfaces.push_back(entry);
              effective_config.eth_interfaces_opened.push_back(false);
              ++index;
              continue;
            }
            auto driver = std::make_unique<boat::hil::VirtualEthernetDriver>(
                name, mcast, static_cast<std::uint16_t>(port));
            opened = eth_registry.Add(name, std::move(driver));
          }
          effective_config.eth_interfaces.push_back(entry);
          effective_config.eth_interfaces_opened.push_back(opened);
          if (!opened) {
            effective_config.warnings.push_back("Ethernet interface '" + entry +
                                                "' failed to open");
          }
        }
        ++index;
      }
    }
  }

  // Build CAN bus registry from BOAT_CAN_INTERFACES (comma-separated, default "vcan0").
  // Interfaces named "vcan*" use VirtualCanDriver; all others use PhysicalCanDriver
  // (which reads sysfs for driver metadata and works with any SocketCAN-compatible
  // hardware, including PEAK PCAN, Kvaser, gs_usb, etc.).
  boat::hil::CanBusRegistry can_registry;
  {
    const char* env = std::getenv("BOAT_CAN_INTERFACES");
    const std::string ifaces_str = env ? env : "vcan0";
    std::istringstream ss(ifaces_str);
    std::string iface;
    while (std::getline(ss, iface, ',')) {
      if (iface.empty()) continue;

      std::shared_ptr<boat::hil::IHalDriver> driver;
      if (iface.size() >= 4 && iface.compare(0, 4, "vcan") == 0) {
        driver = std::make_shared<boat::hil::VirtualCanDriver>(iface);
      } else {
        driver = std::make_shared<boat::hil::PhysicalCanDriver>(iface);
      }

      // Capture info before driver is moved into the registry.
      auto info = driver->GetInfo();
      effective_config.can_interfaces.push_back(iface);
      const bool can_opened = can_registry.Add(iface, std::move(driver), sim.event_bus());
      effective_config.can_interfaces_opened.push_back(can_opened);
      if (!can_opened) {
        effective_config.warnings.push_back("CAN interface '" + iface +
                                            "' failed to open");
      }
      if (can_opened) {
        std::fprintf(stderr, "[Gateway] Registered CAN interface '%s' "
                     "(driver=%s, fd=%s, state=%s)\n",
                     iface.c_str(),
                     info.driver_name.c_str(),
                     info.fd_support ? "yes" : "no",
                     info.state.c_str());
      } else {
        std::fprintf(stderr, "[Gateway] Failed to open CAN interface '%s' "
                     "(check interface name / permissions)\n", iface.c_str());
      }
    }
  }

  // The single core frame -> wire sink.  Every producer (plugins, replay, gRPC
  // FrameService) transmits through this one path; the registries own loopback
  // tagging and RX dispatch.
  boat::gateway::FrameSink frame_sink(can_registry, eth_registry);

  // Node manager: loads permanent always-on plugins from BOAT_NODE_PLUGINS
  // (comma-separated .so paths). These are wired to the CAN/Ethernet bus at
  // startup and run independently of any simulation lifecycle.
  // The single tick authority. Declared before the plugin managers so their
  // time source can be wired before any plugin loads, and so it outlives the
  // phases it runs.
  boat::hil::TickAuthority tick_authority;
  const auto host_now_ns = [&tick_authority]() { return tick_authority.NowNs(); };

  boat::core::PluginManager node_manager;
  // v9: plugins read the host's clock rather than a system one, so a virtual
  // clock reaches them and nobody has to infer elapsed time from a tick count.
  node_manager.SetTimeSource(host_now_ns);
  sim.plugin_manager().SetTimeSource(host_now_ns);
  boat::hil::CanBusRegistry::RxCallbackId can_frame_sub_id = 0;
  boat::hil::EthernetBusRegistry::RxCallbackId eth_frame_sub_id = 0;
  {
    node_manager.SetBusPublisher([&signal_bus](const char* name, double value) {
      signal_bus.Publish(name, value);
    });

    // v8: node plugins transmit frames through the single core sink.
    node_manager.SetFramePublisher([&frame_sink](const BoatFrame& f) {
      frame_sink.Publish(boat::core::Frame::FromAbi(f));
    });

    // v8: Forward CAN/Eth frames to node plugins via unified dispatch.
    can_frame_sub_id = can_registry.SubscribeFrame([&node_manager](const boat::core::Frame& f) {
      BoatFrame abi{};
      f.ToAbi(&abi);
      node_manager.DispatchFrame(abi);
    });
    eth_frame_sub_id = eth_registry.SubscribeFrame([&node_manager](const boat::core::Frame& f) {
      BoatFrame abi{};
      f.ToAbi(&abi);
      node_manager.DispatchFrame(abi);
    });

    // Load node plugins from BOAT_NODE_PLUGINS env var.
    // Entries are separated by commas.  Each entry may optionally append a JSON
    // config with '?':
    //   ./can_tp.so?{"iface":"can0"},./tcp.so?{"mode":"server","port":8080}
    // The split is brace-aware so commas *inside* a {...} config do not split
    // an entry.
    {
      const char* nodes_env = std::getenv("BOAT_NODE_PLUGINS");
      if (nodes_env != nullptr) {
        std::vector<std::string> entries;
        std::string cur;
        int brace_depth = 0;
        for (const char* c = nodes_env; *c != '\0'; ++c) {
          if (*c == '{') ++brace_depth;
          else if (*c == '}') { if (brace_depth > 0) --brace_depth; }
          if (*c == ',' && brace_depth == 0) {
            entries.push_back(cur);
            cur.clear();
          } else {
            cur.push_back(*c);
          }
        }
        entries.push_back(cur);

        for (const auto& entry : entries) {
          if (entry.empty()) continue;
          auto qpos = entry.find('?');
          std::string so_path  = entry.substr(0, qpos);
          std::string config   = (qpos != std::string::npos)
                                    ? entry.substr(qpos + 1) : "{}";
          boat::gateway::EffectiveConfig::PluginEntry record;
          record.so_path = so_path;
          record.config_json = config;
          try {
            node_manager.Load(so_path, config);
            record.loaded = true;
            std::fprintf(stderr, "[Gateway] Loaded plugin '%s'\n",
                         so_path.c_str());
          } catch (const std::exception& ex) {
            // Still only a warning, not fatal -- a gateway that refuses to
            // start because one optional plugin is missing is worse on a
            // bench. But the failure is now recorded in the artifact instead
            // of scrolling past on stderr.
            record.loaded = false;
            record.error = ex.what();
            std::fprintf(stderr, "[Gateway] Failed to load plugin '%s': %s\n",
                         so_path.c_str(), ex.what());
            effective_config.warnings.push_back("plugin '" + so_path +
                                                "' failed to load: " + ex.what());
          }
          effective_config.node_plugins.push_back(std::move(record));
        }
      }
    }
    }

  // One idempotent teardown used by the success path and by a failed start.
  // Order matters: quiesce producers, then tear down consumers. CAN RX threads
  // must be joined before node_manager is destroyed/drained, because their
  // callback dispatches into it; both registries must be stopped before their
  // frames' subscribers are removed.
  bool teardown_done = false;
  auto run_teardown = [&]() {
    if (teardown_done) return;
    teardown_done = true;
    sim.scheduler().Stop();
    tick_authority.Stop();
    can_registry.StopAll();
    eth_registry.StopAll();
    can_registry.UnsubscribeFrame(can_frame_sub_id);
    eth_registry.UnsubscribeFrame(eth_frame_sub_id);
    node_manager.ShutdownAll();
  };

  // Replay transmits each trace frame straight through the single core sink.
  // The registry's RX dispatch then delivers it to node plugins' on_frame
  // (tagged self-sent), so plugins still observe replayed traffic without a
  // dedicated forwarder plugin in the loop.
  replay_controller.SetEventForwarder(
      [&frame_sink](const boat::core::Frame& core_frame) {
        frame_sink.Publish(core_frame);
      });


  // Wire the PDU publisher so plugins (e.g. CanTp) can deliver reassembled
  // I-PDUs into the frame bus (handled by PduRouter plugin if loaded).
  node_manager.SetPduPublisher([&node_manager](const BoatPduFrame& f) {
    if (f.payload == nullptr) return;
    BoatFrame bf{};
    bf.bus_type = BOAT_BUS_PDU;
    bf.meta.pdu.pdu_id = f.pdu_id;
    bf.payload = const_cast<uint8_t*>(f.payload);
    bf.payload_len = f.payload_len;
    node_manager.DispatchFrame(bf);
  });

  // Start the tick authority for node plugins, the PDU transmission engine,
  // and replay delivery.
  // The tick interval sets the minimum achievable PDU cycle time.
  //   BOAT_NODE_TICK_MS=N   — set tick in ms (default 1)
  //   BOAT_NODE_TICK_US=N   — set tick in μs (overrides MS when set)
  //   Both use TimerfdTickTimer (Linux timerfd, absolute-time scheduling).
  {
    using namespace std::chrono_literals;
    std::chrono::nanoseconds tick_ns = 1ms;  // default

    // Both knobs used to fail silently: a typo'd BOAT_NODE_TICK_US left the
    // gateway at 1ms with nothing on stderr, so a bench could be pacing
    // hardware at 1000x the requested rate and look fine. Now a malformed
    // value is reported and recorded in the effective config.
    auto parse_tick = [&effective_config](const char* env_name, const char* raw,
                                          bool* ok) -> unsigned long {
      *ok = false;
      char* end = nullptr;
      const unsigned long val = std::strtoul(raw, &end, 10);
      if (end == raw || *end != '\0' || val == 0) {
        std::string w = std::string(env_name) + "='" + raw +
                        "' is not a positive integer; ignored";
        std::fprintf(stderr, "[Gateway] %s\n", w.c_str());
        effective_config.warnings.push_back(std::move(w));
        return 0;
      }
      *ok = true;
      return val;
    };

    const char* us_env = std::getenv("BOAT_NODE_TICK_US");
    const char* ms_env = std::getenv("BOAT_NODE_TICK_MS");
    if (us_env != nullptr && us_env[0] != '\0') {
      if (ms_env != nullptr && ms_env[0] != '\0') {
        effective_config.warnings.push_back(
            "BOAT_NODE_TICK_US and BOAT_NODE_TICK_MS both set; _US wins");
      }
      bool ok = false;
      const auto val = parse_tick("BOAT_NODE_TICK_US", us_env, &ok);
      if (ok) {
        tick_ns = std::chrono::microseconds(val);
        effective_config.tick_resolved_from = "BOAT_NODE_TICK_US";
      }
    } else if (ms_env != nullptr && ms_env[0] != '\0') {
      bool ok = false;
      const auto val = parse_tick("BOAT_NODE_TICK_MS", ms_env, &ok);
      if (ok) {
        tick_ns = std::chrono::milliseconds(val);
        effective_config.tick_resolved_from = "BOAT_NODE_TICK_MS";
      }
    }
    effective_config.tick_ns = static_cast<std::uint64_t>(tick_ns.count());

    // One tick authority drives everything that observes a tick, in a fixed
    // order: node plugins first, then replay delivery. That ordering is what
    // makes "which tick did this replayed frame land in" a property of the
    // trace rather than of whichever thread the host scheduler woke first.
    // Replay owns no clock of its own -- it is pumped from here.
    replay_controller.SetTickInterval(tick_ns);

    tick_authority.AddPhase("node_plugins", [&node_manager](std::uint64_t tick) {
      node_manager.TickAll(tick);
      // PduRouter plugin handles its own OnTick via PluginManager::TickAll
    });
    // Scenario-scoped plugins run the deterministic tick pipeline (reseed,
    // dispatch, plugin ticks, advance SimClock). A no-op unless a simulation
    // is running, which is the common case for a bare gateway.
    tick_authority.AddPhase("sim_plugins", [&sim](std::uint64_t) {
      sim.scheduler().TickIfRunning();
    });
    tick_authority.AddPhase("replay", [&replay_controller](std::uint64_t tick) {
      replay_controller.PumpDueRecords(tick);
    });

    // Still pinned to real time: a bare gateway must pace real hardware.
    // BOAT_TIME_SOURCE=virtual becomes meaningful now that both consumers
    // share this clock, but selecting it is a separate, deliberate step.
    tick_authority.Start(tick_ns, boat::hil::TimeSource::kRealTime);

    std::string phase_list;
    for (const auto& name : tick_authority.PhaseNames()) {
      if (!phase_list.empty()) phase_list += " -> ";
      phase_list += name;
      effective_config.tick_phases.push_back(name);
    }
    // The gateway passes kRealTime explicitly (a bare gateway paces real
    // hardware), so record that rather than echoing BOAT_TIME_SOURCE, which
    // does not reach this code path and would misdescribe the run.
    effective_config.time_source = "realtime";
    std::fprintf(stderr, "[Gateway] Tick authority: %lld us/tick, phases: %s\n",
                 static_cast<long long>(
                     std::chrono::duration_cast<std::chrono::microseconds>(tick_ns).count()),
                 phase_list.c_str());
  }

  boat::gateway::GatewayContext ctx{
      .sim = sim,
      .signal_bus = signal_bus,
      .scenario_loader = scenario_loader,
      .event_store = event_store,
      .trace_store = trace_store,
      .replay_controller = replay_controller,
      .can_bus_registry = can_registry,
      .ethernet_bus_registry = eth_registry,
      .plugin_manager = node_manager,
      .frame_sink = frame_sink,
      .audit_log = audit_log,
      .effective_config = effective_config,
      .stream_queue_capacity = effective_config.stream_queue_capacity,
  };

  boat::gateway::BusServiceImpl      bus_impl(audit_log, signal_bus,
                                              ctx.stream_drops, ctx.stream_queue_capacity);
  boat::gateway::SimulationServiceImpl simulation_impl(sim, can_registry, eth_registry);
  boat::gateway::SignalServiceImpl signal_impl(ctx);
  boat::gateway::ScenarioServiceImpl scenario_impl(ctx);
  boat::gateway::ReplayServiceImpl replay_impl(ctx);
  boat::gateway::PluginServiceImpl plugin_impl(ctx);
  boat::gateway::NodePluginServiceImpl node_plugin_impl(ctx);
  boat::gateway::MetricsServiceImpl metrics_impl(ctx);
  boat::gateway::TraceServiceImpl trace_impl(ctx);
  boat::gateway::FaultServiceImpl fault_impl(ctx);
  boat::gateway::PduServiceImpl pdu_impl(ctx);
  boat::gateway::CanTpServiceImpl can_tp_impl(ctx);
  boat::gateway::DebugServiceImpl debug_impl(audit_log, effective_config,
                                             ctx.stream_drops, ctx.stream_queue_capacity);
  boat::gateway::FrameServiceImpl frame_impl(ctx);

  const int grpc_port = ResolveGrpcPort(&effective_config);
  effective_config.grpc_port = grpc_port;
  RefuseIfPortInUse(grpc_port);

  grpc::ServerBuilder builder;
  int selected_port = 0;
  builder.AddListeningPort("0.0.0.0:" + std::to_string(grpc_port),
                           MakeServerCredentials(&effective_config),
                           &selected_port);

  // Keepalive policy for long-lived streams from mobile/remote clients.
  //
  // SubscribeFrames and StreamFrames stay open across quiet periods, and a
  // client on Wi-Fi or cellular needs frequent pings to keep NAT state alive.
  // The gRPC defaults are hostile to that: pings sent while no data flows must
  // be 5 minutes apart, and after 2 "strikes" the server sends GOAWAY. On an
  // idle bus that terminates the stream with UNAVAILABLE "too_many_pings",
  // which looks like a network fault but is self-inflicted.
  builder.AddChannelArgument(GRPC_ARG_KEEPALIVE_PERMIT_WITHOUT_CALLS, 1);
  builder.AddChannelArgument(GRPC_ARG_HTTP2_MIN_RECV_PING_INTERVAL_WITHOUT_DATA_MS,
                             10000);
  builder.AddChannelArgument(GRPC_ARG_HTTP2_MAX_PING_STRIKES, 0);

  // Register the audit interceptor — captures every RPC call automatically.
  std::vector<std::unique_ptr<grpc::experimental::ServerInterceptorFactoryInterface>>
      interceptors;
  interceptors.push_back(
      std::make_unique<boat::gateway::RpcAuditInterceptorFactory>(audit_log));
  builder.experimental().SetInterceptorCreators(std::move(interceptors));
  builder.RegisterService(&bus_impl);
  builder.RegisterService(&simulation_impl);
  builder.RegisterService(&signal_impl);
  builder.RegisterService(&scenario_impl);
  builder.RegisterService(&replay_impl);
  builder.RegisterService(&plugin_impl);
  builder.RegisterService(&node_plugin_impl);
  builder.RegisterService(&metrics_impl);
  builder.RegisterService(&trace_impl);
  builder.RegisterService(&fault_impl);
  builder.RegisterService(&pdu_impl);
  builder.RegisterService(&can_tp_impl);
  builder.RegisterService(&debug_impl);
  builder.RegisterService(&frame_impl);

  g_server = builder.BuildAndStart();
  if (!g_server || selected_port == 0) {
    std::fprintf(stderr,
                 "[Gateway] ERROR: failed to start gRPC server on 0.0.0.0:%d "
                 "(check TLS certificate/key PEM contents, port availability)\n",
                 grpc_port);
    run_teardown();
    return 1;
  }
  // Install the termination handlers before advertising readiness: a client
  // that signals the gateway as soon as it sees "listening" must not race the
  // handler installation and hit the default SIGTERM action.
  std::signal(SIGINT, HandleSignal);
  std::signal(SIGTERM, HandleSignal);
  std::fprintf(stderr, "[Gateway] gRPC server listening on 0.0.0.0:%d\n", selected_port);

  // Everything is resolved by here, so this is the point at which the run's
  // configuration becomes a fact worth recording.
  if (!effective_config.warnings.empty()) {
    std::fprintf(stderr, "[Gateway] %zu configuration warning(s):\n",
                 effective_config.warnings.size());
    for (const auto& w : effective_config.warnings) {
      std::fprintf(stderr, "[Gateway]   - %s\n", w.c_str());
    }
  }
  if (const char* dump_path = std::getenv("BOAT_CONFIG_DUMP")) {
    if (dump_path[0] != '\0') {
      const std::string json = effective_config.ToJson();
      std::FILE* f = std::fopen(dump_path, "wb");
      if (f == nullptr) {
        std::fprintf(stderr, "[Gateway] BOAT_CONFIG_DUMP: cannot write '%s'\n",
                     dump_path);
      } else {
        std::fwrite(json.data(), 1, json.size(), f);
        std::fclose(f);
        std::fprintf(stderr, "[Gateway] Effective config written to '%s'\n",
                     dump_path);
      }
    }
  }
  // Shutdown() must not be called from the signal handler itself (see
  // HandleSignal); this thread polls the flag it sets and performs the
  // actual shutdown from a normal thread context instead.
  //
  // Ticking stops first, so that nothing is sent periodically from here on.
  // Waiting for the clients first left a gateway that looked stopped but kept
  // driving the bus next to its replacement (#133). The rest of the teardown
  // has to wait: running RPCs still use the registries and plugins.
  std::thread shutdown_watcher([&sim, &tick_authority] {
    while (!g_shutdown_requested.load(std::memory_order_relaxed)) {
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    g_shutdown_started.store(true, std::memory_order_relaxed);
    std::fprintf(stderr, "[Gateway] Shutting down, client connections are closed within %lld s...\n",
                 static_cast<long long>(kShutdownGrace.count()));
    sim.scheduler().Stop();
    tick_authority.Stop();
    if (g_server) {
      g_server->Shutdown(std::chrono::system_clock::now() + kShutdownGrace);
    }
  });

  MakeReadableForOwnUser();
  if (g_server) {
    g_server->Wait();
  }
  g_shutdown_requested.store(true, std::memory_order_relaxed);
  shutdown_watcher.join();
  run_teardown();
  return 0;
}

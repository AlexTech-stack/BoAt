// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

/* Test-only plugin: records the metadata of every CAN/Ethernet frame it sees
   to a file. Used to prove that simulation-scoped plugins receive iface and
   SELF_SENT through the unified frame subscription (issue #70), rather than
   the stripped-down frames the old SimulationService rebuilt by hand.

   Config: {"out": "/tmp/frames.log", "buses": "can"}.
   ``buses`` selects what ``declared_buses()`` returns -- either a
   comma-separated string ("can", "eth", "can,eth") or a JSON array
   (["can"]). Default is both, which keeps the issue #70 integration test
   working unchanged. A CAN-only instance is what TC_Plugins_003 needs to
   prove pre-filtered dispatch (the default declares both).

   Optional publish mode (for TC_CAN_006): with ``publish_id`` set, the
   plugin also sends one CAN frame every ``publish_period_ticks`` (default
   100) on ``iface`` (default vcan0), using ``publish_payload`` (hex, default
   AABBCCDD). Its own frame comes back through on_frame tagged SELF_SENT, so
   one plugin can both publish and record the loopback flag:

     {"out":"/tmp/can_meta.log","buses":"can","iface":"vcan0",
      "publish_id":"0x123","publish_period_ticks":100,
      "publish_payload":"AABBCCDD"} */

#include <boat/plugin.h>

#include <cstdint>
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>

namespace {

struct MetaContext {
  std::string out;
  std::string declared = "[\"can\",\"eth\"]";
  std::string iface = "vcan0";
  std::vector<std::uint8_t> publish_payload{0xAA, 0xBB, 0xCC, 0xDD};
  std::uint32_t publish_id = 0;
  std::uint64_t publish_period_ticks = 0;  // 0 = publish mode disabled
  BoatFramePublishFn publish = nullptr;
  void* publish_ctx = nullptr;
};

MetaContext* Context(void* ctx) { return static_cast<MetaContext*>(ctx); }

std::string ConfigValue(const char* json, const char* key) {
  if (json == nullptr) return {};
  const std::string text(json);
  const std::string needle = std::string("\"") + key + "\"";
  const auto pos = text.find(needle);
  if (pos == std::string::npos) return {};
  auto start = text.find('"', pos + needle.size());
  if (start == std::string::npos) return {};
  ++start;
  const auto end = text.find('"', start);
  return end == std::string::npos ? std::string{} : text.substr(start, end - start);
}

/* Like ConfigValue, but also accepts an unquoted scalar (number), which is
   how e.g. "publish_period_ticks": 100 is normally written. */
std::string ConfigScalar(const char* json, const char* key) {
  if (json == nullptr) return {};
  const std::string text(json);
  const std::string needle = std::string("\"") + key + "\"";
  const auto pos = text.find(needle);
  if (pos == std::string::npos) return {};
  const auto colon = text.find(':', pos + needle.size());
  if (colon == std::string::npos) return {};
  const auto start = text.find_first_not_of(" \t\r\n", colon + 1);
  if (start == std::string::npos) return {};
  if (text[start] == '"') {
    const auto end = text.find('"', start + 1);
    return end == std::string::npos ? std::string{} : text.substr(start + 1, end - start - 1);
  }
  const auto end = text.find_first_of(",}", start);
  std::string value = text.substr(start, end == std::string::npos ? std::string::npos : end - start);
  const auto last = value.find_last_not_of(" \t\r\n");
  return last == std::string::npos ? std::string{} : value.substr(0, last + 1);
}

std::uint64_t ParseU64(const std::string& text, std::uint64_t fallback) {
  if (text.empty()) return fallback;
  try {
    return static_cast<std::uint64_t>(std::stoull(text, nullptr, 0));
  } catch (...) {
    return fallback;
  }
}

std::vector<std::uint8_t> ParseHex(const std::string& text) {
  std::vector<std::uint8_t> out;
  std::uint8_t hi = 0;
  bool have_hi = false;
  for (char c : text) {
    int value;
    if (c >= '0' && c <= '9') value = c - '0';
    else if (c >= 'a' && c <= 'f') value = c - 'a' + 10;
    else if (c >= 'A' && c <= 'F') value = c - 'A' + 10;
    else continue;
    if (!have_hi) {
      hi = static_cast<std::uint8_t>(value);
      have_hi = true;
    } else {
      out.push_back(static_cast<std::uint8_t>((hi << 4) | value));
      have_hi = false;
    }
  }
  return out;
}

/* Accept either "buses": "can,eth" or "buses": ["can","eth"] and turn it into
   the JSON array string declared_buses() expects. */
std::string ConfigBuses(const char* json) {
  if (json == nullptr) return {};
  const std::string text(json);
  const std::string key = "\"buses\"";
  const auto pos = text.find(key);
  if (pos == std::string::npos) return {};
  const auto colon = text.find(':', pos + key.size());
  if (colon == std::string::npos) return {};
  const auto value_start = text.find_first_not_of(" \t\r\n", colon + 1);
  if (value_start == std::string::npos) return {};
  std::string region;
  if (text[value_start] == '[') {
    const auto close = text.find(']', value_start);
    if (close == std::string::npos) return {};
    region = text.substr(value_start, close - value_start + 1);
  } else if (text[value_start] == '"') {
    const auto close = text.find('"', value_start + 1);
    if (close == std::string::npos) return {};
    region = text.substr(value_start, close - value_start + 1);
  } else {
    const auto end = text.find_first_of(",}", value_start);
    region = text.substr(value_start, end == std::string::npos ? std::string::npos : end - value_start);
  }

  const auto trim = [](std::string s) {
    const auto first = s.find_first_not_of(" \t\r\n");
    const auto last = s.find_last_not_of(" \t\r\n");
    return first == std::string::npos ? std::string{} : s.substr(first, last - first + 1);
  };

  std::vector<std::string> raw_tokens;
  std::size_t cursor = 0;
  while ((cursor = region.find('"', cursor)) != std::string::npos) {
    const auto close = region.find('"', cursor + 1);
    if (close == std::string::npos) break;
    raw_tokens.push_back(region.substr(cursor + 1, close - cursor - 1));
    cursor = close + 1;
  }

  std::vector<std::string> buses;
  for (const auto& token : raw_tokens) {
    std::size_t start = 0;
    while (start <= token.size()) {
      const auto comma = token.find(',', start);
      const std::string part = trim(token.substr(start, comma == std::string::npos ? std::string::npos : comma - start));
      if (!part.empty()) buses.push_back(part);
      if (comma == std::string::npos) break;
      start = comma + 1;
    }
  }
  if (buses.empty()) return {};

  std::string out = "[";
  for (std::size_t i = 0; i < buses.size(); ++i) {
    if (i != 0) out += ",";
    out += "\"" + buses[i] + "\"";
  }
  out += "]";
  return out;
}

int MetaInitialize(void* ctx, const char* config_json) {
  auto* c = Context(ctx);
  c->out = ConfigValue(config_json, "out");
  if (c->out.empty()) {
    std::fprintf(stderr,
                 "[frame_meta_plugin] initialize failed: config must include "
                 "\"out\":\"<path>\" (received: %s). Single-quote the whole "
                 "BOAT_NODE_PLUGINS value so the shell keeps the JSON quotes.\n",
                 config_json == nullptr ? "(null)" : config_json);
    return 1;
  }
  const std::string buses = ConfigBuses(config_json);
  if (!buses.empty()) c->declared = buses;
  const std::string iface = ConfigValue(config_json, "iface");
  if (!iface.empty()) c->iface = iface;
  const std::string publish_id = ConfigScalar(config_json, "publish_id");
  if (!publish_id.empty()) {
    c->publish_id = static_cast<std::uint32_t>(ParseU64(publish_id, 0));
    c->publish_period_ticks = ParseU64(ConfigScalar(config_json, "publish_period_ticks"), 100);
    if (c->publish_period_ticks == 0) c->publish_period_ticks = 1;
    const std::string payload = ConfigValue(config_json, "publish_payload");
    if (!payload.empty()) {
      const auto parsed = ParseHex(payload);
      if (!parsed.empty() && parsed.size() <= 8) c->publish_payload = parsed;
    }
  }
  std::ofstream probe(c->out, std::ios::trunc);
  if (!probe) {
    std::fprintf(stderr, "[frame_meta_plugin] cannot open '%s' for writing\n",
                 c->out.c_str());
    return 1;
  }
  probe.close();
  return 0;
}

void MetaTick(void* ctx, std::uint64_t tick) {
  auto* c = Context(ctx);
  if (c->publish == nullptr || c->publish_period_ticks == 0) return;
  if (tick == 0 || (tick % c->publish_period_ticks) != 0) return;
  const auto dlc = static_cast<std::uint8_t>(c->publish_payload.size());
  auto frame = BoatFrameOwner::Can(c->iface, c->publish_id, dlc, 0, c->publish_payload);
  c->publish(c->publish_ctx, frame.get());
}

void MetaShutdown(void*) {}

void MetaSetFramePublisher(void* ctx, BoatFramePublishFn fn, void* publisher_ctx) {
  auto* c = Context(ctx);
  c->publish = fn;
  c->publish_ctx = publisher_ctx;
}

void MetaOnFrame(void* ctx, const BoatFrame* f) {
  if (f == nullptr) return;
  auto* c = Context(ctx);
  std::ofstream out(c->out, std::ios::app);
  if (!out) return;
  const char* iface = f->iface == nullptr ? "" : f->iface;
  if (f->bus_type == BOAT_BUS_CAN || f->bus_type == BOAT_BUS_CANFD) {
    out << "can|" << iface << "|" << static_cast<unsigned>(f->meta.can.flags)
        << "|" << f->meta.can.can_id << "\n";
  } else if (f->bus_type == BOAT_BUS_ETHERNET) {
    out << "eth|" << iface << "|" << static_cast<unsigned>(f->meta.eth.flags)
        << "\n";
  }
}

const char* MetaDeclaredBuses(void* ctx) { return Context(ctx)->declared.c_str(); }

BoatPluginVTable gVTable = [] {
  BoatPluginVTable vt{};
  vt.initialize = MetaInitialize;
  vt.on_tick = MetaTick;
  vt.shutdown = MetaShutdown;
  vt.set_frame_publisher = MetaSetFramePublisher;
  vt.on_frame = MetaOnFrame;
  vt.declared_buses = MetaDeclaredBuses;
  return vt;
}();

}  // namespace

extern "C" BoatPlugin* boat_plugin_create() {
  auto* plugin = new BoatPlugin{};
  plugin->vtable = &gVTable;
  plugin->ctx = new MetaContext{};
  return plugin;
}

extern "C" void boat_plugin_destroy(BoatPlugin* plugin) {
  if (plugin == nullptr) return;
  delete static_cast<MetaContext*>(plugin->ctx);
  delete plugin;
}

extern "C" uint32_t boat_plugin_abi_version() { return BOAT_PLUGIN_ABI_VERSION; }

// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

#include "scenario_service_impl.h"

#include <algorithm>
#include <exception>
#include <string_view>
#include <variant>
#include <vector>

namespace boat::gateway {
namespace {
constexpr const char* kContentPrefix = "scenario.";
constexpr const char* kNamePrefix = "scenario_name.";

std::size_t ParseToken(const std::string& token) {
  if (token.empty()) {
    return 0;
  }
  return static_cast<std::size_t>(std::stoull(token));
}
}  // namespace

ScenarioServiceImpl::ScenarioServiceImpl(GatewayContext& ctx) : ctx_(ctx), config_store_("boat_config.db") {}

grpc::Status ScenarioServiceImpl::CreateScenario(grpc::ServerContext*, const boat::v1::CreateScenarioRequest* request,
                                                 boat::v1::ScenarioResponse* response) {
  if (request->scenario().content().empty()) {
    return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT, "scenario content must be non-empty");
  }
  // Never store a scenario that cannot be parsed, or that references a
  // signal/plugin that does not exist. Those used to be accepted here and
  // only surface at simulation start; validation is the same code path
  // `boat scenario validate` uses, so the diagnostics match.
  try {
    const boat::core::ScenarioDef scenario =
        boat::core::ScenarioLoader::LoadFromJson(request->scenario().content());
    const std::vector<std::string> issues = boat::core::ScenarioLoader::Validate(scenario);
    if (!issues.empty()) {
      std::string joined;
      for (const auto& issue : issues) {
        if (!joined.empty()) joined += "; ";
        joined += issue;
      }
      return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT, joined);
    }
  } catch (const std::exception& ex) {
    return grpc::Status(grpc::StatusCode::INVALID_ARGUMENT, ex.what());
  }
  {
    std::lock_guard<std::mutex> lock(store_mutex_);
    config_store_.Set(kNamePrefix + request->scenario().scenario_id(), request->scenario().name());
    config_store_.Set(kContentPrefix + request->scenario().scenario_id(), request->scenario().content());
  }
  *response->mutable_scenario() = request->scenario();
  return grpc::Status::OK;
}

std::optional<boat::v1::Scenario> ScenarioServiceImpl::Load(const std::string& scenario_id) {
  const auto content = config_store_.Get(kContentPrefix + scenario_id);
  if (!content.has_value() || !std::holds_alternative<std::string>(*content)) {
    return std::nullopt;
  }
  // Scenarios stored before 0.2.0 have no name entry.
  const auto name = config_store_.Get(kNamePrefix + scenario_id);
  boat::v1::Scenario scenario;
  scenario.set_scenario_id(scenario_id);
  scenario.set_name(name.has_value() && std::holds_alternative<std::string>(*name) ? std::get<std::string>(*name)
                                                                                   : scenario_id);
  scenario.set_content(std::get<std::string>(*content));
  return scenario;
}

grpc::Status ScenarioServiceImpl::GetScenario(grpc::ServerContext*, const boat::v1::GetScenarioRequest* request,
                                              boat::v1::ScenarioResponse* response) {
  std::lock_guard<std::mutex> lock(store_mutex_);
  const auto scenario = Load(request->scenario_id());
  if (!scenario.has_value()) {
    return grpc::Status(grpc::StatusCode::NOT_FOUND, "scenario not found");
  }
  *response->mutable_scenario() = *scenario;
  return grpc::Status::OK;
}

grpc::Status ScenarioServiceImpl::ListScenarios(grpc::ServerContext*, const boat::v1::ListScenariosRequest* request,
                                                boat::v1::ListScenariosResponse* response) {
  std::vector<boat::v1::Scenario> values;
  {
    std::lock_guard<std::mutex> lock(store_mutex_);
    for (const std::string& key : config_store_.Keys(kContentPrefix)) {
      if (const auto scenario = Load(key.substr(std::string_view(kContentPrefix).size()))) {
        values.push_back(*scenario);
      }
    }
  }
  const std::size_t offset = ParseToken(request->page().page_token());
  const std::size_t page_size = request->page().page_size() == 0 ? values.size() : request->page().page_size();
  const std::size_t end = std::min(values.size(), offset + page_size);
  for (std::size_t i = offset; i < end; ++i) {
    *response->add_scenarios() = values[i];
  }
  response->mutable_page()->set_total_size(static_cast<std::uint32_t>(values.size()));
  if (end < values.size()) {
    response->mutable_page()->set_next_page_token(std::to_string(end));
  }
  return grpc::Status::OK;
}

grpc::Status ScenarioServiceImpl::ValidateScenario(grpc::ServerContext*, const boat::v1::ValidateScenarioRequest* request,
                                                   boat::v1::ValidateScenarioResponse* response) {
  try {
    const boat::core::ScenarioDef scenario =
        boat::core::ScenarioLoader::LoadFromJson(request->content());
    for (const auto& issue : boat::core::ScenarioLoader::Validate(scenario)) {
      response->add_issues(issue);
    }
    response->set_valid(response->issues_size() == 0);
  } catch (const std::exception& ex) {
    response->set_valid(false);
    response->add_issues(ex.what());
  }
  return grpc::Status::OK;
}

grpc::Status ScenarioServiceImpl::DeleteScenario(grpc::ServerContext*, const boat::v1::DeleteScenarioRequest* request,
                                                 boat::v1::DeleteScenarioResponse* response) {
  std::lock_guard<std::mutex> lock(store_mutex_);
  config_store_.Erase(kNamePrefix + request->scenario_id());
  if (!config_store_.Erase(kContentPrefix + request->scenario_id())) {
    return grpc::Status(grpc::StatusCode::NOT_FOUND, "scenario not found");
  }
  response->set_deleted(true);
  return grpc::Status::OK;
}

}  // namespace boat::gateway

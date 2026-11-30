# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

add_executable(
  boat_gateway
  main.cpp
  bus_service_impl.cpp
  debug_service_impl.cpp
  pdu_service_impl.cpp
  can_tp_service_impl.cpp
  simulation_service_impl.cpp
  signal_service_impl.cpp
  scenario_service_impl.cpp
  replay_service_impl.cpp
  plugin_service_impl.cpp
  node_plugin_service_impl.cpp
  metrics_service_impl.cpp
  trace_service_impl.cpp
  fault_service_impl.cpp
  frame_service_impl.cpp
  frame_sink.cpp
  effective_config.cpp
)
target_include_directories(boat_gateway PRIVATE
  ${CMAKE_CURRENT_SOURCE_DIR}
  ${BOAT_PROTO_GENERATED_DIR}
  ${CMAKE_SOURCE_DIR}/src/hil
)
target_link_libraries(
  boat_gateway
  PRIVATE
    boat_core
    boat_hil
    boat_ipc
    boat_store
    boat_replay
    grpc++
    protobuf::libprotobuf
    spdlog::spdlog
)
target_compile_features(boat_gateway PRIVATE cxx_std_20)
# Stamped into the effective-config artifact so a committed run configuration
# says which gateway produced it.
target_compile_definitions(boat_gateway PRIVATE BOAT_VERSION="${PROJECT_VERSION}")

install(TARGETS boat_gateway RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})

# Opt-in: `cmake --build --preset <preset> --target setcap` grants CAP_NET_RAW
# to the freshly built gateway, which `raw:<iface>` entries in
# BOAT_ETH_INTERFACES need (veth pairs as well as physical NICs). File
# capabilities live on the inode, so every rebuild drops them -- rerun this
# after building. Deliberately not part of ALL: a normal build must never
# prompt for sudo. USES_TERMINAL lets sudo ask for a password under Ninja.
find_program(BOAT_SETCAP_EXECUTABLE setcap PATHS /usr/sbin /sbin)
find_program(BOAT_GETCAP_EXECUTABLE getcap PATHS /usr/sbin /sbin)
if(BOAT_SETCAP_EXECUTABLE)
  add_custom_target(setcap
    COMMAND sudo ${BOAT_SETCAP_EXECUTABLE} cap_net_raw+ep $<TARGET_FILE:boat_gateway>
    COMMAND ${BOAT_GETCAP_EXECUTABLE} $<TARGET_FILE:boat_gateway>
    DEPENDS boat_gateway
    USES_TERMINAL
    COMMENT "Granting CAP_NET_RAW to $<TARGET_FILE:boat_gateway> (sudo)"
    VERBATIM)
else()
  add_custom_target(setcap
    COMMAND ${CMAKE_COMMAND} -E echo
            "setcap not found -- install libcap2-bin (Debian/Ubuntu) or libcap (RHEL/Fedora)"
    COMMAND ${CMAKE_COMMAND} -E false
    VERBATIM)
endif()

# CPack ships from boat-platform/ and the runtime image's build context is
# boat-platform/, so the license texts are duplicated here (LICENSE already
# was). Keep these copies in sync with the repository root.
install(FILES
          ${CMAKE_SOURCE_DIR}/LICENSE
          ${CMAKE_SOURCE_DIR}/NOTICE
          ${CMAKE_SOURCE_DIR}/THIRD_PARTY_NOTICES.md
        DESTINATION ${CMAKE_INSTALL_DATAROOTDIR}/doc/boat-platform)

// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0

#pragma once

/* Helpers for tests that run a real process, such as boat_gateway. */

#include <catch2/catch_test_macros.hpp>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <string>
#include <thread>
#include <vector>

extern char** environ;

// Sanitizer runtimes install their own fatal-signal handlers, which ours chains
// to; they may _exit(1) rather than re-raise. What we print is asserted in
// every build, how the process died only in non-sanitizer builds.
#if defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_THREAD__)
#define BOAT_UNDER_SANITIZER 1
#endif
#if !defined(BOAT_UNDER_SANITIZER) && defined(__has_feature)
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#define BOAT_UNDER_SANITIZER 1
#endif
#endif
#ifndef BOAT_UNDER_SANITIZER
#define BOAT_UNDER_SANITIZER 0
#endif

namespace boat::testing {

/* A child process with stdout+stderr on one pipe. fork/exec rather than
   posix_spawn so the child can chdir (posix_spawn_file_actions_addchdir_np
   needs glibc 2.29; the portable build is 2.28). Everything the child needs
   is built before fork, so it only makes async-signal-safe calls. */
class Child {
 public:
  Child() = default;
  Child(const Child&) = delete;
  Child& operator=(const Child&) = delete;
  ~Child() {
    if (pid_ > 0 && !reaped_) {
      kill(pid_, SIGKILL);
      int status = 0;
      waitpid(pid_, &status, 0);
    }
    if (fd_ >= 0) close(fd_);
  }

  /* env_changes: "KEY=VALUE" sets, a bare "KEY" removes. */
  bool Spawn(const std::vector<std::string>& args,
             const std::vector<std::string>& env_changes = {},
             const std::string& cwd = "") {
    std::vector<std::string> env;
    const auto key_of = [](const std::string& s) { return s.substr(0, s.find('=')); };
    for (char** e = environ; *e != nullptr; ++e) {
      const std::string entry(*e);
      bool changed = false;
      for (const auto& c : env_changes) changed = changed || key_of(c) == key_of(entry);
      if (!changed) env.push_back(entry);
    }
    for (const auto& c : env_changes) {
      if (c.find('=') != std::string::npos) env.push_back(c);
    }
    std::vector<char*> argv;
    for (const auto& a : args) argv.push_back(const_cast<char*>(a.c_str()));
    argv.push_back(nullptr);
    std::vector<char*> envp;
    for (auto& e : env) envp.push_back(e.data());
    envp.push_back(nullptr);

    int fds[2];
    if (pipe(fds) != 0) return false;
    pid_ = fork();
    if (pid_ < 0) {
      close(fds[0]);
      close(fds[1]);
      return false;
    }
    if (pid_ == 0) {
      dup2(fds[1], STDOUT_FILENO);
      dup2(fds[1], STDERR_FILENO);
      close(fds[0]);
      close(fds[1]);
      if (!cwd.empty() && chdir(cwd.c_str()) != 0) _exit(126);
      execve(argv[0], argv.data(), envp.data());
      _exit(127);
    }
    close(fds[1]);
    fd_ = fds[0];
    return true;
  }

  /* Reads until `needle` has appeared (true), EOF, or the timeout (false). */
  bool ReadUntil(const std::string& needle, int timeout_ms) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    while (output_.find(needle) == std::string::npos) {
      if (!ReadSome(deadline)) return output_.find(needle) != std::string::npos;
    }
    return true;
  }

  /* Reads until EOF (true) or the timeout (false). */
  bool ReadToEnd(int timeout_ms) {
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    while (!eof_) {
      if (!ReadSome(deadline) && !eof_) return false;
    }
    return true;
  }

  /* waitpid with a timeout; SIGKILLs and reports timed_out on expiry. */
  int Wait(int timeout_ms, bool* timed_out) {
    *timed_out = false;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    int status = 0;
    while (true) {
      const pid_t r = waitpid(pid_, &status, WNOHANG);
      if (r == pid_) break;
      if (std::chrono::steady_clock::now() >= deadline) {
        *timed_out = true;
        kill(pid_, SIGKILL);
        waitpid(pid_, &status, 0);
        break;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    reaped_ = true;
    return status;
  }

  void Signal(int sig) const {
    if (pid_ > 0) kill(pid_, sig);
  }
  [[nodiscard]] const std::string& output() const { return output_; }

 private:
  bool ReadSome(std::chrono::steady_clock::time_point deadline) {
    if (eof_) return false;
    const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
        deadline - std::chrono::steady_clock::now()).count();
    if (remaining <= 0) return false;
    pollfd p{fd_, POLLIN, 0};
    const int pr = poll(&p, 1, static_cast<int>(remaining));
    if (pr < 0) return errno == EINTR;
    if (pr == 0) return false;
    char buf[4096];
    const ssize_t n = read(fd_, buf, sizeof(buf));
    if (n < 0) return errno == EINTR;
    if (n == 0) {
      eof_ = true;
      return false;
    }
    output_.append(buf, static_cast<std::size_t>(n));
    return true;
  }

  pid_t pid_ = -1;
  int fd_ = -1;
  bool eof_ = false;
  bool reaped_ = false;
  std::string output_;
};

inline int FreeTcpPort() {
  const int fd = socket(AF_INET, SOCK_STREAM, 0);
  REQUIRE(fd >= 0);
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  addr.sin_port = 0;
  REQUIRE(bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0);
  socklen_t len = sizeof(addr);
  REQUIRE(getsockname(fd, reinterpret_cast<sockaddr*>(&addr), &len) == 0);
  close(fd);
  return ntohs(addr.sin_port);
}

/* The gateway writes its SQLite stores into the working directory. */
struct ScratchDir {
  std::string path;
  ScratchDir() {
    char tmpl[] = "/tmp/boat_test_XXXXXX";
    const char* p = mkdtemp(tmpl);
    REQUIRE(p != nullptr);
    path = p;
  }
  ~ScratchDir() {
    std::error_code ec;
    std::filesystem::remove_all(path, ec);
  }
};

}  // namespace boat::testing

#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <llvm-c/Analysis.h>
#include <llvm-c/Core.h>
#include <llvm/IR/Module.h>
#include <string>
#include <unistd.h>

extern "C" bool sg_try_llvm(LLVMModuleRef, LLVMMemoryBufferRef *, char **, int,
                            int);
extern "C" char *sg_survey(LLVMModuleRef, int, int);

namespace {
// Stage next to rustc's destination so a failed write cannot publish a partial
// object. The pinned compiler runs several codegen workers concurrently.
bool publish(const char *path, LLVMMemoryBufferRef obj) {
  std::string tmp = std::string(path) + ".stogir.XXXXXX";
  int fd = mkstemp(tmp.data());
  if (fd < 0)
    return false;
  auto bytes = LLVMGetBufferStart(obj);
  size_t left = LLVMGetBufferSize(obj);
  while (left) {
    auto n = write(fd, bytes, left);
    if (n < 0 && errno == EINTR)
      continue;
    if (n <= 0)
      break;
    bytes += n;
    left -= n;
  }
  if (close(fd) == 0 && !left && rename(tmp.c_str(), path) == 0)
    return true;
  int error = errno;
  unlink(tmp.c_str());
  errno = error;
  return false;
}

bool record(const char *result, const char *path, double ms, size_t bytes,
            LLVMModuleRef module, const char *level, const char *reason) {
  auto p = getenv("SG_LOG");
  if (!p)
    return true;
  if (strpbrk(path, "\t\n\r")) {
    fprintf(stderr, "Stogir trace cannot represent this path: %s\n", path);
    return false;
  }
  std::string message = reason ? reason : "";
  for (auto &ch : message)
    if (ch == '\n' || ch == '\r' || ch == '\t')
      ch = ' ';
  auto log = fopen(p, "a");
  if (!log) {
    perror(p);
    return false;
  }
  int n =
      fprintf(log, "%s\t%s\t%.3f\t%zu\t%llu\t%s\t%s\n", result, path, ms, bytes,
              (unsigned long long)llvm::unwrap(module)->getInstructionCount(),
              level, message.c_str());
  if (fclose(log) != 0 || n < 0) {
    perror(p);
    return false;
  }
  return true;
}

// Append all that a declined module lacks, not only what was met first.
bool survey(const char *path, LLVMModuleRef module, int level, int size) {
  auto p = getenv("SG_SURVEY");
  if (!p)
    return true;
  char *faults = sg_survey(module, level, size);
  std::string text;
  for (char *line = strtok(faults, "\n"); line; line = strtok(nullptr, "\n"))
    text += std::string(path) + "\t" + line + "\n";
  LLVMDisposeMessage(faults);
  // One write for each module: several workers append to the file.
  auto log = fopen(p, "a");
  bool ok = log && setvbuf(log, nullptr, _IOFBF, text.size() + 1) == 0 &&
            fwrite(text.data(), 1, text.size(), log) == text.size();
  if (!log || fclose(log) || !ok) {
    perror(p);
    return false;
  }
  return true;
}
} // namespace

extern "C" int sg_rust_emit(LLVMModuleRef module, const char *path, bool verify,
                            const char *level, const char *unsupported) try {
  bool strict = getenv("SG_ONLY") != nullptr;
  if (getenv("SG_FORCE_LLVM"))
    unsupported = "forced LLVM";
  if (verify) {
    char *error = nullptr;
    bool invalid = LLVMVerifyModule(module, LLVMReturnStatusAction, &error);
    if (invalid)
      fprintf(stderr, "Invalid LLVM IR for %s: %s\n", path, error ? error : "");
    if (error)
      LLVMDisposeMessage(error);
    if (invalid)
      return -1;
  }
  LLVMMemoryBufferRef obj = nullptr;
  char *message = nullptr;
  auto start = std::chrono::steady_clock::now();
  int size = *level == 's' ? 1 : *level == 'z' ? 2 : 0;
  if (strlen(level) != 1 || (!size && (*level < '0' || *level > '3'))) {
    fprintf(stderr, "Unknown rustc optimization level %s\n", level);
    return -1;
  }
  bool success = !unsupported && sg_try_llvm(module, &obj, &message,
                                             size ? 2 : *level - '0', size);
  double ms = std::chrono::duration<double, std::milli>(
                  std::chrono::steady_clock::now() - start)
                  .count();
  if (!success) {
    const char *reason = unsupported ? unsupported : message;
    if (!reason) {
      fprintf(stderr, "Stogir did not supply a decline reason for %s\n", path);
      return -1;
    }
    if (strict || getenv("SG_REPORT"))
      fprintf(stderr, "Stogir declined %s: %s\n", path, reason);
    bool logged = record(strict ? "rejected" : "llvm", path, ms, 0, module,
                         level, reason);
    if (message)
      logged &= survey(path, module, size ? 2 : *level - '0', size);
    if (message)
      LLVMDisposeMessage(message);
    return strict || !logged ? -1 : 0;
  }
  size_t len = LLVMGetBufferSize(obj);
  bool ok = publish(path, obj);
  if (!ok)
    perror(path);
  LLVMDisposeMemoryBuffer(obj);
  if (!ok)
    return -1;
  return record("stogir", path, ms, len, module, level, nullptr) ? 1 : -1;
} catch (const std::exception &e) {
  fprintf(stderr, "Stogir object output failed: %s\n", e.what());
  return -1;
} catch (...) {
  fprintf(stderr, "Stogir object output failed\n");
  return -1;
}

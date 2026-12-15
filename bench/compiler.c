// Cargo RUSTC_WRAPPER for the phase benchmark. Keep the jobserver descriptors
// open and take a separate wait4 CPU reading for each rustc process.
#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern char **environ;

static void fail(const char *what) {
  perror(what);
  exit(1);
}

static uint64_t wall(void) {
  struct timespec t;
  if (clock_gettime(CLOCK_MONOTONIC, &t))
    fail("clock_gettime");
  return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

int main(int argc, char **argv) {
  if (argc < 2 || !getenv("SG_PHASE_DIR"))
    return 2;
  const char *name = NULL;
  int target = 0, probe = 0;
  for (int i = 2; i < argc; ++i) {
    if (!strcmp(argv[i], "--crate-name") && i + 1 < argc)
      name = argv[i + 1];
    if (!strcmp(argv[i], "--target"))
      target = 1;
    if (!strncmp(argv[i], "--print", 7))
      probe = 1;
  }
  if (!name || (!target && !getenv("SG_TRACE_HOST")) || probe) {
    execvp(argv[1], argv + 1);
    fail("execvp rustc");
  }
  char path[PATH_MAX];
  int len = snprintf(path, sizeof(path), "%s/%s%d.tsv", getenv("SG_PHASE_DIR"),
                     target ? "" : "host-", (int)getpid());
  if (len < 0 || (size_t)len >= sizeof(path))
    return 2;
  if (setenv("SG_PHASES", path, 1))
    fail("SG_PHASES");
  pid_t pid;
  uint64_t begin = wall();
  int rc = posix_spawnp(&pid, argv[1], NULL, NULL, argv + 1, environ);
  if (rc) {
    errno = rc;
    fail("posix_spawnp rustc");
  }
  int status;
  struct rusage r;
  while (wait4(pid, &status, 0, &r) < 0)
    if (errno != EINTR)
      fail("wait4 rustc");
  uint64_t end = wall();
  // Some build scripts intentionally test a compiler feature with a
  // compilation that can fail. Keep its CPU and exit status in the trace.
  int result = WIFEXITED(status) ? WEXITSTATUS(status) : 1;
  uint64_t cpu = ((uint64_t)(r.ru_utime.tv_sec + r.ru_stime.tv_sec) * 1000000 +
                  r.ru_utime.tv_usec + r.ru_stime.tv_usec) *
                 1000;
  FILE *out = fopen(path, "a");
  if (!out ||
      fprintf(out, "%s\t%d\t%s\t%" PRIu64 "\t%" PRIu64 "\t%" PRIu64 "\n",
              result ? "failed" : "compiler", (int)pid, name, begin, end,
              cpu) < 0 ||
      fclose(out))
    fail("writing rustc totals");
  return result;
}

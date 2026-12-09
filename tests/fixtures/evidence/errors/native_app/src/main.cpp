#include <sentry.h>

#include <cstdio>
#include <cstdlib>

#include "faults.h"

#ifndef APP_VARIANT
#define APP_VARIANT 0
#endif

static const char *env_or(const char *name, const char *fallback) {
    const char *value = std::getenv(name);
    return value && *value ? value : fallback;
}

static void init_sentry(const char *fault) {
    sentry_options_t *options = sentry_options_new();
    sentry_options_set_dsn(options, env_or("SENTRY_DSN", ""));
    const char *release = std::getenv("APP_RELEASE");
    if (release && *release) {
        sentry_options_set_release(options, release);
    }
    sentry_options_set_environment(options, env_or("APP_ENV", "native-smoke"));
    sentry_options_set_handler_path(options, env_or("CRASHPAD_HANDLER", "crashpad_handler"));
    sentry_options_set_database_path(options, env_or("SENTRY_DB", ".sentry-native"));
    sentry_init(options);
    sentry_set_tag("fault", fault);
    sentry_set_tag("pass", env_or("APP_PASS", "dev"));
    sentry_set_tag("variant", APP_VARIANT ? "stripped" : "debug");
}

int main(int argc, char **argv) {
    if (argc < 2) {
        std::fprintf(stderr, "usage: native_app <fault>\n");
        return 2;
    }
    init_sentry(argv[1]);
    int result = run_fault(argv[1]);
    std::printf("fault %s returned %d\n", argv[1], result);
    sentry_close();
    return 0;
}

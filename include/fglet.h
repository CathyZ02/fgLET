#ifndef FGLET_H
#define FGLET_H

#ifdef __cplusplus
extern "C" {
#endif

#if defined(__GNUC__)
#define FGLET_API __attribute__((visibility("default")))
#else
#define FGLET_API
#endif

enum fglet_status {
    FGLET_OK = 0,
    FGLET_INVALID_ARGUMENT = 1,
    FGLET_RUNTIME_ERROR = 2,
    FGLET_SOLVE_ERROR = 3
};

FGLET_API unsigned fglet_abi_version(void);

/*
 * Solve one YAML task graph. Pass one of "1L-Edge", "1L-EdgeJob",
 * "Lyr-Edge" or "Lyr-EdgeJob". Both numeric arguments must be positive.
 * The time limit applies per optimization. Paths are relative to the caller.
 *
 * On success, *output holds UTF-8 JSON. On failure it may hold diagnostic
 * text or a JSON record. Always release it with fglet_free(), even on error.
 *
 * Use serial calls in the main interpreter. If no interpreter is active,
 * the first call initializes CPython 3.13 and leaves it running. Set
 * FGLET_PYTHON to the Python executable in the intended environment first.
 * The host must not finalize Python during a call or restart it between calls.
 */
FGLET_API int fglet_solve(const char *yaml_path, const char *method,
                          int timeout_s, int threads, char **output);

/* Accepts NULL. */
FGLET_API void fglet_free(char *output);

#undef FGLET_API
#ifdef __cplusplus
}
#endif

#endif

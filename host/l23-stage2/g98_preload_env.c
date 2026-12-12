#include <stdlib.h>

/* Zygote has already loaded every LD_PRELOAD library before constructors run.
 * Do not propagate the implementation detail into app child processes. */
__attribute__((constructor)) static void g98_clear_preload_environment(void) {
    unsetenv("LD_PRELOAD");
}

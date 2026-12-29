#include <stdio.h>
#include "fglet.h"

int main(int argc, char **argv)
{
    if (argc < 2 || argc > 3) {
        fprintf(stderr, "Usage: %s input.yaml [method]\n", argv[0]);
        return FGLET_INVALID_ARGUMENT;
    }
    if (fglet_abi_version() != 1u) {
        fputs("Unsupported fgLET ABI\n", stderr);
        return FGLET_RUNTIME_ERROR;
    }
    const char *method = argc == 3 ? argv[2] : "Lyr-EdgeJob";
    char *output = NULL;
    int code = fglet_solve(argv[1], method, 30, 1, &output);
    if (output)
        fprintf(code == FGLET_OK ? stdout : stderr, "%s\n", output);
    else
        fprintf(stderr, "fglet_solve returned %d without a message\n", code);
    fglet_free(output);
    return code;
}

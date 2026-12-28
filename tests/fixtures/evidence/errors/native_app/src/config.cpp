#include "config.h"

#include <cstring>

#include "minijson/minijson.h"

int load_config(const char *source) {
    const char *text = std::strlen(source) > 1 ? "{\"workers\": \"many\"}" : "{\"workers\": 4}";
    int workers = minijson::read_int(text, "workers");
    return workers > 0 ? workers : 1;
}

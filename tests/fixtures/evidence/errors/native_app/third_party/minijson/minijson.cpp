// minijson: a tiny vendored JSON helper (third-party style, kept as shipped).
#include "minijson/minijson.h"

#include <cctype>
#include <cstring>
#include <stdexcept>
#include <string>

namespace minijson {

static const char *find_value(const char *text, const char *key) {
    const char *at = std::strstr(text, key);
    if (at == nullptr) {
        throw std::runtime_error("minijson: missing key");
    }
    at = std::strchr(at, ':');
    return at == nullptr ? nullptr : at + 1;
}

int read_int(const char *text, const char *key) {
    const char *value = find_value(text, key);
    while (value != nullptr && std::isspace(static_cast<unsigned char>(*value))) {
        ++value;
    }
    if (value == nullptr || !std::isdigit(static_cast<unsigned char>(*value))) {
        throw std::invalid_argument(std::string("minijson: not a number for ") + key);
    }
    return std::atoi(value);
}

}  // namespace minijson

#include "faults.h"

#include <cassert>
#include <cstring>
#include <string>
#include <vector>

#include "config.h"
#include "items.h"
#include "stats.h"

extern "C" {
#include "legacy.h"
}

struct Widget {
    int id;
    int size;
};

__attribute__((noinline)) int crash_null(Widget *widget) {
    return widget->size * 2;
}

__attribute__((noinline)) void check_invariant(int count) {
    assert(count >= 0 && "count must not be negative");
}

__attribute__((noinline)) int lookup_index(const std::vector<int> &values, std::size_t index) {
    return values.at(index);
}

static std::vector<int> recent_loads(const char *id) {
    std::vector<int> loads;
    if (std::strcmp(id, "none") != 0) {
        loads.push_back(3);
    }
    return loads;
}

int run_fault(const char *id) {
    std::string name(id);
    if (name == "F1") {
        return crash_null(find_widget(name.size()));
    }
    if (name == "F2") {
        check_invariant(-static_cast<int>(name.size()));
        return 0;
    }
    if (name == "F3") {
        std::vector<int> values(name.size());
        return lookup_index(values, 40 + name.size());
    }
    if (name == "F4") {
        return load_config(name.c_str());
    }
    if (name == "F5") {
        std::vector<Item *> items = gather_items(name.size());
        return total_weight(items);
    }
    if (name == "F6") {
        return sort_records(make_records(static_cast<int>(name.size())), static_cast<int>(name.size()));
    }
    if (name == "F7") {
        return parse_record(pick_record(static_cast<int>(name.size())));
    }
    if (name == "F8") {
        return average_load(recent_loads(id), bucket_count(id));
    }
    if (name == "F9") {
        Inventory inventory(static_cast<int>(name.size()));
        return inventory.restock(1);
    }
    return -1;
}

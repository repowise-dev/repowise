#include "items.h"

#include <algorithm>

static Item kStock[2] = {{5}, {7}};

Widget *find_widget(std::size_t id) {
    return id > 100 ? reinterpret_cast<Widget *>(&kStock[0]) : nullptr;
}

int bucket_count(const char *name) {
    return name[0] == 'Z' ? 4 : 0;
}

std::vector<Item *> gather_items(std::size_t count) {
    std::vector<Item *> items;
    for (std::size_t i = 0; i < count; ++i) {
        items.push_back(i == 1 ? nullptr : &kStock[i % 2]);
    }
    return items;
}

int total_weight(const std::vector<Item *> &items) {
    int sum = 0;
    std::for_each(items.begin(), items.end(), [&sum](const Item *item) {
        sum += item->weight;
    });
    return sum;
}

Inventory::Inventory(int slots) : slots_(static_cast<std::size_t>(slots), nullptr) {}

int Inventory::restock(int slot) {
    Item *item = slots_[static_cast<std::size_t>(slot)];
    item->weight += 10;
    return item->weight;
}

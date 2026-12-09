#pragma once

#include <cstddef>
#include <vector>

struct Widget;

struct Item {
    int weight;
};

Widget *find_widget(std::size_t id);
int bucket_count(const char *name);
std::vector<Item *> gather_items(std::size_t count);
int total_weight(const std::vector<Item *> &items);

class Inventory {
public:
    explicit Inventory(int slots);
    int restock(int slot);

private:
    std::vector<Item *> slots_;
};

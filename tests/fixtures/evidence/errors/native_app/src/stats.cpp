#include "stats.h"

#include "mathutil.h"

int average_load(const std::vector<int> &loads, int buckets) {
    int total = 0;
    for (int load : loads) {
        total += load;
    }
    return checked_ratio<int>(total, buckets);
}

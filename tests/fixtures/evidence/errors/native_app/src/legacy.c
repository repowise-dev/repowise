#include "legacy.h"

#include <stdlib.h>
#include <string.h>

static struct record kRecords[2] = {{"alpha", 2}, {"beta", 1}};

struct record **make_records(int count) {
    struct record **records = calloc((size_t)count, sizeof *records);
    for (int i = 0; i < count; i += 2) {
        records[i] = &kRecords[i % 2];
    }
    return records;
}

static int cmp_records(const void *a, const void *b) {
    const struct record *left = *(const struct record *const *)a;
    const struct record *right = *(const struct record *const *)b;
    return left->key - right->key;
}

int sort_records(struct record **records, int count) {
    qsort(records, (size_t)count, sizeof *records, cmp_records);
    return records[0]->key;
}

const char *pick_record(int index) {
    return index > 10 ? kRecords[0].name : NULL;
}

int parse_record(const char *text) {
    size_t length = strlen(text);
    return (int)length;
}

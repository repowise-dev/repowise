#pragma once

struct record {
    const char *name;
    int key;
};

struct record **make_records(int count);
int sort_records(struct record **records, int count);
const char *pick_record(int index);
int parse_record(const char *text);

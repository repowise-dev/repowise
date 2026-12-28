"""C++ calls in code that leans on libraries the repo does not hold: Qt, Boost, Catch2."""

from __future__ import annotations

from tests.unit.ingestion.conftest import Asked


def test_a_pointer_to_a_library_type_picks_the_overload(asked: Asked) -> None:
    found = asked({
        "store.h": """#pragma once
class Mine {};
class Store {
  void run(QDatabase* db, sqlite3* raw, Mine* mine, Lib::A::Tag* tag);
  static int check(QDatabase* db);
  static int check(sqlite3* raw);
  int mixed(Mine* one);
  int mixed(sqlite3* raw);
  int tagged(Lib::A::Tag* tag);
  int tagged(Lib::B::Tag* tag);
};
""",
        "store.cpp": """#include "store.h"
int Store::check(QDatabase* const db) { return 1; }
int Store::check(sqlite3* raw) { return 2; }
int Store::mixed(Mine* one) { return 3; }
int Store::mixed(sqlite3* raw) { return 4; }
int Store::tagged(Lib::A::Tag* tag) { return 5; }
int Store::tagged(Lib::B::Tag* tag) { return 6; }
void Store::run(QDatabase* db, sqlite3* raw, Mine* mine, Lib::A::Tag* tag) {
  /*db*/check(db); /*raw*/check(raw);
  /*mine*/mixed(mine); /*other*/mixed(raw);
  /*tag*/tagged(tag); /*unknown*/check(find());
}
""",
    })  # fmt: skip
    assert found == {
        "db": "store.cpp:2", "raw": "store.cpp:3", "mine": "store.cpp:4", "other": "store.cpp:5",
        # The graph has one symbol for ``A::Tag*`` and ``B::Tag*``.
        "tag": "store.cpp:7", "unknown": "?overload",
    }  # fmt: skip

"""PHP calls answered from types. A case marks the calls it asks about as ``«n»name(...)``
and says which definitions each one runs."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.parser.flow import php_doc

_MARK = re.compile("«(\\w+)»")


def _parsed(root: Path, files: dict[str, str]) -> dict[str, ParsedFile]:
    parsed = {}
    for path, text in files.items():
        plain = _MARK.sub("", text).encode()
        info = FileInfo(
            path=path, abs_path=str(root / path), language="php", size_bytes=len(plain),
            git_hash="", last_modified=datetime.now(), is_test=False, is_config=False,
            is_api_contract=False, is_entry_point=False,
        )
        parsed[path] = ASTParser().parse_file(info, plain)
    return parsed


def _ask(files: dict[str, str]) -> dict[str, str]:
    """What each marked call runs, as ``Class.method``; ``?reason`` where nobody can say."""
    parsed = _parsed(Path("."), files)
    resolver = CallResolver(parsed, {path: set() for path in parsed})
    found: dict[str, str] = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = resolver._engine_for(path).answers(path)[at]
            names = sorted(s.partition("::")[2].replace("::", ".") for s in answer.symbols)
            unknown = f"?{answer.unknown}" if answer.unknown else "outside"
            found[mark[1]] = " ".join(names) or unknown
    return found


def _one(text: str) -> dict[str, str]:
    return _ask({"m.php": "<?php\nnamespace App;\n" + text})


_SHOP = """
interface Priced { public function cost(): int; }
class Item implements Priced {
  public ?Item $next = null;
  public function cost(): int { return 1; }
  public function self(): static { return $this; }
  public static function make(): static { return new static(); }
}
class Book extends Item { public function cost(): int { return 2; } public function isbn() {} }
class Shelf {
  /** @var Item[] */
  private array $items = [];
  private $last;
  public function __construct(private Book $first) { $this->last = new Item(); }
  /** @return array<string, Book> */
  public function books(): array {}
"""


def test_declared_types_and_what_a_method_returns() -> None:
    got = _one(
        _SHOP
        + """
  function f(Item $item, Priced $p, ?Book $b) {
    $item->«a»cost(); $p->«b»cost(); $b?->«c»isbn();
    $this->first->«d»isbn(); $this->last->«e»cost();
    $b->«f»self()->«g»isbn(); Book::«h»make()->«i»isbn();
    (new «j»Book())->«k»cost(); $item->next->next->«l»cost();
  }
}"""
    )
    assert got == {
        "a": "Item.cost", "b": "Priced.cost", "c": "Book.isbn", "d": "Book.isbn",
        "e": "Item.cost", "f": "Item.self", "g": "Book.isbn", "h": "Item.make",
        "i": "Book.isbn", "j": "Book", "k": "Book.cost", "l": "Item.cost",
    }


def test_elements_closures_and_destructuring() -> None:
    got = _one(
        _SHOP
        + """
  function f() {
    foreach ($this->items as $i) { $i->«a»cost(); }
    foreach ($this->books() as $k => $b) { $b->«b»isbn(); }
    $this->books()['x']->«c»isbn();
    array_map(fn ($b) => $b->«d»isbn(), $this->books());
    [$x, $y] = [new Item(), new Book()]; $x->«e»cost(); $y->«f»cost();
    $made = []; foreach ($this->books() as $b) { $made[] = $b; } $made[0]->«g»isbn();
    $g = function (Item $i) { return $i; }; $g(new Book())->«h»cost();
  }
}"""
    )
    assert got == {
        "a": "Item.cost", "b": "Book.isbn", "c": "Book.isbn", "d": "Book.isbn",
        "e": "Item.cost", "f": "Book.cost", "g": "Book.isbn", "h": "Item.cost",
    }


def test_narrowing_follows_the_paths() -> None:
    got = _one(
        _SHOP
        + """
  function f(Item $i, $any, Priced $p, array $o) {
    if ($i instanceof Book) { $i->«a»isbn(); } else { $i->«b»cost(); }
    if (!$any instanceof Book) { $any->«c»isbn(); return; }
    $any->«d»isbn();
    assert($p instanceof Item); $p->«e»self();
    if ($o['x'] instanceof Book) { $o['x']->«f»isbn(); }
  }
}"""
    )
    assert got == {
        "a": "Book.isbn", "b": "Item.cost", "c": "?receiver", "d": "Book.isbn",
        "e": "Item.self", "f": "Book.isbn",
    }


def test_a_union_with_one_unknown_arm_is_unknown_and_a_wider_arm_covers_a_narrower() -> None:
    got = _one(
        _SHOP
        + """
  function f($any, bool $c, Priced $p, Item|Shelf $u) {
    $x = $c ? new Item() : $any; $x->«a»cost();
    $y = $c ? $p : new Book(); $y->«b»cost();
    $u->«c»cost();
  }
}"""
    )
    assert got == {"a": "?receiver", "b": "Priced.cost", "c": "Item.cost"}


def test_traits_parent_and_aliases() -> None:
    got = _one(
        """
trait Greets { public function hi() { return $this->«a»name(); } }
class Base { public function name() {} public function run() {} }
class Person extends Base {
  use Greets { hi as hello; }
  public function run() { parent::«b»run(); $this->«c»hello(); self::«d»name(); }
}"""
    )
    assert got == {"a": "Base.name", "b": "Base.run", "c": "Greets.hi", "d": "Base.name"}


def test_two_classes_of_one_name_are_not_chosen_between() -> None:
    text = "<?php\nnamespace App;\nclass Twin { function go() {} }\n"
    got = _ask({"a.php": text, "b.php": text, "c.php": "<?php\nnamespace App;\n(new Twin())->«a»go();"})
    assert got == {"a": "?receiver"}


def test_names_follow_namespace_and_use() -> None:
    got = _ask(
        {
            "a.php": "<?php\nnamespace One;\nclass T { function go() {} }\nfunction help(): T {}\n",
            "b.php": "<?php\nnamespace Two;\nclass T { function go2() {} }\n",
            "c.php": "<?php\nnamespace Two;\nuse One\\T as Other;\nuse function One\\help;\n"
            "(new T())->«a»go2(); (new Other())->«b»go(); «c»help()->«d»go(); (new \\One\\T())->«e»go();",
        }
    )
    assert got == {"a": "T.go2", "b": "T.go", "c": "help", "d": "T.go", "e": "T.go"}


def test_docblock_generics_mixins_and_conditions() -> None:
    got = _one(
        """
class Song { public function play() {} }
/** @template T */
class Box {
  /** @return T */ public function get() {}
  /** @return static */ public function same() {}
  /** @return ($n is null ? T : Box<T>) */ public function take($n = null) {}
}
/** @extends Box<Song> */
class SongBox extends Box { public function own() {} }
/** @mixin Song */
class Proxy {}
/**
 * @template T of object
 * @param class-string<T> $class
 * @return T
 */
function build(string $class) {}
function f(SongBox $s, Proxy $p) {
  $s->get()->«a»play(); $s->same()->«b»own(); $p->«c»play(); build(Song::class)->«d»play();
  $s->take()->«e»play(); $s->take(2)->«f»same();
}"""
    )
    assert got == {
        "a": "Song.play", "b": "SongBox.own", "c": "Song.play", "d": "Song.play",
        "e": "Song.play", "f": "Box.same",
    }


def test_eloquent_queries_relations_and_factories() -> None:
    got = _one(
        """
use Illuminate\\Database\\Eloquent\\Model;
class Album extends Model { public function sort() {} }
class Song extends Model {
  /** @use \\Illuminate\\Database\\Eloquent\\Factories\\HasFactory<SongFactory> */
  use \\Illuminate\\Database\\Eloquent\\Factories\\HasFactory;
  public function album() { return $this->belongsTo(Album::class); }
  public function covers() { return $this->hasMany(Album::class); }
  public function play() {}
}
/** @extends \\Illuminate\\Database\\Eloquent\\Factories\\Factory<Song> */
class SongFactory extends \\Illuminate\\Database\\Eloquent\\Factories\\Factory { public function loud() { return $this->state([]); } }
$s = Song::where('x', 1)->first(); $s->«a»play(); $s->album->«b»sort();
foreach ($s->covers as $c) { $c->«c»sort(); }
Song::factory()->«d»loud()->create()->«e»play();
Song::query()->get()->pop()->«f»play(); Song::query()->get()->pop(2)->first()->«g»play();
"""
    )
    assert got == {
        "a": "Song.play", "b": "Album.sort", "c": "Album.sort", "d": "SongFactory.loud",
        "e": "Song.play", "f": "Song.play", "g": "Song.play",
    }


def test_test_doubles_and_repositories_hand_on_the_class_they_are_given() -> None:
    got = _one(
        """
class Album { public function sort() {} }
class AlbumTest extends \\PHPUnit\\Framework\\TestCase {
  function testIt(\\Doctrine\\ORM\\EntityManagerInterface $em) {
    $this->createMock(Album::class)->«a»sort();
    $this->getMockBuilder(Album::class)->disableOriginalConstructor()->getMock()->«b»sort();
    $em->getRepository(Album::class)->find(1)->«c»sort();
  }
}"""
    )
    assert got == dict.fromkeys("abc", "Album.sort")


def test_code_outside_the_repo_is_told_from_code_nobody_knows() -> None:
    got = _one(
        """
class Mine extends \\Vendor\\Base { }
function f(\\Vendor\\Thing $t, $any, Mine $m) {
  $t->«a»go(); $any->«b»go(); $m->«c»go(); «d»strrev('x'); $t->go()->«e»more();
}"""
    )
    assert got["a"] == got["c"] == "outside"
    assert got["b"] == got["e"] == "?receiver"


def test_a_docblock_without_tags_that_mentions_one_costs_nothing() -> None:
    got = _one("/** See {@var x} and mail@return.example */\nclass A { function a() {} }\n(new A())->«a»a();")
    assert got == {"a": "A.a"}


def test_a_docblock_that_fails_costs_only_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise IndexError

    monkeypatch.setattr(php_doc, "_said", fail)
    got = _one("class A { /** @return A */ function a() {} }\n(new A())->«a»a();")
    assert got == {"a": "A.a"}


def test_what_an_unread_file_declares_is_unknown_not_outside() -> None:
    files = {
        "a.php": "<?php\nnamespace App;\nclass Lost { function go() {} }\nfunction lost() {}\n",
        "b.php": "<?php\nnamespace App;\nfunction f(Lost $x) { $x->go(); lost(); (new Other())->go(); }",
    }
    parsed = _parsed(Path("."), files)
    parsed["a.php"].flow = None
    resolver = CallResolver(parsed, {path: set() for path in parsed})
    engine = resolver._engine_for("b.php")
    decided = [(c.target_name, engine.undecided("b.php", c)) for c in parsed["b.php"].calls]
    assert [engine._answer("b.php", c).unknown for c in parsed["b.php"].calls][:2] == ["receiver"] * 2
    assert decided[-1] == ("go", False)


def test_the_calls_carry_receiver_caller_and_arguments() -> None:
    text = """<?php
class A {
  function f($o) { self::a(1); $o->b(1, 2); $o?->c(); new A; strlen('x'); }
}"""
    parsed = _parsed(Path("."), {"m.php": text})["m.php"]
    assert [(c.target_name, c.receiver_name, c.argument_count) for c in parsed.calls] == [
        ("a", "this", 1), ("b", "o", 2), ("c", "o", 0), ("A", None, None),
    ]
    assert {c.caller_symbol_id for c in parsed.calls} == {"m.php::A::f"}

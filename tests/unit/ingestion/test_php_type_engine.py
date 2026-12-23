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
from repowise.core.ingestion.parser.flow.php_expr import ExpressionReader

_MARK = re.compile("«(\\w+)»")


def _parsed(root: Path, files: dict[str, str]) -> dict[str, ParsedFile]:
    parsed = {}
    for path, text in files.items():
        plain = _MARK.sub("", text).encode()
        info = FileInfo(
            path=path,
            abs_path=str(root / path),
            language="php",
            size_bytes=len(plain),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed[path] = ASTParser().parse_file(info, plain)
    return parsed


def _ask(files: dict[str, str], repo: Path | None = None) -> dict[str, str]:
    """What each marked call runs, as ``Class.method``; ``?reason`` where nobody can say."""
    parsed = _parsed(Path("."), files)
    resolver = CallResolver(parsed, {path: set() for path in parsed}, repo_path=repo)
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
        "a": "Item.cost",
        "b": "Priced.cost",
        "c": "Book.isbn",
        "d": "Book.isbn",
        "e": "Item.cost",
        "f": "Item.self",
        "g": "Book.isbn",
        "h": "Item.make",
        "i": "Book.isbn",
        "j": "Book",
        "k": "Book.cost",
        "l": "Item.cost",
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
        "a": "Item.cost",
        "b": "Book.isbn",
        "c": "Book.isbn",
        "d": "Book.isbn",
        "e": "Item.cost",
        "f": "Book.cost",
        "g": "Book.isbn",
        "h": "Item.cost",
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
        "a": "Book.isbn",
        "b": "Item.cost",
        "c": "?receiver",
        "d": "Book.isbn",
        "e": "Item.self",
        "f": "Book.isbn",
    }


def test_a_union_with_one_unknown_arm_is_unknown_and_each_known_arm_is_answered() -> None:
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
    assert got == {"a": "?receiver", "b": "Book.cost Priced.cost", "c": "Item.cost"}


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
    got = _ask(
        {"a.php": text, "b.php": text, "c.php": "<?php\nnamespace App;\n(new Twin())->«a»go();"}
    )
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
        "a": "Song.play",
        "b": "SongBox.own",
        "c": "Song.play",
        "d": "Song.play",
        "e": "Song.play",
        "f": "Box.same",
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
        "a": "Song.play",
        "b": "Album.sort",
        "c": "Album.sort",
        "d": "SongFactory.loud",
        "e": "Song.play",
        "f": "Song.play",
        "g": "Song.play",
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
    got = _one(
        "/** See {@var x} and mail@return.example */\nclass A { function a() {} }\n(new A())->«a»a();"
    )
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
    assert [engine._answer("b.php", c).unknown for c in parsed["b.php"].calls][:2] == [
        "receiver"
    ] * 2
    assert decided[-1] == ("go", False)


def test_the_calls_carry_receiver_caller_and_arguments() -> None:
    text = """<?php
class A {
  function f($o) { self::a(1); $o->b(1, 2); $o?->c(); new A; strlen('x'); }
}"""
    parsed = _parsed(Path("."), {"m.php": text})["m.php"]
    assert [(c.target_name, c.receiver_name, c.argument_count) for c in parsed.calls] == [
        ("a", "this", 1),
        ("b", "o", 2),
        ("c", "o", 0),
        ("A", None, None),
    ]
    assert {c.caller_symbol_id for c in parsed.calls} == {"m.php::A::f"}


def test_a_name_the_repo_may_still_answer_is_not_outside():
    """A missing member of a library type is outside only where no class of the repo can
    be the one that has it."""
    found = _one("""
abstract class Base extends \\Vendor\\B {
  public function run() { $this->«below»build(); $this->«nobody»other(); parent::«above»build(); }
}
class Sub extends Base { public function build() {} }
class Impl implements \\Vendor\\Iface { public function handle() {} }
class Caught extends \\Vendor\\B { public function __call($n, $a) {} }
class Quick extends \\Illuminate\\Support\\Facades\\Facade {}
trait T { public function t() { $this->«users»build(); } }
class One extends \\Vendor\\B { use T; }
class Two { use T; public function build() {} }
function f(\\Vendor\\Iface $i, \\Vendor\\Plain $p) {
  $i->«implemented»handle();
  $p->«unrelated»handle();
  (new Caught())->«caught»build();
  Quick::«facade»build();
  \\Vendor\\Iface::«exact»handle();
}
""")
    assert found == {
        "below": "?member",
        "nobody": "outside",
        "above": "outside",
        "users": "?receiver",
        "implemented": "?member",
        "unrelated": "outside",
        "caught": "?member",
        "facade": "?member",
        "exact": "outside",
    }


_AB = """
class A { public function go() {} public function a() {} }
class B extends A { public function go() {} public function b() {} }
class Far { public function go() {} public function far() {} }
"""


def test_a_test_joined_with_another_does_not_outlive_its_condition() -> None:
    got = _one(
        _AB
        + """
class C extends A {
  public function go() {}
  function one($s) { if ($this instanceof Sub && $s) {} $this->«a»go(); }
  function two($s) { $x = $this instanceof \\Vendor\\I && $s; $this->«b»go(); }
  function three($s, A $p) { if ($p instanceof B || $s) { $p->«c»go(); } $p->«d»go(); }
}
class Sub extends C { public function go() {} }"""
    )
    assert got == {"a": "C.go", "b": "C.go", "c": "A.go", "d": "A.go"}


def test_a_class_declared_twice_is_that_of_the_file_then_that_of_production() -> None:
    twin = "class Twin { function go() { $this->«%s»go(); } }\nnew Twin;"
    got = _ask(
        {
            "src/a.php": "<?php\nnamespace N;\n" + twin % "own",
            "tests/a.php": "<?php\nnamespace N;\n" + twin % "test",
            "src/c.php": "<?php\nnamespace N;\n(new Twin)->«other»go();",
            "tests/c.php": "<?php\nnamespace N;\n(new Twin)->«either»go();",
        }
    )
    assert got == {"own": "Twin.go", "test": "Twin.go", "other": "Twin.go", "either": "?receiver"}


def test_a_stand_in_of_a_test_for_a_class_of_php_is_not_what_production_uses() -> None:
    got = _ask(
        {
            "tests/stubs.php": "<?php class Clock { function tick() {} } function wind() {}",
            "src/a.php": "<?php «a»wind(); (new Clock)->«b»tick();",
            "tests/b.php": "<?php «c»wind(); (new Clock)->«d»tick();",
        }
    )
    assert got == {"a": "?receiver", "b": "?receiver", "c": "wind", "d": "Clock.tick"}


def test_both_arms_of_an_if_declare_one_class() -> None:
    got = _one(
        """
if ($old) { class Both { function go() {} } } else { class Both { function go() {} } }
(new Both)->«a»go();"""
    )
    assert got == {"a": "Both.go"}


def test_a_long_concatenation_keeps_its_calls() -> None:
    parts = " . ".join(["'x'"] * 400)
    got = _one("class A { function z() {} function f() { return $this->«a»z() . " + parts + "; } }")
    assert got == {"a": "A.z"}


def test_what_is_not_known_of_a_tested_class_keeps_the_known_type() -> None:
    got = _one(
        _AB
        + """
class Weak extends Lost {}
function f(A $a, $c, Weak $w) {
  if ($a instanceof \\Countable) { $a->«a»a(); }
  if ($a instanceof $c) { $a->«b»a(); }
  if ($a === null) { $a->«c»a(); }
}"""
    )
    assert got["a"] == got["b"] == "A.a"


def test_a_base_nobody_can_tell_is_not_a_base_outside() -> None:
    twin = "<?php\nnamespace N;\nclass M { function save() {} }"
    got = _ask(
        {
            "a.php": twin,
            "b.php": twin,
            "c.php": "<?php\nnamespace N;\nclass T extends M { function f() { $this->«a»save(); T::«b»save(); } }",
        }
    )
    assert set(got.values()) <= {"?member", "?receiver"}


def test_class_names_and_aliases_ignore_case() -> None:
    got = _one(
        "use App\\PageNate as Pager;\nclass PageNate { function go() {} }\n"
        "(new Pagenate)->«a»go(); (new pager)->«b»go();"
    )
    assert got == {"a": "PageNate.go", "b": "PageNate.go"}


def test_a_docblock_refines_a_written_type_and_never_contradicts_it() -> None:
    got = _one(
        _AB
        + """
class D {
  /** @param Missing $x
      @param Far $y
      @param B $z */
  function f(A $x, A $y, A $z) { $x->«a»go(); $y->«b»go(); $z->«c»go(); }
  /** @return Far */ function g(): A {}
  function h() { $this->g()->«d»go(); }
}"""
    )
    assert got == {"a": "A.go", "b": "A.go", "c": "B.go", "d": "A.go"}


def test_a_variable_that_others_may_write_is_not_certain() -> None:
    got = _one(
        _AB
        + """
function fill(&$x) { $x = new Far; }
function f(array $list, $name) {
  $x = new A; fill($x); $x->«ref»go();
  $a = new A; $b = &$a; $b = new Far; $a->«alias»go();
  $c = new A; extract($list); $c->«extract»go();
  $d = new A; $$name = new Far; $d->«dynamic»go();
}"""
    )
    assert all(answer != "A.go" for answer in got.values()), got


def test_a_property_is_what_the_methods_called_since_may_have_made_it() -> None:
    got = _one(
        _AB
        + """
class H {
  private $x;
  function reset() { $this->x = new Far; }
  function quiet() {}
  function one() { $this->x = new A; $this->reset(); $this->x->«a»go(); }
  function two() { $this->x = new A; $this->quiet(); $this->x->«b»go(); }
}"""
    )
    assert got == {"a": "A.go Far.go", "b": "A.go"}


def test_a_protected_property_holds_what_subclasses_put_in() -> None:
    got = _one(
        _AB
        + """
class P { protected $x; private $y;
  function __construct() { $this->x = new A; $this->y = new A; }
  function f() { $this->x->«a»go(); $this->y->«b»go(); } }
class Q extends P { function g() { $this->x = new Far; $this->y = new Far; } }"""
    )
    assert got == {"a": "A.go Far.go", "b": "A.go"}


def test_an_abstract_method_of_a_trait_comes_after_the_parents() -> None:
    got = _one(
        """
trait T { abstract function go(); }
class B { function go() {} }
class C extends B { use T; }
(new C())->«a»go();"""
    )
    assert got == {"a": "B.go"}


def test_a_call_a_body_cannot_name_costs_no_other() -> None:
    """A null among the values of a loop, and a call of what a call returns."""
    got = _one(
        _AB
        + """
class K {
  /** @return list<A>|null */ function all() {}
  function maker() {}
  function f($x) { foreach ($this->all() as $a) { $a->«a»go(); } $this->maker()($x); $this->«b»all(); }
}"""
    )
    assert got == {"a": "A.go", "b": "K.all"}


def test_property_hooks_and_the_class_a_static_call_was_made_on() -> None:
    got = _one(
        """
class Q {
  public string $u { set(string $v) { $this->«a»z(); } get => $this->«b»z(); }
  function __construct(public string $w { get { return $this->«c»z(); } }) {}
  function z() {}
  static function make() { $s = get_called_class(); return fn() => $s::«d»make(); }
}"""
    )
    assert got == {"a": "Q.z", "b": "Q.z", "c": "Q.z", "d": "Q.make"}


def test_a_query_on_static_gives_objects_of_that_class() -> None:
    got = _one(
        """
class V extends \\Illuminate\\Database\\Eloquent\\Model {
  static function one() { static::query()->where('a', 1)->first()?->«a»own(); }
  function own() {}
}"""
    )
    assert got == {"a": "V.own"}


def test_enums_have_the_methods_php_gives_them() -> None:
    got = _one(
        """
enum Suit: string { case Hearts = 'h'; function color() {} }
Suit::from('h')->«a»color(); Suit::tryFrom('h')->«b»color(); Suit::cases()[0]->«c»color();"""
    )
    assert got == dict.fromkeys("abc", "Suit.color")


_HELPERS = """<?php
namespace App;
class A { function go() {} }
class B { function go() {} }
with(new A)->«a»go(); with(new A, fn($a) => new B)->«b»go(); app(A::class)->«c»go();
"""


def test_the_helpers_of_laravel_are_known_where_a_manifest_names_it(tmp_path: Path) -> None:
    files = {"m.php": _HELPERS}
    assert set(_ask(files, tmp_path).values()) == {"?receiver"}
    (tmp_path / "composer.json").write_text('{"require": {"laravel/framework": "^12"}}')
    got = _ask(files, tmp_path)
    assert (got["a"], got["c"]) == ("A.go", "A.go")
    assert got["b"] != "A.go"


def test_nested_conditions_and_aliases_are_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The work of both doubled with each level, so that 30 never ended."""
    asked = 0
    assumed = ExpressionReader.assumed

    def counted(self: ExpressionReader, test: object) -> object:
        nonlocal asked
        asked += 1
        assert asked < 1000
        return assumed(self, test)

    monkeypatch.setattr(ExpressionReader, "assumed", counted)
    test = "$a instanceof A"
    for level in range(30):
        test = f"({test} {'||' if level % 2 else '&&'} $b{level})"
    aliases = "\n".join(
        f" * @phpstan-type T{i} array{{a: T{i - 1}, b: T{i - 1}}}" for i in range(1, 30)
    )
    got = _one(
        f"""{_AB}
/**
 * @phpstan-type T0 array{{a: A, b: A}}
{aliases}
 */
class Deep {{ function f(A $a) {{ if ({test}) {{ $a->«a»go(); }} }} /** @param T29 $x */ function g($x) {{ $x['a']->«b»go(); }} }}"""
    )
    assert got["a"] == "A.go"
    assert asked < 1000


def test_what_a_subclass_returns_counts_only_where_it_may_be_the_one_that_runs() -> None:
    got = _one(
        _AB
        + """
class P {
  static function o() { return new A; }
  function f() { static::o()->«a»go(); self::o()->«b»go(); }
}
class C extends P { static function o() { return new Far; } }
P::o()->«c»go();
/** @param list<A> $l */
function f(array $l) { usort($l, fn($x, $y) => 0); $l[0]->«d»go(); array_pop($l)->«e»go(); }"""
    )
    assert got == {"a": "A.go Far.go"} | dict.fromkeys("bcde", "A.go")

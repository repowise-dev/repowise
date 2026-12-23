"""Rust calls answered from types: each case writes the calls it asks about as
``/*n*/name(...)`` and says which declaration each one runs."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.call_resolver import CallResolver

_MARK = re.compile(r"/\*(\w+)\*/")

Files = dict[str, str]
Asked = Callable[[Files | str], dict[str, str]]


@pytest.fixture
def asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Asked:
    """What each marked call runs, as ``Type::name@line`` with the file in front where it
    is not the caller's. Read from a whole build, which knows the crates."""
    made: list[CallResolver] = []
    init = CallResolver.__init__

    def keep(self: CallResolver, *args: object, **named: object) -> None:
        init(self, *args, **named)  # type: ignore[arg-type]
        made.append(self)

    monkeypatch.setattr(CallResolver, "__init__", keep)

    def ask(files: Files | str) -> dict[str, str]:
        files = {"src/lib.rs": files} if isinstance(files, str) else dict(files)
        files.setdefault("Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
        for path, text in files.items():
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        builder, parser, lines = GraphBuilder(tmp_path), ASTParser(), {}
        for info in FileTraverser(tmp_path).traverse():
            parsed = parser.parse_file(info, Path(info.abs_path).read_bytes())
            lines |= {s.id: s.start_line for s in parsed.symbols}
            builder.add_file(parsed)
        builder.build()
        engine = made[-1]._rust_engine()
        found: dict[str, str] = {}
        for path, text in files.items():
            for mark in _MARK.finditer(text):
                answer = engine.answers(path)[len(text[: mark.end()].encode())]
                symbols = [f"{s.removeprefix(f'{path}::')}@{lines[s]}" for s in answer.symbols]
                unknown = f"?{answer.unknown}" if answer.unknown else "outside"
                found[mark[1]] = " ".join(symbols) or unknown
        return found

    return ask


def test_a_chain_is_followed_through_what_each_call_returns(asked: Asked) -> None:
    found = asked("""pub struct Job;
pub struct Line { pub first: Job }
impl Job {
    pub fn new() -> Self { Job }
    pub fn on(&mut self) -> &mut Self { self }
    pub fn try_run(&self) -> Result<Line, String> { todo!() }
    pub fn maybe(&self) -> Option<Line> { None }
}
impl Line { pub fn show(&self) {} }
pub struct Decoy;
impl Decoy { pub fn show(&self) {} pub fn on(&self) {} }
fn a() -> Result<(), String> {
    Job::/*new*/new()./*on*/on()./*again*/on()./*run*/try_run()?./*show*/show();
    if let Some(line) = Job::new().maybe() { line./*some*/show(); line.first./*field*/on(); }
    Ok(())
}
""")
    assert found == {
        "new": "Job::new@4",
        "on": "Job::on@5",
        "again": "Job::on@5",
        "run": "Job::try_run@6",
        "show": "Line::show@9",
        "some": "Line::show@9",
        "field": "Job::on@5",
    }


def test_a_variable_gets_its_type_from_later_code(asked: Asked) -> None:
    found = asked("""use std::collections::HashMap;
#[derive(Default)]
pub struct Item;
impl Item { pub fn go(&self) {} pub fn load(n: u8) -> std::io::Result<Item> { Ok(Item) } }
fn a(raw: Vec<u8>) {
    let mut held = Vec::new();
    held.push(Item);
    for item in &held { item./*pushed*/go(); }
    let mut by = HashMap::new();
    by.insert("a", Item);
    if let Some(item) = by.get("a") { item./*value*/go(); }
    let read: std::io::Result<Vec<_>> = raw.iter().map(|n| Item::load(*n)).collect();
    for item in read.unwrap() { item./*collected*/go(); }
    held.iter().filter(|i| { i./*closure*/go(); true }).map(|i| i).for_each(|i| i./*last*/go());
    let made: Item = Default::default();
    made./*made*/go();
}
""")
    assert set(found.values()) == {"Item::go@4"}


def test_defaults_of_type_parameters_fill_a_written_type_only(asked: Asked) -> None:
    found = asked("""pub struct Text;
impl Text { pub fn join(&self) {} }
pub struct Num;
impl Num { pub fn join(&self) {} }
pub struct Bind<V = Text> { value: V }
impl<V> Bind<V> { fn of(value: V) -> Bind<V> { Bind { value } } }
fn a(b: &Bind, c: &Bind<Num>) {
    b.value./*default*/join();
    c.value./*given*/join();
    let d = Bind::of(Num);
    d.value./*inferred*/join();
}
""")
    assert found == {"default": "Text::join@2", "given": "Num::join@4", "inferred": "Num::join@4"}


def test_an_impl_written_on_an_alias_is_one_of_the_type(asked: Asked) -> None:
    found = asked("""use std::sync::Arc;
pub struct Rec;
impl Rec { fn shown(&self) {} }
pub struct Alias<T> { target: T }
type RecAlias = Alias<Arc<Rec>>;
impl RecAlias { fn shown(&self) {} }
fn a(x: &Alias<Arc<Rec>>, y: &Alias<u8>) {
    x./*alias*/shown();
    x.target./*target*/shown();
    y./*other*/shown();
}
""")
    assert found == {
        "alias": "RecAlias::shown@6",
        "target": "Rec::shown@3",
        "other": "outside",
    }


def test_an_impl_for_a_library_type_takes_only_what_it_is_written_for(asked: Asked) -> None:
    found = asked("""use std::io;
pub enum Code { A }
impl From<Code> for i32 { fn from(c: Code) -> Self { 1 } }
impl From<Code> for io::Error { fn from(c: Code) -> Self { todo!() } }
fn a(code: Code, flag: bool, other: std::fmt::Error) {
    i32::/*number*/from(code);
    i32::/*library*/from(flag);
    io::Error::/*error*/from(Code::A);
    io::Error::/*outside*/from(other);
}
""")
    assert found["number"].startswith("i32::from")
    assert found["error"].startswith("Error::from")
    assert (found["library"], found["outside"]) == ("outside", "outside")


def test_the_argument_picks_among_impls_of_one_trait(asked: Asked) -> None:
    found = asked("""pub struct A; pub struct B; pub struct Both;
impl From<A> for Both { fn from(a: A) -> Self { Both } }
impl From<B> for Both { fn from(b: B) -> Self { Both } }
fn a(unread: impl Sized) {
    Both::/*a*/from(A);
    Both::/*b*/from(B);
    Both::/*neither*/from(missing());
}
""")
    assert found == {
        "a": "Both::from#impl(From<A>)@2",
        "b": "Both::from#impl(From<B>)@3",
        "neither": "?overload",
    }


def test_traits_give_methods_to_what_has_them(asked: Asked) -> None:
    found = asked("""pub trait Shape { fn area(&self) -> u8; fn twice(&self) -> u8 { self./*own*/area() } }
pub struct Sq;
impl Shape for Sq { fn area(&self) -> u8 { 1 } }
pub trait Source { type Out; fn next_one(&self) -> Self::Out; }
impl Source for Sq { type Out = Line; fn next_one(&self) -> Line { Line } }
pub struct Line;
impl Line { fn show(&self) {} }
fn a<T: Shape>(t: T, d: &dyn Shape, s: Sq) {
    t./*bound*/area();
    d./*object*/area();
    s./*impl*/area();
    s./*given*/twice();
    s.next_one()./*assoc*/show();
    Shape::/*path*/area(&s);
}
fn b<S: Source<Out = Line>>(s: S) { s.next_one()./*fixed*/show(); }
""")
    assert found == {
        "own": "Shape::area@1",
        "bound": "Shape::area@1",
        "object": "Shape::area@1",
        "impl": "Sq::area@3",
        "given": "Shape::twice@1",
        "assoc": "Line::show@7",
        "path": "Sq::area@3",
        "fixed": "Line::show@7",
    }


def test_a_pointer_is_followed_and_its_own_methods_come_first(asked: Asked) -> None:
    found = asked("""use std::ops::Deref; use std::rc::Rc; use std::sync::{Arc, Mutex};
pub struct In; impl In { fn go(&self) {} fn len(&self) {} }
pub struct Out { held: In } impl Out { fn len(&self) {} }
impl Deref for Out { type Target = In; fn deref(&self) -> &In { &self.held } }
fn a(o: Out, r: Rc<In>, b: Box<Out>, m: Arc<Mutex<In>>) {
    o./*deref*/go(); o./*own*/len(); r./*rc*/go(); b./*both*/go();
    m.lock().unwrap()./*guard*/go();
}
""")
    assert found == {
        "deref": "In::go@2",
        "own": "Out::len@3",
        "rc": "In::go@2",
        "both": "In::go@2",
        "guard": "In::go@2",
    }


def test_a_function_without_self_does_not_hide_a_method(asked: Asked) -> None:
    found = asked("""use std::sync::Arc;
pub struct Store; impl Clone for Store { fn clone(&self) -> Self { Store } }
pub trait Open { fn open(&self); }
pub struct Door; impl Door { fn open(from: u8) {} }
impl Open for Door { fn open(&self) {} }
fn a(s: Arc<Store>, p: Store, d: Door) {
    s./*handle*/clone(); p./*value*/clone();
    d./*method*/open(); Door::/*function*/open(1);
}
""")
    assert found == {
        "handle": "outside",
        "value": "Store::clone@2",
        "method": "Door::open#impl(Open)@5",
        "function": "Door::open@4",
    }


def test_what_is_not_known_is_never_guessed(asked: Asked) -> None:
    found = asked("""use other::Thing;
pub struct Only; impl Only { pub fn unique_name(&self) {} }
fn a(t: Thing) {
    t./*foreign*/unique_name();
    t.next()./*after*/unique_name();
    missing()./*unread*/unique_name();
    let unique_name = |n: u8| n;
    /*local*/unique_name(1);
}
""")
    assert not any("Only" in answer for answer in found.values()), found


def test_names_follow_modules_and_uses(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": """pub mod shapes; mod app;
pub use shapes::Sq as Square;
pub fn helper() {}
""",
            "src/shapes.rs": """pub struct Sq; impl Sq { pub fn new() -> Self { Sq } pub fn go(&self) {} }
pub fn helper() {}
""",
            "src/app.rs": """use crate::Square; use super::shapes::*;
fn a() { let s = Square::/*new*/new(); s./*go*/go(); /*glob*/helper(); crate::/*root*/helper();
  { fn helper() {} /*inner*/helper(); } }
""",
        }
    )
    assert found["new"] == "src/shapes.rs::Sq::new@1"
    assert found["go"] == "src/shapes.rs::Sq::go@1"
    assert found["glob"] == "src/shapes.rs::helper@2"
    assert found["root"] == "src/lib.rs::helper@3"
    assert "helper@1" not in found["inner"] and "helper@2" not in found["inner"]


def test_impls_in_modules_of_one_name_stay_apart(asked: Asked) -> None:
    found = asked("""pub struct A<T>(T); pub struct B;
pub trait Go { fn go(&self) { } }
pub trait Stop { fn stop(&self) { } }
#[cfg(unix)]
mod imp { use super::*; impl Go for B {} impl A<u8> { pub fn only(&self) {} } }
#[cfg(windows)]
mod imp { use super::*; impl Stop for B {} impl A<B> { pub fn other(&self) {} } }
fn a(a: A<u8>, c: A<B>, b: B) {
    b./*go*/go(); b./*stop*/stop();
    a./*only*/only(); c./*other*/other(); a./*wrong*/other();
}
""")
    assert found == {
        "go": "Go::go@2",
        "stop": "Stop::stop@3",
        "only": "A::only@5",
        "other": "A::other@7",
        "wrong": "outside",
    }


# Builder chains and facade crates: the cases of #7869.

_BUILDERS = """pub struct ExternalThing;
pub struct SearcherBuilder;
impl SearcherBuilder {
    pub fn new() -> SearcherBuilder { SearcherBuilder }
    pub fn line_number(&mut self, yes: bool) -> RET { self }
    pub fn max_matches(&mut self, limit: usize) -> RET { self }
    pub fn unknown(&mut self) -> Missing { todo!() }
    pub fn build(&self) -> u32 { 0 }
}
"""
_DECOY = """pub struct OtherBuilder;
impl OtherBuilder {
    pub fn line_number(&mut self, yes: bool) -> &mut Self { self }
    pub fn build(&self) -> u32 { 1 }
}
"""


@pytest.mark.parametrize("returned", ["&mut Self", "&mut SearcherBuilder", "SearcherBuilder"])
def test_a_builder_chain_stays_on_its_builder(asked: Asked, returned: str) -> None:
    found = asked(
        {
            "src/lib.rs": "pub mod search; pub mod decoy; pub mod app;\n",
            "src/search.rs": _BUILDERS.replace("RET", returned),
            "src/decoy.rs": _DECOY,
            "src/app.rs": """use crate::search::SearcherBuilder;
pub fn chain() -> u32 {
    SearcherBuilder::new().unknown()./*lost*/max_matches(3)./*end*/build();
    SearcherBuilder::/*new*/new()
        ./*line*/line_number(true)
        ./*max*/max_matches(3)
        ./*build*/build()
}
""",
        }
    )
    assert found.pop("lost").startswith("?") and found.pop("end").startswith("?")
    assert found == {
        "new": "src/search.rs::SearcherBuilder::new@4",
        "line": "src/search.rs::SearcherBuilder::line_number@5",
        "max": "src/search.rs::SearcherBuilder::max_matches@6",
        "build": "src/search.rs::SearcherBuilder::build@8",
    }


@pytest.mark.parametrize(
    ("facade", "path", "seen"),
    [
        ("pub extern crate grep_cli as cli;", "cli", True),
        ("pub extern crate grep_cli;", "grep_cli", True),
        ("pub extern crate grep_cli as cli;", "missing", False),
    ],
)
def test_a_facade_crate_hands_on_what_it_makes_public(
    asked: Asked, facade: str, path: str, seen: bool
) -> None:
    files = {"Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n'}
    for name, package in (("grep", "grep"), ("cli", "grep-cli"), ("app", "app")):
        files[f"crates/{name}/Cargo.toml"] = f'[package]\nname = "{package}"\nversion = "0.1.0"\n'
    files["crates/grep/src/lib.rs"] = f"{facade}\n"
    files["crates/cli/src/lib.rs"] = """pub struct Reader;
impl Reader { pub fn new() -> Reader { Reader } pub fn errors(&mut self) -> &mut Reader { self } }
"""
    files["crates/app/src/main.rs"] = (
        f"fn run() {{ grep::{path}::Reader::/*new*/new()./*chained*/errors(); }}\n"
    )
    found = asked(files)
    if seen:
        assert found["new"] == "crates/cli/src/lib.rs::Reader::new@2"
        assert found["chained"] == "crates/cli/src/lib.rs::Reader::errors@2"
    else:
        assert not any("Reader" in answer for answer in found.values()), found


def test_a_macro_called_among_items_is_reached(asked: Asked) -> None:
    found = asked("""macro_rules! number { ($n:ident) => { fn $n(&self) {} }; }
macro_rules! all { ($($t:ident),*) => {}; }
/*file*/all!(A, B);
pub struct Reader;
impl Reader { /*method*/number!(deserialize); }
mod inner { /*inner*/all! { C } }
""")
    assert found == {"file": "all@2", "method": "number@1", "inner": "all@2"}


def test_an_exported_macro_is_imported_from_its_crate(asked: Asked) -> None:
    files = {"Cargo.toml": '[workspace]\nmembers = ["base", "app"]\n'}
    for name in ("base", "app"):
        files[f"{name}/Cargo.toml"] = f'[package]\nname = "{name}"\nversion = "0.1.0"\n'
    files["base/src/lib.rs"] = "mod macros;\n"
    files["base/src/macros.rs"] = "#[macro_export]\nmacro_rules! __warn { () => {}; }\n"
    files["app/src/main.rs"] = "use base::__warn as warn;\nfn main() { /*renamed*/warn!(); }\n"
    assert asked(files) == {"renamed": "base/src/macros.rs::__warn@2"}


def test_a_file_may_be_a_module_of_two_crates(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": "mod lexical;\n",
            "src/lexical/mod.rs": "pub mod rounding;\n",
            "src/lexical/rounding.rs": "pub fn nth_bit(n: u64) -> u64 { n }\n",
            "tests/lexical.rs": '#[path = "../src/lexical/mod.rs"]\nmod lexical;\n'
            '#[path = "lexical/rounding.rs"]\nmod rounding;\n',
            "tests/lexical/rounding.rs": "use crate::lexical::rounding::*;\n"
            "fn nth_bit_test() { /*shared*/nth_bit(1); }\n",
        }
    )
    assert found == {"shared": "src/lexical/rounding.rs::nth_bit@1"}


def test_a_module_declared_in_a_macro_knows_its_crate(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": "cfg_net! { mod net; }\npub fn start() {}\n",
            "src/net.rs": "fn run() { crate::/*above*/start(); }\n",
        }
    )
    assert found == {"above": "src/lib.rs::start@2"}


def test_a_module_only_a_macro_declares_stands_in_its_directory(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": "",
            "tests/ui/main.rs": 'automod::dir!("tests/ui");\n',
            "tests/ui/utils.rs": "pub fn check() {}\n",
            "tests/ui/help.rs": "use crate::utils;\nfn run() { utils::/*root*/check(); }\n",
            "tests/ui/args.rs": "use super::utils;\nfn run() { utils::/*above*/check(); }\n",
            "tests/main.rs": "pub fn alone() {}\n",
            "tests/other.rs": "fn run() { crate::/*apart*/alone(); }\n",
        }
    )
    assert found["root"] == found["above"] == "tests/ui/utils.rs::check@1"
    assert "alone" not in found["apart"]


def test_an_impl_for_a_reference_is_kept_apart_from_the_one_for_its_type(asked: Asked) -> None:
    found = asked("""pub struct Bar;
pub trait Widget { fn render(self, at: u8); fn size(self) -> u8; fn twice(self) -> u8; }
impl Widget for Bar { fn render(self, at: u8) {} fn size(self) -> u8 { 0 } fn twice(self) -> u8 { 0 } }
impl Widget for &Bar {
    fn render(self, at: u8) { self./*within*/size(); }
    fn size(self) -> u8 { Self::/*own_type*/twice(self) }
    fn twice(self) -> u8 { 1 }
}
pub struct Page { bar: Bar }
impl Page {
    fn bar(&self) -> &Bar { &self.bar }
    fn draw(&self, lent: &Bar, own: Bar) {
        lent./*lent*/render(1);
        own./*own*/render(1);
        (&own)./*taken*/render(1);
        self.bar()./*given*/render(1);
        Widget::/*path*/render(&own, 1);
        let kept = &own;
        kept./*kept*/render(1);
        Bar./*built*/render(1);
        <&Bar>::/*named*/render(lent, 1);
        <&Bar as Widget>::/*full*/render(lent, 1);
    }
}
""")
    assert {k: v.rsplit("@", 1)[1] for k, v in found.items()} == {
        "within": "6",
        "own_type": "7",
        "lent": "5",
        "own": "3",
        "taken": "5",
        "given": "5",
        "path": "5",
        "kept": "5",
        "built": "3",
        "named": "5",
        "full": "5",
    }


def test_a_closed_range_is_not_a_half_open_one(asked: Asked) -> None:
    found = asked("""use std::ops::{Range, RangeInclusive};
pub trait Par { fn par(self); }
impl Par for Range<u32> { fn par(self) {} }
impl Par for RangeInclusive<u32> { fn par(self) {} }
fn run(n: u32) { (1..n)./*open*/par(); (1..=n)./*closed*/par(); }
""")
    assert found["open"].endswith("@3")
    assert found["closed"].endswith("@4")


def test_an_impl_for_a_pointer_answers_only_a_pointer(asked: Asked) -> None:
    found = asked("""pub trait Address { fn address(self) -> usize; }
impl<T> Address for *const T { fn address(self) -> usize { 0 } }
pub struct Id;
fn run(at: *const Id, id: Id, near: &Id) {
    at./*pointer*/address();
    id./*value*/address();
    near./*lent*/address();
}
""")
    assert found["pointer"].endswith("@2")
    assert found["value"].startswith("?") or found["value"] == "outside"
    assert found["lent"] == found["value"]


def test_a_library_may_stand_beside_its_manifest(asked: Asked) -> None:
    found = asked(
        {
            "Cargo.toml": '[workspace]\nmembers = ["app", "helper"]\n',
            "app/Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n',
            "app/src/lib.rs": "use helper_kit::Runner;\n"
            "fn run() { Runner::/*new*/new()./*go*/go(); }\n",
            "helper/Cargo.toml": '[package]\nname = "helper-kit"\nversion = "0.1.0"\n'
            '[lib]\npath = "lib.rs"\n',
            "helper/lib.rs": "pub struct Runner;\nimpl Runner {\n"
            "    pub fn new() -> Self { Runner }\n    pub fn go(&self) {}\n}\n",
        }
    )
    assert found == {"new": "helper/lib.rs::Runner::new@3", "go": "helper/lib.rs::Runner::go@4"}


def test_a_variant_is_found_through_an_alias_and_an_import(asked: Asked) -> None:
    found = asked("""pub mod kinds {
    pub enum Color { Auto(u8) }
    pub enum Mode { Auto(u8) }
}
use kinds::Mode as M;
use kinds::Color::Auto;
fn run() { M::/*alias*/Auto(1); /*direct*/Auto(1); }
""")
    assert found == {"alias": "kinds::Auto#in(Mode)@3", "direct": "kinds::Auto#in(Color)@2"}


def test_every_impl_that_may_run_gives_the_same_type(asked: Asked) -> None:
    found = asked("""pub struct Line;
impl From<String> for Line { fn from(s: String) -> Self { Line } }
impl From<u8> for Line { fn from(n: u8) -> Self { Line } }
impl Line { pub fn style(self) -> Self { self } }
fn run() { Line::/*open*/from(other::thing())./*known*/style(); }
""")
    assert found == {"open": "?overload", "known": "Line::style@4"}


def test_the_parameter_of_an_impl_takes_any_type(asked: Asked) -> None:
    found = asked("""use http::Request;
pub struct Router;
pub struct Stream;
pub trait Service<R> { fn call(&self, r: R); }
impl Service<Stream> for Router { fn call(&self, r: Stream) {} }
impl<B> Service<Request<B>> for Router { fn call(&self, r: Request<B>) {} }
fn run<T>(router: Router, req: Request<T>) { router./*generic*/call(req); }
""")
    assert found["generic"].endswith("@6")


def test_twin_modules_of_one_name_are_one(asked: Asked) -> None:
    found = asked("""#[cfg(feature = "alloc")]
mod lazy {
    pub struct Lazy;
    impl Lazy { pub fn get(&self) { self./*first*/poll(); } fn poll(&self) {} }
}
#[cfg(not(feature = "alloc"))]
mod lazy {
    pub struct Lazy;
    impl Lazy { pub fn get(&self) { self./*second*/poll(); } fn poll(&self) {} }
}
""")
    assert {v.rpartition("@")[0] for v in found.values()} == {"Lazy::poll"}


def test_an_enum_opened_inside_a_function(asked: Asked) -> None:
    found = asked("""pub enum Theme { Auto(u8), Dark }
fn read(s: &str) -> Theme {
    use Theme::*;
    match s { "auto" => /*opened*/Auto(1), _ => Dark }
}
""")
    assert found == {"opened": "Auto@1"}


def test_a_type_that_a_macro_declares_has_its_impls(asked: Asked) -> None:
    found = asked("""bitflags! { pub struct Flags: u32 { const A = 1; } }
define!(#[doc = "x"] pub struct Regex<A = u8>);
impl Default for Flags { fn default() -> Self { Flags::A } }
impl Regex<u8> { pub fn builder() -> u8 { 0 } }
impl<A> Regex<A> { pub fn first(&self) -> &A { todo!() } }
fn run(r: &Regex<u8>) {
    Flags::/*trait*/default(); Regex::/*own*/builder(); r./*generic*/first();
}
""")
    assert found == {
        "trait": "Flags::default@3",
        "own": "Regex::builder@4",
        "generic": "Regex::first@5",
    }


def test_a_macro_nothing_declares_is_not_called_outside(asked: Asked) -> None:
    found = asked(
        {
            "Cargo.toml": '[workspace]\nmembers = ["app", "kit"]\n',
            "app/Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n',
            "app/src/lib.rs": "pub use kit::*;\n",
            "app/tests/all.rs": "use app::shout;\nuse log::warn;\n"
            "fn run() { /*reached*/shout!(1); /*package*/warn!(2); /*unknown*/whisper!(3); }\n",
            "kit/Cargo.toml": '[package]\nname = "kit"\nversion = "0.1.0"\n',
            "kit/src/lib.rs": "mod macros;\n",
            "kit/src/macros.rs": "#[macro_export]\nmacro_rules! shout { ($e:expr) => { $e } }\n",
        }
    )
    assert found["reached"].startswith("kit/src/macros.rs::shout")
    assert found["package"] == "outside"
    assert found["unknown"] == "?no_name"


def test_a_static_in_a_macro_calls_what_makes_its_value(asked: Asked) -> None:
    found = asked("""pub struct Latch;
impl Latch { pub const fn new() -> Self { Latch } }
fn run() { thread_local!(static LATCH: Latch = const { Latch::/*made*/new() }); }
""")
    assert found == {"made": "Latch::new@2"}


def test_what_the_repo_may_give_an_outside_type_stays_open(asked: Asked) -> None:
    found = asked("""use std::io::Read;
use pack::{Outer, Wrapper};
pub struct Bar;
impl Bar { pub fn go(&self) {} }
impl Read for Bar { fn read(&mut self, b: &mut [u8]) -> std::io::Result<usize> { Ok(0) } }
pub trait Extra { fn extra(&self) {} }
impl<T: Outer> Extra for T {}
fn run<T: Outer>(mut bar: Bar, held: Wrapper<Bar>, t: T, other: pack::Thing) {
    bar./*own*/read(&mut []);
    held./*wrapped*/go();
    t./*bound*/extra();
    other./*foreign*/extra();
}
""")
    assert found["own"] == "Bar::read@5"
    assert found["wrapped"].startswith("?")
    assert found["bound"].endswith("Extra::extra@6")
    assert found["foreign"].endswith("Extra::extra@6")


def test_nested_generics_and_macros_take_no_exponential_time(asked: Asked) -> None:
    depth = 24
    types = "Some(" * depth + "1" + ")" * depth
    macros = "keep!(" * depth + "f()" + ")" * depth
    closures = "".join(f"(|x{i}: u8| " for i in range(depth)) + "f()" + ")" * depth
    chain = "a" + ".map(|v| v)" * 200
    found = asked(
        "macro_rules! keep { ($e:expr) => { $e } }\nfn f() -> u8 { 0 }\n"
        f"fn run(a: Option<u8>) {{ let x = {types}; {macros}; {closures}; {chain}; /*last*/f(); }}\n"
    )
    assert found == {"last": "f@2"}


def test_a_closure_given_to_a_macro_among_the_items(asked: Asked) -> None:
    found = asked("""fn run(data: &[u8]) -> Option<()> { None }
fuzz_target!(|data: &[u8]| -> Corpus { /*closure*/run(data).map_or(1, |_| 2) });
fuzz_target!(|data: &[u8]| { let _ = /*block*/run(data); });
""")
    assert found == {"closure": "run@1", "block": "run@1"}

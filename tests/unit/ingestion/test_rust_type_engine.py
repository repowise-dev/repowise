"""Rust calls answered from types: each case writes the calls it asks about as
``/*n*/name(...)`` and says which declaration each one runs."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.type_engine.languages.rust.inference import Inference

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


_AB = """pub struct A;
impl A { pub fn g(&self) {} }
pub struct B;
impl B { pub fn g(&self) {} }
"""


def test_an_associated_type_that_names_another_keeps_the_methods(asked: Asked) -> None:
    found = asked("""pub trait Service { type Response; type Error; type Future; fn call(&self); }
pub struct S;
impl S { pub fn mk() -> S { S } pub fn check(&self) {} }
impl Service for S {
    type Response = u8;
    type Error = String;
    type Future = Result<Self::Response, Self::Error>;
    fn call(&self) { self./*own*/check(); }
}
fn f() { S::/*made*/mk()./*trait*/call(); }
""")
    assert found == {"own": "S::check@3", "made": "S::mk@3", "trait": "S::call@8"}


def test_a_place_without_a_name_keeps_its_type(asked: Asked) -> None:
    found = asked(
        _AB
        + """enum E { P(A, B) }
fn f(pairs: Vec<(A, B)>, (_, p): (A, B), e: E, o: Option<(A, B)>) {
    for (_, b) in &pairs { b./*loop*/g(); }
    pairs.iter().for_each(|(_, b)| b./*closure*/g());
    if let E::P(_, b) = e { b./*variant*/g(); }
    if let Some((_, b)) = o { b./*nested*/g(); }
    p./*param*/g();
}
"""
    )
    assert set(found.values()) == {"B::g@4"}


def test_a_file_of_a_module_inside_an_inline_module(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": "mod utils { pub mod general; }\nmod user;\npub fn top() {}\n",
            "src/utils/general.rs": "pub fn f() { super::super::/*up*/top(); "
            "crate::user::/*across*/u(); }\n",
            "src/user.rs": "pub fn u() { crate::utils::general::/*down*/f(); }\n",
            "tests/all.rs": "mod test { mod helpers; fn t() { helpers::/*test*/h(); } }\n",
            "tests/test/helpers.rs": "pub fn h() {}\n",
        }
    )
    assert found == {
        "up": "src/lib.rs::top@3",
        "across": "src/user.rs::u@1",
        "down": "src/utils/general.rs::f@1",
        "test": "tests/test/helpers.rs::h@1",
    }


@pytest.mark.parametrize("shared", [True, False])
def test_a_crate_under_the_name_its_user_gives_it(asked: Asked, shared: bool) -> None:
    written = 'tui = { package = "my-tui", path = "../tui" }\n'
    found = asked(
        {
            "Cargo.toml": '[workspace]\nmembers = ["app", "tui"]\n'
            + (f"[workspace.dependencies]\n{written}" if shared else ""),
            "app/Cargo.toml": '[package]\nname = "app"\n[dependencies]\n'
            + ("tui.workspace = true\n" if shared else written),
            "app/src/main.rs": "fn main() { tui::Span::/*path*/raw(); }\n",
            "tui/Cargo.toml": '[package]\nname = "my-tui"\n',
            "tui/src/lib.rs": "pub struct Span;\nimpl Span { pub fn raw() {} }\n",
        }
    )
    assert found == {"path": "tui/src/lib.rs::Span::raw@2"}


def test_an_impl_of_an_unknown_trait_keeps_its_methods(asked: Asked) -> None:
    found = asked("""use ratatui::prelude::*;
pub struct W;
impl Widget for W { fn render(&self) {} }
fn f(w: W) { w./*method*/render(); W::/*path*/render(&w); w./*default*/other(); }
""")
    assert found == {"method": "W::render@3", "path": "W::render@3", "default": "?receiver"}


def test_a_trait_of_the_library_is_asked_only_where_it_is_named(asked: Asked) -> None:
    text = (
        _AB + "fn f(x: Rc<RefCell<A>>) { x.borrow()./*shared*/g(); x.borrow_mut()./*mut*/g(); }\n"
    )
    found = asked("use std::rc::Rc;\nuse std::cell::RefCell;\n" + text)
    assert set(found.values()) == {"A::g@4"}


def test_an_operator_gives_what_the_fitting_impl_says(asked: Asked) -> None:
    found = asked(
        _AB
        + """use std::ops::{Index, Mul, Neg};
impl Mul<f64> for A { type Output = A; fn mul(self, o: f64) -> A { self } }
impl Mul<B> for A { type Output = B; fn mul(self, o: B) -> B { o } }
impl Mul<A> for f64 { type Output = B; fn mul(self, o: A) -> B { B } }
impl Neg for A { type Output = B; fn neg(self) -> B { B } }
impl Index<usize> for A { type Output = A; fn index(&self, i: usize) -> &A { self } }
impl Index<&str> for A { type Output = B; fn index(&self, i: &str) -> &B { todo!() } }
fn f(a: A, b: B, k: f64) {
    (a * k)./*scaled*/g(); (a * 2.0)./*number*/g(); (a * b)./*product*/g(); (k * a)./*left*/g();
    (-a)./*negated*/g(); a[0]./*at*/g(); a["x"]./*key*/g(); (a * unknown())./*open*/g();
}
"""
    )
    of_a, of_b = "A::g@2", "B::g@4"
    assert found == {
        "scaled": of_a,
        "number": of_a,
        "product": of_b,
        "left": of_b,
        "negated": of_b,
        "at": of_a,
        "key": of_b,
        "open": "?receiver",
    }


def test_a_star_leads_behind_the_wrapper(asked: Asked) -> None:
    found = asked("""pub trait Named { fn name(&self); }
pub struct A;
impl Named for A { fn name(&self) {} }
impl<T: Named + ?Sized> Named for Box<T> { fn name(&self) { (**self)./*inner*/name(); } }
fn f(b: Box<A>, r: &A) { b./*wrapper*/name(); (*b)./*held*/name(); (*r)./*same*/name(); }
""")
    assert found == {
        "inner": "Named::name@1",
        "wrapper": "Box::name@4",
        "held": "A::name@3",
        "same": "A::name@3",
    }


def test_a_call_by_the_trait_runs_its_impl(asked: Asked) -> None:
    found = asked("""pub trait T { fn go(&self); }
pub struct A;
impl A { pub fn go(&self) {} }
impl T for A {
    fn go(&self) {}
}
fn f(a: A) { a./*method*/go(); T::/*trait*/go(&a); <A as T>::/*qualified*/go(&a); }
""")
    assert found["method"].endswith("@3")
    assert found["trait"].endswith("@5")
    assert found["qualified"].endswith("@5")


def test_what_the_source_does_not_show_stays_open(asked: Asked) -> None:
    found = asked("""use visit::Visit;
macro_rules! imp { ($t:ident) => { impl $t { pub fn gen(&self) {} } } }
pub struct A;
imp!(A);
#[derive(Clone, Builder)]
pub struct C;
pub struct D;
impl D { methods!{ made } }
#[derive(Clone, Debug)]
pub struct Plain;
#[derive(Debug, thiserror::Error)]
pub struct Fail;
pub trait Rep { fn rep(&self) {} }
impl<T: std::error::Error> Rep for T {}
impl Visit for A { fn visit(&self) {} }
fn f<V: Visit>(a: A, d: D, p: Plain, e: Fail, o: other::Error, v: V) {
    d./*inside*/made(); std::io::Error::last_os_error()./*standard*/rep();
    a./*macro*/gen(); C::/*derived*/builder(); p./*nothing*/missing();
    e./*blanket*/rep(); o./*foreign*/rep(); p./*lacks*/rep();
    v./*bound*/visit(); Visit::/*trait*/visit(&a); v./*unseen*/leave();
}
""")
    outside = {name for name, answer in found.items() if answer == "outside"}
    assert outside == {"nothing", "lacks", "unseen"}


def test_an_associated_type_is_not_named_by_itself(asked: Asked) -> None:
    found = asked("""pub trait Conn { fn send(&self); }
pub trait Pool { type Conn: Conn; fn get(&self) -> Self::Conn; }
fn f<P: Pool>(p: P) { p.get()./*bound*/send(); }
""")
    assert found == {"bound": "Conn::send@1"}


def test_a_bound_that_names_the_associated_type_of_another(asked: Asked) -> None:
    found = asked("""pub trait Service<R> { type Error; fn ready(&self); }
pub struct M<S, F> { inner: S, f: F }
impl<S, F, R, E> Service<R> for M<S, F> where S: Service<R>, F: FnOnce(S::Error) -> E {
    type Error = E;
    fn ready(&self) { self.inner./*bound*/ready(); }
}
""")
    assert found == {"bound": "Service::ready@1"}


def test_an_impl_that_asks_for_what_it_gives_is_used_once(
    asked: Asked, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = 0
    fresh = Inference.fresh

    def counted(self: Inference) -> object:
        nonlocal made
        made += 1
        return fresh(self)

    monkeypatch.setattr(Inference, "fresh", counted)
    found = asked("""pub trait Service<R> { fn call(&mut self, r: R); }
impl<S, R> Service<R> for &mut S where S: Service<R> { fn call(&mut self, r: R) {} }
pub trait Own: Service<u8> {}
fn made<T>() -> T { loop {} }
fn go<S: Service<R>, R>(s: S, r: R) { s./*bound*/call(r); }
fn run(own: &mut dyn Own) { go(own, made()); }
""")
    assert found["bound"].endswith("@1")
    assert made < 100


def test_what_a_macro_adds_to_a_type_from_outside_is_of_a_trait(asked: Asked) -> None:
    found = asked("""use geo::Point;
pub trait Value { fn blend(&self) {} }
macro_rules! value { ($($t:ty),*) => { $(impl Value for $t {})* } }
value!(Point);
fn f(p: Point) { Point::/*path*/new(); p./*own*/scale(); p./*trait*/blend(); }
""")
    assert found == {"path": "outside", "own": "outside", "trait": "?receiver"}


def test_items_in_the_branches_of_a_macro(asked: Asked) -> None:
    branches = {
        "if": "cfg_if! { if #[cfg(unix)] { mod unix; pub use unix::*; } }",
        "select": "cfg_select! { unix => { mod unix; pub use unix::*; } _ => {} }",
    }
    for text in branches.values():
        found = asked(
            {"src/lib.rs": f"{text}\nfn f() {{ /*held*/g(); }}\n", "src/unix.rs": "pub fn g() {}\n"}
        )
        assert found == {"held": "src/unix.rs::g@1"}


def test_an_associated_type_of_a_reference_and_of_its_type(asked: Asked) -> None:
    found = asked("""pub trait Par { fn map(&self); }
pub trait IntoPar { type Iter: Par; fn into_par(self) -> Self::Iter; }
pub trait RefPar { type Iter: Par; fn par(&self) -> Self::Iter; }
impl<I: ?Sized> RefPar for I where for<'a> &'a I: IntoPar {
    type Iter = <&I as IntoPar>::Iter;
    fn par(&self) -> Self::Iter { todo!() }
}
pub struct Own; impl Par for Own {
    fn map(&self) {}
}
pub struct Ref; impl Par for Ref {}
impl<T> IntoPar for Vec<T> { type Iter = Own; fn into_par(self) -> Own { Own } }
impl<T> IntoPar for &Vec<T> { type Iter = Ref; fn into_par(self) -> Ref { Ref } }
fn f(v: Vec<u8>) { v.par()./*shared*/map(); }
""")
    assert found["shared"] != "outside" and not found["shared"].startswith("?")


def test_a_standard_module_brought_in_by_its_name(asked: Asked) -> None:
    found = asked(
        _AB
        + """use std::{collections, ops};
struct W(A);
impl ops::Deref for W { type Target = A; fn deref(&self) -> &A { &self.0 } }
fn f(w: W, m: collections::BTreeMap<u8, B>) { w./*deref*/g(); m[&1]./*held*/g(); }
"""
    )
    assert found == {"deref": "A::g@2", "held": "B::g@4"}


def test_a_trait_names_itself_in_what_it_requires(asked: Asked) -> None:
    found = asked("""use std::ops::{BitAnd, Shr};
pub trait Number { fn low(self) -> u32; }
pub trait Whole: Number + BitAnd<Output = Self> + Shr<i32, Output = Self> {}
fn f<W: Whole>(a: W, b: W) { (a & b)./*once*/low(); ((a & b) >> 2)./*twice*/low(); }
fn g(n: i32) { (unknown() >> n)./*open*/low(); }
""")
    assert found == {"once": "Number::low@2", "twice": "Number::low@2", "open": "?receiver"}


def test_a_boxed_function_and_a_later_value(asked: Asked) -> None:
    found = asked(
        _AB
        + """fn f(make: Box<dyn Fn() -> A>, c: bool) {
    make()./*boxed*/g();
    let y;
    if c { y = B; } else { y = B; }
    y./*later*/g();
}
"""
    )
    assert found == {"boxed": "A::g@2", "later": "B::g@4"}


_IMP = "pub struct File; impl File { pub fn open() -> File { File } pub fn read(&self) {} }\n"
_UNIX = '#[cfg(unix)]\n#[path = "unix/mod.rs"]\nmod imp;\n'
_WINDOWS = '#[cfg(windows)]\n#[path = "windows/mod.rs"]\nmod imp;\n'


@pytest.mark.parametrize("declared", [_UNIX + _WINDOWS, _WINDOWS + _UNIX])
def test_a_module_with_a_file_per_build_is_called_in_each(asked: Asked, declared: str) -> None:
    calls = "imp::/*free*/f(); imp::File::/*typed*/open()./*method*/read(); imp::/*one*/only();"
    found = asked(
        {
            "src/lib.rs": f"{declared}pub fn go() {{ {calls} imp::deep::/*below*/d(); }}\n",
            "src/unix/mod.rs": f"{_IMP}pub mod deep;\npub fn f() {{ /*own*/g(); }}\nfn g() {{}}\n",
            "src/windows/mod.rs": f"{_IMP}pub mod deep;\npub fn f() {{}}\nfn g() {{}}\n"
            "pub fn only() {}\n",
            "src/unix/deep.rs": "pub fn d() { super::/*up*/f(); }\n",
            "src/windows/deep.rs": "pub fn d() {}\n",
        }
    )
    assert {mark: set(answer.split()) for mark, answer in found.items()} == {
        "free": {"src/unix/mod.rs::f@3", "src/windows/mod.rs::f@3"},
        "typed": {"src/unix/mod.rs::File::open@1", "src/windows/mod.rs::File::open@1"},
        "method": {"src/unix/mod.rs::File::read@1", "src/windows/mod.rs::File::read@1"},
        "one": {"src/windows/mod.rs::only@5"},
        "below": {"src/unix/deep.rs::d@1", "src/windows/deep.rs::d@1"},
        # Code of one build calls its own.
        "own": {"g@4"},
        "up": {"src/unix/mod.rs::f@3"},
    }


def test_modules_of_one_name_in_two_modules_are_not_one(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": 'mod a { #[path = "x.rs"] pub mod imp; }\nmod b { pub mod imp; }\n'
            "fn go() { b::imp::/*b*/f(); }\n",
            "src/a/x.rs": "pub fn f() {}\n",
            "src/b/imp.rs": "pub fn f() {}\n",
        }
    )
    assert found == {"b": "src/b/imp.rs::f@1"}


# The walks up the modules must end. A walk that doesn't would take the whole run with it.
@pytest.mark.timeout(60)
def test_a_file_read_as_text_does_not_become_a_module(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": "mod input;\nfn top() {}\n",
            "src/input/mod.rs": "mod kafka;\nfn up() {}\n",
            "src/input/kafka.rs": "mod tests;\nfn go() { super::/*super*/up(); }\n",
            "src/input/kafka/tests.rs": 'const A: &str = include_str!("../kafka.rs");\n'
            'const B: &[u8] = include_bytes!("../kafka.rs"); std::include_str!("../kafka.rs");\n'
            "fn t() { assert!(super::super::/*far*/up()); crate::/*root*/top(); super::/*near*/go(); }\n",
        }
    )
    assert found == {
        "super": "src/input/mod.rs::up@2",
        "far": "src/input/mod.rs::up@2",
        "root": "src/lib.rs::top@2",
        "near": "src/input/kafka.rs::go@2",
    }


@pytest.mark.timeout(60)
def test_files_that_include_each_other_end_a_walk_up(asked: Asked) -> None:
    found = asked(
        {
            "src/lib.rs": "",
            "src/a.rs": 'include!("b.rs");\nfn f() { assert!(true); /*a*/own(); }\nfn own() {}\n',
            "src/b.rs": 'include!("a.rs");\nfn g() { assert!(true); crate::/*b*/none(); }\n',
        }
    )
    assert found["a"] == "own@3"


def test_into_uses_the_destination_and_the_source_of_from(asked: Asked) -> None:
    found = asked("""pub struct Ink; pub struct Dye; pub struct Color;
impl From<Ink> for Color { fn from(_: Ink) -> Self { Color } }
impl From<Dye> for Color { fn from(_: Dye) -> Self { Color } }
fn mix(ink: Ink, dye: Dye) {
    let a: Color = ink./*ink*/into();
    let b: Color = dye./*dye*/into();
}
""")
    assert found == {
        "ink": "Color::from#impl(From<Ink>)@2",
        "dye": "Color::from#impl(From<Dye>)@3",
    }


def test_into_keeps_the_method_rust_picked(asked: Asked) -> None:
    found = asked("""pub struct Ink; pub struct Color;
impl From<Ink> for Color { fn from(_: Ink) -> Self { Color } }
impl Ink { fn into(self) -> Color { Color } }
fn mix(ink: Ink) { let a: Color = ink./*own*/into(); }
""")
    assert found == {"own": "Ink::into@3"}


def test_into_does_not_guess_a_conversion(asked: Asked) -> None:
    found = asked("""pub struct Ink; pub struct Dye; pub struct Color;
impl From<Ink> for Color { fn from(_: Ink) -> Self { Color } }
fn mix(ink: Ink, dye: Dye) {
    let x = ink./*unknown*/into();
    let y: Color = dye./*wrong*/into();
}
""")
    assert found == {"unknown": "outside", "wrong": "outside"}


def test_into_preserves_a_direct_impl_and_does_not_conflate_borrows(asked: Asked) -> None:
    found = asked("""pub struct Ink; pub struct Color;
impl From<&Ink> for Color { fn from(_: &Ink) -> Self { Color } }
impl Into<Color> for Ink { fn into(self) -> Color { Color } }
fn mix(ink: Ink) { let a: Color = ink./*explicit*/into(); }
""")
    assert found == {"explicit": "Ink::into@3"}


def test_into_does_not_use_a_conversion_for_a_different_receiver_form(asked: Asked) -> None:
    found = asked("""pub struct Ink; pub struct Color; pub struct Tint;
impl From<&Ink> for Color { fn from(_: &Ink) -> Self { Color } }
impl From<Ink> for Tint { fn from(_: Ink) -> Self { Tint } }
fn mix(ink: Ink, borrowed: &Ink) {
    let a: Color = ink./*owned*/into();
    let b: Tint = borrowed./*borrowed*/into();
}
""")
    assert found == {"owned": "outside", "borrowed": "outside"}

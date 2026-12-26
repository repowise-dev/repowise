"""TypeScript and JavaScript calls answered from types. A case marks the calls it asks
about as ``«n»name(...)`` and says which definitions each one runs."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser

_MARK = re.compile("«(\\w+)»")


def _parsed(root: Path, files: dict[str, str]) -> dict[str, ParsedFile]:
    """*files* parsed, with their imports resolved."""
    builder = GraphBuilder(root)
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        plain = _MARK.sub("", text)
        target.write_text(plain, encoding="utf-8")
        language = "typescript" if path.endswith((".ts", ".tsx")) else "javascript"
        info = FileInfo(
            path=path, abs_path=str(target), language=language, size_bytes=len(plain),
            git_hash="", last_modified=datetime.now(), is_test=False, is_config=False,
            is_api_contract=False, is_entry_point=False,
        )  # fmt: skip
        builder.add_file(ASTParser().parse_file(info, plain.encode()))
    builder.build()
    return dict(builder._parsed_files)


def _ask(root: Path, files: dict[str, str]) -> dict[str, str]:
    """What each marked call runs, as ``Class.method``; ``?reason`` where nobody can say."""
    parsed = _parsed(root, files)
    resolver = CallResolver(parsed, {path: set() for path in parsed})
    found: dict[str, str] = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = resolver._engine_for(path).answers(path)[at]
            unknown = [f"?{answer.unknown}"] if answer.unknown else []
            named = answer.candidates if answer.unknown else answer.symbols
            names = sorted(s.partition("::")[2].replace("::", ".") for s in named)
            found[mark[1]] = " ".join(unknown + names) or "outside"
    return found


@pytest.fixture
def one(tmp_path: Path):
    return lambda text, name="m.ts": _ask(tmp_path, {name: text})


@pytest.fixture
def many(tmp_path: Path):
    def ask(text: str) -> dict[str, str]:
        parts = re.split(r"(?m)^=== (.+)\n", text)[1:]
        return _ask(tmp_path, dict(zip(parts[::2], parts[1::2], strict=True)))

    return ask


_SHOP = """
class Line { size() { return 1; } get twin() { return new Line(); } }
class Order {
  lines: Line[] = [];
  first(): Line { return this.lines[0]; }
  next() { return this; }
  static make() { return new this(); }
}
class Special extends Order { size() {} }
"""


def test_every_form_of_a_receiver_is_typed(one) -> None:
    found = one(_SHOP + """
class Shop {
  private spare = new Line();
  made = this.«initialiser»load();
  constructor(private readonly order: Order, plain: string) {}
  async load(): Promise<Order> { return this.order; }
  async run(given: Order | null, byName: Map<string, Order>, ...rest: Line[]) {
    this.order.«parameter_field»next().«returned»next();
    this.spare.«field»size();
    this.spare.twin.«getter»size();
    this.order.lines[0].«indexed»size();
    for (const line of this.order.lines) line.«looped»size();
    (await this.«own»load()).«awaited»next();
    this.load().then((o) => o.«then»next());
    byName.get('a')?.«optional»next();
    given!.«asserted»next();
    if (given) given.«checked»next();
    rest[0].«rest»size();
    this.order.lines.map((l) => l.«callback»size());
    this.order.lines.filter(Boolean).forEach((l) => l.«chained»size());
    const { spare, order: renamed } = this;
    spare.«destructured»size(); renamed.«renamed»next();
    const [a, b] = [new Line(), given!];
    a.«element»size(); b.«second»next();
    Order.«static»make().«static_result»next();
    Special.make().«as_the_subclass»size();
    (this.order.lines || []).forEach((l) => l.«or_empty»size());
    «builtin»parseInt('1');
  }
}
""")
    line, following = "Line.size", "Order.next"
    assert found == {
        "initialiser": "Shop.load", "parameter_field": following, "returned": following,
        "field": line, "getter": line, "indexed": line, "looped": line, "own": "Shop.load",
        "awaited": following, "then": following, "optional": following, "asserted": following,
        "checked": following, "rest": line, "callback": line, "chained": line,
        "destructured": line, "renamed": following, "element": line, "second": following,
        "static": "Order.make", "static_result": following, "as_the_subclass": "Special.size",
        "or_empty": line, "builtin": "outside",
    }  # fmt: skip


def test_a_name_holds_what_reaches_it(one) -> None:
    found = one(_SHOP + """
let kept = new Order();
export function replace(o: any) { kept = o; }
export function run(cond: boolean, shape: Line | Special) {
  let x: Line | Order = new Line();
  x.«first»size();
  x = new Order();
  x.«second»next();
  if (shape instanceof Special) shape.«tested»next();
  else shape.«otherwise»size();
  if (typeof shape === 'string') return;
  «hoisted»later();
  kept.«started_with»next();
  const either = cond ? new Line() : new Special();
  either.«either»size();
}
function later() {}
""")
    assert found == {
        "first": "Line.size", "second": "Order.next", "tested": "Order.next",
        "otherwise": "Line.size", "hoisted": "later", "started_with": "Order.next",
        "either": "Line.size Special.size",
    }  # fmt: skip


def test_guards_say_what_a_value_is(one) -> None:
    found = one("""
class Node { isFile(): this is File { return false; } isDir(): this is Dir { return false; } }
class File extends Node { read() {} }
class Dir extends Node { list() {} }
type Shape = { kind: 'circle'; it: Dir } | { kind: 'square'; it: File };
function isDir(x: unknown): x is Dir { return true; }
export function run(n: Node, either: File | Dir, s: Shape) {
  if (isDir(n)) n.«by_function»list();
  if (n.isFile()) n.«by_method»read();
  if (either.isDir()) either.«of_a_union»list();
  if ('read' in either) either.«by_property»read();
  if (s.kind === 'circle') s.it.«by_tag»list();
}
""")
    assert found == {
        "by_function": "Dir.list", "by_method": "File.read", "of_a_union": "Dir.list",
        "by_property": "File.read", "by_tag": "Dir.list",
    }  # fmt: skip


def test_types_are_computed_as_written(one) -> None:
    found = one("""
class A { go() {} } class B { stop() {} }
interface Box<T> { value: T; open(): Promise<T> }
interface Both { a: A; b: B }
type Loose = Partial<Pick<Both, 'a'>>;
type Made = ReturnType<typeof make>;
function make() { return { a: new A(), stop: () => new B() }; }
function same<T>(x: T): T { return x; }
export function run(box: Box<A>, loose: Loose, made: Made, both: A & B) {
  box.value.«generic»go();
  box.open().then((a) => a.«through_a_method»go());
  loose.a!.«utility»go();
  made.a.«result»go(); made.stop().«result_too»stop();
  same(new A()).«solved»go();
  both.«intersection»stop();
  Object.values({ x: new A() }).map((v) => v.«values»go());
}
""")
    assert found == {
        "generic": "A.go", "through_a_method": "A.go",
        "utility": "A.go", "result": "A.go", "result_too": "B.stop", 
        "solved": "A.go", "intersection": "B.stop", "values": "A.go",
    }  # fmt: skip


def test_names_go_through_modules(many) -> None:
    found = many("""
=== lib/b.ts
export class Leaf { halt() {} }
export const helper = () => new Leaf();
export default function () { return new Leaf(); }
=== lib/index.ts
export * from './b';
export { helper as other, default as made } from './b';
export * as inner from './b';
=== a.ts
import make, { Leaf as L } from './lib/b';
import * as ns from './lib/index';
import { other, made, inner } from './lib';
import { useState } from 'react';
import { join } from 'node:path';
import { missing } from './nowhere';
export function run() {
  «renamed»other().«renamed_result»halt();
  «default»made().«default_result»halt();
  ns.«namespace»helper().«namespace_result»halt();
  inner.«star_as»helper();
  «default_import»make();
  new «class»L().«made»halt();
  const [held] = useState(new L());
  held.«state»halt();
  «package»join('a');
  «unread»missing();
}
=== c.js
const { Leaf } = require('./lib/b');
const all = require('./d');
new Leaf().«required»halt();
all.«exported»go();
=== d.js
function go() {}
module.exports = { go };
""")
    leaf = "Leaf.halt"
    assert found == {
        "renamed": "helper", "renamed_result": leaf, "default": "default", "default_result": leaf,
        "namespace": "helper", "namespace_result": leaf, "star_as": "helper",
        "default_import": "default", "class": "Leaf", "made": leaf, "state": leaf,
        "package": "outside", "unread": "?receiver", "required": leaf, "exported": "go",
    }  # fmt: skip


def test_functions_in_objects_and_functions_handed_out_are_definitions(many) -> None:
    found = many("""
=== h.ts
import { useCallback } from 'react';
export const route = { home: () => '/', deep: { at: (x: any) => x } };
export function useApi() {
  const get = useCallback(async (url: string) => «module»local(url), []);
  const post = (u: string) => «sibling»get(u);
  function del() {}
  const own = () => 1;
  «kept»own();
  return { get, post, remove: del };
}
function local(u: string) { return u; }
const COLUMNS = [{ show: () => local('a') }, { show: () => local('b') }];
=== u.ts
import { route, useApi } from './h';
const { get, remove } = useApi();
get('a'); «handed»get('a'); «handed_as»remove();
route.«pair»home(); route.deep.«nested»at(1);
""")
    assert found == {
        "module": "local", "sibling": "useApi.get", "kept": "?receiver", "handed": "useApi.get",
        "handed_as": "useApi.del", "pair": "route.home", "nested": "deep.at",
    }  # fmt: skip


def test_functions_of_a_list_of_objects_share_no_symbol(tmp_path: Path) -> None:
    parsed = _parsed(tmp_path, {"m.ts": """
export const COLUMNS = [{ show: () => 1, name: () => 2 }, { show: () => 3 }];
"""})  # fmt: skip
    assert {s.id for s in parsed["m.ts"].symbols} == {"m.ts::COLUMNS", "m.ts::COLUMNS::name"}


def test_calls_of_no_plain_name_are_asked(one) -> None:
    found = one(_SHOP + """
class Deep extends Special {
  #secret() { return this; }
  constructor() { «super_call»super(); }
  size() { super.«super_member»size(); this.«private»#secret(); }
}
class Built { constructor(x: number) {} }
class Child extends Built { constructor() { «constructor»super(1); } }
declare const tag: (s: TemplateStringsArray) => Order;
function text(s: TemplateStringsArray) { return new Order(); }
export async function run(f: () => Promise<Order>) {
  «tagged»text`a`.«tagged_result»next();
  (await f()).«awaited»next();
  new Order().«constructed»next();
  (new Order).«no_arguments»next();
  (() => new Line())().«immediate»size();
}
""")
    assert found == {
        "super_call": "Special", "super_member": "Special.size", "private": "Deep.#secret",
        "constructor": "Built.constructor", "tagged": "text", "tagged_result": "Order.next",
        "awaited": "Order.next", "constructed": "Order.next", "no_arguments": "Order.next",
        "immediate": "Line.size",
    }  # fmt: skip


def test_comments_write_the_types_of_javascript(many) -> None:
    found = many("""
=== a.js
/** @typedef {import('./option').Option} Option */
/** @typedef {Object} Conf
 * @property {Option} opt */
class Command {
  constructor() {
    /** @type {Option[]} */
    this.options = [];
  }
  /**
   * @param {Option} o
   * @return {Command} this
   */
  add(o) { o.«param»is(); return this; }
  find(a) { return this.options.find((option) => option.«field»is(a)); }
}
/** @param {Conf} c */
const f = (c) => c.opt.«property»is();
=== option.js
class Option { is() {} }
exports.Option = Option;
=== t.ts
import { Option } from './option';
/** @param {Option} o */
export function g(o: any) { o.«written_type_wins»is(); }
""")
    is_ = "Option.is"
    assert found == {
        "param": is_, "field": is_, "property": is_, "written_type_wins": "?receiver",
    }  # fmt: skip


def test_declarations_of_one_name_are_one_thing(one) -> None:
    found = one("""
export namespace util { export const up = () => 1; export class K { m() {} } }
export class Tok { run() {} }
export namespace Tok { export const make = () => new Tok(); }
interface Kit { a(): Tok }
interface Kit { b(): Tok }
function pick(x: string): Tok;
function pick(x: number): util.K;
function pick(x: any): any { return x; }
export function run(kit: Kit) {
  util.«inside»up(); new util.K().«class_inside»m();
  Tok.«merged»make().«merged_result»run(); new Tok().«class_still»run();
  kit.a().«first_part»run(); kit.b().«second_part»run();
  pick('a').«overload»run(); «body»pick(1).«overload_too»m();
}
""")
    assert found == {
        "inside": "up", "class_inside": "K.m", "merged": "make", "merged_result": "Tok.run",
        "class_still": "Tok.run", "first_part": "Tok.run", "second_part": "Tok.run",
        "overload": "Tok.run", "body": "pick", "overload_too": "K.m",
    }  # fmt: skip


def test_a_written_text_rules_out_the_overloads_for_other_texts(one) -> None:
    found = one("""
class Div { fold() {} }
class Link { open() {} }
class Any { stay() {} }
type Tag = 'div' | 'span';
declare function make(tag: Tag): Div;
declare function make(tag: 'a'): Link;
declare function wide(tag: 'a' | Any): Link;
declare function wide(tag: string): Any;
declare function late(tag: 'a'): Link;
declare function late(tag: string): Any;
declare function mixed(tag: 'a' | 1): Link;
declare function mixed(tag: string): Any;
declare function quoted(tag: 'say "hi"' | "it's"): Link;
declare function quoted(tag: string): Any;
export function run(tag: string) {
  mixed('b').«no_number»stay(); quoted('say "hi"').«inner_quotes»open();
  quoted('it\\'s').«escaped»open();
  make('div').«first»fold(); make('a').«second»open();
  wide('div').«not_all_texts»stay(); late('b').«any_text»stay(); late(tag).«no_text»stay();
}
""")
    assert found == {
        "first": "Div.fold", "second": "Link.open", "not_all_texts": "?receiver",
        "any_text": "Any.stay", "no_number": "Any.stay",
        "inner_quotes": "Link.open", "escaped": "?receiver", "no_text": "?receiver",
    }  # fmt: skip


def test_what_nobody_can_tell_stays_unknown(many) -> None:
    found = many("""
=== lib.ts
export class Known { halt() {} }
=== m.ts
import { Base } from './missing';
import { Known } from './lib';
import express from 'express';
class FromUnread extends Base { own() { this.«unread_base»halt(); this.«own_first»own(); } }
class FromPackage extends express.Router { own() { this.«package_base»use(); } }
class Sub extends FromPackage { extra() {} }
class Loop extends (Loop as any) { own() { this.«cycle»halt(); } }
function mixin<T extends new (...a: any[]) => {}>(B: T) { return class extends B { mixed() {} }; }
class Mixed extends mixin(Known) { own() { this.«through_a_mixin»gone(); } }
interface Window { halt(): void }
type Un<T> = T extends Promise<infer U> ? U : never;
type Visitor = { [K in keyof Known]: (x: Known[K]) => void };
function pick<T, K extends keyof T>(from: T, key: K): T[K] { return from[key]; }
export function run(a: any, u: unknown, known: Known, p: FromPackage, un: Un<Promise<Known>>) {
  a.«any»halt();
  (u as any).«unknown»halt();
  known.«no_such_member»gone();
  p.«added_below»extra();
  a['ha' + 'lt'].«computed»call();
  un.«conditional»halt();
  pick({ it: known }, 'it').«by_key»halt();
  const visitor: Visitor = { halt(x) { x.«mapped»halt(); } };
}
""")
    assert found == {
        "unread_base": "?receiver", "own_first": "FromUnread.own", "package_base": "outside",
        "cycle": "?receiver", "through_a_mixin": "?receiver", "any": "?receiver",
        "unknown": "?receiver", "no_such_member": "?receiver", "added_below": "?receiver",
        "computed": "?receiver", "conditional": "?receiver", "by_key": "?receiver",
        "mapped": "?receiver",
    }  # fmt: skip


def test_components_are_run_by_their_tags(many) -> None:
    found = many("""
=== ui.tsx
export function Card(props: { onShow: () => void }) { return <div />; }
export const Memo = memo(Card);
export const menu = { Item: () => <li /> };
=== page.tsx
import { Card, menu } from './ui';
export function Page() {
  const show = () => undefined;
  return <><«tag»Card onShow={show} /><menu.«member_tag»Item /></>;
}
""")
    assert found == {"tag": "Card", "member_tag": "menu.Item"}


def test_a_type_that_grows_with_each_line_ends(one) -> None:
    lines = "\n".join(f"type T{i} = {{ a: T{i - 1}; b: T{i - 1} | T{i - 1}[] }};" for i in range(1, 60))
    found = one("class A { go() {} }\ntype T0 = A;\n" + lines + """
export function run(t: T59, near: T1) { t.a.b.«deep»go(); near.a.«near»go(); }
""")
    assert found["near"] == "A.go"
    assert found["deep"].startswith("?")


def test_facts_hold_no_position(tmp_path: Path) -> None:
    text = _SHOP + "export function run(o: Order) { return o.next().first().size(); }\n"
    before = _parsed(tmp_path, {"m.ts": text})["m.ts"].flow
    from repowise.core.ingestion.type_engine.facts import unpack_bodies, visible_digest

    after = _parsed(tmp_path, {"m.ts": "// moved\n\n" + text})["m.ts"].flow
    assert visible_digest(before) == visible_digest(after)
    assert [b.root for b in unpack_bodies(before)] == [b.root for b in unpack_bodies(after)]


def test_what_is_assigned_at_load_is_declared(many) -> None:
    found = many("""
=== app.js
var app = exports = module.exports = {};
app.init = function init() { this.«own»setup(); };
app.setup = function setup() {};
=== res.js
var res = Object.create(base());
module.exports = res;
res.status = function (code) { return this; };
res.send = function (body) { return this.«beside»status(1); };
=== base.js
function Base() { this.«made_by»go(); }
Base.prototype.go = function () { return this; };
function Child() { Base.call(this); }
util.inherits(Child, Base);
Child.prototype.run = function () { this.«inherited»go(); };
Child.make = () => new Child();
module.exports = Child;
=== lib.js
exports.d = function d() {};
module.exports.e = () => 1;
=== use.js
const { d } = require('./lib'), lib = require('./lib');
var app = require('./app'), res = require('./res'), Child = require('./base');
function main() {
  «destructured»d(); lib.«of_module»e();
  app.«chained_export»init(); res.«exported_first»status(2).«chain»send(1);
  new Child().«instance»run(); Child.«static»make().«static_result»go();
}
""")
    assert found == {
        "own": "setup", "beside": "status", "made_by": "Base.go", "inherited": "Base.go",
        "destructured": "d", "of_module": "e", "chained_export": "init", "exported_first": "status",
        "chain": "send", "instance": "Child.run", "static": "Child.make", "static_result": "Base.go",
    }  # fmt: skip


def test_the_shape_of_the_text_changes_nothing(one) -> None:
    found = one(r"""
class Item { go() {} } class Other { go() {} }
const quote = /['"]/g, open = "(";
export function run(options: { item: Other }, item: Item, kind: string, xs: [Item, Other][]) {
  interface Local { item: Other }
  const config: { item: Other } = { item: new Other() }
  outer: { const inner: Item = make(); inner.«label»go(); }
  switch (kind) { case 'a': { const item: Other = make(); item.«case_block»go(); break; } }
  item.«parameter»go(); options.item.«inline_type»go(); config.item.«inline_local»go();
  for (const [a, b] of xs) b.«pattern»go();
  const later = ({ item }: { item: Other }, [first]: Item[]): Other => { first.«nested»go(); return item; };
  const view = (kind ? item : { item: Item });
  item.«after»go();
}
function make(): any {}
""")
    item, other = "Item.go", "Other.go"
    assert found == {
        "label": item, "case_block": other, "parameter": item, "inline_type": other,
        "inline_local": other, "pattern": other, "nested": item, "after": item,
    }  # fmt: skip


def test_a_name_no_file_declares_is_outside_unless_the_repo_has_one(many) -> None:
    found = many("""
=== a.ts
export function project(x: any) { return x; }
=== b.ts
import { lost } from '#lib';
import { kept } from 'some-package';
export function late() { «own_alias»lost(); «package»kept(); }
export function draw(row: any) { «repo_name»project(row); «library»fetch('x'); «nobody»describe('x'); }
""")
    assert found == {"repo_name": "?receiver", "library": "outside", "nobody": "outside",
                     "own_alias": "?receiver", "package": "outside"}  # fmt: skip


def test_what_a_wrapper_gave_back_is_called_by_its_name(one) -> None:
    found = one("""
function wrap(f: any) { return f; }
const exec = wrap(() => 1);
«top»exec();
function later() { «inside»exec(); }
""")
    assert found == {"top": "exec", "inside": "exec"}


def test_the_type_written_for_an_object_does_not_hide_its_functions(many) -> None:
    found = many("""
=== shape.ts
export interface Shape { area(): Point; stop?(): void }
export class Point { x() {} }
export const square: Shape = { area() { return new Point(); } };
export const table = { row: { cell() {} } } as Record<string, any>;
export let swapped: Shape = { area() { return new Point(); } };
export function swap(other: Shape) { swapped = other; }
export const made: Shape = make({ area() { return new Point(); } });
export default square;
=== use.ts
import whole, { made, square, swapped, table } from './shape';
import * as all from './shape';
square.«named»area().«result»x();
whole.«default»area();
all.square.«space»area();
table.row.«nested»cell();
square.«absent»stop();
swapped.«swapped»area();
made.«made»area();
function f() { square!.«inside»area(); }
""")
    literal = {"named", "default", "space", "inside"}
    assert {found[name] for name in literal} == {"square.area"}
    assert (found["result"], found["nested"]) == ("Point.x", "row.cell")
    assert not {"square.area", "swapped.area", "made.area"} & {
        found[name] for name in ("absent", "swapped", "made")
    }


def test_a_spread_may_replace_the_function_written_before_it(many) -> None:
    found = many("""
=== other.ts
export interface Api { go(): void; rest?(): void }
export const plain = { other() {} };
export const newer = { go() {} };
=== api.ts
import { Api, newer, plain } from './other';
declare const given: any;
declare const typed: Api;
export const open = { go() {}, keep() {}, ...given };
export const wide: Api = { go() {}, ...typed };
export const kept = { ...given, go() {} };
export const same = { go() {}, ...plain };
export const replaced = { go() {}, ...newer };
export const maybe = { go() {}, ...(given ? newer : null) };
=== use.ts
import { kept, maybe, open, replaced, same, wide } from './api';
open.«open»go();
wide.«wide»go();
kept.«kept»go();
same.«same»go();
same.«added»other();
replaced.«replaced»go();
maybe.«maybe»go();
function f(given: any) {
  const local = { go() {}, ...given };
  local.«local»go();
  const last = { ...given, go() {} };
  last.«last»go();
}
""")
    assert {n: found[n] for n in ("kept", "same", "added", "replaced")} == {
        "kept": "kept.go", "same": "same.go", "added": "plain.other", "replaced": "newer.go"
    }
    for name in ("open", "wide", "maybe"):
        assert found[name] == f"?receiver {name}.go"
    assert found["local"] == "?receiver"


def test_a_class_inherits_from_one_that_a_module_requires(many) -> None:
    found = many("""
=== base.js
class Base { run() {} }
module.exports = Base;
=== all.js
const Base = require("./base");
module.exports = { Base, inner: class extends Base { go() { this.«inner»run(); } } };
=== kid.js
const Base = require("./base");
class Kid extends Base { go() { this.«whole»run(); super.«above»run(); } }
module.exports = class extends Base { go() { this.«unnamed»run(); } };
=== other.js
const { Base } = require("./all");
class Other extends Base { go() { this.«part»run(); } }
""")
    assert found == dict.fromkeys(("inner", "whole", "above", "unnamed", "part"), "Base.run")


def test_what_a_commonjs_module_puts_on_its_exports(many) -> None:
    found = many("""
=== own.js
exports.one = function () { exports.«own»two(); };
exports.two = () => { module.exports.«whole»one(); };
=== alias.js
const Topics = module.exports;
Topics.get = async function () { Topics.«aliased»all(); };
Topics.all = () => {};
Topics.own = require("./own");
=== old.js
function Old() {}
Old.prototype.go = function () {};
module.exports = Old;
module.exports.util = function () {};
=== local.js
function f(exports, module) { exports.«given»one(); module.exports.«given2»one(); }
=== use.js
const topics = require("./alias"), Old = require("./old"), { util } = require("./old");
topics.«used»get(); topics.own.«through»two();
«picked»util(); Old.«added»util(); new Old().«made»go();
""")
    assert found == {
        "own": "two", "whole": "one", "aliased": "Topics.all", "used": "Topics.get", "through": "two",
        "picked": "util", "added": "util", "made": "Old.go", "given": "?receiver", "given2": "?receiver",
    }  # fmt: skip


def test_a_function_with_callbacks_inside_is_found_by_its_own_name(one) -> None:
    found = one("""
export function useStore() {
  function first() { list.forEach((x) => { log(() => x); }); }
  const second = () => { list.map((x) => x); };
  «inside»first();
  return { first, second };
}
const { first, second } = useStore();
«declared»first();
«kept»second();
""")
    assert found == {
        "inside": "useStore.first", "declared": "useStore.first", "kept": "useStore.second",
    }  # fmt: skip


def test_a_function_inside_another_sees_the_ones_written_after_it(one) -> None:
    found = one("""
export function useStore() {
  function first() { «later»second(); }
  function second() { «earlier»first(); }
  return { first, second };
}
""")
    assert found == {"later": "useStore.second", "earlier": "useStore.first"}


def test_modules_that_export_each_other_are_each_looked_through_once(many) -> None:
    ring = [f"m{i}" for i in range(12)]
    files = "".join(
        f"=== {name}.ts\n" + "".join(f"export * from './{o}';\n" for o in ring if o != name)
        for name in ring
    )
    found = many(files + """=== last.ts
export function run() {}
export * from './m0';
=== m12.ts
export * from './m3';
export * from './last';
export * from 'a-package';
=== use.ts
import { absent, run } from './m12';
import { nothing } from './m0';
«found»run(); «package»absent(); «nothing»nothing();
""")
    assert found["found"] == "run"
    assert "run" not in (found["package"], found["nothing"])


def test_what_is_asked_of_a_barrel_grows_with_its_users(tmp_path: Path) -> None:
    def asked(size: int) -> int:
        files = {f"kit/m{i}.ts": f"export function f{i}() {{}}\n" for i in range(size)}
        stars = [f"./m{i}" for i in range(size)] + [f"./absent{i}" for i in range(size)]
        files["kit/index.ts"] = "".join(f"export * from '{star}';\n" for star in stars)
        for i in range(size):
            files[f"use{i}.ts"] = f"import {{ f{i}, g{i} }} from './kit';\nf{i}();\ng{i}();\n"
        parsed = _parsed(tmp_path / str(size), files)
        engine = CallResolver(parsed, {path: set() for path in parsed})._engine_for("use0.ts")
        assert engine.answers("use0.ts")[32].symbols
        for path in files:
            engine.answers(path)
        return sum(map(len, engine.reads.reads.values()))

    assert asked(80) < 2.5 * asked(40)

"""Small repositories, one per language, and edits that move other files' edges.

Every repository has the same shape: two unrelated types with a ``run`` method,
a class with a base and one with a field, a variable, functions that say what
they return and functions that do not, one file that calls through all of them,
and files that have nothing to do with it. An :class:`Edit` is one change to one
repository. Edits touch separate text, so any set of them can be on at once
(:func:`render`). To cover a language, add an entry to :data:`LANGUAGES`. To
cover a new kind of change, add it to :data:`KINDS` and give each language an
edit of that kind.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

#: What an edit changes. ``body`` leaves every declaration as it was.
KINDS = (
    "rename",
    "duplicate",
    "delete",
    "return_type",
    "field_type",
    "base_class",
    "imports",
    "initialiser",
    "body",
    "move_file",
    "add_file",
    "remove_file",
)


@dataclass(frozen=True)
class Edit:
    """One change: text swapped or appended in place, files added, moved or removed."""

    kind: str
    swap: tuple[tuple[str, str, str], ...] = ()  # (path, old, new)
    append: tuple[tuple[str, str], ...] = ()  # (path, text)
    add: tuple[tuple[str, str], ...] = ()  # (path, text)
    move: tuple[tuple[str, str], ...] = ()  # (path, new path)
    remove: tuple[str, ...] = ()


@dataclass(frozen=True)
class Language:
    """One language's repository, its edits, and the kinds it has no form of."""

    files: Mapping[str, str]
    edits: tuple[Edit, ...]
    without: frozenset[str] = frozenset()


def render(language: Language, active: Collection[str]) -> dict[str, str]:
    """The repository's files with the edits of the *active* kinds applied."""
    files = dict(language.files)
    edits = [e for e in language.edits if e.kind in active]
    for edit in edits:
        for path, old, new in edit.swap:
            assert files[path].count(old) == 1, f"{edit.kind}: {old!r} is not once in {path}"
            files[path] = files[path].replace(old, new)
        for path, text in edit.append:
            files[path] += text
        files.update(edit.add)
    for edit in edits:
        for path, new_path in edit.move:
            files[new_path] = files.pop(path)
        for path in edit.remove:
            del files[path]
    return files


def _files(text: str) -> dict[str, str]:
    """``{path: text}`` from blocks that each open with an ``=== path`` line."""
    blocks = (block.partition("\n") for block in text.split("=== ")[1:])
    return {path: body for path, _, body in blocks}


def _swap(kind: str, path: str, old: str, new: str) -> Edit:
    return Edit(kind, swap=((path, old, new),))


_PYTHON = Language(
    _files("""
=== app/__init__.py
=== app/types.py
class Foo:
    def run(self):
        return 1

class Bar:
    def run(self):
        return 2
=== app/bases.py
class Base:
    def save(self):
        return 1

class Other:
    def save(self):
        return 2
=== app/child.py
from app.bases import Base, Other

class Child(Base):
    pass
=== app/holder.py
from app.types import Bar, Foo

class Holder:
    def __init__(self):
        self.item = Foo()
=== app/state.py
from app.types import Bar, Foo

root = Foo()
=== app/make.py
from app.types import Bar, Foo

def typed() -> Foo:
    return build()

def untyped():
    return Foo()
=== app/util.py
def clean(text):
    return text

def trim(text):
    return text
=== app/hub.py
from app.util import clean as tidy
=== app/extra.py
def ping():
    return 0
=== app/use.py
from app.child import Child
from app.holder import Holder
from app.hub import tidy
from app.make import typed, untyped
from app.state import root
from app.util import clean, trim

def use():
    root.run()
    Holder().item.run()
    a = typed()
    a.run()
    b = untyped()
    b.run()
    Child().save()
    tidy(clean(trim("x")))
=== app/loose.py
def loose():
    return ping()
"""),
    (
        _swap("rename", "app/util.py", "def clean(", "def scrub("),
        Edit("duplicate", append=(("app/child.py", "\ndef ping():\n    return 1\n"),)),
        _swap("delete", "app/util.py", "def trim(text):\n    return text\n", ""),
        _swap("return_type", "app/make.py", "typed() -> Foo", "typed() -> Bar"),
        _swap("field_type", "app/holder.py", "self.item = Foo()", "self.item = Bar()"),
        _swap("base_class", "app/child.py", "Child(Base)", "Child(Other)"),
        _swap("imports", "app/hub.py", "clean as tidy", "trim as tidy"),
        _swap("initialiser", "app/state.py", "root = Foo()", "root = Bar()"),
        _swap("body", "app/make.py", "return Foo()", "return Bar()"),
        Edit("move_file", move=(("app/bases.py", "app/roots.py"),)),
        Edit("add_file", add=(("app/more.py", "def ping():\n    return 2\n"),)),
        Edit("remove_file", remove=("app/extra.py",)),
    ),
)

_TYPESCRIPT = Language(
    _files("""
=== src/types.ts
export class Foo { run() { return 1; } }
export class Bar { run() { return 2; } }
=== src/bases.ts
export class Base { save() { return 1; } }
export class Other { save() { return 2; } }
=== src/child.ts
import { Base, Other } from './bases';
export class Child extends Base {}
=== src/holder.ts
import { Bar, Foo } from './types';
export class Holder { item: Foo = make(); }
=== src/state.ts
import { Bar, Foo } from './types';
export const root = new Foo();
=== src/make.ts
import { Bar, Foo } from './types';
export function typed(): Foo { return build(); }
export function untyped() { return new Foo(); }
=== src/util.ts
export function clean(s: string) { return s; }
export function trim(s: string) { return s; }
=== src/hub.ts
export { clean as tidy } from './util';
=== src/extra.ts
export function ping() { return 0; }
=== src/use.ts
import { Child } from './child';
import { Holder } from './holder';
import { tidy } from './hub';
import { typed, untyped } from './make';
import { root } from './state';
import { clean, trim } from './util';
export function use() {
  root.run();
  new Holder().item.run();
  const a = typed();
  a.run();
  const b = untyped();
  b.run();
  new Child().save();
  tidy(clean(trim('x')));
}
=== src/loose.ts
export function loose() { return ping(); }
"""),
    (
        _swap("rename", "src/util.ts", "function clean(", "function scrub("),
        Edit("duplicate", append=(("src/child.ts", "export function ping() { return 1; }\n"),)),
        _swap("delete", "src/util.ts", "export function trim(s: string) { return s; }\n", ""),
        _swap("return_type", "src/make.ts", "typed(): Foo", "typed(): Bar"),
        _swap("field_type", "src/holder.ts", "item: Foo", "item: Bar"),
        _swap("base_class", "src/child.ts", "extends Base", "extends Other"),
        _swap("imports", "src/hub.ts", "clean as tidy", "trim as tidy"),
        _swap("initialiser", "src/state.ts", "new Foo()", "new Bar()"),
        _swap("body", "src/make.ts", "return new Foo()", "return new Bar()"),
        Edit("move_file", move=(("src/bases.ts", "src/roots.ts"),)),
        Edit("add_file", add=(("src/more.ts", "export function ping() { return 2; }\n"),)),
        Edit("remove_file", remove=("src/extra.ts",)),
    ),
)

_JAVASCRIPT = Language(
    _files("""
=== lib/types.js
export class Foo { run() { return 1; } }
export class Bar { run() { return 2; } }
=== lib/bases.js
export class Base { save() { return 1; } }
export class Other { save() { return 2; } }
=== lib/child.js
import { Base, Other } from './bases.js';
export class Child extends Base {}
=== lib/holder.js
import { Bar, Foo } from './types.js';
export class Holder { item = new Foo(); }
=== lib/state.js
import { Bar, Foo } from './types.js';
export const root = new Foo();
=== lib/make.js
import { Bar, Foo } from './types.js';
export function untyped() { return new Foo(); }
=== lib/util.js
export function clean(s) { return s; }
export function trim(s) { return s; }
=== lib/hub.js
export { clean as tidy } from './util.js';
=== lib/extra.js
export function ping() { return 0; }
=== lib/use.js
import { Child } from './child.js';
import { Holder } from './holder.js';
import { tidy } from './hub.js';
import { untyped } from './make.js';
import { root } from './state.js';
import { clean, trim } from './util.js';
export function use() {
  root.run();
  new Holder().item.run();
  const b = untyped();
  b.run();
  new Child().save();
  tidy(clean(trim('x')));
}
=== lib/loose.js
export function loose() { return ping(); }
"""),
    (
        _swap("rename", "lib/util.js", "function clean(", "function scrub("),
        Edit("duplicate", append=(("lib/child.js", "export function ping() { return 1; }\n"),)),
        _swap("delete", "lib/util.js", "export function trim(s) { return s; }\n", ""),
        _swap("field_type", "lib/holder.js", "item = new Foo()", "item = new Bar()"),
        _swap("base_class", "lib/child.js", "extends Base", "extends Other"),
        _swap("imports", "lib/hub.js", "clean as tidy", "trim as tidy"),
        _swap("initialiser", "lib/state.js", "new Foo()", "new Bar()"),
        _swap("body", "lib/make.js", "return new Foo()", "return new Bar()"),
        Edit("move_file", move=(("lib/bases.js", "lib/roots.js"),)),
        Edit("add_file", add=(("lib/more.js", "export function ping() { return 2; }\n"),)),
        Edit("remove_file", remove=("lib/extra.js",)),
    ),
    without=frozenset({"return_type"}),
)

_SVELTE = Language(
    _files("""
=== src/types.ts
export class Foo { run() { return 1; } }
export class Bar { run() { return 2; } }
=== src/bases.ts
export class Base { save() { return 1; } }
export class Other { save() { return 2; } }
=== src/Kinds.svelte
<script module lang="ts">
  import { Base, Other } from './bases';
  import { Bar, Foo } from './types';
  export class Child extends Base {}
  export class Holder { item: Foo = make(); }
  export const root = new Foo();
  export function typed(): Foo { return build(); }
</script>
=== src/Util.svelte
<script module lang="ts">
  export function clean(s: string) { return s; }
  export function trim(s: string) { return s; }
</script>
<slot />
=== src/hub.ts
export { default as Fancy } from './Card.svelte';
export { tidy } from './Names.svelte';
=== src/Names.svelte
<script module lang="ts">
  export { clean as tidy } from './Util.svelte';
</script>
=== src/Card.svelte
<script lang="ts">
  import { trim } from './Util.svelte';
  export let title = '';
</script>
<h1>{trim(title)}</h1>
=== src/Extra.svelte
<script module lang="ts">
  export function ping() { return 0; }
</script>
=== src/use.ts
import Card from './Card.svelte';
import { Fancy, tidy } from './hub';
import { Child, root, typed } from './Kinds.svelte';
import { clean, trim } from './Util.svelte';
export function use(target: Element) {
  new Card({ target });
  new Fancy({ target });
  root.run();
  typed().run();
  new Child().save();
  tidy(clean(trim('x')));
}
=== src/Page.svelte
<script lang="ts">
  import Card from './Card.svelte';
  import Extra from './Extra.svelte';
  import { Fancy, tidy } from './hub';
  import { Child, Holder, root, typed } from './Kinds.svelte';
  import { clean, trim } from './Util.svelte';
  function use() {
    root.run();
    new Holder().item.run();
    const a = typed();
    a.run();
    new Child().save();
    return tidy(clean(trim('x')));
  }
</script>
<Card title={trim('a')} on:click={use} />
<Fancy />
{#if tidy('b')}<Extra />{/if}
=== src/Loose.svelte
<script lang="ts">
  function loose() { return ping(); }
</script>
<Badge on:click={loose} />
"""),
    (
        _swap("rename", "src/Util.svelte", "function clean(", "function scrub("),
        _swap("duplicate", "src/Card.svelte", "<h1>", "<script module>export function ping() {}</script>\n<h1>"),
        _swap("delete", "src/Util.svelte", "  export function trim(s: string) { return s; }\n", ""),
        _swap("return_type", "src/Kinds.svelte", "typed(): Foo", "typed(): Bar"),
        _swap("field_type", "src/Kinds.svelte", "item: Foo", "item: Bar"),
        _swap("base_class", "src/Kinds.svelte", "extends Base", "extends Other"),
        _swap("imports", "src/Names.svelte", "clean as tidy", "trim as tidy"),
        _swap("initialiser", "src/Kinds.svelte", "new Foo()", "new Bar()"),
        _swap("body", "src/Page.svelte", "<Card title={trim('a')} on:click={use} />", "<Card />"),
        Edit("move_file", move=(("src/Card.svelte", "src/Panel.svelte"),)),
        Edit("add_file", add=(("src/Badge.svelte", "<b>new</b>\n"),)),
        Edit("remove_file", remove=("src/Extra.svelte",)),
    ),
)

_ASTRO = Language(
    _files("""
=== package.json
{"name": "site", "dependencies": {"astro": "5"}}
=== src/types.ts
export class Foo { run() { return 1; } }
export class Bar { run() { return 2; } }
=== src/bases.ts
export class Base { save() { return 1; } }
export class Other { save() { return 2; } }
=== src/Kinds.astro
---
import { Base, Other } from './bases';
import { Bar, Foo } from './types';
export class Child extends Base {}
export class Holder { item: Foo = make(); }
export const root = new Foo();
export function typed(): Foo { return build(); }
---
=== src/Util.astro
---
export function clean(s: string) { return s; }
export function trim(s: string) { return s; }
---
<slot />
=== src/hub.ts
export { default as Fancy } from './site-card.astro';
export { tidy } from './Names.astro';
=== src/Names.astro
---
export { clean as tidy } from './Util.astro';
---
=== src/site-card.astro
---
import { trim } from './Util.astro';
const title = trim(Astro.props.title);
---
<h1>{title}</h1>
=== src/Extra.astro
---
export function ping() { return 0; }
---
=== src/use.ts
import Card from './site-card.astro';
import { Fancy, tidy } from './hub';
import { Child, root, typed } from './Kinds.astro';
import { clean, trim } from './Util.astro';
export function use() {
  Card({});
  Fancy({});
  root.run();
  typed().run();
  new Child().save();
  tidy(clean(trim('x')));
}
=== src/pages/index.astro
---
import Card from '../site-card.astro';
import Extra from '../Extra.astro';
import { Fancy, tidy } from '../hub';
import { Child, Holder, root, typed } from '../Kinds.astro';
import { clean, trim } from '../Util.astro';
function use() {
  root.run();
  new Holder().item.run();
  const a = typed();
  a.run();
  new Child().save();
  return tidy(clean(trim('x')));
}
---
<Card title={use()} />
<Fancy />
{ok && <Extra />}
<script>
  import { clean } from '../Util.astro';
  clean('y');
</script>
=== src/Loose.astro
---
const loose = ping();
---
<Badge />
"""),
    (
        _swap("rename", "src/Util.astro", "function clean(", "function scrub("),
        _swap("duplicate", "src/site-card.astro", "const title", "export function ping() {}\nconst title"),
        _swap("delete", "src/Util.astro", "export function trim(s: string) { return s; }\n", ""),
        _swap("return_type", "src/Kinds.astro", "typed(): Foo", "typed(): Bar"),
        _swap("field_type", "src/Kinds.astro", "item: Foo", "item: Bar"),
        _swap("base_class", "src/Kinds.astro", "extends Base", "extends Other"),
        _swap("imports", "src/Names.astro", "clean as tidy", "trim as tidy"),
        _swap("initialiser", "src/Kinds.astro", "new Foo()", "new Bar()"),
        _swap("body", "src/pages/index.astro", "<Card title={use()} />", "<Card />"),
        Edit("move_file", move=(("src/site-card.astro", "src/site-panel.astro"),)),
        Edit("add_file", add=(("src/Badge.astro", "<b>new</b>\n"),)),
        Edit("remove_file", remove=("src/Extra.astro",)),
    ),
)

_GO = Language(
    _files("""
=== go.mod
module example.com/x

go 1.21
=== types.go
package x

type Foo struct{}

func (f *Foo) Run() {}

type Bar struct{}

func (b *Bar) Run() {}
=== bases.go
package x

type Base struct{}

func (b *Base) Save() {}

type Other struct{}

func (o *Other) Save() {}
=== child.go
package x

type Child struct {
	Base
}
=== holder.go
package x

type Holder struct {
	Item *Foo
}
=== state.go
package x

var Root = &Foo{}
=== alias.go
package x

var Second = Root
=== make.go
package x

func Typed() *Foo { return nil }
=== util/util.go
package util

func Clean() {}

func Trim() {}
=== other/util.go
package util

func Clean() {}

func Trim() {}
=== extra.go
package x

func Ping() {}
=== use.go
package x

import "example.com/x/util"

func Use(h *Holder, c *Child) {
	Root.Run()
	h.Item.Run()
	a := Typed()
	a.Run()
	c.Save()
	util.Clean()
	util.Trim()
}
=== far.go
package x

func Far() {
	Second.Run()
}
=== loose.go
package x

func Loose() {
	Ping()
}
=== job.go
package x

type Runner interface {
	Run()
}
"""),
    (
        _swap("rename", "util/util.go", "func Clean(", "func Scrub("),
        Edit("duplicate", append=(("child.go", "\nfunc Ping() {}\n"),)),
        _swap("delete", "util/util.go", "func Trim() {}\n", ""),
        _swap("return_type", "make.go", "Typed() *Foo", "Typed() *Bar"),
        _swap("field_type", "holder.go", "Item *Foo", "Item *Bar"),
        _swap("base_class", "child.go", "\tBase\n", "\tOther\n"),
        _swap("imports", "use.go", "example.com/x/util", "example.com/x/other"),
        _swap("initialiser", "state.go", "&Foo{}", "&Bar{}"),
        _swap("body", "loose.go", "\tPing()\n", "\tTyped().Run()\n"),
        Edit("move_file", move=(("bases.go", "roots.go"),)),
        Edit("add_file", add=(("more.go", "package x\n\nfunc Ping() {}\n"),)),
        Edit("remove_file", remove=("extra.go",)),
    ),
)

_RUST = Language(
    _files("""
=== Cargo.toml
[package]
name = "x"
version = "0.1.0"
edition = "2021"
=== src/lib.rs
pub mod bases;
pub mod child;
pub mod extra;
pub mod holder;
pub mod hub;
pub mod loose;
pub mod make;
pub mod state;
pub mod types;
pub mod usage;
pub mod util;
=== src/types.rs
pub struct Foo;
impl Foo { pub fn run(&self) {} }
pub struct Bar;
impl Bar { pub fn run(&self) {} }
=== src/bases.rs
pub trait Base { fn save(&self) {} }
pub trait Other { fn save(&self) {} }
=== src/child.rs
use crate::bases::{Base, Other};
pub struct Child;
impl Base for Child {}
=== src/holder.rs
use crate::types::{Bar, Foo};
pub struct Holder { pub item: Foo }
=== src/state.rs
use crate::types::{Bar, Foo};
pub static ROOT: Foo = Foo;
=== src/make.rs
use crate::types::{Bar, Foo};
pub fn typed() -> Foo { todo!() }
pub fn count() -> usize { one() }
fn one() -> usize { 1 }
fn two() -> usize { 2 }
=== src/util.rs
pub fn clean() {}
pub fn trim() {}
=== src/hub.rs
pub use crate::util::clean as tidy;
=== src/extra.rs
pub fn ping() {}
=== src/usage.rs
use crate::child::Child;
use crate::holder::Holder;
use crate::hub::tidy;
use crate::make::typed;
use crate::state::ROOT;
use crate::util::{clean, trim};
pub fn go(h: Holder, c: Child) {
    ROOT.run();
    h.item.run();
    let a = typed();
    a.run();
    c.save();
    tidy();
    clean();
    trim();
}
=== src/loose.rs
use crate::extra::ping;
pub fn loose() { ping(); }
"""),
    (
        _swap("rename", "src/util.rs", "fn clean(", "fn scrub("),
        Edit("duplicate", append=(("src/child.rs", "pub fn trim() {}\n"),)),
        _swap("delete", "src/util.rs", "pub fn trim() {}\n", ""),
        _swap("return_type", "src/make.rs", "typed() -> Foo", "typed() -> Bar"),
        _swap("field_type", "src/holder.rs", "item: Foo", "item: Bar"),
        _swap("base_class", "src/child.rs", "impl Base for", "impl Other for"),
        _swap("imports", "src/hub.rs", "util::clean as", "util::trim as"),
        _swap("initialiser", "src/state.rs", "ROOT: Foo = Foo", "ROOT: Bar = Bar"),
        _swap("body", "src/make.rs", "{ one() }", "{ two() }"),
        Edit(
            "move_file",
            swap=(("src/lib.rs", "pub mod bases;", "pub mod roots;"),),
            move=(("src/bases.rs", "src/roots.rs"),),
        ),
        Edit("add_file", add=(("src/more.rs", "pub fn ping() {}\n"),)),
        Edit("remove_file", remove=("src/extra.rs",)),
    ),
)

_C = Language(
    _files("""
=== types.h
#ifndef TYPES_H
#define TYPES_H
struct foo { int (*run)(void); };
struct bar { int (*run)(void); };
#endif
=== holder.h
#include "types.h"
struct holder { struct foo *item; };
=== state.c
#include "make.h"
static int limit = 1;
int state(void) { return limit; }
=== make.h
#include "types.h"
struct foo *typed(void);
int count(void);
=== make.c
#include "make.h"
static int one(void) { return 1; }
static int two(void) { return 2; }
struct foo *typed(void) { return 0; }
int count(void) { return one(); }
=== util.h
void clean(void);
void trim(void);
=== util.c
#include "util.h"
void clean(void) {}
void trim(void) {}
=== hub.h
#include "util.h"
=== extra.c
void ping(void) {}
=== use.c
#include "holder.h"
#include "hub.h"
#include "make.h"
void use(struct holder *h) {
  h->item->run();
  typed()->run();
  clean();
  trim();
  count();
}
=== loose.c
void ping(void);
void loose(void) { ping(); }
"""),
    (
        _swap("rename", "util.c", "void clean(", "void scrub("),
        Edit("duplicate", append=(("state.c", "void ping(void) {}\n"),)),
        _swap("delete", "util.c", "void trim(void) {}\n", ""),
        _swap("return_type", "make.h", "struct foo *typed", "struct bar *typed"),
        _swap("field_type", "holder.h", "struct foo *item", "struct bar *item"),
        _swap("imports", "hub.h", "util.h", "make.h"),
        _swap("initialiser", "state.c", "limit = 1", "limit = 2"),
        _swap("body", "make.c", "return one()", "return two()"),
        Edit("move_file", move=(("types.h", "kinds.h"),)),
        Edit("add_file", add=(("more.c", "void ping(void) {}\n"),)),
        Edit("remove_file", remove=("extra.c",)),
    ),
    without=frozenset({"base_class"}),
)

_CPP = Language(
    _files("""
=== types.hpp
#pragma once
class Foo { public: void run() {} };
class Bar { public: void run() {} };
=== bases.hpp
#pragma once
class Base { public: void save() {} };
class Other { public: void save() {} };
=== child.hpp
#pragma once
#include "bases.hpp"
class Child : public Base {};
=== holder.hpp
#pragma once
#include "types.hpp"
class Holder { public: Foo item; };
=== state.hpp
#pragma once
#include "types.hpp"
inline Foo root = Foo();
=== make.hpp
#pragma once
#include "types.hpp"
inline Foo typed() { return build(); }
inline auto untyped() { return Foo(); }
=== util.hpp
#pragma once
void clean();
void trim();
=== util.cpp
#include "util.hpp"
void clean() {}
void trim() {}
=== hub.hpp
#pragma once
#include "util.hpp"
=== extra.cpp
void ping() {}
=== use.cpp
#include "child.hpp"
#include "holder.hpp"
#include "hub.hpp"
#include "make.hpp"
#include "state.hpp"
void use() {
  root.run();
  Holder h;
  h.item.run();
  auto a = typed();
  a.run();
  auto b = untyped();
  b.run();
  Child c;
  c.save();
  clean();
  trim();
}
=== loose.cpp
void ping();
void loose() { ping(); }
"""),
    (
        _swap("rename", "util.cpp", "void clean(", "void scrub("),
        Edit("duplicate", append=(("util.cpp", "void ping() {}\n"),)),
        _swap("delete", "util.cpp", "void trim() {}\n", ""),
        _swap("return_type", "make.hpp", "Foo typed()", "Bar typed()"),
        _swap("field_type", "holder.hpp", "Foo item", "Bar item"),
        _swap("base_class", "child.hpp", "public Base", "public Other"),
        _swap("imports", "hub.hpp", "util.hpp", "make.hpp"),
        _swap("initialiser", "state.hpp", "Foo root = Foo()", "Bar root = Bar()"),
        _swap("body", "make.hpp", "return Foo()", "return Bar()"),
        Edit("move_file", move=(("bases.hpp", "roots.hpp"),)),
        Edit("add_file", add=(("more.cpp", "void ping() {}\n"),)),
        Edit("remove_file", remove=("extra.cpp",)),
    ),
)

_JAVA = Language(
    _files("""
=== p/Foo.java
package p;
public class Foo { void run() {} }
=== p/Bar.java
package p;
public class Bar { void run() {} }
=== p/Base.java
package p;
public class Base { void save() {} }
=== p/Other.java
package p;
public class Other { void save() {} }
=== p/Child.java
package p;
public class Child extends Base {}
=== p/Holder.java
package p;
public class Holder { Foo item; }
=== p/State.java
package p;
public class State { static final Foo ROOT = new Foo(); }
=== p/Make.java
package p;
public class Make {
    static Foo typed() { return null; }
    static int count() { return one(); }
    static int one() { return 1; }
    static int two() { return 2; }
}
=== a/Util.java
package a;
public class Util {
    public static void clean() {}
    public static void trim() {}
}
=== b/Util.java
package b;
public class Util {
    public static void clean() {}
    public static void trim() {}
}
=== p/Extra.java
package p;
public class Extra { static void ping() {} }
=== p/Use.java
package p;
import a.Util;
public class Use {
    void use(Holder h) {
        State.ROOT.run();
        h.item.run();
        Make.typed().run();
        new Child().save();
        Util.clean();
        Util.trim();
    }
}
=== p/Loose.java
package p;
public class Loose { void loose() { Extra.ping(); } }
"""),
    (
        _swap("rename", "a/Util.java", "void clean(", "void scrub("),
        Edit("duplicate", append=(("p/Child.java", "class Extra { static void ping() {} }\n"),)),
        _swap("delete", "a/Util.java", "    public static void trim() {}\n", ""),
        _swap("return_type", "p/Make.java", "Foo typed()", "Bar typed()"),
        _swap("field_type", "p/Holder.java", "Foo item", "Bar item"),
        _swap("base_class", "p/Child.java", "extends Base", "extends Other"),
        _swap("imports", "p/Use.java", "import a.Util", "import b.Util"),
        _swap("initialiser", "p/State.java", "Foo ROOT = new Foo()", "Bar ROOT = new Bar()"),
        _swap("body", "p/Make.java", "return one()", "return two()"),
        Edit("move_file", move=(("p/Base.java", "q/Base.java"),)),
        Edit("add_file", add=(("q/Extra.java", "package p;\nclass Extra { void ping() {} }\n"),)),
        Edit("remove_file", remove=("p/Extra.java",)),
    ),
)

_KOTLIN = Language(
    _files("""
=== p/Types.kt
package p
class Foo { fun run() {} }
class Bar { fun run() {} }
=== p/Bases.kt
package p
open class Base { fun save() {} }
open class Other { fun save() {} }
=== p/Child.kt
package p
class Child : Base()
=== p/Holder.kt
package p
class Holder { val item: Foo = build() }
=== p/State.kt
package p
val root = Foo()
=== p/Make.kt
package p
fun typed(): Foo = build()
fun untyped() = Foo()
=== a/Util.kt
package a
fun clean() {}
fun trim() {}
=== b/Util.kt
package b
fun clean() {}
fun trim() {}
=== p/Extra.kt
package p
fun ping() {}
=== p/Use.kt
package p
import a.clean
import a.trim
fun use(h: Holder) {
    root.run()
    h.item.run()
    val a = typed()
    a.run()
    val b = untyped()
    b.run()
    Child().save()
    clean()
    trim()
}
=== p/Loose.kt
package p
fun loose() { ping() }
"""),
    (
        _swap("rename", "a/Util.kt", "fun clean(", "fun scrub("),
        Edit("duplicate", append=(("p/Child.kt", "fun ping() {}\n"),)),
        _swap("delete", "a/Util.kt", "fun trim() {}\n", ""),
        _swap("return_type", "p/Make.kt", "typed(): Foo", "typed(): Bar"),
        _swap("field_type", "p/Holder.kt", "item: Foo", "item: Bar"),
        _swap("base_class", "p/Child.kt", ": Base()", ": Other()"),
        _swap("imports", "p/Use.kt", "import a.clean", "import b.clean"),
        _swap("initialiser", "p/State.kt", "root = Foo()", "root = Bar()"),
        _swap("body", "p/Make.kt", "untyped() = Foo()", "untyped() = Bar()"),
        Edit("move_file", move=(("p/Bases.kt", "p/Roots.kt"),)),
        Edit("add_file", add=(("p/More.kt", "package p\nfun ping() {}\n"),)),
        Edit("remove_file", remove=("p/Extra.kt",)),
    ),
)

_CSHARP = Language(
    _files("""
=== App.csproj
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup>
</Project>
=== Types.cs
namespace P;
public class Foo { public void Run() {} }
public class Bar { public void Run() {} }
=== Bases.cs
namespace P;
public class Base { public void Save() {} }
public class Other { public void Save() {} }
=== Child.cs
namespace P;
public class Child : Base { }
=== Holder.cs
namespace P;
public class Holder { public Foo Item; }
=== State.cs
namespace P;
public static class State { public static readonly Foo Root = new Foo(); }
=== Make.cs
namespace P;
public static class Make {
    public static Foo Typed() => null;
    public static int Count() => One();
    static int One() => 1;
    static int Two() => 2;
}
=== A/Util.cs
namespace A;
public static class Util {
    public static void Clean() {}
    public static void Trim() {}
}
=== B/Util.cs
namespace B;
public static class Util {
    public static void Clean() {}
    public static void Trim() {}
}
=== Extra.cs
namespace P;
public static class Extra { public static void Ping() {} }
=== Use.cs
using A;
namespace P;
public class Use {
    void Go(Holder h) {
        State.Root.Run();
        h.Item.Run();
        var a = Make.Typed();
        a.Run();
        new Child().Save();
        Util.Clean();
        Util.Trim();
    }
}
=== Loose.cs
namespace P;
public class Loose { void Go() { Extra.Ping(); } }
"""),
    (
        _swap("rename", "A/Util.cs", "void Clean(", "void Scrub("),
        Edit("duplicate", append=(("Child.cs", "class Extra { static void Ping() {} }\n"),)),
        _swap("delete", "A/Util.cs", "    public static void Trim() {}\n", ""),
        _swap("return_type", "Make.cs", "Foo Typed()", "Bar Typed()"),
        _swap("field_type", "Holder.cs", "Foo Item", "Bar Item"),
        _swap("base_class", "Child.cs", ": Base", ": Other"),
        _swap("imports", "Use.cs", "using A;", "using B;"),
        _swap("initialiser", "State.cs", "Foo Root = new Foo()", "Bar Root = new Bar()"),
        _swap("body", "Make.cs", "Count() => One()", "Count() => Two()"),
        Edit("move_file", move=(("Bases.cs", "Roots.cs"),)),
        Edit("add_file", add=(("More.cs", "namespace P;\nclass Extra { void Ping() {} }\n"),)),
        Edit("remove_file", remove=("Extra.cs",)),
    ),
)

_PHP = Language(
    _files(r"""
=== composer.json
{"name": "x/x", "autoload": {"psr-4": {"App\\": "src/"}}}
=== src/Foo.php
<?php
namespace App;
class Foo { public function run() {} }
=== src/Bar.php
<?php
namespace App;
class Bar { public function run() {} }
=== src/Base.php
<?php
namespace App;
class Base { public function save() {} }
=== src/Other.php
<?php
namespace App;
class Other { public function save() {} }
=== src/Child.php
<?php
namespace App;
class Child extends Base {}
=== src/Holder.php
<?php
namespace App;
class Holder { public Foo $item; }
=== src/State.php
<?php
namespace App;
class State { public static Foo $root; }
=== src/Make.php
<?php
namespace App;
class Make {
    public static function typed(): Foo { return build(); }
    public static function untyped() { return new Foo(); }
}
=== src/A/Util.php
<?php
namespace App\A;
class Util {
    public static function clean() {}
    public static function trim() {}
}
=== src/B/Util.php
<?php
namespace App\B;
class Util {
    public static function clean() {}
    public static function trim() {}
}
=== src/Extra.php
<?php
namespace App;
class Extra { public static function ping() {} }
=== src/UseAll.php
<?php
namespace App;
use App\A\Util;
class UseAll {
    public function go(Holder $h) {
        State::$root->run();
        $h->item->run();
        $a = Make::typed();
        $a->run();
        $b = Make::untyped();
        $b->run();
        $c = new Child();
        $c->save();
        Util::clean();
        Util::trim();
    }
}
=== src/Loose.php
<?php
namespace App;
class Loose { public function go() { Extra::ping(); } }
"""),
    (
        _swap("rename", "src/A/Util.php", "function clean(", "function scrub("),
        Edit(
            "duplicate",
            append=(("src/Child.php", "class Extra { static function ping() {} }\n"),),
        ),
        _swap("delete", "src/A/Util.php", "    public static function trim() {}\n", ""),
        _swap("return_type", "src/Make.php", "typed(): Foo", "typed(): Bar"),
        _swap("field_type", "src/Holder.php", "Foo $item", "Bar $item"),
        _swap("base_class", "src/Child.php", "extends Base", "extends Other"),
        _swap("imports", "src/UseAll.php", r"use App\A\Util", r"use App\B\Util"),
        _swap("initialiser", "src/State.php", "static Foo $root", "static Bar $root"),
        _swap("body", "src/Make.php", "return new Foo()", "return new Bar()"),
        Edit("move_file", move=(("src/Base.php", "src/Roots/Base.php"),)),
        Edit(
            "add_file",
            add=(
                (
                    "src/More.php",
                    "<?php\nnamespace App;\nclass Extra { static function ping() {} }\n",
                ),
            ),
        ),
        Edit("remove_file", remove=("src/Extra.php",)),
    ),
)

_SHELL = Language(
    _files("""
=== bin/run.sh
#!/bin/bash
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
source "$SCRIPT_DIR/../lib/log.sh"
. ../lib/util
main() {
  log_info start
  2fa_check
  copy-all
  ping_host
}
main "$@"
=== bin/deploy.sh
source $ROOT/lib/net.sh
source ../lib/late.sh
deploy() {
  fetch
  log_info done
  late
}
=== lib/log.sh
log_info() {
  echo "$1"
}
=== lib/util.sh
source ./log.sh
2fa_check() {
  log_info ok
}
function copy-all {
  log_info copy
}
=== lib/net.sh
source ./log.sh
fetch() {
  log_info fetch
}
=== lib/extra.sh
ping_host() {
  echo ping
}
=== tests/loose.sh
check() {
  ping_host
  fetch
  ..
}
"""),
    (
        _swap("rename", "lib/util.sh", "2fa_check()", "3fa_check()"),
        Edit("duplicate", append=(("lib/net.sh", "ping_host() {\n  echo net\n}\n"),)),
        _swap("delete", "lib/util.sh", "function copy-all {\n  log_info copy\n}\n", ""),
        _swap("imports", "bin/run.sh", "../lib/util", "../lib/net.sh"),
        _swap("body", "lib/log.sh", 'echo "$1"', 'echo "log: $1"'),
        Edit("move_file", move=(("lib/log.sh", "lib/print.sh"),)),
        Edit("add_file", add=(("lib/late.sh", "late() {\n  ping_host\n}\n..() { cd ..; }\n"), ("old/lib/net.sh", "fetch() { :; }\n"))),
        Edit("remove_file", remove=("lib/extra.sh",)),
    ),
    without=frozenset({"return_type", "field_type", "base_class", "initialiser"}),
)


LANGUAGES: Mapping[str, Language] = {
    "python": _PYTHON,
    "typescript": _TYPESCRIPT,
    "javascript": _JAVASCRIPT,
    "svelte": _SVELTE,
    "astro": _ASTRO,
    "go": _GO,
    "rust": _RUST,
    "c": _C,
    "cpp": _CPP,
    "java": _JAVA,
    "kotlin": _KOTLIN,
    "csharp": _CSHARP,
    "php": _PHP,
    "shell": _SHELL,
}

"""How and when a call runs, read from the caller's text."""

from __future__ import annotations

import pytest

from repowise.core.generation.flow_call_sites import (
    UNPLACED,
    body_of,
    call_context,
    call_site,
    source_lines,
)


def _lines(source: str) -> list[str]:
    language = "python" if source.startswith("def") else "typescript"
    return source_lines(language, source.strip("\n").split("\n"))


def _context(source: str, call: str = "work(") -> str:
    lines = _lines(source)
    line = next(n for n, text in enumerate(lines, 1) if call in text)
    return call_context(lines, line, 1, lines[line - 1].index(call))


@pytest.mark.parametrize(
    ("source", "context"),
    [
        ("void Run()\n{\n    foreach (var x in items)\n    {\n        work(x);\n    }\n}", "loop"),
        ("void Run()\n{\n    if (ok)\n    {\n        work();\n    }\n}", "conditional"),
        ("void Run()\n{\n    try\n    {\n        work();\n    }\n    finally\n    {\n    }\n}", "always"),
        ("void Run()\n{\n    try\n    {\n    }\n    finally\n    {\n        work();\n    }\n}", "cleanup"),
        ("fn run(m: Mode) {\n    let x = match m {\n        Mode::A => work(),\n        _ => 0,\n    };\n}", "conditional"),
        ("func run(m string) {\n\tswitch m {\n\tcase \"a\":\n\t\treturn work()\n\t}\n}", "conditional"),
        ("int run(Mode m) {\n    return switch (m) {\n        case A -> work();\n        default -> 0;\n    };\n}", "conditional"),
        ("string Run(Mode m)\n{\n    return m switch\n    {\n        Mode.A => work(),\n    };\n}", "conditional"),
        ("func run() {\n\tdefer work()\n\tother()\n}", "cleanup"),
        ("function run() {\n  if (work()) {\n    other();\n  }\n}", "always"),
        ("function run() {\n  if (ok) work();\n}", "conditional"),
        ("function run() {\n  if (ok) save(work());\n}", "conditional"),
        ("function run() {\n  load().catch((e) => {\n    work(e);\n  });\n}", "handler"),
        # The words of a query are not blocks of the code around it.
        ("function run() {\n  return q(`\n    select\n      ${work(x)},\n    from t\n  `);\n}", "always"),
        ("function run() {\n  if (ok) {\n    q(`\n  select\n    ${work(x)}\n  `);\n  }\n}", "conditional"),
        ("function run() {\n  if (ok) q(`\n    select ${\n    work(x)}\n  `);\n}", "conditional"),
        # A string above the call has an indent of its own.
        ('def run():\n    if ok:\n        q = """\nselect *\nfor x\n"""\n        work(q)', "conditional"),
        ('def run():\n    for x in y:\n        q("""\na\n""", """\nb\n""")\n        work()', "loop"),
        ('def run():\n    q = """\n  if x:\n    a\n"""\n    work()', "always"),
        ("func run() {\n\tif ok {\n\t\tq(`\nselect\n`)\n\t\twork()\n\t}\n}", "conditional"),
        ('def run():\n    if f("""\na\n"""):\n        work()', "conditional"),
        ("fn run() {\n    let x = match m { Mode::A => work(), _ => 0 };\n}", "conditional"),
        ("int run() {\n    return switch (m) { case A -> work(); default -> 0; };\n}", "conditional"),
        ("int Run()\n{\n    return m switch { Mode.A => work(), _ => 0 };\n}", "conditional"),
        ("fn run() {\n    if let Err(e) = work() {\n        log(e);\n    }\n}", "always"),
        ("fn run() {\n    if let Err(e) = go() {\n        work(e);\n    }\n}", "handler"),
        ("fn run() {\n    match go() {\n        Err(e) => work(e),\n    }\n}", "handler"),
        ("fn run() {\n    Err(work())\n}", "always"),
        ("function run() {\n  p.catch((e) => report(e)); work();\n}", "always"),
        ("function run() {\n  p.catch((e) => work(e));\n}", "handler"),
        ("function run() {\n  items.forEach((x) => {\n    work(x);\n  });\n}", "loop"),
        ("def run\n  items.each do |x|\n    work(x)\n  end\nend", "loop"),
        ("function run() {\n  if (ok) { other(); } work();\n}", "always"),
        ("function run() {\n  if (ok) { work(); }\n}", "conditional"),
        ("function run() {\n  if (ok) other(); work();\n}", "always"),
        ("function run() {\n  if (ok({a: 1})) work();\n}", "conditional"),
        ("func run() {\n\tif ok { work() }\n}", "conditional"),
        # Punctuation inside a string ends no block.
        ("function run() {\n  if (c == '(') { work(); }\n}", "conditional"),
        ("function run() {\n  if (ok) log(\"a; b\", work());\n}", "conditional"),
        ("function run() {\n  if (ok) { note(\"}\"); work(); }\n}", "conditional"),
        ("def run():\n    if ok: cache = {}; work()", "conditional"),
        ("function run() {\n  if (a) b(); else work();\n}", "conditional"),
        ("function run() {\n  if (a) { b(); } else work();\n}", "conditional"),
        ("function run() {\n  if (a) { b(); } else { c(); } work();\n}", "always"),
        # What a guard tests runs; what it returns does not.
        ("function run() {\n  if (!work()) return false;\n}", "always"),
        ("function run() {\n  if (bad) return work();\n}", "early_exit"),
        ("function run() {\n  if (ok) { return abort(); } work();\n}", "always"),
        ("function run() {\n  if (\n    ok &&\n    work()\n  ) {\n    other();\n  }\n}", "always"),
        ("function run() {\n  if (a\n      || b(c)) {\n    work();\n  }\n}", "conditional"),
        ("def run():\n    if a and (\n        b\n        or work()\n    ):\n        other()", "always"),
        ("def run():\n    if a and (\n        b\n    ):\n        work()", "conditional"),
        ("function run() {\n  if (a &&\n      b) {\n    if (c) {\n      x();\n    } else {\n      y();\n    }\n    work();\n  }\n}", "conditional"),
        ("fn run() {\n    if (a\n        || b)\n        && c\n    {\n        x();\n        work();\n    }\n}", "conditional"),
        ("function run() {\n  if (a && // old (see\n      b) {\n    x();\n    work();\n  }\n}", "conditional"),
        ("def run\n  if valid?(a,\n            b)\n    work()\n  end\nend", "conditional"),
        ("function run() {\n  if (a) && f(b) { x(); work(); }\n}", "conditional"),
        ("def run():\n    if a:\n        b()\n    elif work(): return 1", "conditional"),
        ("def run(n):\n    if n // 2: work()", "conditional"),
        ("function run() {\n  if (!ok) return report(\n    work(),\n  );\n}", "conditional"),
        ("function run(u) {\n  if (/^https?:\\/\\//.test(u)) { work(); }\n}", "conditional"),
        ("function run() {\n  if (a) { if (b) c(); else d(); work(); }\n}", "conditional"),
        ("func run() {\n    switch state {\n    case .ready:\n        work()\n    }\n}", "conditional"),
        # A name that is a keyword elsewhere opens no block.
        ("def run():\n    select(User).where(\n        work())", "always"),
        ("def run():\n    default = {\n        1: work()}", "always"),
        ("func run() {\n\tselect {\n\tcase <-done:\n\t\twork()\n\t}\n}", "conditional"),
        ("fn run() {\n    match go() {\n        Err(e) if e.kind() == Gone => work(e),\n    }\n}", "handler"),
        ("fn run() {\n    if let Err(e) = go(Config {\n        value: work(),\n    }) {\n        log(e);\n    }\n}", "always"),
        ("fn run() {\n    if let Err(e) = send(Msg { id }, format!(\"{x}\")) {\n        work(e);\n    }\n}", "handler"),
        # A method given by name runs once per item; a call that makes the callback runs at once.
        ("void run() {\n  items.forEach(x->work(x));\n}", "loop"),
        ("function run() {\n  p.catch( // recover (once\n    e => work(e)\n  );\n}", "handler"),
        ("def run\n  rows.each { |r| r.end; work(r) }\nend", "loop"),
        ("def run\n  rows.each { |r| next if r == :end; work(r) }\nend", "loop"),
        ("def run\n  rows.each do |(start, end)| work(start) end\nend", "loop"),
        ("function run() {\n  p.catch(work());\n}", "always"),
        ("function run() {\n  p.catch(\n    work(err),\n  );\n}", "always"),
        ("function run() {\n  items.forEach(\n    wrap(\n      work(x),\n    ),\n  );\n}", "always"),
        ("def run\n  items.each(\n    work(x)\n  )\nend", "always"),
        ("function run() {\n  items.forEach(\n    (x) => {\n      work(x);\n    },\n  );\n}", "loop"),
        ("func run() {\n  items.forEach({\n    work($0)\n  })\n}", "loop"),
        ("function run() {\n  items.forEach(work());\n}", "always"),
        ("function run() {\n  items.forEach(x => (work(x)));\n}", "loop"),
        ("void Run()\n{\n    items.ForEach(x => work(x));\n}", "loop"),
        ("def run\n  items.each do |x| save(x) end; work()\nend", "always"),
        # A quote mark in a comment, a string or a regex opens no string.
        ("function run() {\n  // a ` mark\n  for (const v of xs) {\n    work(v);\n  }\n}", "loop"),
        ("function run() {\n  s = s.replace(/`/g, '');\n  if (ok) {\n    work();\n  }\n}", "conditional"),
        ("function run() {\n  a();// a ` mark\n  if (ok) {\n    b();// a ` mark\n    work();\n  }\n}", "conditional"),
        ("function run() {\n  /* a ` mark\n  */\n  if (ok) {\n    /* a ` mark\n    */\n    work();\n  }\n}", "conditional"),
        ("function run() {\n  if (s) {\n    return /`/.test(s);\n  }\n  for (x of s) {\n    a(`t`);\n    work();\n  }\n}", "loop"),
        # An OCaml variant: a mark that never opens a string.
        ("let run x =\n  let a = `Foo in\n  if x then\n    let b = `Bar in\n    work(a)", "conditional"),
        ("def run():\n    q = \"'''\"\n    for v in xs:\n        work(v)", "loop"),
    ],
)
def test_the_block_around_a_call_names_how_it_runs(source, context):
    assert _context(source) == context


def test_an_escaped_backtick_ends_a_string_in_go_only():
    script = "function run() {\n  if (ok) {\n    q(`Use \\`sql\\`\nselect 1\n`);\n    work();\n  }\n}"
    assert _context(script) == "conditional"
    go = """
func run() {
	if ok {
		p(`\\`)
		q(`
select 1
`)
		work()
	}
}"""
    lines = source_lines("go", go.strip().split("\n"))
    assert call_context(lines, 7, 1, 2) == "conditional"


def test_a_method_given_by_name_runs_as_the_callback():
    assert _context("void run() {\n  items.forEach(this::work);\n}", "work)") == "loop"
    assert _context("function run() {\n  load().catch(work);\n}", "work)") == "handler"


def _order(source: str, calls: dict[str, int]) -> list[str]:
    lines = _lines(source)
    return sorted(calls, key=lambda name: call_site(lines, [calls[name]], 1, [name]).order)


def test_an_argument_and_a_receiver_run_before_the_call_that_uses_them():
    assert _order("def run():\n    save(build(x))", {"save": 2, "build": 2}) == ["build", "save"]
    assert _order("def run():\n    open_db().query(1)", {"query": 2, "open_db": 2}) == ["open_db", "query"]
    source = "def run():\n    save(\n        build(x),\n    )"
    assert _order(source, {"save": 2, "build": 3}) == ["build", "save"]


def test_a_chain_runs_link_by_link_though_its_links_share_one_recorded_line():
    source = "func run() {\n\tq := db.New(user(r)).\n\t\tWithFeed(id).\n\t\tWithEntry(id)\n}"
    calls = {"WithEntry": 2, "WithFeed": 2, "New": 2, "user": 2}
    assert _order(source, calls) == ["user", "New", "WithFeed", "WithEntry"]


def test_the_text_of_a_string_does_not_move_a_call():
    assert _order('def run():\n    log("x => y", build())', {"log": 2, "build": 2}) == ["build", "log"]
    source = "fn run() {\n    open(x as &'a str, cut('c'));\n}"
    assert _order(source, {"open": 2, "cut": 2}) == ["cut", "open"]


def test_a_comment_does_not_end_a_call():
    assert _order("def run():\n    save(  # )\n        build(),\n    )", {"save": 2, "build": 3}) == ["build", "save"]
    assert _order("def run():\n    save(n // 2, build())", {"save": 2, "build": 2}) == ["build", "save"]
    halved = "def run():\n    save(size() // 2, build())"
    assert _order(halved, {"save": 2, "size": 2, "build": 2}) == ["size", "build", "save"]
    noted = "function run() {\n  publish(\n    base() // 1) => first\n      + delta()\n  );\n}"
    assert _order(noted, {"publish": 2, "base": 3, "delta": 4}) == ["base", "delta", "publish"]
    noted = "function run() {\n  log(`item # ${n}`, build());\n}"
    assert _order(noted, {"log": 2, "build": 2}) == ["build", "log"]


def test_a_call_on_the_base_is_told_apart():
    lines = ["def save(self):", "    super().save()", "    self.save()"]
    assert call_site(lines, [2], 1, ["save"]).on_base
    assert not call_site(lines, [3], 1, ["save"]).on_base


def test_a_closure_runs_after_the_call_that_takes_it_has_begun():
    source = "function run() {\n  cache.get(key(), () => render());\n}"
    assert _order(source, {"render": 2, "get": 2, "key": 2}) == ["key", "get", "render"]


def test_deferred_calls_run_last_and_in_reverse():
    source = "func run() {\n\tdefer first()\n\tdefer second()\n\twork()\n}"
    assert _order(source, {"first": 2, "second": 3, "work": 4}) == ["work", "second", "first"]


def test_defer_holds_back_the_call_and_not_its_arguments():
    source = "func run() {\n\tdefer open().Save(build())\n\twork()\n}"
    calls = {"open": 2, "Save": 2, "build": 2, "work": 3}
    assert _order(source, calls) == ["open", "build", "work", "Save"]
    lines = source.split("\n")
    assert call_site(lines, [2], 1, ["build"]).context == "always"
    assert call_site(lines, [2], 1, ["Save"]).context == "cleanup"
    body = ["func run() {", "\tdefer func() {", "\t\tflush()", "\t\tstop()", "\t}()", "\twork()", "}"]
    assert _order("\n".join(body), {"stop": 4, "flush": 3, "work": 6}) == ["work", "flush", "stop"]
    noted = "func run() {\n\tdefer release() // give (it back\n\twork()\n}"
    assert _order(noted, {"release": 2, "work": 3}) == ["work", "release"]
    wrapped = ["func run() {", "\tdefer func() { stop() }()", "\twork()", "}"]
    assert call_site(wrapped, [2], 1, ["stop"]).context == "cleanup"
    given = "func run() {\n\tdefer func(v int) { flush(v) }(build())\n\twork()\n}"
    assert _order(given, {"flush": 2, "build": 2, "work": 3}) == ["build", "work", "flush"]
    nested = "func run() {\n\tdefer func() {\n\t\tdefer stop()\n\t\tflush()\n\t}()\n\twork()\n}"
    assert _order(nested, {"stop": 3, "flush": 4, "work": 6}) == ["work", "flush", "stop"]


def test_the_most_direct_of_several_calls_stands_for_the_step():
    lines = ["def run():", "    if early:", "        work()", "    work()"]
    site = call_site(lines, [3, 4], 1, ["work"])
    assert (site.line, site.context) == (4, "always")
    assert call_site(lines, [], 1, ["work"]) == UNPLACED


@pytest.mark.parametrize(
    ("source", "body"),
    [
        ("def save(self):\n    pass", "empty"),
        ("public void save() {\n}", "empty"),
        ("Task Save(Order o);", "none"),
        ("def save(self, o: Order) -> None:\n    \"\"\"Store it.\"\"\"\n    raise NotImplementedError", "none"),
        ("def save(self): ...", "none"),
        ("def save(self):\n    self.db.add(self)", "work"),
        ("fn save(&self) {\n    unimplemented!()\n}", "none"),
        ("default void save() {\n    log();\n}", "work"),
        ("fun name() = \"x\"", "work"),
        ("def reset(self):\n    self.db.clear()\n    self.cache = {}", "work"),
        ("def total: Int", "none"),
        ("def save(order)\n  db.add(order)\nend", "work"),
        ("def save(order)\n  raise NotImplementedError\nend", "none"),
        ("procedure TJob.Run;\nbegin\n  DoIt;\nend;", "work"),
        ("procedure Run; virtual; abstract;", "none"),
        ("function save(Order $o): void;", "none"),
        ("function save() {}", "empty"),
        ("def noop; end", "empty"),
        ("def noop() end", "empty"),
        ("def name; @name; end", "work"),
        ("def area() = width * height", "work"),
    ],
)
def test_what_a_method_does_itself(source, body):
    lines = source.split("\n")
    assert body_of(lines, 1, len(lines)) == body

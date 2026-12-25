"""get_answer locate pointers: line ranges on quoted code and on named helpers.

A helper with a range is a ``read path:start-end (name)`` step; one without (the
``_row`` fixtures below carry no lines) keeps its get_symbol call.
"""

from __future__ import annotations

from types import SimpleNamespace

from repowise.server.mcp_server.tool_answer.pointers import (
    anchor_code_blocks,
    chain_first,
    helper_calls,
)

SOURCE = """export const compose = (middleware) => {
  return (context, next) => {
    let index = -1
    return dispatch(0)

    async function dispatch(i) {
      if (i <= index) {
        throw new Error('next() called multiple times')
      }
      index = i
      let res
      return context
    }
  }
}
""".splitlines()


def _reader(files: dict[str, list[str]]):
    return lambda path: files.get(path)


def test_cited_block_gets_its_line_range():
    answer = (
        "It checks:\n\n```ts\nif (i <= index) {\n  throw new Error('next() called multiple times')\n"
        "}\nindex = i\n```\n\n(src/compose.ts)\n"
    )
    out = anchor_code_blocks(answer, ["src/compose.ts"], _reader({"src/compose.ts": SOURCE}))
    assert "(src/compose.ts:7-10)" in out


def test_backticked_citation_and_elided_lines_still_anchor():
    answer = "```ts\nif (i <= index) {\n  ...\nindex = i\n```\n(`src/compose.ts`, `dispatch`)"
    out = anchor_code_blocks(answer, ["src/compose.ts"], _reader({"src/compose.ts": SOURCE}))
    assert "(`src/compose.ts:7-10`, `dispatch`)" in out


def test_uncited_block_gets_a_citation_only_when_one_file_holds_it():
    answer = "Logic:\n\n```ts\nlet index = -1\nreturn dispatch(0)\n```\n\nThen more."
    one = anchor_code_blocks(answer, ["src/compose.ts"], _reader({"src/compose.ts": SOURCE}))
    assert "```\n(src/compose.ts:3-4)\n\nThen more." in one
    both = anchor_code_blocks(
        answer,
        ["src/compose.ts", "src/copy.ts"],
        _reader({"src/compose.ts": SOURCE, "src/copy.ts": SOURCE}),
    )
    assert both == answer


def test_block_not_in_the_source_leaves_the_answer_unchanged():
    answer = "```ts\nconst nothing = here\n```\n(src/compose.ts)"
    assert (
        anchor_code_blocks(answer, ["src/compose.ts"], _reader({"src/compose.ts": SOURCE}))
        == answer
    )


def _row(name, parent, path="httpx/_client.py", lines=(None, None)):
    sid = f"{path}::{parent}::{name}" if parent else f"{path}::{name}"
    return SimpleNamespace(
        name=name,
        parent_name=parent,
        file_path=path,
        symbol_id=sid,
        start_line=lines[0],
        end_line=lines[1],
    )


def test_a_located_helper_is_a_range_to_read():
    rows = [_row("send", "Client", lines=(120, 168)), _row("close", "Client", lines=(200, 210))]
    answer = "`Client.send` hands off to `Client.close`."
    assert helper_calls(answer, rows, served=set()) == [
        "read httpx/_client.py:120-168 (send)",
        "read httpx/_client.py:200-210 (close)",
    ]


def test_a_helper_the_live_file_cannot_place_keeps_its_lookup():
    rows = [_row("send", "Client", lines=(120, 168))]
    calls = helper_calls("`Client.send` runs.", rows, served=set(), locate=lambda _row: None)
    assert calls == ["get_symbol('httpx/_client.py::Client::send')"]


def test_the_live_locator_reads_the_verified_bounds(tmp_path):
    from repowise.server.mcp_server.tool_answer.pointers import _live_locator

    src = ["import os", "", "def handle_request(a):", "    return a", ""]
    row = _row("handle_request", None, path="m.py", lines=(3, 4))
    assert _live_locator(_reader({"m.py": src}))(row) == (3, 4)
    assert _live_locator(_reader({}))(row) is None


def test_helper_calls_pick_the_class_the_answer_names_and_skip_served_bodies():
    rows = [
        _row("_send_single_request", "Client"),
        _row("_send_single_request", "AsyncClient"),
        _row("send", "Client"),
        _row("send", "AsyncClient"),
        _row("__init__", "Client"),
    ]
    answer = "`Client.__init__` stores defaults; `send()` calls `_send_single_request` on `Client`."
    calls = helper_calls(answer, rows, served={("httpx/_client.py", "__init__")})
    assert calls == [
        "get_symbol('httpx/_client.py::Client::send')",
        "get_symbol('httpx/_client.py::Client::_send_single_request')",
    ]


def test_helper_calls_skip_a_name_the_answer_does_not_settle_and_cap_at_three():
    rows = [_row("run_step", "A"), _row("run_step", "B")] + [_row(f"f{n}", None) for n in range(5)]
    answer = "`run_step` then `f0`, `f1`, `f2`, `f3`."
    assert helper_calls(answer, rows, served=set()) == [
        "get_symbol('httpx/_client.py::f0')",
        "get_symbol('httpx/_client.py::f1')",
        "get_symbol('httpx/_client.py::f2')",
    ]


def test_a_plain_word_counts_only_when_written_as_a_call():
    rows = [_row("scheme", "URL"), _row("enforce_budget", None)]
    answer = "Fields include `scheme`; `enforce_budget(...)` trims the reply."
    assert helper_calls(answer, rows, served=set()) == [
        "get_symbol('httpx/_client.py::enforce_budget')"
    ]
    assert helper_calls("It calls `scheme()`.", rows, served=set()) == [
        "get_symbol('httpx/_client.py::URL::scheme')"
    ]


def test_a_short_or_repeated_block_is_not_anchored():
    reader = _reader({"src/compose.ts": SOURCE})
    short = "```ts\n}\n```\n(src/compose.ts)"
    assert anchor_code_blocks(short, ["src/compose.ts"], reader) == short
    twice = SOURCE + SOURCE
    answer = "```ts\nif (i <= index) {\n```\n(src/compose.ts)"
    assert (
        anchor_code_blocks(answer, ["src/compose.ts"], _reader({"src/compose.ts": twice})) == answer
    )


def test_names_inside_quoted_code_are_not_helpers():
    rows = [_row("render_row", None)]
    answer = "It builds rows:\n\n```js\nconst s = `render_row()`\n```\n"
    assert helper_calls(answer, rows, served=set()) == []


def test_a_call_chain_answer_reads_the_first_helper_with_its_callees():
    calls = [
        "get_symbol('command.go::Command::ExecuteC')",
        "get_symbol('command.go::Command::execute')",
    ]
    assert chain_first(calls) == [
        "get_symbol('command.go::Command::ExecuteC', depth=2)",
        "get_symbol('command.go::Command::execute')",
    ]
    assert chain_first([]) == []


def test_a_read_entry_leads_the_chain_without_a_depth():
    calls = ["read src/hono-base.ts:10-40 (#handleError)", "read src/hono-base.ts:50-90 (fetch)"]
    assert chain_first(calls, "What happens inside `app.fetch(request)`?") == [
        "read src/hono-base.ts:50-90 (fetch)",
        "read src/hono-base.ts:10-40 (#handleError)",
    ]


def test_the_chain_entry_is_the_helper_the_question_names():
    calls = [
        "get_symbol('src/hono-base.ts::Hono::#handleError')",
        "get_symbol('src/hono-base.ts::Hono::fetch')",
        "get_symbol('src/utils/url.ts::getPath')",
    ]
    assert chain_first(calls, "What happens inside `app.fetch(request)`?") == [
        "get_symbol('src/hono-base.ts::Hono::fetch', depth=2)",
        "get_symbol('src/hono-base.ts::Hono::#handleError')",
        "get_symbol('src/utils/url.ts::getPath')",
    ]


# -- anchors: where each code name the reply writes is defined --------------

from repowise.server.mcp_server.tool_answer.pointers import (  # noqa: E402
    _reply_texts,
    _unplaced,
    anchor_names,
)

PY = """import os


def load_config(path):
    return path


class Client:
    def send(self, body):
        return body

    def close(self):
        pass
""".splitlines()


def _sym(path, name, line, end, kind="function", parent=None):
    return SimpleNamespace(
        file_path=path,
        name=name,
        start_line=line,
        end_line=end,
        kind=kind,
        parent_name=parent,
        symbol_id=f"{path}::{name}",
        language="python",
    )


def _anchors(text, rows, files=("a.py",), located=(), source=None):
    return anchor_names(
        _unplaced(text), rows, set(files), set(located), _reader({"a.py": source or PY})
    )


def test_a_name_with_one_definition_gets_its_verified_span():
    rows = [_sym("a.py", "load_config", 4, 5), _sym("a.py", "send", 9, 10, "method", "Client")]
    out = _anchors("It calls `load_config` then `Client.send()`.", rows)
    assert out == {"load_config": "a.py:4-5", "Client.send": "a.py:9-10"}


def test_an_ambiguous_name_outside_the_reply_files_is_not_anchored():
    rows = [_sym("b.py", "load_config", 4, 5), _sym("c.py", "load_config", 4, 5)]
    assert _anchors("`load_config` reads it.", rows) == {}


def test_the_definition_in_a_reply_file_wins_over_one_elsewhere():
    rows = [_sym("a.py", "load_config", 4, 5), _sym("c.py", "load_config", 9, 9)]
    assert _anchors("`load_config` reads it.", rows) == {"load_config": "a.py:4-5"}


def test_a_constant_elsewhere_is_not_anchored_but_one_in_a_reply_file_is():
    src = ["MAX_TRIES = 3"]
    rows = [_sym("z.py", "MAX_TRIES", 1, 1, "constant")]
    assert (
        anchor_names(_unplaced("`MAX_TRIES`"), rows, {"a.py"}, set(), _reader({"z.py": src})) == {}
    )
    assert anchor_names(
        _unplaced("`MAX_TRIES`"), rows, {"z.py"}, set(), _reader({"z.py": src})
    ) == {"MAX_TRIES": "z.py:1-1"}


def test_a_stale_line_is_relocated_or_dropped_never_served():
    moved = ["", "", *PY]  # two lines inserted above everything
    rows = [_sym("a.py", "load_config", 4, 5)]
    out = _anchors("`load_config`", rows, source=moved)
    assert out == {"load_config": "a.py:6-7"}
    gone = [ln.replace("load_config", "read_settings") for ln in PY]
    assert _anchors("`load_config`", rows, source=gone) == {}


def test_names_already_placed_or_located_are_skipped():
    rows = [_sym("a.py", "load_config", 4, 5), _sym("a.py", "close", 12, 13, "method", "Client")]
    text = "`load_config` (a.py:4) and `close()`."
    assert _anchors(text, rows, located={"close"}) == {}


def test_plain_words_and_quoted_code_are_not_anchored():
    rows = [_sym("a.py", "send", 9, 10, "method", "Client")]
    assert _anchors("the `send` flag\n\n```py\nClient.send()\n```", rows) == {}


def test_outside_the_reply_files_a_test_definition_neither_anchors_nor_blocks():
    rows = [
        _sym("src/tool.py", "get_context", 4, 5),
        _sym("tests/unit/test_tool.py", "get_context", 9, 9),
    ]
    out = anchor_names(
        _unplaced("`get_context()`"), rows, {"a.py"}, set(), _reader({"src/tool.py": PY_TOOL})
    )
    assert out == {"get_context": "src/tool.py:4-5"}
    only_test = rows[1:]
    assert anchor_names(_unplaced("`get_context`"), only_test, {"a.py"}, set(), _reader({})) == {}


PY_TOOL = ["", "", "", "def get_context(x):", "    return x"]


def test_a_bare_name_matching_a_method_elsewhere_needs_a_qualifier_or_call():
    src = ["class FlowPlan:", "    def page_id(self):", "        return 1"]
    rows = [_sym("src/c.py", "page_id", 2, 3, "method", "FlowPlan")]
    read = _reader({"src/c.py": src})
    assert anchor_names(_unplaced("each `page_id`"), rows, set(), set(), read) == {}
    assert anchor_names(_unplaced("`page_id()`"), rows, set(), set(), read) == {
        "page_id": "src/c.py:2-3"
    }
    assert anchor_names(_unplaced("`FlowPlan.page_id`"), rows, set(), set(), read) == {
        "FlowPlan.page_id": "src/c.py:2-3"
    }


def test_outside_the_reply_files_a_bare_lowercase_name_is_not_anchored():
    src = ["def symbol_bodies(x):", "    return x"]
    rows = [_sym("src/moves.py", "symbol_bodies", 1, 2)]
    read = _reader({"src/moves.py": src})
    assert anchor_names(_unplaced("ships `symbol_bodies`"), rows, set(), set(), read) == {}
    assert anchor_names(
        _unplaced("ships `symbol_bodies`"), rows, {"src/moves.py"}, set(), read
    ) == {"symbol_bodies": "src/moves.py:1-2"}


def test_a_module_qualifier_matches_only_a_cited_module():
    src = ["def get(k):", "    return k"]
    rows = [_sym("src/payload.py", "get", 1, 2)]
    read = _reader({"src/payload.py": src})
    assert anchor_names(_unplaced("`payload.get`"), rows, set(), set(), read) == {}
    assert anchor_names(_unplaced("`payload.get`"), rows, {"src/payload.py"}, set(), read) == {
        "payload.get": "src/payload.py:1-2"
    }


def test_a_form_feed_does_not_shift_the_served_line(tmp_path):
    from repowise.server.mcp_server.tool_answer.pointers import _file_reader

    (tmp_path / "a.py").write_bytes(b"import os\n\x0c\ndef load_config(path):\n    return path\n")
    rows = [_sym("a.py", "load_config", 3, 4)]
    assert anchor_names(
        _unplaced("`load_config`"), rows, {"a.py"}, set(), _file_reader(tmp_path)
    ) == {"load_config": "a.py:3-4"}


def test_a_renamed_symbol_whose_new_name_contains_the_old_is_not_anchored():
    renamed = [ln.replace("load_config", "load_config_v2") for ln in PY]
    rows = [_sym("a.py", "load_config", 4, 5)]
    assert _anchors("`load_config`", rows, source=renamed) == {}


def test_a_fully_qualified_name_must_name_the_module_holding_it():
    rows = [_sym("src/one.py", "send", 9, 10, "method", "Client")]
    read = _reader({"src/one.py": PY})
    assert anchor_names(_unplaced("`two.Client.send()`"), rows, {"src/one.py"}, set(), read) == {}
    assert anchor_names(_unplaced("`one.Client.send()`"), rows, {"src/one.py"}, set(), read) == {
        "one.Client.send": "src/one.py:9-10"
    }


async def test_a_fenced_block_with_no_code_names_still_gets_its_line_range(monkeypatch, tmp_path):
    import repowise.server.mcp_server._helpers as helpers
    from repowise.server.mcp_server.tool_answer.pointers import attach_pointers

    (tmp_path / "src").mkdir()
    (tmp_path / "src/compose.ts").write_text("\n".join(SOURCE) + "\n")

    async def ctx(_repo):
        return SimpleNamespace(path=tmp_path)

    monkeypatch.setattr(helpers, "_resolve_repo_context", ctx)
    answer = "```ts\nif (i <= index) {\n  throw new Error('next() called multiple times')\n}\nindex = i\n```\n(src/compose.ts)"
    payload = {"answer": answer, "citations": ["src/compose.ts"]}
    await attach_pointers(payload, None)
    assert "(src/compose.ts:7-10)" in payload["answer"]


def test_anchor_names_places_by_a_given_locator_without_reading_files():
    from repowise.server.mcp_server.tool_answer.pointers import _indexed_span

    rows = [_sym("a.py", "load_config", 4, 5)]

    def no_read(path):
        raise AssertionError("a locator stands in for the live file")

    out = anchor_names(
        _unplaced("It calls `load_config`."), rows, {"a.py"}, set(), no_read, _indexed_span
    )
    assert out == {"load_config": "a.py:4-5"}
    assert (
        anchor_names(_unplaced("`load_config`"), rows, {"a.py"}, set(), no_read, lambda r: None)
        == {}
    )


def test_a_generated_reason_needs_no_anchors_beside_listed_definitions():
    listed = [{"name": "run", "line": 9}]
    generated, written = "Defines `Alpha` and `Beta`.", "Opens the `Store`."
    guesses = [
        {"file": "a.py", "why_relevant": generated, "functions": listed},
        {"file": "b.py", "why_relevant": written, "functions": listed},
        {"file": "c.py", "why_relevant": generated},
    ]
    assert _reply_texts({"best_guesses": guesses}) == [written, generated]

"""Code excerpts in module page prompts.

The model reads code, not only paths: the Public API first, then the most
central files' public or documented symbols, three per file. Bodies are capped
at 60 lines and are what a tight budget drops first; a file left without one
keeps a line of signatures. Public API names are always listed.
"""

from __future__ import annotations

import json
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.generation.context import assembler as assembler_mod
from repowise.core.generation.context import evidence as evidence_mod
from repowise.core.generation.context import module_excerpts as excerpts_mod
from repowise.core.generation.context import module_facts as facts_mod
from repowise.core.generation.context.evidence import select_symbol_evidence
from repowise.core.generation.context.module_excerpts import excerpt_candidates, module_excerpts
from repowise.core.generation.context.token_budget import estimate_tokens
from repowise.core.generation.context_assembler import ContextAssembler
from repowise.core.generation.page_generator import PageGenerator
from tests.unit.generation.test_package_public_api import (
    _api,
    _context,
    _index,
    _RecordingProvider,
)

_REPO = {
    "packages/kit/pyproject.toml": '[project]\nname = "kit"\n',
    "packages/kit/kit/__init__.py": "from .client import Client\n",
    "packages/kit/kit/client.py": (
        "class Client:\n"
        '    """Sends requests."""\n\n'
        "    def send(self, body: str) -> int:\n"
        "        return len(body)\n"
    ),
    "packages/kit/kit/util.py": (
        "def slugify(text: str) -> str:\n"
        '    """Lower-case words joined by dashes."""\n'
        '    return "-".join(text.lower().split())\n\n\n'
        "def _hidden():\n    pass\n"
    ),
}


def _sources(repo: Path, parsed: dict) -> dict[str, bytes]:
    return {p: (repo / p).read_bytes() for p in parsed}


def _written(config, title, language, contexts, *, public_api=None, parsed=None, sources=None):
    """A module context with what a model writes the page from."""
    assembler = ContextAssembler(config)
    graph = nx.DiGraph()
    ctx = assembler.assemble_module_page(title, language, contexts, graph, public_api=public_api)
    assembler.add_writing_material(
        ctx,
        contexts,
        graph,
        public_api=public_api,
        parsed_files=parsed,
        source_map=sources,
        git_meta_map=None,
        execution_flows=(),
        target_path=None,
        symbol_index=None,
    )
    return ctx


def _excerpt_share(ctx) -> int:
    """Tokens the facts spend on Public API rows, declarations and excerpts."""
    return estimate_tokens(
        json.dumps({k: ctx.facts.get(k) for k in ("public_api", "code_excerpts", "declared")})
    )


def _facts(prompt: str) -> dict:
    """The facts object a module prompt carries."""
    start = prompt.index("```json\n") + len("```json\n")
    return json.loads(prompt[start : prompt.index("\n```", start)])


async def test_prompt_snapshot_has_public_api_excerpts_and_declarations(tmp_path, sample_config):
    parsed = _index(tmp_path, _REPO)
    provider = _RecordingProvider()
    gen = PageGenerator(provider, ContextAssembler(sample_config), sample_config)
    contexts = [_context("packages/kit/kit/util.py"), _context("packages/kit/kit/client.py")]
    contexts[0].pagerank_score = 0.5
    await gen.generate_module_page(
        "Kit",
        "python",
        contexts,
        nx.DiGraph(),
        target_path="packages/kit",
        public_api=_api(parsed, "packages/kit/"),
        parsed_files=parsed,
        source_map=_sources(tmp_path, parsed),
    )
    prompt = provider._calls[-1]["user_prompt"]
    assert "Describe what a symbol does only when its excerpt shows it" in prompt
    assert "(historical, <date>)" in prompt
    facts = _facts(prompt)
    # Nothing is left over at this size, so every candidate has its body.
    assert "declared" not in facts
    excerpts = facts["code_excerpts"]
    # Public API first, then the higher-ranked file; private names never.
    assert [e["symbol"] for e in excerpts] == [
        "packages/kit/kit/client.py::Client",
        "packages/kit/kit/util.py::slugify",
    ]
    slugify = excerpts[1]
    assert (slugify["file"], slugify["lines"], slugify["truncated"]) == ("util.py", "1-3", False)
    # Fixtures are written in text mode, so a Windows checkout has CRLF sources.
    assert (
        slugify["code"]
        .replace("\r\n", "\n")
        .startswith(
            "def slugify(text: str) -> str:\n"
            '    """Lower-case words joined by dashes."""\n'
            '    return "-".join(text.lower().split())\n'
        )
    )
    assert "_hidden" not in json.dumps(excerpts)


def _many_functions(n: int, body_lines: int) -> str:
    body = "".join(f"    x{i} = {i}\n" for i in range(body_lines))
    return "".join(f"def f{k}():\n{body}\n\n" for k in range(n))


async def test_budget_drops_bodies_first_and_keeps_every_public_name(
    tmp_path, sample_config, monkeypatch
):
    files = {f"pkg/m{i}.py": _many_functions(3, 40) for i in range(20)}
    files["pkg/__init__.py"] = "".join(f"from .m{i} import f0\n" for i in range(20))
    files["pyproject.toml"] = '[project]\nname = "pkg"\n'
    parsed = _index(tmp_path, files)
    api = _api(parsed, "pkg/")
    budget = 1_500
    monkeypatch.setattr(facts_mod, "_FIXED_BUDGET", facts_mod.ModuleBudget(budget, 3, (500, 800)))
    ctx = _written(
        sample_config,
        "Pkg",
        "python",
        [_context(p) for p in files if p.endswith(".py")],
        public_api=api,
        parsed=parsed,
        sources=_sources(tmp_path, parsed),
    )
    assert [e["name"] for e in ctx.public_api] == [e["name"] for e in api]
    # Section headings and instructions sit outside the budget; allow for them.
    assert _excerpt_share(ctx) <= budget + 200
    assert 0 < len(ctx.code_excerpts) < 20
    # A file whose body was dropped keeps its signatures.
    assert ctx.declared_files and all("def f0()" in line for line in ctx.declared_files)


async def test_a_long_body_is_capped_at_sixty_lines(tmp_path, sample_config):
    parsed = _index(tmp_path, {"big.py": _many_functions(1, 100)})
    ctx = _written(
        sample_config,
        "Big",
        "python",
        [_context("big.py")],
        parsed=parsed,
        sources=_sources(tmp_path, parsed),
    )
    [excerpt] = ctx.code_excerpts
    assert (excerpt["symbol"], excerpt["lines"], excerpt["truncated"]) == (
        "big.py::f0",
        "1-60",
        True,
    )
    assert "x59 = 59" not in excerpt["code"] and "x58 = 58" in excerpt["code"]


def test_public_api_names_past_the_hard_cap_are_counted(sample_config):
    api = [
        {
            "name": f"exported_name_{i}",
            "kind": "function",
            "file": "a.ts",
            "signature": "x" * 400,
            "doc": "",
            "alias_of": "",
        }
        for i in range(6_000)
    ]
    ctx = _written(sample_config, "A", "typescript", [_context("a.ts")], public_api=api)
    assert ctx.public_api_omitted == len(api) - len(ctx.public_api) > 0
    assert _excerpt_share(ctx) <= assembler_mod._MODULE_EXCERPT_HARD_CAP


@pytest.mark.parametrize("budget", [60, 200, 10_000])
def test_line_capped_excerpts_stay_whole_in_priority_order(tmp_path, budget):
    parsed = _index(tmp_path, {"m.py": _many_functions(4, 5)})
    refs = [f"m.py::f{k}" for k in range(4)]
    sel = select_symbol_evidence(
        _sources(tmp_path, parsed),
        refs,
        list(parsed.values()),
        token_budget=budget,
        max_lines=60,
    )
    assert sel.estimated_tokens <= budget
    assert not any(item.truncated for item in sel.included)
    kept = [item.symbol for item in sel.included]
    assert kept == refs[: len(kept)]
    if budget == 10_000:
        assert kept == refs


def test_a_big_public_api_body_is_not_displaced_by_a_smaller_ranked_one(tmp_path):
    parsed = _index(
        tmp_path, {"big.py": _many_functions(1, 50), "small.py": "def g():\n    return 1\n"}
    )
    sources = _sources(tmp_path, parsed)
    api = [{"name": "f0", "id": "big.py::f0", "file": "big.py"}]
    # Room for the small body alone, not the big one.
    budget = 260
    selection, declared, *_ = module_excerpts(api, parsed, ["small.py"], sources, budget)
    alone, *_ = module_excerpts([], parsed, ["small.py"], sources, budget)
    assert [item.symbol for item in alone.included] == ["small.py::g"]
    assert selection.included == ()
    assert any("big.py" in line for line in declared)


def test_c_typedef_duplicates_do_not_consume_excerpt_slots(tmp_path):
    path = "tokenizer.c"
    parsed = _index(
        tmp_path,
        {
            path: (
                "typedef struct Tokenizer Tokenizer;\n"
                "struct Tokenizer { int value; };\n"
                "typedef struct Callback Callback;\n"
                "struct Callback { int value; };\n"
                "static int hidden(int value) { return value; }\n"
                "int initialize(void) { return hidden(42); }\n"
            )
        },
    )
    candidates = excerpt_candidates([], parsed, [path])
    assert [s.name for s in candidates] == ["Tokenizer", "Callback", "initialize"]
    selection, *_ = module_excerpts([], parsed, [path], _sources(tmp_path, parsed), 10_000)
    assert [item.symbol for item in selection.included] == [s.id for s in candidates]
    assert selection.included[-1].text.replace("\r\n", "\n") == (
        "int initialize(void) { return hidden(42); }\n"
    )


def test_ranked_overloads_select_one_implementation_before_the_file_cap(tmp_path):
    path = "client.ts"
    parsed = _index(
        tmp_path,
        {
            path: (
                "export function encode(value: string): string;\n"
                "export function encode(value: number): string;\n"
                "export function encode(value: string | number): string { return String(value); }\n"
                "export function first(): number { return 1; }\n"
                "export function second(): number { return 2; }\n"
                "export function third(): number { return 3; }\n"
            )
        },
    )
    candidates = excerpt_candidates([], parsed, [path])
    assert [s.name for s in candidates] == ["encode", "first", "second"]
    assert not candidates[0].is_declaration
    assert excerpt_candidates([], parsed, [path, path]) == candidates
    sources = _sources(tmp_path, parsed)
    for api in ([], [{"name": "encode", "id": candidates[0].id, "file": path}]):
        selection, *_ = module_excerpts(api, parsed, [path], sources, 10_000)
        assert [item.symbol for item in selection.included] == [s.id for s in candidates]
        implementation = selection.included[0]
        assert (implementation.start_line, implementation.end_line) == (3, 3)
        assert implementation.text.replace("\r\n", "\n") == (
            "export function encode(value: string | number): string { return String(value); }\n"
        )


def test_c_function_excerpt_uses_definition_after_prototype(tmp_path):
    path = "client.c"
    parsed = _index(
        tmp_path,
        {path: "int initialize(void);\nint initialize(void) { return 42; }\n"},
    )
    selection, *_ = module_excerpts([], parsed, [path], _sources(tmp_path, parsed), 10_000)
    [excerpt] = selection.included
    assert excerpt.text.replace("\r\n", "\n") == "int initialize(void) { return 42; }\n"
    assert (excerpt.start_line, excerpt.end_line) == (2, 2)


def test_minified_code_is_named_not_quoted(tmp_path):
    long_line = "const table = [" + ", ".join(str(n) for n in range(900)) + "];"
    parsed = _index(
        tmp_path,
        {
            "bundle.js": "export function Dd(e){" + "e=e+1;" * 8000 + "return e}\n",
            # One long line in a hand-written file does not cost it its code.
            "hand.js": f"export function pick(i) {{\n  return table[i];\n}}\n{long_line}\n",
        },
    )
    sources = _sources(tmp_path, parsed)
    selection, declared, *_ = module_excerpts([], parsed, ["bundle.js", "hand.js"], sources, 15_000)
    assert {item.path for item in selection.included} == {"hand.js"}
    assert declared == ["`bundle.js`: minified, code not shown"]


def test_symbols_shown_neither_way_are_named(tmp_path):
    methods = "".join(f"    def step_{n}(self):\n        return {n}\n\n" for n in range(30))
    parsed = _index(
        tmp_path,
        {
            "steps.py": f"class Steps:\n{methods}",
            "many.py": "".join(f"def f{n}():\n    return {n}\n\n\n" for n in range(20)),
        },
    )
    sources = _sources(tmp_path, parsed)
    _, _, unshown, omitted = module_excerpts(
        [], parsed, ["steps.py", "many.py"], sources, 10_000, listed={"many.py::f4"}
    )
    assert omitted == 0
    by_file = {row["file"]: row["names"] for row in unshown}
    # The class body is cut at 60 lines; the methods below the cut still exist.
    assert by_file["steps.py"] == ", ".join(f"step_{n}" for n in range(20, 30))
    assert by_file["many.py"].startswith("f3, f5")
    assert by_file["many.py"].endswith("f15 and 4 more")


def test_names_past_the_budget_are_counted(tmp_path):
    body = "".join(f"def operation_with_a_long_name_{n}():\n    return {n}\n\n\n" for n in range(15))
    files = [f"m{n}.py" for n in range(12)]
    parsed = _index(tmp_path, dict.fromkeys(files, body))
    *_, unshown, omitted = module_excerpts([], parsed, files, _sources(tmp_path, parsed), 10_000)
    assert unshown
    assert omitted == len(files) - len(unshown) > 0


@pytest.mark.parametrize("exports", [1, 40])
def test_a_file_is_read_once_however_much_it_exports(tmp_path, monkeypatch, exports):
    parsed = _index(tmp_path, {"m.py": _many_functions(exports, 5)})
    source = _sources(tmp_path, parsed)["m.py"]
    api = [{"name": s.name, "id": s.id, "file": "m.py"} for s in parsed["m.py"].symbols]
    whole: list[str] = []
    decode, minified = evidence_mod._decode_text, excerpts_mod.looks_minified
    monkeypatch.setattr(
        evidence_mod, "_decode_text", lambda raw: whole.append("split") or decode(raw)
    )
    monkeypatch.setattr(
        excerpts_mod,
        "looks_minified",
        lambda text, limits: whole.append("minified") or minified(text, limits),
    )
    selection, *_ = module_excerpts(api, parsed, ["m.py"], {"m.py": source}, 100_000)
    assert len(selection.included) == exports
    assert whole == ["minified", "split"]

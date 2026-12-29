"""Who writes a name or a path: one walk answers every step of a run."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind, mentions
from repowise.core.analysis.dead_code.mentions import Mentions
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

#: Every kind of finding that asks for a name or a path, in each language with
#: a step of its own.
_REPO = {
    "pkg/used.py": "def used():\n    return 1\n\n\ndef spare():\n    return 2\n",
    "pkg/app.py": "from pkg.used import used\n\nused()\n",
    "pkg/lonely.py": "class Lonely:\n    pass\n",
    "web/lib.ts": "export function render() { return 1 }\nexport function idle$() { return 2 }\n",
    "web/app.ts": "import { render } from './lib';\nrender();\n",
    "web/orphan.ts": "export const orphan = 1;\n",
    "go/main.go": "package main\n\nfunc Helper() int { return 1 }\n\nfunc main() {}\n",
    "c/a.c": "typedef struct _Box { int x; } Box;\n/* spare_c */\nint spare_c(void) { return 1; }\n",
    "jvm/A.java": "package a;\n\npublic class A { }\n",
    "jvm/B.java": "package a;\n\nclass B { A a; }\n",
    "mpp/Common.kt": "package k\n\nexpect fun platform(): String\n",
    "cs/Thing.cs": "namespace N { public class Thing { public void Unused() { } } }\n",
    "docs/guide.md": "See `pkg/lonely.py` and web/orphan.ts.\n",
}


def _analyzer(root: Path) -> DeadCodeAnalyzer:
    parser, builder, source = ASTParser(), GraphBuilder(repo_path=root), {}
    for rel, text in _REPO.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    for info in FileTraverser(root).traverse():
        source[info.path] = Path(info.abs_path).read_bytes()
        builder.add_file(parser.parse_file(info, source[info.path]))
    return DeadCodeAnalyzer(builder.build(), parsed_files=builder._parsed_files, source_map=source)


@pytest.fixture
def walks(monkeypatch) -> list[int]:
    seen: list[int] = []
    real = Mentions._walk
    monkeypatch.setattr(
        Mentions, "_walk", lambda self, *a: seen.append(len(self.source_map)) or real(self, *a)
    )
    return seen


def test_a_run_walks_the_texts_once_and_splits_each_once(tmp_path, monkeypatch, walks) -> None:
    split: Counter[bytes] = Counter()
    real = mentions.split_words
    monkeypatch.setattr(
        mentions, "split_words", lambda blob, is_js: split.update([blob]) or real(blob, is_js)
    )
    analyzer = _analyzer(tmp_path)
    report = analyzer.analyze({"min_confidence": 0.0})
    kinds = {f.kind for f in report.findings}
    assert {DeadCodeKind.UNREACHABLE_FILE, DeadCodeKind.UNUSED_EXPORT} <= kinds
    assert walks == [len(_REPO)]
    assert split == Counter(text.encode() for text in _REPO.values())


def test_an_unannounced_question_is_answered_by_another_walk(walks) -> None:
    asked = Mentions({"a.py": b"first second", "b.sh": b"run ./a.py", "c.sh": b"lib/a.py a.py"})
    asked.expect({b"first"}, {"a.py"})
    assert walks == []
    assert asked.writers({b"first"}) == {b"first": {"a.py"}}
    assert asked.namers({"a.py"}) == {"a.py": ["b.sh", "c.sh"]}
    assert len(walks) == 1
    assert asked.writers({b"second", b"absent"}) == {b"second": {"a.py"}}
    assert asked.writers({b"absent"}) == {}
    assert len(walks) == 2


def test_a_plain_name_inside_a_dollar_name_counts_only_as_a_part() -> None:
    asked = Mentions({"a.ts": b"foo$bar baz", "b.py": b"foo$bar"})
    names = {b"foo", b"bar", b"baz"}
    assert asked.writers(names) == {b"foo": {"b.py"}, b"bar": {"b.py"}, b"baz": {"a.ts"}}
    both = {"a.ts", "b.py"}
    assert asked.writers(names, parts=True) == {b"foo": both, b"bar": both, b"baz": {"a.ts"}}
    # The merged answer is the caller's own.
    assert asked.writers({b"foo"}) == {b"foo": {"b.py"}}

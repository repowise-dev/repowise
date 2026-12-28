"""Fixtures shared by the ingestion tests."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.document_extractors import document_extractors
from repowise.core.registry import plugins

_MARK = re.compile(r"/\*(\w+)\*/")

Files = dict[str, str]
Asked = Callable[[Files | str], dict[str, str]]


@pytest.fixture
def extractor_registry(monkeypatch):
    monkeypatch.setattr(document_extractors, "_impls", {})
    monkeypatch.setattr(document_extractors, "_chosen", None)
    monkeypatch.setattr(plugins, "load_plugins", lambda: [])


@pytest.fixture
def loops_in_every_language(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report loops for Go, Rust and the like too, so a test can see which links close one."""
    monkeypatch.setattr("repowise.core.ingestion.cycles._takes_part", lambda path, data: True)


@pytest.fixture
def asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Asked:
    """The line of what each marked call runs, with the file in front where it is not
    main.cpp. Read from a whole build, which knows the includes."""
    made: list[CallResolver] = []
    init = CallResolver.__init__

    def keep(self: CallResolver, *args: object, **named: object) -> None:
        init(self, *args, **named)  # type: ignore[arg-type]
        made.append(self)

    monkeypatch.setattr(CallResolver, "__init__", keep)

    def ask(files: Files | str) -> dict[str, str]:
        files = {"main.cpp": files} if isinstance(files, str) else files
        for path, text in files.items():
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        builder, parser, places = GraphBuilder(tmp_path), ASTParser(), {}
        for info in FileTraverser(tmp_path).traverse():
            parsed = parser.parse_file(info, Path(info.abs_path).read_bytes())
            in_front = "" if info.path == "main.cpp" else f"{info.path}:"
            places |= {s.id: f"{in_front}{s.start_line}" for s in parsed.symbols}
            builder.add_file(parsed)
        builder.build()
        engine = made[-1]._cpp_engine()
        found: dict[str, str] = {}
        for path, text in files.items():
            for mark in _MARK.finditer(text):
                answer = engine.answers(path)[len(text[: mark.end()].encode())]
                assert answer.unknown != "error", "a rule raised: see type_engine_body_failed"
                unknown = f"?{answer.unknown}" if answer.unknown else "outside"
                found[mark[1]] = " ".join(places[s] for s in answer.symbols) or unknown
        return found

    return ask

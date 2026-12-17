"""JVM types a framework finds and holds are not dead.

Each case runs the whole analysis over a small Maven-less repository.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_SRC = "src/main/java/org/acme"


def _dead(root: Path, files: dict[str, str]) -> set[str]:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    parser, builder = ASTParser(), GraphBuilder(repo_path=root)
    source_map: dict[str, bytes] = {}
    for info in FileTraverser(root).traverse():
        source_map[info.path] = Path(info.abs_path).read_bytes()
        builder.add_file(parser.parse_file(info, source_map[info.path]))
    builder.set_source_map(source_map)
    report = DeadCodeAnalyzer(builder.build(), source_map=source_map, repo_root=root).analyze(
        {"min_confidence": 0.0}
    )
    return {f"{f.file_path}::{f.symbol_name}" if f.symbol_name else f.file_path for f in report.findings}


def test_registered_types_and_handler_holders_are_not_reported(tmp_path: Path) -> None:
    files = {
        f"{_SRC}/a/Codecs.java": (
            "package org.acme.a;\n@JacksonComponent\npublic class Codecs {\n"
            "  public static class Serializer {}\n  public static class Deserializer {}\n}\n"
        ),
        f"{_SRC}/b/Errors.java": (
            "package org.acme.b;\npublic class Errors {\n"
            "  @ServerExceptionMapper\n  public Object map(RuntimeException e) { return e; }\n}\n"
        ),
        f"{_SRC}/c/CacheHeaders.java": (
            "package org.acme.c;\npublic class CacheHeaders {\n"
            "  public void register(@Observes Filters filters) {}\n}\n"
        ),
        f"{_SRC}/d/Log4jFactory.java": (
            'package org.acme.d;\n@Plugin(name = "x", category = "y")\npublic class Log4jFactory {}\n'
        ),
        f"{_SRC}/e/Leftover.java": (
            "package org.acme.e;\npublic class Leftover {\n  public void run() {}\n}\n"
        ),
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert dead == {f"{_SRC}/e/Leftover.java"}


def test_a_java_meta_annotation_registers_what_it_annotates(tmp_path: Path) -> None:
    files = {
        f"{_SRC}/app/UseCase.java": (
            "package org.acme.app;\nimport org.springframework.stereotype.Service;\n"
            "@Service\n@Retention(RetentionPolicy.RUNTIME)\npublic @interface UseCase {}\n"
        ),
        f"{_SRC}/app/pay/SendMoney.java": (
            "package org.acme.app.pay;\nimport org.acme.app.UseCase;\n"
            "@UseCase\npublic class SendMoney {}\n"
        ),
        f"{_SRC}/other/Plain.java": "package org.acme.other;\npublic class Plain {}\n",
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert f"{_SRC}/app/pay/SendMoney.java" not in dead
    assert f"{_SRC}/other/Plain.java" in dead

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
    graph = builder.build()
    builder.add_framework_edges()
    report = DeadCodeAnalyzer(graph, source_map=source_map, repo_root=root).analyze(
        {"min_confidence": 0.0}
    )
    return {
        f"{f.file_path}::{f.symbol_name}" if f.symbol_name else f.file_path for f in report.findings
    }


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
        f"{_SRC}/d/Audit.java": (
            "package org.acme.d;\npublic class Audit {\n"
            "  void on(@jakarta.enterprise.event.Observes Saved event) {}\n}\n"
        ),
        # A lifecycle hook alone registers nothing.
        f"{_SRC}/f/Warmup.java": (
            "package org.acme.f;\npublic class Warmup {\n  @PostConstruct\n  void init() {}\n}\n"
        ),
        f"{_SRC}/e/Leftover.java": (
            "package org.acme.e;\npublic class Leftover {\n  public void run() {}\n}\n"
        ),
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert dead == {f"{_SRC}/e/Leftover.java", f"{_SRC}/f/Warmup.java"}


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
        f"{_SRC}/other/Plain.java": "package org.acme.other;\n@Audited\npublic class Plain {}\n",
        # A commented-out annotation does not register.
        f"{_SRC}/other/Audited.java": "package org.acme.other;\n// @Service\npublic @interface Audited {}\n",
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert f"{_SRC}/app/pay/SendMoney.java" not in dead
    assert f"{_SRC}/other/Plain.java" in dead


def test_a_nested_service_provider_keeps_its_outer_class(tmp_path: Path) -> None:
    files = {
        "src/main/resources/META-INF/services/org.acme.op.Factory": "org.acme.op.CheckId$CheckIdFactory\n",
        f"{_SRC}/op/Factory.java": "package org.acme.op;\npublic interface Factory {}\n",
        f"{_SRC}/op/CheckId.java": (
            "package org.acme.op;\npublic class CheckId {\n"
            "  public static final class CheckIdFactory implements Factory {}\n}\n"
        ),
    }
    dead = {d.partition("::")[0] for d in _dead(tmp_path, files)}
    assert f"{_SRC}/op/CheckId.java" not in dead


def test_a_faces_or_cdi_bean_is_held_by_its_container(tmp_path: Path) -> None:
    # One package each, so no sibling keeps another reachable.
    files = {
        f"{_SRC}/flow/Booking.java": (
            'package org.acme.flow;\n@Named\n@FlowScoped("booking")\npublic class Booking {}\n'
        ),
        f"{_SRC}/login/Login.java": "package org.acme.login;\n@jakarta.inject.Named\npublic class Login {}\n",
        f"{_SRC}/search/Search.java": "package org.acme.search;\n@Model\npublic class Search {}\n",
        f"{_SRC}/spin/Spinner.java": (
            'package org.acme.spin;\n@FacesComponent("acme.Spinner")\npublic class Spinner {}\n'
        ),
        # Matched by the whole name: a JPA named query or graph registers nothing,
        # and neither does ``@Named`` qualifying a field.
        f"{_SRC}/db/Leftover.java": (
            'package org.acme.db;\n@NamedQuery(name = "x", query = "y")\n'
            '@NamedEntityGraph(name = "g")\npublic class Leftover {}\n'
        ),
        f"{_SRC}/form/Form.java": "package org.acme.form;\n@ModelAttribute\npublic class Form {}\n",
        f"{_SRC}/pay/Payer.java": (
            'package org.acme.pay;\npublic class Payer {\n  @Inject @Named("fast") Gateway gateway;\n}\n'
        ),
    }
    dead = _dead(tmp_path, files)
    assert {d.partition("::")[0] for d in dead} == {
        f"{_SRC}/db/Leftover.java",
        f"{_SRC}/form/Form.java",
        f"{_SRC}/pay/Payer.java",
    }
    assert f"{_SRC}/db/Leftover.java::Leftover" in dead

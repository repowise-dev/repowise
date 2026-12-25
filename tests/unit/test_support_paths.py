"""Support-path classification: examples and docs versus the system itself."""

from __future__ import annotations

import pytest

from repowise.core.support_paths import (
    classification_token,
    file_population,
    is_doc_or_config_path,
    is_example_path,
    is_example_project_path,
    is_support_path,
)


@pytest.mark.parametrize(
    "path",
    [
        "examples/demo.rs",
        "example/main.go",
        "_examples/basic/index.js",
        "samples/sample.py",
        "demos/app/main.ts",
        "benches/parser.rs",
        "benchmarks/run.py",
        "benchmark/run.py",
        # Workspace members keep their own example trees, so the match is not
        # anchored to the repo root.
        "crates/render/examples/window.rs",
        "packages/core/benches/walk.py",
        # A compound name whose head word is plural samples or examples.
        "aeron-samples/src/main/java/io/aeron/samples/BasicPublisher.java",
        "modules/spring_examples/App.java",
        # Apps a test or a guide runs, with any separator.
        "test_apps/openapi_test_app/main.py",
        "packages/sample-app/src/main.ts",
    ],
)
def test_example_dirs_are_examples(path: str):
    assert is_example_path(path)
    assert is_support_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "src/parser.rs",
        "src/render/layout.py",
        # Basename only: a module *about* examples is production code.
        "src/examples.py",
        "src/benchmark_runner.go",
        "benchmark.py",
        "include/benchmark/benchmark.h",
        # Not a whole segment.
        "src/examples_helper/util.py",
        # The head word decides: these are about examples, or one example.
        "src/examples-api/routes.ts",
        "hello-example/main.py",
    ],
)
def test_production_paths_are_not_examples(path: str):
    assert not is_example_path(path)
    assert not is_support_path(path)


@pytest.mark.parametrize(
    "path",
    ["docs/guide/main.c", "doc/build.py", "website/theme/index.ts", "docs_src/tutorial001/main.py"],
)
def test_doc_dirs_are_support_but_not_examples(path: str):
    """The distinction the two predicates exist for.

    A docs tree is not the system, so it is support material. But it is not
    example code either: it is prose infrastructure, and callers grouping code
    into modules should not treat it as a demo of the subject.
    """
    assert is_support_path(path)
    assert not is_example_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "src/main/java/com/example/demo/OrderService.java",
        "app/src/main/java/com/example/myapp/MainActivity.kt",
        "src/main/java/org/springframework/samples/petclinic/owner/Owner.java",
        "lib/src/commonMain/kotlin/org/example/Shared.kt",
    ],
)
def test_a_jvm_package_named_after_examples_is_not_an_example_project(path: str):
    assert not is_example_project_path(path)
    assert not is_support_path(path)
    # Grouping and findings keep the folder-name answer.
    assert is_example_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "examples/quickstart/main.go",
        "examples/shop/src/main/java/com/shop/Cart.java",
        "aeron-samples/src/main/java/io/aeron/samples/Ping.java",
        "src/examples/java/com/acme/Demo.java",
        "benchmark/run.py",
        # A plain ``src/`` is no proof: these repos keep their samples in it.
        "src/examples/WpfApp/MainWindow.xaml.cs",
        "src/Security/samples/Identity/Program.cs",
        # Next to the language folder, not below it.
        "src/main/resources/examples/Demo.java",
        # A benchmark package holds benchmarks.
        "src/jmh/java/io/acme/benchmarks/ParseBenchmark.java",
    ],
)
def test_example_projects(path: str):
    assert is_example_project_path(path)
    assert is_example_path(path)


@pytest.mark.parametrize("path", ["src/main/java/com/acme/App.java", "src/examples.py", "main.go"])
def test_other_paths_are_not_example_projects(path: str):
    assert not is_example_project_path(path)


def test_matching_is_case_insensitive():
    assert is_example_path("Examples/Demo.cs")
    assert is_support_path("Docs/Guide.md")


def test_classification_token_prefers_suffix_and_falls_back_to_dotfile_name():
    """#2454: `.env` has no pathlib suffix; its whole name is the token."""
    assert classification_token("config.yaml") == ".yaml"
    assert classification_token(".env") == ".env"
    assert classification_token("proj/.ENV") == ".env"


class TestClassificationToken:
    """classification_token picks the right token for suffix vs dotfile."""

    def test_regular_extension(self):
        assert classification_token("config.yaml") == ".yaml"

    def test_dotfile_returns_name(self):
        """`.env` has no suffix — the whole name is the token."""
        assert classification_token(".env") == ".env"

    def test_nested_dotfile(self):
        assert classification_token("proj/.env") == ".env"

    def test_non_dotfile_without_suffix(self):
        """A file like `Makefile` has no suffix and is not a dotfile — its
        name is returned, but that is fine since it is not in CONFIG_EXTENSIONS."""
        assert classification_token("Makefile") == "makefile"


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "proj/.env",
        "packages/core/.env",
        "foo.env",
        "config.yaml",
        "docs/guide.md",
    ],
)
def test_config_and_doc_paths(path: str):
    assert is_doc_or_config_path(path)


@pytest.mark.parametrize("path", ["src/parser.rs", "src/env.py", ".gitignore", "Makefile"])
def test_production_paths_are_not_doc_or_config(path: str):
    assert not is_doc_or_config_path(path)


def test_dotenv_dotfile_is_not_production():
    """#2379: `.env` is the file CONFIG_EXTENSIONS names by name.

    PurePosixPath('.env').suffix is empty, so the suffix-only check never
    matched the ".env" entry, and every surface that hides non-production
    code treated a checked-in .env as production source.
    """
    assert file_population(".env", is_test=False) == "doc"
    assert file_population("proj/.env", is_test=False) == "doc"
    # The fallback matches the dotfile name against the sets; it does not
    # promote every dotfile, so an unnamed one stays production.
    assert file_population(".gitignore", is_test=False) == "production"


@pytest.mark.parametrize(
    "path",
    [
        "src/main/java/org/acme/benchmarks/MapBench.java",
        "documentation/spring-boot-docs/src/main/java/org/springframework/boot/docs/MyApp.java",
    ],
)
def test_a_jvm_package_of_benchmarks_or_manual_snippets_is_support(path: str):
    assert is_support_path(path)

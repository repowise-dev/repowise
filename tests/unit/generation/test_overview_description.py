"""The keyless overview opens with what the project says it is.

Without a model the overview used to open with structure only ("`x` is a
python codebase of 404 files"), while the project's own one-line purpose sat
on disk in its manifest or README. The context now carries that description,
manifest first and README second (the order the C4 system context uses), and
the stub template prints it before the structural sentence.
"""

from __future__ import annotations

import pytest

from repowise.core.generation.context_assembler import ContextAssembler

_STRUCTURAL = "`testrepo` is a "


def _render(sample_config, structure, repo_path) -> tuple[str, str]:
    from repowise.core.generation.page_generator import PageGenerator
    from repowise.core.providers.llm.mock import MockProvider

    assembler = ContextAssembler(sample_config, repo_path=repo_path)
    gen = PageGenerator(MockProvider(), assembler, sample_config)
    ctx = assembler.assemble_repo_overview(structure, {}, [], {}, repo_name="testrepo")
    return ctx.description, gen._render("stub/repo_overview.j2", ctx=ctx, repo_git_summary=None)


def _summary(page: str) -> str:
    return page.split("## Project Summary", 1)[1].split("\n## ", 1)[0].strip()


def test_readme_only(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "README.md").write_text(
        "# tool\n\n[![ci](https://x/badge.svg)](https://x)\n\n"
        "An open source multi-tool for exploring and publishing data.\n\n## Install\n"
    )
    description, page = _render(sample_config, sample_repo_structure, tmp_path)

    assert description == "An open source multi-tool for exploring and publishing data."
    summary = _summary(page)
    assert summary.startswith(description + "\n\n" + _STRUCTURAL)


def test_manifest_only(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "tool"\ndescription = "Fast structured logging."\n'
    )
    description, page = _render(sample_config, sample_repo_structure, tmp_path)

    assert description == "Fast structured logging."
    assert _summary(page).startswith("Fast structured logging.\n\n" + _STRUCTURAL)


def test_manifest_wins_over_readme(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "package.json").write_text('{"name": "tool", "description": "From the manifest."}')
    (tmp_path / "README.md").write_text("From the README.\n")
    description, _ = _render(sample_config, sample_repo_structure, tmp_path)

    assert description == "From the manifest."


@pytest.mark.parametrize("with_repo_path", [True, False])
def test_neither_renders_as_before(sample_config, sample_repo_structure, tmp_path, with_repo_path):
    """No manifest description and no README prose: no placeholder, same page."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "tool"\n')
    (tmp_path / "README.md").write_text("# tool\n\n## Usage\n\n```sh\ntool run\n```\n")
    description, page = _render(
        sample_config, sample_repo_structure, tmp_path if with_repo_path else None
    )
    _, without = _render(sample_config, sample_repo_structure, None)

    assert description == ""
    assert page == without
    assert _summary(page).startswith(_STRUCTURAL)


def test_description_is_cut_to_two_sentences(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "README.md").write_text(
        "Tool parses logs. It indexes them fast. It also has a web UI.\nAnd a CLI.\n"
    )
    description, _ = _render(sample_config, sample_repo_structure, tmp_path)

    assert description == "Tool parses logs. It indexes them fast."


def test_a_long_description_is_capped(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "README.md").write_text("word " * 200 + "end.\n")
    description, _ = _render(sample_config, sample_repo_structure, tmp_path)

    assert len(description) <= 300
    assert description.endswith("…")
    assert "  " not in description


def test_a_long_description_without_spaces_stays_within_the_cap(
    sample_config, sample_repo_structure, tmp_path
):
    (tmp_path / "README.md").write_text("x" * 400 + ".\n")
    description, _ = _render(sample_config, sample_repo_structure, tmp_path)

    assert len(description) == 300
    assert description.endswith("…")


def test_prose_under_a_section_heading_is_not_the_description(
    sample_config, sample_repo_structure, tmp_path
):
    """The first prose under "## Installation" is an install step, not what the project is."""
    (tmp_path / "README.md").write_text("# Foo\n\n## Installation\n\nRun pip install foo.\n")
    description, page = _render(sample_config, sample_repo_structure, tmp_path)
    _, without = _render(sample_config, sample_repo_structure, None)

    assert description == ""
    assert page == without

"""Without a README introduction, the keyless overview quotes the root manifest's description."""

from __future__ import annotations

from repowise.core.generation.context_assembler import ContextAssembler
from repowise.core.generation.flow_entries import DocSection
from repowise.core.generation.page_generator import PageGenerator
from repowise.core.providers.llm.mock import MockProvider


def _page(config, structure, repo_path, introduction=None) -> str:
    assembler = ContextAssembler(config, repo_path=repo_path)
    ctx = assembler.assemble_repo_overview(structure, {}, [], {}, repo_name="testrepo")
    gen = PageGenerator(MockProvider(), assembler, config)
    return gen._render(
        "stub/repo_overview.j2", ctx=ctx, repo_git_summary=None, introduction=introduction
    )


def test_quotes_the_manifest_description(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "tool"\ndescription = "Reads logs, e.g. from nginx."\n'
    )
    page = _page(sample_config, sample_repo_structure, tmp_path)

    quoted = "> Reads logs, e.g. from nginx.\n>\n> From the project's manifest\n"
    assert f"## Project Summary\n\n{quoted}\n" in page


def test_the_readme_introduction_wins(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "package.json").write_text('{"description": "From package.json."}')
    said = DocSection("README.md", "", 3, 3, "It reads logs.", ())
    page = _page(sample_config, sample_repo_structure, tmp_path, introduction=said)

    assert "> It reads logs.\n" in page
    assert "From package.json." not in page


def test_no_description_leaves_the_page_as_it_was(sample_config, sample_repo_structure, tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "tool"\n')
    page = _page(sample_config, sample_repo_structure, tmp_path)

    assert page == _page(sample_config, sample_repo_structure, None)
    assert "From the project's manifest" not in page


def test_a_long_description_is_one_line_of_300_characters(
    sample_config, sample_repo_structure, tmp_path
):
    (tmp_path / "package.json").write_text('{"description": "%s"}' % ("word\\n" * 200))
    page = _page(sample_config, sample_repo_structure, tmp_path)

    quote = next(line for line in page.splitlines() if line.startswith("> word"))
    assert len(quote) <= len("> ") + 300
    assert quote.endswith("…")

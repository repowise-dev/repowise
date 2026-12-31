"""An update leaves the spotlights a full index of the same tree writes."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.generation import ContextAssembler, GenerationConfig, PageGenerator
from repowise.core.generation.page_generator import PriorPage
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.providers.llm.template import TemplateProvider

#: More candidates than the ten a small repository keeps.
FUNCTIONS = 14


def _write_repo(root: Path, callers: dict[int, int]) -> None:
    """``lib_<i>.py`` defines ``work_<i>``; *callers* says how many files call it."""
    for i in range(FUNCTIONS):
        (root / f"lib_{i}.py").write_text(
            f'def work_{i}(x):\n    """Do step {i}."""\n    y = x + {i}\n    z = y * 2\n    return z\n'
        )
    for i, count in callers.items():
        for n in range(count):
            (root / f"use_{i}_{n}.py").write_text(
                f"from lib_{i} import work_{i}\n\n\ndef _go_{i}_{n}():\n    return work_{i}({n})\n"
            )


async def _render(root: Path, *, prior: dict | None = None, changed: set[str] | None = None):
    traverser, parser = FileTraverser(root), ASTParser()
    builder = GraphBuilder(root)
    parsed, sources = [], {}
    for info in traverser.traverse():
        sources[info.path] = Path(info.abs_path).read_bytes()
        parsed.append(parser.parse_file(info, sources[info.path]))
        builder.add_file(parsed[-1])
    builder.build()
    config = GenerationConfig(
        deterministic=True, file_pages_only=changed is not None, enable_onboarding=False
    )
    generator = PageGenerator(
        TemplateProvider(), ContextAssembler(config), config, prior_pages=prior or {}
    )
    pages = await generator.generate_all(
        [p for p in parsed if changed is None or p.file_info.path in changed],
        sources,
        builder,
        traverser.get_repo_structure(),
        "r",
    )
    return {p.page_id: p for p in pages}


def _spotlights(pages: dict) -> dict:
    return {pid: page for pid, page in pages.items() if page.page_type == "symbol_spotlight"}


def _stored(pages: dict) -> dict[str, PriorPage]:
    return {
        page_id: PriorPage(
            p.source_hash, "", "", title=p.title, metadata=dict(p.metadata), freshness_status="fresh"
        )
        for page_id, p in pages.items()
    }


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _write_repo(tmp_path, {i: FUNCTIONS - i for i in range(FUNCTIONS)})
    return tmp_path


async def test_an_edit_elsewhere_renders_no_spotlight(repo: Path) -> None:
    before = await _render(repo)
    assert len(_spotlights(before)) == 10
    (repo / "lib_13.py").write_text((repo / "lib_13.py").read_text() + "\n# a note\n")

    # Among the changed file's own symbols ``work_13`` would be the most used.
    after = await _render(repo, prior=_stored(before), changed={"lib_13.py"})
    assert set(after) == {"file_page:lib_13.py"}


async def test_new_callers_move_the_pages_of_files_nobody_edited(repo: Path) -> None:
    before = await _render(repo)
    new = {f"use_12_{n}.py" for n in range(2, 9)} | {"use_0_14.py"}
    _write_repo(repo, {12: 9, 0: 15})

    moved = _spotlights(await _render(repo, prior=_stored(before), changed=new))

    fresh = _spotlights(await _render(repo))
    first, earned = "symbol_spotlight:lib_0.py::work_0", "symbol_spotlight:lib_12.py::work_12"
    assert earned not in before
    assert set(moved) == {first, earned}
    kept = {page_id: page for page_id, page in before.items() if page_id in fresh}
    after = {**kept, **moved}
    assert after.keys() == fresh.keys()
    for page_id, page in fresh.items():
        assert (after[page_id].content, after[page_id].metadata) == (page.content, page.metadata)


async def test_a_deleted_caller_leaves_the_page_of_what_it_called(repo: Path) -> None:
    before = await _render(repo)
    (repo / "use_3_0.py").unlink()

    # No file of the change is left to render.
    moved = _spotlights(await _render(repo, prior=_stored(before), changed=set()))

    page_id = "symbol_spotlight:lib_3.py::work_3"
    assert set(moved) == {page_id}
    assert moved[page_id].content == (await _render(repo))[page_id].content


async def test_a_stale_spotlight_is_rendered_again(repo: Path) -> None:
    stored = _stored(await _render(repo))
    page_id = "symbol_spotlight:lib_3.py::work_3"
    stored[page_id] = replace(stored[page_id], freshness_status="stale")

    after = await _render(repo, prior=stored, changed={"lib_13.py"})
    assert set(_spotlights(after)) == {page_id}


async def test_an_overload_set_is_spotlit_by_its_implementation(repo: Path) -> None:
    """The stubs share its id, and the index stores nothing of their own."""
    (repo / "lib_0.py").write_text(
        "from typing import overload\n\n\n"
        "@overload\ndef work_0(x: int) -> int: ...\n\n\n"
        "@overload\ndef work_0(x: str) -> str: ...\n\n\n"
        'def work_0(x, factor=2):\n    """Do step 0."""\n    y = x * factor\n    return y\n'
    )

    page = _spotlights(await _render(repo))["symbol_spotlight:lib_0.py::work_0"]

    assert "factor=2" in page.content
    assert "x: int" not in page.content

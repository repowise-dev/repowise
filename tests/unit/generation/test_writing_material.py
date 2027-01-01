"""What a module page's prompt is written from is gathered only for a page a model writes."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.generation.context import assembler as assembler_mod
from repowise.core.generation.context_assembler import ContextAssembler
from repowise.core.generation.page_generator import PageGenerator
from tests.unit.generation.test_package_public_api import (
    _api,
    _context,
    _index,
    _RecordingProvider,
)

_REPO = {
    "kit/pyproject.toml": '[project]\nname = "kit"\n',
    "kit/kit/__init__.py": "from .client import Client\n",
    "kit/kit/client.py": 'class Client:\n    """Sends requests."""\n',
    "tests/test_client.py": "from kit.client import Client\n\n\ndef test_client():\n    Client()\n",
}
_GATHERERS = (
    "symbol_weight",
    "module_excerpts",
    "files_not_read",
    "module_readmes",
    "importing_tests",
    "git_activity",
    "build_module_facts",
)


async def _module_page(tmp_path: Path, config, provider):
    parsed = _index(tmp_path, _REPO)
    (tmp_path / "kit" / "README.md").write_text("# Kit\n\nSends requests for the shop.\n")
    graph = nx.DiGraph()
    graph.add_node("tests/test_client.py", is_test=True)
    graph.add_edge(
        "tests/test_client.py", "kit/kit/client.py", edge_type="imports", imported_names=["Client"]
    )
    assembler = ContextAssembler(config, repo_path=tmp_path)
    gen = PageGenerator(provider, assembler, config, repo_path=tmp_path)
    return await gen.generate_module_page(
        "Kit",
        "python",
        [_context("kit/kit/client.py")],
        graph,
        target_path="kit",
        git_meta_map={
            "kit/kit/client.py": {"commit_count_90d": 4, "prior_defect_count": 2},
        },
        public_api=_api(parsed, "kit/"),
        parsed_files=parsed,
        source_map={p: (tmp_path / p).read_bytes() for p in parsed},
    )


async def test_a_page_a_model_writes_gets_every_fact(tmp_path, sample_config):
    provider = _RecordingProvider()
    await _module_page(tmp_path, sample_config, provider)

    prompt = provider._calls[-1]["user_prompt"]
    start = prompt.index("```json\n") + len("```json\n")
    facts = json.loads(prompt[start : prompt.index("\n```", start)])
    assert [row["name"] for row in facts["public_api"]] == ["Client"]
    assert "Sends requests." in facts["code_excerpts"][0]["code"]
    assert "Sends requests for the shop." in facts["readmes"][0]["text"]
    assert facts["tests"][0]["file"].endswith("test_client.py")
    assert facts["change_history"]
    assert "## Changing it safely" in prompt


@pytest.mark.parametrize("name", _GATHERERS)
async def test_a_page_built_without_a_model_gathers_none_of_it(
    tmp_path, sample_config, monkeypatch, name
):
    config = replace(sample_config, deterministic=True)
    provider = _RecordingProvider()
    before = await _module_page(tmp_path, config, provider)

    def unread(*_args, **_kwargs):
        raise AssertionError(f"{name} is read only by a model's prompt")

    monkeypatch.setattr(assembler_mod, name, unread)
    after = await _module_page(tmp_path, config, provider)

    assert not provider._calls
    assert (after.content, after.digest, after.metadata) == (
        before.content,
        before.digest,
        before.metadata,
    )


def _own_style(tmp_path: Path, templates: dict[str, str]) -> None:
    style = tmp_path / ".repowise" / "styles" / "ours"
    (style / "templates" / "stub").mkdir(parents=True)
    (style / "style.yaml").write_text("name: ours\nsystem_note: Be brief.\n")
    for name, text in templates.items():
        (style / "templates" / name).write_text(text)


async def test_a_style_with_its_own_stub_can_print_it(tmp_path, sample_config):
    _own_style(
        tmp_path,
        {
            "stub/module_page.j2": "{{ ctx.readmes | length }} readme, {{ ctx.tests | length }} test\n"
        },
    )
    config = replace(sample_config, deterministic=True, wiki_style="ours")
    page = await _module_page(tmp_path, config, _RecordingProvider())
    assert "1 readme, 1 test" in page.content


async def test_the_built_in_stub_prints_none_of_it(tmp_path, sample_config):
    config = replace(sample_config, deterministic=True)
    without = await _module_page(tmp_path, config, _RecordingProvider())
    # Any templates folder makes the page gather it all; this one replaces nothing.
    _own_style(tmp_path, {})
    gathered = await _module_page(
        tmp_path, replace(config, wiki_style="ours"), _RecordingProvider()
    )
    assert (gathered.content, gathered.digest, gathered.metadata) == (
        without.content,
        without.digest,
        without.metadata,
    )

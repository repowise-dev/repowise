"""Inline-marker decisions are attributed to the marker they came from.

The scan groups every marker in a file together and hands the group to one LLM
call. Before this, the whole group's context was joined into a single span and
given to every decision the call returned, so the substring gate could verify a
decision against a *different* marker's text and stamp it ``exact`` — and every
decision inherited the first marker's line number.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from repowise.core.analysis.decision_extractor import DecisionExtractor

# The two markers sit far enough apart that their ±20-line context windows do
# not overlap, so a span carrying the other marker's words can only have come
# from the join this test exists to rule out.
_FILLER = "\n".join(f"    x{i} = {i}" for i in range(60))
_SOURCE = (
    "def connect():\n"
    "    # DECISION: pin the driver to 2.x because 3.x drops the sync API\n"
    "    return driver.connect()\n"
    f"{_FILLER}\n"
    "def render():\n"
    "    # DECISION: render server-side so the crawler sees the markup\n"
    "    return html\n"
)
_SECOND_MARKER_LINE = 65


class _StubProvider:
    """Returns one canned JSON payload and remembers the prompt it was given."""

    def __init__(self, payload: list[dict]) -> None:
        self._payload = payload
        self.prompt = ""

    async def generate(self, system: str, prompt: str, **kwargs: object) -> SimpleNamespace:
        self.prompt = prompt
        return SimpleNamespace(content=json.dumps(self._payload))


def _write_source(tmp_path):
    (tmp_path / "app.py").write_text(_SOURCE, encoding="utf-8")


async def test_each_decision_is_scoped_to_its_own_marker(tmp_path):
    _write_source(tmp_path)
    provider = _StubProvider(
        [
            {
                "marker_line": 2,
                "title": "Pin the driver to 2.x",
                "decision": "pin the driver to 2.x",
                "rationale": "3.x drops the sync API",
            },
            {
                "marker_line": _SECOND_MARKER_LINE,
                "title": "Render server-side",
                "decision": "render server-side",
                "rationale": "so the crawler sees the markup",
            },
        ]
    )

    decisions = await DecisionExtractor(
        repo_path=tmp_path, provider=provider
    ).scan_inline_markers()

    by_title = {d.title: d for d in decisions}
    assert len(by_title) == 2
    assert by_title["Pin the driver to 2.x"].evidence_line == 2
    assert by_title["Render server-side"].evidence_line == _SECOND_MARKER_LINE
    # Each span is its own marker's context, not the file's markers joined.
    assert "crawler" not in by_title["Pin the driver to 2.x"].source_text
    assert "sync API" not in by_title["Render server-side"].source_text
    # The prompt has to carry the line numbers for any of this to be answerable.
    assert "line 2" in provider.prompt
    assert f"line {_SECOND_MARKER_LINE}" in provider.prompt


async def test_unattributable_decision_gets_no_span_rather_than_a_neighbours(tmp_path):
    """No usable ``marker_line`` and more than one marker: attribute nothing.

    The gate then leaves the record ``unverified``, which is the honest
    verdict. Verifying it against whichever marker happened to be first is
    what produced rationales belonging to a different decision.
    """
    _write_source(tmp_path)
    provider = _StubProvider(
        [
            {
                "title": "Something the model did not locate",
                "decision": "render server-side",
                "rationale": "so the crawler sees the markup",
            }
        ]
    )

    decisions = await DecisionExtractor(
        repo_path=tmp_path, provider=provider
    ).scan_inline_markers()

    assert len(decisions) == 1
    assert decisions[0].evidence_line is None
    assert decisions[0].source_text == ""


async def test_single_marker_file_needs_no_hint(tmp_path):
    """One marker in the file is unambiguous, hint or not."""
    (tmp_path / "app.py").write_text(
        "# DECISION: pin the driver to 2.x because 3.x drops the sync API\n",
        encoding="utf-8",
    )
    provider = _StubProvider(
        [{"title": "Pin the driver", "decision": "pin the driver to 2.x"}]
    )

    decisions = await DecisionExtractor(
        repo_path=tmp_path, provider=provider
    ).scan_inline_markers()

    assert len(decisions) == 1
    assert decisions[0].evidence_line == 1
    assert "pin the driver" in decisions[0].source_text


async def test_affected_files_skip_doc_links_and_co_change_partners(tmp_path):
    """A doc linking the file and a co-change partner on either sort side are not affected (#5472)."""
    import networkx as nx

    (tmp_path / "app.py").write_text(
        "# DECISION: pin the driver to 2.x because 3.x drops the sync API\n",
        encoding="utf-8",
    )
    g: nx.DiGraph[str] = nx.DiGraph()
    g.add_edge("main.py", "app.py", edge_type="imports")
    g.add_edge("README.md", "app.py", edge_type="documents")
    # Stored once in path order, so one partner is a predecessor and one a successor.
    g.add_edge("aaa.py", "app.py", edge_type="co_changes")
    g.add_edge("app.py", "zzz.py", edge_type="co_changes")
    for file_node in ("main.py", "app.py", "aaa.py", "zzz.py"):
        g.nodes[file_node]["node_type"] = "file"
    provider = _StubProvider([{"title": "Pin the driver", "decision": "pin the driver to 2.x"}])

    decisions = await DecisionExtractor(
        repo_path=tmp_path, provider=provider, graph=g
    ).scan_inline_markers()

    assert len(decisions) == 1
    assert set(decisions[0].affected_files) == {"app.py", "main.py"}


async def test_affected_files_skip_symbols_and_external_packages(tmp_path):
    """Symbol nodes and ``external:`` packages are not affected files (#5698).

    They carry no git metadata, so staleness would otherwise count every
    inline-marker record as changed from the first index.
    """
    import networkx as nx

    (tmp_path / "app.py").write_text(
        "# DECISION: pin the driver to 2.x because 3.x drops the sync API\n",
        encoding="utf-8",
    )
    g: nx.DiGraph[str] = nx.DiGraph()
    g.add_edge("main.py", "app.py", edge_type="imports")
    g.add_edge("app.py", "app.py::run", edge_type="defines")
    g.add_edge("external:requests", "app.py", edge_type="imports")
    g.nodes["main.py"]["node_type"] = "file"
    g.nodes["app.py"]["node_type"] = "file"
    g.nodes["app.py::run"]["node_type"] = "symbol"
    # ``external:`` nodes get no ``node_type`` attribute at all.
    provider = _StubProvider([{"title": "Pin the driver", "decision": "pin the driver to 2.x"}])

    decisions = await DecisionExtractor(
        repo_path=tmp_path, provider=provider, graph=g
    ).scan_inline_markers()

    assert len(decisions) == 1
    assert set(decisions[0].affected_files) == {"app.py", "main.py"}


@pytest.mark.parametrize("with_model", [True, False])
async def test_affected_files_start_with_the_own_file_in_a_fixed_order(tmp_path, with_model):
    """Answers show the first few files only, so the marker's own file must not be cut off."""
    import networkx as nx

    (tmp_path / "models.py").write_text(
        "# DECISION: pin the driver to 2.x because 3.x drops the sync API\n",
        encoding="utf-8",
    )
    callers = [f"caller_{n}.py" for n in range(8)]
    g: nx.DiGraph[str] = nx.DiGraph()
    for caller in reversed(callers):
        g.add_edge(caller, "models.py", edge_type="imports")
    for file_node in ("models.py", *callers):
        g.nodes[file_node]["node_type"] = "file"
    provider = (
        _StubProvider([{"title": "Pin the driver", "decision": "pin the driver to 2.x"}])
        if with_model
        else None
    )

    decisions = await DecisionExtractor(
        repo_path=tmp_path, provider=provider, graph=g
    ).scan_inline_markers()

    assert len(decisions) == 1
    assert decisions[0].affected_files == ["models.py", *callers]


def test_markers_inside_a_list_marker_fence_are_ignored():
    from repowise.core.analysis.decisions.markers import find_markers, strip_code_blocks

    for opener, closer in [("- ```", "```"), ("1. ~~~", "~~~")]:
        text = f"{opener}\n# WHY: only an example\n{closer}\n\n# WHY: real marker\n"

        markers = find_markers("README.md", text)
        assert [m["text"] for m in markers] == ["real marker"]
        stripped = strip_code_blocks(text)
        assert "# WHY: only an example" not in stripped
        assert "# WHY: real marker" in stripped


def test_markers_in_a_longer_fence_are_ignored():
    from repowise.core.analysis.decisions.markers import find_markers

    text = "````md\n```\n# WHY: only an example\n```\n````\n\n# WHY: real marker\n"

    markers = find_markers("README.md", text)
    assert [m["text"] for m in markers] == ["real marker"]


def test_rst_markers_keep_the_line_toggle():
    from repowise.core.analysis.decisions.markers import find_markers

    text = "Long title\n~~~~~~~~~~\n\nSub\n~~~\n\n# WHY: real marker\n"

    markers = find_markers("README.rst", text)
    assert [m["text"] for m in markers] == ["real marker"]

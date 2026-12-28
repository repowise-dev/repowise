"""Tests for the shared MCP budgeter and reversible truncation.

Covers:
* OmissionCollector — round-trip through the omission store, inline markers,
  and the degrade-to-silent-drop posture on store failure.
* truncate_to_budget — dropped symbols / targets / skeleton texts are
  recoverable, and keep/drop decisions are unchanged by the collector.
* fit_to_budget — the block-shedding ceiling: a no-op under budget, sheds in
  the tool's declared order over it, and every drop stays expandable.
* get_symbol — omission-ref overload (``repowise#<12-hex>``), query
  filtering, and byte-identical normal symbol resolution.
* Migrated tools (get_dead_code, get_risk trim helper, get_overview) — no
  silent truncation: every drop yields ``_meta.omitted`` refs that expand.
* CLI round-trip — ``repowise expand`` resolves MCP-origin rows.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from repowise.core.distill.markers import MARKER_RE
from repowise.core.distill.store import OmissionStore, default_store_path
from repowise.server.mcp_server._budget import (
    CHAR_BUDGET,
    CHARS_PER_TOKEN,
    HOST_MCP_TOKEN_CAP_DEFAULT,
    OmissionCollector,
    effective_char_budget,
    fit_to_budget,
    host_token_cap,
    over_budget,
    truncate_to_budget,
)
from repowise.server.mcp_server._budget.budgeter import entitled_floor


@pytest.fixture
def repo_root(tmp_path: Path) -> Path:
    """A fake repo that has opted into repowise (so the store is repo-local)."""
    (tmp_path / ".repowise").mkdir()
    return tmp_path


def _store_get(repo: Path, ref: str, query: str | None = None) -> str | None:
    store = OmissionStore(default_store_path(repo))
    try:
        return store.get(ref, query=query)
    finally:
        store.close()


def _joined(repo: Path, refs: list[str]) -> str:
    """Every omission doc the refs point at, concatenated."""
    return chr(10).join(_store_get(repo, r) or "" for r in refs)


def _store_record(repo: Path, ref: str) -> dict | None:
    store = OmissionStore(default_store_path(repo))
    try:
        return store.get_record(ref)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# OmissionCollector
# ---------------------------------------------------------------------------


def test_collector_combined_doc_round_trip(repo_root: Path):
    collector = OmissionCollector("test_tool", repo_root=repo_root)
    collector.add("first chunk", "alpha line one\nalpha line two")
    collector.add("second chunk", [{"file_path": "x.py", "count": 3}])

    response: dict = {"_meta": {"timing_ms": 1.0}}
    collector.attach(response)

    marker = response["omission_marker"]
    assert MARKER_RE.fullmatch(marker)
    omitted = response["_meta"]["omitted"]
    assert omitted["refs"] and omitted["tokens"] > 0
    assert "get_symbol" in omitted["restore"] and "repowise expand" in omitted["restore"]

    ref = omitted["refs"][0]
    content = _store_get(repo_root, ref)
    assert content is not None
    assert "alpha line one" in content
    assert "first chunk" in content and "second chunk" in content
    assert '"file_path": "x.py"' in content
    assert _store_record(repo_root, ref)["source"] == "mcp:test_tool"


def test_collector_merges_existing_omission_refs(repo_root: Path):
    first = OmissionCollector("test_tool", repo_root=repo_root)
    first.add("first", "alpha")
    response: dict = {"_meta": {}}
    first.attach(response)

    second = OmissionCollector("test_tool", repo_root=repo_root)
    second.add("second", "beta")
    second.attach(response)

    refs = response["_meta"]["omitted"]["refs"]
    assert len(refs) == 2
    assert "alpha" in (_store_get(repo_root, refs[0]) or "")
    assert "beta" in (_store_get(repo_root, refs[1]) or "")


def test_collector_inline_marker_is_byte_identical(repo_root: Path):
    collector = OmissionCollector("test_tool", repo_root=repo_root)
    original = "def f():\n    return 1\n\n# tail"
    marker = collector.add_inline("skeleton of x.py", original)
    assert marker is not None and MARKER_RE.fullmatch(marker)

    response: dict = {}
    collector.attach(response)
    refs = response["_meta"]["omitted"]["refs"]
    assert len(refs) == 1
    # Inline rows store the content alone — expand returns it verbatim.
    assert _store_get(repo_root, refs[0]) == original
    # No combined doc was queued, so no top-level marker.
    assert "omission_marker" not in response


def test_collector_store_failure_degrades_silently(tmp_path: Path):
    # A *file* where the store's parent directory should be makes every
    # write fail; the collector must degrade to silent-drop, never raise.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    collector = OmissionCollector("test_tool", store_path=blocker / "omissions.db")

    assert collector.add_inline("label", "content") is None
    collector.add("label", "queued content")
    response: dict = {"_meta": {}}
    collector.attach(response)
    assert "omission_marker" not in response
    assert "omitted" not in response["_meta"]
    assert "recovery_unavailable" in response["_meta"]


def test_collector_keeps_large_recovery_document_in_one_call(repo_root: Path):
    collector = OmissionCollector("test_tool", repo_root=repo_root)
    collector.add("large", "x" * 70_000)
    response: dict = {"_meta": {}}
    collector.attach(response)

    refs = response["_meta"]["omitted"]["refs"]
    assert len(refs) == 1
    assert "omission_markers" not in response
    recovered = _store_get(repo_root, refs[0]) or ""
    assert recovered.endswith("x" * 70_000)


# ---------------------------------------------------------------------------
# Host-cap compliance — the response ceiling tracks MAX_MCP_OUTPUT_TOKENS so a
# result never trips the host's reject-with-isError path (plan 3.1).
# ---------------------------------------------------------------------------


class TestHostCapCompliance:
    def test_host_token_cap_default_when_unset(self, monkeypatch):
        monkeypatch.delenv("MAX_MCP_OUTPUT_TOKENS", raising=False)
        assert host_token_cap() == HOST_MCP_TOKEN_CAP_DEFAULT

    def test_host_token_cap_reads_env_override(self, monkeypatch):
        monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "5000")
        assert host_token_cap() == 5000

    def test_host_token_cap_ignores_garbage_and_nonpositive(self, monkeypatch):
        for bad in ("", "  ", "not-a-number", "0", "-100"):
            monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", bad)
            assert host_token_cap() == HOST_MCP_TOKEN_CAP_DEFAULT

    def test_default_host_cap_leaves_configured_budget_untouched(self, monkeypatch):
        # 8000-token budget << 25000-token host cap: the common case is unchanged.
        monkeypatch.delenv("MAX_MCP_OUTPUT_TOKENS", raising=False)
        assert effective_char_budget() == CHAR_BUDGET

    def test_narrowed_host_cap_pulls_budget_under_it(self, monkeypatch):
        monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "5000")
        eff = effective_char_budget()
        assert eff < CHAR_BUDGET
        # Invariant: the ceiling always stays strictly under the host's raw cap
        # (in chars), with margin for estimator error + the JSON envelope.
        assert eff < host_token_cap() * CHARS_PER_TOKEN

    def test_effective_budget_never_exceeds_host_cap_across_range(self, monkeypatch):
        for cap in (1000, 5000, 12000, 25000, 100000):
            monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", str(cap))
            assert effective_char_budget() < cap * CHARS_PER_TOKEN

    def test_truncate_default_budget_honors_narrowed_host_cap(self, monkeypatch):
        # With no explicit char_budget, a big response must truncate under a
        # narrowed host cap where it would have fit the flat 32000-char budget.
        monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "2000")
        out = truncate_to_budget(_big_response(n_targets=3, n_symbols=20))
        assert out["truncated"] is True


# ---------------------------------------------------------------------------
# truncate_to_budget with a collector
# ---------------------------------------------------------------------------


def _big_response(n_targets: int = 4, n_symbols: int = 40) -> dict:
    targets = {}
    for i in range(n_targets):
        name = f"pkg/mod_{i}/file_{i}.py"
        targets[name] = {
            "target": name,
            "type": "file",
            "docs": {
                "title": f"File {i}",
                "content_md": f"BODY_{i} " + "x" * 2000,
                "symbols": [
                    {
                        "name": f"Sym{i}_{j}",
                        "kind": "function",
                        "signature": f"def sym_{j}(...)",
                        "docstring": "d" * 200,
                    }
                    for j in range(n_symbols)
                ],
            },
        }
    return {"targets": targets, "_meta": {"timing_ms": 1.0}}


def test_budgeter_dropped_content_recoverable(repo_root: Path):
    response = _big_response()
    collector = OmissionCollector("get_context", repo_root=repo_root)
    out = truncate_to_budget(response, char_budget=4000, collector=collector)

    assert out["truncated"] is True
    omitted = out["_meta"]["omitted"]
    assert omitted["refs"]
    assert MARKER_RE.fullmatch(out["omission_marker"])

    # Everything reported as dropped must be findable in the stored doc(s).
    stored = "\n".join(_store_get(repo_root, r) or "" for r in omitted["refs"])
    for tgt_name in out["dropped_targets"]:
        assert f"dropped target {tgt_name}" in stored
    for names in out["dropped_symbols"].values():
        for name in names:
            assert name in stored
    # Stage-1 heavy fields are captured too.
    assert "BODY_" in stored


def test_budgeter_decisions_unchanged_by_collector(repo_root: Path):
    fixture = _big_response()
    plain = truncate_to_budget(copy.deepcopy(fixture), char_budget=4000)
    collector = OmissionCollector("get_context", repo_root=repo_root)
    collected = truncate_to_budget(copy.deepcopy(fixture), char_budget=4000, collector=collector)

    # Strip the additive reversibility fields; the rest must be identical.
    collected.pop("omission_marker", None)
    collected.pop("omission_markers", None)
    collected["_meta"].pop("omitted", None)
    assert json.dumps(collected, sort_keys=True, default=str) == json.dumps(
        plain, sort_keys=True, default=str
    )


def _module_target(name: str, n_files: int, *, summary_len: int = 500, n_symbols: int = 10) -> dict:
    """A module target whose file rows arrive ranked, highest first."""
    rows = [
        {
            "path": f"packages/core/src/repowise/core/ingestion/mod_{i:03d}.py",
            "description": f"Module part {i}",
            "confidence_score": 0.9,
        }
        for i in range(n_files)
    ]
    return {
        "target": name,
        "type": "module",
        "docs": {
            "title": "Ingestion",
            "summary": "s" * summary_len,
            "symbols": [
                {"name": f"Sym{j}", "kind": "function", "signature": "def sym(...)"}
                for j in range(n_symbols)
            ],
            "files": rows,
            "files_total": n_files,
            "files_emitted": n_files,
        },
    }


def test_truncate_keeps_ranked_file_prefix_within_share(repo_root: Path):
    """A 240-row module over budget keeps a ranked prefix, not an empty list."""
    name = "packages/core/src/repowise/core/ingestion"
    collector = OmissionCollector("get_context", repo_root=repo_root)
    out = truncate_to_budget(
        {"targets": {name: _module_target(name, 240)}},
        char_budget=9000,
        collector=collector,
        record_counts=True,
    )

    docs = out["targets"][name]["docs"]
    files = docs["files"]
    assert len(files) >= entitled_floor(240)
    assert len(files) < 240
    assert files[0]["path"].endswith("mod_000.py")
    assert [f["path"] for f in files] == sorted(f["path"] for f in files)
    assert docs["files_total"] == 240
    assert docs["files_emitted"] == len(files)
    assert docs["files_omitted"] == 240 - len(files)
    assert docs["files_reduced_reason"] == "response_budget"
    assert "docs.files" not in out.get("dropped_blocks", {}).get(name, [])
    # The collector's marker lands after the fit, so the fitted payload is
    # the targets mapping, not the whole attached response.
    assert len(json.dumps(out["targets"], separators=(",", ":"), default=str)) <= 9000

    # The shed tail stays recoverable through the collector.
    stored = _joined(repo_root, out["_meta"]["omitted"]["refs"])
    assert "mod_239.py" in stored


def test_truncate_trims_capped_file_list_instead_of_dropping_it():
    """A construction-capped list (15 of 275 rows) trims toward its floor."""
    name = "packages/core/src/repowise/core/ingestion"
    target = _module_target(name, 15)
    target["docs"]["files_total"] = 275
    target["docs"]["files_emitted"] = 15
    target["docs"]["files_reduced_reason"] = "construction_cap"
    target["docs"]["files_truncated"] = True
    target["docs"]["files_omitted"] = 260
    out = truncate_to_budget({"targets": {name: target}}, char_budget=2000, record_counts=True)

    docs = out["targets"][name]["docs"]
    files = docs["files"]
    assert len(files) >= entitled_floor(15)
    assert len(files) < 15
    assert docs["files_total"] == 275
    assert docs["files_emitted"] == len(files)
    assert docs["files_omitted"] == 275 - len(files)
    assert docs["files_reduced_reason"] == "construction_cap_and_response_budget"
    assert "docs.files" not in out.get("dropped_blocks", {}).get(name, [])


def test_truncate_leaves_small_module_files_untouched():
    """A small module under budget keeps every file row and no truncation flag."""
    name = "packages/core/src/repowise/core/ingestion"
    before = _module_target(name, 5, summary_len=100, n_symbols=2)
    out = truncate_to_budget({"targets": {name: copy.deepcopy(before)}}, char_budget=9000)

    assert "truncated" not in out
    assert out["targets"][name]["docs"]["files"] == before["docs"]["files"]


def test_truncate_drops_files_whole_only_when_the_floor_cannot_fit():
    """Last resort: a floor that busts the share still drops the block whole."""
    name = "packages/core/src/repowise/core/ingestion"
    out = truncate_to_budget(
        {"targets": {name: _module_target(name, 15)}},
        char_budget=1000,
        record_counts=True,
    )

    docs = out["targets"][name]["docs"]
    assert "files" not in docs
    assert docs["files_total"] == 15
    assert docs["files_emitted"] == 0
    assert docs["files_omitted"] == 15
    assert docs["files_reduced_reason"] == "response_budget"
    assert "docs.files" in out.get("dropped_blocks", {}).get(name, [])


def test_truncate_stage_2a_keeps_target_that_fits_after_file_trim():
    """Stage 2a eviction sizes survivors with files trimmed, not full.

    Three modules whose identity cards bust the budget: with symbols alone
    trimmed the two survivors still look over budget, so the old sizing
    evicted a second target; with the files cut to their floor as well they
    fit, so only one target goes and the survivors keep their file prefix.
    """
    names = [f"pkg/mod_{i}" for i in range(3)]
    targets = {name: _module_target(name, 15, summary_len=3000) for name in names}
    out = truncate_to_budget({"targets": targets}, char_budget=8500, record_counts=True)

    assert out.get("dropped_targets") == ["pkg/mod_0"]
    assert sorted(out["targets"]) == ["pkg/mod_1", "pkg/mod_2"]
    assert len(json.dumps(out, separators=(",", ":"), default=str)) <= 8500
    for target in out["targets"].values():
        docs = target["docs"]
        assert len(docs["symbols"]) >= entitled_floor(10)
        assert len(docs["files"]) >= entitled_floor(15)
        assert docs["files_total"] == 15
        assert docs["files_emitted"] == len(docs["files"])
        assert docs["files_reduced_reason"] == "response_budget"


def test_truncate_file_trim_stops_at_first_row_over_share():
    """File trimming keeps a prefix: it stops at the first row over the share.

    Five rows, floor three: the fourth row is too large to fit once the
    floor is met, but the fifth row is tiny and would fit in the room the
    fourth leaves. The old loop skipped the fourth and kept the fifth, so
    the kept list was not a prefix of the ranked rows; the fix breaks at
    the fourth row instead. The share leaves headroom for the counts fields
    the trim writes after the loop, so the tail-shed loop cannot pop the
    tail row back off and hide the difference.
    """
    name = "pkg/mod"
    target = _module_target(name, 5, summary_len=100, n_symbols=0)
    rows = target["docs"]["files"]
    rows[3]["description"] = "d" * 600
    rows[4]["description"] = "tiny"
    costs = [len(json.dumps(row, separators=(",", ":"), default=str)) for row in rows]
    probe = copy.deepcopy(target)
    probe["docs"]["files"] = []
    base = len(json.dumps(probe, separators=(",", ":"), default=str))
    share = base + 200 + sum(costs[:3]) + costs[4] + 3
    assert costs[3] > 200 + costs[4]  # the large row really does not fit
    envelope = {
        "targets": {name: target},
        "truncated": False,
        "dropped_targets": [],
        "dropped_symbols": {},
    }
    overhead = len(json.dumps(envelope, separators=(",", ":"), default=str)) - len(
        json.dumps(target, separators=(",", ":"), default=str)
    )
    out = truncate_to_budget(
        {"targets": {name: target}}, char_budget=overhead + share, record_counts=True
    )

    docs = out["targets"][name]["docs"]
    assert [row["path"] for row in docs["files"]] == [row["path"] for row in rows[:3]]
    assert docs["files_total"] == 5
    assert docs["files_emitted"] == 3
    assert docs["files_omitted"] == 2
    assert docs["files_reduced_reason"] == "response_budget"
    assert out["truncated"] is True
    assert len(json.dumps(out, separators=(",", ":"), default=str)) <= overhead + share


def test_truncate_symbol_trim_stops_at_first_row_over_share():
    """Symbol trimming keeps a prefix: it stops at the first row over the share.

    Five symbols, floor three: the fourth symbol is too large to fit once the
    floor is met, but the fifth symbol is tiny and would fit in the room the
    fourth leaves. The old loop skipped the fourth and kept the fifth, so
    the kept list was not a prefix of the ranked symbols; the fix breaks at
    the fourth symbol instead. Centrality pins the ranked order, since the
    priority sort would otherwise push the large fourth symbol to the tail.
    The share leaves headroom for the counts fields the trim writes after
    the loop, so nothing after the trim sheds the tail symbol back off and
    hides the difference.
    """
    name = "pkg/mod"
    target = _module_target(name, 0, summary_len=100, n_symbols=5)
    symbols = target["docs"]["symbols"]
    for rank, sym in enumerate(symbols):
        sym["pagerank"] = 0.5 - rank * 0.1
    symbols[3]["docstring"] = "d" * 600
    costs = [len(json.dumps(sym, separators=(",", ":"), default=str)) for sym in symbols]
    probe = copy.deepcopy(target)
    probe["docs"]["symbols"] = []
    base = len(json.dumps(probe, separators=(",", ":"), default=str))
    share = base + 200 + sum(costs[:3]) + costs[4] + 3
    assert costs[3] > 200 + costs[4]  # the large symbol really does not fit
    envelope = {
        "targets": {name: target},
        "truncated": False,
        "dropped_targets": [],
        "dropped_symbols": {},
    }
    overhead = len(json.dumps(envelope, separators=(",", ":"), default=str)) - len(
        json.dumps(target, separators=(",", ":"), default=str)
    )
    out = truncate_to_budget(
        {"targets": {name: target}}, char_budget=overhead + share, record_counts=True
    )

    docs = out["targets"][name]["docs"]
    assert [sym["name"] for sym in docs["symbols"]] == ["Sym0", "Sym1", "Sym2"]
    assert docs["symbols_total"] == 5
    assert docs["symbols_emitted"] == 3
    assert docs["symbols_reduced_reason"] == "response_budget"
    assert out["dropped_symbols"][name] == ["Sym3", "Sym4"]
    assert out["truncated"] is True
    assert len(json.dumps(out, separators=(",", ":"), default=str)) <= overhead + share


# ---------------------------------------------------------------------------
# fit_to_budget — the block-shedding ceiling
# ---------------------------------------------------------------------------


def _blocks_response(pad: int = 0) -> dict:
    return {
        "title": "repo",
        "keep_me": {"entry_points": ["main.py"]},
        "cheap": "c" * pad,
        "dear": {"rows": ["d" * pad]},
        "nested": {"heavy": "h" * pad, "light": 1},
        "ranked": [{"row": i, "body": "r" * pad} for i in range(6)],
        "_meta": {"timing_ms": 1.0},
    }


_ORDER = ("cheap", "nested.heavy", "dear", "ranked[]")


def _narrow_budget(monkeypatch, tokens: int) -> None:
    """Pull the host cap down so a small fixture counts as oversized."""
    monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", str(tokens))


def test_fit_to_budget_is_a_noop_under_budget(repo_root: Path):
    """The common case: a response that fits keeps every block, untouched."""
    response = _blocks_response(pad=50)
    before = json.dumps(response, sort_keys=True, default=str)
    collector = OmissionCollector("get_overview", repo_root=repo_root)

    out = fit_to_budget(response, _ORDER, collector)

    assert json.dumps(out, sort_keys=True, default=str) == before
    assert "truncated" not in out
    assert collector.empty


def test_fit_to_budget_sheds_in_declared_order(repo_root: Path, monkeypatch):
    _narrow_budget(monkeypatch, 1200)
    response = _blocks_response(pad=1200)
    collector = OmissionCollector("get_overview", repo_root=repo_root)

    out = fit_to_budget(response, _ORDER, collector)
    collector.attach(out)

    assert out["truncated"] is True
    # Cheapest first, and shedding stops as soon as it fits.
    assert "cheap" not in out
    assert out["title"] == "repo"
    assert out["keep_me"] == {"entry_points": ["main.py"]}
    assert not over_budget(out)
    refs = out["_meta"]["omitted"]["refs"]
    stored = _joined(repo_root, refs)
    assert "cccc" in stored


def test_fit_to_budget_sheds_a_nested_block(repo_root: Path, monkeypatch):
    _narrow_budget(monkeypatch, 900)
    response = _blocks_response(pad=1500)
    collector = OmissionCollector("get_overview", repo_root=repo_root)

    fit_to_budget(response, ("nested.heavy",), collector)

    assert "heavy" not in response["nested"]
    assert response["nested"]["light"] == 1


def test_fit_to_budget_trims_a_ranked_tail_but_never_empties_it(repo_root: Path, monkeypatch):
    _narrow_budget(monkeypatch, 700)
    response = {"results": [{"row": i, "body": "r" * 900} for i in range(6)]}
    collector = OmissionCollector("search_codebase", repo_root=repo_root)

    fit_to_budget(response, ("results[]",), collector)
    collector.attach(response)

    assert len(response["results"]) == 1
    assert response["results"][0]["row"] == 0  # best-ranked survives
    refs = response["_meta"]["omitted"]["refs"]
    stored = _joined(repo_root, refs)
    assert '"row": 5' in stored


@pytest.mark.parametrize("shape", ["list", "dict", "aliased"])
def test_fit_to_budget_tail_stops_at_the_first_row_that_fits(repo_root: Path, shape: str):
    """The tail sheds exactly to the fit line: one row fewer would still be over.

    ``aliased`` serialises the same list twice, so each dropped row frees
    twice its own size; the shed must still stop at the first fit.
    """
    rows = [{"row": i, "body": "r" * (i % 7 * 40)} for i in range(400)]
    every = list(rows)  # the shed pops ``rows`` itself
    response: dict = {"results": {f"k{i}": row for i, row in enumerate(rows)}}
    if shape != "dict":
        response = {"results": rows}
    if shape == "aliased":
        response["mirror"] = rows
    budget, headroom = 9000, 100
    collector = OmissionCollector("search_codebase", repo_root=repo_root)

    fit_to_budget(response, ("results[]",), collector, char_budget=budget, headroom=headroom)

    # The flag lands after the last fit check, so it is not part of the fit.
    assert response.pop("truncated") is True
    kept = response["results"]
    assert 1 < len(kept) < 400
    assert not over_budget(response, headroom=headroom, char_budget=budget)
    nxt = len(kept)
    if isinstance(kept, dict):
        kept[f"k{nxt}"] = every[nxt]
    else:
        kept.append(every[nxt])
    assert over_budget(response, headroom=headroom, char_budget=budget)


def test_fit_to_budget_reports_total_emitted_and_reason(repo_root: Path):
    response = {"results": [{"row": i, "body": "r" * 1000} for i in range(6)]}
    collector = OmissionCollector("get_answer", repo_root=repo_root)

    fit_to_budget(
        response,
        ("results[]",),
        collector,
        char_budget=2200,
        headroom=0,
        record_counts=True,
    )
    collector.attach(response)

    assert response["results_total"] == 6
    assert response["results_emitted"] == len(response["results"])
    assert response["results_reduced_reason"] == "response_budget"
    assert response["results_truncated"] is True
    assert response["results_omitted"] == 6 - len(response["results"])


def test_fit_to_budget_composes_projection_reason_and_full_omission_count(
    repo_root: Path,
):
    response = {
        "results": [{"row": i, "body": "r" * 1000} for i in range(3)],
        "results_total": 8,
        "results_emitted": 3,
        "results_reduced_reason": "confidence_projection_and_deduplication",
    }
    collector = OmissionCollector("get_answer", repo_root=repo_root)

    fit_to_budget(
        response,
        ("results[]",),
        collector,
        char_budget=2200,
        headroom=0,
        record_counts=True,
    )
    collector.attach(response)

    assert response["results_total"] == 8
    assert response["results_emitted"] == len(response["results"])
    assert response["results_reduced_reason"].endswith("_and_response_budget")
    assert response["results_omitted"] == 8 - len(response["results"])


def test_fit_to_budget_can_reduce_a_ranked_mapping(repo_root: Path):
    response = {"targets": {f"src/{i}.py": {"body": "x" * 1000} for i in range(6)}}
    collector = OmissionCollector("get_risk", repo_root=repo_root)

    fit_to_budget(
        response,
        ("targets[]",),
        collector,
        char_budget=2200,
        headroom=0,
        record_counts=True,
    )

    assert response["targets_total"] == 6
    assert response["targets_emitted"] == len(response["targets"])
    assert response["targets_reduced_reason"] == "response_budget"


def _skeleton_response(text_chars: int = 12000) -> dict:
    return {
        "targets": {
            "pkg/big.py": {
                "target": "pkg/big.py",
                "type": "file",
                "docs": {"title": "Big", "symbols": [{"name": "f", "kind": "function"}]},
                "skeleton": {
                    "mode": "smart",
                    "tokens": text_chars // 4,
                    "full_tokens": text_chars,
                    "text": "line\n" * (text_chars // 5),
                },
            }
        },
        "_meta": {},
    }


def test_skeleton_stage_replaces_text_with_marker(repo_root: Path):
    response = _skeleton_response()
    original = response["targets"]["pkg/big.py"]["skeleton"]["text"]
    collector = OmissionCollector("get_context", repo_root=repo_root)
    out = truncate_to_budget(response, char_budget=2000, collector=collector)

    skel = out["targets"]["pkg/big.py"]["skeleton"]
    assert skel["omitted"] is True
    assert MARKER_RE.fullmatch(skel["text"])
    assert out["truncated"] is True
    ref = MARKER_RE.fullmatch(skel["text"]).group("ref")
    assert _store_get(repo_root, ref) == original


def test_skeleton_stage_without_collector_drops_with_note():
    out = truncate_to_budget(_skeleton_response(), char_budget=2000)
    skel = out["targets"]["pkg/big.py"]["skeleton"]
    assert "text" not in skel
    assert skel["omitted"] is True
    assert "budget" in skel["note"]


# ---------------------------------------------------------------------------
# get_symbol — omission-ref overload + normal-path stability
# ---------------------------------------------------------------------------


def _put_row(repo: Path, content: str, source: str = "mcp:test") -> str:
    store = OmissionStore(default_store_path(repo))
    try:
        return store.put(content, source=source, original_tokens=100, kept_tokens=0)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_get_symbol_resolves_omission_ref(setup_mcp, repo_root: Path):
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import get_symbol

    mcp_mod._repo_path = str(repo_root)
    content = "ERROR first\nok line\nERROR second"
    ref = _put_row(repo_root, content)

    result = await get_symbol(f"repowise#{ref}")
    assert result["kind"] == "omission"
    assert result["content"] == content
    assert result["source"] == "mcp:test"
    assert result["ref"] == f"repowise#{ref}"
    assert "created_at" in result

    filtered = await get_symbol(f"repowise#{ref}", query="^ERROR")
    assert filtered["content"] == "ERROR first\nERROR second"
    assert filtered["query"] == "^ERROR"


@pytest.mark.asyncio
async def test_get_symbol_accepts_pasted_marker(setup_mcp, repo_root: Path):
    import repowise.server.mcp_server as mcp_mod
    from repowise.core.distill.markers import render_marker
    from repowise.server.mcp_server import get_symbol

    mcp_mod._repo_path = str(repo_root)
    ref = _put_row(repo_root, "stashed content")
    marker = render_marker(ref, 1, 3)

    result = await get_symbol(marker)
    assert result["content"] == "stashed content"


@pytest.mark.asyncio
async def test_get_symbol_unknown_ref_errors(setup_mcp, repo_root: Path):
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import get_symbol

    mcp_mod._repo_path = str(repo_root)
    result = await get_symbol("repowise#" + "0" * 12)
    assert "error" in result
    assert "expired" in result["error"]


@pytest.mark.asyncio
async def test_get_symbol_normal_path_byte_identical(setup_mcp, repo_root: Path):
    """A real symbol_id slices the exact on-disk byte range, served in
    Read's numbered format (line content verbatim after the number+tab)."""
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import get_symbol

    src = repo_root / "src" / "auth"
    src.mkdir(parents=True)
    lines = [f"line {i}" for i in range(1, 121)]
    (src / "service.py").write_text("\n".join(lines), encoding="utf-8")
    mcp_mod._repo_path = str(repo_root)

    # WikiSymbol fixture rows: login spans lines 20..40 (see conftest).
    result = await get_symbol("src/auth/service.py::login")
    assert result["source"] == "\n".join(f"{n:>6}\t{lines[n - 1]}" for n in range(20, 41))
    assert result["start_line"] == 20 and result["end_line"] == 40
    assert result["truncated"] is False


# ---------------------------------------------------------------------------
# Migrated tools — no silent truncation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_dead_code_truncation_is_expandable(setup_mcp, repo_root: Path):
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import get_dead_code

    mcp_mod._repo_path = str(repo_root)
    # Fixture has two high-tier findings (0.9, 0.7); limit=1 drops the second.
    result = await get_dead_code(limit=1)
    assert result["tiers"]["high"]["truncated"] is True
    omitted = result["_meta"]["omitted"]
    assert omitted["refs"]

    stored = "\n".join(_store_get(repo_root, r) or "" for r in omitted["refs"])
    assert "deprecated_login" in stored  # the dropped high finding
    assert "high-tier findings beyond limit=1" in stored
    rec = _store_record(repo_root, omitted["refs"][0])
    assert rec["source"] == "mcp:get_dead_code"


@pytest.mark.asyncio
async def test_get_overview_stays_under_a_narrowed_host_cap(
    setup_mcp, repo_root: Path, monkeypatch
):
    """The ceiling is real end to end: no block of a live tool escapes it."""
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import get_overview, tool_middleware

    mcp_mod._repo_path = str(repo_root)
    budgeted = tool_middleware(get_overview)
    full = await budgeted(include=["tools"])
    assert "truncated" not in full  # normal cap: nothing sheds
    assert full["tool_surface"]["recipes"]

    monkeypatch.setenv("MAX_MCP_OUTPUT_TOKENS", "700")
    trimmed = await budgeted(include=["tools"])

    assert trimmed["truncated"] is True
    assert not trimmed.get("tool_surface", {}).get("recipes")
    assert trimmed["title"] == full["title"]
    accounting = trimmed["_meta"]["response_budget"]
    assert len(json.dumps(trimmed, separators=(",", ":"), default=str)) <= accounting[
        "limit_chars"
    ]
    stored = _joined(repo_root, trimmed["_meta"]["omitted"]["refs"])
    assert "answer_question" in stored


def test_risk_trim_blast_lists_collects_drops(repo_root: Path):
    from repowise.server.mcp_server.tool_risk import _trim_blast_lists

    blast = {
        "transitive_affected": [f"pkg/f{i}.py" for i in range(20)],
        "structural_impact_score": 4.2,
    }
    collector = OmissionCollector("get_risk", repo_root=repo_root)
    trimmed = _trim_blast_lists(blast, None, collector)
    assert len(trimmed["transitive_affected"]) == 15
    assert trimmed["transitive_affected_truncated_total"] == 20
    # The raw structural score is a scales-only projection on the MCP surface.
    assert "structural_impact_score" not in trimmed
    assert "overall_risk_score" not in trimmed
    scaled = _trim_blast_lists(blast, None, None, full_scale=True)
    assert scaled["structural_impact_score"] == 4.2
    assert "overall_risk_score_compatibility" not in scaled

    response: dict = {"_meta": {}}
    collector.attach(response)
    refs = response["_meta"]["omitted"]["refs"]
    stored = _store_get(repo_root, refs[0])
    assert "pkg/f19.py" in stored and "pkg/f15.py" in stored
    assert "pkg/f14.py" not in stored  # kept entries are not stored


@pytest.mark.asyncio
async def test_get_overview_module_cap_is_expandable(setup_mcp, session, repo_root: Path):
    from datetime import UTC, datetime

    import repowise.server.mcp_server as mcp_mod
    from repowise.core.persistence.models import Page
    from repowise.server.mcp_server import get_overview
    from repowise.server.mcp_server.tool_overview import _MODULE_CAP

    now = datetime(2026, 3, 19, tzinfo=UTC)
    for i in range(25):
        session.add(
            Page(
                id=f"module_page:src/extra{i:02d}",
                repository_id=setup_mcp,
                page_type="module_page",
                title=f"Extra Module {i:02d}",
                content=f"# Extra Module {i:02d}\n\nFiller.",
                target_path=f"src/extra{i:02d}",
                source_hash=f"extra{i}",
                model_name="mock",
                provider_name="mock",
                generation_level=4,
                confidence=0.9,
                freshness_status="fresh",
                metadata_json="{}",
                created_at=now,
                updated_at=now,
            )
        )
    await session.flush()

    mcp_mod._repo_path = str(repo_root)
    result = await get_overview()
    assert len(result["key_modules"]) == _MODULE_CAP
    omitted = result["_meta"]["omitted"]
    stored = "\n".join(_store_get(repo_root, r) or "" for r in omitted["refs"])
    # 27 module pages total, ordered by title — the tail is in the store.
    assert f"module pages beneath the key modules, cap={_MODULE_CAP}" in stored
    assert stored.count("Extra Module") + stored.count("Module") >= 7


# ---------------------------------------------------------------------------
# Cross-surface round-trip — CLI expand resolves MCP-origin rows
# ---------------------------------------------------------------------------


def test_cli_expand_resolves_mcp_row(repo_root: Path, monkeypatch):
    from click.testing import CliRunner

    from repowise.cli.commands.expand_cmd import expand_command

    collector = OmissionCollector("get_context", repo_root=repo_root)
    collector.add("dropped target pkg/a.py", {"target": "pkg/a.py", "docs": {"title": "A"}})
    response: dict = {"_meta": {}}
    collector.attach(response)
    ref = response["_meta"]["omitted"]["refs"][0]

    monkeypatch.chdir(repo_root)
    result = CliRunner().invoke(expand_command, [ref])
    assert result.exit_code == 0, result.output
    assert "dropped target pkg/a.py" in result.output
    assert '"title": "A"' in result.output


def _shed_in_rows_measured(response, key, collector, limits, requested) -> None:
    """The per-row loop :func:`_shed_in_rows` must match: one full measure per row."""
    from repowise.server.mcp_server._budget.budgeter import (
        _record_reduction,
        _rows_to_keep,
        _shed_tail,
        shed_stem,
    )

    path, _, leaf = key.partition("[].")
    rows = response
    for part in path.split("."):
        rows = rows.get(part) if isinstance(rows, dict) else None
    name = shed_stem(leaf)
    heaviest = sorted(
        (i for i, row in enumerate(rows) if isinstance(row, dict) and row.get(name)),
        key=lambda i: len(json.dumps(rows[i][name], default=str)),
        reverse=True,
    )
    for i in heaviest:
        if not limits.exceeded(response):
            return
        row, label = rows[i], f"{path}[{i}].{name}"
        if name not in row:
            continue
        if leaf.endswith("[]") or isinstance(row[name], list):
            keep = _rows_to_keep(row[name], requested) if leaf.endswith("[]") else 0
            _shed_tail(response, row, name, label, collector, limits, keep)
            if not row[name]:
                row.pop(name)
            continue
        value = row.pop(name)
        collector.add(label, value)
        if limits.record_counts:
            _record_reduction(response, row, label, name, value, emitted=0)
        response["truncated"] = True


def _rows_payload(seed: int, aliased: str) -> dict:
    import random

    rng = random.Random(seed)
    rows = []
    for i in range(rng.randint(1, 60)):
        row: dict = {"kind": f"k{i}", "status": "ok"}
        shape = rng.choice(["list", "list", "dict", "text", "none"])
        if shape == "list":
            row["details"] = [
                {"path": f"src/{i}/{j}.py", "note": "n" * rng.randint(0, 300)}
                for j in range(rng.randint(0, 40))
            ]
        elif shape == "dict":
            row["details"] = {"files": ["f" * rng.randint(1, 80)] * rng.randint(1, 9), "n": i}
        elif shape == "text":
            row["details"] = "t" * rng.randint(1, 900)
        rows.append(row)
    response = {"title": "x", "evidence": {"items": rows}, "_meta": {"v": 1}}
    if rng.random() < 0.3:
        response["truncated"] = rng.choice([True, False])
    if aliased == "row" and rows:
        rows.append(rows[0])
    elif aliased == "elsewhere" and rows:
        response["mirror"] = rows[-1]
    elif aliased == "details" and len(rows) > 1 and isinstance(rows[0].get("details"), list):
        rows[1]["details"] = rows[0]["details"]
    return response


@pytest.mark.parametrize("aliased", ["none", "row", "elsewhere", "details"])
@pytest.mark.parametrize("key", ["evidence.items[].details[]", "evidence.items[].details"])
def test_shed_in_rows_sheds_what_measuring_every_row_sheds(aliased: str, key: str) -> None:
    """Measuring once and sizing each row decides exactly as measuring per row."""
    from repowise.server.mcp_server._budget.budgeter import (
        _shed_in_rows,
        _ShedLimits,
        response_chars,
    )

    for seed in range(15):
        original = _rows_payload(seed, aliased)
        size = response_chars(original)
        for fraction in (0.3, 0.8, 0.97):
            for requested in (False, True):
                for record_counts in (False, True):
                    limits = _ShedLimits(0, int(size * fraction), record_counts)
                    fast, slow = copy.deepcopy(original), copy.deepcopy(original)
                    fast_drops = OmissionCollector("t", store_path=Path("unused.db"))
                    slow_drops = OmissionCollector("t", store_path=Path("unused.db"))
                    # A row listed twice sheds at its first index and is skipped after.
                    _shed_in_rows(fast, key, fast_drops, limits, requested)
                    _shed_in_rows_measured(slow, key, slow_drops, limits, requested)
                    assert json.dumps(fast) == json.dumps(slow), (seed, fraction)
                    assert fast_drops._chunks == slow_drops._chunks, (seed, fraction)


def test_shed_in_rows_measures_the_response_once(monkeypatch) -> None:
    from repowise.server.mcp_server._budget import budgeter

    rows = [{"kind": f"k{i}", "details": [{"note": "n" * 50}] * 20} for i in range(300)]
    response = {"evidence": {"items": rows}}
    whole = 0
    measure = budgeter.response_chars

    def counting(value):
        nonlocal whole
        whole += value is response
        return measure(value)

    monkeypatch.setattr(budgeter, "response_chars", counting)
    limits = budgeter._ShedLimits(0, measure(response) // 2, True)
    budgeter._shed_in_rows(
        response, "evidence.items[].details[]", OmissionCollector("t", store_path=Path("unused.db")), limits, False
    )

    assert all(len(row["details"]) == 1 for row in rows[:5])
    assert whole == 1


def test_a_dropped_user_list_takes_its_guess_count_with_it():
    users = [f"src/pkg_{i:03d}/some_long_module_name.py" for i in range(40)]
    docs = {"title": "Store", "summary": "s", "used_by": users, "used_by_guessed": 3}
    target = {"target": "Store", "type": "symbol", "docs": docs}

    kept = truncate_to_budget({"targets": {"Store": target}}, char_budget=9000)
    assert kept["targets"]["Store"]["docs"]["used_by_guessed"] == 3

    out = truncate_to_budget({"targets": {"Store": target}}, char_budget=600)
    assert "docs.used_by" in out["dropped_blocks"]["Store"]
    assert "used_by_guessed" not in out["targets"]["Store"]["docs"]

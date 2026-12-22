"""Deterministic (LLM-free) extraction from ADRs (Phase 1B)."""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath

from repowise.core.analysis.decision_extractor import (
    SOURCE_NAMES,
    DecisionExtractor,
    enabled_source_names,
)
from repowise.core.analysis.decision_provenance import RETIRED_SOURCES

_NYGARD_ADR = """\
# 1. Use PostgreSQL for primary storage

Date: 2026-01-04

## Status

Accepted

## Context

We need a relational store with strong transactional guarantees and JSON support.

## Decision

We will use PostgreSQL as the primary datastore for all services.

## Consequences

- Operational familiarity across the team.
- Requires a managed Postgres instance per environment.
"""

_MADR_ADR = """\
---
status: superseded
title: Adopt gRPC for service-to-service calls
---

## Context and Problem Statement

REST over JSON was adding latency on the hot path between internal services.

## Decision Outcome

Adopt gRPC for all internal service-to-service communication.
"""

_CHANGELOG = """\
# Changelog

## [2.0.0] - 2026-05-01

### Changed
- Migrate the auth layer from sessions to JWT tokens.

### Removed
- Drop support for the legacy XML config format.

### Added
- New dashboard widget.
"""


async def test_discover_adrs_parses_nygard_template(tmp_path):
    adr_dir = tmp_path / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    (adr_dir / "0001-use-postgres.md").write_text(_NYGARD_ADR, encoding="utf-8")

    ex = DecisionExtractor(repo_path=tmp_path)  # no provider → deterministic only
    decisions = await ex.discover_adrs()

    assert len(decisions) == 1
    d = decisions[0]
    assert d.source == "adr"
    assert d.status == "active"  # "Accepted" → active
    assert "Use PostgreSQL" in d.title
    assert "PostgreSQL as the primary datastore" in d.decision
    assert "managed Postgres instance per environment." in d.consequences[-1]
    # Deterministic parse lifts fields verbatim → grounded source span.
    assert "PostgreSQL as the primary datastore" in d.source_text


async def test_discover_adrs_maps_superseded_status_from_frontmatter(tmp_path):
    adr_dir = tmp_path / "decisions"
    adr_dir.mkdir(parents=True)
    (adr_dir / "0007-grpc.md").write_text(_MADR_ADR, encoding="utf-8")

    ex = DecisionExtractor(repo_path=tmp_path)
    decisions = await ex.discover_adrs()

    assert len(decisions) == 1
    d = decisions[0]
    assert d.status == "superseded"
    assert d.title == "Adopt gRPC for service-to-service calls"
    assert "Adopt gRPC" in d.decision


async def test_discover_adrs_in_nested_directories(tmp_path):
    breeze_adr = tmp_path / "dev" / "breeze" / "doc" / "adr"
    breeze_adr.mkdir(parents=True)
    (breeze_adr / "0001-record-architecture-decisions.md").write_text(_NYGARD_ADR, encoding="utf-8")

    sdk_adr = tmp_path / "go-sdk" / "adr"
    sdk_adr.mkdir(parents=True)
    (sdk_adr / "0002-use-grpc.md").write_text(_MADR_ADR, encoding="utf-8")

    ex = DecisionExtractor(repo_path=tmp_path)
    decisions = await ex.discover_adrs()

    assert len(decisions) == 2
    titles = {d.title for d in decisions}
    assert "1. Use PostgreSQL for primary storage" in titles
    assert "Adopt gRPC for service-to-service calls" in titles
    assert all("\\" not in d.evidence_file for d in decisions)
    assert {d.evidence_file for d in decisions} == {
        "dev/breeze/doc/adr/0001-record-architecture-decisions.md",
        "go-sdk/adr/0002-use-grpc.md",
    }


def test_rel_path_normalizes_separators_to_posix(tmp_path):
    win_extractor = DecisionExtractor(repo_path=tmp_path)
    win_extractor._repo_path = PureWindowsPath(r"C:\repo")
    assert (
        win_extractor._rel_path(PureWindowsPath(r"C:\repo\docs\adr\0060.md"))
        == "docs/adr/0060.md"
    )
    assert (
        win_extractor._rel_path(PureWindowsPath(r"D:\outside\adr\0060.md"))
        == "D:/outside/adr/0060.md"
    )

    posix_extractor = DecisionExtractor(repo_path=tmp_path)
    posix_extractor._repo_path = PurePosixPath("/repo")
    assert (
        posix_extractor._rel_path(PurePosixPath("/repo/docs/adr/0060.md"))
        == "docs/adr/0060.md"
    )
    assert (
        posix_extractor._rel_path(PurePosixPath("/outside/adr/0060.md"))
        == "/outside/adr/0060.md"
    )


async def test_nested_architecture_notes_folder_is_not_treated_as_adr(tmp_path):
    arch_dir = tmp_path / "packages" / "core" / "architecture"
    arch_dir.mkdir(parents=True)
    (arch_dir / "overview.md").write_text("# Overview\n\nSome notes.\n", encoding="utf-8")

    ex = DecisionExtractor(repo_path=tmp_path)
    decisions = await ex.discover_adrs()

    assert decisions == []


def test_conventional_adrs_win_the_cap_over_earlier_loose_matches(tmp_path, monkeypatch):
    """Loose name matches walked first must not fill the cap before an ADR dir."""
    from repowise.core.analysis.decisions import adr

    monkeypatch.setattr(adr, "_MAX_ADR_FILES", 3)
    for i in range(3):
        (tmp_path / f"adr-note-{i}.md").write_text("# note\n", encoding="utf-8")
    adr_dir = tmp_path / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    for i in range(3):
        (adr_dir / f"000{i}-choice.md").write_text("# choice\n", encoding="utf-8")

    found = adr.find_adr_files(tmp_path)

    assert sorted(p.relative_to(tmp_path).as_posix() for p in found) == [
        "docs/adr/0000-choice.md",
        "docs/adr/0001-choice.md",
        "docs/adr/0002-choice.md",
    ]


class TestAdrDiscoveryHonorsIgnoreFiles:
    """A path git cannot see must not become a decision record.

    The loose ``*adr*.md`` scan read the whole tree with no ignore handling, so
    a scratch dir excluded locally shipped ``active`` records whose evidence
    file no clone of the repo contains. ``fs_walk`` alone does not fix this: it
    prunes junk dirs and nested repos but reads no ignore files.
    """

    async def test_gitignored_dir_contributes_no_adr(self, tmp_path):
        (tmp_path / ".gitignore").write_text("scratch/\n", encoding="utf-8")
        scratch = tmp_path / "scratch" / "notes"
        scratch.mkdir(parents=True)
        (scratch / "adr-postgres.md").write_text(_NYGARD_ADR, encoding="utf-8")

        decisions = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

        assert decisions == []

    async def test_info_exclude_dir_contributes_no_adr(self, tmp_path):
        """``.git/info/exclude`` is the local-only half, and the half that leaked.

        It is what hides ``local-stash/`` in this project's own checkout, where
        the miner stored four records citing a bench file nobody else has.
        """
        info = tmp_path / ".git" / "info"
        info.mkdir(parents=True)
        (info / "exclude").write_text("local-stash/\n", encoding="utf-8")
        stash = tmp_path / "local-stash" / "bench"
        stash.mkdir(parents=True)
        (stash / "adr-postgres.md").write_text(_NYGARD_ADR, encoding="utf-8")

        decisions = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

        assert decisions == []

    async def test_ignored_file_inside_a_conventional_dir_is_skipped(self, tmp_path):
        """The conventional dirs were globbed, not walked, so they leaked too."""
        (tmp_path / ".gitignore").write_text("docs/adr/local-*.md\n", encoding="utf-8")
        adr_dir = tmp_path / "docs" / "adr"
        adr_dir.mkdir(parents=True)
        (adr_dir / "local-postgres.md").write_text(_NYGARD_ADR, encoding="utf-8")

        decisions = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

        assert decisions == []

    async def test_tracked_adr_is_still_discovered(self, tmp_path):
        """Ablation partner: the ignore layer must not swallow everything."""
        (tmp_path / ".gitignore").write_text("scratch/\n", encoding="utf-8")
        adr_dir = tmp_path / "docs" / "adr"
        adr_dir.mkdir(parents=True)
        (adr_dir / "0001-use-postgres.md").write_text(_NYGARD_ADR, encoding="utf-8")

        decisions = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

        assert len(decisions) == 1
        assert "Use PostgreSQL" in decisions[0].title

    async def test_nested_adr_in_ignored_folder_is_skipped(self, tmp_path):
        """Ignored nested ADR directory tree must not contribute records."""
        (tmp_path / ".gitignore").write_text("dev/breeze/\n", encoding="utf-8")
        breeze_adr = tmp_path / "dev" / "breeze" / "doc" / "adr"
        breeze_adr.mkdir(parents=True)
        (breeze_adr / "0001-record-architecture-decisions.md").write_text(_NYGARD_ADR, encoding="utf-8")

        decisions = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

        assert decisions == []


async def test_extract_all_runs_deterministic_sources_and_gates(tmp_path):
    adr_dir = tmp_path / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    (adr_dir / "0001-use-postgres.md").write_text(_NYGARD_ADR, encoding="utf-8")
    # A changelog the retired miner would once have mined; nothing reads it now.
    (tmp_path / "CHANGELOG.md").write_text(_CHANGELOG, encoding="utf-8")

    ex = DecisionExtractor(repo_path=tmp_path)
    report = await ex.extract_all()

    assert report.by_source["adr"] == 1
    # All survive the gate (deterministic fields are verbatim).
    sources = {d.source for d in report.decisions}
    assert "adr" in sources
    adr = next(d for d in report.decisions if d.source == "adr")
    assert adr.verification == "exact"
    # Retired sources must neither run nor be reported, however tempting the
    # files sitting in the repo are. One list, so a fourth removal is covered
    # here the day it lands.
    for retired in RETIRED_SOURCES:
        assert retired not in report.by_source
        assert not any(d.source == retired for d in report.decisions)


async def test_extract_all_honors_enabled_sources(tmp_path):
    adr_dir = tmp_path / "docs" / "adr"
    adr_dir.mkdir(parents=True)
    (adr_dir / "0001-use-postgres.md").write_text(_NYGARD_ADR, encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(_CHANGELOG, encoding="utf-8")

    ex = DecisionExtractor(repo_path=tmp_path)
    seen: list[str] = []
    report = await ex.extract_all(
        on_step=seen.append,
        enabled_sources=("adr", "inline_marker"),
    )

    assert set(seen) == {"adr", "inline_marker"}
    assert set(report.by_source) == {"adr", "inline_marker"}
    assert report.by_source["adr"] == 1


def test_enabled_source_names_defaults_and_overrides():
    # No config → every source that shipped on. Conventions ships off until
    # it has been validated on external repositories.
    default_on = tuple(name for name in SOURCE_NAMES if name != "conventions")
    assert enabled_source_names(None) == default_on
    assert enabled_source_names({}) == default_on

    cfg = {"decisions": {"sources": {"comment": False, "pr": False}}}
    enabled = enabled_source_names(cfg)
    assert "comment" not in enabled
    assert "pr" not in enabled
    assert "adr" in enabled and "inline_marker" in enabled

    # Stale keys naming a retired source are ignored rather than breaking a
    # config written before the removal.
    for retired in RETIRED_SOURCES:
        assert enabled_source_names({"decisions": {"sources": {retired: False}}}) == default_on
    # Malformed sections never break extraction.
    assert enabled_source_names({"decisions": "nope"}) == default_on
    assert enabled_source_names({"decisions": {"sources": "nope"}}) == default_on


# ---------------------------------------------------------------------------
# Real-world ADR shapes: prose decisions, translated and numbered headings,
# inline fields, and the folders adr-tools and version subfolders use.
# ---------------------------------------------------------------------------

_PROSE_ADR = """\
# Abort signals go on run calls, not on factories

`run()` and `interactive()` accept a `signal` option. When it fires, the agent
subprocess is killed and the promise rejects with `signal.reason`.

## Considered Options

1. **Signal on the factory**: rejected, it ties cancellation to a resource.

## Consequences

- Hooks receive the signal too.
"""

_INDEX_PAGE = """\
# Architecture decisions

- [0001 Use PostgreSQL](0001-use-postgres.md)
- [0002 Abort signals](0002-abort-signals.md)
- [0003 Retry budget](0003-retry-budget.md)
"""


def _write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


async def test_prose_under_the_title_is_the_decision(tmp_path):
    _write(tmp_path / "docs" / "adr" / "0004-abort-signal.md", _PROSE_ADR)

    (d,) = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

    assert d.title == "Abort signals go on run calls, not on factories"
    assert "accept a `signal` option" in d.decision
    assert "Signal on the factory" not in d.decision
    assert d.consequences == ["Hooks receive the signal too."]
    assert d.status == "proposed"


async def test_index_pages_and_link_lists_are_not_adrs(tmp_path):
    adr_dir = tmp_path / "docs" / "adr"
    _write(adr_dir / "README.md", _NYGARD_ADR)  # a README is never an ADR
    _write(adr_dir / "index.md", _INDEX_PAGE)
    _write(adr_dir / "adr-template.md", _NYGARD_ADR)
    _write(adr_dir / "0000-adr-overview.md", _INDEX_PAGE)
    _write(adr_dir / "0009-catalogue.md", _INDEX_PAGE)  # numbered, but only links
    _write(adr_dir / "design-notes.md", _PROSE_ADR)  # no number, no status

    assert await DecisionExtractor(repo_path=tmp_path).discover_adrs() == []


async def test_a_declared_status_qualifies_an_unnumbered_prose_adr(tmp_path):
    text = _PROSE_ADR.replace("\n\n`run()`", "\n\nStatus: Accepted\n\n`run()`", 1)
    _write(tmp_path / "docs" / "decisions" / "abort-signals.md", text)

    (d,) = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

    assert d.status == "active"
    assert d.decision.startswith("`run()` and `interactive()`")


async def test_numbered_decorated_and_translated_headings(tmp_path):
    adr_dir = tmp_path / "adr"
    _write(
        adr_dir / "0001-numbered.md",
        "# Numbered\n\n## 1. Status\n\n**Accepted**, 2026-09-02\n\n"
        "## 2) Context\n\nWhy.\n\n## 📌 Decision 1:\n\nUse a queue.\n",
    )
    _write(
        adr_dir / "0002-translated.md",
        "# ADR 0002：迁移到队列\n\n## 状态\n\n已采用。\n\n## 背景（Context）\n\n原因。\n\n"
        "## 决策\n\n使用队列。\n\n## 后果\n\n- 更多运维。\n",
    )

    by_file = {
        d.evidence_file: d for d in await DecisionExtractor(repo_path=tmp_path).discover_adrs()
    }

    numbered = by_file["adr/0001-numbered.md"]
    assert (numbered.status, numbered.context, numbered.decision) == (
        "active",
        "Why.",
        "Use a queue.",
    )
    translated = by_file["adr/0002-translated.md"]
    assert translated.title == "迁移到队列"
    assert (translated.status, translated.context, translated.decision) == (
        "active",
        "原因。",
        "使用队列。",
    )
    assert translated.consequences == ["更多运维。"]


async def test_inline_fields_under_the_title(tmp_path):
    _write(
        tmp_path / "docs" / "decisions" / "ADR-002-identity.md",
        "# ADR-002: Identity strength\n\n- **Status:** Accepted\n"
        "- **Context:** Names alone do not identify a transaction.\n"
        "- **Decision:** Correlation needs an explicit key.\n  Timestamps never do.\n",
    )

    (d,) = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

    assert d.title == "Identity strength"
    assert d.status == "active"
    assert d.context == "Names alone do not identify a transaction."
    assert d.decision == "Correlation needs an explicit key.\nTimestamps never do."


async def test_decision_section_keeps_its_subsections(tmp_path):
    _write(
        tmp_path / "adr" / "0003-split.md",
        "# Split\n\n## Context\n\nWhy.\n\n## Decision\n\n### Storage\n\nUse Postgres.\n\n"
        "### Cache\n\nUse Redis.\n\n## Consequences\n\n- Two stores.\n",
    )

    (d,) = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

    assert "Use Postgres." in d.decision and "Use Redis." in d.decision
    assert "Two stores" not in d.decision


def test_headings_in_code_fences_are_not_sections():
    from repowise.core.analysis.decisions.adr import split_headings

    sections = split_headings("## Decision\n\n```sh\n# install\nbrew install x\n```\n")

    assert set(sections) == {"decision"}
    assert "# install" in sections["decision"]


async def test_adr_dir_file_and_decision_records_folder_are_read(tmp_path):
    _write(tmp_path / ".adr-dir", "docs/project-decisions\n")
    _write(tmp_path / "docs" / "project-decisions" / "0001-record.md", _NYGARD_ADR)
    _write(tmp_path / "decision-records" / "0002-grpc.md", _MADR_ADR)
    _write(tmp_path / ".claude" / "skills" / "decision-records" / "SKILL.md", _NYGARD_ADR)

    found = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

    assert sorted(d.evidence_file for d in found) == [
        "decision-records/0002-grpc.md",
        "docs/project-decisions/0001-record.md",
    ]


async def test_one_subfolder_level_under_an_adr_folder_counts_numbered_files(tmp_path):
    _write(tmp_path / "adr" / "v4" / "001-single-package.md", _NYGARD_ADR)
    _write(tmp_path / "adr" / "v4" / "notes.md", _NYGARD_ADR)  # not numbered
    _write(tmp_path / "adr" / "v4" / "deep" / "002-too-deep.md", _NYGARD_ADR)
    _write(tmp_path / "architecture" / "diagrams" / "001-flow.md", _NYGARD_ADR)

    found = await DecisionExtractor(repo_path=tmp_path).discover_adrs()

    assert [d.evidence_file for d in found] == ["adr/v4/001-single-package.md"]


def test_cap_keeps_the_newest_adrs_of_a_folder(tmp_path, monkeypatch):
    from repowise.core.analysis.decisions import adr

    monkeypatch.setattr(adr, "_MAX_ADR_FILES", 3)
    for name in ("D2.md", "D9.md", "D10.md", "D11.md", "D1.md"):
        _write(tmp_path / "decisions" / name, "# x\n")

    found = adr.find_adr_files(tmp_path)

    assert [p.name for p in found] == ["D11.md", "D10.md", "D9.md"]


def test_title_and_named_sections_do_not_swallow_their_neighbours():
    from repowise.core.analysis.decisions.adr import split_headings

    titled = split_headings("# Decisions\n\nintro\n\n## Context\nc\n")
    madr = split_headings("# T\n## Decision Outcome\nChosen X.\n### Consequences\n* Good, a\n")

    assert titled["decision"] == "intro"
    assert madr["decision outcome"] == "Chosen X."
    assert madr["consequences"] == "* Good, a"


def test_only_leading_metadata_lines_are_dropped_from_prose():
    from repowise.core.analysis.decisions.adr import lead_block

    _, prose = lead_block(
        "# T\nDate: 2024-01-01\nWe decided to use Postgres because it is mature.\n\n"
        "Motivation: it is fast.\nSee https://example.com/adr for the discussion.\n"
    )

    assert prose.splitlines() == [
        "We decided to use Postgres because it is mature.",
        "",
        "Motivation: it is fast.",
        "See https://example.com/adr for the discussion.",
    ]


def test_a_backtick_fence_inside_a_tilde_fence_does_not_close_it():
    from repowise.core.analysis.decisions.adr import split_headings

    sections = split_headings("# T\n\n## Context\n\n~~~\n```\n## Decision\nx\n~~~\n")

    assert "decision" not in sections


def test_a_longer_fence_holds_a_shorter_one():
    from repowise.core.analysis.decisions.adr import split_headings

    sections = split_headings("## Context\n\n````md\n```\n## Status\nAccepted\n```\n````\n")

    assert set(sections) == {"context"}


def test_status_reads_the_first_word_past_decoration():
    from repowise.core.analysis.decisions.extractor import _adr_status

    assert _adr_status("**Accepted**, 2026-09-02") == "active"
    assert _adr_status("已接受，2026-07-21。") == "active"
    assert _adr_status("Accepted/Rejected") == "proposed"


def test_page_names_and_annotated_link_lists():
    from repowise.core.analysis.decisions.adr import is_adr_page, is_decision_prose

    assert not is_adr_page("0001-index.md")  # an ADR about indexes
    assert is_adr_page("adr-template-example.md")
    assert not is_decision_prose(
        "- [ADR 1](1.md) explains why we adopted Redis.\n"
        "- [ADR 2](2.md) explains why we kept Postgres.\n"
    )


def test_prose_straight_after_a_status_line_stays_the_decision():
    from repowise.core.analysis.decisions.adr import heading_key, lead_block

    fields, prose = lead_block("# T\n\nStatus: Accepted\nWe use a queue for every job we run.\n")

    assert fields == {"status": "Accepted"}
    assert prose == "We use a queue for every job we run."
    assert heading_key("Status (Accepted)") == "status"

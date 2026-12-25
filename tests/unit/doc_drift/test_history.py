"""Documents that record the past: what counts, what stays checked, what an update clears."""

from __future__ import annotations

import pytest

from repowise.core.analysis.doc_drift import DocDriftAnalyzer
from repowise.core.analysis.doc_drift.analyzer import _SymbolCandidates
from repowise.core.analysis.doc_drift.extractor import extract
from repowise.core.analysis.doc_drift.history import is_historical_record
from repowise.core.analysis.doc_drift.symbols import SymbolRecheck


@pytest.mark.parametrize(
    "path",
    [
        "docs/daily-updates/2026-04-02.mdx",
        "docs/reports/stage3-rework-2026-09-29.md",
        "openspec/CODE_REVIEW_2026-09-29.md",
        "docs/notes/20260402-outage.md",
        "openspec/changes/archive/2026-07-31-refactor-formatter/design.md",
        "docs/plan/review/2025-12-18/issues.md",
        "docs/archive/design.md",
        "archive/notes.md",
        "docs/content/archived_docs/burp-plugin.md",
        ".agents/plans/calm-violet-tide-expiration.md",
        "docs/design-plans/admin-app.md",
        "docs/content/blog/pre-release-notes-4.37/index.md",
        "changelog.d/4500-volume-subtitles.md",
        ".changeset/brave-dogs-run.md",
        "website/version-overrides/2.10.1/index.md",
        "docs/versioned_docs/version-3.0/setup.md",
        "docs/docs/en/history-versions.md",
        "docs/version_log.md",
        "docs/versioned_docs/version-0.6.x/guide.md",
        "website/MIGRATION_PLAN.md",
        "docs/implementation-plan.md",
        "blog/hello.md",
        "website/blog/hello.md",
    ],
)
def test_records_of_the_past(path: str):
    assert is_historical_record(path)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/guide.md",
        "docs/planning.md",
        "docs/query-plan.md",
        "docs/billing/plan.md",
        "docs/1.x/setup.md",
        "docs/explanations/setup.md",
        # The current API as often as an old one.
        "docs/v2/setup.md",
        # Apps and packages that share a record folder's name, and its index.
        "apps/blog/README.md",
        "examples/blog/setup.md",
        "packages/changelog/usage.md",
        "src/billing/plans/tiers.md",
        "docs/pricing-plans/api.md",
        "docs/plans/README.md",
        # A package that handles archives, and one about history.
        "packages/archive/README.md",
        "src/history/README.md",
        "docs/architecture/adr/0001-use-postgres.md",
        "openspec/specs/control-console/spec.md",
        "openspec/changes/add-login/proposal.md",
        # Numbers that are not dates.
        "docs/cve-2024-12345.md",
        "docs/rfc202312.md",
        "docs/iso-2026-99.md",
        "docs/2026/setup.md",
    ],
)
def test_living_documents(path: str):
    assert not is_historical_record(path)


def _analyze(files: dict[str, str]):
    return DocDriftAnalyzer(source_map={k: v.encode() for k, v in files.items()}).analyze()


def test_a_record_reports_no_drift_and_keeps_what_it_names_correctly():
    text = "Moved `src/gone.py` into `src/app.py`, see [notes](missing.md) and [top](#nowhere).\n"
    report = _analyze({"docs/log/2026-04-02.md": text, "docs/guide.md": text, "src/app.py": ""})

    assert {f.file_path for f in report.findings} == {"docs/guide.md"}
    assert len(report.findings) == 3
    assert report.verdict_summary["uncheckable"] == 3
    named = {(r.doc_path, r.target_path) for r in report.resolved_references}
    assert ("docs/log/2026-04-02.md", "src/app.py") in named
    # Still a document this run speaks for, so stored findings of it are replaced.
    assert "docs/log/2026-04-02.md" in report.documents


def test_a_date_in_the_text_does_not_silence_a_living_guide():
    guide = "---\ndate: 2026-02-10\n---\nLast updated 2026-02-10. See `src/gone.py`.\n"
    report = _analyze({"docs/guide.md": guide, "src/app.py": ""})
    assert [f.target for f in report.findings] == ["src/gone.py"]


def test_symbols_in_a_record_are_not_looked_up_and_their_stored_rows_go():
    doc = "docs/log/2026-04-02.md"
    candidates = _SymbolCandidates(SymbolRecheck(frozenset(), frozenset()))
    candidates.collect(doc, extract("Added `parse_config()`.\n", doc))
    assert candidates.refs == []
    assert candidates.scope().documents == {doc}

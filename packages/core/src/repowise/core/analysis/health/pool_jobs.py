"""The health work a worker process can run: one file's walk, one file's Extract Method.

Each job is a pure function of its picklable input, whatever pool runs it. Its
imports sit inside it: every spawned worker pays for them again.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .complexity import FileComplexity
    from .duplication import ClonePair
    from .models import HealthFindingData
    from .refactoring import RefactoringSuggestion


@dataclass(frozen=True)
class WalkJob:
    """Everything one file's walk reads, so a worker process can run it."""

    abs_path: str
    language: str
    source: bytes
    assert_names: frozenset[str]
    sql_dialect: str | None
    sql_statements: bool


def run_walk_job(job: WalkJob) -> FileComplexity:
    """Walk one file: a pure function of the job, so it runs in any process."""
    if job.language == "sql":
        # SQL has no tree-sitter grammar here; the sqlglot-backed walker
        # produces routine CCN + the sql_* smell hits instead.
        from .sql_complexity import walk_sql_file

        return walk_sql_file(job.source, job.sql_dialect, statements=job.sql_statements)
    from .complexity import walk_file

    return walk_file(job.abs_path, job.language, job.source, job.assert_names)


@dataclass(frozen=True)
class ExtractMethodJob:
    """One file's Extract Method inputs: the detector reads only these."""

    abs_path: str
    language: str
    file_path: str
    source: bytes
    findings: list[HealthFindingData]
    #: The file's clone pairs: a COBOL span copied across programs gets no plan.
    clones: tuple[ClonePair, ...] = ()


def extract_method_units(dataflow: Any) -> list[Any]:
    """What Extract Method reads for a file: the flagged functions' dataflow
    analyses, or a COBOL file's flagged procedures, whose paragraphs share
    WORKING-STORAGE and so need none (``refactoring.extract_paragraph``)."""
    if dataflow.language == "cobol":
        from .refactoring.extract_paragraph import flagged_procedures

        return flagged_procedures(dataflow.abs_path, dataflow.source())
    return dataflow.flagged_analyses()


def run_extract_method_job(
    job: ExtractMethodJob,
) -> tuple[list[RefactoringSuggestion], list[dict[str, Any]]]:
    """Extract Method for one file, runnable in any process.

    Returns the detector's suggestions and every finding's details afterwards:
    the detector records on a finding why it offered no plan, and a worker's
    copy of the findings is not the caller's.
    """
    from .dataflow.facts import FileDataflow
    from .refactoring.extract_method import ExtractMethodDetector
    from .refactoring.models import RefactoringContext

    analyses = extract_method_units(FileDataflow(job.abs_path, job.language, job.source))
    ctx = RefactoringContext(
        file_path=job.file_path,
        language=job.language,
        nloc=0,
        findings=job.findings,
        function_analyses=analyses,
        clones=list(job.clones),
    )
    try:
        suggestions = ExtractMethodDetector().detect(ctx)
    except Exception:
        # The registry's fault isolation: a failed detector offers nothing.
        suggestions = []
    return suggestions, [f.details for f in job.findings]

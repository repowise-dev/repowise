"""Public API a repository ships as a package.

A public symbol of a library that is packaged for others is used by code
outside the repository, so no importer inside it says nothing about whether it
is dead. Such a finding is not removed: it is kept below the default review
floor with a line naming the package, so a reader asking for every candidate
still sees it, labelled as published surface rather than as a cleanup item.

Only a build that declares the package counts, never a guess from layout. The
evidence is read by :mod:`repowise.core.analysis.published_packages`, which the
per-symbol ``public_api`` flag reads too, so the two cannot disagree about what
ships. A file belongs to its innermost project, and only that project's own
build decides: a sample or test project nested in a packaged library's folder
is not part of the package. Nor is a file ``code_origin`` calls a
documentation sample or example: it may ship in the artifact, but nobody
calls it as API.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path, PurePosixPath

from ...code_origin import code_origin
from ..published_packages import PUBLISHED_ROOTS, BuildFacts, package_of
from .models import DeadCodeFindingData, DeadCodeKind

#: Where a published symbol lands: under ``RISK_CAP_CONFIDENCE``, so the
#: default report and the stored index leave it out.
PUBLISHED_API_CONFIDENCE = 0.3

_JVM_LANGUAGES = frozenset({"java", "kotlin"})
#: An annotation that keeps a type out of its library's API.
_JVM_INTERNAL_MARK = re.compile(
    r"@(?:[\w.]+\.)?(?:Internal|Internal\w*Api|InternalAPI)\b"
    r"|@(?:[\w.]+\.)?API\s*\([^)]*\bstatus\s*=\s*(?:[\w.]+\.)?INTERNAL\b"
    r"|@(?:[\w.]+\.)?Restricted\s*\([^)]*\b(?:NoExternalUse|DoNotUse)\b"
)
_STRING_LITERAL = re.compile(r'"(?:[^"\\\n]|\\.)*"')
_PARENTHESISED = re.compile(r"\((?:[^()]|\([^()]*\))*\)")
#: The annotations and modifiers written straight before a declaration: an
#: annotation with arguments one parenthesis deep, or a modifier keyword.
_JVM_DECLARATION_PREFIX = re.compile(
    r"(?:@[\w.]+(?:\s*\((?:[^()]|\([^()]*\))*\))?\s*"
    r"|(?:public|protected|private|internal|abstract|final|open|sealed|non-sealed|static|strictfp"
    r"|data|value|inner|annotation|enum|fun|expect|actual)\s+)*\Z"
)


def demote_published_api(
    findings: list[DeadCodeFindingData],
    languages: Mapping[str, str],
    facts: BuildFacts,
) -> list[DeadCodeFindingData]:
    """Cap unused exports, unreachable files and zombie packages of a published package.

    *languages* maps each file or zombie package that may hold published API
    to its language; the caller leaves out an unreachable file that declares
    no public type. A zombie package is looked up by its own directory, which
    holds its manifest.
    Mutates in place and returns the same list.
    """
    roots: dict[Callable[..., Mapping[str, str | None]], Mapping[str, str | None]] = {}
    for finding in _published_candidates(findings):
        reader = PUBLISHED_ROOTS.get(languages.get(finding.file_path) or "")
        if reader is None:
            continue
        if reader not in roots:
            roots[reader] = reader(facts)
        package = package_of(finding.file_path, roots[reader])
        if package is None or code_origin(finding.file_path, repo_root=facts.repo_root) == "docs_example":
            continue
        if languages.get(finding.file_path) in _JVM_LANGUAGES and _marked_internal(finding, facts):
            continue
        finding.confidence = min(finding.confidence, PUBLISHED_API_CONFIDENCE)
        finding.safe_to_delete = False
        finding.evidence.append(
            f"Public API of the published package '{package}': "
            "code outside this repository can use it"
        )
    return findings


def _published_candidates(findings: Iterable[DeadCodeFindingData]) -> Iterable[DeadCodeFindingData]:
    return (
        f
        for f in findings
        if f.kind
        in (DeadCodeKind.UNUSED_EXPORT, DeadCodeKind.UNREACHABLE_FILE, DeadCodeKind.ZOMBIE_PACKAGE)
    )


def _marked_internal(finding: DeadCodeFindingData, facts: BuildFacts) -> bool:
    """Whether the type a JVM finding names is annotated as internal API.

    An unused export names its type; an unreachable file is read for the
    public type named like the file. A method or a file with no such type is
    not judged, so it stays held.
    """
    if facts.repo_root is None or finding.kind is DeadCodeKind.ZOMBIE_PACKAGE:
        return False
    name = finding.symbol_name or PurePosixPath(finding.file_path).stem
    try:
        text = (Path(facts.repo_root) / finding.file_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    # Deferred: the ingestion package imports analysis modules at load time.
    from repowise.core.ingestion.resolvers.jvm_gradle import strip_gradle_comments

    code = strip_gradle_comments(text)
    declaration = re.search(
        rf"\b(?:class|interface|enum|record|object)\s+{re.escape(name)}\b|@interface\s+{re.escape(name)}\b",
        code,
    )
    if declaration is None:
        return False
    # Only what is written straight before it: since the previous statement or
    # block, then the unbroken run of annotations and modifiers, so a marked
    # Kotlin ``fun`` above an unmarked class never lends it its mark.
    # Parenthesised text is blanked first, so an annotation argument holding a
    # brace (``@Restricted(value = {NoExternalUse.class})``) cuts nothing.
    masked = _PARENTHESISED.sub(lambda m: " " * len(m.group(0)), code)
    start = max(masked.rfind(c, 0, declaration.start()) for c in ";{}") + 1
    prefix = _JVM_DECLARATION_PREFIX.search(code, start, declaration.start())
    # A string argument (``@SuppressWarnings("@Internal")``) names no annotation.
    header = _STRING_LITERAL.sub('""', prefix.group(0)) if prefix is not None else ""
    return _JVM_INTERNAL_MARK.search(header) is not None

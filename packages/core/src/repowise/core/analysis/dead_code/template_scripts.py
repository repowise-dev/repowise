"""A browser script kept with server templates is loaded by URL, not by an import.

A theme is a folder of templates with its scripts beneath it
(``login/template.ftl`` and ``login/resources/js/authChecker.js``). A page the
server renders loads such a script by URL, sometimes under a name it computes,
and a theme kept elsewhere can extend this one and load it too. An export no
module imports is then not proof of disuse, whether or not a template here
writes its name.

The folder is found from the templates themselves, so no theme or framework is
named. Most front ends also hold a template, the ``index.ejs`` a bundler fills
in, so a script counts only when it runs in a browser as written: it is not
TypeScript or JSX, and a module importing it spells the file out
(``"./auth.js"``). A browser needs the full name, while ``"./auth"`` is
resolved by a build, which then owns every use of the script.

A template at the repository root counts for the whole tree: a theme published
as its own repository keeps its pages there and its scripts in ``assets/js/``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath
from typing import Any

from .models import DeadCodeFindingData
from .risk_factors import BROWSER_SCRIPT_SUFFIXES, RISK_CAP_CONFIDENCE

#: Server templates that have a language spec, so they arrive as source.
_INDEXED_TEMPLATE_SUFFIX = ".cshtml"


def clamp_template_scripts(
    findings: list[DeadCodeFindingData],
    templates: Iterable[str],
    graph: Any,
    source_map: Mapping[str, bytes],
) -> list[DeadCodeFindingData]:
    """Cap deletion-ready exports of browser scripts in or below a template's folder.

    *templates* are the ones ingestion does not read. Mutates in place and
    returns the same list. Never raises a confidence and never drops a finding.
    """
    ready = [
        f
        for f in findings
        if f.safe_to_delete and f.file_path.lower().endswith(BROWSER_SCRIPT_SUFFIXES)
    ]
    if not ready:
        return findings
    indexed = (path for path in source_map if path.endswith(_INDEXED_TEMPLATE_SUFFIX))
    template_in = {str(PurePosixPath(path).parent): path for path in (*indexed, *templates)}
    for finding in ready:
        folders = map(str, PurePosixPath(finding.file_path).parents)
        template = next((template_in[d] for d in folders if d in template_in), None)
        if template is None or _is_bundled(finding.file_path, graph, source_map):
            continue
        finding.reason = f"'{finding.symbol_name}' is not imported, but a page can load its script"
        finding.confidence = min(finding.confidence, RISK_CAP_CONFIDENCE)
        finding.safe_to_delete = False
        finding.evidence.append(
            f"A browser script kept with server templates ({template}): a page can load "
            "it by URL, so no importer is not proof of disuse"
        )
    return findings


def _is_bundled(path: str, graph: Any, source_map: Mapping[str, bytes]) -> bool:
    """Whether every importer of *path* leaves its file name to a build to resolve.

    False with no importer, or with one whose source was not read.
    """
    importers = [
        pred for pred, _, data in graph.in_edges(path, data=True) if data.get("edge_type") == "imports"
    ]
    name = PurePosixPath(path).name.encode()
    # ``?v=3`` and ``#x`` still name the file to a browser.
    spelled = tuple(b"/" + name + end for end in (b'"', b"'", b"`", b"?", b"#"))
    return bool(importers) and all(
        (source := source_map.get(importer)) is not None and not any(s in source for s in spelled)
        for importer in importers
    )

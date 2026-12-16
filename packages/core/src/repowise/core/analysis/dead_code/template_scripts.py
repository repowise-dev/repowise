"""A browser script kept with server templates is loaded by URL, not by an import.

A theme is a folder of templates with its scripts beneath it
(``login/template.ftl`` and ``login/resources/js/authChecker.js``). A page the
server renders loads such a script by URL, sometimes under a name it computes,
and a theme kept elsewhere can extend this one and load it too. No importer is
then not proof of disuse, whether or not a template here writes the name.

The folder is found from the templates themselves, so no theme or framework is
named. Only a script a browser runs as written is in scope. TypeScript and JSX
go through a build that reads their imports, so they keep their findings.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath

from .models import DeadCodeFindingData, DeadCodeKind
from .risk_factors import BROWSER_SCRIPT_SUFFIXES, RISK_CAP_CONFIDENCE


def clamp_template_scripts(
    findings: list[DeadCodeFindingData], templates: Iterable[str]
) -> list[DeadCodeFindingData]:
    """Cap findings on browser scripts in or below a folder that holds a template.

    Mutates in place and returns the same list. Never raises a confidence and
    never drops a finding. A private symbol is used only in its own file, so
    what loads the file says nothing about it.
    """
    template_in = {str(PurePosixPath(path).parent): path for path in templates}
    if not template_in:
        return findings
    for finding in findings:
        if finding.kind is DeadCodeKind.UNUSED_INTERNAL or not finding.file_path.lower().endswith(
            BROWSER_SCRIPT_SUFFIXES
        ):
            continue
        folders = map(str, PurePosixPath(finding.file_path).parents)
        template = next((template_in[d] for d in folders if d in template_in), None)
        if template is None:
            continue
        finding.confidence = min(finding.confidence, RISK_CAP_CONFIDENCE)
        finding.safe_to_delete = False
        finding.evidence.append(
            f"A browser script kept with server templates ({template}): a page can load "
            "it by URL, so no importer is not proof of disuse"
        )
    return findings

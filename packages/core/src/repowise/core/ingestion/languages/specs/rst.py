"""LanguageSpec for reStructuredText.

Sphinx documentation (``.rst``) is indexed as a non-code passthrough
document like AsciiDoc so docs links and repository outlines can resolve
it. Dead-code analysis still scans ``.rst`` paths because references to
symbols inside prose or directives are not parsed into graph edges.
"""

from ..spec import LanguageSpec

SPEC = LanguageSpec(
    tag="rst",
    display_name="reStructuredText",
    extensions=frozenset({".rst"}),
    is_code=False,
    is_passthrough=True,
)

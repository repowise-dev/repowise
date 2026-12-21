"""PDF and Word documents for repowise: the ``document-extractors`` implementation
named ``documents``.

It turns a ``.pdf`` or ``.docx`` file into Markdown, which repowise splits into
one searchable section per page or heading (``docs/spec.pdf#page-2``):

* a PDF gives each page's text under ``## Page N``. A page with no text is left
  out, and reading stops at :data:`MAX_PDF_PAGES` with a ``## Pages not read``
  section saying how many were read, so the same bytes always give the same text;
* a Word document gives its paragraphs and tables in document order, and a
  ``Heading N`` paragraph becomes a Markdown heading of level N.

Extracted text is not Markdown, so a line that would read as a heading or a
code fence (``#``, three backticks or ``~~~`` after leading spaces) gets a
backslash in front. A file that cannot be read gives an empty document and a
warning naming it, so one broken file never stops a run.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from repowise.core.ingestion.document_extractors import document_extractors

__all__ = ["MAX_PDF_PAGES", "DocumentsExtractor", "register"]

log = logging.getLogger(__name__)

#: Pages read from one PDF. Set from a timing run on a large text PDF, so the
#: capped pages finish well inside the per-file extraction deadline (60 s).
MAX_PDF_PAGES = 500

#: Line starts the splitter and the outline read as Markdown structure.
_MARKUP = ("#", "```", "~~~")


def _escape(text: str) -> str:
    """*text* with a backslash before any line that would read as a heading or fence.

    Lines are split the way the section splitter splits them (``splitlines``),
    so a form feed or line separator cannot start an unescaped line there.
    """
    lines = []
    for line in text.splitlines():
        body = line.lstrip()
        if body.startswith(_MARKUP):
            line = f"{line[: len(line) - len(body)]}\\{body}"
        lines.append(line)
    return "\n".join(lines)


def _page_text(reader: Any, number: int, path: Path) -> str:
    """Page *number*'s text; empty, with a warning, when that page cannot be read."""
    try:
        return reader.pages[number - 1].extract_text() or ""
    except Exception as exc:  # one bad page leaves the others readable
        log.warning("repowise-documents could not read page %d of %s: %s", number, path, exc)
        return ""


def _pdf_markdown(data: bytes, reader_type: Callable[..., Any], path: Path) -> str:
    reader = reader_type(io.BytesIO(data))
    total = len(reader.pages)
    read = min(total, MAX_PDF_PAGES)
    blocks = []
    for number in range(1, read + 1):
        text = _escape(_page_text(reader, number, path)).strip()
        if text:
            blocks.append(f"## Page {number}\n\n{text}")
    if read < total:
        # Its own section, so the notice is never cited as the last page's text.
        blocks.append(f"## Pages not read\n\nRead the first {read} of {total} pages.")
    return "\n\n".join(blocks)


def _heading_level(paragraph: Any) -> int:
    """The level of a ``Heading N`` paragraph (1 to 6), 0 for any other style."""
    name = getattr(paragraph.style, "name", None) or ""
    level = name.removeprefix("Heading ")
    if level == name or not level.isdigit() or int(level) < 1:
        return 0
    return min(int(level), 6)


def _paragraph_block(paragraph: Any) -> str:
    level = _heading_level(paragraph)
    if level:
        title = " ".join(paragraph.text.split())
        return f"{'#' * level} {title}" if title else ""
    return _escape(paragraph.text).strip()


def _table_rows(table: Any) -> Iterator[str]:
    """One line per row, its cells joined by `` | ``; a merged cell is read once."""
    # A merged cell comes back once per grid column and row it spans. The set
    # holds the cell elements themselves, so none is freed and its id reused.
    seen: set[Any] = set()
    for row in table.rows:
        cells = []
        for cell in row.cells:
            if cell._tc in seen:
                continue
            seen.add(cell._tc)
            cells.append(" ".join(cell.text.split()))
        if any(cells):
            yield " | ".join(cells)


def _docx_markdown(data: bytes, open_document: Callable[..., Any], table_type: type) -> str:
    document = open_document(io.BytesIO(data))
    blocks = []
    for item in document.iter_inner_content():
        if isinstance(item, table_type):
            block = _escape("\n".join(_table_rows(item)))
        else:
            block = _paragraph_block(item)
        if block:
            blocks.append(block)
    return "\n\n".join(blocks)


class DocumentsExtractor:
    """Markdown from PDF and Word files."""

    extensions = frozenset({".pdf", ".docx"})
    #: Bump by hand when the Markdown for the same bytes changes: every cached
    #: document is extracted again.
    version = "1"
    #: Source ceiling for a claimed file. Not measured: a round 10 MiB that holds
    #: a long text PDF or Word file, against the 500 KB a file with no parser gets.
    max_source_bytes = 10 * 1024 * 1024

    def extract(self, path: Path, data: bytes) -> str:
        # The libraries load here, outside the try: a missing or broken install
        # fails loudly instead of giving every document an empty result.
        if path.suffix.lower() == ".pdf":
            from pypdf import PdfReader

            def convert() -> str:
                return _pdf_markdown(data, PdfReader, path)
        else:
            from docx import Document
            from docx.table import Table

            def convert() -> str:
                return _docx_markdown(data, Document, Table)

        try:
            return convert()
        except Exception as exc:  # any parse failure: one unreadable file never stops a run
            log.warning("repowise-documents could not read %s: %s", path, exc)
            return ""


def register() -> None:
    document_extractors.register("documents", DocumentsExtractor())


# The oldest plugin API this plugin works with; `repowise plugins` shows the current one.
MIN_PLUGIN_API_VERSION = 1

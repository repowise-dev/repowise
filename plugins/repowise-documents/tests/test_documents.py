"""The ``documents`` extractor, against PDF and Word files built in the test.

PDFs are written with pypdf's own writer and one Helvetica text line per
``Td`` move, and Word files with python-docx, so no binary fixture is kept.
"""

from __future__ import annotations

import asyncio
import io
import logging
from pathlib import Path

import pytest
import repowise_documents
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)
from repowise_documents import DocumentsExtractor

from repowise.core.ingestion.document_extractors import (
    document_extractor_claims,
    document_extractors,
)
from repowise.core.ingestion.document_sections import split_document_into_sections
from repowise.core.plugin_testing import assert_plugin_passes, check_implementation
from repowise.core.registry import plugins

FILLER = "The refund window is thirty days from the delivery date."


@pytest.fixture
def registry(monkeypatch):
    """An empty extractor registry for this test, with no installed plugin loaded."""
    monkeypatch.setattr(document_extractors, "_impls", {})
    monkeypatch.setattr(document_extractors, "_chosen", None)
    monkeypatch.setattr(plugins, "load_plugins", lambda: [])
    return document_extractors


def _pdf(*pages: list[str]) -> bytes:
    """A PDF with one page per item, each line of it drawn as its own text line."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            # Standard encoding draws a backtick as a curly quote.
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    for lines in pages:
        page = writer.add_blank_page(612, 792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        ops = ["BT", "/F1 12 Tf", "72 720 Td"]
        for line in lines:
            text = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops += [f"({text}) Tj", "0 -16 Td"]
        ops.append("ET")
        content = DecodedStreamObject()
        content.set_data("\n".join(ops).encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(content)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _docx(build) -> bytes:
    document = Document()
    build(document)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def test_the_plugin_passes_the_contract() -> None:
    assert check_implementation("document-extractors", DocumentsExtractor()) == []
    assert_plugin_passes("repowise_documents:register")


def test_register_claims_pdf_and_docx(registry) -> None:
    repowise_documents.register()
    claims = document_extractor_claims()
    assert claims[".pdf"] == "documents" and claims[".docx"] == "documents"


def test_docx_headings_and_tables_become_markdown() -> None:
    def build(document) -> None:
        document.add_heading("Refunds", level=1)
        document.add_paragraph("Refunds are paid to the original card.")
        document.add_paragraph("# not a heading")
        table = document.add_table(rows=2, cols=2)
        for r, row in enumerate(table.rows):
            for c, cell in enumerate(row.cells):
                cell.text = f"cell {r}{c}"
        document.add_heading("Exceptions", level=2)
        document.add_paragraph("```")

    text = DocumentsExtractor().extract(Path("refunds.docx"), _docx(build))

    assert text.split("\n\n") == [
        "# Refunds",
        "Refunds are paid to the original card.",
        "\\# not a heading",
        "cell 00 | cell 01\ncell 10 | cell 11",
        "## Exceptions",
        "\\```",
    ]


def test_a_merged_docx_cell_is_read_once() -> None:
    def build(document) -> None:
        table = document.add_table(rows=1, cols=3)
        merged = table.cell(0, 0).merge(table.cell(0, 1))
        merged.text = "wide"
        table.cell(0, 2).text = "narrow"

    text = DocumentsExtractor().extract(Path("t.docx"), _docx(build))
    assert text == "wide | narrow"


def test_a_vertically_merged_docx_cell_is_read_once() -> None:
    def build(document) -> None:
        table = document.add_table(rows=3, cols=2)
        table.cell(0, 0).merge(table.cell(1, 0)).text = "tall"
        for (r, c), value in {(0, 1): "a", (1, 1): "b", (2, 0): "c", (2, 1): "d"}.items():
            table.cell(r, c).text = value

    text = DocumentsExtractor().extract(Path("t.docx"), _docx(build))
    assert text == "tall | a\nb\nc | d"


def test_pdf_pages_become_sections() -> None:
    data = _pdf(["# apt install foo", "```", FILLER], ["Page two text.", FILLER])

    text = DocumentsExtractor().extract(Path("spec.pdf"), data)

    assert "## Page 1" in text and "## Page 2" in text
    assert "\\# apt install foo" in text and "\\```" in text
    assert "Page two text." in text
    sections = split_document_into_sections("spec.pdf", text, is_extracted=True)
    assert [s.section_id for s in sections] == ["spec.pdf#page-1", "spec.pdf#page-2"]
    assert "Page two text." in sections[1].content


def test_page_without_text_is_left_out() -> None:
    text = DocumentsExtractor().extract(Path("spec.pdf"), _pdf([], [FILLER]))

    assert "## Page 2" in text and "## Page 1" not in text


def test_a_page_that_cannot_be_read_leaves_the_others(monkeypatch) -> None:
    from pypdf import PageObject

    real = PageObject.extract_text

    def extract_text(page, *args, **kwargs):
        if "first page" in real(page, *args, **kwargs):
            raise ValueError("bad content stream")
        return real(page, *args, **kwargs)

    monkeypatch.setattr(PageObject, "extract_text", extract_text)
    data = _pdf(["first page"], ["second page"])

    text = DocumentsExtractor().extract(Path("spec.pdf"), data)

    assert text == "## Page 2\n\nsecond page"


def test_output_stops_at_the_page_cap(monkeypatch) -> None:
    monkeypatch.setattr(repowise_documents, "MAX_PDF_PAGES", 1)
    data = _pdf(["first page"], ["second page"], ["third page"])

    text = DocumentsExtractor().extract(Path("spec.pdf"), data)

    assert text == "## Page 1\n\nfirst page\n\n## Pages not read\n\nRead the first 1 of 3 pages."


def test_unreadable_files_give_an_empty_document(caplog) -> None:
    extractor = DocumentsExtractor()
    with caplog.at_level(logging.WARNING, logger="repowise_documents"):
        assert extractor.extract(Path("docs/broken.pdf"), b"%PDF-1.4 broken") == ""
        assert extractor.extract(Path("docs/broken.docx"), b"not a zip") == ""
    named = [r.getMessage() for r in caplog.records]
    assert any("broken.pdf" in m for m in named) and any("broken.docx" in m for m in named)


def test_an_unreadable_pdf_does_not_stop_ingestion(tmp_path, registry, monkeypatch) -> None:
    from repowise.core.pipeline.phases import ingestion

    # Extraction runs in a spawned worker, which loads plugins from this variable.
    monkeypatch.setenv("REPOWISE_PLUGINS", "repowise_documents:register")
    repowise_documents.register()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "broken.pdf").write_bytes(b"%PDF-1.4 broken")
    (tmp_path / "docs" / "spec.pdf").write_bytes(_pdf([FILLER]))

    parsed, _infos, _structure, source_map, *_ = asyncio.run(
        ingestion._run_ingestion(
            tmp_path, exclude_patterns=None, skip_tests=False, skip_infra=False, progress=None
        )
    )

    paths = {p.file_info.path for p in parsed}
    assert {"docs/broken.pdf", "docs/spec.pdf"} <= paths
    assert source_map["docs/broken.pdf"] == b""
    assert source_map["docs/spec.pdf"].startswith(b"## Page 1\n\n")

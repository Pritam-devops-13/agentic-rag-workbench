from __future__ import annotations

from io import BytesIO

import pytest
from docx import Document as WordDocument
from openpyxl import Workbook
from pptx import Presentation
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, StreamObject

from ai_engineer_lab.rag.documents import DocumentExtractionError, extract_documents


def _docx_bytes() -> bytes:
    document = WordDocument()
    document.add_heading("Quarterly report")
    document.add_paragraph("Revenue increased to 42 million dollars.")
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _xlsx_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Revenue"
    sheet.append(["Quarter", "Amount"])
    sheet.append(["Q1", 42])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _pptx_bytes() -> bytes:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Roadmap"
    slide.placeholders[1].text = "Launch the retrieval service in Q2."
    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _pdf_bytes() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = StreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 720 Td (Tenant PDF content) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("filename", "content", "expected", "location"),
    [
        ("report.pdf", _pdf_bytes(), "Tenant PDF content", "page=1"),
        ("report.docx", _docx_bytes(), "Revenue increased", "document"),
        ("report.xlsx", _xlsx_bytes(), "Q1 | 42", "sheet=Revenue"),
        ("report.pptx", _pptx_bytes(), "retrieval service", "slide=1"),
    ],
)
def test_extracts_supported_business_documents(
    filename: str, content: bytes, expected: str, location: str
) -> None:
    documents = extract_documents(filename, content, max_chars=10_000)

    assert expected in "\n".join(document.text for document in documents)
    assert documents[0].metadata["filename"] == filename
    assert documents[0].metadata["location"] == location


def test_rejects_legacy_and_oversized_extracted_formats() -> None:
    with pytest.raises(DocumentExtractionError, match="supported formats"):
        extract_documents("legacy.doc", b"content", max_chars=100)

    with pytest.raises(DocumentExtractionError, match="character limit"):
        extract_documents("report.docx", _docx_bytes(), max_chars=10)

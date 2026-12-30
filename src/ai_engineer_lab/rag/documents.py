"""Extract retrieval text from supported business-document formats."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from ai_engineer_lab.rag.chunking import Document

SUPPORTED_DOCUMENT_SUFFIXES = frozenset({".pdf", ".docx", ".xlsx", ".pptx"})


class DocumentExtractionError(ValueError):
    """The uploaded file is unsupported, malformed, empty, or too large after extraction."""


class _TextBudget:
    def __init__(self, maximum: int) -> None:
        self.maximum = maximum
        self.used = 0

    def accept(self, text: str) -> str:
        cleaned = text.strip()
        if not cleaned:
            return ""
        self.used += len(cleaned)
        if self.used > self.maximum:
            raise DocumentExtractionError(
                f"extracted text exceeds the {self.maximum:,}-character limit"
            )
        return cleaned


def extract_documents(filename: str, content: bytes, *, max_chars: int) -> list[Document]:
    """Extract logical sections while retaining page/sheet/slide provenance."""
    safe_name = Path(filename).name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in SUPPORTED_DOCUMENT_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_DOCUMENT_SUFFIXES))
        raise DocumentExtractionError(f"unsupported file type; supported formats: {supported}")
    if not content:
        raise DocumentExtractionError("uploaded document is empty")

    budget = _TextBudget(max_chars)
    try:
        if suffix == ".pdf":
            documents = _extract_pdf(safe_name, content, budget)
        elif suffix == ".docx":
            documents = _extract_docx(safe_name, content, budget)
        elif suffix == ".xlsx":
            documents = _extract_xlsx(safe_name, content, budget)
        else:
            documents = _extract_pptx(safe_name, content, budget)
    except DocumentExtractionError:
        raise
    except Exception as exc:
        raise DocumentExtractionError(f"could not read {safe_name}") from exc

    if not documents:
        raise DocumentExtractionError("document contains no extractable text")
    return documents


def _document(filename: str, text: str, *, location: str, **metadata: Any) -> Document:
    return Document(
        text=text,
        source=f"{filename}#{location}",
        metadata={"filename": filename, "location": location, **metadata},
    )


def _extract_pdf(filename: str, content: bytes, budget: _TextBudget) -> list[Document]:
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(content), strict=False)
    if reader.is_encrypted:
        try:
            if reader.decrypt("") == 0:
                raise DocumentExtractionError("password-protected PDFs are not supported")
        except DocumentExtractionError:
            raise
        except Exception as exc:
            raise DocumentExtractionError("password-protected PDFs are not supported") from exc

    documents = []
    for page_number, page in enumerate(reader.pages, start=1):
        text = budget.accept(page.extract_text() or "")
        if text:
            documents.append(
                _document(
                    filename,
                    text,
                    location=f"page={page_number}",
                    file_type="pdf",
                    page=page_number,
                )
            )
    return documents


def _extract_docx(filename: str, content: bytes, budget: _TextBudget) -> list[Document]:
    from docx import Document as WordDocument

    word = WordDocument(BytesIO(content))
    blocks = [paragraph.text for paragraph in word.paragraphs if paragraph.text.strip()]
    for table in word.tables:
        for row in table.rows:
            values = [cell.text.strip() for cell in row.cells]
            if any(values):
                blocks.append(" | ".join(values))
    text = budget.accept("\n\n".join(blocks))
    return [_document(filename, text, location="document", file_type="docx")] if text else []


def _extract_sheet_rows(sheet: Any, budget: _TextBudget) -> str:
    rows: list[str] = []
    used_in_sheet = 0
    for values in sheet.iter_rows(values_only=True):
        cells = ["" if value is None else str(value).strip() for value in values]
        while cells and not cells[-1]:
            cells.pop()
        if not any(cells):
            continue
        line = " | ".join(cells)
        used_in_sheet += len(line) + (1 if rows else 0)
        if budget.used + used_in_sheet > budget.maximum:
            raise DocumentExtractionError(
                f"extracted text exceeds the {budget.maximum:,}-character limit"
            )
        rows.append(line)
    return "\n".join(rows)


def _extract_xlsx(filename: str, content: bytes, budget: _TextBudget) -> list[Document]:
    from openpyxl import load_workbook  # type: ignore[import-untyped]

    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    documents: list[Document] = []
    try:
        for sheet in workbook.worksheets:
            text = budget.accept(_extract_sheet_rows(sheet, budget))
            if text:
                documents.append(
                    _document(
                        filename,
                        text,
                        location=f"sheet={sheet.title}",
                        file_type="xlsx",
                        sheet=sheet.title,
                    )
                )
    finally:
        workbook.close()
    return documents


def _extract_pptx(filename: str, content: bytes, budget: _TextBudget) -> list[Document]:
    from pptx import Presentation

    presentation = Presentation(BytesIO(content))
    documents: list[Document] = []
    for slide_number, slide in enumerate(presentation.slides, start=1):
        blocks: list[str] = []
        for shape in slide.shapes:
            text = getattr(shape, "text", "")
            if isinstance(text, str) and text.strip():
                blocks.append(text.strip())
        text = budget.accept("\n\n".join(blocks))
        if text:
            documents.append(
                _document(
                    filename,
                    text,
                    location=f"slide={slide_number}",
                    file_type="pptx",
                    slide=slide_number,
                )
            )
    return documents

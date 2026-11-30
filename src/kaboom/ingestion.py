"""Stage 1 (Input & Ingestion) and Stage 2 (Document Routing)."""

from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path

import fitz  # PyMuPDF

from kaboom.models import DocumentFormat, IngestedDocument, PageParserType


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def detect_format_and_mime(file_path: Path) -> tuple[DocumentFormat, str]:
    """Inspect magic bytes and extension to determine DocumentFormat and MIME type."""
    header = file_path.read_bytes()[:16]
    ext = file_path.suffix.lower()
    guessed_mime, _ = mimetypes.guess_type(str(file_path))

    if header.startswith(b"%PDF-"):
        return DocumentFormat.PDF, "application/pdf"
    if header.startswith(b"PK\x03\x04") and ext == ".docx":
        return (
            DocumentFormat.DOCX,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    if header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
        return DocumentFormat.IMAGE, guessed_mime or "image/png"

    if ext == ".pdf":
        return DocumentFormat.PDF, "application/pdf"
    if ext == ".docx":
        return (
            DocumentFormat.DOCX,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    if ext in {".png", ".jpg", ".jpeg", ".tiff", ".bmp"}:
        return DocumentFormat.IMAGE, guessed_mime or "image/png"

    return DocumentFormat.UNKNOWN, guessed_mime or "application/octet-stream"


def ingest_document(file_path: str | Path) -> IngestedDocument:
    """Stage 1: Validate file, compute SHA-256, and assign deterministic document_id."""
    path = Path(file_path).resolve()
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Input document not found: {path}")
    size_bytes = path.stat().st_size
    if size_bytes == 0:
        raise ValueError(f"Input document is empty: {path}")

    sha256 = compute_sha256(path)
    doc_format, mime_type = detect_format_and_mime(path)
    if doc_format == DocumentFormat.UNKNOWN:
        raise ValueError(f"Unsupported document format for {path.name} ({mime_type})")

    return IngestedDocument(
        document_id=f"doc_{sha256[:12]}",
        file_path=str(path),
        file_name=path.name,
        mime_type=mime_type,
        doc_format=doc_format,
        sha256=sha256,
        size_bytes=size_bytes,
    )


def route_document_pages(ingested: IngestedDocument) -> dict[int, PageParserType]:
    """Stage 2: Choose parser per page (native PDF text vs scanned OCR vs DOCX)."""
    if ingested.doc_format == DocumentFormat.DOCX:
        return {1: PageParserType.PYTHON_DOCX}
    if ingested.doc_format == DocumentFormat.IMAGE:
        return {1: PageParserType.RAPIDOCR}

    routing: dict[int, PageParserType] = {}
    with fitz.open(ingested.file_path) as pdf:
        for idx, page in enumerate(pdf, start=1):
            text = (page.get_text("text") or "").strip()
            # If a PDF page has substantial native text, use PyMuPDF/pdfplumber;
            # otherwise treat it as a scanned/image page requiring OCR.
            if len(text) >= 40:
                routing[idx] = PageParserType.PYMUPDF
            else:
                routing[idx] = PageParserType.RAPIDOCR
    return routing

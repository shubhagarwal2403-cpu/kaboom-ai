"""Stage 3 (Content Extraction) and Stage 4 (Common Document IR)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import docx
import fitz
import numpy as np
import pdfplumber
from PIL import Image, ImageFilter, ImageOps

from kaboom.models import (
    BoundingBox,
    DocumentFormat,
    DocumentIR,
    IngestedDocument,
    PageIR,
    PageParserType,
    TableBlock,
    TableCell,
    TextBlock,
)
from kaboom.ops import get_logger

logger = get_logger(__name__)

_OCR_ENGINE: Any | None = None


def _get_ocr_engine() -> Any:
    """Lazily initialize RapidOCR engine once per process."""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _preprocess_scan_image(image: Image.Image) -> np.ndarray:
    """Deskew/denoise/contrast-normalize a scanned page image for OCR."""
    gray = ImageOps.grayscale(image)
    # Autocontrast improves faint scans; median filter reduces salt-and-pepper noise
    enhanced = ImageOps.autocontrast(gray, cutoff=1)
    denoised = enhanced.filter(ImageFilter.MedianFilter(size=3))
    return np.array(denoised.convert("RGB"))


def _extract_pdf_native_page(
    pdf_path: str, page_index_0: int, plumber_pdf: pdfplumber.PDF | None
) -> PageIR:
    """Extract text blocks with bounding boxes via PyMuPDF and tables via pdfplumber."""
    page_number = page_index_0 + 1
    text_blocks: list[TextBlock] = []
    tables: list[TableBlock] = []

    with fitz.open(pdf_path) as doc:
        page = doc[page_index_0]
        width, height = float(page.rect.width), float(page.rect.height)
        blocks = page.get_text("blocks")
        for b_idx, b in enumerate(blocks):
            x0, y0, x1, y1, text, *_ = b
            cleaned = (text or "").strip()
            if not cleaned:
                continue
            text_blocks.append(
                TextBlock(
                    block_id=f"p{page_number}_b{b_idx}",
                    page_number=page_number,
                    text=cleaned,
                    bbox=BoundingBox(x0=float(x0), y0=float(y0), x1=float(x1), y1=float(y1)),
                    ocr_confidence=None,
                    source=PageParserType.PYMUPDF,
                )
            )
        raw_text = (page.get_text("text") or "").strip()

    if plumber_pdf is not None and page_index_0 < len(plumber_pdf.pages):
        try:
            p_page = plumber_pdf.pages[page_index_0]
            raw_tables = p_page.extract_tables() or []
            for t_idx, raw_table in enumerate(raw_tables):
                cleaned_rows: list[list[str]] = []
                cells: list[TableCell] = []
                for r_idx, row in enumerate(raw_table):
                    row_vals = [(c or "").replace("\n", " ").strip() for c in row]
                    cleaned_rows.append(row_vals)
                    for c_idx, val in enumerate(row_vals):
                        cells.append(
                            TableCell(
                                row=r_idx,
                                col=c_idx,
                                text=val,
                                is_header=(r_idx == 0),
                            )
                        )
                if cleaned_rows:
                    tables.append(
                        TableBlock(
                            table_id=f"p{page_number}_t{t_idx}",
                            page_number=page_number,
                            rows=cleaned_rows,
                            cells=cells,
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("pdfplumber table extraction failed on page %d: %s", page_number, exc)

    return PageIR(
        page_number=page_number,
        parser_used=PageParserType.PYMUPDF,
        is_scanned=False,
        raw_text=raw_text,
        text_blocks=text_blocks,
        tables=tables,
        width=width,
        height=height,
    )


def _extract_scanned_page_ocr(
    image: Image.Image, page_number: int, width: float | None = None, height: float | None = None
) -> PageIR:
    """Run preprocessing + RapidOCR on a scanned page or image."""
    ocr = _get_ocr_engine()
    img_arr = _preprocess_scan_image(image)
    result, _ = ocr(img_arr)

    text_blocks: list[TextBlock] = []
    lines: list[str] = []
    confidences: list[float] = []

    if result:
        for idx, item in enumerate(result):
            box_pts, text, conf = item[0], item[1], float(item[2])
            cleaned = (text or "").strip()
            if not cleaned:
                continue
            xs = [pt[0] for pt in box_pts]
            ys = [pt[1] for pt in box_pts]
            bbox = BoundingBox(
                x0=float(min(xs)),
                y0=float(min(ys)),
                x1=float(max(xs)),
                y1=float(max(ys)),
            )
            text_blocks.append(
                TextBlock(
                    block_id=f"p{page_number}_ocr{idx}",
                    page_number=page_number,
                    text=cleaned,
                    bbox=bbox,
                    ocr_confidence=round(conf, 4),
                    source=PageParserType.RAPIDOCR,
                )
            )
            lines.append(cleaned)
            confidences.append(conf)

    avg_conf = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
    return PageIR(
        page_number=page_number,
        parser_used=PageParserType.RAPIDOCR,
        is_scanned=True,
        raw_text="\n".join(lines),
        text_blocks=text_blocks,
        tables=[],
        ocr_confidence=avg_conf,
        width=width or float(image.width),
        height=height or float(image.height),
    )


def _extract_docx_ir(doc_path: str) -> list[PageIR]:
    """Extract paragraphs and tables (preserving merged-cell metadata) from DOCX."""
    document = docx.Document(doc_path)
    text_blocks: list[TextBlock] = []
    tables: list[TableBlock] = []
    lines: list[str] = []

    for p_idx, para in enumerate(document.paragraphs):
        txt = para.text.strip()
        if not txt:
            continue
        text_blocks.append(
            TextBlock(
                block_id=f"p1_para{p_idx}",
                page_number=1,
                text=txt,
                source=PageParserType.PYTHON_DOCX,
            )
        )
        lines.append(txt)

    for t_idx, table in enumerate(document.tables):
        rows_text: list[list[str]] = []
        cells: list[TableCell] = []
        seen_tcs: set[int] = set()
        has_merged = False

        for r_idx, row in enumerate(table.rows):
            row_vals: list[str] = []
            for c_idx, cell in enumerate(row.cells):
                tc_id = id(cell._tc)
                is_merged = tc_id in seen_tcs
                if is_merged:
                    has_merged = True
                seen_tcs.add(tc_id)
                cell_text = " ".join(cell.text.split()).strip()
                row_vals.append(cell_text if not is_merged else "")
                cells.append(
                    TableCell(
                        row=r_idx,
                        col=c_idx,
                        text=cell_text,
                        is_header=(r_idx == 0),
                        is_merged=is_merged,
                    )
                )
            rows_text.append(row_vals)
            non_empty = [v for v in row_vals if v]
            if non_empty:
                lines.append(" | ".join(non_empty))

        tables.append(
            TableBlock(
                table_id=f"p1_t{t_idx}",
                page_number=1,
                rows=rows_text,
                cells=cells,
                has_merged_cells=has_merged,
            )
        )

    return [
        PageIR(
            page_number=1,
            parser_used=PageParserType.PYTHON_DOCX,
            is_scanned=False,
            raw_text="\n".join(lines),
            text_blocks=text_blocks,
            tables=tables,
        )
    ]


def build_document_ir(
    ingested: IngestedDocument, routing: dict[int, PageParserType]
) -> DocumentIR:
    """Stage 3 & 4: Execute routed parsers and assemble Common Document IR."""
    pages: list[PageIR] = []
    warnings: list[str] = []

    if ingested.doc_format == DocumentFormat.DOCX:
        pages = _extract_docx_ir(ingested.file_path)
    elif ingested.doc_format == DocumentFormat.IMAGE:
        with Image.open(ingested.file_path) as img:
            pages = [_extract_scanned_page_ocr(img, page_number=1)]
    elif ingested.doc_format == DocumentFormat.PDF:
        plumber_pdf: pdfplumber.PDF | None = None
        try:
            plumber_pdf = pdfplumber.open(ingested.file_path)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"pdfplumber open failed; continuing with PyMuPDF only: {exc}")

        try:
            with fitz.open(ingested.file_path) as pdf:
                for idx in range(len(pdf)):
                    page_num = idx + 1
                    parser = routing.get(page_num, PageParserType.PYMUPDF)
                    if parser == PageParserType.RAPIDOCR:
                        pix = pdf[idx].get_pixmap(dpi=200)
                        img = Image.open(io.BytesIO(pix.tobytes("png")))
                        page_ir = _extract_scanned_page_ocr(
                            img,
                            page_number=page_num,
                            width=float(pdf[idx].rect.width),
                            height=float(pdf[idx].rect.height),
                        )
                        pages.append(page_ir)
                    else:
                        page_ir = _extract_pdf_native_page(ingested.file_path, idx, plumber_pdf)
                        pages.append(page_ir)
        finally:
            if plumber_pdf is not None:
                plumber_pdf.close()

    full_text_parts: list[str] = []
    ocr_confs: list[float] = []
    for p in pages:
        page_header = f"--- PAGE {p.page_number} ---"
        table_lines: list[str] = []
        for t in p.tables:
            for r in t.rows:
                non_empty = [c for c in r if c]
                if non_empty:
                    table_lines.append(" | ".join(non_empty))
        combined_page_text = p.raw_text
        if table_lines and p.parser_used != PageParserType.PYTHON_DOCX:
            combined_page_text = f"{p.raw_text}\n[TABLES]\n" + "\n".join(table_lines)
        full_text_parts.append(f"{page_header}\n{combined_page_text}".strip())
        if p.ocr_confidence is not None:
            ocr_confs.append(p.ocr_confidence)

    avg_ocr = round(sum(ocr_confs) / len(ocr_confs), 4) if ocr_confs else None
    if avg_ocr is not None and avg_ocr < 0.55:
        warnings.append(f"Low average OCR confidence ({avg_ocr:.2f}); verify extracted terms.")

    return DocumentIR(
        document_id=ingested.document_id,
        sha256=ingested.sha256,
        file_name=ingested.file_name,
        doc_format=ingested.doc_format,
        pages=pages,
        full_text="\n\n".join(full_text_parts),
        avg_ocr_confidence=avg_ocr,
        warnings=warnings,
    )

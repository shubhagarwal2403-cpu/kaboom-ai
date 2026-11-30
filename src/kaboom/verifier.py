"""Stage 7: Field-Level Verification & Field Evidence Ledger."""

from __future__ import annotations

import re
from datetime import datetime

from rapidfuzz import fuzz

from kaboom.models import (
    CORE_FIELDS,
    DocumentIR,
    ExtractedField,
    FieldLedgerEntry,
    FieldVerificationResult,
    RawExtraction,
    VerificationStatus,
)


def _norm_ws(s: str) -> str:
    return " ".join(s.lower().split())


def _is_quote_grounded(doc_ir: DocumentIR, quote: str | None, value: str | None) -> tuple[bool, str]:
    """Verify that the source quote exists in DocumentIR and supports the extracted value."""
    if not quote or not value:
        return False, "Missing source quote or value."

    ir_norm = _norm_ws(doc_ir.full_text)
    q_norm = _norm_ws(quote)
    v_norm = _norm_ws(value)

    if q_norm in ir_norm:
        quote_in_doc = True
    else:
        ratio = fuzz.partial_ratio(q_norm, ir_norm)
        quote_in_doc = ratio >= 85.0

    if not quote_in_doc:
        return False, "Source quote could not be matched against DocumentIR."

    # Check that value (or its numeric/alphanumeric core) appears in the quote
    v_tokens = [t for t in re.findall(r"[a-z0-9]+", v_norm) if len(t) >= 2]
    if v_norm in q_norm or (v_tokens and all(t in q_norm for t in v_tokens)):
        return True, "Exact/fuzzy quote grounded in DocumentIR and supports value."

    # Fallback: check against full IR text
    if v_norm in ir_norm:
        return True, "Value grounded in DocumentIR."

    return False, "Extracted value is not supported by the cited source quote."


def _validate_field_semantics(field_name: str, field: ExtractedField) -> tuple[bool, str]:
    """Type, date, amount, currency, and semantic checks per field."""
    val = field.value or ""
    norm = field.normalized_value

    if field_name == "contract_value":
        if not isinstance(norm, (int, float)) or norm <= 0:
            return False, f"Invalid contract_value amount: {val!r}"
        return True, "Valid positive numeric amount."

    if field_name == "currency":
        if norm not in {"USD", "EUR", "GBP", "CAD"}:
            return False, f"Unsupported or unrecognized currency: {val!r}"
        return True, f"Valid currency code ({norm})."

    if field_name == "start_date":
        if not isinstance(norm, str):
            return False, f"Invalid start_date: {val!r}"
        try:
            datetime.strptime(norm, "%Y-%m-%d")
            return True, f"Valid ISO date ({norm})."
        except ValueError:
            return False, f"Unparseable start_date format: {val!r}"

    if field_name == "term_length":
        if not isinstance(norm, int) or norm <= 0 or norm > 120:
            return False, f"Invalid term_length in months: {val!r}"
        return True, f"Valid term length ({norm} months)."

    if field_name in {"buyer_party", "seller_party"}:
        if len(val.strip()) < 2:
            return False, f"Party name too short: {val!r}"
        return True, "Valid party name."

    if field_name in {"renewal_clause", "payment_terms"}:
        if len(val.strip()) < 3:
            return False, f"Term text too short: {val!r}"
        return True, "Valid commercial clause."

    return True, "OK"


def verify_single_field(
    field_name: str,
    field: ExtractedField | None,
    doc_ir: DocumentIR,
    confidence_threshold: float = 0.65,
) -> FieldLedgerEntry:
    """Verify one field independently against DocumentIR and produce a ledger entry."""
    if field is None or field.value is None or not str(field.value).strip():
        return FieldLedgerEntry(
            field_name=field_name,
            extracted_value=None,
            normalized_value=None,
            exact_quote=None,
            page_number=None,
            bbox=None,
            verifier_result="MISSING",
            reason=f"Field '{field_name}' was not found in document.",
            confidence=0.0,
            status=VerificationStatus.MISSING,
        )

    # Check conflicting alternatives first
    distinct_alts = [
        a for a in field.alternatives if _norm_ws(a) != _norm_ws(field.value)
    ]
    if distinct_alts:
        return FieldLedgerEntry(
            field_name=field_name,
            extracted_value=field.value,
            normalized_value=field.normalized_value,
            exact_quote=field.source_quote,
            page_number=field.page_number,
            bbox=field.bbox,
            verifier_result="CONFLICT",
            reason=f"Conflicting candidates detected for '{field_name}': {field.value} vs {distinct_alts}",
            confidence=min(field.confidence, 0.55),
            status=VerificationStatus.CONFLICT,
            alternatives=distinct_alts,
        )

    grounded, ground_reason = _is_quote_grounded(doc_ir, field.source_quote, field.value)
    if not grounded:
        return FieldLedgerEntry(
            field_name=field_name,
            extracted_value=field.value,
            normalized_value=field.normalized_value,
            exact_quote=field.source_quote,
            page_number=field.page_number,
            bbox=field.bbox,
            verifier_result="FAIL_UNGROUNDED",
            reason=ground_reason,
            confidence=0.0,
            status=VerificationStatus.FAIL,
        )

    sem_ok, sem_reason = _validate_field_semantics(field_name, field)
    if not sem_ok:
        return FieldLedgerEntry(
            field_name=field_name,
            extracted_value=field.value,
            normalized_value=field.normalized_value,
            exact_quote=field.source_quote,
            page_number=field.page_number,
            bbox=field.bbox,
            verifier_result="FAIL_SEMANTIC",
            reason=sem_reason,
            confidence=field.confidence,
            status=VerificationStatus.FAIL,
        )

    if field.confidence < confidence_threshold:
        return FieldLedgerEntry(
            field_name=field_name,
            extracted_value=field.value,
            normalized_value=field.normalized_value,
            exact_quote=field.source_quote,
            page_number=field.page_number,
            bbox=field.bbox,
            verifier_result="LOW_CONFIDENCE",
            reason=f"Confidence {field.confidence:.2f} below threshold {confidence_threshold:.2f} (e.g. noisy OCR).",
            confidence=field.confidence,
            status=VerificationStatus.REVIEW,
        )

    return FieldLedgerEntry(
        field_name=field_name,
        extracted_value=field.value,
        normalized_value=field.normalized_value,
        exact_quote=field.source_quote,
        page_number=field.page_number,
        bbox=field.bbox,
        verifier_result="PASS",
        reason=f"{ground_reason} {sem_reason}",
        confidence=field.confidence,
        status=VerificationStatus.PASS,
    )


def verify_extraction(
    extraction: RawExtraction,
    doc_ir: DocumentIR,
    confidence_threshold: float = 0.65,
) -> FieldVerificationResult:
    """Stage 7: Verify all 8 core fields independently; never block valid fields on one failure."""
    ledger: dict[str, FieldLedgerEntry] = {}
    passed: list[str] = []
    flagged: list[str] = []

    for fname in CORE_FIELDS:
        entry = verify_single_field(
            fname,
            extraction.fields.get(fname),
            doc_ir,
            confidence_threshold=confidence_threshold,
        )
        ledger[fname] = entry
        if entry.status == VerificationStatus.PASS:
            passed.append(fname)
        else:
            flagged.append(fname)

    return FieldVerificationResult(
        document_id=doc_ir.document_id,
        ledger=ledger,
        passed_fields=passed,
        flagged_fields=flagged,
    )

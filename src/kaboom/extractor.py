"""Stage 6: Field Extraction (Pydantic structured output + deterministic offline provider)."""

from __future__ import annotations

import json
import re
from typing import Protocol

from kaboom.config import PipelineConfig
from kaboom.models import (
    CORE_FIELDS,
    BoundingBox,
    DocumentIR,
    ExtractedField,
    RawExtraction,
)
from kaboom.ops import get_logger

logger = get_logger(__name__)


class ExtractionProvider(Protocol):
    """Protocol for structured 8-field order form extraction."""

    def extract(self, doc_ir: DocumentIR) -> RawExtraction: ...


def _locate_quote_in_ir(
    doc_ir: DocumentIR, quote: str | None
) -> tuple[int | None, BoundingBox | None]:
    """Find the page_number and bounding box in DocumentIR matching a source quote."""
    if not quote:
        return None, None
    q_norm = " ".join(quote.lower().split())
    for page in doc_ir.pages:
        for block in page.text_blocks:
            b_norm = " ".join(block.text.lower().split())
            if q_norm in b_norm or b_norm in q_norm:
                return page.page_number, block.bbox
        if q_norm in " ".join(page.raw_text.lower().split()):
            return page.page_number, None
    return 1 if doc_ir.pages else None, None


def _normalize_amount(raw: str) -> float | None:
    cleaned = re.sub(r"[^\d.]", "", raw.replace(",", ""))
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def _normalize_currency(raw: str) -> str | None:
    u = raw.upper()
    if "USD" in u or "$" in u:
        return "USD"
    if "EUR" in u or "€" in u:
        return "EUR"
    if "GBP" in u or "£" in u:
        return "GBP"
    if "CAD" in u:
        return "CAD"
    return None


def _normalize_date(raw: str) -> str:
    """Normalize common date formats to ISO YYYY-MM-DD when unambiguous."""
    from datetime import datetime

    s = raw.strip()
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s


def _normalize_term_months(raw: str) -> int | None:
    m = re.search(r"(\d+)\s*(months?|mos?|years?|yrs?)", raw, re.IGNORECASE)
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2).lower()
    if unit.startswith("y"):
        return val * 12
    return val


class DeterministicExtractor:
    """Zero-key, pattern + table-aware structured extractor with conflict detection."""

    def extract(self, doc_ir: DocumentIR) -> RawExtraction:
        raw_lines = [ln.strip() for ln in doc_ir.full_text.splitlines() if ln.strip()]
        # Also pair adjacent label->value lines (common in borderless tables / OCR)
        lines = list(raw_lines)
        label_only_pat = re.compile(
            r"^(buyer\s*party|seller\s*party|buyer|seller|customer|client|contract\s*value|"
            r"currency|start\s*date|effective\s*date|term\s*length|renewal\s*clause|payment\s*terms)$",
            re.IGNORECASE,
        )
        for i in range(len(raw_lines) - 1):
            if label_only_pat.match(raw_lines[i]):
                lines.append(f"{raw_lines[i]}: {raw_lines[i + 1]}")

        fields: dict[str, ExtractedField] = {}

        # Helper to collect all matches across lines (prefer primary label patterns; only use fallbacks if none found)
        def find_candidates(patterns: list[str]) -> list[tuple[str, str]]:
            for pat in patterns:
                results: list[tuple[str, str]] = []
                seen_vals: set[str] = set()
                for ln in lines:
                    m = re.search(pat, ln, re.IGNORECASE)
                    if m:
                        val = m.group(1).strip(" |;:")
                        if val and val.lower() not in seen_vals:
                            seen_vals.add(val.lower())
                            results.append((val, ln))
                if results:
                    # Deduplicate truncated line-wrap prefixes when a full table cell has the complete text
                    deduped: list[tuple[str, str]] = []
                    for val, ln in results:
                        vl = val.lower()
                        if any(vl != ov.lower() and ov.lower().startswith(vl) for ov, _ in results):
                            continue
                        deduped.append((val, ln))
                    return deduped
            return []

        # 1. buyer_party
        buyer_cands = find_candidates(
            [
                r"(?:buyer|customer|client|bill\s+to|subscriber|purchaser)\s*(?:party|name|legal\s+name)?\s*[:\|]\s*([A-Za-z0-9 &.,'()-]{2,80})",
                r"between\s+Kaboom\s+Software\s+Inc\.?\s+and\s+([A-Za-z0-9 &.,'()-]{2,80})",
            ]
        )
        fields["buyer_party"] = self._build_field(
            "buyer_party", buyer_cands, doc_ir, normalizer=lambda v: v.strip()
        )

        # 2. seller_party
        seller_cands = find_candidates(
            [
                r"(?:seller|vendor|provider|supplier)\s*(?:party|name|legal\s+name)?\s*[:\|]\s*([A-Za-z0-9 &.,'()-]{2,80})",
                r"\b(Kaboom\s+(?:Software|Cloud\s+Technologies)\s+Inc\.?)\b",
            ]
        )
        fields["seller_party"] = self._build_field(
            "seller_party", seller_cands, doc_ir, normalizer=lambda v: v.strip()
        )

        # 3. contract_value (check totals/amendment new value first, but keep alternatives if conflicting!)
        value_cands = find_candidates(
            [
                r"(?:total\s+contract\s+value|contract\s+value|total\s+fees?|grand\s+total|new\s+annual\s+total|amended\s+total)\s*[:\|]?\s*((?:USD|EUR|GBP|CAD|\$|€|£)?\s*[\d,]+(?:\.\d{2})?)",
                r"(?:grand\s+total|3-year\s+total|total)\s*\|.*?\b((?:USD|EUR|GBP|CAD|\$|€|£)\s*[\d,]+(?:\.\d{2})?)",
                r"(?:total|subtotal\s+due)\s*\|\s*((?:USD|EUR|GBP|CAD|\$|€|£)?\s*[\d,]+(?:\.\d{2})?)",
            ]
        )
        fields["contract_value"] = self._build_field(
            "contract_value", value_cands, doc_ir, normalizer=_normalize_amount
        )

        # 4. currency
        curr_cands = find_candidates(
            [
                r"(?:currency)\s*[:\|]\s*(USD|EUR|GBP|CAD|\$|€|£)",
                r"(?:total\s+contract\s+value|contract\s+value|total\s+fees?|grand\s+total|new\s+annual\s+total|amended\s+total)\s*[:\|]?\s*(USD|EUR|GBP|CAD|\$|€|£)\s*[\d,]+",
            ]
        )
        fields["currency"] = self._build_field(
            "currency", curr_cands, doc_ir, normalizer=_normalize_currency
        )

        # 5. start_date
        date_cands = find_candidates(
            [
                r"(?:start\s+date|effective\s+date|commencement\s+date|subscription\s+start)\s*[:\|]\s*([A-Za-z]+\s+\d{1,2},\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})",
            ]
        )
        fields["start_date"] = self._build_field(
            "start_date", date_cands, doc_ir, normalizer=_normalize_date
        )

        # 6. term_length
        term_cands = find_candidates(
            [
                r"(?:term\s+length|initial\s+term|subscription\s+term|contract\s+term)\s*[:\|]\s*(\d+\s*(?:months?|mos?|years?|yrs?))",
            ]
        )
        fields["term_length"] = self._build_field(
            "term_length", term_cands, doc_ir, normalizer=_normalize_term_months
        )

        # 7. renewal_clause
        renewal_cands = find_candidates(
            [
                r"(?:renewal\s+clause|renewal\s+terms|renewal)\s*[:\|]\s*(.{5,220})",
                r"(auto[-\s]?renew(?:al)?[^.;\n]{0,140}(?:off|disabled|opt[-\s]?out|notice|days)[^.;\n]{0,80})",
            ]
        )
        fields["renewal_clause"] = self._build_field(
            "renewal_clause", renewal_cands, doc_ir, normalizer=lambda v: v.strip()
        )

        # 8. payment_terms
        pay_cands = find_candidates(
            [
                r"(?:payment\s+terms|billing\s+terms|invoicing)\s*[:\|]\s*(.{3,100})",
                r"\b(Net\s+\d+(?:\s*\([^)]+\))?)\b",
            ]
        )
        fields["payment_terms"] = self._build_field(
            "payment_terms", pay_cands, doc_ir, normalizer=lambda v: v.strip()
        )

        # Contact emails & names for CRM linking
        emails = sorted(
            set(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", doc_ir.full_text))
        )
        contact_names = [
            m.group(1).strip()
            for ln in lines
            if (m := re.search(r"(?:contact|attention|attn|signed\s+by)\s*[:\|]\s*([A-Z][a-z]+\s+[A-Z][a-z]+)", ln))
        ]

        amendment_ref: str | None = None
        for ln in lines:
            m = re.search(r"(?:amends|prior\s+order\s+form|original\s+contract)\s*[:#]?\s*(OF-\d{4}-\d+|[\w-]+\.pdf)", ln, re.IGNORECASE)
            if m:
                amendment_ref = m.group(1).strip()
                break

        return RawExtraction(
            document_id=doc_ir.document_id,
            provider="deterministic",
            model_version="deterministic-regex-table-v1",
            prompt_version="n/a",
            fields=fields,
            buyer_contact_emails=emails,
            buyer_contact_names=contact_names,
            amendment_target_ref=amendment_ref,
        )

    def _build_field(
        self,
        field_name: str,
        candidates: list[tuple[str, str]],
        doc_ir: DocumentIR,
        normalizer,
    ) -> ExtractedField:
        if not candidates:
            return ExtractedField(field_name=field_name, value=None, confidence=0.0)

        primary_val, primary_quote = candidates[0]
        alts = [c[0] for c in candidates[1:]]
        page_num, bbox = _locate_quote_in_ir(doc_ir, primary_quote)
        conf = 0.92 if not alts else 0.58
        if doc_ir.avg_ocr_confidence is not None:
            conf = round(min(conf, max(0.35, doc_ir.avg_ocr_confidence)), 4)

        return ExtractedField(
            field_name=field_name,
            value=primary_val,
            normalized_value=normalizer(primary_val),
            source_quote=primary_quote[:220],
            page_number=page_num,
            bbox=bbox,
            confidence=conf,
            alternatives=alts,
        )


class OpenAIExtractor:
    """Optional OpenAI structured output extractor (used when LLM_PROVIDER=openai)."""

    def __init__(self, config: PipelineConfig):
        self.config = config

    def extract(self, doc_ir: DocumentIR) -> RawExtraction:
        from openai import OpenAI

        client = OpenAI(api_key=self.config.openai_api_key, timeout=self.config.timeout_seconds)
        prompt = (
            "Extract the 8 order form fields from the document text below. "
            "For each field, return JSON with keys: value, source_quote (exact verbatim quote), "
            "confidence (0-1), alternatives (list of conflicting values if any). "
            f"Fields: {', '.join(CORE_FIELDS)}. Also include buyer_contact_emails, "
            "buyer_contact_names, and amendment_target_ref.\n\n"
            f"DOCUMENT:\n{doc_ir.full_text[:12000]}"
        )
        resp = client.chat.completions.create(
            model=self.config.openai_model,
            temperature=0,
            response_format={"type": "json_object"},
            messages=[{"role": "user", "content": prompt}],
        )
        data = json.loads(resp.choices[0].message.content or "{}")
        return _json_to_raw_extraction(
            data, doc_ir, provider="openai", model=self.config.openai_model, prompt_version=self.config.prompt_version
        )


class GeminiExtractor:
    """Optional Google Gemini structured output extractor (used when LLM_PROVIDER=gemini)."""

    def __init__(self, config: PipelineConfig):
        self.config = config

    def extract(self, doc_ir: DocumentIR) -> RawExtraction:
        from google import genai

        client = genai.Client(api_key=self.config.gemini_api_key)
        prompt = (
            "Return valid JSON only. Extract the 8 order form fields: "
            f"{', '.join(CORE_FIELDS)}. Each field must be an object with "
            "{value, source_quote, confidence, alternatives}. "
            "Also include buyer_contact_emails, buyer_contact_names, amendment_target_ref.\n\n"
            f"DOCUMENT:\n{doc_ir.full_text[:12000]}"
        )
        resp = client.models.generate_content(
            model=self.config.gemini_model,
            contents=prompt,
            config={"response_mime_type": "application/json", "temperature": 0.0},
        )
        data = json.loads(resp.text or "{}")
        return _json_to_raw_extraction(
            data, doc_ir, provider="gemini", model=self.config.gemini_model, prompt_version=self.config.prompt_version
        )


def _json_to_raw_extraction(
    data: dict, doc_ir: DocumentIR, provider: str, model: str, prompt_version: str
) -> RawExtraction:
    fields: dict[str, ExtractedField] = {}
    for fname in CORE_FIELDS:
        item = data.get(fname) or {}
        val = item.get("value")
        quote = item.get("source_quote")
        page_num, bbox = _locate_quote_in_ir(doc_ir, quote)
        norm = val
        if fname == "contract_value" and val is not None:
            norm = _normalize_amount(str(val))
        elif fname == "currency" and val is not None:
            norm = _normalize_currency(str(val))
        elif fname == "start_date" and val is not None:
            norm = _normalize_date(str(val))
        elif fname == "term_length" and val is not None:
            norm = _normalize_term_months(str(val))
        fields[fname] = ExtractedField(
            field_name=fname,
            value=str(val) if val is not None else None,
            normalized_value=norm,
            source_quote=quote,
            page_number=page_num,
            bbox=bbox,
            confidence=float(item.get("confidence", 0.0)),
            alternatives=[str(a) for a in (item.get("alternatives") or [])],
        )
    return RawExtraction(
        document_id=doc_ir.document_id,
        provider=provider,
        model_version=model,
        prompt_version=prompt_version,
        fields=fields,
        buyer_contact_emails=data.get("buyer_contact_emails") or [],
        buyer_contact_names=data.get("buyer_contact_names") or [],
        amendment_target_ref=data.get("amendment_target_ref"),
    )


def get_extractor(config: PipelineConfig) -> ExtractionProvider:
    """Factory returning configured LLM extractor or deterministic fallback."""
    if config.llm_provider == "openai" and config.openai_api_key:
        return OpenAIExtractor(config)
    if config.llm_provider == "gemini" and config.gemini_api_key:
        return GeminiExtractor(config)
    if config.llm_provider in {"openai", "gemini"}:
        logger.warning(
            "LLM_PROVIDER=%s requested without API key; falling back to deterministic extractor.",
            config.llm_provider,
        )
    return DeterministicExtractor()

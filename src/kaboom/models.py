"""Pydantic v2 data models for all 15 stages of the Kaboom architecture."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Stage 1 & 2 & 3 & 4: Ingestion, Routing, Content Extraction, Common IR
# ---------------------------------------------------------------------------


class DocumentFormat(str, Enum):
    PDF = "pdf"
    DOCX = "docx"
    IMAGE = "image"
    UNKNOWN = "unknown"


class PageParserType(str, Enum):
    PYMUPDF = "pymupdf"
    PDFPLUMBER = "pdfplumber"
    PYTHON_DOCX = "python_docx"
    RAPIDOCR = "rapidocr"
    FALLBACK = "fallback"


class BoundingBox(BaseModel):
    x0: float
    y0: float
    x1: float
    y1: float


class TextBlock(BaseModel):
    block_id: str
    page_number: int
    text: str
    bbox: BoundingBox | None = None
    ocr_confidence: float | None = None
    source: PageParserType = PageParserType.PYMUPDF


class TableCell(BaseModel):
    row: int
    col: int
    text: str
    row_span: int = 1
    col_span: int = 1
    is_header: bool = False
    is_merged: bool = False


class TableBlock(BaseModel):
    table_id: str
    page_number: int
    rows: list[list[str]]
    cells: list[TableCell] = Field(default_factory=list)
    bbox: BoundingBox | None = None
    has_merged_cells: bool = False


class PageIR(BaseModel):
    page_number: int
    parser_used: PageParserType
    is_scanned: bool = False
    raw_text: str = ""
    text_blocks: list[TextBlock] = Field(default_factory=list)
    tables: list[TableBlock] = Field(default_factory=list)
    ocr_confidence: float | None = None
    width: float | None = None
    height: float | None = None


class IngestedDocument(BaseModel):
    document_id: str
    file_path: str
    file_name: str
    mime_type: str
    doc_format: DocumentFormat
    sha256: str
    size_bytes: int
    ingested_at: str = Field(default_factory=utc_now_iso)


class DocumentIR(BaseModel):
    document_id: str
    sha256: str
    file_name: str
    doc_format: DocumentFormat
    pages: list[PageIR] = Field(default_factory=list)
    full_text: str = ""
    avg_ocr_confidence: float | None = None
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Stage 5: Document Classification
# ---------------------------------------------------------------------------


class DocumentClass(str, Enum):
    SIGNED_ORDER_FORM = "SIGNED_ORDER_FORM"
    AMENDMENT = "AMENDMENT"
    DRAFT_UNSIGNED = "DRAFT_UNSIGNED"
    MEMO_NON_CONTRACT = "MEMO_NON_CONTRACT"
    UNKNOWN = "UNKNOWN"


class ClassificationRoute(str, Enum):
    EXTRACT = "EXTRACT"
    UNCERTAIN_REVIEW = "UNCERTAIN_REVIEW"
    REJECT = "REJECT"


class ClassificationDecision(BaseModel):
    doc_class: DocumentClass
    route: ClassificationRoute
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str
    evidence_quotes: list[str] = Field(default_factory=list)
    policy_checks: dict[str, bool] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Stage 6: Field Extraction (8 Core Terms)
# ---------------------------------------------------------------------------

CORE_FIELDS: tuple[str, ...] = (
    "buyer_party",
    "seller_party",
    "contract_value",
    "currency",
    "start_date",
    "term_length",
    "renewal_clause",
    "payment_terms",
)


class ExtractedField(BaseModel):
    field_name: str
    value: str | None = None
    normalized_value: str | float | int | None = None
    source_quote: str | None = None
    page_number: int | None = None
    bbox: BoundingBox | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    alternatives: list[str] = Field(default_factory=list)


class RawExtraction(BaseModel):
    document_id: str
    provider: str
    model_version: str
    prompt_version: str
    fields: dict[str, ExtractedField] = Field(default_factory=dict)
    buyer_contact_emails: list[str] = Field(default_factory=list)
    buyer_contact_names: list[str] = Field(default_factory=list)
    amendment_target_ref: str | None = None
    extracted_at: str = Field(default_factory=utc_now_iso)


# ---------------------------------------------------------------------------
# Stage 7: Field-Level Verification & Field Evidence Ledger
# ---------------------------------------------------------------------------


class VerificationStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    MISSING = "MISSING"
    CONFLICT = "CONFLICT"
    REVIEW = "REVIEW"


class FieldLedgerEntry(BaseModel):
    field_name: str
    extracted_value: str | None = None
    normalized_value: str | float | int | None = None
    exact_quote: str | None = None
    page_number: int | None = None
    bbox: BoundingBox | None = None
    verifier_result: str
    reason: str
    confidence: float = Field(ge=0.0, le=1.0)
    status: VerificationStatus
    alternatives: list[str] = Field(default_factory=list)
    human_corrected: bool = False
    original_value: str | None = None


class FieldVerificationResult(BaseModel):
    document_id: str
    ledger: dict[str, FieldLedgerEntry] = Field(default_factory=dict)
    passed_fields: list[str] = Field(default_factory=list)
    flagged_fields: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Stage 8A, 8B, 9, 10: CRM Reference Data, Candidate Gen, Rank & Disambiguate
# ---------------------------------------------------------------------------


class AccountRecord(BaseModel):
    account_id: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    domain: str = ""
    tier: str = ""
    owner: str = ""
    notes: str = ""


class ContactRecord(BaseModel):
    contact_id: str
    account_id: str
    name: str
    email: str = ""
    title: str = ""


class AccountCandidate(BaseModel):
    account_id: str
    account_name: str
    domain: str
    score: float
    name_score: float
    domain_match: bool = False
    contact_match: bool = False
    matched_signals: list[str] = Field(default_factory=list)
    is_duplicate_name_group: bool = False


class AccountLinkStatus(str, Enum):
    LINKED = "LINKED"
    AMBIGUOUS = "AMBIGUOUS"
    UNMATCHED = "UNMATCHED"


class AccountLinkDecision(BaseModel):
    status: AccountLinkStatus
    account_id: str | None = None
    account_name: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str
    candidates: list[AccountCandidate] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    human_selected: bool = False


# ---------------------------------------------------------------------------
# Stage 11: Human-in-the-Loop Review Queue & Controlled Resume
# ---------------------------------------------------------------------------


class ReviewReason(str, Enum):
    UNCERTAIN_CLASSIFICATION = "UNCERTAIN_CLASSIFICATION"
    FLAGGED_FIELD = "FLAGGED_FIELD"
    AMBIGUOUS_ACCOUNT = "AMBIGUOUS_ACCOUNT"
    UNMATCHED_ACCOUNT = "UNMATCHED_ACCOUNT"


class HumanActionType(str, Enum):
    APPROVE = "APPROVE"
    CORRECT_VALUE = "CORRECT_VALUE"
    CHOOSE_ACCOUNT = "CHOOSE_ACCOUNT"
    MARK_NEW_COMPANY = "MARK_NEW_COMPANY"
    REJECT_DOCUMENT = "REJECT_DOCUMENT"
    REQUEST_MORE_EVIDENCE = "REQUEST_MORE_EVIDENCE"


class ReviewTask(BaseModel):
    task_id: str
    document_id: str
    file_name: str
    reason: ReviewReason
    details: str
    target_field: str | None = None
    source_page: int | None = None
    highlighted_evidence: str | None = None
    alternatives: list[Any] = Field(default_factory=list)
    status: str = "OPEN"  # OPEN | RESOLVED | REJECTED
    created_at: str = Field(default_factory=utc_now_iso)


class HumanAction(BaseModel):
    action_id: str
    task_id: str
    document_id: str
    action_type: HumanActionType
    reviewer: str
    reason: str
    target_field: str | None = None
    before_value: Any = None
    after_value: Any = None
    timestamp: str = Field(default_factory=utc_now_iso)


# ---------------------------------------------------------------------------
# Stage 12: Contract Report / Output + Stretch Goal Amendment Impact
# ---------------------------------------------------------------------------


class DocumentStatus(str, Enum):
    PROCESSED = "PROCESSED"
    PARTIAL_NEEDS_REVIEW = "PARTIAL_NEEDS_REVIEW"
    HOLD_UNCERTAIN_CLASS = "HOLD_UNCERTAIN_CLASS"
    REJECTED_NON_CONTRACT = "REJECTED_NON_CONTRACT"
    FAILED = "FAILED"


class AmendmentImpact(BaseModel):
    prior_contract_id: str | None = None
    prior_value: float | None = None
    new_value: float | None = None
    delta_value: float | None = None
    currency: str | None = None
    summary: str


class ContractReport(BaseModel):
    document_id: str
    file_name: str
    sha256: str
    version: int = 1
    document_status: DocumentStatus
    classification: ClassificationDecision
    terms: dict[str, FieldLedgerEntry] = Field(default_factory=dict)
    flagged_fields: list[str] = Field(default_factory=list)
    account_link: AccountLinkDecision | None = None
    two_line_summary: str
    evidence_references: list[str] = Field(default_factory=list)
    review_tasks: list[ReviewTask] = Field(default_factory=list)
    amendment_impact: AmendmentImpact | None = None
    audit_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)


# ---------------------------------------------------------------------------
# Stage 14: Evaluation Models
# ---------------------------------------------------------------------------


class GoldCase(BaseModel):
    case_id: str
    file_path: str
    description: str
    expected_doc_class: DocumentClass
    expected_route: ClassificationRoute
    expected_terms: dict[str, str | None] = Field(default_factory=dict)
    expected_flagged_fields: list[str] = Field(default_factory=list)
    expected_account_status: AccountLinkStatus | None = None
    expected_account_id: str | None = None
    expected_amendment_delta: float | None = None


class EvalCaseResult(BaseModel):
    case_id: str
    passed: bool
    classification_correct: bool
    field_accuracy: float
    evidence_support_rate: float
    verifier_precision: float
    verifier_recall: float
    account_link_correct: bool
    false_acceptance_count: int
    false_link: bool
    avg_ocr_confidence: float | None = None
    notes: list[str] = Field(default_factory=list)


class EvalSummary(BaseModel):
    total_cases: int
    cases_passed: int
    classification_accuracy: float
    avg_field_accuracy: float
    avg_evidence_support_rate: float
    verifier_precision: float
    verifier_recall: float
    account_link_accuracy: float
    ambiguity_handling_accuracy: float
    false_acceptance_rate: float
    false_link_rate: float
    case_results: list[EvalCaseResult] = Field(default_factory=list)

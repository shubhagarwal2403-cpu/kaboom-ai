"""End-to-end Pipeline Orchestrator (Stages 1-13 + Stretch Goal Amendment Handling)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from kaboom.classifier import classify_document
from kaboom.config import PipelineConfig
from kaboom.crm import CRMIndex
from kaboom.extraction_ir import build_document_ir
from kaboom.extractor import get_extractor
from kaboom.ingestion import ingest_document, route_document_pages
from kaboom.models import (
    AccountLinkDecision,
    AccountLinkStatus,
    AmendmentImpact,
    ClassificationRoute,
    ContractReport,
    DocumentClass,
    DocumentStatus,
    VerificationStatus,
)
from kaboom.ops import get_logger, retry_with_limit, run_with_timeout
from kaboom.review import create_review_tasks
from kaboom.storage import AuditStore
from kaboom.verifier import verify_extraction


def _build_two_line_summary(
    doc_class: DocumentClass,
    doc_status: DocumentStatus,
    terms: dict,
    account_link: AccountLinkDecision | None,
    flagged_fields: list[str],
    amendment_impact: AmendmentImpact | None = None,
) -> str:
    """Generate a concise, grounded 2-line summary of why the document matters."""
    if doc_status == DocumentStatus.REJECTED_NON_CONTRACT:
        return (
            f"Non-contract / unsigned document ({doc_class.value}); excluded from executed contracts.\n"
            f"Action: No CRM updates applied; archived with source evidence."
        )
    if doc_status == DocumentStatus.HOLD_UNCERTAIN_CLASS:
        return (
            f"Uncertain document classification ({doc_class.value}); held for human verification.\n"
            f"Action: Review classification evidence before extracting commercial terms."
        )

    buyer = terms.get("buyer_party")
    buyer_str = buyer.extracted_value if buyer and buyer.extracted_value else "Unknown Buyer"
    val = terms.get("contract_value")
    curr = terms.get("currency")
    curr_str = curr.normalized_value if curr and curr.normalized_value else ""
    val_str = (
        f"{curr_str} {val.normalized_value:,.2f}".strip()
        if val and isinstance(val.normalized_value, (int, float))
        else "Value Flagged"
    )
    term = terms.get("term_length")
    term_str = f"{term.normalized_value}mo" if term and term.normalized_value else "Term ?"

    renewal = terms.get("renewal_clause")
    renewal_note = renewal.extracted_value if renewal and renewal.extracted_value else "Renewal terms flagged"

    # Compute renewal countdown if start_date and term_length are both verified
    countdown = ""
    start = terms.get("start_date")
    if (
        start
        and start.status == VerificationStatus.PASS
        and isinstance(start.normalized_value, str)
        and term
        and isinstance(term.normalized_value, int)
    ):
        try:
            start_dt = datetime.strptime(start.normalized_value, "%Y-%m-%d")
            end_dt = start_dt + timedelta(days=30 * term.normalized_value)
            days_left = (end_dt - datetime.now()).days
            countdown = f" (~{days_left}d to term end)"
        except ValueError:
            pass

    if amendment_impact is not None and amendment_impact.delta_value is not None:
        sign = "+" if amendment_impact.delta_value >= 0 else ""
        line1 = (
            f"Amendment for {buyer_str}: {val_str} "
            f"(delta {sign}{amendment_impact.delta_value:,.2f} {amendment_impact.currency or ''})."
        )
    else:
        line1 = f"{buyer_str}: {val_str} / {term_str}{countdown} — {renewal_note[:70]}."

    acct_str = (
        f"{account_link.status.value} ({account_link.account_id})"
        if account_link and account_link.account_id
        else (account_link.status.value if account_link else "N/A")
    )
    flag_str = ", ".join(flagged_fields) if flagged_fields else "None"
    line2 = f"Account: {acct_str} | Status: {doc_status.value} | Flagged: {flag_str}."
    return f"{line1}\n{line2}"


class OrderFormPipeline:
    """Runs Stages 1-13 with idempotency, retries, timeouts, and partial-failure survival."""

    def __init__(
        self,
        config: PipelineConfig,
        crm: CRMIndex,
        store: AuditStore,
    ):
        self.config = config
        self.crm = crm
        self.store = store
        self.logger = get_logger(__name__, level=config.log_level)
        self.extractor = get_extractor(config)

    def process_file(self, file_path: str | Path, force: bool = False) -> ContractReport:
        """Process a single order form / contract document end-to-end."""
        ingested = ingest_document(file_path)
        self.store.save_ingested(ingested)

        # Idempotency check (Stage 15)
        if not force:
            cached = self.store.get_latest_report_by_sha256(ingested.sha256)
            if cached is not None:
                self.logger.info("Idempotent hit for %s (%s)", ingested.file_name, ingested.document_id)
                return cached

        # Stage 2 & 3 & 4: Routing & Common Document IR
        routing = route_document_pages(ingested)

        @retry_with_limit(max_retries=self.config.max_retries)
        def _extract_ir():
            return run_with_timeout(
                build_document_ir, self.config.timeout_seconds, ingested, routing
            )

        doc_ir = _extract_ir()
        self.store.save_ir(doc_ir)

        # Stage 5: Document Classification
        classification = classify_document(doc_ir)
        evidence_refs: list[str] = [
            f"classification:{q}" for q in classification.evidence_quotes
        ]

        if classification.route == ClassificationRoute.REJECT:
            summary = _build_two_line_summary(
                classification.doc_class,
                DocumentStatus.REJECTED_NON_CONTRACT,
                {},
                None,
                [],
            )
            report = ContractReport(
                document_id=ingested.document_id,
                file_name=ingested.file_name,
                sha256=ingested.sha256,
                document_status=DocumentStatus.REJECTED_NON_CONTRACT,
                classification=classification,
                two_line_summary=summary,
                evidence_references=evidence_refs,
                audit_metadata={
                    "doc_format": ingested.doc_format.value,
                    "avg_ocr_confidence": doc_ir.avg_ocr_confidence,
                },
            )
            self.store.save_report(report)
            return report

        if classification.route == ClassificationRoute.UNCERTAIN_REVIEW:
            tasks = create_review_tasks(
                ingested.document_id, ingested.file_name, classification, {}, None
            )
            self.store.save_review_tasks(tasks)
            summary = _build_two_line_summary(
                classification.doc_class,
                DocumentStatus.HOLD_UNCERTAIN_CLASS,
                {},
                None,
                [],
            )
            report = ContractReport(
                document_id=ingested.document_id,
                file_name=ingested.file_name,
                sha256=ingested.sha256,
                document_status=DocumentStatus.HOLD_UNCERTAIN_CLASS,
                classification=classification,
                two_line_summary=summary,
                evidence_references=evidence_refs,
                review_tasks=tasks,
                audit_metadata={
                    "doc_format": ingested.doc_format.value,
                    "avg_ocr_confidence": doc_ir.avg_ocr_confidence,
                },
            )
            self.store.save_report(report)
            return report

        # Stage 6: Field Extraction (with retry + timeout)
        @retry_with_limit(max_retries=self.config.max_retries)
        def _extract_fields():
            return run_with_timeout(
                self.extractor.extract, self.config.timeout_seconds, doc_ir
            )

        raw_extraction = _extract_fields()
        self.store.save_raw_extraction(raw_extraction)

        # Stage 7: Field-Level Verification & Evidence Ledger
        verification = verify_extraction(
            raw_extraction,
            doc_ir,
            confidence_threshold=max(0.65, self.config.ocr_confidence_threshold),
        )
        for fname, entry in verification.ledger.items():
            if entry.exact_quote:
                evidence_refs.append(f"{fname}@p{entry.page_number or 1}: {entry.exact_quote[:100]}")

        # Stage 9 & 10: CRM Candidate Generation & Disambiguation
        buyer_entry = verification.ledger.get("buyer_party")
        buyer_name = buyer_entry.extracted_value if buyer_entry else None
        account_link = self.crm.resolve_account(
            buyer_name=buyer_name,
            contact_emails=raw_extraction.buyer_contact_emails,
            contact_names=raw_extraction.buyer_contact_names,
            threshold=self.config.account_link_threshold,
            margin=self.config.account_link_margin,
        )

        # Stretch Goal: Amendment impact calculation
        amendment_impact: AmendmentImpact | None = None
        if (
            classification.doc_class == DocumentClass.AMENDMENT
            and account_link.status == AccountLinkStatus.LINKED
            and account_link.account_id
        ):
            prior = self.store.find_prior_contract_for_account(
                account_link.account_id, exclude_doc_id=ingested.document_id
            )
            new_val_entry = verification.ledger.get("contract_value")
            curr_entry = verification.ledger.get("currency")
            new_val = (
                float(new_val_entry.normalized_value)
                if new_val_entry and isinstance(new_val_entry.normalized_value, (int, float))
                else None
            )
            prior_val = None
            if prior and "contract_value" in prior.terms:
                pv = prior.terms["contract_value"].normalized_value
                if isinstance(pv, (int, float)):
                    prior_val = float(pv)
            delta = (new_val - prior_val) if (new_val is not None and prior_val is not None) else None
            curr_code = str(curr_entry.normalized_value) if curr_entry and curr_entry.normalized_value else None
            amendment_impact = AmendmentImpact(
                prior_contract_id=prior.document_id if prior else None,
                prior_value=prior_val,
                new_value=new_val,
                delta_value=delta,
                currency=curr_code,
                summary=(
                    f"Amends {prior.file_name if prior else 'prior contract'}: "
                    f"{prior_val} -> {new_val} (delta {delta:+.2f})"
                    if delta is not None
                    else "Amendment linked to account; prior contract value unavailable for delta."
                ),
            )

        # Stage 11: Create HITL Review Tasks if needed
        tasks = create_review_tasks(
            ingested.document_id,
            ingested.file_name,
            classification,
            verification.ledger,
            account_link,
        )
        if tasks:
            self.store.save_review_tasks(tasks)

        doc_status = (
            DocumentStatus.PARTIAL_NEEDS_REVIEW
            if (verification.flagged_fields or tasks)
            else DocumentStatus.PROCESSED
        )

        summary = _build_two_line_summary(
            classification.doc_class,
            doc_status,
            verification.ledger,
            account_link,
            verification.flagged_fields,
            amendment_impact=amendment_impact,
        )

        report = ContractReport(
            document_id=ingested.document_id,
            file_name=ingested.file_name,
            sha256=ingested.sha256,
            document_status=doc_status,
            classification=classification,
            terms=verification.ledger,
            flagged_fields=verification.flagged_fields,
            account_link=account_link,
            two_line_summary=summary,
            evidence_references=evidence_refs,
            review_tasks=tasks,
            amendment_impact=amendment_impact,
            audit_metadata={
                "provider": raw_extraction.provider,
                "model_version": raw_extraction.model_version,
                "prompt_version": raw_extraction.prompt_version,
                "doc_format": ingested.doc_format.value,
                "avg_ocr_confidence": doc_ir.avg_ocr_confidence,
                "warnings": doc_ir.warnings,
            },
        )
        self.store.save_report(report)
        return report

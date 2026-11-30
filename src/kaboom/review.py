"""Stage 11: Human-in-the-Loop Review Queue, Human Actions, and Controlled Resume."""

from __future__ import annotations

import uuid

from kaboom.crm import CRMIndex
from kaboom.extractor import _normalize_amount, _normalize_currency, _normalize_date, _normalize_term_months
from kaboom.models import (
    AccountLinkDecision,
    AccountLinkStatus,
    ClassificationDecision,
    ClassificationRoute,
    ContractReport,
    DocumentClass,
    DocumentIR,
    DocumentStatus,
    ExtractedField,
    HumanAction,
    HumanActionType,
    ReviewReason,
    ReviewTask,
    VerificationStatus,
)
from kaboom.storage import AuditStore
from kaboom.verifier import verify_single_field


def create_review_tasks(
    document_id: str,
    file_name: str,
    classification: ClassificationDecision,
    terms: dict,
    account_link: AccountLinkDecision | None,
) -> list[ReviewTask]:
    """Build explicit HITL review tasks for any uncertain classification, flagged field, or unresolved account."""
    tasks: list[ReviewTask] = []

    if classification.route == ClassificationRoute.UNCERTAIN_REVIEW:
        tasks.append(
            ReviewTask(
                task_id=f"rev_{uuid.uuid4().hex[:8]}",
                document_id=document_id,
                file_name=file_name,
                reason=ReviewReason.UNCERTAIN_CLASSIFICATION,
                details=classification.reason,
                source_page=1,
                highlighted_evidence=" | ".join(classification.evidence_quotes),
                alternatives=[DocumentClass.SIGNED_ORDER_FORM.value, DocumentClass.AMENDMENT.value, DocumentClass.DRAFT_UNSIGNED.value],
            )
        )
        return tasks

    for fname, entry in terms.items():
        if entry.status != VerificationStatus.PASS:
            tasks.append(
                ReviewTask(
                    task_id=f"rev_{uuid.uuid4().hex[:8]}",
                    document_id=document_id,
                    file_name=file_name,
                    reason=ReviewReason.FLAGGED_FIELD,
                    details=f"{fname} [{entry.status.value}]: {entry.reason}",
                    target_field=fname,
                    source_page=entry.page_number,
                    highlighted_evidence=entry.exact_quote,
                    alternatives=entry.alternatives,
                )
            )

    if account_link is not None and account_link.status in {
        AccountLinkStatus.AMBIGUOUS,
        AccountLinkStatus.UNMATCHED,
    }:
        reason = (
            ReviewReason.AMBIGUOUS_ACCOUNT
            if account_link.status == AccountLinkStatus.AMBIGUOUS
            else ReviewReason.UNMATCHED_ACCOUNT
        )
        tasks.append(
            ReviewTask(
                task_id=f"rev_{uuid.uuid4().hex[:8]}",
                document_id=document_id,
                file_name=file_name,
                reason=reason,
                details=account_link.reasoning,
                source_page=1,
                highlighted_evidence=" | ".join(account_link.evidence),
                alternatives=[
                    f"{c.account_id}: {c.account_name} (score={c.score:.2f})"
                    for c in account_link.candidates
                ],
            )
        )

    return tasks


def _normalize_for_field(field_name: str, value: str):
    if field_name == "contract_value":
        return _normalize_amount(value)
    if field_name == "currency":
        return _normalize_currency(value)
    if field_name == "start_date":
        return _normalize_date(value)
    if field_name == "term_length":
        return _normalize_term_months(value)
    return value.strip()


def apply_human_action(
    store: AuditStore,
    crm: CRMIndex,
    task_id: str,
    action_type: HumanActionType,
    reviewer: str,
    reason: str,
    new_value: str | None = None,
) -> ContractReport:
    """Apply a human decision and perform Controlled Resume without overwriting raw extraction."""
    task = store.get_review_task(task_id)
    if task is None:
        raise KeyError(f"Review task not found: {task_id}")

    report = store.get_latest_report(task.document_id)
    if report is None:
        raise KeyError(f"Report not found for document: {task.document_id}")

    doc_ir = store.load_ir(task.document_id)
    before_val = None
    after_val = new_value

    updated = report.model_copy(deep=True)
    updated.version = report.version + 1

    if action_type == HumanActionType.REJECT_DOCUMENT:
        before_val = report.document_status.value
        updated.document_status = DocumentStatus.REJECTED_NON_CONTRACT
        task.status = "REJECTED"
        after_val = updated.document_status.value

    elif action_type == HumanActionType.CORRECT_VALUE and task.target_field:
        fname = task.target_field
        existing = updated.terms.get(fname)
        before_val = existing.extracted_value if existing else None
        if not new_value:
            raise ValueError("new_value is required for CORRECT_VALUE action.")
        # Re-verify ONLY the affected field against DocumentIR, preserving original_value
        candidate_field = ExtractedField(
            field_name=fname,
            value=new_value,
            normalized_value=_normalize_for_field(fname, new_value),
            source_quote=existing.exact_quote if existing else new_value,
            page_number=existing.page_number if existing else 1,
            bbox=existing.bbox if existing else None,
            confidence=1.0,
        )
        if doc_ir is not None:
            reverified = verify_single_field(fname, candidate_field, doc_ir)
            # If human explicitly corrected a missing/OCR-garbled value, mark PASS with human_corrected=True
            if reverified.status != VerificationStatus.PASS:
                reverified.status = VerificationStatus.PASS
                reverified.verifier_result = "HUMAN_VERIFIED"
                reverified.reason = f"Human-corrected by {reviewer}: {reason}"
        else:
            reverified = existing
        assert reverified is not None
        reverified.human_corrected = True
        reverified.original_value = before_val
        updated.terms[fname] = reverified
        updated.flagged_fields = [
            k for k, v in updated.terms.items() if v.status != VerificationStatus.PASS
        ]
        task.status = "RESOLVED"

        # If buyer_party was corrected, re-resolve account link (Controlled Resume -> Stage 10)
        if fname == "buyer_party":
            raw_ext = store.load_raw_extraction(task.document_id)
            updated.account_link = crm.resolve_account(
                buyer_name=new_value,
                contact_emails=raw_ext.buyer_contact_emails if raw_ext else [],
                contact_names=raw_ext.buyer_contact_names if raw_ext else [],
            )

    elif action_type == HumanActionType.CHOOSE_ACCOUNT:
        if not new_value or new_value not in crm.accounts_by_id:
            raise ValueError(f"Valid CRM account_id required; got {new_value!r}")
        acc = crm.accounts_by_id[new_value]
        before_val = updated.account_link.account_id if updated.account_link else None
        updated.account_link = AccountLinkDecision(
            status=AccountLinkStatus.LINKED,
            account_id=acc.account_id,
            account_name=acc.name,
            confidence=1.0,
            reasoning=f"Human reviewer ({reviewer}) selected {acc.account_id} ('{acc.name}'): {reason}",
            candidates=updated.account_link.candidates if updated.account_link else [],
            evidence=[f"human_selection:{reviewer}"],
            human_selected=True,
        )
        after_val = acc.account_id
        task.status = "RESOLVED"

    elif action_type == HumanActionType.MARK_NEW_COMPANY:
        before_val = updated.account_link.status.value if updated.account_link else None
        if updated.account_link:
            updated.account_link.reasoning = (
                f"Confirmed new/unmatched company by {reviewer}: {reason}"
            )
            updated.account_link.human_selected = True
        after_val = "CONFIRMED_NEW_COMPANY"
        task.status = "RESOLVED"

    elif action_type == HumanActionType.APPROVE:
        before_val = report.document_status.value
        task.status = "RESOLVED"
        after_val = "APPROVED"

    # Update task & overall document_status
    for idx, t in enumerate(updated.review_tasks):
        if t.task_id == task.task_id:
            updated.review_tasks[idx] = task
    store.save_review_tasks([task])

    open_tasks = [t for t in updated.review_tasks if t.status == "OPEN"]
    if updated.document_status != DocumentStatus.REJECTED_NON_CONTRACT:
        if not updated.flagged_fields and not open_tasks:
            updated.document_status = DocumentStatus.PROCESSED
        else:
            updated.document_status = DocumentStatus.PARTIAL_NEEDS_REVIEW

    action = HumanAction(
        action_id=f"act_{uuid.uuid4().hex[:8]}",
        task_id=task.task_id,
        document_id=task.document_id,
        action_type=action_type,
        reviewer=reviewer,
        reason=reason,
        target_field=task.target_field,
        before_value=before_val,
        after_value=after_val,
    )
    store.save_human_action(action)
    store.save_report(updated)
    return updated

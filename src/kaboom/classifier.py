"""Stage 5: Evidence-based Document Classifier & Policy Checks."""

from __future__ import annotations

import re

from kaboom.models import (
    ClassificationDecision,
    ClassificationRoute,
    DocumentClass,
    DocumentIR,
)


def _find_evidence(text: str, patterns: list[str]) -> list[str]:
    """Return matching lines/snippets from text for any regex pattern."""
    quotes: list[str] = []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for line in lines:
        for pat in patterns:
            if re.search(pat, line, re.IGNORECASE):
                if line not in quotes:
                    quotes.append(line[:180])
                break
        if len(quotes) >= 5:
            break
    return quotes


def classify_document(doc_ir: DocumentIR) -> ClassificationDecision:
    """Classify document into order form / amendment / draft / memo / unknown with evidence."""
    text = doc_ir.full_text or ""

    draft_patterns = [
        r"\bDRAFT\b",
        r"\bUNSIGNED\b",
        r"for\s+discussion\s+only",
        r"not\s+for\s+execution",
        r"signature\s+pending",
        r"\[\s*pending\s+signature\s*\]",
    ]
    memo_patterns = [
        r"\binternal\s+memo\b",
        r"\bmemorandum\b",
        r"\bmeeting\s+notes\b",
        r"\bcall\s+transcript\b",
        r"\bquarterly\s+business\s+review\b",
        r"^to:\s.*from:\s",
    ]
    amendment_patterns = [
        r"\bamendment\b",
        r"\baddendum\b",
        r"amends\s+order\s+form",
        r"contract\s+modification",
    ]
    order_form_patterns = [
        r"\border\s+form\b",
        r"\bsubscription\s+agreement\b",
        r"\bservice\s+order\b",
        r"\bcommercial\s+terms\b",
        r"\bmaster\s+services\s+order\b",
    ]
    signature_patterns = [
        r"/s/\s*[A-Za-z]",
        r"authorized\s+signature",
        r"signed\s+by\s*:",
        r"executed\s+by\s*:",
        r"buyer\s+signature\s*:\s*\S+",
        r"customer\s+signature\s*:\s*\S+",
        r"accepted\s+and\s+agreed",
        r"docusign\s+envelope\s+id",
    ]
    commercial_patterns = [
        r"(\$|USD|EUR|GBP|CAD)\s*[\d,]+",
        r"\bnet\s+\d+\b",
        r"\b(12|24|36)\s*months?\b",
        r"auto[-\s]?renew",
    ]

    draft_quotes = _find_evidence(text, draft_patterns)
    memo_quotes = _find_evidence(text, memo_patterns)
    amendment_quotes = _find_evidence(text, amendment_patterns)
    order_quotes = _find_evidence(text, order_form_patterns)
    sig_quotes = _find_evidence(text, signature_patterns)
    comm_quotes = _find_evidence(text, commercial_patterns)

    policy_checks = {
        "has_order_form_markers": len(order_quotes) > 0,
        "has_amendment_markers": len(amendment_quotes) > 0,
        "has_signature_evidence": len(sig_quotes) > 0,
        "has_commercial_terms": len(comm_quotes) > 0,
        "has_draft_or_unsigned_markers": len(draft_quotes) > 0,
        "has_non_contract_markers": len(memo_quotes) > 0,
    }

    # 1. Explicit draft / unsigned -> REJECT
    if draft_quotes and not sig_quotes:
        return ClassificationDecision(
            doc_class=DocumentClass.DRAFT_UNSIGNED,
            route=ClassificationRoute.REJECT,
            confidence=0.92,
            reason="Document is marked as draft or unsigned with no execution signature.",
            evidence_quotes=draft_quotes,
            policy_checks=policy_checks,
        )

    # 2. Internal memo / non-contract -> REJECT
    if memo_quotes and not (order_quotes and sig_quotes):
        return ClassificationDecision(
            doc_class=DocumentClass.MEMO_NON_CONTRACT,
            route=ClassificationRoute.REJECT,
            confidence=0.90,
            reason="Document appears to be an internal memo or meeting note, not a signed contract.",
            evidence_quotes=memo_quotes,
            policy_checks=policy_checks,
        )

    # 3. Draft markers AND signature markers -> UNCERTAIN_REVIEW (conflicting signals!)
    if draft_quotes and sig_quotes:
        return ClassificationDecision(
            doc_class=DocumentClass.UNKNOWN,
            route=ClassificationRoute.UNCERTAIN_REVIEW,
            confidence=0.45,
            reason="Conflicting signals: document contains both DRAFT/PENDING markers and signature evidence.",
            evidence_quotes=(draft_quotes + sig_quotes)[:5],
            policy_checks=policy_checks,
        )

    # 4. Signed Amendment -> EXTRACT
    if amendment_quotes and sig_quotes:
        return ClassificationDecision(
            doc_class=DocumentClass.AMENDMENT,
            route=ClassificationRoute.EXTRACT,
            confidence=0.91,
            reason="Signed contract amendment detected with execution signature.",
            evidence_quotes=(amendment_quotes + sig_quotes)[:5],
            policy_checks=policy_checks,
        )

    # 5. Signed Order Form -> EXTRACT
    if (order_quotes or comm_quotes) and sig_quotes:
        conf = 0.94 if (order_quotes and comm_quotes) else 0.84
        return ClassificationDecision(
            doc_class=DocumentClass.SIGNED_ORDER_FORM,
            route=ClassificationRoute.EXTRACT,
            confidence=conf,
            reason="Signed order form verified with commercial terms and signature evidence.",
            evidence_quotes=(order_quotes + sig_quotes)[:5],
            policy_checks=policy_checks,
        )

    # 6. Commercial / Order form markers without clear signature -> UNCERTAIN_REVIEW
    if order_quotes or comm_quotes:
        return ClassificationDecision(
            doc_class=DocumentClass.UNKNOWN,
            route=ClassificationRoute.UNCERTAIN_REVIEW,
            confidence=0.52,
            reason="Order form / commercial terms found, but execution signature could not be verified.",
            evidence_quotes=(order_quotes + comm_quotes)[:5],
            policy_checks=policy_checks,
        )

    # 7. Fallback -> UNCERTAIN_REVIEW
    return ClassificationDecision(
        doc_class=DocumentClass.UNKNOWN,
        route=ClassificationRoute.UNCERTAIN_REVIEW,
        confidence=0.25,
        reason="Insufficient evidence to classify document as an executed order form or non-contract.",
        evidence_quotes=[],
        policy_checks=policy_checks,
    )

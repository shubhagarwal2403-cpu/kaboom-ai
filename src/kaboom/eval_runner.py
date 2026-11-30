"""Stage 14: Evaluation Runner for 10-20 Gold Cases."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from kaboom.config import PipelineConfig
from kaboom.crm import CRMIndex
from kaboom.models import (
    AccountLinkStatus,
    ClassificationRoute,
    EvalCaseResult,
    EvalSummary,
    GoldCase,
    VerificationStatus,
)
from kaboom.pipeline import OrderFormPipeline
from kaboom.storage import AuditStore


def _norm_compare(a: object, b: object) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    sa = " ".join(str(a).lower().strip().split())
    sb = " ".join(str(b).lower().strip().split())
    if sa == sb:
        return True
    # Numeric equivalence (e.g. 48000.0 vs 48000)
    try:
        return abs(float(sa.replace(",", "").replace("$", "")) - float(sb.replace(",", "").replace("$", ""))) < 1e-2
    except ValueError:
        return False


def run_evaluation(
    gold_file: str | Path,
    crm_dir: str | Path,
    config: PipelineConfig | None = None,
) -> EvalSummary:
    """Run pipeline on all gold cases in an isolated temporary AuditStore and score metrics."""
    cfg = config or PipelineConfig.from_env()
    gold_path = Path(gold_file)
    raw_cases = json.loads(gold_path.read_text(encoding="utf-8"))
    cases = [GoldCase.model_validate(c) for c in raw_cases]

    crm = CRMIndex.from_csv_dir(crm_dir)

    with tempfile.TemporaryDirectory() as tmpdir:
        store = AuditStore(Path(tmpdir))
        pipeline = OrderFormPipeline(config=cfg, crm=crm, store=store)

        case_results: list[EvalCaseResult] = []
        total_tp = total_fp = total_fn = 0
        total_false_accept = 0
        total_eval_fields = 0
        total_false_links = 0
        ambiguity_total = ambiguity_correct = 0

        for case in cases:
            doc_path = (gold_path.parent.parent / case.file_path).resolve()
            report = pipeline.process_file(doc_path, force=True)
            notes: list[str] = []

            class_ok = (
                report.classification.doc_class == case.expected_doc_class
                and report.classification.route == case.expected_route
            )
            if not class_ok:
                notes.append(
                    f"Class mismatch: got {report.classification.doc_class.value}/{report.classification.route.value}, "
                    f"expected {case.expected_doc_class.value}/{case.expected_route.value}"
                )

            # Field accuracy & evidence support
            field_hits = 0
            supported_hits = 0
            expected_fields = case.expected_terms
            if expected_fields:
                for fname, exp_val in expected_fields.items():
                    entry = report.terms.get(fname)
                    actual_val = entry.normalized_value if entry and entry.normalized_value is not None else (
                        entry.extracted_value if entry else None
                    )
                    if _norm_compare(actual_val, exp_val):
                        field_hits += 1
                    else:
                        notes.append(f"Field '{fname}': got {actual_val!r}, expected {exp_val!r}")
                    if exp_val is not None and entry and entry.exact_quote:
                        supported_hits += 1
                    elif exp_val is None:
                        supported_hits += 1
                field_acc = field_hits / len(expected_fields)
                ev_rate = supported_hits / len(expected_fields)
            else:
                field_acc = 1.0 if class_ok else 0.0
                ev_rate = 1.0

            # Verifier precision / recall & false acceptance
            exp_flagged = set(case.expected_flagged_fields)
            act_flagged = set(report.flagged_fields)
            tp = len(exp_flagged & act_flagged)
            fp = len(act_flagged - exp_flagged)
            fn = len(exp_flagged - act_flagged)
            total_tp += tp
            total_fp += fp
            total_fn += fn
            v_prec = tp / (tp + fp) if (tp + fp) > 0 else 1.0
            v_rec = tp / (tp + fn) if (tp + fn) > 0 else 1.0

            false_accepts = len(
                [
                    f
                    for f in exp_flagged
                    if f in report.terms and report.terms[f].status == VerificationStatus.PASS
                ]
            )
            total_false_accept += false_accepts
            total_eval_fields += max(1, len(expected_fields))

            # Account linking & ambiguity handling
            acct_ok = True
            false_link = False
            if case.expected_account_status is not None:
                act_status = report.account_link.status if report.account_link else None
                act_id = report.account_link.account_id if report.account_link else None
                acct_ok = act_status == case.expected_account_status and (
                    case.expected_account_id is None or act_id == case.expected_account_id
                )
                if case.expected_account_status in {
                    AccountLinkStatus.AMBIGUOUS,
                    AccountLinkStatus.UNMATCHED,
                }:
                    ambiguity_total += 1
                    if acct_ok:
                        ambiguity_correct += 1
                    if act_status == AccountLinkStatus.LINKED:
                        false_link = True
                        total_false_links += 1
                elif act_status == AccountLinkStatus.LINKED and act_id != case.expected_account_id:
                    false_link = True
                    total_false_links += 1
                if not acct_ok:
                    notes.append(
                        f"Account link: got {act_status}/{act_id}, "
                        f"expected {case.expected_account_status}/{case.expected_account_id}"
                    )

            # Stretch goal amendment check
            amend_ok = True
            if case.expected_amendment_delta is not None:
                act_delta = report.amendment_impact.delta_value if report.amendment_impact else None
                amend_ok = _norm_compare(act_delta, case.expected_amendment_delta)
                if not amend_ok:
                    notes.append(
                        f"Amendment delta: got {act_delta}, expected {case.expected_amendment_delta}"
                    )

            passed = class_ok and acct_ok and amend_ok and (false_accepts == 0) and (field_acc >= 0.85 or case.expected_route != ClassificationRoute.EXTRACT)
            case_results.append(
                EvalCaseResult(
                    case_id=case.case_id,
                    passed=passed,
                    classification_correct=class_ok,
                    field_accuracy=round(field_acc, 4),
                    evidence_support_rate=round(ev_rate, 4),
                    verifier_precision=round(v_prec, 4),
                    verifier_recall=round(v_rec, 4),
                    account_link_correct=acct_ok,
                    false_acceptance_count=false_accepts,
                    false_link=false_link,
                    avg_ocr_confidence=report.audit_metadata.get("avg_ocr_confidence"),
                    notes=notes,
                )
            )

        n = max(1, len(case_results))
        overall_prec = total_tp / (total_tp + total_fp) if (total_tp + total_fp) > 0 else 1.0
        overall_rec = total_tp / (total_tp + total_fn) if (total_tp + total_fn) > 0 else 1.0

        return EvalSummary(
            total_cases=len(case_results),
            cases_passed=sum(1 for r in case_results if r.passed),
            classification_accuracy=round(sum(1 for r in case_results if r.classification_correct) / n, 4),
            avg_field_accuracy=round(sum(r.field_accuracy for r in case_results) / n, 4),
            avg_evidence_support_rate=round(sum(r.evidence_support_rate for r in case_results) / n, 4),
            verifier_precision=round(overall_prec, 4),
            verifier_recall=round(overall_rec, 4),
            account_link_accuracy=round(sum(1 for r in case_results if r.account_link_correct) / n, 4),
            ambiguity_handling_accuracy=round(ambiguity_correct / max(1, ambiguity_total), 4),
            false_acceptance_rate=round(total_false_accept / max(1, total_eval_fields), 4),
            false_link_rate=round(total_false_links / n, 4),
            case_results=case_results,
        )

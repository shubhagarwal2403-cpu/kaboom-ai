"""Unit and integration tests for the Kaboom Order Form Extraction & CRM Account Linking pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest

from kaboom.config import PipelineConfig
from kaboom.crm import CRMIndex, normalize_company_name
from kaboom.models import (
    AccountLinkStatus,
    ClassificationRoute,
    DocumentClass,
    DocumentStatus,
    HumanActionType,
    VerificationStatus,
)
from kaboom.pipeline import OrderFormPipeline
from kaboom.review import apply_human_action
from kaboom.storage import AuditStore

ROOT = Path(__file__).resolve().parent.parent
CRM_DIR = ROOT / "data" / "crm"
DOC_DIR = ROOT / "data" / "documents"


@pytest.fixture()
def pipeline_env(tmp_path: Path):
    cfg = PipelineConfig.from_env()
    cfg = PipelineConfig(
        llm_provider="deterministic",
        storage_dir=tmp_path / "storage",
        account_link_threshold=cfg.account_link_threshold,
        account_link_margin=cfg.account_link_margin,
    )
    crm = CRMIndex.from_csv_dir(CRM_DIR)
    store = AuditStore(cfg.storage_dir)
    pipeline = OrderFormPipeline(cfg, crm, store)
    return pipeline, crm, store


def test_normalize_company_name_strips_legal_suffixes():
    assert normalize_company_name("Northwind Logistics Inc.") == "northwind logistics"
    assert normalize_company_name("Vanguard Precision Manufacturing LLC") == "vanguard precision manufacturing"
    assert normalize_company_name("Meridian Retail Group Ltd.") == "meridian retail group"


def test_clean_order_form_and_idempotency(pipeline_env):
    pipeline, _, store = pipeline_env
    doc_path = DOC_DIR / "case_01_northwind_standard.pdf"
    rep1 = pipeline.process_file(doc_path)
    assert rep1.document_status == DocumentStatus.PROCESSED
    assert rep1.classification.doc_class == DocumentClass.SIGNED_ORDER_FORM
    assert rep1.account_link is not None
    assert rep1.account_link.status == AccountLinkStatus.LINKED
    assert rep1.account_link.account_id == "ACC-101"
    assert rep1.flagged_fields == []
    assert rep1.terms["contract_value"].normalized_value == 48000.0

    # Idempotency: second call returns same version/report
    rep2 = pipeline.process_file(doc_path)
    assert rep2.document_id == rep1.document_id
    assert rep2.version == rep1.version
    assert store.load_raw_extraction(rep1.document_id) is not None


def test_missing_field_does_not_block_other_fields_and_controlled_resume(pipeline_env):
    pipeline, crm, store = pipeline_env
    rep = pipeline.process_file(DOC_DIR / "case_05_harborview_missing_field.pdf")
    assert rep.document_status == DocumentStatus.PARTIAL_NEEDS_REVIEW
    assert rep.flagged_fields == ["payment_terms"]
    assert rep.terms["payment_terms"].status == VerificationStatus.MISSING
    assert rep.terms["buyer_party"].status == VerificationStatus.PASS
    assert rep.terms["contract_value"].status == VerificationStatus.PASS
    assert rep.account_link is not None
    assert rep.account_link.account_id == "ACC-109"

    # Human resolves the missing payment_terms via Controlled Resume
    task = [t for t in rep.review_tasks if t.target_field == "payment_terms"][0]
    updated = apply_human_action(
        store=store,
        crm=crm,
        task_id=task.task_id,
        action_type=HumanActionType.CORRECT_VALUE,
        reviewer="alice",
        reason="Confirmed Net 30 in email thread",
        new_value="Net 30",
    )
    assert updated.version == 2
    assert updated.document_status == DocumentStatus.PROCESSED
    assert updated.terms["payment_terms"].status == VerificationStatus.PASS
    assert updated.terms["payment_terms"].human_corrected is True
    assert updated.terms["payment_terms"].original_value is None

    # Raw extraction must remain immutable
    raw = store.load_raw_extraction(rep.document_id)
    assert raw is not None
    assert raw.fields["payment_terms"].value is None


def test_duplicate_crm_and_unmatched_company_never_guess(pipeline_env):
    pipeline, crm, store = pipeline_env
    dup_rep = pipeline.process_file(DOC_DIR / "case_07_cobalt_duplicate_crm.pdf")
    assert dup_rep.account_link is not None
    assert dup_rep.account_link.status == AccountLinkStatus.AMBIGUOUS
    assert dup_rep.account_link.account_id is None

    # Human disambiguates duplicate account
    task = [t for t in dup_rep.review_tasks if t.reason.value == "AMBIGUOUS_ACCOUNT"][0]
    chosen = apply_human_action(
        store=store,
        crm=crm,
        task_id=task.task_id,
        action_type=HumanActionType.CHOOSE_ACCOUNT,
        reviewer="bob",
        reason="Primary CRM record",
        new_value="ACC-107",
    )
    assert chosen.account_link is not None
    assert chosen.account_link.account_id == "ACC-107"
    assert chosen.account_link.human_selected is True

    unmatched_rep = pipeline.process_file(DOC_DIR / "case_09_zephyr_unmatched.pdf")
    assert unmatched_rep.account_link is not None
    assert unmatched_rep.account_link.status == AccountLinkStatus.UNMATCHED
    assert unmatched_rep.account_link.account_id is None


def test_non_contract_and_uncertain_classification(pipeline_env):
    pipeline, _, _ = pipeline_env
    draft = pipeline.process_file(DOC_DIR / "case_10_unsigned_draft.pdf")
    assert draft.classification.route == ClassificationRoute.REJECT
    assert draft.document_status == DocumentStatus.REJECTED_NON_CONTRACT

    memo = pipeline.process_file(DOC_DIR / "case_11_internal_memo.docx")
    assert memo.classification.route == ClassificationRoute.REJECT
    assert memo.document_status == DocumentStatus.REJECTED_NON_CONTRACT

    uncertain = pipeline.process_file(DOC_DIR / "case_12_uncertain_signature.pdf")
    assert uncertain.classification.route == ClassificationRoute.UNCERTAIN_REVIEW
    assert uncertain.document_status == DocumentStatus.HOLD_UNCERTAIN_CLASS
    assert len(uncertain.review_tasks) == 1


def test_stretch_goal_amendment_delta(pipeline_env):
    pipeline, _, _ = pipeline_env
    pipeline.process_file(DOC_DIR / "case_01_northwind_standard.pdf")
    amend = pipeline.process_file(DOC_DIR / "case_13_northwind_amendment.pdf")
    assert amend.classification.doc_class == DocumentClass.AMENDMENT
    assert amend.amendment_impact is not None
    assert amend.amendment_impact.prior_value == 48000.0
    assert amend.amendment_impact.new_value == 62000.0
    assert amend.amendment_impact.delta_value == 14000.0


def test_web_ui_endpoints(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from kaboom.web import create_app

    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "ui_storage"))
    app = create_app(crm_dir=CRM_DIR, docs_dir=DOC_DIR, gold_file=ROOT / "eval" / "gold_cases.json")
    client = TestClient(app)

    assert client.get("/").status_code == 200
    samples = client.get("/api/sample-docs").json()["files"]
    assert "case_01_northwind_standard.pdf" in samples

    res = client.post("/api/process/sample", json={"file_name": "case_01_northwind_standard.pdf"})
    assert res.status_code == 200
    doc_id = res.json()["report"]["document_id"]

    rep = client.get(f"/api/reports/{doc_id}")
    assert rep.status_code == 200
    assert rep.json()["report"]["account_link"]["account_id"] == "ACC-101"

    # Step 1: Upload custom Excel (.xlsx) accounts dataset
    import io
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["account_id", "name", "aliases", "domain"])
    ws.append(["CUST-999", "Zephyr Robotics Inc.", "Zephyr Robotics", "zephyrrobotics.example"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    crm_resp = client.post(
        "/api/crm/upload",
        files={"accounts_file": ("custom_accounts.xlsx", buf, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert crm_resp.status_code == 200
    assert crm_resp.json()["account_count"] == 1

    # Step 2: Upload contract PDF and verify it links against the uploaded Excel account
    pdf_bytes = (DOC_DIR / "case_09_zephyr_unmatched.pdf").read_bytes()
    up_resp = client.post(
        "/api/process/upload",
        files={"files": ("zephyr.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    assert up_resp.status_code == 200
    assert up_resp.json()["report"]["account_link"]["status"] == "LINKED"
    assert up_resp.json()["report"]["account_link"]["account_id"] == "CUST-999"


def test_table_order_form_buyer_party_and_seller_party(pipeline_env, tmp_path: Path):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    pipeline, _, _ = pipeline_env
    pdf_path = tmp_path / "acme_table_order_form.pdf"
    doc = SimpleDocTemplate(str(pdf_path), pagesize=letter)
    styles = getSampleStyleSheet()
    tbl = Table(
        [
            ["Buyer Party", "Acme Systems Pvt Ltd"],
            ["Buyer Contact Email", "mira.chen@acmesystems.com"],
            ["Seller Party", "Kaboom Cloud Technologies Inc"],
            ["Contract Value", "USD 120,000"],
            ["Currency", "USD"],
            ["Start Date", "January 1, 2027"],
            ["Term Length", "12 months"],
            ["Renewal Clause", "Automatically renews for successive 12-month periods unless either party gives 30 days written notice."],
            ["Payment Terms", "Net 30 from invoice date"],
        ],
        colWidths=[150, 340],
    )
    tbl.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey)]))
    doc.build(
        [
            Paragraph("<b>KABOOM CLOUD - SOFTWARE ORDER FORM</b>", styles["Title"]),
            Spacer(1, 10),
            tbl,
            Spacer(1, 12),
            Paragraph("Buyer Signature: Mira Chen", styles["Normal"]),
            Paragraph("Signed by: Mira Chen | Title: VP, Procurement | Date: December 15, 2026", styles["Normal"]),
        ]
    )

    rep = pipeline.process_file(pdf_path)
    assert rep.classification.doc_class == DocumentClass.SIGNED_ORDER_FORM
    assert rep.terms["buyer_party"].extracted_value == "Acme Systems Pvt Ltd"
    assert rep.terms["buyer_party"].status == VerificationStatus.PASS
    assert rep.terms["seller_party"].extracted_value == "Kaboom Cloud Technologies Inc"
    assert rep.terms["contract_value"].normalized_value == 120000.0
    assert rep.terms["start_date"].normalized_value == "2027-01-01"
    assert rep.flagged_fields == []


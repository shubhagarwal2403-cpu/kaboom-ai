"""Generate synthetic CRM data, 4+ multi-template order forms (PDF, scanned PDF, DOCX with merged cells), and 14 gold eval cases."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import docx
import fitz
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parent.parent
CRM_DIR = ROOT / "data" / "crm"
DOC_DIR = ROOT / "data" / "documents"
EVAL_DIR = ROOT / "eval"


def generate_crm_data() -> None:
    CRM_DIR.mkdir(parents=True, exist_ok=True)
    accounts = [
        ("ACC-101", "Northwind Logistics Inc.", "Northwind Freight|NW Logistics", "northwindlogistics.example", "Tier 1", "Maya Lin", "Enterprise freight platform"),
        ("ACC-102", "Vanguard Precision Manufacturing LLC", "Vanguard Precision|Vanguard Mfg", "vanguardmfg.example", "Tier 1", "Carlos Rivera", "Midwest manufacturing"),
        ("ACC-103", "Crestline Healthcare Systems", "Crestline Health|Crestline", "crestlinehealth.example", "Tier 2", "Priya Nair", "Regional clinics"),
        ("ACC-104", "Apex Meridian Retail Corp.", "Meridian Retail|Apex Meridian", "apexmeridian.example", "Tier 2", "Jordan Brooks", "West coast retail"),
        ("ACC-105", "Meridian Retail Group Ltd.", "Meridian Retail|Meridian Group", "meridianretail.example", "Tier 2", "Samira Patel", "UK/US retail"),
        ("ACC-106", "Solstice Energy Partners", "Solstice Energy", "solsticeenergy.example", "Tier 1", "Maya Lin", "Clean energy"),
        ("ACC-107", "Cobalt FinTech Solutions Inc.", "Cobalt FinTech|Cobalt Tech", "cobaltfintech.example", "Tier 1", "Carlos Rivera", "Primary CRM record"),
        ("ACC-108", "Cobalt FinTech Solutions", "Cobalt FinTech", "cobaltfintech.example", "Tier 2", "Jordan Brooks", "Duplicate record from legacy import"),
        ("ACC-109", "Harborview Biotech Inc.", "Harborview Bio", "harborviewbio.example", "Tier 2", "Priya Nair", "Lab analytics"),
        ("ACC-110", "Redwood Construction Co.", "Redwood Builders", "redwoodbuild.example", "Tier 3", "Samira Patel", "Commercial construction"),
    ]
    with (CRM_DIR / "accounts.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["account_id", "name", "aliases", "domain", "tier", "owner", "notes"])
        w.writerows(accounts)

    contacts = [
        ("CON-201", "ACC-101", "Elena Vance", "elena.vance@northwindlogistics.example", "VP Operations"),
        ("CON-202", "ACC-101", "Bob Carter", "rcarter@northwindlogistics.example", "IT Director"),
        ("CON-203", "ACC-102", "Marcus Chen", "m.chen@vanguardmfg.example", "Head of Procurement"),
        ("CON-204", "ACC-103", "Dr. Hannah Kim", "hkim@crestlinehealth.example", "CIO"),
        ("CON-205", "ACC-104", "Tyler Ross", "tross@apexmeridian.example", "Director of IT"),
        ("CON-206", "ACC-105", "Claire Bennett", "cbennett@meridianretail.example", "VP Finance"),
        ("CON-207", "ACC-106", "Devon Alverez", "dalverez@solsticeenergy.example", "SVP Engineering"),
        ("CON-208", "ACC-107", "Nadia Okafor", "nokafor@cobaltfintech.example", "General Counsel"),
        ("CON-209", "ACC-109", "Owen Gallagher", "ogallagher@harborviewbio.example", "VP Finance"),
        ("CON-210", "ACC-110", "Grace Holloway", "gholloway@redwoodbuild.example", "Controller"),
    ]
    with (CRM_DIR / "contacts.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["contact_id", "account_id", "name", "email", "title"])
        w.writerows(contacts)


def _pdf_template_1_standard(path: Path, title: str, rows: list[tuple[str, str]], footer_lines: list[str]) -> None:
    """Template 1: Clean structured Order Form PDF."""
    doc = SimpleDocTemplate(str(path), pagesize=letter)
    styles = getSampleStyleSheet()
    story = [Paragraph(f"<b>{title}</b>", styles["Title"]), Spacer(1, 12)]
    for k, v in rows:
        story.append(Paragraph(f"<b>{k}:</b> {v}", styles["Normal"]))
        story.append(Spacer(1, 5))
    story.append(Spacer(1, 12))
    for ln in footer_lines:
        story.append(Paragraph(ln, styles["Normal"]))
        story.append(Spacer(1, 4))
    doc.build(story)


def _pdf_template_2_table_footnote(
    path: Path,
    title: str,
    header_kv: list[tuple[str, str]],
    table_rows: list[list[str]],
    footnote: str,
    sig_line: str,
) -> None:
    """Template 2: Table-heavy PDF with Totals & Footnote row."""
    doc = SimpleDocTemplate(str(path), pagesize=letter)
    styles = getSampleStyleSheet()
    story = [Paragraph(f"<b>{title}</b>", styles["Title"]), Spacer(1, 10)]
    for k, v in header_kv:
        story.append(Paragraph(f"<b>{k}:</b> {v}", styles["Normal"]))
        story.append(Spacer(1, 4))
    story.append(Spacer(1, 10))

    tbl = Table(table_rows, colWidths=[210, 70, 95, 115])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2B3A67")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#EEF2F7")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ]
        )
    )
    story.append(tbl)
    story.append(Spacer(1, 8))
    story.append(Paragraph(f"<i>{footnote}</i>", styles["Normal"]))
    story.append(Spacer(1, 12))
    story.append(Paragraph(sig_line, styles["Normal"]))
    doc.build(story)


def _docx_template_3_merged(
    path: Path,
    title: str,
    kv_lines: list[tuple[str, str]],
    table_data: list[list[str]],
    sig_line: str,
    merge_header: bool = True,
) -> None:
    """Template 3: DOCX with merged header cells in table."""
    d = docx.Document()
    d.add_heading(title, level=1)
    for k, v in kv_lines:
        p = d.add_paragraph()
        r = p.add_run(f"{k}: ")
        r.bold = True
        p.add_run(v)

    if table_data:
        tbl = d.add_table(rows=len(table_data), cols=len(table_data[0]))
        tbl.style = "Table Grid"
        for r_idx, row in enumerate(table_data):
            for c_idx, val in enumerate(row):
                tbl.cell(r_idx, c_idx).text = val
        if merge_header and len(table_data[0]) >= 2:
            tbl.cell(0, 0).merge(tbl.cell(0, 1))

    d.add_paragraph("")
    d.add_paragraph(sig_line)
    d.save(str(path))


def _pdf_template_4_scanned(path: Path, lines: list[str]) -> None:
    """Template 4: Render text onto a slightly rotated noisy image and embed in PDF (forces OCR)."""
    img = Image.new("RGB", (1400, 1750), color=(248, 246, 240))
    draw = ImageDraw.Draw(img)
    try:
        font_title = ImageFont.truetype("arial.ttf", 34)
        font_body = ImageFont.truetype("arial.ttf", 24)
    except OSError:
        font_title = ImageFont.load_default()
        font_body = ImageFont.load_default()

    y = 90
    for idx, ln in enumerate(lines):
        fnt = font_title if idx == 0 else font_body
        draw.text((90, y), ln, fill=(25, 25, 30), font=fnt)
        y += 64 if idx == 0 else 48

    rotated = img.rotate(0.7, expand=False, fillcolor=(248, 246, 240))
    buf = io.BytesIO()
    rotated.save(buf, format="PNG")

    pdf = fitz.open()
    page = pdf.new_page(width=612, height=792)
    page.insert_image(page.rect, stream=buf.getvalue())
    pdf.save(str(path))
    pdf.close()


def generate_documents_and_gold() -> None:
    DOC_DIR.mkdir(parents=True, exist_ok=True)
    EVAL_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Clean Order Form PDF (Northwind)
    _pdf_template_1_standard(
        DOC_DIR / "case_01_northwind_standard.pdf",
        "KABOOM SOFTWARE — SUBSCRIPTION ORDER FORM (OF-2026-001)",
        [
            ("Buyer", "Northwind Logistics Inc."),
            ("Seller", "Kaboom Software Inc."),
            ("Contact", "Elena Vance (elena.vance@northwindlogistics.example)"),
            ("Total Contract Value", "USD 48,000.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-02-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew disabled; manual renewal with 45 days notice"),
            ("Payment Terms", "Net 30"),
        ],
        [
            "Accepted and Agreed. Executed by:",
            "Buyer Signature: /s/ Elena Vance, VP Operations",
            "Date Signed: 2026-01-20",
        ],
    )

    # 2. Table-heavy PDF with Totals & Footnote (Vanguard)
    _pdf_template_2_table_footnote(
        DOC_DIR / "case_02_vanguard_table_footnote.pdf",
        "SERVICE ORDER FORM — VANGUARD PRECISION",
        [
            ("Customer", "Vanguard Precision"),
            ("Seller", "Kaboom Software Inc."),
            ("Contact", "Marcus Chen (m.chen@vanguardmfg.example)"),
            ("Start Date", "2026-03-01"),
            ("Term Length", "24 months"),
            ("Renewal Clause", "Auto-renews for 12 months unless cancelled 60 days prior"),
            ("Payment Terms", "Net 45"),
        ],
        [
            ["Product / SKU", "Qty", "Unit Price", "Extended"],
            ["Kaboom Core Platform", "100", "$600.00", "$60,000.00"],
            ["Enterprise Analytics Add-on", "1", "$12,000.00", "$12,000.00"],
            ["Grand Total", "", "USD", "USD 72,000.00"],
        ],
        "Footnote: *All fees are billed annually in advance. Currency: USD.",
        "Authorized Signature: /s/ Marcus Chen, Head of Procurement",
    )

    # 3. DOCX with Merged Header Cells (Crestline)
    _docx_template_3_merged(
        DOC_DIR / "case_03_crestline_merged_docx.docx",
        "MASTER SERVICES ORDER FORM",
        [
            ("Client", "Crestline Health"),
            ("Vendor", "Kaboom Software Inc."),
            ("Contact", "Dr. Hannah Kim (hkim@crestlinehealth.example)"),
            ("Effective Date", "2026-04-01"),
            ("Initial Term", "36 months"),
            ("Renewal Terms", "Auto-renew enabled with 30 days opt-out notice"),
            ("Payment Terms", "Net 30"),
            ("Currency", "USD"),
            ("Total Contract Value", "USD 120,000.00"),
        ],
        [
            ["Subscription Schedule (Merged Header)", "", "Annual Fee"],
            ["Kaboom Clinical Ops Suite", "250 seats", "$40,000.00 / yr"],
            ["3-Year Total", "36 months", "USD 120,000.00"],
        ],
        "Signed by: /s/ Hannah Kim, CIO",
        merge_header=True,
    )

    # 4. Scanned PDF (Solstice Energy)
    _pdf_template_4_scanned(
        DOC_DIR / "case_04_solstice_scanned.pdf",
        [
            "SCANNED ORDER FORM - SOLSTICE ENERGY",
            "Buyer: Solstice Energy Partners",
            "Seller: Kaboom Software Inc.",
            "Contact: dalverez@solsticeenergy.example",
            "Total Contract Value: USD 95,000.00",
            "Currency: USD",
            "Start Date: 2026-05-01",
            "Term Length: 12 months",
            "Renewal Clause: Auto-renew off; 30 days notice",
            "Payment Terms: Net 30",
            "Authorized Signature: /s/ Devon Alverez",
        ],
    )

    # 5. Missing Field (Harborview Biotech - missing payment_terms)
    _pdf_template_1_standard(
        DOC_DIR / "case_05_harborview_missing_field.pdf",
        "SUBSCRIPTION ORDER FORM — HARBORVIEW",
        [
            ("Buyer", "Harborview Biotech Inc."),
            ("Seller", "Kaboom Software Inc."),
            ("Contact", "Owen Gallagher (ogallagher@harborviewbio.example)"),
            ("Total Contract Value", "USD 36,000.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-06-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renews annually unless 30 days notice given"),
        ],
        ["Authorized Signature: /s/ Owen Gallagher, VP Finance"],
    )

    # 6. Conflicting Contract Value (Redwood Construction)
    _pdf_template_1_standard(
        DOC_DIR / "case_06_redwood_conflict_value.pdf",
        "ORDER FORM — REDWOOD CONSTRUCTION",
        [
            ("Buyer", "Redwood Construction Co."),
            ("Seller", "Kaboom Software Inc."),
            ("Contact", "Grace Holloway (gholloway@redwoodbuild.example)"),
            ("Total Contract Value", "USD 24,000.00"),
            ("Contract Value", "USD 28,500.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-07-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew disabled"),
            ("Payment Terms", "Net 30"),
        ],
        ["Signed by: /s/ Grace Holloway, Controller"],
    )

    # 7. Duplicate CRM Record -> AMBIGUOUS (Cobalt FinTech)
    _pdf_template_1_standard(
        DOC_DIR / "case_07_cobalt_duplicate_crm.pdf",
        "ORDER FORM — COBALT FINTECH",
        [
            ("Buyer", "Cobalt FinTech Solutions"),
            ("Seller", "Kaboom Software Inc."),
            ("Total Contract Value", "USD 54,000.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-08-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew enabled with 60 days notice"),
            ("Payment Terms", "Net 30"),
        ],
        ["Signed by: /s/ Nadia Okafor, General Counsel"],
    )

    # 8. Ambiguous Account Name -> AMBIGUOUS (Meridian Retail)
    _pdf_template_1_standard(
        DOC_DIR / "case_08_meridian_ambiguous.pdf",
        "ORDER FORM — MERIDIAN RETAIL",
        [
            ("Buyer", "Meridian Retail"),
            ("Seller", "Kaboom Software Inc."),
            ("Total Contract Value", "USD 42,000.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-09-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew off"),
            ("Payment Terms", "Net 30"),
        ],
        ["Authorized Signature: /s/ Legal Signatory"],
    )

    # 9. Unmatched New Company (Zephyr Robotics)
    _pdf_template_1_standard(
        DOC_DIR / "case_09_zephyr_unmatched.pdf",
        "ORDER FORM — ZEPHYR ROBOTICS",
        [
            ("Buyer", "Zephyr Robotics Inc."),
            ("Seller", "Kaboom Software Inc."),
            ("Contact", "procurement@zephyrrobotics.example"),
            ("Total Contract Value", "USD 30,000.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-10-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew enabled with 30 days notice"),
            ("Payment Terms", "Net 30"),
        ],
        ["Authorized Signature: /s/ Maya Sterling, CFO"],
    )

    # 10. Unsigned Draft -> REJECT
    _pdf_template_1_standard(
        DOC_DIR / "case_10_unsigned_draft.pdf",
        "DRAFT — FOR DISCUSSION ONLY (UNSIGNED ORDER FORM)",
        [
            ("Buyer", "Northwind Logistics Inc."),
            ("Seller", "Kaboom Software Inc."),
            ("Total Contract Value", "USD 50,000.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-11-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew off"),
            ("Payment Terms", "Net 30"),
        ],
        ["[PENDING SIGNATURE — NOT FOR EXECUTION]"],
    )

    # 11. Internal Memo / Non-contract -> REJECT
    _docx_template_3_merged(
        DOC_DIR / "case_11_internal_memo.docx",
        "INTERNAL MEMO: Q3 PRICING DISCUSSION",
        [
            ("To", "Sales Leadership"),
            ("From", "Maya Lin"),
            ("Subject", "Meeting Notes on Northwind Logistics renewal"),
            ("Notes", "We discussed proposing $48,000 for next year. No contract signed yet."),
        ],
        [],
        "FYI only — no action required.",
        merge_header=False,
    )

    # 12. Uncertain Classification (Order Form markers, no signature)
    _pdf_template_1_standard(
        DOC_DIR / "case_12_uncertain_signature.pdf",
        "SUBSCRIPTION ORDER FORM — NORTHWIND",
        [
            ("Buyer", "Northwind Logistics Inc."),
            ("Seller", "Kaboom Software Inc."),
            ("Total Contract Value", "USD 48,000.00"),
            ("Currency", "USD"),
            ("Start Date", "2026-02-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew off"),
            ("Payment Terms", "Net 30"),
        ],
        ["Signature block left blank."],
    )

    # 13. Stretch Goal: Signed Amendment for Northwind (48,000 -> 62,000)
    _pdf_template_1_standard(
        DOC_DIR / "case_13_northwind_amendment.pdf",
        "ORDER FORM AMENDMENT #1 (AMENDS OF-2026-001)",
        [
            ("Buyer", "Northwind Logistics Inc."),
            ("Seller", "Kaboom Software Inc."),
            ("Contact", "Elena Vance (elena.vance@northwindlogistics.example)"),
            ("Amends", "OF-2026-001"),
            ("New Annual Total", "USD 62,000.00"),
            ("Currency", "USD"),
            ("Effective Date", "2026-06-01"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew disabled; manual renewal with 45 days notice"),
            ("Payment Terms", "Net 30"),
        ],
        ["Signed by: /s/ Elena Vance, VP Operations"],
    )

    # 14. EUR Currency DOCX (Vanguard Mfg alias)
    _docx_template_3_merged(
        DOC_DIR / "case_14_vanguard_eur_docx.docx",
        "ORDER FORM — EUROPEAN EXPANSION",
        [
            ("Customer", "Vanguard Mfg"),
            ("Vendor", "Kaboom Software Inc."),
            ("Contact", "m.chen@vanguardmfg.example"),
            ("Total Contract Value", "EUR 35,000.00"),
            ("Currency", "EUR"),
            ("Start Date", "2026-07-15"),
            ("Term Length", "12 months"),
            ("Renewal Clause", "Auto-renew off"),
            ("Payment Terms", "Net 60"),
        ],
        [
            ["Module", "Users", "Total"],
            ["EU Region License", "50", "EUR 35,000.00"],
        ],
        "Authorized Signature: /s/ Marcus Chen",
        merge_header=True,
    )

    gold_cases = [
        {
            "case_id": "case_01_northwind_standard",
            "file_path": "data/documents/case_01_northwind_standard.pdf",
            "description": "Clean PDF order form for Northwind Logistics Inc.",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Northwind Logistics Inc.",
                "seller_party": "Kaboom Software Inc.",
                "contract_value": "48000",
                "currency": "USD",
                "start_date": "2026-02-01",
                "term_length": "12",
                "renewal_clause": "Auto-renew disabled; manual renewal with 45 days notice",
                "payment_terms": "Net 30",
            },
            "expected_flagged_fields": [],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-101",
        },
        {
            "case_id": "case_02_vanguard_table_footnote",
            "file_path": "data/documents/case_02_vanguard_table_footnote.pdf",
            "description": "Table-heavy PDF with totals row, footnote, and CRM alias",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Vanguard Precision",
                "seller_party": "Kaboom Software Inc.",
                "contract_value": "72000",
                "currency": "USD",
                "start_date": "2026-03-01",
                "term_length": "24",
                "renewal_clause": "Auto-renews for 12 months unless cancelled 60 days prior",
                "payment_terms": "Net 45",
            },
            "expected_flagged_fields": [],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-102",
        },
        {
            "case_id": "case_03_crestline_merged_docx",
            "file_path": "data/documents/case_03_crestline_merged_docx.docx",
            "description": "DOCX order form with merged header cells",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Crestline Health",
                "seller_party": "Kaboom Software Inc.",
                "contract_value": "120000",
                "currency": "USD",
                "start_date": "2026-04-01",
                "term_length": "36",
                "renewal_clause": "Auto-renew enabled with 30 days opt-out notice",
                "payment_terms": "Net 30",
            },
            "expected_flagged_fields": [],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-103",
        },
        {
            "case_id": "case_04_solstice_scanned",
            "file_path": "data/documents/case_04_solstice_scanned.pdf",
            "description": "Scanned-looking rotated PDF routed to RapidOCR",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Solstice Energy Partners",
                "seller_party": "Kaboom Software Inc.",
                "contract_value": "95000",
                "currency": "USD",
                "start_date": "2026-05-01",
                "term_length": "12",
                "renewal_clause": "Auto-renew off; 30 days notice",
                "payment_terms": "Net 30",
            },
            "expected_flagged_fields": [],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-106",
        },
        {
            "case_id": "case_05_harborview_missing_field",
            "file_path": "data/documents/case_05_harborview_missing_field.pdf",
            "description": "Missing payment_terms flagged without blocking other 7 fields",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Harborview Biotech Inc.",
                "seller_party": "Kaboom Software Inc.",
                "contract_value": "36000",
                "currency": "USD",
                "start_date": "2026-06-01",
                "term_length": "12",
                "renewal_clause": "Auto-renews annually unless 30 days notice given",
                "payment_terms": None,
            },
            "expected_flagged_fields": ["payment_terms"],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-109",
        },
        {
            "case_id": "case_06_redwood_conflict_value",
            "file_path": "data/documents/case_06_redwood_conflict_value.pdf",
            "description": "Conflicting contract_value triggers CONFLICT flag",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Redwood Construction Co.",
                "seller_party": "Kaboom Software Inc.",
                "contract_value": "24000",
                "currency": "USD",
                "start_date": "2026-07-01",
                "term_length": "12",
                "renewal_clause": "Auto-renew disabled",
                "payment_terms": "Net 30",
            },
            "expected_flagged_fields": ["contract_value"],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-110",
        },
        {
            "case_id": "case_07_cobalt_duplicate_crm",
            "file_path": "data/documents/case_07_cobalt_duplicate_crm.pdf",
            "description": "Duplicate CRM records ACC-107 & ACC-108 trigger AMBIGUOUS",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {},
            "expected_flagged_fields": [],
            "expected_account_status": "AMBIGUOUS",
            "expected_account_id": None,
        },
        {
            "case_id": "case_08_meridian_ambiguous",
            "file_path": "data/documents/case_08_meridian_ambiguous.pdf",
            "description": "Ambiguous buyer name matching two distinct accounts",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {},
            "expected_flagged_fields": [],
            "expected_account_status": "AMBIGUOUS",
            "expected_account_id": None,
        },
        {
            "case_id": "case_09_zephyr_unmatched",
            "file_path": "data/documents/case_09_zephyr_unmatched.pdf",
            "description": "New company not in CRM returns UNMATCHED",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {},
            "expected_flagged_fields": [],
            "expected_account_status": "UNMATCHED",
            "expected_account_id": None,
        },
        {
            "case_id": "case_10_unsigned_draft",
            "file_path": "data/documents/case_10_unsigned_draft.pdf",
            "description": "Unsigned draft rejected by policy check",
            "expected_doc_class": "DRAFT_UNSIGNED",
            "expected_route": "REJECT",
            "expected_terms": {},
            "expected_flagged_fields": [],
            "expected_account_status": None,
            "expected_account_id": None,
        },
        {
            "case_id": "case_11_internal_memo",
            "file_path": "data/documents/case_11_internal_memo.docx",
            "description": "Internal memo DOCX rejected as non-contract",
            "expected_doc_class": "MEMO_NON_CONTRACT",
            "expected_route": "REJECT",
            "expected_terms": {},
            "expected_flagged_fields": [],
            "expected_account_status": None,
            "expected_account_id": None,
        },
        {
            "case_id": "case_12_uncertain_signature",
            "file_path": "data/documents/case_12_uncertain_signature.pdf",
            "description": "Order form missing signature routed to UNCERTAIN_REVIEW",
            "expected_doc_class": "UNKNOWN",
            "expected_route": "UNCERTAIN_REVIEW",
            "expected_terms": {},
            "expected_flagged_fields": [],
            "expected_account_status": None,
            "expected_account_id": None,
        },
        {
            "case_id": "case_13_northwind_amendment",
            "file_path": "data/documents/case_13_northwind_amendment.pdf",
            "description": "Stretch goal: Signed amendment updating Northwind value (+14,000 USD)",
            "expected_doc_class": "AMENDMENT",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Northwind Logistics Inc.",
                "contract_value": "62000",
                "currency": "USD",
            },
            "expected_flagged_fields": [],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-101",
            "expected_amendment_delta": 14000.0,
        },
        {
            "case_id": "case_14_vanguard_eur_docx",
            "file_path": "data/documents/case_14_vanguard_eur_docx.docx",
            "description": "EUR currency DOCX with alias Vanguard Mfg",
            "expected_doc_class": "SIGNED_ORDER_FORM",
            "expected_route": "EXTRACT",
            "expected_terms": {
                "buyer_party": "Vanguard Mfg",
                "seller_party": "Kaboom Software Inc.",
                "contract_value": "35000",
                "currency": "EUR",
                "start_date": "2026-07-15",
                "term_length": "12",
                "renewal_clause": "Auto-renew off",
                "payment_terms": "Net 60",
            },
            "expected_flagged_fields": [],
            "expected_account_status": "LINKED",
            "expected_account_id": "ACC-102",
        },
    ]

    (EVAL_DIR / "gold_cases.json").write_text(
        json.dumps(gold_cases, indent=2), encoding="utf-8"
    )
    print(f"Generated CRM data, {len(gold_cases)} documents, and eval/gold_cases.json")


if __name__ == "__main__":
    generate_crm_data()
    generate_documents_and_gold()

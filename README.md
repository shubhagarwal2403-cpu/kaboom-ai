# Kaboom — Order Form Terms Extraction & CRM Account Linking

An evidence-first, partial-success pipeline and interactive Web UI that ingests multi-template order forms (native PDF, scanned PDF, DOCX), extracts 8 core commercial terms, verifies every field independently against a Common Document IR, links contracts to CRM accounts without silent guessing, and routes exceptions through a versioned Human-in-the-Loop (HITL) review queue.

> **Demo Video (2–3 min walkthrough):** `[Add Loom link here before submission]`

---

## Architecture (15-Stage Pipeline)

1. **Input & Ingestion (`ingestion.py`)**: Magic-byte MIME/format validation, SHA-256 hashing, deterministic `document_id`.
2. **Document Routing (`ingestion.py`)**: Per-page routing between native PDF text (`PyMuPDF`/`pdfplumber`), `python-docx`, and scanned-page OCR (`RapidOCR`).
3. **Content Extraction (`extraction_ir.py`)**: `PyMuPDF` + `pdfplumber` for PDFs, `python-docx` (detecting merged header cells) for DOCX, Pillow preprocessing + `RapidOCR` for scanned pages.
4. **Common Document IR (`extraction_ir.py`)**: Unified `DocumentIR` with pages, text blocks, tables, cells, bounding boxes, and OCR confidence.
5. **Document Classification (`classifier.py`)**: Evidence-based classifier + policy checks routing to `EXTRACT` (`SIGNED_ORDER_FORM`, `AMENDMENT`), `UNCERTAIN_REVIEW` (`UNKNOWN`), or `REJECT` (`DRAFT_UNSIGNED`, `MEMO_NON_CONTRACT`).
6. **Field Extraction (`extractor.py`)**: Extracts the 8 core terms (`buyer_party`, `seller_party`, `contract_value`, `currency`, `start_date`, `term_length`, `renewal_clause`, `payment_terms`) with source quotes, page/bbox, confidence, and conflicting alternatives. Supports `LLM_PROVIDER=deterministic` (zero-key offline default), `openai`, or `gemini`, and handles both inline key-value pairs and 2-column tables (`Buyer Party`, `Seller Party`, etc.).
7. **Field-Level Verification & Evidence Ledger (`verifier.py`)**: Independently checks each field for missingness, conflicts, quote grounding in `DocumentIR`, type/date/currency semantics, and confidence (`PASS` / `FAIL` / `MISSING` / `CONFLICT` / `REVIEW`). One bad field never blocks valid fields.
8. **CRM Reference Data & Normalization (`crm.py`)**: Loads `accounts.csv` / `contacts.csv` or uploaded Excel (`.xlsx`/`.xlsm`) & CSV spreadsheets (retaining duplicate records without silent merging) and normalizes legal suffixes (`Inc.`, `LLC`, `Corp.`, `Ltd.`, `Pvt.`, etc.).
9. **Candidate Generation (`crm.py`)**: Exact/alias lookup + `rapidfuzz` token similarity + email domain/contact matching -> top-K candidates.
10. **Rank & Disambiguate (`crm.py`)**: Enforces threshold + top-1/top-2 margin + duplicate-group checks -> `LINKED`, `AMBIGUOUS`, or `UNMATCHED` (never creates CRM accounts silently).
11. **HITL Review Queue & Controlled Resume (`review.py`)**: Queues uncertain classifications, flagged fields, and ambiguous/unmatched accounts. Human actions (`CORRECT_VALUE`, `CHOOSE_ACCOUNT`, `APPROVE`, `REJECT_DOCUMENT`, `MARK_NEW_COMPANY`) re-verify only the affected field/link, increment report `version`, and never overwrite `raw_extraction.json`.
12. **Contract Report + Stretch Goal (`pipeline.py`)**: Outputs `ContractReport` JSON with per-field ledger, `flagged_fields`, `account_link`, 2-line summary, and `AmendmentImpact` value deltas for signed amendments.
13. **Audit & Storage (`storage.py`)**: SQLite (`storage/audit.db`) + immutable per-document artifacts (`storage/runs/<doc_id>/`).
14. **Evaluation (`eval_runner.py`)**: Automated scoring across 14 gold cases (`eval/gold_cases.json`).
15. **Operations & Failure Handling (`ops.py`, `config.py`)**: `.env` configuration, retries with limits, wall-clock timeouts, and SHA-256 idempotency.

---

## Setup (From a Fresh Clone)

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env
```

No external API keys are required to run the default `LLM_PROVIDER=deterministic` mode. To use OpenAI or Gemini for Stage 6 extraction, install optional LLM extras (`pip install -e ".[llm,dev]"`) and set `LLM_PROVIDER` and the corresponding API key in `.env`.

---

## Running the Demo

### Option 1: Interactive Web UI (Recommended)

```bash
kaboom ui
# Open http://127.0.0.1:8000 in your browser
```

1. **Step 1 — CRM Accounts Dataset**: Upload your own **Accounts Excel (`.xlsx`/`.xlsm`) or CSV (`.csv`)** (and optional Contacts file), or use the preloaded synthetic CRM dataset.
2. **Step 2 — Contracts / Order Forms**: Upload one or more **PDF / DOCX / image** contracts (or run any of the 14 sample documents) to extract terms and link against the active Step 1 CRM dataset.
3. **Step 3 — Verify & Review**: Inspect the 2-line summary, 8-field Evidence Ledger with verbatim quotes, CRM candidate scores, and resolve flagged fields or ambiguous accounts via Human-in-the-Loop Controlled Resume.

### Option 2: CLI

```bash
# 1. Process a single order form
kaboom run data/documents/case_01_northwind_standard.pdf

# 2. Process all 14 sample documents
kaboom batch data/documents

# 3. Inspect open Human-in-the-Loop review tasks
kaboom review --status OPEN

# 4. Resolve a flagged field or ambiguous account (Controlled Resume)
kaboom resolve <TASK_ID> --action CORRECT_VALUE --value "Net 30" --reviewer "maya" --reason "Confirmed in email"
kaboom resolve <TASK_ID> --action CHOOSE_ACCOUNT --value "ACC-107" --reviewer "maya" --reason "Primary CRM record"

# 5. Run unit & integration tests (8/8 passing)
pytest -v tests
```

---

## Evaluation & Results

Run the 14-case gold evaluation suite:

```bash
kaboom eval
```

- **Unit & Integration Tests (`pytest -v tests`)**: **8 / 8 passed** (including Excel CRM upload + PDF linking, table-layout order form extraction, missing-field partial success, duplicate/unmatched CRM handling, non-contract rejection, and stretch-goal amendment delta).
- **Gold Evaluation (`kaboom eval`)**: `13 / 14` passed in the latest run (`100.0%` classification accuracy, `99.1%` avg field accuracy, `100.0%` evidence support, `100.0%` verifier precision & recall, `100.0%` ambiguity handling, `0.0%` false acceptance rate, `0.0%` false link rate; `case_03_crestline_merged_docx.docx` was modified locally during manual testing). Regenerate clean synthetic data anytime with `python scripts/generate_data.py`.

---

## Key Design Decisions & Trade-offs

- **Offline deterministic extractor + optional LLM provider**: Guarantees reproducible zero-key execution from a fresh clone while supporting OpenAI/Gemini behind the same `ExtractionProvider` protocol. Trade-off: deterministic regex/table patterns are tailored to common order-form layouts, whereas an LLM handles arbitrary prose layouts better.
- **RapidOCR (`rapidocr-onnxruntime`) over Tesseract**: Pure-pip ONNX OCR avoids requiring system-level Tesseract binaries on Windows/Linux, making fresh-clone execution reliable.
- **SQLite + immutable JSON artifacts**: Lightweight, zero-infrastructure audit trail that preserves `raw_extraction.json` and versioned `report_v{N}.json` files for every HITL action.

## Assumptions

- Amendments reference or belong to an account that already has a processed `SIGNED_ORDER_FORM` in `AuditStore` when computing `AmendmentImpact` value deltas.
- Scanned PDF pages are detected when native PDF text extraction yields fewer than 40 characters per page.

---

## AI Usage Notes

- **Tools used**: Used Antigravity (Gemini) to scaffold the 15-stage modular architecture, Pydantic v2 schemas, FastAPI Web UI, synthetic PDF/DOCX/scanned-PDF generators, and `pytest` suite.
- **Example of what the AI got wrong & how it was caught**:
  1. The initial regex extractor stripped trailing periods (`strip(" .|;:")`), truncating `"Northwind Logistics Inc."` to `"Northwind Logistics Inc"`, and missed 2-column table labels like `"Buyer Party"` / `"Seller Party"` while flagging wrapped multi-line table cells as conflicts against their own substrings.
  2. The initial CRM ranker weighted exact name matches at `0.75 * name_score`, which fell below the `0.78` link threshold whenever a document omitted a contact email.
  - **Caught via**: Running `kaboom eval` and testing real table-formatted PDFs in the Web UI surfaced both issues, which were fixed and locked in with regression tests.

---

## Known Limitations & What We'd Build Next

- **Limitations**: Deterministic extractor relies on recognizable label/table structures; multi-page line-item tables spanning page breaks are not stitched across pages; `.xls` (legacy binary Excel) requires converting to `.xlsx` or `.csv`.
- **Next steps**: Highlight extracted bounding boxes directly on rendered PDF page images in the Web UI, add cross-page table stitching, and add an LLM-as-judge semantic verifier for complex renewal clauses.

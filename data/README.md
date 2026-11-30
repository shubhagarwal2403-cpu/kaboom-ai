# Synthetic Dataset & Generation Notes

All CRM records and order form documents in `data/` use **100% fictional companies and people**.

## How the Data Was Generated

Run the deterministic generator script from the repository root:

```bash
python scripts/generate_data.py
```

This creates:
1. **Messy CRM Reference Data (`data/crm/accounts.csv`, `data/crm/contacts.csv`)**:
   - 10 fictional mid-size enterprise accounts with aliases, email domains, tiers, and owners.
   - Intentional real-world mess: duplicate CRM records (`ACC-107` and `ACC-108` for *Cobalt FinTech Solutions*), ambiguous shared aliases (`ACC-104` and `ACC-105` for *Meridian Retail*), and contact nicknames/shortened emails.
2. **14 Multi-Template Documents (`data/documents/`)** across 4+ templates:
   - **Template 1 (Standard PDF)**: Clean key-value order forms (`case_01`, `case_05`, `case_06`, `case_07`, `case_08`, `case_09`, `case_10`, `case_12`, `case_13`).
   - **Template 2 (Table-Heavy PDF with Totals & Footnote)**: Line-item table, `Grand Total` row, and footnote (`case_02`).
   - **Template 3 (DOCX with Merged Header Cells)**: Word tables with horizontally merged header cells (`case_03`, `case_11`, `case_14`).
   - **Template 4 (Scanned PDF)**: Text rendered onto a slightly rotated image and embedded in a PDF to exercise the `RapidOCR` + Pillow preprocessing path (`case_04`).

## Adding Your Own Cases

1. Add any new PDF/DOCX/image to `data/documents/` (or a custom folder) and optionally add CRM rows to `data/crm/accounts.csv` and `data/crm/contacts.csv`.
2. Add a corresponding entry to `eval/gold_cases.json` following the `GoldCase` schema in `src/kaboom/models.py`.
3. Run `kaboom eval` to score the updated dataset.

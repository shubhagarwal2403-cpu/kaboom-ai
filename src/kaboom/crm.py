"""Stages 8A, 8B, 9, 10: CRM Reference Data, Normalization, Candidate Gen, Rank & Disambiguate."""

from __future__ import annotations

import csv
import re
from pathlib import Path

from rapidfuzz import fuzz

from kaboom.models import (
    AccountCandidate,
    AccountLinkDecision,
    AccountLinkStatus,
    AccountRecord,
    ContactRecord,
)

LEGAL_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "l.l.c",
    "corp",
    "corporation",
    "ltd",
    "limited",
    "co",
    "company",
    "plc",
    "gmbh",
    "lp",
    "llp",
    "sarl",
    "pvt",
}


def normalize_company_name(name: str) -> str:
    """Normalize punctuation and strip trailing legal suffixes while preserving core tokens."""
    cleaned = re.sub(r"[^\w\s]", " ", (name or "").lower())
    tokens = [t for t in cleaned.split() if t]
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def extract_domain_from_email(email: str) -> str:
    if "@" not in email:
        return ""
    return email.split("@", 1)[1].strip().lower()


class CRMIndex:
    """Stage 8A & 8B: Loads CRM CSVs without merging duplicates, normalizes & indexes."""

    def __init__(self, accounts: list[AccountRecord], contacts: list[ContactRecord]):
        self.accounts = accounts
        self.contacts = contacts
        self.accounts_by_id: dict[str, AccountRecord] = {a.account_id: a for a in accounts}
        self.contacts_by_account: dict[str, list[ContactRecord]] = {}
        self.norm_name_groups: dict[str, list[str]] = {}

        for c in contacts:
            self.contacts_by_account.setdefault(c.account_id, []).append(c)

        for a in accounts:
            norm = normalize_company_name(a.name)
            self.norm_name_groups.setdefault(norm, []).append(a.account_id)
            for alias in a.aliases:
                anorm = normalize_company_name(alias)
                if anorm:
                    self.norm_name_groups.setdefault(anorm, []).append(a.account_id)

    @classmethod
    def from_csv_dir(cls, data_dir: str | Path) -> "CRMIndex":
        """Stage 8A: Load accounts.csv and contacts.csv, retaining duplicate records."""
        base = Path(data_dir)
        accounts: list[AccountRecord] = []
        contacts: list[ContactRecord] = []

        accounts_path = base / "accounts.csv"
        if accounts_path.exists():
            with accounts_path.open("r", encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    raw_aliases = row.get("aliases", "") or ""
                    aliases = [a.strip() for a in raw_aliases.split("|") if a.strip()]
                    accounts.append(
                        AccountRecord(
                            account_id=row["account_id"].strip(),
                            name=row["name"].strip(),
                            aliases=aliases,
                            domain=(row.get("domain") or "").strip().lower(),
                            tier=(row.get("tier") or "").strip(),
                            owner=(row.get("owner") or "").strip(),
                            notes=(row.get("notes") or "").strip(),
                        )
                    )

        contacts_path = base / "contacts.csv"
        if contacts_path.exists():
            with contacts_path.open("r", encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    contacts.append(
                        ContactRecord(
                            contact_id=row["contact_id"].strip(),
                            account_id=row["account_id"].strip(),
                            name=row["name"].strip(),
                            email=(row.get("email") or "").strip().lower(),
                            title=(row.get("title") or "").strip(),
                        )
                    )

        return cls(accounts=accounts, contacts=contacts)

    @classmethod
    def from_spreadsheet_files(
        cls,
        accounts_file: str | Path,
        contacts_file: str | Path | None = None,
    ) -> "CRMIndex":
        """Load CRM accounts (and optional contacts) from .xlsx or .csv files."""

        def _read_sheet_rows(ws) -> list[dict[str, str]]:
            rows_iter = ws.iter_rows(values_only=True)
            headers_raw = None
            for candidate in rows_iter:
                if any(cell is not None and str(cell).strip() for cell in candidate):
                    headers_raw = candidate
                    break
            if not headers_raw:
                return []
            headers = [
                re.sub(r"[^a-z0-9]+", "_", str(h or "").strip().lower()).strip("_")
                for h in headers_raw
            ]
            out: list[dict[str, str]] = []
            for row in rows_iter:
                if not any(cell is not None and str(cell).strip() for cell in row):
                    continue
                out.append(
                    {
                        headers[i]: (str(row[i]).strip() if i < len(row) and row[i] is not None else "")
                        for i in range(len(headers))
                        if headers[i]
                    }
                )
            return out

        def _read_rows(path: Path, sheet_hint: str | None = None) -> list[dict[str, str]]:
            ext = path.suffix.lower()
            if ext in {".xlsx", ".xlsm"}:
                import openpyxl

                wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
                try:
                    ws = wb.active
                    if sheet_hint:
                        for name in wb.sheetnames:
                            if sheet_hint in name.lower():
                                ws = wb[name]
                                break
                    return _read_sheet_rows(ws)
                finally:
                    wb.close()

            with path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                return [
                    {
                        re.sub(r"[^a-z0-9]+", "_", (k or "").strip().lower()).strip("_"): (v or "").strip()
                        for k, v in row.items()
                    }
                    for row in reader
                ]

        acc_path = Path(accounts_file)
        acc_rows = _read_rows(acc_path)
        if not acc_rows:
            raise ValueError(f"The uploaded file '{acc_path.name}' appears to be empty.")

        name_keys = (
            "name",
            "account_name",
            "account",
            "company",
            "company_name",
            "customer",
            "customer_name",
            "client",
            "client_name",
            "organization",
            "org_name",
            "legal_name",
            "entity_name",
        )
        id_keys = ("account_id", "id", "acct_id", "customer_id", "client_id")

        accounts: list[AccountRecord] = []
        for idx, row in enumerate(acc_rows, start=1):
            acc_id = next((row[k] for k in id_keys if row.get(k)), f"ACC-{idx:03d}")
            name = next((row[k] for k in name_keys if row.get(k)), "")
            if not name:
                continue
            raw_aliases = row.get("aliases") or row.get("alias") or ""
            aliases = [
                a.strip()
                for a in re.split(r"[|;,]", raw_aliases)
                if a.strip()
            ]
            accounts.append(
                AccountRecord(
                    account_id=acc_id,
                    name=name,
                    aliases=aliases,
                    domain=(row.get("domain") or row.get("website") or row.get("email_domain") or "").lower(),
                    tier=row.get("tier") or row.get("account_tier") or "",
                    owner=row.get("owner") or row.get("sales_rep") or "",
                    notes=row.get("notes") or "",
                )
            )

        if not accounts:
            found_cols = list(acc_rows[0].keys())
            raise ValueError(
                f"No account names found in '{acc_path.name}'. Found columns: {found_cols}. "
                f"Expected one of: {', '.join(name_keys[:6])}."
            )

        contacts: list[ContactRecord] = []
        con_rows: list[dict[str, str]] = []
        if contacts_file and Path(contacts_file).exists():
            con_rows = _read_rows(Path(contacts_file))
        elif acc_path.suffix.lower() in {".xlsx", ".xlsm"}:
            import openpyxl

            wb = openpyxl.load_workbook(acc_path, read_only=True, data_only=True)
            try:
                for sname in wb.sheetnames:
                    if "contact" in sname.lower():
                        con_rows = _read_sheet_rows(wb[sname])
                        break
            finally:
                wb.close()

        for idx, row in enumerate(con_rows, start=1):
            cid = row.get("contact_id") or row.get("id") or f"CON-{idx:03d}"
            aid = row.get("account_id") or row.get("acct_id") or ""
            cname = row.get("name") or row.get("contact_name") or row.get("full_name") or ""
            if not cname:
                continue
            contacts.append(
                ContactRecord(
                    contact_id=cid,
                    account_id=aid,
                    name=cname,
                    email=(row.get("email") or row.get("email_address") or "").lower(),
                    title=row.get("title") or row.get("role") or "",
                )
            )

        return cls(accounts=accounts, contacts=contacts)

    def generate_candidates(
        self,
        buyer_name: str | None,
        contact_emails: list[str] | None = None,
        contact_names: list[str] | None = None,
        top_k: int = 5,
    ) -> list[AccountCandidate]:
        """Stage 9: Exact/alias + fuzzy name + domain/contact lookup returning top-K."""
        buyer_norm = normalize_company_name(buyer_name or "")
        email_domains = {
            extract_domain_from_email(e) for e in (contact_emails or []) if "@" in e
        }
        email_set = {e.lower() for e in (contact_emails or [])}
        cname_set = {c.lower() for c in (contact_names or [])}

        candidates: list[AccountCandidate] = []
        for acc in self.accounts:
            signals: list[str] = []
            acc_norm = normalize_company_name(acc.name)
            alias_norms = [normalize_company_name(al) for al in acc.aliases if al.strip()]

            # Name & alias fuzzy scoring
            name_scores = [fuzz.token_sort_ratio(buyer_norm, acc_norm) / 100.0] if buyer_norm else [0.0]
            for al_norm in alias_norms:
                if buyer_norm and al_norm:
                    name_scores.append(fuzz.token_sort_ratio(buyer_norm, al_norm) / 100.0)
            best_name_score = max(name_scores)

            if buyer_norm and buyer_norm == acc_norm:
                signals.append(f"exact_normalized_name:{acc.name}")
            elif buyer_norm and buyer_norm in alias_norms:
                signals.append(f"alias_match:{acc.name}")
            elif best_name_score >= 0.75:
                signals.append(f"fuzzy_name:{best_name_score:.2f}")

            # Domain match
            domain_match = bool(acc.domain and acc.domain in email_domains)
            if domain_match:
                signals.append(f"email_domain:{acc.domain}")

            # Contact match
            acc_contacts = self.contacts_by_account.get(acc.account_id, [])
            contact_match = any(
                (c.email and c.email in email_set) or (c.name.lower() in cname_set)
                for c in acc_contacts
            )
            if contact_match:
                signals.append("contact_record_match")

            # Combined weighted score (exact name/alias match = 0.85 base, plus domain/contact boosts)
            score = 0.85 * best_name_score + (0.10 if domain_match else 0.0) + (0.05 if contact_match else 0.0)
            score = min(1.0, round(score, 4))

            dup_group = len(set(self.norm_name_groups.get(acc_norm, []))) > 1
            if score >= 0.45 or domain_match or contact_match:
                candidates.append(
                    AccountCandidate(
                        account_id=acc.account_id,
                        account_name=acc.name,
                        domain=acc.domain,
                        score=score,
                        name_score=round(best_name_score, 4),
                        domain_match=domain_match,
                        contact_match=contact_match,
                        matched_signals=signals,
                        is_duplicate_name_group=dup_group,
                    )
                )

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates[:top_k]

    def resolve_account(
        self,
        buyer_name: str | None,
        contact_emails: list[str] | None = None,
        contact_names: list[str] | None = None,
        threshold: float = 0.78,
        margin: float = 0.08,
    ) -> AccountLinkDecision:
        """Stage 10: Rank & Disambiguate; never silently pick among duplicates or low scores."""
        if not buyer_name or not buyer_name.strip():
            return AccountLinkDecision(
                status=AccountLinkStatus.UNMATCHED,
                confidence=0.0,
                reasoning="Buyer party name is missing; cannot link to CRM account.",
                candidates=[],
            )

        candidates = self.generate_candidates(
            buyer_name=buyer_name,
            contact_emails=contact_emails,
            contact_names=contact_names,
            top_k=5,
        )

        if not candidates or candidates[0].score < threshold:
            top_info = (
                f"Best candidate '{candidates[0].account_name}' ({candidates[0].score:.2f}) below threshold {threshold:.2f}."
                if candidates
                else "No CRM candidate met minimum similarity."
            )
            return AccountLinkDecision(
                status=AccountLinkStatus.UNMATCHED,
                confidence=candidates[0].score if candidates else 0.0,
                reasoning=f"Unmatched buyer '{buyer_name}'. {top_info} Will not create CRM account silently.",
                candidates=candidates,
            )

        top1 = candidates[0]
        if len(candidates) > 1:
            top2 = candidates[1]
            # Check for close score margin OR duplicate normalized name group
            if (top1.score - top2.score) < margin or (
                top1.is_duplicate_name_group and top2.name_score >= 0.85
            ):
                return AccountLinkDecision(
                    status=AccountLinkStatus.AMBIGUOUS,
                    confidence=top1.score,
                    reasoning=(
                        f"Ambiguous match between {top1.account_id} ('{top1.account_name}', {top1.score:.2f}) "
                        f"and {top2.account_id} ('{top2.account_name}', {top2.score:.2f}). "
                        "Routing to human review instead of guessing."
                    ),
                    candidates=candidates,
                    evidence=top1.matched_signals + top2.matched_signals,
                )

        return AccountLinkDecision(
            status=AccountLinkStatus.LINKED,
            account_id=top1.account_id,
            account_name=top1.account_name,
            confidence=top1.score,
            reasoning=(
                f"Linked '{buyer_name}' to {top1.account_id} ('{top1.account_name}') "
                f"with score {top1.score:.2f} and clear margin."
            ),
            candidates=candidates,
            evidence=top1.matched_signals,
        )

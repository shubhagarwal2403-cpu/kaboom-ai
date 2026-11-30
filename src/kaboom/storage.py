"""Stage 13: Audit & Storage (SQLite + immutable JSON artifacts for IR, raw extraction, reports, and review history)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kaboom.models import (
    ContractReport,
    DocumentIR,
    HumanAction,
    IngestedDocument,
    RawExtraction,
    ReviewTask,
)


class AuditStore:
    """Persists original file metadata, DocumentIR, raw extractions, versioned reports, and review history."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = Path(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir = self.storage_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.storage_dir / "audit.db"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    document_id TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    doc_format TEXT NOT NULL,
                    ingested_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    document_status TEXT NOT NULL,
                    account_id TEXT,
                    report_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(document_id, version)
                );
                CREATE TABLE IF NOT EXISTS review_tasks (
                    task_id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    task_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS human_actions (
                    action_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    action_json TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                );
                """
            )

    def _doc_dir(self, document_id: str) -> Path:
        d = self.runs_dir / document_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save_ingested(self, doc: IngestedDocument) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO documents
                (document_id, sha256, file_name, file_path, doc_format, ingested_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    doc.document_id,
                    doc.sha256,
                    doc.file_name,
                    doc.file_path,
                    doc.doc_format.value,
                    doc.ingested_at,
                ),
            )

    def save_ir(self, doc_ir: DocumentIR) -> None:
        path = self._doc_dir(doc_ir.document_id) / "ir.json"
        path.write_text(doc_ir.model_dump_json(indent=2), encoding="utf-8")

    def load_ir(self, document_id: str) -> DocumentIR | None:
        path = self._doc_dir(document_id) / "ir.json"
        if not path.exists():
            return None
        return DocumentIR.model_validate_json(path.read_text(encoding="utf-8"))

    def save_raw_extraction(self, raw: RawExtraction) -> None:
        # Never overwrite an existing raw_extraction.json (immutability rule)
        path = self._doc_dir(raw.document_id) / "raw_extraction.json"
        if not path.exists():
            path.write_text(raw.model_dump_json(indent=2), encoding="utf-8")

    def load_raw_extraction(self, document_id: str) -> RawExtraction | None:
        path = self._doc_dir(document_id) / "raw_extraction.json"
        if not path.exists():
            return None
        return RawExtraction.model_validate_json(path.read_text(encoding="utf-8"))

    def save_report(self, report: ContractReport) -> None:
        path = self._doc_dir(report.document_id) / f"report_v{report.version}.json"
        path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        acct_id = report.account_link.account_id if report.account_link else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO reports
                (document_id, version, document_status, account_id, report_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    report.document_id,
                    report.version,
                    report.document_status.value,
                    acct_id,
                    report.model_dump_json(),
                    report.created_at,
                ),
            )

    def get_latest_report(self, document_id: str) -> ContractReport | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT report_json FROM reports
                WHERE document_id = ?
                ORDER BY version DESC LIMIT 1
                """,
                (document_id,),
            ).fetchone()
        if not row:
            return None
        return ContractReport.model_validate_json(row[0])

    def get_latest_report_by_sha256(self, sha256: str) -> ContractReport | None:
        doc_id = f"doc_{sha256[:12]}"
        return self.get_latest_report(doc_id)

    def list_latest_reports(self) -> list[ContractReport]:
        """Return the latest version of every processed ContractReport."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT r.report_json
                FROM reports r
                INNER JOIN (
                    SELECT document_id, MAX(version) AS max_v
                    FROM reports
                    GROUP BY document_id
                ) latest
                ON r.document_id = latest.document_id AND r.version = latest.max_v
                ORDER BY r.created_at DESC
                """
            ).fetchall()
        return [ContractReport.model_validate_json(r[0]) for r in rows]

    def find_prior_contract_for_account(
        self, account_id: str, exclude_doc_id: str
    ) -> ContractReport | None:
        """Stretch goal helper: locate latest processed order form for the same account."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT report_json FROM reports
                WHERE account_id = ? AND document_id != ?
                ORDER BY created_at DESC
                """,
                (account_id, exclude_doc_id),
            ).fetchall()
        for (rj,) in rows:
            rep = ContractReport.model_validate_json(rj)
            if rep.classification.doc_class.value == "SIGNED_ORDER_FORM":
                return rep
        return None

    def save_review_tasks(self, tasks: list[ReviewTask]) -> None:
        with self._connect() as conn:
            for t in tasks:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO review_tasks
                    (task_id, document_id, reason, status, task_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        t.task_id,
                        t.document_id,
                        t.reason.value,
                        t.status,
                        t.model_dump_json(),
                        t.created_at,
                    ),
                )

    def list_review_tasks(self, status: str | None = "OPEN") -> list[ReviewTask]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT task_json FROM review_tasks WHERE status = ? ORDER BY created_at ASC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT task_json FROM review_tasks ORDER BY created_at ASC"
                ).fetchall()
        return [ReviewTask.model_validate_json(r[0]) for r in rows]

    def get_review_task(self, task_id: str) -> ReviewTask | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT task_json FROM review_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return ReviewTask.model_validate_json(row[0]) if row else None

    def save_human_action(self, action: HumanAction) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO human_actions
                (action_id, task_id, document_id, action_type, reviewer, action_json, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action.action_id,
                    action.task_id,
                    action.document_id,
                    action.action_type.value,
                    action.reviewer,
                    action.model_dump_json(),
                    action.timestamp,
                ),
            )
            # Also append to human_actions.jsonl in doc dir
            log_path = self._doc_dir(action.document_id) / "human_actions.jsonl"
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(action.model_dump()) + "\n")

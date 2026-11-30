"""CLI entrypoint for Kaboom Order Form Extraction & CRM Account Linking."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from kaboom.config import PipelineConfig
from kaboom.crm import CRMIndex
from kaboom.eval_runner import run_evaluation
from kaboom.models import HumanActionType
from kaboom.pipeline import OrderFormPipeline
from kaboom.review import apply_human_action
from kaboom.storage import AuditStore

console = Console()


def _print_report(report) -> None:
    console.print(
        Panel(
            f"[bold]{report.file_name}[/bold] (id={report.document_id}, v{report.version})\n"
            f"Status: [bold cyan]{report.document_status.value}[/bold cyan] | "
            f"Class: {report.classification.doc_class.value} ({report.classification.route.value})\n\n"
            f"[italic]{report.two_line_summary}[/italic]",
            title="Contract Report",
        )
    )

    if report.terms:
        tbl = Table(title="Field Evidence Ledger")
        tbl.add_column("Field", style="bold")
        tbl.add_column("Value")
        tbl.add_column("Status")
        tbl.add_column("Page")
        tbl.add_column("Quote / Reason")
        for fname, entry in report.terms.items():
            color = "green" if entry.status.value == "PASS" else "yellow"
            tbl.add_row(
                fname,
                str(entry.normalized_value if entry.normalized_value is not None else entry.extracted_value),
                f"[{color}]{entry.status.value}[/{color}]",
                str(entry.page_number or "-"),
                (entry.exact_quote or entry.reason)[:75],
            )
        console.print(tbl)

    if report.account_link:
        al = report.account_link
        console.print(
            f"[bold]Account Link:[/bold] {al.status.value} -> "
            f"{al.account_id or 'None'} ({al.account_name or 'N/A'}) | {al.reasoning}"
        )

    if report.amendment_impact:
        console.print(f"[bold magenta]Amendment Impact:[/bold magenta] {report.amendment_impact.summary}")

    if report.review_tasks:
        open_tasks = [t for t in report.review_tasks if t.status == "OPEN"]
        if open_tasks:
            console.print(f"[bold yellow]Open Review Tasks ({len(open_tasks)}):[/bold yellow]")
            for t in open_tasks:
                console.print(f"  - [{t.task_id}] {t.reason.value}: {t.details}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kaboom", description="Kaboom Order Form Pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Process a single order form file")
    p_run.add_argument("file", help="Path to PDF/DOCX/Image file")
    p_run.add_argument("--crm-dir", default="data/crm", help="Directory with accounts.csv & contacts.csv")
    p_run.add_argument("--force", action="store_true", help="Bypass idempotency cache")
    p_run.add_argument("--json-out", help="Optional path to write ContractReport JSON")

    p_batch = sub.add_parser("batch", help="Process all documents in a folder")
    p_batch.add_argument("folder", default="data/documents", nargs="?", help="Folder of documents")
    p_batch.add_argument("--crm-dir", default="data/crm")
    p_batch.add_argument("--force", action="store_true")

    p_rev = sub.add_parser("review", help="List open human-in-the-loop review tasks")
    p_rev.add_argument("--status", default="OPEN", choices=["OPEN", "RESOLVED", "REJECTED", "ALL"])

    p_res = sub.add_parser("resolve", help="Apply a human action to a review task (Controlled Resume)")
    p_res.add_argument("task_id", help="Review task ID")
    p_res.add_argument(
        "--action",
        required=True,
        choices=[a.value for a in HumanActionType],
    )
    p_res.add_argument("--value", help="Corrected value or chosen account_id")
    p_res.add_argument("--reviewer", default="demo-reviewer")
    p_res.add_argument("--reason", default="Verified against source document")
    p_res.add_argument("--crm-dir", default="data/crm")

    p_eval = sub.add_parser("eval", help="Run evaluation against gold cases")
    p_eval.add_argument("--gold", default="eval/gold_cases.json")
    p_eval.add_argument("--crm-dir", default="data/crm")
    p_eval.add_argument("--json-out", default="eval/results.json")

    p_ui = sub.add_parser("ui", help="Launch the Web UI dashboard")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)
    if args.command == "ui":
        import uvicorn
        from kaboom.web import create_app

        console.print(f"[bold green]Starting Kaboom Web UI at http://{args.host}:{args.port}[/bold green]")
        uvicorn.run(create_app(), host=args.host, port=args.port)
        return 0
    cfg = PipelineConfig.from_env()
    store = AuditStore(cfg.storage_dir)

    if args.command == "run":
        crm = CRMIndex.from_csv_dir(args.crm_dir)
        pipeline = OrderFormPipeline(cfg, crm, store)
        report = pipeline.process_file(args.file, force=args.force)
        _print_report(report)
        if args.json_out:
            Path(args.json_out).write_text(report.model_dump_json(indent=2), encoding="utf-8")
        return 0

    if args.command == "batch":
        crm = CRMIndex.from_csv_dir(args.crm_dir)
        pipeline = OrderFormPipeline(cfg, crm, store)
        folder = Path(args.folder)
        files = sorted(
            p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in {".pdf", ".docx", ".png", ".jpg"}
        )
        for f in files:
            report = pipeline.process_file(f, force=args.force)
            _print_report(report)
        return 0

    if args.command == "review":
        status = None if args.status == "ALL" else args.status
        tasks = store.list_review_tasks(status=status)
        if not tasks:
            console.print("[green]No review tasks matching filter.[/green]")
            return 0
        tbl = Table(title=f"Review Queue ({args.status})")
        tbl.add_column("Task ID", style="bold")
        tbl.add_column("Document")
        tbl.add_column("Reason")
        tbl.add_column("Field")
        tbl.add_column("Details")
        for t in tasks:
            tbl.add_row(t.task_id, t.file_name, t.reason.value, t.target_field or "-", t.details[:80])
        console.print(tbl)
        return 0

    if args.command == "resolve":
        crm = CRMIndex.from_csv_dir(args.crm_dir)
        updated = apply_human_action(
            store=store,
            crm=crm,
            task_id=args.task_id,
            action_type=HumanActionType(args.action),
            reviewer=args.reviewer,
            reason=args.reason,
            new_value=args.value,
        )
        _print_report(updated)
        return 0

    if args.command == "eval":
        summary = run_evaluation(args.gold, args.crm_dir, config=cfg)
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(summary.model_dump_json(indent=2), encoding="utf-8")

        tbl = Table(title=f"Evaluation Summary ({summary.cases_passed}/{summary.total_cases} Passed)")
        tbl.add_column("Metric", style="bold")
        tbl.add_column("Score")
        tbl.add_row("Classification Accuracy", f"{summary.classification_accuracy:.1%}")
        tbl.add_row("Avg Field Accuracy", f"{summary.avg_field_accuracy:.1%}")
        tbl.add_row("Evidence Support Rate", f"{summary.avg_evidence_support_rate:.1%}")
        tbl.add_row("Verifier Precision", f"{summary.verifier_precision:.1%}")
        tbl.add_row("Verifier Recall", f"{summary.verifier_recall:.1%}")
        tbl.add_row("Account Link Accuracy", f"{summary.account_link_accuracy:.1%}")
        tbl.add_row("Ambiguity Handling Accuracy", f"{summary.ambiguity_handling_accuracy:.1%}")
        tbl.add_row("False Acceptance Rate", f"{summary.false_acceptance_rate:.1%}")
        tbl.add_row("False Link Rate", f"{summary.false_link_rate:.1%}")
        console.print(tbl)

        for cr in summary.case_results:
            mark = "[green]PASS[/green]" if cr.passed else "[red]FAIL[/red]"
            note_str = f" — {'; '.join(cr.notes)}" if cr.notes else ""
            console.print(f"  {mark} {cr.case_id} (field_acc={cr.field_accuracy:.0%}, ocr={cr.avg_ocr_confidence}){note_str}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

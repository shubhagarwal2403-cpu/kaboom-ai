"""FastAPI Web UI & API for Kaboom Order Form Extraction & CRM Account Linking."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from kaboom.config import PipelineConfig
from kaboom.crm import CRMIndex
from kaboom.eval_runner import run_evaluation
from kaboom.models import HumanActionType
from kaboom.pipeline import OrderFormPipeline
from kaboom.review import apply_human_action
from kaboom.storage import AuditStore

STATIC_DIR = Path(__file__).resolve().parent / "static"


class SampleRunRequest(BaseModel):
    file_name: str
    force: bool = False


class ResolveTaskRequest(BaseModel):
    action_type: HumanActionType
    reviewer: str = "ui-reviewer"
    reason: str = "Verified in Web UI"
    new_value: str | None = None


def create_app(
    crm_dir: str | Path = "data/crm",
    docs_dir: str | Path = "data/documents",
    gold_file: str | Path = "eval/gold_cases.json",
) -> FastAPI:
    app = FastAPI(title="Kaboom Order Form Extraction & CRM Linking")

    cfg = PipelineConfig.from_env()
    store = AuditStore(cfg.storage_dir)
    initial_crm = CRMIndex.from_csv_dir(crm_dir)
    state = {
        "crm": initial_crm,
        "pipeline": OrderFormPipeline(cfg, initial_crm, store),
        "crm_source": f"Default ({crm_dir})",
    }
    docs_path = Path(docs_dir)
    gold_path = Path(gold_file)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/api/sample-docs")
    def list_sample_docs():
        if not docs_path.exists():
            return {"files": []}
        files = sorted(
            p.name
            for p in docs_path.iterdir()
            if p.is_file() and p.suffix.lower() in {".pdf", ".docx", ".png", ".jpg"}
        )
        return {"files": files}

    @app.get("/api/crm/accounts")
    def list_crm_accounts():
        active_crm: CRMIndex = state["crm"]
        return {
            "crm_source": state["crm_source"],
            "account_count": len(active_crm.accounts),
            "contact_count": len(active_crm.contacts),
            "accounts": [a.model_dump() for a in active_crm.accounts],
        }

    @app.post("/api/crm/upload")
    async def upload_crm_dataset(
        accounts_file: UploadFile = File(...),
        contacts_file: UploadFile | None = File(default=None),
    ):
        crm_uploads = cfg.storage_dir / "crm_uploads"
        crm_uploads.mkdir(parents=True, exist_ok=True)
        acc_dest = crm_uploads / (accounts_file.filename or "accounts.xlsx")
        with acc_dest.open("wb") as out:
            shutil.copyfileobj(accounts_file.file, out)

        con_dest: Path | None = None
        if contacts_file is not None and contacts_file.filename:
            con_dest = crm_uploads / contacts_file.filename
            with con_dest.open("wb") as out:
                shutil.copyfileobj(contacts_file.file, out)

        try:
            new_crm = CRMIndex.from_spreadsheet_files(acc_dest, con_dest)
            if not new_crm.accounts:
                raise ValueError("No valid account rows found. Ensure columns like 'account_id' and 'name' exist.")
            state["crm"] = new_crm
            state["pipeline"] = OrderFormPipeline(cfg, new_crm, store)
            state["crm_source"] = f"Uploaded: {accounts_file.filename}" + (
                f" + {contacts_file.filename}" if contacts_file and contacts_file.filename else ""
            )
            return {
                "crm_source": state["crm_source"],
                "account_count": len(new_crm.accounts),
                "contact_count": len(new_crm.contacts),
                "accounts": [a.model_dump() for a in new_crm.accounts],
            }
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/crm/reset")
    def reset_crm_dataset():
        default_crm = CRMIndex.from_csv_dir(crm_dir)
        state["crm"] = default_crm
        state["pipeline"] = OrderFormPipeline(cfg, default_crm, store)
        state["crm_source"] = f"Default ({crm_dir})"
        return {
            "crm_source": state["crm_source"],
            "account_count": len(default_crm.accounts),
            "contact_count": len(default_crm.contacts),
            "accounts": [a.model_dump() for a in default_crm.accounts],
        }

    @app.get("/api/reports")
    def list_reports():
        reports = store.list_latest_reports()
        return {"reports": [r.model_dump() for r in reports]}

    @app.get("/api/reports/{document_id}")
    def get_report(document_id: str):
        rep = store.get_latest_report(document_id)
        if rep is None:
            raise HTTPException(status_code=404, detail="Report not found")
        doc_ir = store.load_ir(document_id)
        return {
            "report": rep.model_dump(),
            "ir_preview": doc_ir.full_text[:4000] if doc_ir else "",
        }

    @app.post("/api/process/sample")
    def process_sample(req: SampleRunRequest):
        target = docs_path / req.file_name
        if not target.exists():
            raise HTTPException(status_code=404, detail=f"Sample file not found: {req.file_name}")
        rep = state["pipeline"].process_file(target, force=req.force)
        return {"report": rep.model_dump()}

    @app.post("/api/process/batch")
    def process_batch():
        if not docs_path.exists():
            return {"processed": 0, "reports": []}
        files = sorted(
            p
            for p in docs_path.iterdir()
            if p.is_file() and p.suffix.lower() in {".pdf", ".docx", ".png", ".jpg"}
        )
        reports = [state["pipeline"].process_file(f, force=True).model_dump() for f in files]
        return {"processed": len(reports), "reports": reports}

    @app.post("/api/process/upload")
    async def process_upload(files: list[UploadFile] = File(...)):
        uploads_dir = cfg.storage_dir / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        reports = []
        for file in files:
            dest = uploads_dir / (file.filename or "uploaded_doc.pdf")
            with dest.open("wb") as out:
                shutil.copyfileobj(file.file, out)
            try:
                rep = state["pipeline"].process_file(dest, force=True)
                reports.append(rep.model_dump())
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=f"{file.filename}: {exc}") from exc
        return {"reports": reports, "report": reports[0] if reports else None}

    @app.get("/api/review")
    def list_review(status: str = "OPEN"):
        st = None if status == "ALL" else status
        tasks = store.list_review_tasks(status=st)
        return {"tasks": [t.model_dump() for t in tasks]}

    @app.post("/api/review/{task_id}/resolve")
    def resolve_review(task_id: str, req: ResolveTaskRequest):
        try:
            updated = apply_human_action(
                store=store,
                crm=state["crm"],
                task_id=task_id,
                action_type=req.action_type,
                reviewer=req.reviewer,
                reason=req.reason,
                new_value=req.new_value,
            )
            return {"report": updated.model_dump()}
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/eval")
    def run_eval():
        if not gold_path.exists():
            raise HTTPException(status_code=404, detail="gold_cases.json not found")
        summary = run_evaluation(gold_path, crm_dir, config=cfg)
        return {"summary": summary.model_dump()}

    return app

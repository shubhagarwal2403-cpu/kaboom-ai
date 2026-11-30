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
    crm = CRMIndex.from_csv_dir(crm_dir)
    pipeline = OrderFormPipeline(cfg, crm, store)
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
        return {"accounts": [a.model_dump() for a in crm.accounts]}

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
        rep = pipeline.process_file(target, force=req.force)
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
        reports = [pipeline.process_file(f).model_dump() for f in files]
        return {"processed": len(reports), "reports": reports}

    @app.post("/api/process/upload")
    async def process_upload(file: UploadFile = File(...)):
        uploads_dir = cfg.storage_dir / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        dest = uploads_dir / (file.filename or "uploaded_doc.pdf")
        with dest.open("wb") as out:
            shutil.copyfileobj(file.file, out)
        try:
            rep = pipeline.process_file(dest, force=True)
            return {"report": rep.model_dump()}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
                crm=crm,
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

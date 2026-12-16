from hmac import compare_digest

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlmodel import Session, select

from app.db.models import SyncRun, SyncRunItem
from app.db.session import Busy
from app.services.sync_pipeline import execute, redact, reserve

router = APIRouter(prefix="/sync")


@router.get("/runs/latest/log", response_class=PlainTextResponse)
def latest(request: Request):
    with Session(request.app.state.engine) as session:
        query = (
            select(SyncRun)
            .where(
                SyncRun.status.in_(["success", "failed"]),
                SyncRun.trigger_type != "demo",
            )
            .order_by(SyncRun.id.desc())
        )
        run = session.exec(query.limit(1)).first()
        cron = session.exec(query.where(SyncRun.trigger_type == "cron").limit(5)).all()
        lines = ["Recent cron runs (UTC)"]
        for old in cron:
            lines.append(
                f"#{old.id} {old.started_at.isoformat()} {old.status} | uploaded {old.uploaded_count}"
            )
        if run:
            lines.extend(
                [
                    f"\nRun #{run.id} {run.trigger_type} {run.status} {run.finished_at}",
                    run.log_output or "",
                ]
            )
        else:
            lines.append("No completed runs yet.")
        return PlainTextResponse(
            redact("\n".join(lines)), headers={"Cache-Control": "no-store"}
        )


def public_run(row):
    return {
        **row.model_dump(),
        "log_output": redact(row.log_output),
        "error_message": redact(row.error_message),
    }


@router.get("/runs")
def runs(request: Request):
    with Session(request.app.state.engine) as session:
        return [
            public_run(r)
            for r in session.exec(
                select(SyncRun).order_by(SyncRun.id.desc()).limit(100)
            )
        ]


@router.get("/runs/{run_id}")
def detail(run_id: int, request: Request):
    with Session(request.app.state.engine) as session:
        run = session.get(SyncRun, run_id)
        if not run:
            raise HTTPException(404, "Run not found")
        items = session.exec(
            select(SyncRunItem)
            .where(SyncRunItem.sync_run_id == run_id)
            .order_by(SyncRunItem.id)
        )
        return {
            **public_run(run),
            "sync_run_items": [
                {**item.model_dump(), "detail": redact(item.detail)} for item in items
            ],
        }


@router.post("/trigger", status_code=202)
def trigger(
    request: Request, background: BackgroundTasks, x_admin_key: str = Header("")
):
    state = request.app.state
    key = state.settings.admin_api_key
    if not key:
        raise HTTPException(503, "Manual sync disabled.")
    if not compare_digest(key.get_secret_value().encode(), x_admin_key.encode()):
        raise HTTPException(403, "Invalid admin key.")
    if not state.settings.api_key:
        raise HTTPException(503, "Configure Gemini before syncing.")
    try:
        run_id, lease = reserve(state.engine, state.settings, "manual")
    except Busy:
        raise HTTPException(409, "Another sync is running.") from None
    try:
        background.add_task(execute, state.engine, state.settings, run_id, lease)
    except Exception:
        lease.close()
        raise
    return {"run_id": run_id}

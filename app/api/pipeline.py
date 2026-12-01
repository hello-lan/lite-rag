"""任务接口：按 tasks.yaml 提交任务、查询进度、取消、历史记录，以及上传。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.deps import AppState
from app.services import explorer, uploader
from lite_rag import schema as schema_mod
from lite_rag import tasks as tasks_mod
from lite_rag.config import resolve_path


class TaskRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, Any] = Field(default_factory=dict, description="任务参数，键来自 tasks.yaml 的 params")


class JobResponse(BaseModel):
    job_id: str
    job: dict[str, Any]


class UploadResponse(BaseModel):
    stock_code: str
    filename: str
    path: str
    size: int
    year: int | None = None
    overwritten: bool = False
    warning: str | None = None


def _param_payload(defined: tasks_mod.ParamDef) -> dict[str, Any]:
    return {
        "name": defined.name,
        "label": defined.label,
        "type": defined.type,
        "flag": defined.flag,
        "required": defined.required,
        "repeat": defined.repeat,
        "values": list(defined.values),
        "min": defined.minimum,
        "max": defined.maximum,
        "default": defined.default,
        "help": defined.help,
    }


def _task_payload(task: tasks_mod.TaskDef) -> dict[str, Any]:
    return {
        "id": task.id,
        "label": task.label,
        "stage": task.stage,
        "kind": task.kind,
        "builtin": task.builtin,
        "description": task.description,
        "target": task.target,
        "command": list(task.command),
        "args": list(task.args),
        "params": [_param_payload(item) for item in task.params.values()],
        "inputs": list(task.inputs),
        "outputs": list(task.outputs),
        "requires": list(task.requires),
        "inputs_count": tasks_mod.count_files(task.inputs),
        "outputs_count": tasks_mod.count_files(task.outputs),
    }


def build_pipeline_router(state: AppState) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["pipeline"])

    # ---- 任务定义 ----
    @router.get("/tasks")
    def list_tasks() -> dict[str, Any]:
        try:
            tasks = tasks_mod.load_tasks()
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        items = [_task_payload(task) for task in tasks.items.values()]
        return {
            "path": str(tasks.path),
            "stages": list(tasks.stages),
            "tasks": items,
        }

    @router.post("/tasks/{task_id}", response_model=JobResponse)
    def run_task(task_id: str, body: TaskRunRequest) -> dict[str, Any]:
        try:
            task = tasks_mod.load_tasks().get(task_id)
            tasks_mod.normalize_values(task, body.values)
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if task.kind == "builtin" and task.builtin == "upload":
            raise HTTPException(status_code=400, detail="上传请用 /api/upload 直接传文件")
        job = state.jobs.submit_task(task_id, body.values)
        return {"job_id": job.id, "job": job.snapshot(since=None)}

    # ---- 流水线状态 ----
    @router.get("/pipeline/status")
    def pipeline_status(refresh: bool = Query(default=False)) -> dict[str, Any]:
        """概览驾驶舱、流程条和预检共用。refresh=true 跳过服务端缓存。"""
        from lite_rag import status as status_mod

        try:
            return status_mod.status(state.cfg, use_cache=not refresh)
        except status_mod.WorkflowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---- 上传 ----
    @router.post("/upload", response_model=UploadResponse)
    def upload(
        file: UploadFile = File(...),
        stock_code: str = Form(...),
        overwrite: bool = Form(False),
    ) -> dict[str, Any]:
        try:
            return uploader.upload_pdf(
                state.cfg,
                stock_code=stock_code,
                filename=file.filename or "",
                stream=file.file,
                overwrite=overwrite,
            )
        except uploader.UploadConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except uploader.UploadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            file.file.close()

    @router.get("/uploads")
    def uploads(stock_code: str | None = Query(default=None)) -> dict[str, Any]:
        files = uploader.list_uploads(state.cfg, stock_code)
        return {"count": len(files), "files": files}

    # ---- 任务 ----
    @router.get("/jobs")
    def list_jobs(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        return {"jobs": [job.snapshot(since=None) for job in state.jobs.jobs(limit=limit)]}

    @router.get("/runs")
    def list_runs(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        return {"runs": state.jobs.history(limit=limit)}

    @router.get("/jobs/{job_id}")
    def get_job(job_id: str, since: int | None = Query(default=None, ge=0)) -> dict[str, Any]:
        job = state.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return job.snapshot(since=since)

    @router.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        job = state.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        ok = job.cancel()
        return {"cancelled": ok, "job": job.snapshot(since=None)}

    # ---- 表单元数据 ----
    @router.get("/options")
    def options() -> dict[str, Any]:
        try:
            tasks = tasks_mod.load_tasks()
        except tasks_mod.TaskError:
            tasks = None
        return {
            "scopes": [
                {"name": name, "label": item.label, "types": dict(item.types)}
                for name, item in schema_mod.load_schema().scopes.items()
            ],
            "tasks": [
                {"id": task.id, "label": task.label, "stage": task.stage}
                for task in (tasks.items.values() if tasks else [])
            ],
            "limits": {
                "max_upload_mb": (state.cfg.get("app") or {}).get("max_upload_mb", 200),
                "page_size": (state.cfg.get("app") or {}).get("page_size", 50),
            },
        }

    # ---- 文件对照，供数据准备页预览 ----
    @router.get("/sources")
    def list_sources(stock_code: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            return explorer.sources(state.cfg, stock_code)
        except explorer.ExplorerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router

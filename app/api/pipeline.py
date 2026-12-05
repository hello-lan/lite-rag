"""任务接口：按 tasks.yaml 提交任务、查询进度、取消、历史记录，以及上传。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.deps import AppState
from app.services import directories, explorer, files, uploader
from common.config import resolve_path
from lite_rag import schema as schema_mod
from lite_rag.ingest import check_split_directory
from workflow import tasks as tasks_mod


class TaskRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: dict[str, Any] = Field(default_factory=dict, description="任务参数，键来自 tasks.yaml 的 params")


class TaskParamPayload(BaseModel):
    """页面提交的参数定义，字段与 tasks.yaml 的 params 一一对应。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    label: str = ""
    type: str = "text"
    flag: str = ""
    required: bool = False
    repeat: bool = False
    values: list[str] = Field(default_factory=list)
    min: float | None = None
    max: float | None = None
    default: Any = None
    help: str = ""


class TaskWriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str = ""
    stage: str = "prepare"
    description: str = ""
    script: str
    args: list[str] = Field(default_factory=list)
    params: list[TaskParamPayload] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list)
    input_extensions: list[str] = Field(default_factory=list)
    dedupe_inputs: bool = False


class ScriptInspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script: str


class IngestPrecheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    directory: str = Field(default="corpus/03_splited", min_length=1)
    knowledge_base: str = Field(min_length=1)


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


def _task_payload(task: tasks_mod.TaskDef, base_ids: set[str] | None = None) -> dict[str, Any]:
    keys = base_ids or set()
    return {
        "id": task.id,
        "label": task.label,
        "stage": task.stage,
        "kind": task.kind,
        "builtin": task.builtin,
        "source": task.source,
        "editable": task.kind == "script",
        "file_worker": task.file_worker,
        "overridden": task.source == "local" and task.id in keys,
        "description": task.description,
        "target": task.target,
        "command": list(task.command),
        "args": list(task.args),
        "params": [_param_payload(item) for item in task.params.values()],
        "inputs": list(task.inputs),
        "outputs": list(task.outputs),
        "requires": list(task.requires),
        "input_extensions": list(task.input_extensions),
        "dedupe_inputs": task.dedupe_inputs,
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
            base = tasks_mod.load_tasks(path=tasks_mod.DEFAULT_TASKS_PATH)
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        base_ids = set(base.items)
        items = [_task_payload(task, base_ids) for task in tasks.items.values()]
        return {
            "path": str(tasks.path),
            "local_path": str(tasks_mod.local_tasks_path()),
            "stages": list(tasks.stages),
            "tasks": items,
        }

    def _invalidate_status() -> None:
        try:
            from workflow import status as status_mod

            status_mod.invalidate()
        except Exception:  # noqa: BLE001 - 缓存失效失败不影响保存结果
            pass

    def _task_raw(body: TaskWriteRequest) -> dict[str, Any]:
        task_id = body.id.strip()
        if not task_id:
            raise HTTPException(status_code=400, detail="任务 id 不能为空")
        raw: dict[str, Any] = {
            "id": task_id,
            "kind": "script",
            "stage": body.stage.strip() or "prepare",
            "label": body.label.strip() or task_id,
            "command": [body.script.replace("\\", "/").strip()],
        }
        if body.description.strip():
            raw["description"] = body.description.strip()
        args = [str(item).strip() for item in body.args if str(item).strip()]
        if args:
            raw["args"] = args

        params: dict[str, Any] = {}
        for index, item in enumerate(body.params, start=1):
            name = item.name.strip()
            if not name:
                raise HTTPException(status_code=400, detail=f"第 {index} 个参数缺少 name")
            if item.type not in tasks_mod.PARAM_TYPES:
                raise HTTPException(
                    status_code=400,
                    detail=f"{name}.type 只能是 {'、'.join(tasks_mod.PARAM_TYPES)}",
                )
            entry: dict[str, Any] = {"label": (item.label or name).strip(), "type": item.type}
            if item.flag.strip():
                entry["flag"] = item.flag.strip()
            if item.required:
                entry["required"] = True
            if item.repeat:
                entry["repeat"] = True
            values = [value.strip() for value in item.values if value.strip()]
            if values:
                entry["values"] = values
            if item.min is not None:
                entry["min"] = int(item.min) if float(item.min).is_integer() else item.min
            if item.max is not None:
                entry["max"] = int(item.max) if float(item.max).is_integer() else item.max
            if item.default not in (None, ""):
                entry["default"] = item.default
            if item.help.strip():
                entry["help"] = item.help.strip()
            params[name] = entry
        if params:
            raw["params"] = params

        for key, values in (
            ("inputs", body.inputs),
            ("outputs", body.outputs),
            ("requires", body.requires),
            ("input_extensions", body.input_extensions),
        ):
            cleaned = [value.strip() for value in values if value.strip()]
            if cleaned:
                raw[key] = cleaned
        if body.dedupe_inputs:
            raw["dedupe_inputs"] = True
        return raw

    @router.get("/scripts")
    def list_scripts() -> dict[str, Any]:
        return {"scripts": tasks_mod.list_scripts()}

    @router.post("/scripts/inspect")
    def inspect_script(body: ScriptInspectRequest) -> dict[str, Any]:
        try:
            return tasks_mod.inspect_script(body.script)
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/ingest/precheck")
    def ingest_precheck(body: IngestPrecheckRequest) -> dict[str, Any]:
        try:
            return check_split_directory(state.cfg, body.directory, body.knowledge_base)
        except (ValueError, schema_mod.SchemaError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/ingest/directories")
    def ingest_directories(
        path: str = Query(default="", description="预切分目录内的相对目录")
    ) -> dict[str, Any]:
        try:
            return directories.list_import_directories(state.cfg, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/files")
    def project_files(
        path: str = Query(default="", description="项目内的文件或目录路径")
    ) -> dict[str, Any]:
        try:
            return files.list_project_files(state.cfg, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/tasks")
    def create_task(body: TaskWriteRequest) -> dict[str, Any]:
        try:
            if body.id.strip() in tasks_mod.load_tasks().items:
                raise tasks_mod.TaskError(f"任务 {body.id.strip()} 已存在，请换一个 id 或直接编辑")
            task = tasks_mod.save_local_task(_task_raw(body))
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _invalidate_status()
        return _task_payload(task)

    @router.put("/tasks/{task_id}")
    def update_task(task_id: str, body: TaskWriteRequest) -> dict[str, Any]:
        if body.id.strip() != task_id:
            raise HTTPException(status_code=400, detail="任务 id 不能修改")
        try:
            task = tasks_mod.save_local_task(_task_raw(body), original_id=task_id)
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _invalidate_status()
        return _task_payload(task)

    @router.delete("/tasks/{task_id}")
    def delete_task(task_id: str) -> dict[str, Any]:
        try:
            task = tasks_mod.load_tasks().items.get(task_id)
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task.source != "local":
            raise HTTPException(status_code=400, detail="只能删除 tasks.local.yaml 里的本地任务")
        try:
            tasks_mod.delete_local_task(task_id)
        except tasks_mod.TaskError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _invalidate_status()
        return {"deleted": task_id}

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
        from workflow import status as status_mod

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
            "defaults": {
                "split_dir": (state.cfg.get("paths") or {}).get(
                    "split_dir", "corpus/03_splited"
                ),
            },
        }

    # ---- 文件对照，供语料准备页预览 ----
    @router.get("/sources")
    def list_sources(stock_code: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            return explorer.sources(state.cfg, stock_code)
        except explorer.ExplorerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router

"""流水线任务接口：下载、上传、切分、导入，以及任务状态查询。"""

from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.deps import AppState
from app.services import explorer, downloader, ingester, splitter, uploader, workflow
from app.services.jobs import Job
from scripts.download_report import REPORT_PROFILES


class DownloadRequest(BaseModel):
    codes: str = Field(description="股票代码，逗号或换行分隔")
    start_year: int | None = Field(default=None, ge=1900, le=2100)
    end_year: int | None = Field(default=None, ge=1900, le=2100)
    report_type: str = Field(default="annual", description="材料类型，目前支持 annual")
    category: str | None = Field(default=None, description="年报 / 半年报 / 季报")
    delay: float | None = Field(default=None, ge=0, le=30, description="每只股票之间的等待秒数")
    preferred_source: str | None = Field(default=None, description="优先数据源：cninfo / eastmoney / sina")
    max_results: int | None = Field(default=None, ge=1, le=200)


class SplitRequest(BaseModel):
    codes: list[str] = Field(default_factory=list, description="只切这些股票代码，空表示全部")
    dump_segments: bool = Field(default=False, description="写出书签切段中间 Markdown")
    skip_existing: bool = Field(default=True, description="跳过已存在且不比 PDF 旧的 JSON")


class IngestRequest(BaseModel):
    mode: Literal["normal", "check", "bm25_only"] = "normal"
    force: bool = False
    split_scope: Literal["annual", "all"] = "annual"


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


def _snapshot(job: Job) -> dict[str, Any]:
    return job.snapshot(since=None)


def build_pipeline_router(state: AppState) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["pipeline"])

    # ---- 表单元数据 ----
    @router.get("/options")
    def options() -> dict[str, Any]:
        annual = REPORT_PROFILES["annual"]
        return {
            "categories": list(annual["categories"]),
            "report_types": ["annual"],
            "sources": ["cninfo", "eastmoney", "sina"],
            "ingest_modes": ingester.MODES,
            "scopes": list(state.scopes),
            "limits": {
                "max_upload_mb": (state.cfg.get("app") or {}).get("max_upload_mb", 200),
                "page_size": (state.cfg.get("app") or {}).get("page_size", 50),
            },
        }

    # ---- 流水线状态 ----
    @router.get("/pipeline/status")
    def pipeline_status(refresh: bool = Query(default=False)) -> dict[str, Any]:
        """概览驾驶舱、流程条和导入预检共用。refresh=true 跳过服务端缓存。"""
        try:
            return workflow.status(state.cfg, use_cache=not refresh)
        except workflow.WorkflowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---- 下载 ----
    @router.post("/download", response_model=JobResponse)
    def submit_download(body: DownloadRequest) -> dict[str, Any]:
        from scripts.download_report import parse_stock_codes

        raw_codes = [part for part in re.split(r"[,;\s，、]+", body.codes.strip()) if part]
        try:
            codes = parse_stock_codes(",".join(raw_codes))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if body.report_type not in REPORT_PROFILES:
            raise HTTPException(status_code=400, detail=f"不认识的材料类型: {body.report_type}")
        if body.report_type != "annual":
            raise HTTPException(status_code=400, detail="首期只支持年报 / 定期报告（annual）")
        categories = REPORT_PROFILES[body.report_type]["categories"]
        if body.category and body.category not in categories:
            raise HTTPException(
                status_code=400,
                detail=f"类别只能是 {'、'.join(categories)}",
            )
        if body.start_year and body.end_year and body.start_year > body.end_year:
            raise HTTPException(status_code=400, detail="开始年份不能大于结束年份")

        params = body.model_dump()
        params["codes"] = ",".join(codes)
        job = state.jobs.submit(
            "download",
            lambda j, p: downloader.run_download(j, state.cfg, p),
            params,
        )
        return {"job_id": job.id, "job": _snapshot(job)}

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

    # ---- 切分 ----
    @router.post("/split", response_model=JobResponse)
    def submit_split(body: SplitRequest) -> dict[str, Any]:
        codes = [code.strip() for code in body.codes if code.strip()]
        for code in codes:
            if len(code) != 6 or not code.isdigit():
                raise HTTPException(status_code=400, detail=f"股票代码需要是 6 位数字: {code}")
        params = body.model_dump()
        params["codes"] = codes
        job = state.jobs.submit(
            "split",
            lambda j, p: splitter.run_split(j, state.cfg, p),
            params,
        )
        return {"job_id": job.id, "job": _snapshot(job)}

    # ---- 导入 ----
    @router.post("/ingest", response_model=JobResponse)
    def submit_ingest(body: IngestRequest) -> dict[str, Any]:
        params = body.model_dump()
        job = state.jobs.submit(
            "ingest",
            lambda j, p: ingester.run_ingest(j, state.cfg, p, state.jobs.set_index_busy),
            params,
        )
        return {"job_id": job.id, "job": _snapshot(job)}

    # ---- 任务 ----
    @router.get("/jobs")
    def list_jobs(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        return {"jobs": [job.snapshot(since=None) for job in state.jobs.jobs(limit=limit)]}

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

    # ---- 文件对照，供切分页预览 ----
    @router.get("/sources")
    def list_sources(stock_code: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            return explorer.sources(state.cfg, stock_code)
        except explorer.ExplorerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router

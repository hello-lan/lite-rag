"""数据浏览接口：sqlite chunk 表、Chroma collection、语料总览。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.deps import AppState
from app.services import explorer


def build_data_router(state: AppState) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["data"])

    def _guard(fn, *args, **kwargs) -> Any:
        try:
            return fn(state.cfg, *args, **kwargs)
        except explorer.ExplorerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/stats")
    def stats() -> dict[str, Any]:
        return _guard(explorer.overview)

    @router.get("/sqlite/stats")
    def sqlite_stats() -> dict[str, Any]:
        return _guard(explorer.db_stats)

    @router.get("/sqlite/rows")
    def sqlite_rows(
        scope: str = Query(..., description="financial_report / investor_materials / knowledge"),
        page: int = Query(default=1, ge=1),
        size: int = Query(default=50, ge=1, le=200),
        q: str = Query(default=""),
        doc_type: str = Query(default=""),
        stock_code: str = Query(default=""),
        source_doc_id: str = Query(default=""),
    ) -> dict[str, Any]:
        return _guard(
            explorer.list_rows,
            scope=scope,
            page=page,
            size=size,
            q=q,
            doc_type=doc_type,
            stock_code=stock_code,
            source_doc_id=source_doc_id,
        )

    @router.get("/sqlite/docs")
    def sqlite_docs(
        scope: str = Query(...),
        q: str = Query(default=""),
        limit: int = Query(default=500, ge=1, le=2000),
    ) -> dict[str, Any]:
        return _guard(explorer.list_docs, scope=scope, q=q, limit=limit)

    @router.get("/chroma/collections")
    def chroma_collections() -> dict[str, Any]:
        return _guard(explorer.chroma_collections)

    @router.get("/chroma/collections/{name}/items")
    def chroma_items(
        name: str,
        limit: int = Query(default=20, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return _guard(explorer.chroma_items, name=name, limit=limit, offset=offset)

    return router

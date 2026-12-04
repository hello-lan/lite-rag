"""库内检视接口：sqlite chunk 表、Chroma collection、语料总览。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.deps import AppState
from app.schemas import SCOPE_MODELS, models_stale
from app.services import explorer, overview as overview_service
from lite_rag import schema as schema_mod
from lite_rag.config import resolve_path


def _model_fields(scope: str) -> frozenset[str]:
    """启动时按 schema.yaml 生成的请求模型里有哪些字段。"""
    models = SCOPE_MODELS.get(scope)
    if not models:
        return frozenset()
    return frozenset(models["query_request"].model_fields)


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

    @router.get("/overview")
    def overview(refresh: bool = Query(default=False)) -> dict[str, Any]:
        """成果概览专用聚合；单类数据不可用时仍返回其余内容。"""
        try:
            recent_runs = state.jobs.history(limit=5)
        except Exception:  # noqa: BLE001 - 运行记录失败不应拖垮成果页
            recent_runs = []
        return overview_service.summary(
            state.cfg,
            refresh=refresh,
            recent_runs=recent_runs,
        )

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
        metadata: str = Query(default=""),
        order: str = Query(default="id"),
        direction: str = Query(default="asc"),
        chunk_id: int | None = Query(default=None, ge=1),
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
            metadata=metadata,
            order=order,
            direction=direction,
            chunk_id=chunk_id,
        )

    @router.get("/sqlite/docs")
    def sqlite_docs(
        scope: str = Query(...),
        q: str = Query(default=""),
        page: int = Query(default=1, ge=1),
        size: int = Query(default=20, ge=1, le=200),
        limit: int | None = Query(default=None, ge=1, le=2000),
        doc_type: str = Query(default=""),
        stock_code: str = Query(default=""),
        metadata: str = Query(default=""),
    ) -> dict[str, Any]:
        effective_size = limit if limit is not None else size
        return _guard(
            explorer.list_docs,
            scope=scope,
            q=q,
            page=page,
            size=effective_size,
            doc_type=doc_type,
            stock_code=stock_code,
            metadata=metadata,
        )

    @router.get("/schema")
    def schema_detail() -> dict[str, Any]:
        try:
            loaded = schema_mod.load_schema()
        except schema_mod.SchemaError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        db_path = resolve_path(state.cfg, state.cfg["paths"]["meta_db"])
        try:
            plan = schema_mod.plan_ddl(db_path)
            lines = plan.describe()
            changes = len(plan.changes)
            destructive = plan.destructive
        except schema_mod.SchemaError as exc:
            lines = [str(exc)]
            changes = 0
            destructive = False
        scopes = []
        for name, item in loaded.scopes.items():
            active = _model_fields(name)
            scopes.append(
                {
                    "name": name,
                    "label": item.label,
                    "table": item.table,
                    "collection": item.collection,
                    "bm25": item.bm25,
                    "types": [{"value": key, "label": value} for key, value in item.types.items()],
                    "fields": [
                        {
                            "name": defined.name,
                            "label": defined.label,
                            "role": defined.role,
                            "type": defined.type,
                            "filterable": defined.role == "meta",
                            # 启动时生成的请求模型认不认识这个字段（页面据此决定要不要渲染筛选控件）。
                            "active": defined.name in active,
                            "values": dict(defined.values),
                            "pattern": defined.pattern,
                            "min": defined.minimum,
                            "max": defined.maximum,
                        }
                        for defined in item.fields.values()
                    ],
                    "chroma_fields": list(item.chroma_fields),
                    "index_columns": list(item.index_columns),
                    "embed_field": item.embed_field,
                }
            )
        return {
            "path": str(loaded.path),
            "scopes": scopes,
            "plan": {"lines": lines, "changes": changes, "destructive": destructive},
            # 查询接口的模型是启动时按 schema.yaml 生成的；改过文件就得重启才生效。
            "models_stale": models_stale(),
        }

    @router.get("/chroma/collections")
    def chroma_collections() -> dict[str, Any]:
        return _guard(explorer.chroma_collections)

    @router.get("/chroma/collections/{name}/items")
    def chroma_items(
        name: str,
        limit: int = Query(default=20, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        q: str = Query(default=""),
        id: str = Query(default=""),
        metadata: str = Query(default=""),
    ) -> dict[str, Any]:
        return _guard(
            explorer.chroma_items,
            name=name,
            limit=limit,
            offset=offset,
            q=q,
            item_id=id,
            metadata=metadata,
        )

    return router

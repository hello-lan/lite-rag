"""检索与回答接口：每个语料一条 /<scope>/retrieve 与 /<scope>/query。

筛选字段来自 schema.yaml（role: meta），加字段不需要改这里。
"""

import copy
from typing import Any

from fastapi import APIRouter, HTTPException

from app.deps import AppState
from app.responses import UTF8JSONResponse, exit_message
from app.schemas import SCOPE_MODELS, hit_keys
from lite_rag import schema as schema_mod
from lite_rag.answer import generate_answer
from lite_rag.config import resolve_path
from lite_rag.search import retrieve
from lite_rag.store import keep_model_loaded, model_is_loaded

_INDEX_BUSY_DETAIL = "向量化入库正在进行（采集 / 切分 / 导入任务执行中），请稍后重试"


def _project_hits(hits: list[dict], keys) -> list[dict]:
    return [{key: hit[key] for key in keys if key in hit} for hit in hits]


def build_query_router(state: AppState) -> APIRouter:
    cfg = state.cfg
    router = APIRouter()
    query_lock = state.query_lock

    def _guard() -> None:
        if state.jobs.index_busy:
            raise HTTPException(status_code=503, detail=_INDEX_BUSY_DETAIL)

    def _prepare(body) -> dict:
        prepared = copy.deepcopy(cfg)
        if body.mode is not None:
            prepared["retrieval"]["mode"] = body.mode
        if body.top_k is not None:
            prepared["retrieval"]["top_k"] = body.top_k
        return prepared

    def _filters(body, scope: str) -> dict[str, Any]:
        item = schema_mod.scope(scope)
        filters: dict[str, Any] = {"scope": scope}
        doc_type = getattr(body, "doc_type", None)
        if doc_type:
            filters["doc_type"] = doc_type
        for name in item.meta_fields:
            value = getattr(body, name, None)
            if value not in (None, ""):
                filters[name] = value
        return filters

    def _chosen_output(body, prepared: dict) -> str:
        if getattr(body, "output", None) is not None:
            return body.output
        return "both" if prepared["llm"].get("enabled") else "hits"

    def _retrieve_hits(prepared: dict, body, scope: str) -> list[dict]:
        try:
            return retrieve(prepared, body.question, **_filters(body, scope))
        except SystemExit as exc:
            raise HTTPException(status_code=400, detail=exit_message(exc)) from exc

    def _query_content(body, scope: str, keys) -> tuple[dict, int]:
        prepared = _prepare(body)
        chosen = _chosen_output(body, prepared)
        selected = hit_keys(body.hit_fields, keys)
        with query_lock:
            try:
                raw_hits = _retrieve_hits(prepared, body, scope)
            except HTTPException:
                raise
            hits = _project_hits(raw_hits, selected)
            answer: str | None = None
            if chosen in ("answer", "both"):
                try:
                    answer = generate_answer(prepared, body.question, raw_hits)
                except SystemExit as exc:
                    return (
                        {
                            "detail": exit_message(exc),
                            "collection": scope,
                            "mode": prepared["retrieval"]["mode"],
                            "output": chosen,
                            "hits": hits,
                        },
                        502,
                    )
        content: dict[str, Any] = {
            "question": body.question,
            "collection": scope,
            "mode": prepared["retrieval"]["mode"],
            "output": chosen,
        }
        if chosen != "answer":
            content["hits"] = hits
        if chosen in ("answer", "both"):
            content["answer"] = answer
        return content, 200

    def _register(scope: str, models: dict[str, Any]) -> None:
        reconcile_request = models["retrieve_request"]
        query_request = models["query_request"]
        keys = models["hit_keys"]

        @router.post(
            f"/{scope}/retrieve",
            response_model=models["retrieve_response"],
            name=f"retrieve_{scope}",
        )
        def retrieve_route(body: reconcile_request):  # type: ignore[valid-type]
            _guard()
            prepared = _prepare(body)
            with query_lock:
                raw_hits = _retrieve_hits(prepared, body, scope)
            hits = _project_hits(raw_hits, hit_keys(body.hit_fields, keys))
            return UTF8JSONResponse(
                content={
                    "question": body.question,
                    "collection": scope,
                    "mode": prepared["retrieval"]["mode"],
                    "hits": hits,
                }
            )

        @router.post(f"/{scope}/query", response_model=models["query_response"], name=f"query_{scope}")
        def query_route(body: query_request):  # type: ignore[valid-type]
            _guard()
            content, status = _query_content(body, scope, keys)
            return UTF8JSONResponse(status_code=status, content=content)

    for scope, models in SCOPE_MODELS.items():
        _register(scope, models)

    @router.get("/health")
    def health() -> dict:
        db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
        active = state.jobs.active()
        return {
            "status": "ok",
            "index_ready": db_path.is_file(),
            "keep_in_memory": keep_model_loaded(cfg),
            "model_loaded": model_is_loaded(),
            "index_busy": state.jobs.index_busy,
            "active_job": active.snapshot() if active is not None else None,
        }

    return router


__all__ = ["build_query_router"]

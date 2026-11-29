"""检索与回答接口。knowledge、financial_report、investor_materials 分路径，请求字段不混用。"""

from __future__ import annotations

import copy
from typing import Any

from fastapi import APIRouter, HTTPException

from app.deps import AppState
from app.responses import UTF8JSONResponse, exit_message
from app.schemas import (
    FILING_HIT_KEYS,
    INVESTOR_HIT_KEYS,
    KNOWLEDGE_HIT_KEYS,
    FilingQueryRequest,
    FilingQueryResponse,
    FilingRetrieveRequest,
    FilingRetrieveResponse,
    InvestorMaterialsQueryRequest,
    InvestorMaterialsQueryResponse,
    InvestorMaterialsRetrieveRequest,
    InvestorMaterialsRetrieveResponse,
    KnowledgeQueryRequest,
    KnowledgeQueryResponse,
    KnowledgeRetrieveRequest,
    KnowledgeRetrieveResponse,
    QueryBody,
    RetrieveBody,
    hit_keys,
)
from lite_rag.answer import generate_answer
from lite_rag.config import resolve_path
from lite_rag.search import retrieve
from lite_rag.store import keep_model_loaded, model_is_loaded

_INDEX_BUSY_DETAIL = "索引正在更新（下载 / 切分 / 导入任务执行中），请稍后重试"


def _project_hits(hits: list[dict], keys) -> list[dict]:
    return [{key: hit[key] for key in keys if key in hit} for hit in hits]


def build_query_router(state: AppState) -> APIRouter:
    cfg = state.cfg
    router = APIRouter()
    query_lock = state.query_lock

    def _guard() -> None:
        if state.jobs.index_busy:
            raise HTTPException(status_code=503, detail=_INDEX_BUSY_DETAIL)

    def _prepare(body: RetrieveBody) -> dict:
        prepared = copy.deepcopy(cfg)
        if body.mode is not None:
            prepared["retrieval"]["mode"] = body.mode
        if body.top_k is not None:
            prepared["retrieval"]["top_k"] = body.top_k
        return prepared

    def _retrieve_hits(prepared: dict, body: RetrieveBody) -> list[dict]:
        if isinstance(body, KnowledgeRetrieveRequest):
            filters = {
                "scope": "knowledge",
                "doc_type": body.doc_type,
                "figure": body.figure,
                "occasion": body.occasion,
                "year": body.year,
            }
        elif isinstance(body, InvestorMaterialsRetrieveRequest):
            filters = {
                "scope": "investor_materials",
                "doc_type": body.doc_type,
                "stock_name": body.stock_name,
                "stock_code": body.stock_code,
                "year": body.year,
            }
        else:
            filters = {
                "scope": "financial_report",
                "doc_type": "filing",
                "stock_name": body.stock_name,
                "stock_code": body.stock_code,
                "period": body.period,
                "section": body.section,
                "entity": body.entity,
            }
        try:
            return retrieve(prepared, body.question, **filters)
        except SystemExit as exc:
            raise HTTPException(status_code=400, detail=exit_message(exc)) from exc

    def _chosen_output(body: QueryBody, prepared: dict) -> str:
        if body.output is not None:
            return body.output
        return "both" if prepared["llm"].get("enabled") else "hits"

    def _run(body: RetrieveBody, keys) -> tuple[dict, list[dict], list[dict]]:
        prepared = _prepare(body)
        selected = hit_keys(body.hit_fields, keys)
        with query_lock:
            raw_hits = _retrieve_hits(prepared, body)
            hits = _project_hits(raw_hits, selected)
        return prepared, raw_hits, hits

    def _query_content(
        body: QueryBody,
        collection: str,
        keys,
    ) -> tuple[dict, int]:
        prepared = _prepare(body)
        chosen = _chosen_output(body, prepared)
        selected = hit_keys(body.hit_fields, keys)
        with query_lock:
            try:
                raw_hits = _retrieve_hits(prepared, body)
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
                            "collection": collection,
                            "mode": prepared["retrieval"]["mode"],
                            "output": chosen,
                            "hits": hits,
                        },
                        502,
                    )
        content: dict[str, Any] = {
            "question": body.question,
            "collection": collection,
            "mode": prepared["retrieval"]["mode"],
            "output": chosen,
        }
        if chosen != "answer":
            content["hits"] = hits
        if chosen in ("answer", "both"):
            content["answer"] = answer
        return content, 200

    # ---- health ----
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

    # ---- knowledge ----
    @router.post("/knowledge/retrieve", response_model=KnowledgeRetrieveResponse)
    def retrieve_knowledge(body: KnowledgeRetrieveRequest) -> UTF8JSONResponse:
        _guard()
        prepared, _raw, hits = _run(body, KNOWLEDGE_HIT_KEYS)
        return UTF8JSONResponse(
            content={
                "question": body.question,
                "collection": "knowledge",
                "mode": prepared["retrieval"]["mode"],
                "hits": hits,
            }
        )

    @router.post("/knowledge/query", response_model=KnowledgeQueryResponse)
    def query_knowledge(body: KnowledgeQueryRequest) -> UTF8JSONResponse:
        _guard()
        content, status = _query_content(body, "knowledge", KNOWLEDGE_HIT_KEYS)
        return UTF8JSONResponse(status_code=status, content=content)

    # ---- financial_report ----
    @router.post("/financial_report/retrieve", response_model=FilingRetrieveResponse)
    def retrieve_financial_report(body: FilingRetrieveRequest) -> UTF8JSONResponse:
        _guard()
        prepared, _raw, hits = _run(body, FILING_HIT_KEYS)
        return UTF8JSONResponse(
            content={
                "question": body.question,
                "collection": "financial_report",
                "mode": prepared["retrieval"]["mode"],
                "hits": hits,
            }
        )

    @router.post("/financial_report/query", response_model=FilingQueryResponse)
    def query_financial_report(body: FilingQueryRequest) -> UTF8JSONResponse:
        _guard()
        content, status = _query_content(body, "financial_report", FILING_HIT_KEYS)
        return UTF8JSONResponse(status_code=status, content=content)

    # ---- investor_materials ----
    @router.post("/investor_materials/retrieve", response_model=InvestorMaterialsRetrieveResponse)
    def retrieve_investor_materials(body: InvestorMaterialsRetrieveRequest) -> UTF8JSONResponse:
        _guard()
        prepared, _raw, hits = _run(body, INVESTOR_HIT_KEYS)
        return UTF8JSONResponse(
            content={
                "question": body.question,
                "collection": "investor_materials",
                "mode": prepared["retrieval"]["mode"],
                "hits": hits,
            }
        )

    @router.post("/investor_materials/query", response_model=InvestorMaterialsQueryResponse)
    def query_investor_materials(body: InvestorMaterialsQueryRequest) -> UTF8JSONResponse:
        _guard()
        content, status = _query_content(body, "investor_materials", INVESTOR_HIT_KEYS)
        return UTF8JSONResponse(status_code=status, content=content)

    return router


__all__ = ["build_query_router"]

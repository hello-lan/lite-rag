"""只读概览聚合：把建库成果、源语料进度和处理状态合成一份页面契约。"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from app.services import explorer
from lite_rag import schema as schema_mod
from lite_rag import status as status_mod
from lite_rag.config import resolve_path


# 每个知识库在“内容类型”之外，最有解释力的覆盖维度。
COVERAGE_FIELDS = {
    "financial_report": ("stock_code", "period"),
    "investor_materials": ("stock_code", "year"),
    "knowledge": ("year", "figure", "occasion"),
}


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {
        str(row["name"])
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }


def _type_counts(conn: sqlite3.Connection, table: str, columns: set[str]) -> dict[str, dict[str, int]]:
    if columns.isdisjoint({"doc_type", "source_doc_id"}):
        return {}
    doc_expr = "COUNT(DISTINCT source_doc_id)" if "source_doc_id" in columns else "0"
    doc_type_expr = "doc_type" if "doc_type" in columns else "''"
    rows = conn.execute(
        f"""
        SELECT {doc_type_expr} AS value, {doc_expr} AS docs, COUNT(*) AS chunks
        FROM {table}
        GROUP BY {doc_type_expr}
        """
    ).fetchall()
    return {
        str(row["value"] or ""): {
            "docs": int(row["docs"] or 0),
            "chunks": int(row["chunks"] or 0),
        }
        for row in rows
    }


def _coverage(
    conn: sqlite3.Connection,
    table: str,
    columns: set[str],
    scope: schema_mod.ScopeDef | None,
) -> list[dict[str, Any]]:
    if scope is None:
        return []
    out: list[dict[str, Any]] = []
    for name in COVERAGE_FIELDS.get(scope.name, ()):
        defined = scope.field(name)
        if defined is None or name not in columns:
            continue
        where = f"{name} IS NOT NULL AND TRIM(CAST({name} AS TEXT)) <> ''"
        if defined.type == "int":
            where += f" AND {name} <> 0"
        try:
            value = int(
                conn.execute(
                    f"SELECT COUNT(DISTINCT {name}) AS n FROM {table} WHERE {where}"
                ).fetchone()["n"]
                or 0
            )
        except sqlite3.Error:
            continue
        out.append({"key": name, "label": defined.label, "value": value})
    return out


def _scope_payloads(
    cfg: dict,
    stats: dict[str, Any],
    schema: schema_mod.Schema | None,
) -> tuple[list[dict[str, Any]], int, int, set[str], list[dict[str, str]]]:
    warnings: list[dict[str, str]] = []
    scope_names = list((schema.scopes if schema is not None else {}).keys())
    db_scopes = stats.get("scopes") or {}
    for name in db_scopes:
        if name not in scope_names:
            scope_names.append(name)

    conn: sqlite3.Connection | None = None
    if stats.get("ready") and stats.get("path"):
        try:
            conn = _ro_connect(Path(str(stats["path"])))
        except sqlite3.Error as exc:
            warnings.append(
                {
                    "code": "database_unavailable",
                    "message": f"知识库资产暂时不可读：{exc}",
                }
            )

    out: list[dict[str, Any]] = []
    filled_types = 0
    total_types = 0
    unknown_types: set[str] = set()
    stock_codes: set[str] = set()
    try:
        for name in scope_names:
            scope_def = schema.scope(name) if schema is not None and name in schema.scopes else None
            db_scope = db_scopes.get(name) or {}
            table = str(db_scope.get("table") or (scope_def.table if scope_def else ""))
            ready = bool(db_scope.get("exists"))
            by_type: dict[str, dict[str, int]] = {}
            columns: set[str] = set()
            if conn is not None and ready and table:
                try:
                    columns = _table_columns(conn, table)
                    by_type = _type_counts(conn, table, columns)
                    if "stock_code" in columns:
                        stock_codes.update(
                            str(row["stock_code"]).strip()
                            for row in conn.execute(
                                f"""
                                SELECT DISTINCT stock_code
                                FROM {table}
                                WHERE stock_code IS NOT NULL
                                  AND TRIM(CAST(stock_code AS TEXT)) <> ''
                                """
                            ).fetchall()
                        )
                except sqlite3.Error as exc:
                    warnings.append(
                        {
                            "code": "scope_unavailable",
                            "message": f"{name} 的内容统计暂时不可读：{exc}",
                        }
                    )

            expected = scope_def.types if scope_def is not None else {}
            content_types: list[dict[str, Any]] = []
            for value, label in expected.items():
                counts = by_type.get(value, {})
                content_types.append(
                    {
                        "value": value,
                        "label": label,
                        "docs": int(counts.get("docs", 0)),
                        "chunks": int(counts.get("chunks", 0)),
                        "defined": True,
                    }
                )
                total_types += 1
                if counts.get("docs", 0) or counts.get("chunks", 0):
                    filled_types += 1

            for value, counts in by_type.items():
                if value in expected:
                    continue
                unknown_types.add(value)
                content_types.append(
                    {
                        "value": value,
                        "label": value or "未分类内容",
                        "docs": int(counts["docs"]),
                        "chunks": int(counts["chunks"]),
                        "defined": False,
                    }
                )

            coverage = (
                _coverage(conn, table, columns, scope_def)
                if conn is not None and ready and table
                else []
            )
            out.append(
                {
                    "scope": name,
                    "label": scope_def.label if scope_def is not None else name,
                    "ready": ready,
                    "docs": int(db_scope.get("docs") or 0),
                    "chunks": int(db_scope.get("chunks") or 0),
                    "content_types": content_types,
                    "coverage": coverage,
                }
            )
    finally:
        if conn is not None:
            conn.close()

    if unknown_types:
        warnings.append(
            {
                "code": "undefined_doc_types",
                "message": "数据库中存在未在 schema.yaml 定义的内容类型，已按原值展示。",
            }
        )
    return out, filled_types, total_types, stock_codes, warnings


def _workflow_state(workflow: dict[str, Any]) -> tuple[str, str]:
    index = workflow.get("index") or {}
    counts = workflow.get("counts") or {}
    todo = workflow.get("todo") or []
    has_error = any(item.get("level") == "err" for item in todo)
    schema_action = (workflow.get("next_step") or {}).get("key") == "schema"
    if has_error or not index.get("db_ready", True) or index.get("model_mismatch") or index.get("chroma_mismatch"):
        return "attention", "需处理"
    if schema_action:
        return "attention", "需处理"
    if counts.get("split_missing") or counts.get("pending_docs"):
        return "building", "建设中"
    if index.get("chroma_unknown"):
        return "check", "索引待检查"
    return "ready", "已就绪"


def summary(
    cfg: dict,
    *,
    refresh: bool = False,
    recent_runs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """返回概览页所需的只读聚合数据；单项失败时保留其余区块。"""
    warnings: list[dict[str, str]] = []
    workflow: dict[str, Any] | None = None
    try:
        workflow = status_mod.status(cfg, use_cache=not refresh)
    except Exception as exc:  # noqa: BLE001 - 页面需要保留资产数据
        warnings.append(
            {
                "code": "workflow_unavailable",
                "message": f"建设进度暂时不可读：{exc}",
            }
        )

    stats: dict[str, Any] = {"ready": False, "scopes": {}}
    try:
        stats = explorer.db_stats(cfg)
    except Exception as exc:  # noqa: BLE001
        warnings.append(
            {
                "code": "database_unavailable",
                "message": f"知识库资产暂时不可读：{exc}",
            }
        )

    try:
        schema = schema_mod.load_schema()
    except Exception as exc:  # noqa: BLE001
        schema = None
        warnings.append(
            {
                "code": "schema_unavailable",
                "message": f"知识库定义暂时不可读：{exc}",
            }
        )

    scopes, filled_types, total_types, ingested_stock_codes, scope_warnings = _scope_payloads(
        cfg, stats, schema
    )
    warnings.extend(scope_warnings)

    counts = (workflow or {}).get("counts") or {}
    db_docs = sum(item["docs"] for item in scopes)
    db_chunks = sum(item["chunks"] for item in scopes)
    docs = int(counts["docs"]) if "docs" in counts else db_docs
    chunks = int(counts["chunks"]) if "chunks" in counts else db_chunks
    json_total = int(counts["json"]) if counts.get("json") is not None else None
    pending_docs = (
        int(counts["pending_docs"])
        if counts.get("pending_docs") is not None
        else None
    )
    built_docs = (
        max(0, json_total - pending_docs)
        if json_total is not None and pending_docs is not None
        else None
    )
    build_percent = (
        round(built_docs / json_total * 100)
        if built_docs is not None and json_total
        else None
    )
    stock_codes = len(ingested_stock_codes) if stats.get("ready") else None
    source_stock_codes = counts.get("codes") if counts.get("codes") is not None else None

    workflow_payload: dict[str, Any] | None = None
    if workflow is not None:
        state, state_label = _workflow_state(workflow)
        index = workflow.get("index") or {}
        vector_state = (
            "unknown"
            if index.get("chroma_unknown") or counts.get("vector_chunks") is None
            else "inconsistent"
            if index.get("chroma_mismatch")
            else "ready"
        )
        workflow_payload = {
            "state": state,
            "state_label": state_label,
            "stages": workflow.get("stages") or [],
            "next_step": workflow.get("next_step"),
            "todo": workflow.get("todo") or [],
            "vector_state": vector_state,
        }
        if vector_state == "unknown":
            warnings.append(
                {
                    "code": "vector_count_unknown",
                    "message": "向量索引仍可访问，但 collection 条数暂时无法确认。",
                }
            )

    return {
        "generated_at": time.time(),
        "summary": {
            "scope_count": len(scopes),
            "docs": docs,
            "chunks": chunks,
            "stock_codes": stock_codes,
            "source_stock_codes": source_stock_codes,
            "content_types_filled": filled_types,
            "content_types_total": total_types,
            "json_total": json_total,
            "built_docs": built_docs,
            "pending_docs": pending_docs,
            "build_percent": build_percent,
        },
        "scopes": scopes,
        "workflow": workflow_payload,
        "recent_runs": list(recent_runs or [])[:5],
        "warnings": warnings,
    }

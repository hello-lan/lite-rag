"""流水线状态聚合：采集 → 切分 → 入库 → 验证。

只读文件、sqlite 和 Chroma 的元信息，不加载 embedding 模型。
概览驾驶舱、流程条、导入预检都从这里取同一份数据。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from app.services import explorer
from app.services.paths import annual_path
from lite_rag.config import resolve_path
from lite_rag.documents import iter_split_files, source_doc_id
from lite_rag.ingest import split_scan_dirs
from lite_rag.store import CHUNK_TABLES, configured_collection_names

# 概览和每个页面都会请求，避免每次都扫盘 + 打开 Chroma。
CACHE_TTL = 4.0
_CACHE: dict[tuple[str, ...], tuple[float, dict[str, Any]]] = {}


class WorkflowError(ValueError):
    """配置或索引状态不允许生成流水线状态。"""


def invalidate() -> None:
    _CACHE.clear()


def _cache_key(cfg: dict) -> tuple[str, ...]:
    paths = cfg.get("paths") or {}
    return tuple(
        str(item)
        for item in (
            cfg.get("_root"),
            paths.get("meta_db"),
            paths.get("chroma_dir"),
            paths.get("raw_annual_dir"),
            paths.get("split_annual_dir"),
            paths.get("split_dir"),
            (cfg.get("embedding") or {}).get("model_name"),
        )
    )


def _rel(cfg: dict, path: Path) -> str:
    root = resolve_path(cfg, ".").resolve()
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _under(path: str, root: str) -> bool:
    if not path or not root:
        return False
    clean = path.replace("\\", "/").strip("/")
    target = root.replace("\\", "/").strip("/")
    return clean == target or clean.startswith(target + "/")


def _sqlite_docs(cfg: dict) -> dict[str, Any]:
    """读出 sqlite 里已入库的文档和向量模型名称。表不存在时标记 missing_tables。"""
    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    result: dict[str, Any] = {
        "ready": db_path.is_file(),
        "missing_tables": [],
        "docs": {},
        "models": set(),
        "chunks": 0,
    }
    if not result["ready"]:
        return result

    try:
        conn = _ro_connect(db_path)
    except sqlite3.Error as exc:  # noqa: BLE001 - 库损坏时前端仍要能打开
        result["error"] = str(exc)
        return result

    try:
        for scope, table in CHUNK_TABLES.items():
            if not _table_exists(conn, table):
                result["missing_tables"].append(scope)
                continue
            rows = conn.execute(
                f"""
                SELECT source_doc_id,
                       MIN(source_path) AS source_path,
                       MIN(doc_type) AS doc_type,
                       COUNT(*) AS chunks
                FROM {table}
                GROUP BY source_doc_id
                """
            ).fetchall()
            for row in rows:
                result["docs"][row["source_doc_id"]] = {
                    "scope": scope,
                    "source_path": row["source_path"] or "",
                    "doc_type": row["doc_type"] or "",
                    "chunks": int(row["chunks"]),
                }
                result["chunks"] += int(row["chunks"])
            for row in conn.execute(f"SELECT DISTINCT embed_model_name FROM {table}").fetchall():
                name = row["embed_model_name"] or ""
                if name:
                    result["models"].add(name)
    except sqlite3.Error as exc:  # noqa: BLE001
        result["error"] = str(exc)
    finally:
        conn.close()
    return result


def _bm25_state(cfg: dict) -> tuple[dict[str, Any], list[str]]:
    state: dict[str, Any] = {}
    missing: list[str] = []
    for scope, raw in (cfg["paths"].get("bm25_index") or {}).items():
        path = resolve_path(cfg, raw)
        exists = path.is_file()
        state[scope] = {
            "path": _rel(cfg, path),
            "exists": exists,
            "size": path.stat().st_size if exists else 0,
        }
        if not exists:
            missing.append(scope)
    return state, missing


def _json_state(cfg: dict) -> dict[str, Any]:
    """按入库一致的根目录计算 JSON 文档 id，便于和 sqlite 对齐。"""
    split_dir, id_root = split_scan_dirs(cfg, str(annual_path(cfg, "split_annual_dir")))
    files = iter_split_files(split_dir)
    live_ids: dict[str, Path] = {}
    for path in files:
        try:
            live_ids[source_doc_id(id_root, path)] = path
        except ValueError:
            continue
    return {
        "dir": split_dir,
        "root": id_root,
        "rel": _rel(cfg, split_dir) if split_dir.exists() else str(split_dir),
        "files": files,
        "live_ids": live_ids,
    }


def _vector_total(cfg: dict) -> tuple[int | None, int, bool]:
    """返回（已配置 collection 的向量条数, collection 数量, 是否读不到）。"""
    try:
        data = explorer.chroma_collections(cfg)
    except explorer.ExplorerError:
        return None, 0, True
    try:
        configured = set(configured_collection_names(cfg))
    except SystemExit:
        configured = set()
    collections = data.get("collections") or []
    total = 0
    unknown = False
    for item in collections:
        if configured and item.get("name") not in configured:
            continue
        if item.get("count") is None:
            unknown = True
            continue
        total += int(item["count"])
    if not collections:
        return 0, 0, unknown
    return total, len(collections), unknown


def _stage(key: str, label: str, status: str, metric: str, detail: str, href: str) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "status": status,
        "metric": metric,
        "detail": detail,
        "href": href,
    }


def _todo(level: str, title: str, detail: str, action: dict[str, str] | None = None) -> dict[str, Any]:
    return {"level": level, "title": title, "detail": detail, "action": action}


def status(cfg: dict, *, use_cache: bool = True) -> dict[str, Any]:
    """汇总四个阶段的进度、下一步建议和待处理项。"""
    key = _cache_key(cfg)
    if use_cache:
        cached = _CACHE.get(key)
        if cached and time.time() - cached[0] < CACHE_TTL:
            return cached[1]

    source_info = explorer.sources(cfg)
    pdf_files = source_info.get("files") or []
    pdf_count = int(source_info.get("pdf_count") or 0)
    codes = {item.get("stock_code") for item in pdf_files if item.get("stock_code")}
    split_missing = [item for item in pdf_files if not item.get("split_exists")]
    split_stale = [item for item in pdf_files if item.get("stale")]

    json_state = _json_state(cfg)
    json_ids = set(json_state["live_ids"])
    json_total = len(json_ids)

    db = _sqlite_docs(cfg)
    ingested_ids = set(db["docs"])
    ingested_docs = len(json_ids & ingested_ids)
    pending_docs = len(json_ids - ingested_ids)

    annual_rel = json_state["rel"]
    orphan_ids = {
        doc_id
        for doc_id, info in db["docs"].items()
        if doc_id not in json_ids and _under(info.get("source_path") or "", annual_rel)
    }

    bm25, bm25_missing = _bm25_state(cfg)
    vector_total, vector_collections, vector_unknown = _vector_total(cfg)
    model_name = str((cfg.get("embedding") or {}).get("model_name") or "")
    db_models = db["models"]
    model_mismatch = bool(model_name) and bool(db_models) and model_name not in db_models
    db_ready = bool(db["ready"]) and not db.get("error") and not db.get("missing_tables")
    chroma_mismatch = (
        not vector_unknown
        and vector_total is not None
        and db["chunks"] > 0
        and vector_total != db["chunks"]
    )

    todo: list[dict[str, Any]] = []
    if db["ready"] and db.get("error"):
        todo.append(
            _todo("err", "sqlite 索引无法读取", str(db["error"]), {"label": "去导入", "href": "/ingest"})
        )
    elif db["ready"] and db.get("missing_tables"):
        names = "、".join(db["missing_tables"])
        todo.append(
            _todo("err", "sqlite 缺少 chunk 表", f"缺少 {names}，需要重新导入索引", {"label": "去导入", "href": "/ingest"})
        )
    if bm25_missing:
        names = "、".join(bm25_missing)
        todo.append(
            _todo("err", "BM25 索引缺失", f"缺少 {names} 的 BM25 文件，关键词检索不可用", {"label": "去导入", "href": "/ingest"})
        )
    if chroma_mismatch:
        todo.append(
            _todo(
                "err",
                "向量条数与 sqlite 不一致",
                f"sqlite {db['chunks']} 个 chunk，Chroma {vector_total} 条向量",
                {"label": "去导入", "href": "/ingest"},
            )
        )
    elif vector_unknown and db["chunks"] > 0:
        todo.append(
            _todo("warn", "Chroma 向量条数未知", "读不到 collection 计数，请确认向量目录可读", {"label": "去浏览", "href": "/data"})
        )
    if split_missing:
        todo.append(
            _todo(
                "block",
                f"{len(split_missing)} 份 PDF 待切分",
                "这些 PDF 还没有对应的预切分 JSON",
                {"label": "去切分", "href": "/split"},
            )
        )
    if pending_docs:
        todo.append(
            _todo(
                "block",
                f"{pending_docs} 份 JSON 待入库",
                "预切分 JSON 还没有写入 sqlite / Chroma / BM25",
                {"label": "去导入", "href": "/ingest"},
            )
        )
    if split_stale:
        todo.append(
            _todo(
                "warn",
                f"{len(split_stale)} 份 JSON 比 PDF 旧",
                "PDF 更新过，需要重新切分才会进入索引",
                {"label": "去切分", "href": "/split"},
            )
        )
    if orphan_ids:
        todo.append(
            _todo(
                "warn",
                f"{len(orphan_ids)} 份文档已不在 JSON 目录",
                "下次导入会删除这些文档的 chunk 和向量",
                {"label": "去导入", "href": "/ingest"},
            )
        )
    if model_mismatch:
        todo.append(
            _todo(
                "warn",
                "embedding 模型与索引不一致",
                f"配置是 {model_name}，索引里是 {'、'.join(sorted(db_models))}",
                {"label": "去导入", "href": "/ingest"},
            )
        )

    # ---- 阶段状态 ----
    if pdf_count == 0:
        collect_status = "todo"
        collect_detail = "还没有 PDF"
    else:
        collect_status = "done"
        collect_detail = f"{len(codes)} 只股票"

    if pdf_count == 0:
        split_status = "todo"
        split_metric = "0 份 PDF"
        split_detail = "先下载或上传年报"
    elif split_missing or split_stale:
        split_status = "warn"
        split_metric = f"{pdf_count - len(split_missing)} / {pdf_count}"
        split_detail = f"待切分 {len(split_missing)}"
        if split_stale:
            split_detail += f" · 过期 {len(split_stale)}"
    else:
        split_status = "done"
        split_metric = f"{json_total} 份 JSON"
        split_detail = "PDF 都已切分"

    if json_total == 0:
        ingest_status = "todo"
        ingest_metric = "0 份 JSON"
        ingest_detail = "先完成切分"
    elif not db_ready:
        ingest_status = "warn"
        ingest_metric = f"0 / {json_total}"
        ingest_detail = "还没有索引"
    elif pending_docs or orphan_ids:
        ingest_status = "warn"
        ingest_metric = f"{ingested_docs} / {json_total}"
        ingest_detail = f"待入库 {pending_docs}"
        if orphan_ids:
            ingest_detail += f" · 待清理 {len(orphan_ids)}"
    else:
        ingest_status = "done"
        ingest_metric = f"{db['chunks']} 个 chunk"
        ingest_detail = f"{ingested_docs} 份文档"

    verify_issues = bool(bm25_missing or chroma_mismatch or model_mismatch or not db_ready)
    if not db_ready or db["chunks"] == 0:
        verify_status = "todo"
        verify_metric = "未就绪"
        verify_detail = "还没有可检索的 chunk" if db_ready else "索引缺失"
    elif verify_issues:
        verify_status = "warn"
        verify_metric = f"{db['chunks']} 个 chunk"
        verify_detail = "BM25 缺失" if bm25_missing else "索引需要重建"
    else:
        verify_status = "done"
        verify_metric = f"{db['chunks']} 个 chunk"
        verify_detail = f"BM25 {len(bm25)} / {len(bm25)} · 向量 {vector_total if vector_total is not None else '-'}"

    stages = [
        _stage("collect", "采集", collect_status, f"{pdf_count} 份 PDF", collect_detail, "/download"),
        _stage("split", "切分", split_status, split_metric, split_detail, "/split"),
        _stage("ingest", "入库", ingest_status, ingest_metric, ingest_detail, "/ingest"),
        _stage("verify", "验证", verify_status, verify_metric, verify_detail, "/data"),
    ]

    if pdf_count == 0:
        next_step = {
            "key": "collect",
            "label": "去采集",
            "href": "/download",
            "reason": "还没有 PDF，先下载或上传年报",
        }
    elif split_missing or split_stale:
        reason = f"{len(split_missing)} 份 PDF 还没有 JSON" if split_missing else f"{len(split_stale)} 份 JSON 比 PDF 旧"
        next_step = {"key": "split", "label": "去切分", "href": "/split", "reason": reason}
    elif not db_ready:
        next_step = {"key": "ingest", "label": "去导入", "href": "/ingest", "reason": "还没有可查询的索引"}
    elif pending_docs:
        next_step = {
            "key": "ingest",
            "label": "去导入",
            "href": "/ingest",
            "reason": f"{pending_docs} 份 JSON 待入库",
        }
    elif orphan_ids:
        next_step = {
            "key": "ingest",
            "label": "去导入",
            "href": "/ingest",
            "reason": f"{len(orphan_ids)} 份文档需要清理",
        }
    elif bm25_missing:
        next_step = {"key": "ingest", "label": "去导入", "href": "/ingest", "reason": "BM25 索引缺失"}
    elif chroma_mismatch:
        next_step = {"key": "ingest", "label": "去导入", "href": "/ingest", "reason": "向量条数与 sqlite 不一致"}
    elif model_mismatch:
        next_step = {"key": "ingest", "label": "去导入", "href": "/ingest", "reason": "embedding 模型与索引不一致"}
    else:
        next_step = {"key": "verify", "label": "去验证", "href": "/data", "reason": "索引已就绪，可以浏览 chunk 或调用查询接口"}

    payload = {
        "generated_at": time.time(),
        "stages": stages,
        "next_step": next_step,
        "todo": todo,
        "counts": {
            "pdf": pdf_count,
            "codes": len(codes),
            "json": json_total,
            "split_missing": len(split_missing),
            "split_stale": len(split_stale),
            "ingested_docs": ingested_docs,
            "pending_docs": pending_docs,
            "orphan_docs": len(orphan_ids),
            "chunks": db["chunks"],
            "docs": len(db["docs"]),
            "vector_chunks": vector_total,
            "collections": vector_collections,
        },
        "index": {
            "db_ready": db_ready,
            "db_error": db.get("error"),
            "missing_tables": db.get("missing_tables") or [],
            "bm25_missing": bm25_missing,
            "bm25": bm25,
            "model_name": model_name,
            "db_models": sorted(db_models),
            "model_mismatch": model_mismatch,
            "chroma_mismatch": chroma_mismatch,
            "chroma_unknown": vector_unknown,
        },
        "paths": {
            "raw": source_info.get("raw_root"),
            "split": json_state["rel"],
        },
    }
    _CACHE[key] = (time.time(), payload)
    return payload


def next_step(cfg: dict) -> dict[str, str]:
    return status(cfg)["next_step"]

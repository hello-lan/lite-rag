"""流水线状态聚合：知识库定义 → 语料准备 → 向量化入库 → 检索验证。

只读文件、sqlite 和 Chroma 的元信息，不加载 embedding 模型。
阶段由 tasks.yaml 的 inputs/outputs 通配计数驱动，新增任务不用改这里。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from lite_rag import schema as schema_mod
from lite_rag import tasks as tasks_mod
from lite_rag.config import ROOT, resolve_path
from lite_rag.store import CHUNK_TABLES, bm25_paths

CACHE_TTL = 4.0
_CACHE: dict[tuple[str, ...], tuple[float, dict[str, Any]]] = {}


class WorkflowError(ValueError):
    """配置或库状态不允许生成流水线状态。"""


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
            (cfg.get("embedding") or {}).get("model_name"),
        )
    )


def _root(cfg: dict) -> Path:
    return Path(cfg.get("_root") or ROOT)


def _rel(cfg: dict, path: Path) -> str:
    root = _root(cfg).resolve()
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _counts_by_suffix(tasks: tasks_mod.Tasks, suffix: str, root: Path | None = None) -> int:
    patterns: list[str] = []
    for task in tasks.items.values():
        for pattern in (*task.inputs, *task.outputs):
            if pattern.endswith(suffix) and pattern not in patterns:
                patterns.append(pattern)
    return tasks_mod.count_files(patterns, root)


def _pdf_dirs(cfg: dict, tasks: tasks_mod.Tasks) -> list[str]:
    root = _root(cfg)
    seen: set[str] = set()
    for task in tasks.items.values():
        for pattern in (*task.inputs, *task.outputs):
            if not pattern.endswith(".pdf"):
                continue
            for path in root.glob(pattern):
                if path.is_file():
                    seen.add(path.parent.name)
    return sorted(seen)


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


def _sqlite_docs(cfg: dict) -> dict[str, Any]:
    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    result: dict[str, Any] = {
        "ready": db_path.is_file(),
        "missing_tables": [],
        "docs": 0,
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
            row = conn.execute(f"SELECT COUNT(*) AS n, COUNT(DISTINCT source_doc_id) AS d FROM {table}").fetchone()
            result["chunks"] += int(row["n"])
            result["docs"] += int(row["d"])
            for item in conn.execute(f"SELECT DISTINCT embed_model_name FROM {table}").fetchall():
                name = item["embed_model_name"] or ""
                if name:
                    result["models"].add(name)
    except sqlite3.Error as exc:  # noqa: BLE001
        result["error"] = str(exc)
    finally:
        conn.close()
    return result


def _chroma_dir(cfg: dict) -> Path:
    return resolve_path(cfg, cfg["paths"]["chroma_dir"])


def _vector_total(cfg: dict) -> tuple[int | None, int, bool]:
    """返回（配置内 collection 的向量条数, collection 数量, 是否读不到）。"""
    path = _chroma_dir(cfg)
    if not path.is_dir():
        return 0, 0, False
    try:
        from lite_rag.store import configured_collection_names, open_chroma

        client = open_chroma(cfg)
        configured = set(configured_collection_names(cfg))
        listed = client.list_collections()
    except Exception:  # noqa: BLE001 - 读不到就是未知
        return None, 0, True
    total = 0
    unknown = False
    count = 0
    for item in listed:
        name = str(getattr(item, "name", item))
        if configured and name not in configured:
            continue
        count += 1
        try:
            total += int(item.count())
        except Exception:  # noqa: BLE001
            unknown = True
    return total, count, unknown


def _bm25_state(cfg: dict) -> tuple[dict[str, Any], list[str]]:
    state: dict[str, Any] = {}
    missing: list[str] = []
    for scope, path in bm25_paths(cfg).items():
        exists = path.is_file()
        state[scope] = {
            "path": _rel(cfg, path),
            "exists": exists,
            "size": path.stat().st_size if exists else 0,
        }
        if not exists:
            missing.append(scope)
    return state, missing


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

    tasks = tasks_mod.load_tasks()
    root = _root(cfg)
    prepare_tasks = tasks.by_stage("prepare")
    pdf_total = _counts_by_suffix(tasks, ".pdf", root)
    json_total = _counts_by_suffix(tasks, ".json", root)
    codes = _pdf_dirs(cfg, tasks)

    db = _sqlite_docs(cfg)
    docs = int(db["docs"])
    chunks = int(db["chunks"])
    pending_docs = max(0, json_total - docs)
    orphan_docs = max(0, docs - json_total)
    split_missing = max(0, pdf_total - json_total)

    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    try:
        plan = schema_mod.plan_ddl(db_path)
        schema_changes = len(plan.changes)
        schema_destructive = plan.destructive
        schema_error = ""
    except schema_mod.SchemaError as exc:
        schema_changes = 0
        schema_destructive = False
        schema_error = str(exc)

    bm25, bm25_missing = _bm25_state(cfg)
    vector_total, vector_collections, vector_unknown = _vector_total(cfg)
    model_name = str((cfg.get("embedding") or {}).get("model_name") or "")
    db_models = db["models"]
    model_mismatch = bool(model_name) and bool(db_models) and model_name not in db_models
    db_ready = bool(db["ready"]) and not db.get("error") and not db.get("missing_tables")
    chroma_mismatch = (
        not vector_unknown
        and vector_total is not None
        and chunks > 0
        and vector_total != chunks
    )

    todo: list[dict[str, Any]] = []
    if schema_error:
        todo.append(_todo("err", "知识库定义无法读取", schema_error, {"label": "去查看", "href": "/knowledge-base"}))
    elif schema_changes:
        todo.append(
            _todo(
                "warn",
                "知识库定义有变更待应用",
                f"有 {schema_changes} 项变更待应用" + ("（含重建）" if schema_destructive else ""),
                {"label": "去应用", "href": "/knowledge-base"},
            )
        )
    if db["ready"] and db.get("error"):
        todo.append(
            _todo("err", "sqlite 库无法读取", str(db["error"]), {"label": "去入库", "href": "/index-build"})
        )
    elif db["ready"] and db.get("missing_tables"):
        names = "、".join(db["missing_tables"])
        todo.append(
            _todo("err", "sqlite 缺少 chunk 表", f"缺少 {names}，需要先应用知识库定义再导入", {"label": "去入库", "href": "/index-build"})
        )
    if bm25_missing:
        names = "、".join(bm25_missing)
        todo.append(
            _todo("err", "BM25 缺失", f"缺少 {names} 的 BM25 文件，关键词检索不可用", {"label": "去入库", "href": "/index-build"})
        )
    if chroma_mismatch:
        todo.append(
            _todo(
                "err",
                "向量条数与 sqlite 不一致",
                f"sqlite {chunks} 个 chunk，Chroma {vector_total} 条向量",
                {"label": "去入库", "href": "/index-build"},
            )
        )
    elif vector_unknown and chunks > 0:
        todo.append(
            _todo("warn", "Chroma 向量条数未知", "读不到 collection 计数，请确认向量目录可读", {"label": "去浏览", "href": "/store-inspect"})
        )
    if split_missing:
        todo.append(
            _todo(
                "block",
                f"{split_missing} 份原始文件待切分",
                "原始 PDF 比切分 JSON 多，先跑切分任务",
                {"label": "去准备", "href": "/corpus-prepare"},
            )
        )
    if pending_docs:
        todo.append(
            _todo(
                "block",
                f"{pending_docs} 份 JSON 待入库",
                "预切分 JSON 还没有写入 sqlite / Chroma / BM25",
                {"label": "去入库", "href": "/index-build"},
            )
        )
    if orphan_docs:
        todo.append(
            _todo(
                "warn",
                f"{orphan_docs} 份文档已不在 JSON 目录",
                "下次导入会删除这些文档的 chunk 和向量",
                {"label": "去入库", "href": "/index-build"},
            )
        )
    if model_mismatch:
        todo.append(
            _todo(
                "warn",
                "embedding 模型与库中记录不一致",
                f"配置是 {model_name}，库里是 {'、'.join(sorted(db_models))}",
                {"label": "去入库", "href": "/index-build"},
            )
        )

    # ---- 阶段状态 ----
    prepare_metric = f"{pdf_total} 份原始 / {json_total} 份 JSON"
    if pdf_total == 0:
        prepare_status = "todo"
        prepare_detail = "还没有原始文件"
    elif split_missing:
        prepare_status = "warn"
        prepare_detail = f"{len(prepare_tasks)} 个任务 · 待切分 {split_missing}"
    else:
        prepare_status = "done"
        prepare_detail = f"{len(codes)} 个目录 · {len(prepare_tasks)} 个任务"

    if schema_error:
        schema_status = "todo"
        schema_metric = "无法读取"
        schema_detail = schema_error
    elif schema_changes:
        schema_status = "warn"
        schema_metric = f"{schema_changes} 项待应用"
        schema_detail = "重建会清空已导入的资料" if schema_destructive else "只加字段，不重建"
    else:
        schema_status = "done"
        schema_metric = f"{len(CHUNK_TABLES)} 类资料"
        schema_detail = "与当前库一致"

    if json_total == 0:
        index_status = "todo"
        index_metric = "0 份 JSON"
        index_detail = "先完成语料准备"
    elif not db_ready:
        index_status = "warn"
        index_metric = f"0 / {json_total}"
        index_detail = "还没有入库"
    elif pending_docs or orphan_docs:
        index_status = "warn"
        index_metric = f"{docs} / {json_total}"
        index_detail = f"待入库 {pending_docs}"
        if orphan_docs:
            index_detail += f" · 待清理 {orphan_docs}"
    else:
        index_status = "done"
        index_metric = f"{chunks} 个 chunk"
        index_detail = f"{docs} 份文档"

    verify_issues = bool(bm25_missing or chroma_mismatch or model_mismatch or not db_ready)
    if not db_ready or chunks == 0:
        verify_status = "todo"
        verify_metric = "未就绪"
        verify_detail = "还没有可检索的 chunk" if db_ready else "库为空"
    elif verify_issues:
        verify_status = "warn"
        verify_metric = f"{chunks} 个 chunk"
        verify_detail = "BM25 缺失" if bm25_missing else "需要重新入库"
    else:
        verify_status = "done"
        verify_metric = f"{chunks} 个 chunk"
        verify_detail = f"BM25 {len(bm25)} / {len(bm25)} · 向量 {vector_total if vector_total is not None else '-'}"

    stages = [
        _stage("schema", "知识库定义", schema_status, schema_metric, schema_detail, "/knowledge-base"),
        _stage("prepare", "语料准备", prepare_status, prepare_metric, prepare_detail, "/corpus-prepare"),
        _stage("index", "向量化入库", index_status, index_metric, index_detail, "/index-build"),
        _stage("verify", "检索验证", verify_status, verify_metric, verify_detail, "/store-inspect"),
    ]

    if schema_error:
        next_step = {
            "key": "schema",
            "label": "去查看",
            "href": "/knowledge-base",
            "reason": "知识库定义无法读取，先修正 schema.yaml",
        }
    elif schema_changes:
        next_step = {
            "key": "schema",
            "label": "去应用变更",
            "href": "/knowledge-base",
            "reason": f"知识库定义有 {schema_changes} 项变更待应用",
        }
    elif pdf_total == 0:
        next_step = {
            "key": "prepare",
            "label": "去准备",
            "href": "/corpus-prepare",
            "reason": "还没有原始文件，先下载或上传",
        }
    elif split_missing:
        next_step = {
            "key": "prepare",
            "label": "去切分",
            "href": "/corpus-prepare",
            "reason": f"{split_missing} 份原始文件还没有 JSON",
        }
    elif not db_ready:
        next_step = {"key": "index", "label": "去入库", "href": "/index-build", "reason": "还没有入库，库是空的"}
    elif pending_docs:
        next_step = {
            "key": "index",
            "label": "去入库",
            "href": "/index-build",
            "reason": f"{pending_docs} 份 JSON 待入库",
        }
    elif orphan_docs:
        next_step = {
            "key": "index",
            "label": "去入库",
            "href": "/index-build",
            "reason": f"{orphan_docs} 份文档需要清理",
        }
    elif bm25_missing:
        next_step = {"key": "index", "label": "去入库", "href": "/index-build", "reason": "BM25 缺失"}
    elif chroma_mismatch:
        next_step = {"key": "index", "label": "去入库", "href": "/index-build", "reason": "向量条数与 sqlite 不一致"}
    elif model_mismatch:
        next_step = {"key": "index", "label": "去入库", "href": "/index-build", "reason": "embedding 模型与库中记录不一致"}
    else:
        next_step = {"key": "verify", "label": "去验证", "href": "/store-inspect", "reason": "库已就绪，可以浏览 chunk 或调用查询接口"}

    payload = {
        "generated_at": time.time(),
        "stages": stages,
        "next_step": next_step,
        "todo": todo,
        "counts": {
            "pdf": pdf_total,
            "codes": len(codes),
            "json": json_total,
            "split_missing": split_missing,
            "split_stale": 0,
            "ingested_docs": docs,
            "pending_docs": pending_docs,
            "orphan_docs": orphan_docs,
            "chunks": chunks,
            "docs": docs,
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
            "schema_changes": schema_changes,
            "schema_destructive": schema_destructive,
        },
        "paths": {
            "raw": _rel(cfg, _root(cfg) / "corpus/01_raw") if (_root(cfg) / "corpus/01_raw").exists() else "corpus/01_raw",
            "split": "corpus/03_splited",
        },
        "tasks": [
            {
                "id": item.id,
                "label": item.label,
                "stage": item.stage,
                "kind": item.kind,
                "builtin": item.builtin,
                "outputs": tasks_mod.count_files(item.outputs, root),
                "inputs": tasks_mod.count_files(item.inputs, root),
            }
            for item in tasks.items.values()
        ],
    }
    _CACHE[key] = (time.time(), payload)
    return payload


def next_step(cfg: dict) -> dict[str, str]:
    return status(cfg)["next_step"]

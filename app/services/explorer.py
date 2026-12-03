"""只读浏览：sqlite chunk 表与 Chroma collection。

这里不加载 embedding 模型，只看元信息、原文和向量条数，
避免打开浏览页面就触发 2GB 模型加载。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from app.services.paths import annual_path
from lite_rag import schema as schema_mod
from lite_rag.config import resolve_path
from lite_rag.store import (
    CHUNK_TABLES,
    chunk_select_columns,
    configured_collection_names,
    collection_map,
    connect_db,
    count_chunks,
    required_columns,
)

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


class ExplorerError(ValueError):
    """筛选条件或对象名不合法。"""


def _db_path(cfg: dict) -> Path:
    return resolve_path(cfg, cfg["paths"]["meta_db"])


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _scope(scope: str) -> str:
    if scope not in CHUNK_TABLES:
        names = "、".join(CHUNK_TABLES)
        raise ExplorerError(f"scope 只能是 {names}")
    return scope


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------- sqlite


def db_stats(cfg: dict) -> dict[str, Any]:
    db_path = _db_path(cfg)
    if not db_path.is_file():
        return {"ready": False, "path": str(db_path), "scopes": {}}
    conn = _ro_connect(db_path)
    try:
        scopes: dict[str, Any] = {}
        for scope, table in CHUNK_TABLES.items():
            if not _table_exists(conn, table):
                scopes[scope] = {
                    "table": table,
                    "exists": False,
                    "chunks": 0,
                    "docs": 0,
                    "doc_types": {},
                    "models": [],
                }
                continue
            chunks = int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
            docs = int(
                conn.execute(f"SELECT COUNT(DISTINCT source_doc_id) AS n FROM {table}").fetchone()["n"]
            )
            rows = conn.execute(
                f"SELECT doc_type, COUNT(*) AS n FROM {table} GROUP BY doc_type ORDER BY n DESC"
            ).fetchall()
            models = [
                row["embed_model_name"]
                for row in conn.execute(
                    f"""
                    SELECT DISTINCT embed_model_name
                    FROM {table}
                    WHERE embed_model_name IS NOT NULL AND embed_model_name != ''
                    ORDER BY embed_model_name
                    """
                ).fetchall()
            ]
            scopes[scope] = {
                "table": table,
                "exists": True,
                "chunks": chunks,
                "docs": docs,
                "doc_types": {row["doc_type"]: int(row["n"]) for row in rows},
                "models": models,
            }
        total = sum(item["chunks"] for item in scopes.values())
    finally:
        conn.close()
    return {
        "ready": True,
        "path": str(db_path),
        "size": db_path.stat().st_size,
        "total": total,
        "scopes": scopes,
        "tables": list(CHUNK_TABLES.values()),
    }


def list_rows(
    cfg: dict,
    *,
    scope: str,
    page: int = 1,
    size: int = DEFAULT_PAGE_SIZE,
    q: str = "",
    doc_type: str = "",
    stock_code: str = "",
    source_doc_id: str = "",
) -> dict[str, Any]:
    _scope(scope)
    db_path = _db_path(cfg)
    if not db_path.is_file():
        raise ExplorerError(f"没有找到 {db_path}，请先导入数据")
    page = max(1, int(page))
    size = max(1, min(MAX_PAGE_SIZE, int(size)))

    allowed = required_columns(scope)
    table = CHUNK_TABLES[scope]
    where: list[str] = []
    params: list[Any] = []
    if q:
        where.append("(chunk_text LIKE ? OR title LIKE ? OR source_name LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like])
    if doc_type and "doc_type" in allowed:
        where.append("doc_type = ?")
        params.append(doc_type)
    if stock_code and "stock_code" in allowed:
        where.append("stock_code = ?")
        params.append(stock_code)
    if source_doc_id:
        where.append("source_doc_id = ?")
        params.append(source_doc_id)
    clause = f" WHERE {' AND '.join(where)}" if where else ""

    conn = _ro_connect(db_path)
    try:
        if not _table_exists(conn, table):
            raise ExplorerError(f"表 {table} 不存在，请先导入数据")
        total = int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}{clause}", params).fetchone()["n"])
        rows = conn.execute(
            f"SELECT {chunk_select_columns(scope)} FROM {table}{clause} ORDER BY id LIMIT ? OFFSET ?",
            [*params, size, (page - 1) * size],
        ).fetchall()
    finally:
        conn.close()

    return {
        "scope": scope,
        "table": table,
        "page": page,
        "size": size,
        "total": total,
        "pages": max(1, (total + size - 1) // size),
        "columns": [name for name in rows[0].keys()] if rows else None,
        "rows": [dict(row) for row in rows],
    }


def list_docs(
    cfg: dict,
    *,
    scope: str,
    q: str = "",
    limit: int = 500,
) -> dict[str, Any]:
    _scope(scope)
    db_path = _db_path(cfg)
    if not db_path.is_file():
        return {"scope": scope, "docs": []}
    table = CHUNK_TABLES[scope]
    allowed = required_columns(scope)
    extra = [name for name in ("stock_name", "stock_code") if name in allowed]
    select_extra = "".join(f", MIN({name}) AS {name}" for name in extra)
    where = ""
    params: list[Any] = []
    if q:
        where = " WHERE (title LIKE ? OR source_name LIKE ?)"
        like = f"%{q}%"
        params.extend([like, like])

    conn = _ro_connect(db_path)
    try:
        if not _table_exists(conn, table):
            return {"scope": scope, "docs": []}
        rows = conn.execute(
            f"""
            SELECT source_doc_id, MIN(source_name) AS source_name, MIN(source_path) AS source_path,
                   MIN(doc_type) AS doc_type, MIN(title) AS title,
                   COUNT(*) AS chunks, MIN(chunk_idx) AS first_chunk, MAX(chunk_idx) AS last_chunk
                   {select_extra}
            FROM {table}{where}
            GROUP BY source_doc_id
            ORDER BY MIN(source_name)
            LIMIT ?
            """,
            [*params, max(1, min(2000, int(limit)))],
        ).fetchall()
    finally:
        conn.close()
    return {"scope": scope, "docs": [dict(row) for row in rows]}


def scope_chunks(cfg: dict) -> dict[str, int]:
    db_path = _db_path(cfg)
    if not db_path.is_file():
        return {scope: 0 for scope in CHUNK_TABLES}
    conn = connect_db(db_path)
    try:
        return {scope: count_chunks(conn, scope) for scope in CHUNK_TABLES}
    finally:
        conn.close()


# ---------------------------------------------------------------- chroma


def _collection_name(collection: Any) -> str:
    return str(getattr(collection, "name", collection))


def _chroma(cfg: dict):
    from lite_rag.store import open_chroma

    return open_chroma(cfg)


def chroma_collections(cfg: dict) -> dict[str, Any]:
    path = resolve_path(cfg, cfg["paths"]["chroma_dir"])
    if not path.is_dir():
        return {"path": str(path), "collections": []}
    client = _chroma(cfg)
    reverse: dict[str, list[str]] = {}
    try:
        mapping = collection_map(cfg)
    except SystemExit as exc:
        raise ExplorerError(str(exc)) from exc
    for doc_type, name in mapping.items():
        reverse.setdefault(name, []).append(doc_type)

    try:
        listed = client.list_collections()
    except Exception as exc:  # noqa: BLE001
        raise ExplorerError(f"读取 Chroma collection 失败: {exc}") from exc

    out = []
    for collection in listed:
        name = _collection_name(collection)
        try:
            count = int(collection.count())
        except Exception:  # noqa: BLE001
            count = None
        out.append(
            {
                "name": name,
                "count": count,
                "doc_types": reverse.get(name, []),
                "configured": name in configured_collection_names(cfg),
            }
        )
    out.sort(key=lambda item: item["name"])
    return {"path": str(resolve_path(cfg, cfg["paths"]["chroma_dir"])), "collections": out}


def _allowed_collections(cfg: dict) -> set[str]:
    try:
        names = set(configured_collection_names(cfg))
    except SystemExit as exc:
        raise ExplorerError(str(exc)) from exc
    path = resolve_path(cfg, cfg["paths"]["chroma_dir"])
    if not path.is_dir():
        return names
    try:
        client = _chroma(cfg)
        names.update(_collection_name(item) for item in client.list_collections())
    except Exception:  # noqa: BLE001 - 读不到就只用配置里的
        pass
    return names


def chroma_items(
    cfg: dict,
    *,
    name: str,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    if name not in _allowed_collections(cfg):
        raise ExplorerError(f"不认识的 collection: {name}")
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    client = _chroma(cfg)
    try:
        collection = client.get_collection(name)
    except Exception as exc:  # noqa: BLE001
        raise ExplorerError(f"找不到 collection: {name}") from exc

    try:
        data = collection.get(limit=limit, offset=offset, include=["metadatas", "documents"])
    except TypeError:
        try:
            data = collection.get(limit=limit, offset=offset)
        except Exception as exc:  # noqa: BLE001
            raise ExplorerError(f"读取 collection 失败: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise ExplorerError(f"读取 collection 失败: {exc}") from exc

    ids = list(data.get("ids") or [])
    metas = list(data.get("metadatas") or [])
    docs = list(data.get("documents") or [])
    items = []
    for index, item_id in enumerate(ids):
        items.append(
            {
                "id": item_id,
                "metadata": metas[index] if index < len(metas) else {},
                "document": docs[index] if index < len(docs) else "",
            }
        )
    return {
        "name": name,
        "offset": offset,
        "limit": limit,
        "count": int(collection.count()),
        "items": items,
    }


# ---------------------------------------------------------------- 文件对照


def split_target(cfg: dict, pdf: Path) -> Path:
    source = annual_path(cfg, "raw_annual_dir").resolve()
    output = annual_path(cfg, "split_annual_dir").resolve()
    try:
        rel = pdf.resolve().relative_to(source)
    except ValueError:
        rel = Path(pdf.name)
    return output / rel.with_suffix(".json")


def _relative(cfg: dict, path: Path) -> str:
    root = resolve_path(cfg, ".").resolve()
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(path)


def sources(cfg: dict, stock_code: str | None = None) -> dict[str, Any]:
    raw_root = annual_path(cfg, "raw_annual_dir")
    search_root = raw_root / stock_code if stock_code else raw_root
    files: list[dict[str, Any]] = []
    if search_root.is_dir():
        for pdf in sorted(search_root.rglob("*.pdf")):
            target = split_target(cfg, pdf)
            files.append(
                {
                    "stock_code": pdf.parent.name,
                    "filename": pdf.name,
                    "raw_path": _relative(cfg, pdf),
                    "raw_size": pdf.stat().st_size,
                    "raw_mtime": pdf.stat().st_mtime,
                    "split_path": _relative(cfg, target),
                    "split_exists": target.is_file(),
                    "split_mtime": target.stat().st_mtime if target.is_file() else None,
                    "stale": target.is_file() and target.stat().st_mtime < pdf.stat().st_mtime,
                }
            )
    split_root = annual_path(cfg, "split_annual_dir")
    json_count = len(list(split_root.rglob("*.json"))) if split_root.is_dir() else 0
    return {
        "raw_root": _relative(cfg, raw_root) if raw_root.exists() else str(raw_root),
        "split_root": _relative(cfg, split_root) if split_root.exists() else str(split_root),
        "pdf_count": len(files),
        "json_count": json_count,
        "files": files,
    }


def overview(cfg: dict) -> dict[str, Any]:
    stats = db_stats(cfg)
    bm25: dict[str, Any] = {}
    from lite_rag.store import bm25_paths

    for scope, path in bm25_paths(cfg).items():
        bm25[scope] = {
            "path": _relative(cfg, path),
            "exists": path.is_file(),
            "size": path.stat().st_size if path.is_file() else 0,
        }
    try:
        collections = chroma_collections(cfg)["collections"]
    except ExplorerError:
        collections = []
    by_collection = {item["name"]: item for item in collections}
    schema = schema_mod.load_schema()
    for scope, item in stats["scopes"].items():
        collection_name = schema.scope(scope).collection
        collection = by_collection.get(collection_name)
        count = collection["count"] if collection is not None else 0
        item["collection"] = collection_name
        item["vectors"] = count
        item["vector_unknown"] = bool(collection is not None and count is None)
    source_info = sources(cfg)
    return {
        "db": stats,
        "bm25": bm25,
        "chroma": {
            "path": _relative(cfg, resolve_path(cfg, cfg["paths"]["chroma_dir"])),
            "collections": collections,
            "total": sum(item["count"] or 0 for item in collections),
        },
        "corpus": {
            "pdf_count": source_info["pdf_count"],
            "json_count": source_info["json_count"],
            "raw_root": source_info["raw_root"],
            "split_root": source_info["split_root"],
        },
    }

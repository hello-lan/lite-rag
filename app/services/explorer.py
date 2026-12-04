"""只读浏览：sqlite chunk 表与 Chroma collection。

这里不加载 embedding 模型，只看元信息、原文和向量条数，
避免打开浏览页面就触发 2GB 模型加载。
"""

from __future__ import annotations

import json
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
MAX_METADATA_FILTERS = 10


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


def _metadata_filters(
    scope: str,
    metadata: str | dict[str, Any] | None,
    *,
    allowed: set[str] | None = None,
) -> dict[str, Any]:
    """解析页面传入的等值筛选条件，只接受白名单内的非空标量。"""
    if not metadata:
        return {}
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except json.JSONDecodeError as exc:
            raise ExplorerError("metadata 必须是合法的 JSON 对象") from exc
    if not isinstance(metadata, dict):
        raise ExplorerError("metadata 必须是 JSON 对象")
    if len(metadata) > MAX_METADATA_FILTERS:
        raise ExplorerError(f"metadata 最多允许 {MAX_METADATA_FILTERS} 个条件")

    defined = {item.name: item for item in schema_mod.scope(scope).fields.values()}
    permitted = allowed or {
        name for name, item in defined.items() if item.role == "meta"
    }
    parsed: dict[str, Any] = {}
    for name, value in metadata.items():
        if name not in permitted:
            names = "、".join(sorted(permitted)) or "无"
            raise ExplorerError(f"字段 {name} 不能筛选；可用字段：{names}")
        if value is None or isinstance(value, (dict, list, tuple, bool)):
            raise ExplorerError(f"字段 {name} 的筛选值必须是字符串或数字")
        text = str(value).strip()
        if not text:
            continue
        field = defined.get(name)
        if field is not None and field.type == "int":
            try:
                parsed[name] = int(text)
            except ValueError as exc:
                raise ExplorerError(f"字段 {name} 必须是整数") from exc
        else:
            parsed[name] = text
    return parsed


def _chroma_filter_fields() -> set[str]:
    names = {"source_doc_id", "doc_type"}
    for scope_name in schema_mod.scopes():
        names.update(schema_mod.scope(scope_name).chroma_fields)
    return names


def _sqlite_chunk_texts(cfg: dict, scope: str, ids: list[Any]) -> dict[str, str]:
    """旧版 collection 可能没有保存 documents，用同 id 的 sqlite 原文回填。"""
    db_path = _db_path(cfg)
    if not db_path.is_file():
        return {}
    table = CHUNK_TABLES.get(scope)
    if not table or "chunk_text" not in required_columns(scope):
        return {}
    numeric_ids: list[int] = []
    for value in ids:
        try:
            numeric_ids.append(int(value))
        except (TypeError, ValueError):
            continue
    if not numeric_ids:
        return {}
    placeholders = ",".join("?" for _ in numeric_ids)
    conn = _ro_connect(db_path)
    try:
        if not _table_exists(conn, table):
            return {}
        rows = conn.execute(
            f"SELECT id, chunk_text FROM {table} WHERE id IN ({placeholders})",
            numeric_ids,
        ).fetchall()
        return {str(row["id"]): row["chunk_text"] or "" for row in rows}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _sqlite_matching_chunk_ids(cfg: dict, scope: str, q: str) -> list[int]:
    """Chroma 未保存 documents 时，用 sqlite 原文定位对应向量 ID。"""
    db_path = _db_path(cfg)
    table = CHUNK_TABLES.get(scope)
    if not db_path.is_file() or not table or "chunk_text" not in required_columns(scope):
        return []
    conn = _ro_connect(db_path)
    try:
        if not _table_exists(conn, table):
            return []
        rows = conn.execute(
            f"SELECT id FROM {table} WHERE chunk_text LIKE ? ORDER BY id",
            (f"%{q}%",),
        ).fetchall()
        return [int(row["id"]) for row in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _collection_scope(name: str) -> str | None:
    for candidate in schema_mod.scopes():
        if schema_mod.scope(candidate).collection == name:
            return candidate
    return None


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
    metadata: str | dict[str, Any] | None = None,
    order: str = "id",
    direction: str = "asc",
    chunk_id: int | None = None,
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
        where.append(
            "(chunk_text LIKE ? OR title LIKE ? OR source_name LIKE ? OR source_path LIKE ?)"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like])
    if doc_type and "doc_type" in allowed:
        where.append("doc_type = ?")
        params.append(doc_type)
    if stock_code and "stock_code" in allowed:
        where.append("stock_code = ?")
        params.append(stock_code)
    if source_doc_id:
        where.append("source_doc_id = ?")
        params.append(source_doc_id)
    if chunk_id is not None:
        where.append("id = ?")
        params.append(int(chunk_id))
    for name, value in _metadata_filters(scope, metadata).items():
        if name not in allowed:
            raise ExplorerError(f"字段 {name} 不存在于 {scope}")
        where.append(f"{name} = ?")
        params.append(value)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    order_column = {"id": "id", "chunk_idx": "chunk_idx"}.get(order)
    if order_column is None:
        raise ExplorerError("order 只能是 id 或 chunk_idx")
    order_direction = direction.strip().lower()
    if order_direction not in {"asc", "desc"}:
        raise ExplorerError("direction 只能是 asc 或 desc")

    conn = _ro_connect(db_path)
    try:
        if not _table_exists(conn, table):
            raise ExplorerError(f"表 {table} 不存在，请先导入数据")
        total = int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}{clause}", params).fetchone()["n"])
        rows = conn.execute(
            f"""
            SELECT {chunk_select_columns(scope)}
            FROM {table}{clause}
            ORDER BY {order_column} {order_direction.upper()}
            LIMIT ? OFFSET ?
            """,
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
    page: int = 1,
    size: int = 20,
    doc_type: str = "",
    stock_code: str = "",
    metadata: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    _scope(scope)
    page = max(1, int(page))
    size = max(1, min(2000, int(size)))
    db_path = _db_path(cfg)
    if not db_path.is_file():
        return {
            "scope": scope,
            "docs": [],
            "page": page,
            "size": size,
            "total": 0,
            "pages": 1,
        }
    table = CHUNK_TABLES[scope]
    allowed = required_columns(scope)
    extra = [name for name in ("stock_name", "stock_code") if name in allowed]
    select_extra = "".join(f", MIN({name}) AS {name}" for name in extra)
    where: list[str] = []
    params: list[Any] = []
    if q:
        where.append("(title LIKE ? OR source_name LIKE ? OR source_path LIKE ?)")
        like = f"%{q}%"
        params.extend([like, like, like])
    if doc_type and "doc_type" in allowed:
        where.append("doc_type = ?")
        params.append(doc_type)
    if stock_code and "stock_code" in allowed:
        where.append("stock_code = ?")
        params.append(stock_code)
    for name, value in _metadata_filters(scope, metadata).items():
        if name not in allowed:
            raise ExplorerError(f"字段 {name} 不存在于 {scope}")
        where.append(f"{name} = ?")
        params.append(value)
    clause = f" WHERE {' AND '.join(where)}" if where else ""

    conn = _ro_connect(db_path)
    try:
        if not _table_exists(conn, table):
            return {
                "scope": scope,
                "docs": [],
                "page": page,
                "size": size,
                "total": 0,
                "pages": 1,
            }
        total = int(
            conn.execute(
                f"SELECT COUNT(DISTINCT source_doc_id) AS n FROM {table}{clause}",
                params,
            ).fetchone()["n"]
        )
        rows = conn.execute(
            f"""
            SELECT source_doc_id, MIN(source_name) AS source_name, MIN(source_path) AS source_path,
                   MIN(doc_type) AS doc_type, MIN(title) AS title,
                   COUNT(*) AS chunks, MIN(chunk_idx) AS first_chunk, MAX(chunk_idx) AS last_chunk
                   {select_extra}
            FROM {table}{clause}
            GROUP BY source_doc_id
            ORDER BY MIN(source_name)
            LIMIT ? OFFSET ?
            """,
            [*params, size, (page - 1) * size],
        ).fetchall()
    finally:
        conn.close()
    return {
        "scope": scope,
        "docs": [dict(row) for row in rows],
        "page": page,
        "size": size,
        "total": total,
        "pages": max(1, (total + size - 1) // size),
    }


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
    try:
        client = _chroma(cfg)
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        raise ExplorerError(f"打开 Chroma 失败: {exc}") from exc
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
    q: str = "",
    item_id: str = "",
    metadata: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    if name not in _allowed_collections(cfg):
        raise ExplorerError(f"不认识的 collection: {name}")
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    try:
        client = _chroma(cfg)
    except Exception as exc:  # noqa: BLE001
        raise ExplorerError(f"无法打开 Chroma: {exc}") from exc
    try:
        collection = client.get_collection(name)
    except Exception as exc:  # noqa: BLE001
        raise ExplorerError(f"找不到 collection: {name}") from exc

    collection_scope = _collection_scope(name)
    scope_name = collection_scope or schema_mod.scopes()[0]
    filters: list[dict[str, Any]] = []
    for field, value in _metadata_filters(
        scope_name, metadata, allowed=_chroma_filter_fields()
    ).items():
        filters.append({field: value})
    where = None
    if len(filters) == 1:
        where = filters[0]
    elif filters:
        where = {"$and": filters}
    where_document = {"$contains": q} if q else None
    ids = [item_id] if item_id else None
    if q and collection_scope:
        matched_ids = _sqlite_matching_chunk_ids(cfg, collection_scope, q)
        if item_id:
            matched_ids = [value for value in matched_ids if str(value) == str(item_id)]
        ids = [str(value) for value in matched_ids] or ["__explorer_no_match__"]
        where_document = None

    def get_items(*, with_page: bool, with_content: bool) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "include": ["metadatas", "documents"] if with_content else [],
            "where": where,
            "where_document": where_document,
            "ids": ids,
        }
        if with_page:
            kwargs.update({"limit": limit, "offset": offset})
        # Chroma 不同版本对空 None 参数和 include 的兼容性不同。
        kwargs = {key: value for key, value in kwargs.items() if value is not None}
        try:
            return collection.get(**kwargs)
        except TypeError:
            kwargs.pop("include", None)
            return collection.get(**kwargs)

    try:
        data = get_items(with_page=True, with_content=True)
        matched = get_items(with_page=False, with_content=False)
    except Exception as exc:  # noqa: BLE001
        detail = f"读取 collection 失败: {exc}"
        if q:
            detail += "；请确认当前 Chroma 版本支持文本过滤"
        raise ExplorerError(detail) from exc

    ids = list(data.get("ids") or [])
    metas = list(data.get("metadatas") or [])
    docs = list(data.get("documents") or [])
    fallback_docs = _sqlite_chunk_texts(cfg, scope_name, ids)
    items = []
    for index, item_id in enumerate(ids):
        items.append(
            {
                "id": item_id,
                "metadata": metas[index] if index < len(metas) else {},
                "document": (
                    docs[index]
                    if index < len(docs) and docs[index]
                    else fallback_docs.get(str(item_id), "")
                ),
            }
        )
    return {
        "name": name,
        "offset": offset,
        "limit": limit,
        "count": int(collection.count()),
        "matched_count": len(matched.get("ids") or []),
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

"""知识库：chunk 原文在 sqlite，向量在 Chroma，关键词在 BM25。

表结构、列、索引、Chroma metadata 与可筛选字段全部由 schema.yaml 推导，
这里不再重复定义一份。
"""

from __future__ import annotations

import gc
import logging
import os
import pickle
import re
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from lite_rag import schema as schema_mod
from common.config import ROOT, log, resolve_path
from lite_rag.meta import DocMeta, SearchFilter, doc_from_row

_PUNCT = re.compile(r"^[\s\W_]+$", re.UNICODE)
_jieba_ready = False
_model = None

# 按 scope 分表；id 只在表内唯一，检索与 BM25 必须带 scope。
CHUNK_TABLES = {name: item.table for name, item in schema_mod.load_schema().scopes.items()}


def _sync_schema(loaded) -> None:
    """schema.yaml 变了之后就地刷新表名映射，保持已导入的引用仍然有效。"""
    CHUNK_TABLES.clear()
    CHUNK_TABLES.update({name: item.table for name, item in loaded.scopes.items()})


schema_mod.on_reload(_sync_schema)


def required_columns(scope: str) -> frozenset[str]:
    return frozenset(schema_mod.sqlite_columns(scope))


def chunk_select_columns(scope: str) -> str:
    """查询用列：不含 created_at；scope 用表所属分区的字面量补回。"""
    cols = [name for name in schema_mod.sqlite_columns(scope) if name != "created_at"]
    quoted = scope.replace("'", "''")
    return f"'{quoted}' AS scope, " + ", ".join(cols)


def _non_embed_fields(scope: str) -> tuple[str, ...]:
    scoped = schema_mod.scope(scope)
    embed = scoped.embed_field
    return tuple(name for name in scoped.fields if name != embed)


def connect_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = "DEFERRED"
    return conn


def chunk_table(scope: str) -> str:
    table = CHUNK_TABLES.get(scope)
    if not table:
        names = "、".join(CHUNK_TABLES)
        raise ValueError(f"scope 只能是 {names}")
    return table


def scopes_for_filter(filt: SearchFilter) -> list[str]:
    """按筛选推断要查哪些 scope。跨 scope 时 id 会冲突，检索侧应只要一个。"""
    if filt.scope:
        return [filt.scope]
    if filt.doc_type:
        found = schema_mod.scope_for_doc_type(filt.doc_type)
        return [found] if found else []
    keys = {name for name, value in filt.criteria.items() if value}
    if not keys:
        return list(schema_mod.scopes())
    return [
        name
        for name in schema_mod.scopes()
        if keys <= set(schema_mod.sqlite_columns(name))
    ]


def require_one_scope(filt: SearchFilter) -> str:
    scopes = scopes_for_filter(filt)
    if len(scopes) == 1:
        return scopes[0]
    names = "、".join(schema_mod.scopes())
    raise SystemExit(f"查询需要明确的 scope（{names}）")


def bm25_paths(cfg: dict) -> dict[str, Path]:
    return {name: schema_mod.bm25_path(cfg, name) for name in schema_mod.scopes()}


def bm25_path_for(cfg: dict, scope: str) -> Path:
    return schema_mod.bm25_path(cfg, scope)


def schema_is_current(db_path: Path) -> bool:
    if not db_path.exists():
        return False
    return not schema_mod.plan_ddl(db_path)


def init_meta_db(db_path: Path, *, reset: bool = False) -> bool:
    """确保各 scope 分表是 schema.yaml 描述的结构。

    纯新增列会自动 ADD COLUMN；删列、改类型需要显式 reset=True。
    返回是否清掉了旧库。
    """
    return schema_mod.apply_ddl(db_path, reset=reset)


def _find_source_table(conn: sqlite3.Connection, source_doc_id: str) -> str | None:
    for table in CHUNK_TABLES.values():
        row = conn.execute(
            f"SELECT 1 FROM {table} WHERE source_doc_id = ? LIMIT 1",
            (source_doc_id,),
        ).fetchone()
        if row:
            return table
    return None


def _scope_for_table(table: str) -> str:
    for scope, name in CHUNK_TABLES.items():
        if name == table:
            return scope
    raise ValueError(f"未知 chunk 表: {table}")


def load_doc_chunks(
    conn: sqlite3.Connection,
    source_doc_id: str,
    *,
    scope: str | None = None,
) -> list[sqlite3.Row]:
    if scope:
        table = chunk_table(scope)
        columns = chunk_select_columns(scope)
        return conn.execute(
            f"""
            SELECT {columns}
            FROM {table}
            WHERE source_doc_id = ?
            ORDER BY chunk_idx
            """,
            (source_doc_id,),
        ).fetchall()
    table = _find_source_table(conn, source_doc_id)
    if not table:
        return []
    columns = chunk_select_columns(_scope_for_table(table))
    return conn.execute(
        f"""
        SELECT {columns}
        FROM {table}
        WHERE source_doc_id = ?
        ORDER BY chunk_idx
        """,
        (source_doc_id,),
    ).fetchall()


def delete_doc(conn: sqlite3.Connection, client, cfg: dict, source_doc_id: str) -> int:
    table = _find_source_table(conn, source_doc_id)
    if not table:
        return 0
    rows = conn.execute(f"SELECT id FROM {table} WHERE source_doc_id = ?", (source_doc_id,)).fetchall()
    ids = [str(row["id"]) for row in rows]
    delete_vector_ids(client, cfg, ids)
    _delete_where_source(client, cfg, source_doc_id)
    conn.execute(f"DELETE FROM {table} WHERE source_doc_id = ?", (source_doc_id,))
    return len(ids)


def insert_chunks(
    conn: sqlite3.Connection,
    *,
    source_doc_id: str,
    source_name: str,
    source_path: str,
    texts: list[str],
    split_cfg: str,
    embed_model_name: str,
    docs: list[DocMeta],
) -> list[int]:
    if len(docs) != len(texts):
        raise ValueError("元信息数量与 chunk 数量不一致")
    scopes = {doc.scope for doc in docs}
    if len(scopes) != 1:
        raise ValueError("同一文档的 chunk 必须属于同一个 scope")
    scope = next(iter(scopes))
    scoped = schema_mod.scope(scope)
    embed = scoped.embed_field
    extra = _non_embed_fields(scope)

    columns = [
        "source_doc_id",
        "source_name",
        "source_path",
        embed,
        "chunk_idx",
        "split_config",
        "embed_model_name",
        "doc_type",
        "title",
        *extra,
    ]
    placeholders = ", ".join("?" for _ in columns)
    sql = f"INSERT INTO {scoped.table} ({', '.join(columns)}) VALUES ({placeholders})"

    ids: list[int] = []
    for index, (text, doc) in enumerate(zip(texts, docs)):
        values: list = [
            source_doc_id,
            source_name,
            source_path,
            text,
            index,
            split_cfg,
            embed_model_name,
            doc.doc_type,
            doc.title,
        ]
        values.extend(
            doc.values.get(name, scoped.field(name).default()) if scoped.field(name) else ""
            for name in extra
        )
        cursor = conn.execute(sql, values)
        ids.append(int(cursor.lastrowid))
    return ids


def update_chunk_metas(conn: sqlite3.Connection, chunk_ids: list[int], docs: list[DocMeta]) -> None:
    if len(chunk_ids) != len(docs):
        raise ValueError("元信息数量与 chunk 数量不一致")
    scopes = {doc.scope for doc in docs}
    if len(scopes) != 1:
        raise ValueError("同一批更新的 chunk 必须属于同一个 scope")
    scope = next(iter(scopes))
    scoped = schema_mod.scope(scope)
    extra = _non_embed_fields(scope)
    assignments = ", ".join(f"{name} = ?" for name in ("doc_type", "title", *extra))
    sql = f"UPDATE {scoped.table} SET {assignments} WHERE id = ?"
    for chunk_id, doc in zip(chunk_ids, docs):
        values: list = [doc.doc_type, doc.title]
        values.extend(
            doc.values.get(name, scoped.field(name).default()) if scoped.field(name) else ""
            for name in extra
        )
        conn.execute(sql, [*values, chunk_id])


def filter_chunk_ids(conn: sqlite3.Connection, filt: SearchFilter, *, scope: str) -> set[int] | None:
    table = chunk_table(scope)
    if not filt.active():
        return None
    clause, params = filt.sql(scope=scope)
    if not clause:
        # 筛选字段不属于这张表，不可能命中
        return set()
    rows = conn.execute(f"SELECT id FROM {table} WHERE {clause}", params).fetchall()
    return {int(row["id"]) for row in rows}


def fetch_chunks(conn: sqlite3.Connection, chunk_ids: list[int], *, scope: str) -> list[sqlite3.Row]:
    if not chunk_ids:
        return []
    table = chunk_table(scope)
    columns = chunk_select_columns(scope)
    placeholders = ",".join("?" * len(chunk_ids))
    rows = conn.execute(
        f"""
        SELECT {columns}
        FROM {table}
        WHERE id IN ({placeholders})
        """,
        chunk_ids,
    ).fetchall()
    by_id = {int(row["id"]): row for row in rows}
    return [by_id[chunk_id] for chunk_id in chunk_ids if chunk_id in by_id]


def list_source_docs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    rows: list[sqlite3.Row] = []
    for table in CHUNK_TABLES.values():
        rows.extend(
            conn.execute(
                f"SELECT DISTINCT source_doc_id, source_name, source_path FROM {table}"
            ).fetchall()
        )
    return rows


def count_chunks(conn: sqlite3.Connection, scope: str | None = None) -> int:
    if scope:
        table = chunk_table(scope)
        return int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
    total = 0
    for table in CHUNK_TABLES.values():
        total += int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
    return total


def iter_scope_rows(conn: sqlite3.Connection, scope: str):
    table = chunk_table(scope)
    columns = chunk_select_columns(scope)
    return conn.execute(f"SELECT {columns} FROM {table} ORDER BY id").fetchall()


_CHROMA_LOCK = threading.Lock()
_CHROMA_CACHE: dict[str, object] = {}


def open_chroma(cfg: dict):
    """打开（并缓存）Chroma 客户端。

    chromadb 第一次初始化会建 Rust 绑定；多线程同时首次创建会偶发
    ``'RustBindingsAPI' object has no attribute 'bindings'`` → “tenant 不存在”。
    状态聚合与库内检视会并发打开，所以这里串行化创建并复用同一个客户端。
    """
    try:
        import chromadb
        from chromadb.config import Settings
    except ImportError as exc:
        raise SystemExit("缺少 chromadb，请先执行 pip install -r requirements.txt") from exc

    path = resolve_path(cfg, cfg["paths"]["chroma_dir"])
    key = str(path)
    with _CHROMA_LOCK:
        client = _CHROMA_CACHE.get(key)
        if client is not None and path.is_dir():
            return client
        path.mkdir(parents=True, exist_ok=True)
        try:
            client = chromadb.PersistentClient(
                path=key,
                settings=Settings(anonymized_telemetry=False),
            )
        except TypeError:
            client = chromadb.PersistentClient(path=key)
        _CHROMA_CACHE[key] = client
        return client


def forget_chroma(cfg: dict | None = None) -> None:
    """丢弃缓存的 Chroma 客户端（目录被重建或测试隔离时用）。"""
    with _CHROMA_LOCK:
        if cfg is None:
            _CHROMA_CACHE.clear()
            return
        _CHROMA_CACHE.pop(str(resolve_path(cfg, cfg["paths"]["chroma_dir"])), None)


_COLLECTION_META = {"hnsw:space": "cosine"}


def collection_map(cfg: dict | None = None) -> dict[str, str]:
    """doc_type → collection 名。由 schema.yaml 推导。"""
    mapping: dict[str, str] = {}
    for item in schema_mod.load_schema().scopes.values():
        for doc_type in item.types:
            mapping[doc_type] = item.collection
    return mapping


def collection_name(cfg: dict | None, doc_type: str) -> str:
    name = collection_map(cfg).get(doc_type)
    if not name:
        raise SystemExit(f"doc_type={doc_type} 还没有对应的 Chroma collection")
    return name


def configured_collection_names(cfg: dict | None = None) -> list[str]:
    names: list[str] = []
    for item in schema_mod.load_schema().scopes.values():
        if item.collection not in names:
            names.append(item.collection)
    return names


def doc_types_for_filter(cfg: dict, filt: SearchFilter) -> list[str]:
    """按筛选决定要查哪些 doc_type。未指定类型和范围时返回配置里的全部类型。"""
    if filt.doc_type:
        collection_name(cfg, filt.doc_type)
        return [filt.doc_type]
    if filt.scope:
        schema_mod.scope(filt.scope)
        return sorted(schema_mod.types_by_scope()[filt.scope])
    keys = {name for name, value in filt.criteria.items() if value}
    if keys:
        types: list[str] = []
        for item in schema_mod.load_schema().scopes.values():
            if keys <= set(item.sqlite_columns):
                types.extend(item.doc_types)
        if types:
            return types
    return list(schema_mod.doc_type_labels())


def open_named_collection(client, name: str, reset: bool = False):
    if reset:
        try:
            client.delete_collection(name)
        except Exception:
            pass
    return client.get_or_create_collection(name=name, metadata=_COLLECTION_META)


def _delete_collection(client, name: str) -> None:
    try:
        client.delete_collection(name)
    except Exception:
        log.debug("删除 collection %s 失败", name, exc_info=True)


def reset_collections(client, cfg: dict) -> None:
    """知识库定义重置时清掉当前配置的 collection，再按配置建空库。"""
    for name in configured_collection_names(cfg):
        _delete_collection(client, name)
        open_named_collection(client, name)


def ensure_collections(client, cfg: dict) -> None:
    """建好配置里的 collection。"""
    for name in configured_collection_names(cfg):
        open_named_collection(client, name)


def delete_vector_ids(client, cfg: dict, ids: list[str]) -> None:
    if not ids:
        return
    for name in configured_collection_names(cfg):
        try:
            collection = client.get_collection(name)
        except Exception:
            continue
        for start in range(0, len(ids), 128):
            try:
                collection.delete(ids=ids[start : start + 128])
            except Exception:
                log.debug("按 chunk id 删除向量失败", exc_info=True)


def _delete_where_source(client, cfg: dict, source_doc_id: str) -> None:
    for name in configured_collection_names(cfg):
        try:
            collection = client.get_collection(name)
            collection.delete(where={"source_doc_id": source_doc_id})
        except Exception:
            log.debug("按文档 id 删除向量失败", exc_info=True)


def clear_source_vectors(client, cfg: dict, source_doc_ids: set[str], ids: list[str]) -> None:
    """从所有 collection 删掉这些 chunk，并按文档 id 再清一次。"""
    delete_vector_ids(client, cfg, ids)
    for source_doc_id in source_doc_ids:
        _delete_where_source(client, cfg, source_doc_id)


def chroma_meta(source_doc_id: str, doc: DocMeta) -> dict:
    """写进 Chroma 的 metadata：meta 字段加 doc_type（多类型语料才写）。空值不写。"""
    scoped = schema_mod.scope(doc.scope)
    meta: dict = {"source_doc_id": source_doc_id}
    for name in scoped.chroma_fields:
        if name == "doc_type":
            meta["doc_type"] = doc.doc_type
            continue
        defined = scoped.field(name)
        if defined is None:
            continue
        value = doc.values.get(name, defined.default())
        if value in ("", None):
            continue
        if defined.type == "int":
            if not value:
                continue
            meta[name] = int(value)
        else:
            meta[name] = value
    return meta


def chroma_where_fits(doc_types: list[str], filt: SearchFilter) -> bool:
    """筛选字段必须是每个目标语料都会写进 Chroma 的，否则这次向量检索没有命中。"""
    needed = {name for name, value in filt.criteria.items() if value}
    if filt.doc_type:
        needed.add("doc_type")
    if not needed:
        return True
    for doc_type in doc_types:
        scope_name = schema_mod.scope_for_doc_type(doc_type)
        if scope_name is None:
            return False
        scoped = schema_mod.scope(scope_name)
        allowed = set(scoped.chroma_fields)
        for name in needed:
            if name == "doc_type" and len(scoped.types) == 1:
                # 单类型语料：doc_type 由 collection 本身决定，不算筛选条件。
                continue
            if name not in allowed:
                return False
    return True


def vector_where(doc_type: str, base: dict | None) -> dict | None:
    """同一个 collection 里有多个大类时，按 doc_type 把这次查询收窄到当前类型。"""
    scope_name = schema_mod.scope_for_doc_type(doc_type)
    if scope_name is None:
        return base
    if "doc_type" not in schema_mod.chroma_fields(scope_name):
        return base
    typed = {"doc_type": doc_type}
    if not base:
        return typed
    if base.get("doc_type") == doc_type:
        return base
    clauses = base.get("$and")
    if isinstance(clauses, list):
        if any(isinstance(item, dict) and item.get("doc_type") == doc_type for item in clauses):
            return base
        return {"$and": [typed, *clauses]}
    return {"$and": [typed, base]}


def chroma_meta_from_row(row) -> dict:
    return chroma_meta(row["source_doc_id"], doc_from_row(row))


def chroma_upsert(collection, ids: list[str], embeddings: list[list[float]], metadatas: list[dict]) -> None:
    batch_size = 128
    for start in range(0, len(ids), batch_size):
        end = start + batch_size
        collection.upsert(
            ids=ids[start:end],
            embeddings=embeddings[start:end],
            metadatas=metadatas[start:end],
        )


def chroma_update_meta(collection, ids: list[str], metadatas: list[dict]) -> None:
    batch_size = 128
    for start in range(0, len(ids), batch_size):
        end = start + batch_size
        collection.update(ids=ids[start:end], metadatas=metadatas[start:end])


def chroma_has_ids(collection, chunk_ids: list[int]) -> bool:
    if not chunk_ids:
        return True
    found: set[str] = set()
    ids = [str(chunk_id) for chunk_id in chunk_ids]
    for start in range(0, len(ids), 100):
        got = collection.get(ids=ids[start : start + 100])
        found.update(got.get("ids") or [])
    return len(found) == len(ids)


def resolve_embedding_source(cfg: dict) -> str:
    name = cfg["embedding"]["model_name"]
    path = Path(name)
    if not path.is_absolute():
        path = (cfg.get("_root") or ROOT) / name
    if path.is_dir():
        return str(path)
    return name


def keep_model_loaded(cfg: dict) -> bool:
    """查询路径是否在本次编码后继续持有 embedding 模型。缺省为不常驻。"""
    embedding = cfg.get("embedding") or {}
    return bool(embedding.get("keep_in_memory", False))


def model_is_loaded() -> bool:
    return _model is not None


def release_model() -> None:
    """丢掉进程内的 embedding 模型，便于下一次检索重新加载。"""
    global _model
    if _model is None:
        return
    _model = None
    log.info("释放 embedding 模型")
    gc.collect()
    try:
        import torch
    except ImportError:
        return
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def get_model(cfg: dict):
    global _model
    if _model is not None:
        return _model
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise SystemExit("缺少 sentence-transformers，请先执行 pip install -r requirements.txt") from exc

    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    device = cfg["embedding"].get("device") or "auto"
    kwargs = {}
    if device != "auto":
        kwargs["device"] = device
    model_name = resolve_embedding_source(cfg)
    log.info("加载 embedding 模型 %s", model_name)
    model = SentenceTransformer(model_name, **kwargs)
    model.max_seq_length = int(cfg["embedding"].get("max_seq_length", 1024))
    _model = model
    return model


def embed_texts(
    model,
    texts: list[str],
    cfg: dict,
    is_query: bool = False,
    *,
    on_progress: Callable[[float, str], None] | None = None,
) -> list[list[float]]:
    prefix = ""
    if is_query:
        prefix = cfg["embedding"].get("query_instruction") or ""
    payload = [prefix + text for text in texts] if prefix else list(texts)
    batch_size = int(cfg["embedding"].get("batch_size", 8))
    normalize = bool(cfg["embedding"].get("normalize", True))
    if on_progress is None:
        vectors = model.encode(
            payload,
            batch_size=batch_size,
            normalize_embeddings=normalize,
            show_progress_bar=len(payload) > batch_size,
        )
    else:
        total = len(payload)
        encoded = []
        for start in range(0, total, batch_size):
            batch = payload[start : start + batch_size]
            encoded.extend(
                model.encode(
                    batch,
                    batch_size=batch_size,
                    normalize_embeddings=normalize,
                    show_progress_bar=False,
                )
            )
            done = min(total, start + len(batch))
            on_progress(done / total, f"正在生成向量 {done}/{total}")
        vectors = encoded
    return [row.tolist() for row in vectors]


def tokenize(text: str) -> list[str]:
    global _jieba_ready
    import jieba

    if not _jieba_ready:
        jieba.setLogLevel(logging.WARNING)
        jieba.initialize()
        _jieba_ready = True
    raw = [token.strip() for token in jieba.lcut(text) if token.strip()]
    tokens = [token for token in raw if not _PUNCT.match(token)]
    return tokens or raw or ["空"]


def rebuild_bm25(conn: sqlite3.Connection, index_path: Path, *, scope: str) -> int:
    from rank_bm25 import BM25Okapi

    table = chunk_table(scope)
    embed = schema_mod.embed_field(scope)
    rows = conn.execute(f"SELECT id, {embed} AS body FROM {table} ORDER BY id").fetchall()
    chunk_ids = [int(row["id"]) for row in rows]
    index_path.parent.mkdir(parents=True, exist_ok=True)
    if not chunk_ids:
        payload = {"scope": scope, "chunk_ids": [], "bm25": None}
    else:
        tokenized = [tokenize(row["body"]) for row in rows]
        payload = {"scope": scope, "chunk_ids": chunk_ids, "bm25": BM25Okapi(tokenized)}
    with index_path.open("wb") as f:
        pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
    return len(chunk_ids)


def rebuild_all_bm25(
    conn: sqlite3.Connection,
    cfg: dict,
    *,
    on_progress: Callable[[float, str], None] | None = None,
) -> int:
    total = 0
    items = list(bm25_paths(cfg).items())
    for index, (scope, path) in enumerate(items, start=1):
        if on_progress:
            on_progress(
                (index - 1) / len(items),
                f"正在重建 BM25 {index}/{len(items)}：{scope}",
            )
        count = rebuild_bm25(conn, path, scope=scope)
        total += count
        log.info("BM25[%s] 共 %s 个 chunk → %s", scope, count, path.name)
        if on_progress:
            on_progress(
                index / len(items),
                f"已重建 BM25 {index}/{len(items)}：{scope}",
            )
    return total


def load_bm25(index_path: Path, *, scope: str | None = None) -> dict:
    if not index_path.exists():
        raise SystemExit(f"没有找到 {index_path}，请先运行 python main.py ingest-split")
    with index_path.open("rb") as f:
        payload = pickle.load(f)
    if scope and payload.get("scope") not in (None, scope):
        raise SystemExit(f"BM25 索引 scope={payload.get('scope')} 与查询 {scope} 不一致，请重建")
    if not payload.get("chunk_ids") or payload.get("bm25") is None:
        raise SystemExit("BM25 索引是空的，请先运行 python main.py ingest-split")
    return payload

"""导入任务：把预切分 JSON 嵌入并写入 sqlite / Chroma / BM25。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.services.jobs import Job
from app.services.paths import annual_path
from lite_rag.config import resolve_path

MODES = {
    "normal": "嵌入并写入索引",
    "check": "只校验 JSON，不写库",
    "bm25_only": "只按 sqlite 原文重建 BM25",
}


def run_ingest(
    job: Job,
    cfg: dict,
    params: dict[str, Any],
    set_busy: Callable[[bool], None],
) -> dict[str, Any]:
    from lite_rag.ingest import ingest_split_documents

    mode = str(params.get("mode") or "normal")
    if mode not in MODES:
        raise SystemExit("mode 只能是 normal、check 或 bm25_only")

    split_scope = str(params.get("split_scope") or "annual")
    if split_scope not in {"annual", "all"}:
        raise SystemExit("split_scope 只能是 annual 或 all")

    force = bool(params.get("force"))
    check = mode == "check"
    bm25_only = mode == "bm25_only"

    if split_scope == "annual":
        split_dir: str | None = str(annual_path(cfg, "split_annual_dir"))
    else:
        split_dir = None

    job.log(f"导入模式：{MODES[mode]}")
    job.log(f"扫描目录：{split_dir or resolve_path(cfg, cfg['paths'].get('split_dir', 'corpus/03_splited'))}")
    if force:
        job.log("force=true：文本没变也会重新嵌入")

    if not check:
        set_busy(True)
        job.set_progress(0.15, "写入索引中，查询接口暂停…")
    else:
        job.set_progress(0.15, "校验 JSON…")

    try:
        ingest_split_documents(
            cfg,
            force=force,
            check=check,
            bm25_only=bm25_only,
            split_dir=split_dir,
        )
    finally:
        if not check:
            set_busy(False)

    job.set_progress(1.0, "完成")
    return _counts(cfg)


def _counts(cfg: dict) -> dict[str, Any]:
    from lite_rag.store import CHUNK_TABLES, connect_db, count_chunks

    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    if not db_path.is_file():
        return {"chunks": {}, "total": 0}
    conn = connect_db(db_path)
    try:
        per_scope = {scope: count_chunks(conn, scope) for scope in CHUNK_TABLES}
        total = count_chunks(conn)
    finally:
        conn.close()
    return {"chunks": per_scope, "total": total}

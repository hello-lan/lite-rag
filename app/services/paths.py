"""年报流水线目录。配置里没写时用默认值，老配置也能启动。"""

from __future__ import annotations

from pathlib import Path

from lite_rag.config import resolve_path

DEFAULTS = {
    "raw_annual_dir": "corpus/01_raw/annual_reports",
    "split_annual_dir": "corpus/03_splited/annual_reports",
    "segments_annual_dir": "corpus/02_processed/annual_reports",
}


def annual_path(cfg: dict, key: str) -> Path:
    if key not in DEFAULTS:
        raise KeyError(key)
    paths = cfg.get("paths") or {}
    return resolve_path(cfg, paths.get(key) or DEFAULTS[key])

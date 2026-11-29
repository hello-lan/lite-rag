"""PDF 上传：校验后落到 corpus/01_raw/annual_reports/<股票代码>/。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, BinaryIO

from lite_rag.config import resolve_path

from app.services.paths import annual_path

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MULTI_SPACE = re.compile(r"\s+")
_CHUNK = 1024 * 1024
_CODE = re.compile(r"^\d{6}$")
_YEAR = re.compile(r"20\d{2}")


class UploadError(ValueError):
    """上传被拒绝（参数或文件不合法）。"""


class UploadConflict(UploadError):
    """目标文件已存在且没有选择覆盖。"""


def _safe_name(name: str) -> str:
    base = Path(name).name
    base = _UNSAFE.sub("_", base)
    base = _MULTI_SPACE.sub(" ", base).strip(" ._")
    if not base:
        base = "untitled.pdf"
    if not base.lower().endswith(".pdf"):
        base += ".pdf"
    if len(base) > 120:
        stem = base[:-4][:110].rstrip(" ._")
        base = f"{stem}.pdf"
    return base


def _max_bytes(cfg: dict) -> int:
    raw = (cfg.get("app") or {}).get("max_upload_mb", 200)
    try:
        return int(float(raw) * 1024 * 1024)
    except (TypeError, ValueError):
        return 200 * 1024 * 1024


def _relative(cfg: dict, path: Path) -> str:
    root = resolve_path(cfg, ".").resolve()
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(path)


def upload_pdf(
    cfg: dict,
    *,
    stock_code: str,
    filename: str,
    stream: BinaryIO,
    overwrite: bool = False,
) -> dict[str, Any]:
    code = (stock_code or "").strip()
    if not _CODE.match(code):
        raise UploadError("股票代码需要是 6 位数字")

    name = _safe_name(filename or "")
    limit = _max_bytes(cfg)
    root = annual_path(cfg, "raw_annual_dir")
    target_dir = root / code
    target = target_dir / name

    if target.exists() and not overwrite:
        raise UploadConflict(f"{_relative(cfg, target)} 已存在，如需替换请勾选覆盖")

    target_dir.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".part")

    size = 0
    head = b""
    try:
        with temp.open("wb") as fh:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                if not head:
                    if b"%PDF" not in chunk[:1024]:
                        raise UploadError("文件内容不是 PDF（缺少 %PDF 头）")
                    head = chunk[:5]
                size += len(chunk)
                if size > limit:
                    raise UploadError(f"文件超过 {limit // (1024 * 1024)} MB 限制")
                fh.write(chunk)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise

    if size == 0:
        temp.unlink(missing_ok=True)
        raise UploadError("文件是空的")
    if not head.startswith(b"%PDF"):
        temp.unlink(missing_ok=True)
        raise UploadError("文件内容不是 PDF（缺少 %PDF 头）")

    os.replace(temp, target)

    years = _YEAR.findall(name)
    year = int(years[-1]) if years else None
    return {
        "stock_code": code,
        "filename": name,
        "path": _relative(cfg, target),
        "size": size,
        "year": year,
        "overwritten": overwrite,
        "warning": None
        if name.startswith(code)
        else f"文件名没有以 {code}_ 开头，建议改成 {code}_<标题>_<年份>.pdf 以便正确解析元信息",
    }


def list_uploads(cfg: dict, stock_code: str | None = None) -> list[dict[str, Any]]:
    root = annual_path(cfg, "raw_annual_dir")
    search_root = root / stock_code if stock_code and _CODE.match(stock_code) else root
    if not search_root.is_dir():
        return []
    out = []
    for path in sorted(search_root.rglob("*.pdf")):
        stat = path.stat()
        out.append(
            {
                "stock_code": path.parent.name,
                "filename": path.name,
                "path": _relative(cfg, path),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
            }
        )
    return out

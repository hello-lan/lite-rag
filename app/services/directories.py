"""导入目录选择器：只枚举配置的预切分目录及其可读子目录。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lite_rag.documents import iter_split_files
from lite_rag.ingest import resolve_import_directory


def _relative_to_root(root: Path, path: Path) -> str:
    relative = path.relative_to(root)
    return "." if relative == Path(".") else relative.as_posix()


def list_import_directories(
    cfg: dict,
    path: str | Path | None = None,
) -> dict[str, Any]:
    """返回页面目录选择器当前节点、父节点和可直接进入的子目录。

    页面不能浏览项目根目录，避免把代码目录暴露给目录选择器。路径先复用
    导入预检的规则解析，再限制在 paths.split_dir 及其子目录内。
    """

    root = Path(cfg.get("_root") or ".").resolve(strict=True)
    split_dir = (cfg.get("paths") or {}).get("split_dir")
    if not split_dir:
        raise ValueError("配置缺少 paths.split_dir")
    base = resolve_import_directory(cfg, split_dir)
    requested = str(path).strip() if path is not None else ""
    current = resolve_import_directory(cfg, requested) if requested else base
    try:
        current.relative_to(base)
    except ValueError as exc:
        base_relative = base.relative_to(root).as_posix()
        raise ValueError(f"目录选择器只能访问导入目录 {base_relative} 内的子目录") from exc

    entries: list[dict[str, str]] = []
    try:
        children = listed_children(current)
    except OSError as exc:
        raise ValueError(f"无法读取目录: {current}") from exc

    for child in children:
        if child.name.startswith("."):
            continue
        try:
            resolved = child.resolve(strict=True)
            resolved.relative_to(base)
        except (OSError, ValueError):
            # 拒绝失效链接和指向导入目录之外的链接。
            continue
        if not resolved.is_dir():
            continue
        entries.append(
            {
                "name": child.name,
                "path": child.relative_to(root).as_posix(),
                "json_count": len(iter_split_files(resolved)),
            }
        )

    entries.sort(key=lambda item: item["name"].casefold())
    base_relative = _relative_to_root(root, base)
    current_relative = _relative_to_root(root, current)
    parent = None
    if current != base:
        parent = _relative_to_root(root, current.parent)

    return {
        "root": base_relative,
        "path": current_relative,
        "parent": parent,
        "json_count": len(iter_split_files(current)),
        "entries": entries,
    }


def listed_children(path: Path) -> list[Path]:
    """拆出目录枚举，便于测试不可读目录时替换。"""

    return list(path.iterdir())

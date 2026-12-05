"""项目内文件选择器：枚举项目根目录下的文件和可进入目录。"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _relative_to_root(root: Path, path: Path) -> str:
    relative = path.relative_to(root)
    return "." if relative == Path(".") else relative.as_posix()


def _resolve_candidate(root: Path, raw: str) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=True)
        relative = resolved.relative_to(root)
    except FileNotFoundError as exc:
        raise ValueError(f"文件或目录不存在: {raw}") from exc
    except (OSError, ValueError) as exc:
        raise ValueError("文件选择器只能访问项目根目录内的文件") from exc
    if any(part.startswith(".") for part in relative.parts):
        raise ValueError("文件选择器不能访问隐藏文件或目录")
    return resolved


def list_project_files(cfg: dict, path: str | Path | None = None) -> dict[str, Any]:
    """返回当前目录、父目录和项目内的直接子项。

    传入文件路径时打开其父目录并预选该文件。选择器不返回项目根之外的
    符号链接，隐藏点文件，避免无意暴露本机配置。
    """

    root = Path(cfg.get("_root") or ".").resolve(strict=True)
    requested = str(path or "").strip()
    selected: str | None = None
    current = root
    if requested:
        resolved = _resolve_candidate(root, requested)
        if resolved.is_file():
            selected = _relative_to_root(root, resolved)
            current = resolved.parent
        elif resolved.is_dir():
            current = resolved
        else:
            raise ValueError(f"不是普通文件或目录: {requested}")

    try:
        children = list(current.iterdir())
    except OSError as exc:
        raise ValueError(f"无法读取目录: {current}") from exc

    entries: list[dict[str, str]] = []
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            resolved = child.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError):
            # 拒绝失效链接，以及指向项目根之外的链接。
            continue
        if resolved.is_dir():
            kind = "directory"
        elif resolved.is_file():
            kind = "file"
        else:
            continue
        entries.append(
            {
                "name": child.name,
                "path": _relative_to_root(root, resolved),
                "kind": kind,
            }
        )

    entries.sort(
        key=lambda item: (
            0 if item["kind"] == "directory" else 1,
            item["name"].casefold(),
        )
    )
    parent = None
    if current != root:
        parent = _relative_to_root(root, current.parent)
    return {
        "root": ".",
        "path": _relative_to_root(root, current),
        "parent": parent,
        "selected": selected,
        "entries": entries,
    }

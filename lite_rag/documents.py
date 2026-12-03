"""读入 corpus/03_splited 里已切分的 JSON。

lite_rag 只导入预切分结果；PDF / Markdown 抽取与切分由 scripts/ 完成。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from lite_rag import schema as schema_mod
from lite_rag.meta import DocMeta, doc_meta_from_fields
from lite_rag.meta import FRONT_KEYS

_SPLIT_KEYS = frozenset({"split", "meta", "chunks"})

# 这些规则无法只靠 schema.yaml 的字段类型表达：字段在哪些文档类型/章节里
# 属于业务上必须提供的信息。严格导入和页面预检共用这一份清单。
_REQUIRED_FIELDS = {
    "financial_report": ("stock_name", "stock_code", "period", "section", "published_on"),
    "investor_materials": ("stock_name", "stock_code", "year"),
    "knowledge": ("year", "published_on"),
}
_DOC_TYPE_REQUIRED_FIELDS = {
    "investment_theory": ("figure", "occasion"),
}
_ENTITY_SECTIONS = frozenset({"financials", "notes"})


def iter_split_files(split_dir: Path) -> list[Path]:
    if not split_dir.exists():
        return []
    files = [
        path
        for path in split_dir.rglob("*")
        if path.is_file() and path.suffix.lower() == ".json"
    ]
    return sorted(files, key=lambda path: path.as_posix().lower())


def _value_missing(defined, value: Any) -> bool:
    if value in (None, "", []):
        return True
    return defined.type == "int" and value in (0, "0")


def required_fields(scope: str, doc_type: str, values: dict[str, Any]) -> tuple[str, ...]:
    """返回一个 chunk 在业务上必须提供的字段。"""
    required = list(_REQUIRED_FIELDS.get(scope, ()))
    required.extend(_DOC_TYPE_REQUIRED_FIELDS.get(doc_type, ()))
    if scope == "financial_report" and values.get("section") in _ENTITY_SECTIONS:
        required.append("entity")
    return tuple(dict.fromkeys(required))


def _load_split_file(
    path: Path,
    *,
    expected_scope: str | None = None,
    strict: bool = False,
) -> tuple[list[str], list[DocMeta], str, list[str]]:
    """读入一份已切分 JSON；严格模式下校验目标知识库和业务必填字段。"""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 无法解析: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ValueError("JSON 必须是对象")
    unknown = sorted(set(loaded) - _SPLIT_KEYS)
    if unknown:
        raise ValueError("不认识的字段: " + "、".join(unknown))
    meta = loaded.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("meta 必须是对象")
    chunks = loaded.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("chunks 不能为空")
    if strict and "split" not in loaded:
        raise ValueError("split 必须存在且是非空字符串")
    split_name = loaded.get("split", "external")
    if not isinstance(split_name, str) or not split_name.strip():
        raise ValueError("split 必须是非空字符串")

    meta_scope = str(meta.get("scope") or "").strip()
    if strict:
        if not expected_scope:
            raise ValueError("严格校验需要目标知识库")
        if not meta_scope:
            raise ValueError("meta.scope 必须存在")
        if meta_scope != expected_scope:
            raise ValueError(
                f"meta.scope={meta_scope} 与目标知识库 {expected_scope} 不一致"
            )
        if not str(meta.get("doc_type") or "").strip():
            raise ValueError("meta.doc_type 必须存在")

    try:
        base = doc_meta_from_fields(meta, title_default=path.stem)
    except ValueError as exc:
        raise ValueError(f"meta: {exc}") from exc
    if strict and base.scope != expected_scope:
        raise ValueError(f"meta.scope={base.scope} 与目标知识库 {expected_scope} 不一致")

    warnings: set[str] = set()
    if strict:
        scoped = schema_mod.scope(expected_scope)
        allowed = {"scope", "doc_type", "title"} | set(scoped.fields)
        for key in sorted(set(meta) - allowed):
            if key in FRONT_KEYS:
                warnings.add(f"meta.{key} 不属于 {expected_scope}，导入时会忽略")

    texts: list[str] = []
    docs: list[DocMeta] = []
    for index, chunk in enumerate(chunks):
        if not isinstance(chunk, dict):
            raise ValueError(f"chunks[{index}] 必须是对象")
        if "text" not in chunk:
            raise ValueError(f"chunks[{index}] 缺少 text")
        text = chunk["text"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"chunks[{index}].text 必须是非空字符串")
        override = {key: value for key, value in chunk.items() if key != "text"}
        try:
            doc = doc_meta_from_fields(override, base=base) if override else base
        except ValueError as exc:
            raise ValueError(f"chunks[{index}]: {exc}") from exc
        if strict:
            if doc.scope != expected_scope:
                raise ValueError(
                    f"chunks[{index}].scope={doc.scope} 与目标知识库 {expected_scope} 不一致"
                )
            scoped = schema_mod.scope(expected_scope)
            allowed = {"scope", "doc_type", "title"} | set(scoped.fields)
            for key in sorted(set(override) - allowed):
                if key in FRONT_KEYS:
                    warnings.add(
                        f"chunks[{index}].{key} 不属于 {expected_scope}，导入时会忽略"
                    )
            effective = dict(meta)
            effective.update(override)
            for name in required_fields(doc.scope, doc.doc_type, effective):
                defined = scoped.field(name)
                if defined is None:
                    raise ValueError(f"chunks[{index}]: 未知必填字段 {name}")
                if name not in effective:
                    raise ValueError(f"chunks[{index}] 缺少必填字段 {name}")
                if _value_missing(defined, effective[name]):
                    raise ValueError(f"chunks[{index}].{name} 不能为空")
        texts.append(text.strip())
        docs.append(doc)
    return texts, docs, split_name.strip(), sorted(warnings)


def load_split_file(path: Path) -> tuple[list[str], list[DocMeta], str]:
    """读入一份已切分 JSON。返回正文、逐条元信息和 split 标记。"""
    texts, docs, split_name, _warnings = _load_split_file(path)
    return texts, docs, split_name


def load_split_file_checked(
    path: Path, *, expected_scope: str
) -> tuple[list[str], list[DocMeta], str, list[str]]:
    """严格读取：要求目标知识库一致，并检查业务必填字段。"""
    return _load_split_file(path, expected_scope=expected_scope, strict=True)


def source_doc_id(docs_dir: Path, path: Path) -> str:
    relative = path.resolve().relative_to(docs_dir.resolve()).as_posix()
    return hashlib.sha256(relative.encode("utf-8")).hexdigest()


def relative_to_root(cfg: dict, path: Path) -> str:
    root = cfg["_root"]
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.resolve().as_posix()

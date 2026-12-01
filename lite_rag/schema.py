"""知识库定义：schema.yaml 是唯一来源。

一条 chunk 由若干字段组成，每个字段标一个去向（role）：

- ``embed``  正文：存 sqlite，并编码成向量。每个语料恰好一个，只能是文本。
- ``meta``   元数据：存 sqlite，并写一份进 Chroma metadata；因此可被筛选。
- ``sqlite`` 只存 sqlite：能出现在命中和浏览里，但不能筛选。

表名、BM25 文件、collection 名、索引、Chroma metadata 的字段集合，
全部由这里推导出来，不再散落在 store / meta / config 里。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml

from lite_rag.config import ROOT, log, resolve_path

ROLES = ("embed", "meta", "sqlite")
FIELD_TYPES = ("text", "int", "enum")

DEFAULT_SCHEMA_PATH = "schema.yaml"

# 引擎维护的列，不出现在 schema.yaml 里，也不需要用户提供。
ENGINE_COLUMNS = (
    "id",
    "source_doc_id",
    "source_name",
    "source_path",
    "chunk_idx",
    "split_config",
    "embed_model_name",
    "created_at",
    "doc_type",
    "title",
)

_ENGINE_DDL = {
    "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
    "source_doc_id": "TEXT NOT NULL",
    "source_name": "TEXT NOT NULL",
    "source_path": "TEXT NOT NULL",
    "chunk_idx": "INTEGER NOT NULL",
    "split_config": "TEXT NOT NULL",
    "embed_model_name": "TEXT NOT NULL",
    "created_at": "TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
    "doc_type": "TEXT NOT NULL DEFAULT ''",
    "title": "TEXT NOT NULL DEFAULT ''",
}

# 历史遗留的表名。出现时整库重建。
LEGACY_TABLES = ("chunks", "company_chunks")


class SchemaError(ValueError):
    """schema.yaml 不合法。"""


# ------------------------------------------------------------------ 字段定义


@dataclass(frozen=True)
class FieldDef:
    name: str
    label: str
    role: str = "sqlite"
    type: str = "text"
    values: dict[str, str] = field(default_factory=dict)
    pattern: str | None = None
    minimum: int | None = None
    maximum: int | None = None

    @property
    def filtered(self) -> bool:
        """可被查询筛选：写进 Chroma metadata 的字段才筛得动。"""
        return self.role == "meta"

    @property
    def sqlite_type(self) -> str:
        return "INTEGER" if self.type == "int" else "TEXT"

    def ddl(self) -> str:
        if self.role == "embed":
            return "TEXT NOT NULL"
        if self.type == "int":
            return "INTEGER NOT NULL DEFAULT 0"
        return "TEXT NOT NULL DEFAULT ''"

    def default(self) -> Any:
        return 0 if self.type == "int" else ""

    def coerce(self, value: Any) -> Any:
        """校验并规整一个值。空值一律归一成默认值。"""
        if self.type == "int":
            return self._coerce_int(value)
        return self._coerce_text(value)

    def _coerce_int(self, value: Any) -> int:
        if value in (None, ""):
            return 0
        if isinstance(value, bool):
            raise ValueError(f"{self.label or self.name} 需要是整数")
        if isinstance(value, int):
            number = value
        elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
            number = int(value.strip())
        else:
            raise ValueError(f"{self.label or self.name} 需要是整数")
        if number != 0:
            low = self.minimum if self.minimum is not None else 0
            high = self.maximum if self.maximum is not None else 9999
            if not low <= number <= high:
                raise ValueError(f"{self.label or self.name} 需要在 {low} 到 {high} 之间")
        return number

    def _coerce_text(self, value: Any) -> str:
        if value is None:
            return ""
        text = str(value).strip()
        if self.type == "enum":
            if text and text not in self.values:
                names = "、".join(self.values)
                raise ValueError(f"{self.label or self.name} 只能是 {names}")
            return text
        if self.pattern and text:
            rule = re.compile(self.pattern, re.IGNORECASE)
            if rule.fullmatch(text.upper()):
                return text.upper()
            if rule.fullmatch(text):
                return text
            raise ValueError(f"{self.label or self.name} 格式不对：{text}")
        return text


# ------------------------------------------------------------------ 语料定义


@dataclass(frozen=True)
class ScopeDef:
    name: str
    label: str
    types: dict[str, str]
    fields: dict[str, FieldDef]
    table: str
    collection: str
    bm25: str

    @property
    def doc_types(self) -> tuple[str, ...]:
        return tuple(self.types)

    def field(self, name: str) -> FieldDef | None:
        return self.fields.get(name)

    @property
    def embed_field(self) -> str:
        for name, item in self.fields.items():
            if item.role == "embed":
                return name
        raise SchemaError(f"{self.name} 缺少 role: embed 的字段（正文）")

    @property
    def meta_fields(self) -> tuple[str, ...]:
        return tuple(name for name, item in self.fields.items() if item.role == "meta")

    @property
    def sqlite_fields(self) -> tuple[str, ...]:
        return tuple(self.fields)

    @property
    def extra_fields(self) -> tuple[FieldDef, ...]:
        """命中响应里除了正文之外的业务字段。"""
        return tuple(item for item in self.fields.values() if item.role != "embed")

    @property
    def sqlite_columns(self) -> tuple[str, ...]:
        return ENGINE_COLUMNS + tuple(self.fields)

    @property
    def filter_fields(self) -> tuple[str, ...]:
        """可筛选字段：meta 字段，外加 doc_type（读 sqlite 的列，永远可筛）。"""
        return ("doc_type",) + self.meta_fields

    @property
    def chroma_fields(self) -> tuple[str, ...]:
        """写进 Chroma metadata 的键。doc_type 只在多类型语料里写。"""
        if len(self.types) > 1:
            return ("doc_type",) + self.meta_fields
        return self.meta_fields

    @property
    def index_columns(self) -> tuple[str, ...]:
        return ("source_doc_id", "doc_type") + self.meta_fields

    def ddl(self) -> str:
        lines = [f"    {name} {_ENGINE_DDL[name]}" for name in ENGINE_COLUMNS]
        lines.extend(f"    {item.name} {item.ddl()}" for item in self.fields.values())
        body = ",\n".join(lines)
        return f"CREATE TABLE IF NOT EXISTS {self.table} (\n{body}\n)"

    def add_column_ddl(self, name: str) -> str:
        """ALTER TABLE ADD COLUMN 用的定义：旧行必须有默认值。"""
        defined = self.fields.get(name)
        if defined is not None:
            if defined.type == "int":
                return "INTEGER NOT NULL DEFAULT 0"
            return "TEXT NOT NULL DEFAULT ''"
        base = _ENGINE_DDL.get(name)
        if base is None:
            raise SchemaError(f"未知列: {name}")
        if "NOT NULL" in base and "DEFAULT" not in base:
            base += " DEFAULT ''" if "INT" not in base else " DEFAULT 0"
        return base


@dataclass(frozen=True)
class Schema:
    scopes: dict[str, ScopeDef]
    path: Path

    def scope(self, name: str) -> ScopeDef:
        item = self.scopes.get(name)
        if item is None:
            names = "、".join(self.scopes)
            raise SchemaError(f"scope 只能是 {names}")
        return item

    def scope_for_doc_type(self, doc_type: str) -> str | None:
        for item in self.scopes.values():
            if doc_type in item.types:
                return item.name
        return None

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self.scopes)

    @property
    def doc_type_labels(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for item in self.scopes.values():
            out.update(item.types)
        return out

    @property
    def types_by_scope(self) -> dict[str, frozenset[str]]:
        return {name: frozenset(item.types) for name, item in self.scopes.items()}

    @property
    def all_field_names(self) -> frozenset[str]:
        names: set[str] = set()
        for item in self.scopes.values():
            names.update(item.fields)
        return frozenset(names)

    def field_scope(self, name: str) -> str | None:
        """字段归属哪个语料（同名字段以第一个出现的为准）。"""
        for item in self.scopes.values():
            if name in item.fields:
                return item.name
        return None


# ------------------------------------------------------------------ 加载与校验

_CACHE: Schema | None = None
# 缓存对应文件的 (路径, mtime_ns, 大小)。用户直接编辑 schema.yaml 时，下一次
# 读取就能发现变化，不必重启服务。
_STAMP: tuple[str, int, int] | None = None
_LISTENERS: list[Callable[[Schema], None]] = []
_NOTIFYING = False


def on_reload(callback: Callable[[Schema], None]) -> None:
    """注册「结构重新读盘」后的回调，用来刷新各模块自己缓存的派生常量。"""
    if callback not in _LISTENERS:
        _LISTENERS.append(callback)


def _notify(loaded: Schema) -> None:
    global _NOTIFYING
    if _NOTIFYING:
        return
    _NOTIFYING = True
    try:
        for callback in list(_LISTENERS):
            try:
                callback(loaded)
            except Exception:  # noqa: BLE001 - 派生常量刷新失败不该拖垮读结构
                log.debug("刷新 schema 派生常量失败", exc_info=True)
    finally:
        _NOTIFYING = False


def _file_stamp(target: Path) -> tuple[str, int, int] | None:
    try:
        info = target.stat()
    except OSError:
        return None
    return (str(target), info.st_mtime_ns, info.st_size)


def _resolve_schema_path(path: Path | str | None) -> Path:
    if path is None:
        return ROOT / DEFAULT_SCHEMA_PATH
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate
    return ROOT / candidate


def _parse_field(scope: str, name: str, raw: Any) -> FieldDef:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SchemaError(f"{scope}.{name} 需要是映射，例如 {{label: 股票简称, role: meta}}")
    unknown = sorted(set(raw) - {"label", "role", "type", "values", "pattern", "min", "max"})
    if unknown:
        raise SchemaError(f"{scope}.{name} 有不认识的键：{'、'.join(unknown)}")
    role = str(raw.get("role") or "sqlite").strip()
    if role not in ROLES:
        raise SchemaError(f"{scope}.{name}.role 只能是 {'、'.join(ROLES)}")
    kind = str(raw.get("type") or "text").strip()
    if kind not in FIELD_TYPES:
        raise SchemaError(f"{scope}.{name}.type 只能是 {'、'.join(FIELD_TYPES)}")
    values = raw.get("values") or {}
    if values and not isinstance(values, dict):
        raise SchemaError(f"{scope}.{name}.values 需要是 值: 含义 的映射")
    if kind == "enum" and not values:
        raise SchemaError(f"{scope}.{name} 是 enum，必须写 values")
    if kind != "enum" and values:
        raise SchemaError(f"{scope}.{name} 只有 type: enum 才能写 values")
    if role == "embed" and kind != "text":
        raise SchemaError(f"{scope}.{name} 是正文（role: embed），只能是 text")
    pattern = raw.get("pattern")
    if pattern is not None:
        try:
            re.compile(str(pattern))
        except re.error as exc:
            raise SchemaError(f"{scope}.{name}.pattern 不是合法正则：{exc}") from exc
    if role != "embed" and not raw.get("label"):
        raise SchemaError(f"{scope}.{name} 需要 label（页面和文档里的中文名）")
    return FieldDef(
        name=name,
        label=str(raw.get("label") or name),
        role=role,
        type=kind,
        values={str(key): str(value) for key, value in values.items()},
        pattern=str(pattern) if pattern is not None else None,
        minimum=raw.get("min"),
        maximum=raw.get("max"),
    )


def parse_schema(data: Any, *, path: Path | None = None) -> Schema:
    if not isinstance(data, dict) or not data:
        raise SchemaError("schema.yaml 需要是 语料名: 定义 的映射")
    scopes: dict[str, ScopeDef] = {}
    for name, raw in data.items():
        scope_name = str(name).strip()
        if not scope_name:
            raise SchemaError("语料名不能为空")
        if not isinstance(raw, dict):
            raise SchemaError(f"{scope_name} 需要是映射")
        unknown = sorted(set(raw) - {"label", "types", "fields", "table", "collection"})
        if unknown:
            raise SchemaError(f"{scope_name} 有不认识的键：{'、'.join(unknown)}")
        types = raw.get("types")
        if not isinstance(types, dict) or not types:
            raise SchemaError(f"{scope_name}.types 需要是 doc_type: 中文名 的映射")
        fields = raw.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise SchemaError(f"{scope_name}.fields 不能为空")
        parsed: dict[str, FieldDef] = {}
        for field_name, field_raw in fields.items():
            item = _parse_field(scope_name, str(field_name).strip(), field_raw)
            if item.name in ENGINE_COLUMNS:
                raise SchemaError(f"{scope_name}.{item.name} 是引擎保留列，换一个名字")
            if item.name in parsed:
                raise SchemaError(f"{scope_name}.{item.name} 重复定义")
            parsed[item.name] = item
        embeds = [item.name for item in parsed.values() if item.role == "embed"]
        if len(embeds) != 1:
            raise SchemaError(
                f"{scope_name} 需要且只能有一个 role: embed 的字段（现在是 {len(embeds)} 个）"
            )
        scopes[scope_name] = ScopeDef(
            name=scope_name,
            label=str(raw.get("label") or scope_name),
            types={str(key): str(value) for key, value in types.items()},
            fields=parsed,
            table=str(raw.get("table") or f"{scope_name}_chunks").strip(),
            collection=str(raw.get("collection") or scope_name).strip(),
            bm25=f"data/{scope_name}_bm25.pkl",
        )

    tables = [item.table for item in scopes.values()]
    if len(set(tables)) != len(tables):
        raise SchemaError("多个语料指向同一张表")
    doc_types: list[str] = []
    for item in scopes.values():
        doc_types.extend(item.types)
    if len(set(doc_types)) != len(doc_types):
        raise SchemaError("doc_type 在多个语料里重复定义")
    return Schema(scopes=scopes, path=path or (ROOT / DEFAULT_SCHEMA_PATH))


def _read_schema(target: Path) -> Schema:
    if not target.is_file():
        raise SchemaError(f"找不到结构配置: {target}")
    try:
        loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SchemaError(f"schema.yaml 不是合法 YAML: {exc}") from exc
    return parse_schema(loaded, path=target)


def load_schema(path: Path | str | None = None, *, refresh: bool = False) -> Schema:
    """读取 schema.yaml。

    默认缓存，但每次都会比对文件的 mtime 和大小：手动改完文件，下一次调用
    （页面「重新检查」、schema check / apply、下一次导入）就能拿到新结构，
    不需要重启服务。``refresh=True`` 无条件重读。
    """
    global _CACHE, _STAMP
    if path is not None:
        # 显式指定路径时只读不缓存，避免影响配置文件对应的全局缓存。
        return _read_schema(_resolve_schema_path(path))
    target = _resolve_schema_path(None)
    stamp = _file_stamp(target)
    if _CACHE is not None and not refresh and stamp is not None and stamp == _STAMP:
        return _CACHE
    schema = _read_schema(target)
    _CACHE = schema
    _STAMP = stamp
    _notify(schema)
    return schema


def reload_schema() -> Schema:
    return load_schema(refresh=True)


# ------------------------------------------------------------------ 便捷访问


def scopes() -> tuple[str, ...]:
    return load_schema().names


def scope(name: str) -> ScopeDef:
    return load_schema().scope(name)


def doc_type_labels() -> dict[str, str]:
    return load_schema().doc_type_labels


def types_by_scope() -> dict[str, frozenset[str]]:
    return load_schema().types_by_scope


def scope_for_doc_type(doc_type: str) -> str | None:
    return load_schema().scope_for_doc_type(doc_type)


def sqlite_columns(name: str) -> tuple[str, ...]:
    return scope(name).sqlite_columns


def meta_fields(name: str) -> tuple[str, ...]:
    return scope(name).meta_fields


def filter_fields(name: str) -> tuple[str, ...]:
    return scope(name).filter_fields


def chroma_fields(name: str) -> tuple[str, ...]:
    return scope(name).chroma_fields


def embed_field(name: str) -> str:
    return scope(name).embed_field


def table_name(name: str) -> str:
    return scope(name).table


def collection_for_doc_type(doc_type: str) -> str:
    name = load_schema().scope_for_doc_type(doc_type)
    if name is None:
        raise SchemaError(f"doc_type={doc_type} 还没有对应的语料")
    return scope(name).collection


def bm25_path(cfg: dict, name: str) -> Path:
    """BM25 文件路径。config.yaml 里还写着时就先用它，并提示迁移。"""
    legacy = (cfg.get("paths") or {}).get("bm25_index") or {}
    if name in legacy:
        log.debug("paths.bm25_index 已废弃，由 schema.yaml 推导；本次仍按配置读取")
        return resolve_path(cfg, legacy[name])
    return resolve_path(cfg, scope(name).bm25)


# ------------------------------------------------------------------ DDL 差异


@dataclass
class DdlStep:
    action: str  # ok | create | add | reset
    table: str
    detail: str
    column: str = ""

    @property
    def destructive(self) -> bool:
        return self.action == "reset"


@dataclass
class DdlPlan:
    steps: list[DdlStep]

    @property
    def changes(self) -> list[DdlStep]:
        return [step for step in self.steps if step.action != "ok"]

    @property
    def destructive(self) -> bool:
        return any(step.destructive for step in self.steps)

    def __bool__(self) -> bool:
        return bool(self.changes)

    def describe(self) -> list[str]:
        if not self.changes:
            return ["结构已与 schema.yaml 一致，没有需要执行的变更。"]
        lines: list[str] = []
        for step in self.steps:
            if step.action == "create":
                lines.append(f"[新建表] {step.table}")
            elif step.action == "add":
                lines.append(f"[新增列] {step.table}.{step.column}")
            elif step.action == "reset":
                lines.append(f"[重建整库] {step.detail}")
        return lines


def _table_columns(conn: sqlite3.Connection, table: str) -> dict[str, str] | None:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if row is None:
        return None
    return {item[1]: (item[2] or "").upper() for item in conn.execute(f"PRAGMA table_info({table})")}


def plan_ddl(db_path: Path) -> DdlPlan:
    """对比 schema.yaml 与现有库，给出需要执行的 DDL。"""
    schema = load_schema()
    if not db_path.exists():
        return DdlPlan(
            [DdlStep("create", item.table, f"新建 {item.table}") for item in schema.scopes.values()]
        )
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        legacy = [name for name in LEGACY_TABLES if name in tables]
        if legacy:
            detail = f"旧表 {'、'.join(legacy)} 需要清空重建"
            return DdlPlan([DdlStep("reset", item.table, detail) for item in schema.scopes.values()][:1])
        steps: list[DdlStep] = []
        for item in schema.scopes.values():
            existing = _table_columns(conn, item.table)
            desired = item.sqlite_columns
            if existing is None:
                steps.append(DdlStep("create", item.table, f"新建 {item.table}"))
                continue
            extra = sorted(set(existing) - set(desired))
            if extra:
                steps.append(
                    DdlStep(
                        "reset",
                        item.table,
                        f"{item.table} 多了列 {'、'.join(extra)}（删列需要重建）",
                    )
                )
                continue
            drifting = [
                name
                for name in desired
                if name in existing and existing[name] and existing[name] != _column_type(item, name)
            ]
            if drifting:
                steps.append(
                    DdlStep(
                        "reset",
                        item.table,
                        f"{item.table} 的列类型变了：{'、'.join(drifting)}（改类型需要重建）",
                    )
                )
                continue
            missing = [name for name in desired if name not in existing]
            for name in missing:
                steps.append(DdlStep("add", item.table, f"{item.table} 新增列 {name}", column=name))
            if not missing:
                steps.append(DdlStep("ok", item.table, f"{item.table} 已是最新"))
        return DdlPlan(steps)
    finally:
        conn.close()


def _column_type(item: ScopeDef, name: str) -> str:
    if name == "id":
        return "INTEGER"
    if name == "created_at":
        return "TIMESTAMP"
    if name == "chunk_idx":
        return "INTEGER"
    defined = item.field(name)
    if defined is not None:
        return defined.sqlite_type
    return "TEXT"


def apply_ddl(db_path: Path, *, reset: bool = False) -> bool:
    """执行 DDL。返回是否发生了破坏性重建。"""
    plan = plan_ddl(db_path)
    if not plan:
        return False
    if plan.destructive and not reset:
        lines = plan.describe()
        lines.append("")
        lines.append("以上变更会清空现有 chunk 和向量，确认请执行：python main.py schema apply --reset")
        raise SystemExit("\n".join(lines))

    schema = load_schema()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        if plan.destructive:
            for item in schema.scopes.values():
                conn.execute(f"DROP TABLE IF EXISTS {item.table}")
            for name in LEGACY_TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {name}")
            log.warning("结构不兼容，已清空 chunk 表准备重建：%s", db_path.name)
        for item in schema.scopes.values():
            conn.execute(item.ddl())
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({item.table})")}
            for name in item.sqlite_columns:
                if name in existing:
                    continue
                conn.execute(
                    f"ALTER TABLE {item.table} ADD COLUMN {name} {item.add_column_ddl(name)}"
                )
            for column in item.index_columns:
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{item.table}_{column} ON {item.table}({column})"
                )
        _drop_stale_indexes(conn, schema, plan.destructive)
        conn.commit()
    finally:
        conn.close()
    return plan.destructive


def _drop_stale_indexes(conn: sqlite3.Connection, schema: Schema, reset: bool) -> None:
    """清掉 schema 里已经不存在的列索引。只删索引，不动数据。"""
    wanted: set[str] = set()
    for item in schema.scopes.values():
        for column in item.index_columns:
            wanted.add(f"idx_{item.table}_{column}")
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
    for (name,) in rows:
        if not name or name.startswith("sqlite_"):
            continue
        if name in wanted:
            continue
        if name.startswith("idx_") and any(
            item.table in name for item in schema.scopes.values()
        ):
            conn.execute(f"DROP INDEX IF EXISTS {name}")


def reset_databases(cfg: dict) -> None:
    """破坏性重建：清空 sqlite、BM25 与 Chroma collection。"""
    from lite_rag.store import (
        bm25_paths,
        configured_collection_names,
        open_chroma,
        reset_collections,
    )

    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    if db_path.exists():
        db_path.unlink()
    for path in bm25_paths(cfg).values():
        if path.exists():
            path.unlink()
    try:
        client = open_chroma(cfg)
    except SystemExit:
        return
    reset_collections(client, cfg)
    log.warning("已重置 sqlite、BM25 与 %s 个 collection", len(configured_collection_names(cfg)))


def iter_field_defs() -> Iterable[tuple[str, FieldDef]]:
    for item in load_schema().scopes.values():
        for name, defined in item.fields.items():
            yield name, defined

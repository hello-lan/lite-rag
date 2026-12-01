"""文档元信息与查询筛选，全部由 schema.yaml 推导。

这里只保留两类东西：

1. 由结构推导出来的常量（SCOPES、TYPES_BY_SCOPE、各枚举的中文名）；
2. 少量跨字段的业务规则（entity 只用于报表和附注、figure/occasion 只用于投资理论）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from lite_rag import schema as schema_mod

_SCHEMA = schema_mod.load_schema()

SCOPES: tuple[str, ...] = _SCHEMA.names
DOC_TYPE_LABELS: dict[str, str] = _SCHEMA.doc_type_labels
DOC_TYPES: tuple[str, ...] = tuple(DOC_TYPE_LABELS)
TYPES_BY_SCOPE: dict[str, frozenset[str]] = _SCHEMA.types_by_scope

# 这些名字只是展示用；字段本身由 schema.yaml 定义。缺字段时是空元组。
FRONT_KEYS = frozenset({"scope", "doc_type", "title"}) | _SCHEMA.all_field_names

# 采集脚本当前的默认目录，记成投资者材料下的互动问答 / 投关活动。
_ROOT_ALIASES = {
    "sse": ("investor_materials", "ir_qa"),
    "irm": ("investor_materials", "ir_qa"),
    "ir_activities": ("investor_materials", "ir_activities"),
}

# 只有财务报表和附注会分成合并、母公司两套。
_ENTITY_SECTIONS = frozenset({"financials", "notes"})

# 向量筛选的稳定顺序，保证同样的条件生成同样的 $and 列表。
_CHROMA_ORDER = (
    "doc_type",
    "figure",
    "occasion",
    "stock_name",
    "stock_code",
    "year",
    "period",
    "section",
    "entity",
)

_CODE_NAME = re.compile(r"^(?P<code>\d{6})[_-](?P<stock_name>[^_\-]+)")
_PERIOD_IN_NAME = re.compile(r"(20\d{2})\s*(Q[1-4]|H[12])", re.IGNORECASE)
_YEAR_IN_NAME = re.compile(r"20\d{2}")
_DATE_IN_NAME = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")
_CODE_SUFFIX = (".SZ", ".SH", ".BJ")


def _enum_values(name: str) -> tuple[str, ...]:
    for field_name, defined in schema_mod.iter_field_defs():
        if field_name == name and defined.type == "enum":
            return tuple(defined.values)
    return ()


def _enum_labels(name: str) -> dict[str, str]:
    for field_name, defined in schema_mod.iter_field_defs():
        if field_name == name and defined.type == "enum":
            return dict(defined.values)
    return {}


SECTIONS = _enum_values("section")
SECTION_LABELS = _enum_labels("section")
ENTITIES = _enum_values("entity")
ENTITY_LABELS = _enum_labels("entity")
FIGURES = _enum_values("figure")
FIGURE_LABELS = _enum_labels("figure")
OCCASIONS = _enum_values("occasion")
OCCASION_LABELS = _enum_labels("occasion")


def reload() -> None:
    """schema.yaml 改过之后刷新本模块推导出来的常量。"""
    global _SCHEMA, SCOPES, DOC_TYPE_LABELS, DOC_TYPES, TYPES_BY_SCOPE, FRONT_KEYS
    global SECTIONS, SECTION_LABELS, ENTITIES, ENTITY_LABELS
    global FIGURES, FIGURE_LABELS, OCCASIONS, OCCASION_LABELS
    _SCHEMA = schema_mod.reload_schema()
    SCOPES = _SCHEMA.names
    DOC_TYPE_LABELS = _SCHEMA.doc_type_labels
    DOC_TYPES = tuple(DOC_TYPE_LABELS)
    TYPES_BY_SCOPE = _SCHEMA.types_by_scope
    FRONT_KEYS = frozenset({"scope", "doc_type", "title"}) | _SCHEMA.all_field_names
    SECTIONS = _enum_values("section")
    SECTION_LABELS = _enum_labels("section")
    ENTITIES = _enum_values("entity")
    ENTITY_LABELS = _enum_labels("entity")
    FIGURES = _enum_values("figure")
    FIGURE_LABELS = _enum_labels("figure")
    OCCASIONS = _enum_values("occasion")
    OCCASION_LABELS = _enum_labels("occasion")


def _scope_def(name: str):
    return _SCHEMA.scope(name)


def _default_value(defined) -> Any:
    return defined.default()


# ------------------------------------------------------------------ DocMeta


@dataclass(frozen=True)
class DocMeta:
    """一条 chunk 的元信息：scope / doc_type / title 加上 schema 里的各字段。

    字段值放在 ``values`` 里，仍可以用 ``doc.stock_name`` 这类属性读取。
    """

    scope: str
    doc_type: str
    title: str
    values: Mapping[str, Any] = field(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        values = object.__getattribute__(self, "values")
        if name in values:
            return values[name]
        raise AttributeError(name)

    def same_as(self, row) -> bool:
        """只比对目标行实际有的列，避免分表缺列时误判。"""
        if row["scope"] != self.scope or row["doc_type"] != self.doc_type:
            return False
        if (row["title"] or "") != self.title:
            return False
        keys = set(row.keys())
        scoped = _scope_def(self.scope)
        for name, value in self.values.items():
            if name not in keys:
                continue
            defined = scoped.field(name)
            if defined is None:
                continue
            if _row_value(row, name, defined) != value:
                return False
        return True


def same_doc_rows(rows, doc: DocMeta) -> bool:
    return bool(rows) and all(doc.same_as(row) for row in rows)


def _row_value(row, name: str, defined) -> Any:
    if name not in row.keys():
        return defined.default()
    raw = row[name]
    if defined.type == "int":
        return int(raw or 0)
    return raw or ""


def doc_from_row(row) -> DocMeta:
    scope_name = row["scope"]
    scoped = _scope_def(scope_name)
    values: dict[str, Any] = {}
    for name, defined in scoped.fields.items():
        values[name] = _row_value(row, name, defined)
    if "year" not in scoped.fields:
        period = values.get("period") or ""
        values["year"] = int(period[:4]) if period else 0
    return DocMeta(
        scope=scope_name,
        doc_type=row["doc_type"] or "",
        title=row["title"] or "",
        values=values,
    )


def public_meta(row) -> dict:
    """命中响应里的业务字段（不含正文）。"""
    scope_name = row["scope"]
    scoped = _scope_def(scope_name)
    return {
        name: _row_value(row, name, defined)
        for name, defined in scoped.fields.items()
        if defined.role != "embed"
    }


# ------------------------------------------------------------------ 构造元信息


def _as_year(value: Any) -> int:
    if value in (None, ""):
        return 0
    if isinstance(value, bool):
        raise ValueError("year 需要是年份整数")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ValueError("year 需要是年份整数")
    if number != 0 and not 1900 <= number <= 2100:
        raise ValueError("year 需要在 1900 到 2100 之间")
    return number


def _resolve_scope_type(fields: Mapping[str, Any], base: DocMeta | None) -> tuple[str, str]:
    scope_text = str(fields.get("scope") or (base.scope if base else "") or "").strip()
    type_text = str(
        fields.get("doc_type") or (base.doc_type if base else "") or ""
    ).strip()
    if scope_text and scope_text not in SCOPES:
        names = "、".join(SCOPES)
        raise ValueError(f"scope 只能是 {names}")
    if type_text and type_text not in DOC_TYPE_LABELS:
        names = "、".join(DOC_TYPES)
        raise ValueError(f"doc_type 只能是 {names}")
    if type_text and not scope_text:
        scope_text = _SCHEMA.scope_for_doc_type(type_text) or ""
    if scope_text and type_text and type_text not in TYPES_BY_SCOPE[scope_text]:
        raise ValueError(f"{scope_text} 不能使用 doc_type={type_text}")
    if not scope_text or not type_text:
        raise ValueError("需要 scope 和 doc_type")
    return scope_text, type_text


def doc_meta_from_fields(
    fields: dict,
    *,
    base: DocMeta | None = None,
    title_default: str = "",
) -> DocMeta:
    """用和文首相同的字段生成元信息。fields 覆盖 base 里已有的值。"""
    if not isinstance(fields, dict):
        raise ValueError("元信息必须是映射")
    if base is None and not fields.get("doc_type"):
        raise ValueError("需要 scope 和 doc_type")
    unknown = sorted(set(fields) - FRONT_KEYS)
    if unknown:
        raise ValueError("不认识的文首字段: " + "、".join(unknown))

    scope_text, type_text = _resolve_scope_type(fields, base)
    scoped = _scope_def(scope_text)

    values: dict[str, Any] = {}
    for name, defined in scoped.fields.items():
        if name in fields:
            raw: Any = fields[name]
        elif base is not None:
            raw = base.values.get(name, _default_value(defined))
        else:
            raw = _default_value(defined)
        try:
            values[name] = defined.coerce(raw)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from exc

    if "year" not in scoped.fields:
        raw_year = fields.get("year", base.values.get("year") if base is not None else 0)
        year = _as_year(raw_year)
        period = values.get("period") or ""
        if period:
            period_year = int(period[:4])
            if year and year != period_year:
                raise ValueError(f"year={year} 与 period={period} 不是同一年")
            year = year or period_year
        values["year"] = year

    title = str(fields.get("title") if "title" in fields else (base.title if base else "")).strip()
    if not title:
        title = title_default or ""

    doc = DocMeta(scope=scope_text, doc_type=type_text, title=title, values=values)
    _check_cross_field_rules(doc)
    return doc


def _check_cross_field_rules(doc: DocMeta) -> None:
    """schema 表达不了的跨字段约束。字段不存在时自动跳过。"""
    values = doc.values
    if "entity" in values and "section" in values:
        if values.get("entity") and values.get("section") not in _ENTITY_SECTIONS:
            raise ValueError("entity 只用于 section 为 financials 或 notes")
    if "figure" not in values and "occasion" not in values:
        return
    theory = doc.scope == "knowledge" and doc.doc_type == "investment_theory"
    if (values.get("figure") or values.get("occasion")) and not theory:
        raise ValueError("figure 和 occasion 只用于 investment_theory")
    if theory:
        if "figure" in values and not values.get("figure"):
            raise ValueError("investment_theory 需要 figure")
        if "occasion" in values and not values.get("occasion"):
            raise ValueError("investment_theory 需要 occasion")


# ------------------------------------------------------------------ 目录与文件名


def _classify_folder(relative: str) -> tuple[str, str, bool]:
    parts = PurePosixPath(relative).parts
    if not parts:
        raise ValueError("空路径")
    if parts[0] in _ROOT_ALIASES:
        scope, doc_type = _ROOT_ALIASES[parts[0]]
        return scope, doc_type, True
    if parts[0] not in SCOPES:
        first = SCOPES[0]
        return first, next(iter(TYPES_BY_SCOPE[first])), False
    if len(parts) < 3:
        examples = "、".join(f"{name}/{next(iter(kinds))}/" for name, kinds in TYPES_BY_SCOPE.items())
        raise ValueError(f"{relative} 需要放在类型子目录下，例如 {examples}")
    kind = parts[1]
    allowed = TYPES_BY_SCOPE[parts[0]]
    if kind not in allowed:
        names = "、".join(sorted(allowed))
        raise ValueError(f"不认识的目录 {parts[0]}/{kind}。这里可用的类型是 {names}")
    return parts[0], kind, True


def _from_filename(stem: str, scope: str) -> dict:
    found: dict = {}
    if scope in ("financial_report", "investor_materials"):
        matched = _CODE_NAME.match(stem)
        if matched:
            found["stock_code"] = matched.group("code")
            stock_name = re.sub(r"(20\d{2}).*$", "", matched.group("stock_name")).strip(" _-")
            if stock_name:
                found["stock_name"] = stock_name
    period_match = _PERIOD_IN_NAME.search(stem)
    if period_match:
        found["year"] = int(period_match.group(1))
        found["period"] = f"{period_match.group(1)}{period_match.group(2).upper()}"
    else:
        years = _YEAR_IN_NAME.findall(stem)
        if years:
            found["year"] = int(years[-1])
        year = found.get("year")
        if year and ("半年" in stem or "中报" in stem):
            found["period"] = f"{year}H1"
        elif year and "一季" in stem:
            found["period"] = f"{year}Q1"
        elif year and "三季" in stem:
            found["period"] = f"{year}Q3"
        elif year and ("年报" in stem or "年度报告" in stem):
            found["period"] = str(year)
    date_match = _DATE_IN_NAME.search(stem)
    if date_match:
        published = "-".join(date_match.groups())
        try:
            datetime.strptime(published, "%Y-%m-%d")
        except ValueError:
            published = ""
        if published:
            found["published_on"] = published
            found.setdefault("year", int(date_match.group(1)))
    return found


def build_doc_meta(relative: str, stem: str, front: dict | None = None) -> tuple[DocMeta, str | None]:
    """由相对路径、文件名和可选文首生成元信息。返回值和目录不一致时带上警告。"""
    scope_name, doc_type, explicit = _classify_folder(relative)
    parsed = _from_filename(stem, scope_name)
    values: dict[str, Any] = {
        "scope": scope_name,
        "doc_type": doc_type,
        "title": stem,
    }
    values.update(parsed)
    provided = set(front or {})
    if front:
        values.update(front)
    scoped = _scope_def(values["scope"])
    if scoped.name == "knowledge":
        if "stock_name" in scoped.fields and "stock_name" not in provided:
            values["stock_name"] = ""
        if "stock_code" in scoped.fields and "stock_code" not in provided:
            values["stock_code"] = ""
    doc = doc_meta_from_fields(values, title_default=stem)
    warning = None
    if explicit and (doc.scope != scope_name or doc.doc_type != doc_type):
        warning = (
            f"{relative} 的文首声明为 {doc.scope}/{doc.doc_type}，"
            f"与目录 {scope_name}/{doc_type} 不一致，已采用文首"
        )
    return doc, warning


# ------------------------------------------------------------------ 展示


def source_label(hit: dict) -> str:
    kind = DOC_TYPE_LABELS.get(hit.get("doc_type") or "", "")
    stock_name = (hit.get("stock_name") or "").strip()
    code = (hit.get("stock_code") or "").strip()
    period = (hit.get("period") or "").strip()
    if not period and int(hit.get("year") or 0):
        period = str(int(hit["year"]))
    published = (hit.get("published_on") or "").strip()
    figure = FIGURE_LABELS.get((hit.get("figure") or "").strip(), "")
    occasion = OCCASION_LABELS.get((hit.get("occasion") or "").strip(), "")
    section = SECTION_LABELS.get((hit.get("section") or "").strip(), "")
    title = (hit.get("title") or hit.get("source_name") or "").strip()
    if stock_name and code:
        who = f"{stock_name}（{code}）"
    else:
        who = stock_name or code
    bits = [bit for bit in (who, kind, period or published, section, figure, occasion, title) if bit]
    return " · ".join(bits)


# ------------------------------------------------------------------ 查询筛选


@dataclass(frozen=True)
class SearchFilter:
    scope: str = ""
    doc_type: str = ""
    criteria: Mapping[str, Any] = field(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        criteria = object.__getattribute__(self, "criteria")
        if name in criteria:
            return criteria[name]
        raise AttributeError(name)

    def active(self) -> bool:
        """是否有表内筛选。scope 只用来选表，不算。"""
        return bool(self.doc_type or any(self.criteria.values()))

    def describe(self) -> str:
        kind = DOC_TYPE_LABELS.get(self.doc_type, self.doc_type)
        parts = [self.scope, kind]
        for name, value in self.criteria.items():
            if not value:
                continue
            scoped = _scope_def(self.scope) if self.scope in SCOPES else None
            defined = scoped.field(name) if scoped is not None else None
            if defined is not None and defined.type == "enum":
                parts.append(defined.values.get(str(value), str(value)))
            else:
                parts.append(str(value))
        return " ".join(part for part in parts if part)

    def sql(self, scope: str | None = None) -> tuple[str, list]:
        """按目标表拼 WHERE。只写该表实际有的列。"""
        columns: set[str] | None = None
        if scope:
            columns = set(_scope_def(scope).sqlite_columns)

        clauses: list[str] = []
        params: list = []
        if self.doc_type and (columns is None or "doc_type" in columns):
            clauses.append("doc_type = ?")
            params.append(self.doc_type)
        for name in _CHROMA_ORDER[1:]:
            value = self.criteria.get(name)
            if not value:
                continue
            if columns is not None and name not in columns:
                continue
            clauses.append(f"{name} = ?")
            params.append(value)
        return " AND ".join(clauses), params

    def chroma_where(self, scope: str | None = None) -> dict | None:
        """只包含向量 metadata 上的筛选。"""
        target = scope or self.scope
        if not target and self.doc_type:
            target = _SCHEMA.scope_for_doc_type(self.doc_type) or ""
        if not target or target not in SCOPES:
            return None
        allowed = set(_scope_def(target).chroma_fields)
        parts = []
        for name in _CHROMA_ORDER:
            if name == "doc_type":
                if self.doc_type and "doc_type" in allowed:
                    parts.append({"doc_type": self.doc_type})
                continue
            value = self.criteria.get(name)
            if value and name in allowed:
                parts.append({name: value})
        if not parts:
            return None
        if len(parts) == 1:
            return parts[0]
        return {"$and": parts}

    @classmethod
    def parse(cls, *, scope: str | None = None, doc_type: str | None = None, **raw: Any) -> "SearchFilter":
        scope_text = (scope or "").strip()
        type_text = (doc_type or "").strip()
        if scope_text and scope_text not in SCOPES:
            names = "、".join(SCOPES)
            raise SystemExit(f"scope 只能是 {names}")
        if type_text and type_text not in DOC_TYPE_LABELS:
            names = "、".join(DOC_TYPES)
            raise SystemExit(f"doc_type 只能是 {names}")
        if scope_text and type_text and type_text not in TYPES_BY_SCOPE[scope_text]:
            raise SystemExit(f"{scope_text} 下面没有 doc_type={type_text}")

        target = scope_text or (_SCHEMA.scope_for_doc_type(type_text) or "")
        columns = set(_scope_def(target).sqlite_columns) if target else set()

        criteria: dict[str, Any] = {}
        for name in _CHROMA_ORDER[1:]:
            value = raw.get(name)
            if value in (None, ""):
                continue
            if name not in FRONT_KEYS:
                raise SystemExit(f"不认识的筛选字段: {name}")
            if name == "year" and target and "year" not in columns:
                raise SystemExit("查财报请用 period，不要用 year")
            if target:
                if name in ("period", "section", "entity"):
                    blocked = [key for key in ("period", "section", "entity") if key not in columns]
                    if name in blocked:
                        raise SystemExit(f"{target} 不支持 {'、'.join(blocked)}")
                elif name not in columns:
                    raise SystemExit(f"{target} 不支持 {name}")
                defined = _scope_def(target).field(name)
                assert defined is not None
                try:
                    criteria[name] = defined.coerce(value)
                except ValueError as exc:
                    raise SystemExit(str(exc)) from exc
            else:
                criteria[name] = value

        year = criteria.get("year")
        if year:
            if target:
                allowed = "year" in columns
            else:
                allowed = False
            if not allowed:
                raise SystemExit("查财报请用 period，不要用 year")

        for name in ("figure", "occasion"):
            value = criteria.get(name)
            if not value:
                continue
            in_theory = type_text == "investment_theory" or (
                scope_text == "knowledge" and type_text in ("", "investment_theory")
            )
            if not in_theory:
                raise SystemExit("figure 和 occasion 只用于 investment_theory")

        return cls(scope=scope_text, doc_type=type_text, criteria=criteria)

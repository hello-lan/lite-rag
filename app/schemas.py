"""查询接口的请求 / 响应模型：字段由 schema.yaml 生成。

路径决定语料范围（/knowledge、/financial_report、/investor_materials），
每个路径的筛选字段就是该语料 ``role: meta`` 的字段；加一个字段只需要改 schema.yaml。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    create_model,
    field_validator,
    model_serializer,
)

from lite_rag import schema as schema_mod
from lite_rag.meta import (
    ENTITY_LABELS,
    FIGURE_LABELS,
    OCCASION_LABELS,
    SECTION_LABELS,
)

_SCHEMA = schema_mod.load_schema()

Mode = Literal["hybrid", "bm25", "vector"]
Output = Literal["hits", "answer", "both"]


def models_stale() -> bool:
    """启动后 schema.yaml 是否又改过。

    请求 / 响应模型是 import 时按 schema.yaml 生成的，改了字段或加语料以后，
    ``/docs`` 和 422 校验仍是旧结构，需要重启服务。返回 True 表示页面该提示。
    """
    try:
        current = schema_mod.load_schema()
    except schema_mod.SchemaError:
        return False
    # 只比结构本身：路径不同不算变更（测试、临时文件都会换路径）。
    return current.scopes != _SCHEMA.scopes

MODE_LABELS = {
    "hybrid": "混合检索（BM25 + 向量）",
    "bm25": "BM25 关键词检索",
    "vector": "向量语义检索",
}
OUTPUT_LABELS = {
    "hits": "只返回命中片段",
    "answer": "只返回大模型回答",
    "both": "同时返回命中和大模型回答",
}
COLLECTION_LABELS = {name: item.label for name, item in _SCHEMA.scopes.items()}

# 每个语料导出的类名前缀，保持三条固定路径的类名不变。
_PREFIXES = {
    "financial_report": "Filing",
    "investor_materials": "InvestorMaterials",
    "knowledge": "Knowledge",
}


def _prefix(scope: str) -> str:
    if scope in _PREFIXES:
        return _PREFIXES[scope]
    return "".join(part.capitalize() for part in scope.split("_"))


def _enum_choices(labels: Mapping[str, str]) -> str:
    return "；".join(f"{value}={meaning}" for value, meaning in labels.items())


def _enum_field(description: str, labels: Mapping[str, str], **kwargs: Any):
    text = f"{description}。取值：{_enum_choices(labels)}" if description else f"取值：{_enum_choices(labels)}"
    extra = dict(kwargs.pop("json_schema_extra", None) or {})
    extra["x-enum-meanings"] = dict(labels)
    return Field(description=text, json_schema_extra=extra, **kwargs)


def _label_with_choices(defined) -> str:
    if defined.type == "enum":
        return f"{defined.label}。取值：{_enum_choices(defined.values)}"
    return defined.label


def _filter_spec(defined):
    """请求里的筛选字段：可选，带 enum / pattern / 范围校验。"""
    if defined.type == "enum":
        labels = dict(defined.values)
        annotation = Literal[*tuple(labels)] | None
        return annotation, Field(
            default=None,
            description=_label_with_choices(defined),
            json_schema_extra={"x-enum-meanings": labels},
        )
    if defined.type == "int":
        limits: dict[str, Any] = {}
        if defined.minimum is not None:
            limits["ge"] = int(defined.minimum)
        if defined.maximum is not None:
            limits["le"] = int(defined.maximum)
        return StrictInt | None, Field(default=None, description=defined.label, **limits)
    constraints: dict[str, Any] = {}
    if defined.pattern:
        constraints["pattern"] = defined.pattern
    return str | None, Field(default=None, description=defined.label, **constraints)


def _hit_spec(defined):
    """命中里的字段：值总是由入库数据提供，因此给默认值防止旧数据缺列。"""
    if defined.type == "enum":
        return Literal[*tuple(defined.values)], defined.default()
    if defined.type == "int":
        return int, defined.default()
    return str, defined.default()


def normalize_hit_fields(value: list[str] | None, allowed: frozenset[str]) -> list[str] | None:
    if value is None:
        return None
    if not value:
        raise ValueError("至少指定一个字段")
    unknown = sorted({name for name in value if name not in allowed})
    if unknown:
        raise ValueError("不支持的字段: " + "、".join(unknown))
    ordered: list[str] = []
    seen: set[str] = set()
    for name in value:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def hit_keys(requested: list[str] | None, all_keys: Sequence[str]) -> Sequence[str]:
    return requested if requested is not None else all_keys


class _HitBase(BaseModel):
    rank: int
    id: int
    source_name: str
    source_path: str
    chunk_idx: int
    chunk_text: str
    score: float | None
    score_name: str
    scope: str
    doc_type: str
    title: str


class _RequestBase(BaseModel):
    """检索请求的公共字段。未传的可选项继续使用 config.yaml。"""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(description="要查询的问题")
    mode: Mode | None = _enum_field("检索模式。不传则使用 retrieval.mode", MODE_LABELS, default=None)
    top_k: StrictInt | None = Field(
        default=None, ge=1, description="返回的 chunk 数。不传则使用 retrieval.top_k"
    )

    @field_validator("question")
    @classmethod
    def question_not_blank(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("不能为空")
        return text


class _QueryResponseBase(BaseModel):
    answer: str | None = None

    @model_serializer(mode="wrap")
    def _omit_unused(self, handler):
        data = handler(self)
        if data.get("hits") is None:
            data.pop("hits", None)
        if self.answer is None:
            data.pop("answer", None)
        return data


def _strip_text(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _build_scope(scope: str) -> dict[str, Any]:
    item = _SCHEMA.scope(scope)
    prefix = _prefix(scope)

    hit_fields = {field.name: _hit_spec(field) for field in item.extra_fields}
    hit_model = create_model(f"{prefix}Hit", __base__=_HitBase, **hit_fields)
    hit_names = tuple(hit_model.model_fields)
    hit_set = frozenset(hit_names)
    hit_field_type = Literal[*hit_names]

    filter_fields: dict[str, Any] = {}
    for name in item.filter_fields:
        if name == "doc_type":
            labels = dict(item.types)
            filter_fields[name] = (
                Literal[*tuple(labels)] | None,
                Field(
                    default=None,
                    description=f"大类。取值：{_enum_choices(labels)}",
                    json_schema_extra={"x-enum-meanings": labels},
                ),
            )
        else:
            filter_fields[name] = _filter_spec(item.field(name))
    text_names = tuple(
        name
        for name in item.filter_fields
        if name != "doc_type" and item.field(name).type != "int"
    )

    def _validate_hit_fields(value: list[str] | None) -> list[str] | None:
        return normalize_hit_fields(value, hit_set)

    validators: dict[str, Any] = {
        "_hit_fields": field_validator("hit_fields")(_validate_hit_fields),
    }
    if text_names:
        validators["_strip_filter_text"] = field_validator(*text_names, mode="before")(_strip_text)

    retrieve_request = create_model(
        f"{prefix}RetrieveRequest",
        __base__=_RequestBase,
        __doc__=f"POST /{scope}/retrieve。只查{item.label}。",
        hit_fields=(
            list[hit_field_type] | None,
            Field(
                default=None,
                description="要返回的 hit 字段。不传则返回全部；传入则每条 hit 只保留名单中的键",
                min_length=1,
            ),
        ),
        __validators__=validators,
        **filter_fields,
    )
    query_request = create_model(
        f"{prefix}QueryRequest",
        __base__=retrieve_request,
        __doc__=f"POST /{scope}/query。",
        output=(
            Output | None,
            _enum_field(
                "返回内容。不传则看 llm.enabled：true 相当于 both，false 相当于 hits",
                OUTPUT_LABELS,
                default=None,
            ),
        ),
    )
    retrieve_response = create_model(
        f"{prefix}RetrieveResponse",
        question=(str, Field(description="查询问题")),
        collection=(
            Literal[scope],
            _enum_field("由请求路径决定的语料范围", {scope: COLLECTION_LABELS.get(scope, scope)}),
        ),
        mode=(Mode, _enum_field("实际使用的检索模式", MODE_LABELS)),
        hits=(
            list[hit_model],
            Field(description="命中列表。请求传了 hit_fields 时每条只含名单中的键"),
        ),
    )
    query_response = create_model(
        f"{prefix}QueryResponse",
        __base__=_QueryResponseBase,
        question=(str, Field(description="查询问题")),
        collection=(
            Literal[scope],
            _enum_field("由请求路径决定的语料范围", {scope: COLLECTION_LABELS.get(scope, scope)}),
        ),
        mode=(Mode, _enum_field("实际使用的检索模式", MODE_LABELS)),
        output=(Output, _enum_field("实际采用的返回内容", OUTPUT_LABELS)),
        hits=(
            list[hit_model] | None,
            Field(default=None, description="命中列表。请求传了 hit_fields 时每条只含名单中的键"),
        ),
    )

    return {
        "scope": scope,
        "prefix": prefix,
        "label": item.label,
        "hit": hit_model,
        "hit_keys": hit_names,
        "hit_key_set": hit_set,
        "hit_field_type": hit_field_type,
        "retrieve_request": retrieve_request,
        "query_request": query_request,
        "retrieve_response": retrieve_response,
        "query_response": query_response,
    }


SCOPE_MODELS: dict[str, dict[str, Any]] = {scope: _build_scope(scope) for scope in _SCHEMA.names}

# 三条固定路径的类名保持可导入，其它语料也能通过 SCOPE_MODELS 取到。
_HIT_KEYS_ALIAS = {
    "Filing": "FILING_HIT_KEYS",
    "InvestorMaterials": "INVESTOR_HIT_KEYS",
    "Knowledge": "KNOWLEDGE_HIT_KEYS",
}
_globals: dict[str, Any] = {}
for _scope, _models in SCOPE_MODELS.items():
    _prefix_name = _models["prefix"]
    _globals[f"{_prefix_name}Hit"] = _models["hit"]
    _globals[f"{_prefix_name}HitField"] = _models["hit_field_type"]
    _globals[f"{_prefix_name}RetrieveRequest"] = _models["retrieve_request"]
    _globals[f"{_prefix_name}QueryRequest"] = _models["query_request"]
    _globals[f"{_prefix_name}RetrieveResponse"] = _models["retrieve_response"]
    _globals[f"{_prefix_name}QueryResponse"] = _models["query_response"]
    if _prefix_name in _HIT_KEYS_ALIAS:
        _globals[_HIT_KEYS_ALIAS[_prefix_name]] = _models["hit_keys"]
globals().update(_globals)

_retrieve_models = tuple(item["retrieve_request"] for item in SCOPE_MODELS.values())
_query_models = tuple(item["query_request"] for item in SCOPE_MODELS.values())
RetrieveBody = _retrieve_models[0] if len(_retrieve_models) == 1 else Union[_retrieve_models]
QueryBody = _query_models[0] if len(_query_models) == 1 else Union[_query_models]

KNOWLEDGE_HIT_KEYS = SCOPE_MODELS.get("knowledge", {}).get("hit_keys", ())
FILING_HIT_KEYS = SCOPE_MODELS.get("financial_report", {}).get("hit_keys", ())
INVESTOR_HIT_KEYS = SCOPE_MODELS.get("investor_materials", {}).get("hit_keys", ())

THEORY_TYPE_LABELS = {
    name: value
    for name, value in _SCHEMA.doc_type_labels.items()
    if name == "investment_theory"
}
INVESTOR_TYPE_LABELS = {
    name: value
    for name, value in _SCHEMA.doc_type_labels.items()
    if name in ("ir_qa", "ir_activities", "research", "news")
}

from lite_rag.meta import (  # noqa: F401  (重新导出，供模板与文档使用)
    ENTITY_LABELS,
    FIGURE_LABELS,
    OCCASION_LABELS,
    SECTION_LABELS,
)

__all__ = [
    "Mode",
    "Output",
    "MODE_LABELS",
    "OUTPUT_LABELS",
    "COLLECTION_LABELS",
    "THEORY_TYPE_LABELS",
    "INVESTOR_TYPE_LABELS",
    "SECTION_LABELS",
    "ENTITY_LABELS",
    "FIGURE_LABELS",
    "OCCASION_LABELS",
    "KNOWLEDGE_HIT_KEYS",
    "FILING_HIT_KEYS",
    "INVESTOR_HIT_KEYS",
    "SCOPE_MODELS",
    "models_stale",
    "RetrieveBody",
    "QueryBody",
    "normalize_hit_fields",
    "hit_keys",
    *_globals.keys(),
]

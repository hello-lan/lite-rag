"""管理页面：概览、知识库定义、语料准备、向量化入库、库内检视、RAG 问答。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable, Literal, get_args, get_origin

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.deps import AppState
from app.schemas import MODE_LABELS, OUTPUT_LABELS, SCOPE_MODELS, models_stale
from lite_rag import schema as schema_mod

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def asset_url(path: str) -> str:
    """给 /static 资源拼上修改时间，改完文件刷新即生效，避免浏览器用旧缓存。

    CSS/JS 没有内容哈希时，浏览器可能按启发式缓存复用旧文件；这类"页面是新的、
    脚本是旧的"组合最容易表现为按钮点了没反应。
    """
    prefix = "/static/"
    if not path.startswith(prefix):
        return path
    target = STATIC_DIR / path[len(prefix) :]
    try:
        digest = hashlib.sha256(target.read_bytes()).hexdigest()[:16]
    except OSError:
        return path
    return f"{path}?v={digest}"


templates.env.globals["asset"] = asset_url

# 一个页面一条记录：key 就是 templates 下的文件名（去掉 .html），路由路径、导航文案和
# 模板名都从这里取。概览占根路径，其余页面的路径与模板同名。
PAGES = {
    "overview": {"path": "/", "label": "概览", "template": "overview.html"},
    "knowledge-base": {
        "path": "/knowledge-base",
        "label": "知识库定义",
        "template": "knowledge-base.html",
    },
    "corpus-prepare": {
        "path": "/corpus-prepare",
        "label": "语料准备",
        "template": "corpus-prepare.html",
    },
    "index-build": {
        "path": "/index-build",
        "label": "向量化入库",
        "template": "index-build.html",
    },
    "store-inspect": {
        "path": "/store-inspect",
        "label": "库内检视",
        "template": "store-inspect.html",
    },
    "rag-qa": {"path": "/rag-qa", "label": "RAG 问答", "template": "rag-qa.html"},
    "query-api": {
        "path": "/query-api",
        "label": "查询接口",
        "template": "query-api.html",
    },
}

_HIT_FIELD_LABELS = {
    "rank": "排名",
    "id": "chunk ID",
    "source_name": "源文件名",
    "source_path": "源文件路径",
    "chunk_idx": "chunk 序号",
    "chunk_text": "正文片段",
    "score": "检索分数",
    "score_name": "分数类型",
    "scope": "语料范围",
    "doc_type": "材料类型",
    "title": "标题",
}
_FILTER_LABELS = {"doc_type": "材料类型"}
_TYPE_LABELS = {"text": "文本", "int": "整数", "enum": "枚举"}


def scopes_info() -> list[dict]:
    """模板用的知识库清单；字段名与 /api/schema 返回的保持一致。"""
    return [
        {
            "name": name,
            "label": item.label,
            "table": item.table,
            "collection": item.collection,
            "types": [{"value": key, "label": value} for key, value in item.types.items()],
            "fields": [
                {
                    "name": defined.name,
                    "label": defined.label,
                    "role": defined.role,
                    "type": defined.type,
                    "values": dict(defined.values),
                }
                for defined in item.fields.values()
            ],
        }
        for name, item in schema_mod.load_schema().scopes.items()
    ]


def _active_constraints(model, name: str) -> tuple[list[str], dict]:
    field = model.model_fields.get(name)
    if field is None:
        return [], {}
    values: list[str] = []

    def collect(annotation) -> None:
        if get_origin(annotation) is Literal:
            values.extend(str(item) for item in get_args(annotation))
            return
        for arg in get_args(annotation):
            collect(arg)

    collect(field.annotation)
    constraints = {}
    for metadata in field.metadata:
        for key in ("pattern", "ge", "le"):
            value = getattr(metadata, key, None)
            if value is not None:
                constraints[key] = value
    return values, constraints


def _filter_payload(name: str, item, request_model, field=None) -> dict:
    active_values, constraints = _active_constraints(request_model, name)
    if name == "doc_type":
        defined_type = "enum"
        label = _FILTER_LABELS[name]
        current = dict(item.types)
        choices = {
            value: current.get(value, value)
            for value in (active_values or list(current))
        }
        pattern = constraints.get("pattern")
        minimum = constraints.get("ge")
        maximum = constraints.get("le")
        description = "按材料大类筛选"
    else:
        defined_type = field.type
        label = field.label
        current = dict(field.values) if field.type == "enum" else {}
        choices = (
            {value: current.get(value, value) for value in (active_values or list(current))}
            if field.type == "enum"
            else {}
        )
        pattern = constraints.get("pattern", field.pattern)
        minimum = constraints.get("ge", field.minimum)
        maximum = constraints.get("le", field.maximum)
        description = field.label
    return {
        "name": name,
        "label": label,
        "type": defined_type,
        "type_label": _TYPE_LABELS.get(defined_type, defined_type),
        "description": description,
        "choices": [{"value": value, "label": text} for value, text in choices.items()],
        "pattern": pattern,
        "min": minimum,
        "max": maximum,
    }


def query_api_context(state: AppState) -> dict:
    """对外查询页只展示启动时请求模型真实接受的字段。"""
    loaded = schema_mod.load_schema()
    scopes = []
    for name, item in loaded.scopes.items():
        models = SCOPE_MODELS.get(name)
        if models is None:
            continue
        active = set(models["query_request"].model_fields)
        filters = []
        for field_name in item.filter_fields:
            if field_name not in active:
                continue
            if field_name == "doc_type":
                filters.append(_filter_payload(field_name, item, models["query_request"]))
                continue
            field = item.field(field_name)
            if field is not None:
                filters.append(
                    _filter_payload(field_name, item, models["query_request"], field)
                )
        hit_fields = [
            {
                "name": field_name,
                "label": (
                    item.field(field_name).label
                    if item.field(field_name) is not None
                    else _HIT_FIELD_LABELS.get(field_name, field_name)
                ),
            }
            for field_name in models["hit_keys"]
        ]
        scopes.append(
            {
                "name": name,
                "label": item.label,
                "retrieve_path": f"/{name}/retrieve",
                "query_path": f"/{name}/query",
                "filters": filters,
                "hit_fields": hit_fields,
            }
        )
    return {
        "scopes": scopes,
        "common_fields": [
            {
                "name": "question",
                "label": "问题",
                "type": "文本",
                "required": True,
                "description": "必填，不能为空白。",
            },
            {
                "name": "mode",
                "label": "检索模式",
                "type": "枚举",
                "required": False,
                "description": "不传时使用 config.yaml 的 retrieval.mode。",
            },
            {
                "name": "top_k",
                "label": "返回条数",
                "type": "整数",
                "required": False,
                "description": "必须大于 0；不传时使用 retrieval.top_k。",
            },
            {
                "name": "hit_fields",
                "label": "命中字段",
                "type": "字符串数组",
                "required": False,
                "description": "不传返回全部；传入非空数组时只返回名单中的键。",
            },
        ],
        "modes": [{"value": value, "label": label} for value, label in MODE_LABELS.items()],
        "outputs": [{"value": value, "label": label} for value, label in OUTPUT_LABELS.items()],
        "llm_enabled": bool(state.cfg.get("llm", {}).get("enabled")),
        "models_stale": models_stale(),
    }


def build_pages_router(state: AppState) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    # scopes_info 每次请求都重新读 schema.yaml，改完文件刷新页面就能看到。
    def _render(request: Request, key: str) -> HTMLResponse:
        page = PAGES[key]
        nav_items = [
            {
                "key": name,
                "path": item["path"],
                "label": item["label"],
                "active": name == key,
            }
            for name, item in PAGES.items()
        ]
        context = {
            "nav_items": nav_items,
            "active": key,
            "scopes_info": scopes_info(),
        }
        if key == "query-api":
            context["query_api"] = query_api_context(state)
        response = templates.TemplateResponse(
            request,
            page["template"],
            context,
        )
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    def _page_view(key: str) -> Callable[[Request], HTMLResponse]:
        def view(request: Request) -> HTMLResponse:
            return _render(request, key)

        view.__name__ = key.replace("-", "_")
        return view

    for key, page in PAGES.items():
        router.add_api_route(
            page["path"],
            _page_view(key),
            methods=["GET"],
            response_class=HTMLResponse,
            name=f"page_{key.replace('-', '_')}",
        )

    return router

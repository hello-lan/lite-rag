"""管理页面：概览、知识库定义、语料准备、向量化入库、库内检视、检索验证。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.deps import AppState
from lite_rag import schema as schema_mod

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# 侧边栏只有一层：每一项就是一个页面，不再分「父标题 + 子标题」。
# label 是给人看的业务说法，和流程条里的阶段名尽量对齐。
NAV_ITEMS = [
    {"key": "index", "path": "/", "label": "概览"},
    {"key": "schema", "path": "/fields", "label": "知识库定义"},
    {"key": "prepare", "path": "/prepare", "label": "语料准备"},
    {"key": "build", "path": "/build", "label": "向量化入库"},
    {"key": "data", "path": "/data", "label": "库内检视"},
    {"key": "query", "path": "/query", "label": "RAG 问答"},
]

FLOW_STEPS = [
    {"key": "schema", "label": "知识库定义", "path": "/fields"},
    {"key": "prepare", "label": "语料准备", "path": "/prepare"},
    {"key": "index", "label": "向量化入库", "path": "/build"},
    {"key": "verify", "label": "检索验证", "path": "/data"},
]

# 页面 → 流程阶段。概览自己就是驾驶舱，不再重复显示流程条。
FLOW_STEP = {
    "index": "",
    "prepare": "prepare",
    "schema": "schema",
    "build": "index",
    "query": "verify",
    "data": "verify",
}


def scopes_info() -> list[dict]:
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


def build_pages_router(state: AppState) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    def _render(request: Request, name: str, key: str) -> HTMLResponse:
        nav_items = [{**item, "active": item["key"] == key} for item in NAV_ITEMS]
        return templates.TemplateResponse(
            request,
            name,
            {
                "nav_items": nav_items,
                "active": key,
                "flow_step": FLOW_STEP.get(key, ""),
                "flow_steps": FLOW_STEPS,
                "scopes": list(state.scopes),
                "scopes_info": scopes_info(),
            },
        )

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return _render(request, "index.html", "index")

    @router.get("/prepare", response_class=HTMLResponse)
    def prepare(request: Request) -> HTMLResponse:
        return _render(request, "prepare.html", "prepare")

    @router.get("/fields", response_class=HTMLResponse)
    def fields(request: Request) -> HTMLResponse:
        return _render(request, "schema.html", "schema")

    @router.get("/schema", response_class=HTMLResponse)
    def schema_legacy() -> RedirectResponse:
        """旧地址，只为了不让人手里的书签 404。"""
        return RedirectResponse("/fields", status_code=307)

    @router.get("/build", response_class=HTMLResponse)
    def build(request: Request) -> HTMLResponse:
        return _render(request, "build.html", "build")

    @router.get("/data", response_class=HTMLResponse)
    def data(request: Request) -> HTMLResponse:
        return _render(request, "data.html", "data")

    @router.get("/query", response_class=HTMLResponse)
    def query(request: Request) -> HTMLResponse:
        return _render(request, "query.html", "query")

    return router

"""管理页面：概览、索引结构、数据准备、索引构建、数据浏览、检索验证。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.deps import AppState
from lite_rag import schema as schema_mod

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# 侧边栏和页面里的流程条使用同一套 key，与 lite_rag.status 的阶段一致。
NAV_GROUPS = [
    {
        "key": "overview",
        "label": "总览",
        "items": [{"key": "index", "path": "/", "label": "概览"}],
    },
    {
        "key": "schema",
        "label": "索引结构",
        "items": [{"key": "schema", "path": "/schema", "label": "schema.yaml"}],
    },
    {
        "key": "prepare",
        "label": "数据准备",
        "items": [{"key": "prepare", "path": "/prepare", "label": "采集与切分"}],
    },
    {
        "key": "index",
        "label": "索引构建",
        "items": [{"key": "build", "path": "/build", "label": "导入与重算"}],
    },
    {
        "key": "verify",
        "label": "检索验证",
        "items": [
            {"key": "query", "path": "/query", "label": "RAG 问答"},
            {"key": "data", "path": "/data", "label": "数据浏览"},
        ],
    },
]

FLOW_STEPS = [
    {"key": "schema", "label": "索引结构", "path": "/schema"},
    {"key": "prepare", "label": "数据准备", "path": "/prepare"},
    {"key": "index", "label": "索引构建", "path": "/build"},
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
        nav_groups = [
            {**group, "items": [{**item, "active": item["key"] == key} for item in group["items"]]}
            for group in NAV_GROUPS
        ]
        return templates.TemplateResponse(
            request,
            name,
            {
                "nav_groups": nav_groups,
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

    @router.get("/schema", response_class=HTMLResponse)
    def schema(request: Request) -> HTMLResponse:
        return _render(request, "schema.html", "schema")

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

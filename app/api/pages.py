"""管理页面：概览、下载、上传、切分、导入、数据浏览。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.deps import AppState

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# 侧边栏按流水线阶段分组，和页面里的流程条使用同一套 key。
NAV_GROUPS = [
    {
        "key": "overview",
        "label": "总览",
        "items": [{"key": "index", "path": "/", "label": "概览"}],
    },
    {
        "key": "collect",
        "label": "数据采集",
        "items": [
            {"key": "download", "path": "/download", "label": "年报下载"},
            {"key": "upload", "path": "/upload", "label": "PDF 上传"},
        ],
    },
    {
        "key": "split",
        "label": "数据处理",
        "items": [{"key": "split", "path": "/split", "label": "文档切分"}],
    },
    {
        "key": "ingest",
        "label": "索引构建",
        "items": [{"key": "ingest", "path": "/ingest", "label": "导入索引"}],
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

# 页面 → 流程阶段。概览自己就是驾驶舱，不再重复显示流程条。
FLOW_STEP = {
    "index": "",
    "download": "collect",
    "upload": "collect",
    "split": "split",
    "ingest": "ingest",
    "query": "verify",
    "data": "verify",
}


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
                "scopes": list(state.scopes),
            },
        )

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return _render(request, "index.html", "index")

    @router.get("/download", response_class=HTMLResponse)
    def download(request: Request) -> HTMLResponse:
        return _render(request, "download.html", "download")

    @router.get("/upload", response_class=HTMLResponse)
    def upload(request: Request) -> HTMLResponse:
        return _render(request, "upload.html", "upload")

    @router.get("/split", response_class=HTMLResponse)
    def split(request: Request) -> HTMLResponse:
        return _render(request, "split.html", "split")

    @router.get("/ingest", response_class=HTMLResponse)
    def ingest(request: Request) -> HTMLResponse:
        return _render(request, "ingest.html", "ingest")

    @router.get("/data", response_class=HTMLResponse)
    def data(request: Request) -> HTMLResponse:
        return _render(request, "data.html", "data")

    @router.get("/query", response_class=HTMLResponse)
    def query(request: Request) -> HTMLResponse:
        return _render(request, "query.html", "query")

    return router

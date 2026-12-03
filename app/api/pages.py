"""管理页面：概览、知识库定义、语料准备、向量化入库、库内检视、RAG 问答。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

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
}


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


def build_pages_router() -> APIRouter:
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
        response = templates.TemplateResponse(
            request,
            page["template"],
            {
                "nav_items": nav_items,
                "active": key,
                "scopes_info": scopes_info(),
            },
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

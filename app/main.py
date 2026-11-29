"""服务装配：查询接口 + 流水线接口 + 数据浏览接口 + 管理页面。"""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.data import build_data_router
from app.api.pages import build_pages_router
from app.api.pipeline import build_pipeline_router
from app.api.query import build_query_router
from app.deps import AppState
from app.responses import UTF8JSONResponse
from lite_rag.config import configure_stdio, load_config, log
from lite_rag.store import get_model, keep_model_loaded, release_model

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"


def create_app(keep_model: bool | None = None) -> FastAPI:
    configure_stdio()
    base_cfg = load_config()
    if keep_model is not None:
        base_cfg.setdefault("embedding", {})["keep_in_memory"] = keep_model

    state = AppState(cfg=base_cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if keep_model_loaded(base_cfg):
            get_model(base_cfg)
            log.info("embedding 模型已常驻内存")
        yield
        release_model()

    app = FastAPI(title="财报 RAG", default_response_class=UTF8JSONResponse, lifespan=lifespan)
    app.state.rag = state

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return UTF8JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        return UTF8JSONResponse(status_code=exc.status_code, content={"detail": jsonable_encoder(exc.detail)})

    app.include_router(build_query_router(state))
    app.include_router(build_pipeline_router(state))
    app.include_router(build_data_router(state))
    app.include_router(build_pages_router(state))

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    return app


def serve(host: str = "127.0.0.1", port: int = 8100, keep_model: bool | None = None) -> None:
    uvicorn.run(create_app(keep_model=keep_model), host=host, port=port)


def main() -> None:
    parser = argparse.ArgumentParser(description="财报 RAG 服务：查询接口与管理台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认只接受本机访问")
    parser.add_argument("--port", type=int, default=8100, help="监听端口，默认 8100")
    parser.add_argument(
        "--keep-model",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="向量模型是否常驻内存。不传则使用 embedding.keep_in_memory",
    )
    args = parser.parse_args()
    serve(args.host, args.port, keep_model=args.keep_model)


if __name__ == "__main__":
    main()

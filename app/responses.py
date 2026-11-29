"""统一的 UTF-8 JSON 响应，以及把 SystemExit 消息转成可读文本。"""

from __future__ import annotations

import json

from fastapi.responses import JSONResponse


class UTF8JSONResponse(JSONResponse):
    """中文按 UTF-8 原样返回，不转成 \\uXXXX。"""

    def render(self, content) -> bytes:
        return json.dumps(content, ensure_ascii=False, allow_nan=False).encode("utf-8")


def exit_message(exc: SystemExit, default: str = "操作失败") -> str:
    if isinstance(exc.code, str) and exc.code.strip():
        return exc.code.strip()
    return default

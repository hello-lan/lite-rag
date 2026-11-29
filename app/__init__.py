"""财报 RAG 服务。

api/query 提供检索与回答接口，api/pipeline 提供年报下载、PDF 上传、切分、导入任务，
api/data 提供 sqlite 与 Chroma 只读浏览，api/pages 提供管理页面。
services 放任务队列与流水线；schemas 放请求 / 响应模型。
"""

__all__ = ["__version__"]

__version__ = "1.0.0"

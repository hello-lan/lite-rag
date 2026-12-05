"""财报 RAG。

documents 负责读取已切分的 JSON，store 负责 sqlite、Chroma 和 BM25，
search 负责召回，answer 负责组织回答。入库在 ingest。
项目根目录的 app/ 是服务（查询接口 + 下载/上传/切分/导入 + 库内检视页面），
workflow/ 是任务与流水线编排层，main.py 是命令行入口。
"""

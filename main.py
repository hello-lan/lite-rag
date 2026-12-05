"""财报 RAG 命令行：预切分 JSON 入库、查询、按当前模型重算向量、启动查询接口。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import click

from lite_rag import schema as schema_module
from lite_rag import store
from lite_rag.answer import generate_answer
from common.config import configure_stdio, load_config, resolve_path
from lite_rag.ingest import ingest_split_documents, reembed_vectors
from lite_rag.meta import (
    ENTITIES,
    FIGURES,
    OCCASIONS,
    SECTIONS,
    TYPES_BY_SCOPE,
    SearchFilter,
    source_label,
)
from lite_rag.search import retrieve

_KNOWLEDGE_DOC_TYPES = sorted(TYPES_BY_SCOPE["knowledge"])
_FINANCIAL_DOC_TYPES = sorted(TYPES_BY_SCOPE["financial_report"])
_INVESTOR_DOC_TYPES = sorted(TYPES_BY_SCOPE["investor_materials"])


@click.group(help="本地财报 RAG：预切分 JSON 入库、查询、按新模型重算向量、启动查询接口。")
def cli() -> None:
    configure_stdio()


def print_hits(mode: str, hits: list[dict], filt: SearchFilter | None = None) -> None:
    line = f"模式: {mode}"
    if filt is not None and filt.active():
        line += f"  筛选: {filt.describe()}"
    print(line)
    if not hits:
        if filt is not None and filt.active():
            print("当前筛选条件下没有命中。")
        else:
            print("没有命中。可以换一种说法，或改用 --mode bm25 / --mode vector 对比。")
        return
    print(f"命中 {len(hits)} 条\n")
    for hit in hits:
        score = hit["score"]
        score_text = f"{score:.4f}" if isinstance(score, float) else "-"
        print(
            f"[{hit['rank']}] id={hit['id']}  {hit['score_name']}={score_text}  "
            f"{source_label(hit)}  chunk #{hit['chunk_idx']}"
        )
        print(hit["chunk_text"])
        print()


def _run_query(cfg: dict, text: str, filt: SearchFilter, output: str | None) -> None:
    hits = retrieve(
        cfg,
        text,
        scope=filt.scope or None,
        doc_type=filt.doc_type or None,
        **{name: value for name, value in filt.criteria.items() if value},
    )
    if output is None:
        output = "both" if cfg["llm"].get("enabled") else "hits"
    if output in ("hits", "both"):
        print_hits(cfg["retrieval"]["mode"], hits, filt)
    if output in ("answer", "both"):
        print("回答:")
        print(generate_answer(cfg, text, hits))


def _prepare_cfg(mode: str | None, top_k: int | None) -> dict:
    cfg = load_config()
    if mode:
        cfg["retrieval"]["mode"] = mode
    if top_k is not None:
        cfg["retrieval"]["top_k"] = top_k
    return cfg


def _question_text(question: tuple[str, ...]) -> str:
    text = " ".join(question).strip()
    if not text:
        raise click.UsageError("问题不能为空")
    return text


_MODE_OPTION = click.option(
    "--mode", type=click.Choice(["hybrid", "bm25", "vector"]), help="覆盖 config.yaml 里的检索模式"
)
_TOP_K_OPTION = click.option("--top-k", type=click.IntRange(min=1), help="最终返回的 chunk 数")
_OUTPUT_OPTION = click.option(
    "--output",
    type=click.Choice(["hits", "answer", "both"]),
    help="返回内容：hits 只打印检索结果，answer 只打印生成回复，both 两者都打印。不传则按 llm.enabled 选择 hits 或 both",
)


@cli.command("ingest-split", help="把已切分的 JSON 嵌入并入库。默认读取配置里的 paths.split_dir。")
@click.option("--force", is_flag=True, help="即使文本和元信息没变，也重新嵌入并写入")
@click.option("--check", is_flag=True, help="只校验 JSON，不下载模型，也不写数据库")
@click.option("--bm25-only", is_flag=True, help="不读 JSON，只按 sqlite 里的原文重建 BM25")
@click.option(
    "--dir",
    "split_dir",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="本次读取的 JSON 目录。相对路径相对项目根目录。不传则使用 paths.split_dir",
)
def ingest_split(force: bool, check: bool, bm25_only: bool, split_dir: Path | None) -> None:
    cfg = load_config()
    ingest_split_documents(
        cfg, force=force, check=check, bm25_only=bm25_only, split_dir=split_dir
    )


@cli.group("schema", help="查看和应用知识库定义（schema.yaml）的变更。")
def schema_group() -> None:
    pass


@schema_group.command("check", help="只对比知识库定义，不写数据库。")
def schema_check() -> None:
    cfg = load_config()
    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    plan = schema_module.plan_ddl(db_path)
    for line in plan.describe():
        click.echo(line)


@schema_group.command("apply", help="执行知识库定义的变更。删字段、改类型需要 --reset。")
@click.option("--reset", is_flag=True, help="不兼容时清空现有 chunk、BM25 与向量后重建")
def schema_apply(reset: bool) -> None:
    cfg = load_config()
    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    plan = schema_module.plan_ddl(db_path)
    for line in plan.describe():
        click.echo(line)
    if not plan:
        return
    if plan.destructive and reset:
        schema_module.reset_databases(cfg)
    rebuilt = schema_module.apply_ddl(db_path, reset=reset)
    client = store.open_chroma(cfg)
    store.ensure_collections(client, cfg)
    click.echo("知识库定义已应用。" + ("（旧数据已清空，请重新入库）" if rebuilt else ""))


@cli.command("init-index", help="按知识库定义建表、建 collection、初始化 BM25。")
def init_index() -> None:
    cfg = load_config()
    db_path = resolve_path(cfg, cfg["paths"]["meta_db"])
    schema_module.apply_ddl(db_path)
    conn = store.connect_db(db_path)
    try:
        store.rebuild_all_bm25(conn, cfg)
    finally:
        conn.close()
    client = store.open_chroma(cfg)
    store.ensure_collections(client, cfg)
    click.echo(f"已按知识库定义初始化 {len(schema_module.scopes())} 个语料：{'、'.join(schema_module.scopes())}")


def _parse_pairs(items: tuple[str, ...]) -> dict[str, str]:
    """把 ``--code=600519`` / ``--stock 600519`` / ``code=600519`` 解析成字典。"""
    out: dict[str, str] = {}
    pending: str | None = None
    for item in items:
        text = str(item)
        if pending is not None:
            out[pending] = text
            pending = None
            continue
        if text.startswith("-"):
            text = text.lstrip("-")
            if "=" in text:
                key, _, value = text.partition("=")
                out[key] = value
            else:
                pending = text
            continue
        if "=" in text:
            key, _, value = text.partition("=")
            out[key] = value
            continue
        raise click.UsageError(f"看不懂的参数：{item}（写成 key=value 或 --key value）")
    if pending is not None:
        raise click.UsageError(f"参数 {pending} 缺少值")
    return out


@cli.group("task", help="按 tasks.yaml 列出和运行任务。")
def task_group() -> None:
    pass


@task_group.command("list", help="列出 tasks.yaml 里的任务。")
@click.option("--json", "as_json", is_flag=True, help="输出 JSON，方便脚本消费")
def task_list(as_json: bool) -> None:
    from workflow import tasks as tasks_module

    try:
        tasks = tasks_module.load_tasks()
    except tasks_module.TaskError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(
            json.dumps(
                [
                    {
                        "id": item.id,
                        "label": item.label,
                        "stage": item.stage,
                        "kind": item.kind,
                        "builtin": item.builtin,
                        "file_worker": item.file_worker,
                        "input_extensions": list(item.input_extensions),
                        "dedupe_inputs": item.dedupe_inputs,
                        "params": [
                            {
                                "name": defined.name,
                                "label": defined.label,
                                "type": defined.type,
                                "required": defined.required,
                            }
                            for defined in item.params.values()
                        ],
                        "inputs": tasks_module.count_files(item.inputs),
                        "outputs": tasks_module.count_files(item.outputs),
                    }
                    for item in tasks.items.values()
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    for task in tasks.items.values():
        counts = f"{tasks_module.count_files(task.inputs)} → {tasks_module.count_files(task.outputs)}"
        click.echo(f"{task.id:<16} [{task.stage}] {task.label}  ({task.kind}{'/' + task.builtin if task.builtin else ''})  文件 {counts}")
        for defined in task.params.values():
            click.echo("    " + tasks_module.describe_param(defined))


@task_group.command(
    "run",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
    help="运行一个任务，参数写成 --code=600519 或 --code 600519。",
)
@click.argument("task_id")
@click.argument("params", nargs=-1)
def task_run(task_id: str, params: tuple[str, ...]) -> None:
    from workflow import tasks as tasks_module
    from workflow.runner import JobManager

    try:
        task = tasks_module.load_tasks().get(task_id)
        values = _parse_pairs(params)
        normalized = tasks_module.normalize_values(task, values)
    except tasks_module.TaskError as exc:
        raise click.BadParameter(str(exc)) from exc

    cfg = load_config()
    manager = JobManager(cfg)
    if task.file_worker:
        click.echo(
            "逐文件执行: --input <每个文件> "
            f"--output {normalized.get('output') or '<输出目录>'}"
        )
    elif task.kind == "script":
        click.echo("$ " + " ".join(tasks_module.build_argv(task, normalized)))
    job = manager.submit_task(task_id, normalized)
    since = 0
    show_progress = sys.stdout.isatty()
    last_progress = -1.0
    try:
        while not job.finished:
            time.sleep(0.1)
            snapshot = job.snapshot(since=since)
            since = snapshot["next_seq"] or since
            for item in snapshot["logs"]:
                click.echo(item["line"])
            if show_progress and snapshot["progress"] != last_progress:
                last_progress = snapshot["progress"]
                click.echo(f"\r进度 {snapshot['progress'] * 100:5.1f}%", nl=False)
    except KeyboardInterrupt:
        job.cancel()
        click.echo("\n已请求取消，等待进程退出…")
        for _ in range(100):
            if job.finished:
                break
            time.sleep(0.1)
    snapshot = job.snapshot(since=since)
    for item in snapshot["logs"]:
        click.echo(item["line"])
    if show_progress:
        click.echo()
    click.echo(f"{task.label}：{snapshot['status']}" + (f"（{snapshot['error']}）" if snapshot["error"] else ""))
    if snapshot["result"] is not None:
        click.echo(json.dumps(snapshot["result"], ensure_ascii=False, indent=2))
    if snapshot["status"] != "succeeded":
        raise SystemExit(1)


@cli.command("status", help="打印流水线状态；--json 输出完整结构。")
@click.option("--json", "as_json", is_flag=True, help="输出 JSON")
def pipeline_status(as_json: bool) -> None:
    from workflow import status as status_module

    cfg = load_config()
    try:
        payload = status_module.status(cfg, use_cache=False)
    except status_module.WorkflowError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    for stage in payload["stages"]:
        click.echo(f"[{stage['status']:<4}] {stage['label']}  {stage['metric']}  {stage['detail']}")
    if payload["todo"]:
        click.echo("\n待处理：")
        for item in payload["todo"]:
            click.echo(f"  - {item['title']}：{item['detail']}")
    next_step = payload["next_step"]
    click.echo(f"\n下一步：{next_step['label']} {next_step['href']}  {next_step['reason']}")


@cli.command("query-knowledge", help="检索投资通识 chunk，可选调用大模型生成回答。")
@click.argument("question", nargs=-1, required=True)
@_MODE_OPTION
@_TOP_K_OPTION
@_OUTPUT_OPTION
@click.option(
    "--doc-type",
    type=click.Choice(_KNOWLEDGE_DOC_TYPES),
    help="材料类型：investment_theory、beginner",
)
@click.option(
    "--figure",
    type=click.Choice(list(FIGURES)),
    default=None,
    help="投资理论的主要人物：唐朝，buffett 巴菲特，munger 芒格",
)
@click.option(
    "--occasion",
    type=click.Choice(list(OCCASIONS)),
    default=None,
    help="投资理论的场合：letter 致投资者的信，meeting 股东大会，speech 演讲，article 文章",
)
@click.option("--year", type=click.IntRange(1900, 2100), help="年份")
def query_knowledge(
    question: tuple[str, ...],
    mode: str | None,
    top_k: int | None,
    output: str | None,
    doc_type: str | None,
    figure: str | None,
    occasion: str | None,
    year: int | None,
) -> None:
    cfg = _prepare_cfg(mode, top_k)
    text = _question_text(question)
    filt = SearchFilter.parse(
        scope="knowledge",
        doc_type=doc_type,
        figure=figure,
        occasion=occasion,
        year=year,
    )
    _run_query(cfg, text, filt, output)


@cli.command("query-financial-report", help="检索定期报告 chunk，可选调用大模型生成回答。")
@click.argument("question", nargs=-1, required=True)
@_MODE_OPTION
@_TOP_K_OPTION
@_OUTPUT_OPTION
@click.option(
    "--doc-type",
    type=click.Choice(_FINANCIAL_DOC_TYPES),
    help="材料类型：filing",
)
@click.option("--stock-name", "stock_name", default=None, help="股票简称，精确匹配")
@click.option("--code", "stock_code", default=None, help="6 位股票代码")
@click.option("--period", default=None, help="报告期，如 2024、2024Q1、2024H1。累计口径")
@click.option(
    "--section",
    type=click.Choice(list(SECTIONS)),
    default=None,
    help="章节：profile、mda、material、governance、financials、notes、other",
)
@click.option(
    "--entity",
    type=click.Choice(list(ENTITIES)),
    default=None,
    help="报表口径：consolidated 合并，parent 母公司。只用于财务报表和附注",
)
def query_financial_report(
    question: tuple[str, ...],
    mode: str | None,
    top_k: int | None,
    output: str | None,
    doc_type: str | None,
    stock_name: str | None,
    stock_code: str | None,
    period: str | None,
    section: str | None,
    entity: str | None,
) -> None:
    cfg = _prepare_cfg(mode, top_k)
    text = _question_text(question)
    filt = SearchFilter.parse(
        scope="financial_report",
        doc_type=doc_type,
        stock_name=stock_name,
        stock_code=stock_code,
        period=period,
        section=section,
        entity=entity,
    )
    _run_query(cfg, text, filt, output)


@cli.command("query-investor-materials", help="检索投资者材料 chunk，可选调用大模型生成回答。")
@click.argument("question", nargs=-1, required=True)
@_MODE_OPTION
@_TOP_K_OPTION
@_OUTPUT_OPTION
@click.option(
    "--doc-type",
    type=click.Choice(_INVESTOR_DOC_TYPES),
    help="材料类型：ir_qa、ir_activities、research、news",
)
@click.option("--stock-name", "stock_name", default=None, help="股票简称，精确匹配")
@click.option("--code", "stock_code", default=None, help="6 位股票代码")
@click.option("--year", type=click.IntRange(1900, 2100), help="年份")
def query_investor_materials(
    question: tuple[str, ...],
    mode: str | None,
    top_k: int | None,
    output: str | None,
    doc_type: str | None,
    stock_name: str | None,
    stock_code: str | None,
    year: int | None,
) -> None:
    cfg = _prepare_cfg(mode, top_k)
    text = _question_text(question)
    filt = SearchFilter.parse(
        scope="investor_materials",
        doc_type=doc_type,
        stock_name=stock_name,
        stock_code=stock_code,
        year=year,
    )
    _run_query(cfg, text, filt, output)


@cli.command(help="启动服务（查询接口 + 管理台），和 python -m app 是同一个服务。")
@click.option("--host", default="127.0.0.1", show_default=True, help="监听地址，默认只接受本机访问")
@click.option("--port", type=click.IntRange(min=1, max=65535), default=8100, show_default=True, help="监听端口")
@click.option(
    "--keep-model/--no-keep-model",
    "keep_model",
    default=None,
    help="向量模型是否常驻内存。不传则使用 embedding.keep_in_memory",
)
@click.option("--reload", is_flag=True, help="代码变更后自动重启，仅用于开发")
def serve(host: str, port: int, keep_model: bool | None, reload: bool) -> None:
    from app.main import serve as run_api

    run_api(host, port, keep_model=keep_model, reload=reload)


@cli.command(help="按 sqlite 中的 chunk 原文重算向量并重建 Chroma。BM25 和原文都不动。")
@click.option("--force", is_flag=True, help="即使模型名和向量条数都没变，也重新写入")
def reembed(force: bool) -> None:
    cfg = load_config()
    reembed_vectors(cfg, force=force)


if __name__ == "__main__":
    cli()

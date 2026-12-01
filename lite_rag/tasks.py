"""任务配置：加载 tasks.yaml、校验参数、拼 argv、跑子进程或内置动作。

一个任务就是一条命令 + 若干参数 + 产出什么。Web 点按钮和手敲命令走的是同一条 argv，
所以去掉 app 也能通过 ``python main.py task run <id>`` 跑完整个流程。

脚本约定（写进 scripts/task_template.py）：

- argv 由本模块构建，``cwd`` 是项目根，环境里强制 ``PYTHONUNBUFFERED=1`` /
  ``PYTHONIOENCODING=utf-8``
- stdout 可以输出 ``@@PROGRESS 0.42 正在切分 3/10`` 报告进度，
  ``@@RESULT {...}`` 输出结构化小结；没有就显示不定进度
- 退出码非 0 视为失败，stderr 折进任务日志
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from lite_rag.config import ROOT, log, resolve_path

DEFAULT_TASKS_PATH = "tasks.yaml"
PARAM_TYPES = ("text", "int", "float", "bool", "codes", "enum")
TASK_KINDS = ("script", "builtin")
SCRIPT_ROOTS = ("scripts", "tools")
BUILTINS = ("upload", "ingest", "reembed", "schema_apply")

PROGRESS_PREFIX = "@@PROGRESS"
RESULT_PREFIX = "@@RESULT"


class TaskError(ValueError):
    """任务配置或参数不合法。"""


class TaskCancelled(Exception):
    """任务被取消。"""


@dataclass(frozen=True)
class ParamDef:
    name: str
    label: str
    type: str = "text"
    flag: str = ""
    required: bool = False
    repeat: bool = False
    values: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    default: Any = None
    help: str = ""


@dataclass(frozen=True)
class TaskDef:
    id: str
    label: str
    stage: str = "index"
    kind: str = "script"
    command: tuple[str, ...] = ()
    args: tuple[str, ...] = ()
    params: dict[str, ParamDef] = field(default_factory=dict)
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    builtin: str = ""
    target: str = ""
    description: str = ""


@dataclass(frozen=True)
class Tasks:
    path: Path
    items: dict[str, TaskDef]

    def get(self, task_id: str) -> TaskDef:
        task = self.items.get(task_id)
        if task is None:
            names = "、".join(self.items)
            raise TaskError(f"没有这个任务: {task_id}（可选 {names}）")
        return task

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(self.items)

    def by_stage(self, stage: str) -> list[TaskDef]:
        return [item for item in self.items.values() if item.stage == stage]

    @property
    def stages(self) -> tuple[str, ...]:
        seen: list[str] = []
        for item in self.items.values():
            if item.stage not in seen:
                seen.append(item.stage)
        return tuple(seen)


_CACHE: Tasks | None = None


def _resolve(path: Path | str | None) -> Path:
    if path is None:
        return ROOT / DEFAULT_TASKS_PATH
    candidate = Path(path)
    return candidate if candidate.is_absolute() else ROOT / candidate


def _parse_param(task_id: str, name: str, raw: Any) -> ParamDef:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise TaskError(f"{task_id}.{name} 需要是映射")
    unknown = sorted(
        set(raw) - {"label", "type", "flag", "required", "repeat", "values", "min", "max", "default", "help"}
    )
    if unknown:
        raise TaskError(f"{task_id}.{name} 有不认识的键：{'、'.join(unknown)}")
    kind = str(raw.get("type") or "text")
    if kind not in PARAM_TYPES:
        raise TaskError(f"{task_id}.{name}.type 只能是 {'、'.join(PARAM_TYPES)}")
    values = raw.get("values") or []
    if kind == "enum" and not values:
        raise TaskError(f"{task_id}.{name} 是 enum，必须写 values")
    return ParamDef(
        name=name,
        label=str(raw.get("label") or name),
        type=kind,
        flag=str(raw.get("flag") or ""),
        required=bool(raw.get("required", False)),
        repeat=bool(raw.get("repeat", False)),
        values=tuple(str(item) for item in values),
        minimum=raw.get("min"),
        maximum=raw.get("max"),
        default=raw.get("default"),
        help=str(raw.get("help") or ""),
    )


def _parse_task(raw: Any, index: int) -> TaskDef:
    if not isinstance(raw, dict):
        raise TaskError(f"第 {index + 1} 个任务需要是映射")
    task_id = str(raw.get("id") or "").strip()
    if not task_id:
        raise TaskError(f"第 {index + 1} 个任务缺少 id")
    kind = str(raw.get("kind") or "script")
    if kind not in TASK_KINDS:
        raise TaskError(f"{task_id}.kind 只能是 {'、'.join(TASK_KINDS)}")
    command = raw.get("command") or []
    if kind == "script":
        if not isinstance(command, list) or not command:
            raise TaskError(f"{task_id}.command 需要是非空列表，例如 [scripts/download_report.py]")
        head = str(command[0]).replace("\\", "/")
        if ".." in head or not any(head.startswith(root + "/") for root in SCRIPT_ROOTS):
            raise TaskError(f"{task_id}.command 只能指向 {'、'.join(SCRIPT_ROOTS)}/ 下的脚本")
    else:
        builtin = str(raw.get("builtin") or "")
        if builtin not in BUILTINS:
            raise TaskError(f"{task_id}.builtin 只能是 {'、'.join(BUILTINS)}")
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        raise TaskError(f"{task_id}.params 需要是映射")
    parsed = {name: _parse_param(task_id, str(name), value) for name, value in params.items()}
    if kind == "script":
        for defined in parsed.values():
            if defined.type == "bool" and not defined.flag:
                raise TaskError(f"{task_id}.{defined.name} 是 bool，必须写 flag（真时追加该开关）")
    return TaskDef(
        id=task_id,
        label=str(raw.get("label") or task_id),
        stage=str(raw.get("stage") or "index"),
        kind=kind,
        command=tuple(str(item) for item in command),
        args=tuple(str(item) for item in (raw.get("args") or [])),
        params=parsed,
        inputs=tuple(str(item) for item in (raw.get("inputs") or [])),
        outputs=tuple(str(item) for item in (raw.get("outputs") or [])),
        requires=tuple(str(item) for item in (raw.get("requires") or [])),
        builtin=str(raw.get("builtin") or ""),
        target=str(raw.get("target") or ""),
        description=str(raw.get("description") or ""),
    )


def parse_tasks(data: Any, *, path: Path | None = None) -> Tasks:
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list) or not data["tasks"]:
        raise TaskError("tasks.yaml 需要是 tasks: [ ... ] 的列表")
    items: dict[str, TaskDef] = {}
    for index, raw in enumerate(data["tasks"]):
        task = _parse_task(raw, index)
        if task.id in items:
            raise TaskError(f"任务 id 重复: {task.id}")
        items[task.id] = task
    for task in items.values():
        for required in task.requires:
            if required not in items:
                raise TaskError(f"{task.id}.requires 指向不存在的任务: {required}")
    return Tasks(path=path or (ROOT / DEFAULT_TASKS_PATH), items=items)


def load_tasks(path: Path | str | None = None, *, refresh: bool = False) -> Tasks:
    global _CACHE
    if _CACHE is not None and not refresh and path is None:
        return _CACHE
    target = _resolve(path)
    if not target.is_file():
        raise TaskError(f"找不到任务配置: {target}")
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise TaskError(f"tasks.yaml 不是合法 YAML: {exc}") from exc
    tasks = parse_tasks(data, path=target)
    if path is None:
        _CACHE = tasks
    return tasks


def reload_tasks() -> Tasks:
    return load_tasks(refresh=True)


# ------------------------------------------------------------------ 参数


def _cast(task: TaskDef, defined: ParamDef, value: Any) -> Any:
    if defined.type == "bool":
        return bool(value)
    if value in (None, ""):
        return None
    if defined.type == "int":
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise TaskError(f"{task.id}.{defined.name} 需要是整数") from exc
    elif defined.type == "float":
        try:
            number = float(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise TaskError(f"{task.id}.{defined.name} 需要是数字") from exc
    else:
        number = None
    if number is not None and (defined.minimum is not None or defined.maximum is not None):
        low = defined.minimum if defined.minimum is not None else number
        high = defined.maximum if defined.maximum is not None else number
        if not low <= number <= high:
            raise TaskError(f"{task.id}.{defined.name} 需要在 {low} 到 {high} 之间")
    text = str(value).strip()
    if defined.type == "enum" and text not in defined.values:
        raise TaskError(f"{task.id}.{defined.name} 只能是 {'、'.join(defined.values)}")
    if defined.type == "codes":
        return [part for part in text.replace("，", ",").replace("、", ",").split(",") if part.strip()]
    return number if number is not None else text


def normalize_values(task: TaskDef, values: dict[str, Any] | None) -> dict[str, Any]:
    """校验参数并补默认值。未知参数直接拒绝，避免拼出意外的 argv。"""
    given = dict(values or {})
    unknown = sorted(set(given) - set(task.params))
    if unknown:
        raise TaskError(f"{task.id} 不认识的参数：{'、'.join(unknown)}")
    out: dict[str, Any] = {}
    for name, defined in task.params.items():
        if name in given:
            value = _cast(task, defined, given[name])
        elif defined.default is not None:
            value = _cast(task, defined, defined.default)
        else:
            value = None if defined.type != "bool" else False
        if defined.required and value in (None, "", []):
            raise TaskError(f"{task.id}.{name} 不能为空（{defined.label}）")
        out[name] = value
    return out


def build_argv(task: TaskDef, values: dict[str, Any] | None = None) -> list[str]:
    """参数 → argv。永远是列表，不经过 shell。"""
    normalized = normalize_values(task, values)
    if task.kind == "builtin":
        return [task.builtin]
    argv: list[str] = [sys.executable, *task.command, *task.args]
    positionals: list[str] = []
    for name, defined in task.params.items():
        value = normalized.get(name)
        if defined.type == "bool":
            if value:
                argv.append(defined.flag)
            continue
        if value in (None, "", []):
            continue
        if defined.type == "codes":
            items = value if isinstance(value, list) else [value]
            if defined.repeat:
                for item in items:
                    argv.extend([defined.flag, str(item)])
            else:
                argv.extend([defined.flag, ",".join(str(item) for item in items)])
            continue
        if defined.flag:
            argv.append(defined.flag)
            argv.append(str(value))
        else:
            positionals.append(str(value))
    return [*argv, *positionals]


# ------------------------------------------------------------------ 执行


def _kill_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=3)
        return
    except Exception:  # noqa: BLE001
        log.debug("terminate 失败，尝试杀进程树", exc_info=True)
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            process.kill()
        except Exception:  # noqa: BLE001
            pass


def _handle_line(line: str, job) -> None:
    text = line.rstrip()
    if text.startswith(PROGRESS_PREFIX):
        rest = text[len(PROGRESS_PREFIX) :].strip()
        value, _, message = rest.partition(" ")
        try:
            job.set_progress(float(value), message.strip() or None)
        except ValueError:
            job.log(text)
        return
    if text.startswith(RESULT_PREFIX):
        payload = text[len(RESULT_PREFIX) :].strip()
        try:
            job.result = json.loads(payload)
        except json.JSONDecodeError:
            job.log(text)
        return
    job.log(text)


def run_script(job, task: TaskDef, values: dict[str, Any], cfg: dict) -> dict[str, Any]:
    argv = build_argv(task, values)
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    job.log("$ " + " ".join(argv))
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    process = subprocess.Popen(
        argv,
        cwd=str(resolve_path(cfg, ".")),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=creationflags,
    )
    lines: queue.Queue[str | None] = queue.Queue()

    def _pump() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    cancelled = False
    while True:
        if job.cancel_event.is_set():
            cancelled = True
            _kill_tree(process)
            break
        try:
            line = lines.get(timeout=0.2)
        except queue.Empty:
            if process.poll() is not None:
                # 进程结束但还有缓冲，再等一轮
                continue
            continue
        if line is None:
            break
        _handle_line(line, job)
    try:
        code = process.wait(timeout=5)
    except Exception:  # noqa: BLE001
        _kill_tree(process)
        code = -1
    if cancelled:
        raise TaskCancelled()
    if code != 0:
        raise TaskError(f"{task.label} 失败（退出码 {code}）")
    return {"exit_code": code, "result": job.result}


def run_builtin(job, task: TaskDef, values: dict[str, Any], cfg: dict) -> Any:
    from lite_rag import schema as schema_mod
    from lite_rag.config import resolve_path as _resolve
    from lite_rag.ingest import ingest_split_documents, reembed_vectors
    from lite_rag.store import connect_db, ensure_collections, open_chroma, rebuild_all_bm25

    if task.builtin == "upload":
        raise TaskError("上传由页面的文件接口处理，不能作为后台任务执行")
    if task.builtin == "ingest":
        mode = values.get("mode") or "normal"
        ingest_split_documents(
            cfg,
            force=bool(values.get("force")),
            check=mode == "check",
            bm25_only=mode == "bm25_only",
        )
        return {"mode": mode}
    if task.builtin == "reembed":
        reembed_vectors(cfg, force=bool(values.get("force")))
        return {"force": bool(values.get("force"))}
    if task.builtin == "schema_apply":
        db_path = _resolve(cfg, cfg["paths"]["meta_db"])
        reset = bool(values.get("reset"))
        if reset:
            schema_mod.reset_databases(cfg)
        rebuilt = schema_mod.apply_ddl(db_path, reset=reset)
        client = open_chroma(cfg)
        ensure_collections(client, cfg)
        conn = connect_db(db_path)
        try:
            rebuild_all_bm25(conn, cfg)
        finally:
            conn.close()
        # 让本进程立刻按新结构工作（页面「重新检查」、检索、导入都读这里）。
        loaded = schema_mod.reload_schema()
        job.log("结构已应用：" + "、".join(f"{name} {len(item.fields)} 字段" for name, item in loaded.scopes.items()))
        job.log(
            "查询接口的请求 / 响应模型在服务启动时按 schema.yaml 生成，"
            "改了字段或新增语料需要重启服务（python -m app）后才会更新 /docs 与校验。"
        )
        return {"rebuilt": rebuilt, "scopes": list(loaded.names)}
    raise TaskError(f"不认识的内置任务: {task.builtin}")


def run_task(job, task_id: str, values: dict[str, Any] | None, cfg: dict) -> Any:
    task = load_tasks().get(task_id)
    normalized = normalize_values(task, values)
    if task.kind == "builtin":
        return run_builtin(job, task, normalized, cfg)
    return run_script(job, task, normalized, cfg)


BUILTIN_RUNNERS: dict[str, Callable[..., Any]] = {
    "ingest": run_builtin,
    "reembed": run_builtin,
    "schema_apply": run_builtin,
}


def count_files(patterns: tuple[str, ...] | list[str], root: Path | None = None) -> int:
    """按通配统计文件数；多个通配命中同一个文件只算一次。"""
    base = root or ROOT
    seen: set[Path] = set()
    for pattern in patterns:
        for path in base.glob(pattern):
            if path.is_file():
                seen.add(path.resolve())
    return len(seen)


def describe_param(defined: ParamDef) -> str:
    """给 CLI / 页面用的一行说明。"""
    pieces = [f"{defined.name}（{defined.label}）"]
    if defined.type == "enum":
        pieces.append("取值：" + "、".join(defined.values))
    if defined.type in ("int", "float") and (defined.minimum is not None or defined.maximum is not None):
        pieces.append(f"范围 {defined.minimum}~{defined.maximum}")
    if defined.required:
        pieces.append("必填")
    if defined.help:
        pieces.append(defined.help)
    return "，".join(pieces)

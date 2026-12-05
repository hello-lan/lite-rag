"""工作流任务：加载 tasks.yaml、校验参数、拼 argv、跑子进程或内置动作。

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

import ast
import hashlib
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

from common.config import ROOT, log, resolve_path

DEFAULT_TASKS_PATH = "tasks.yaml"
# 页面写入的任务放这里，加载时叠加在 tasks.yaml 之上；内置任务不会被覆盖。
LOCAL_TASKS_PATH = "tasks.local.yaml"
PARAM_TYPES = (
    "text",
    "int",
    "float",
    "bool",
    "codes",
    "enum",
    "file_path",
    "directory_path",
    "path",
)
TASK_KINDS = ("script", "builtin")
SCRIPT_ROOTS = ("scripts", "tools")
BUILTINS = ("upload", "ingest", "reembed", "schema_apply")

PROGRESS_PREFIX = "@@PROGRESS"
RESULT_PREFIX = "@@RESULT"

# 保存本地任务时串行化，避免并发写坏 tasks.local.yaml。
_WRITE_LOCK = threading.Lock()


class TaskError(ValueError):
    """任务配置或参数不合法。"""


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
    source: str = "config"
    input_extensions: tuple[str, ...] = ()
    dedupe_inputs: bool = False

    @property
    def file_worker(self) -> bool:
        """脚本是否遵循单文件 input/output 约定。"""
        input_param = self.params.get("input")
        output_param = self.params.get("output")
        return (
            self.kind == "script"
            and input_param is not None
            and input_param.type == "path"
            and output_param is not None
            and output_param.type == "directory_path"
        )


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


def _parse_task(raw: Any, index: int, *, source: str = "config") -> TaskDef:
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
    extensions_raw = raw.get("input_extensions") or []
    if not isinstance(extensions_raw, list):
        raise TaskError(f"{task_id}.input_extensions 需要是列表")
    extensions: list[str] = []
    for item in extensions_raw:
        text = str(item).strip().lower()
        if not text:
            continue
        if not text.startswith("."):
            text = "." + text
        if text not in extensions:
            extensions.append(text)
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
        source=source,
        input_extensions=tuple(extensions),
        dedupe_inputs=bool(raw.get("dedupe_inputs", False)),
    )


def parse_tasks(data: Any, *, path: Path | None = None, source: str = "config") -> Tasks:
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list) or not data["tasks"]:
        raise TaskError("tasks.yaml 需要是 tasks: [ ... ] 的列表")
    items: dict[str, TaskDef] = {}
    for index, raw in enumerate(data["tasks"]):
        task = _parse_task(raw, index, source=source)
        if task.id in items:
            raise TaskError(f"任务 id 重复: {task.id}")
        items[task.id] = task
    for task in items.values():
        for required in task.requires:
            if required not in items:
                raise TaskError(f"{task.id}.requires 指向不存在的任务: {required}")
    return Tasks(path=path or (ROOT / DEFAULT_TASKS_PATH), items=items)


def _local_path(local_path: Path | str | None = None) -> Path:
    if local_path is None:
        return ROOT / LOCAL_TASKS_PATH
    candidate = Path(local_path)
    return candidate if candidate.is_absolute() else ROOT / candidate


def local_tasks_path() -> Path:
    return _local_path()


def _read_local_entries(target: Path) -> dict[str, Any]:
    """读取 tasks.local.yaml 的原始条目；文件不存在时为空。保持插入顺序。"""
    if not target.is_file():
        return {}
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise TaskError(f"{target.name} 不是合法 YAML: {exc}") from exc
    if data in (None, ""):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise TaskError(f"{target.name} 需要是 tasks: [ ... ] 的列表")
    entries: dict[str, Any] = {}
    for raw in data["tasks"]:
        if not isinstance(raw, dict) or not str(raw.get("id") or "").strip():
            raise TaskError(f"{target.name} 里有任务缺少 id")
        entries[str(raw["id"]).strip()] = raw
    return entries


def _write_local(entries: dict[str, Any], target: Path) -> None:
    """原子写入本地任务文件：先写临时文件，再 os.replace。

    没有本地任务时直接删掉文件，避免留一个只有 tasks: [] 的空壳。
    """
    if not entries:
        target.unlink(missing_ok=True)
        target.with_name(target.name + ".tmp").unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"tasks": list(entries.values())}
    text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, default_flow_style=False)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, target)


def _merge(base: Tasks, local: Tasks) -> Tasks:
    """本地任务叠加在基础配置之上。内置任务不可被覆盖。"""
    items = dict(base.items)
    for task_id, task in local.items.items():
        existing = items.get(task_id)
        if existing is not None and existing.kind == "builtin":
            raise TaskError(f"{task_id} 是内置任务，不能用本地任务覆盖")
        items[task_id] = task
    for task in items.values():
        for required in task.requires:
            if required not in items:
                raise TaskError(f"{task.id}.requires 指向不存在的任务: {required}")
    return Tasks(path=base.path, items=items)


def load_tasks(
    path: Path | str | None = None,
    *,
    refresh: bool = False,
    local_path: Path | str | None = None,
) -> Tasks:
    """加载任务配置。

    - 不传 path：读 tasks.yaml，并叠加 tasks.local.yaml（页面写入的任务）。
    - 传 path：只读指定的基础文件，不合并本地层，方便测试与一次性检查。
    """
    global _CACHE
    use_cache = path is None and local_path is None
    if use_cache and _CACHE is not None and not refresh:
        return _CACHE

    target = _resolve(path)
    if not target.is_file():
        raise TaskError(f"找不到任务配置: {target}")
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise TaskError(f"{target.name} 不是合法 YAML: {exc}") from exc
    tasks = parse_tasks(data, path=target)

    if path is None:
        local_target = _local_path(local_path)
        if local_target.is_file():
            entries = _read_local_entries(local_target)
            if entries:
                local_tasks = parse_tasks(
                    {"tasks": list(entries.values())}, path=local_target, source="local"
                )
                tasks = _merge(tasks, local_tasks)

    if use_cache:
        _CACHE = tasks
    return tasks


def reload_tasks() -> Tasks:
    return load_tasks(refresh=True)


# ------------------------------------------------------------ 本地任务（页面写入）


def _check_script(task: TaskDef) -> None:
    if task.kind != "script" or not task.command:
        raise TaskError(f"{task.id} 必须是脚本任务")
    head = task.command[0].replace("\\", "/")
    if not (ROOT / head).is_file():
        raise TaskError(f"找不到脚本: {head}")


_WRITE_KEYS = {
    "id",
    "stage",
    "label",
    "kind",
    "command",
    "args",
    "params",
    "inputs",
    "outputs",
    "requires",
    "description",
    "target",
    "input_extensions",
    "dedupe_inputs",
}


def save_local_task(
    raw: dict[str, Any],
    *,
    original_id: str | None = None,
    local_path: Path | str | None = None,
) -> TaskDef:
    """新增或更新一条本地脚本任务；返回合并后的任务定义。"""
    if not isinstance(raw, dict):
        raise TaskError("任务需要是映射")
    unknown = sorted(set(raw) - _WRITE_KEYS)
    if unknown:
        raise TaskError(f"任务里有不认识的键：{'、'.join(unknown)}")
    if raw.get("kind") not in (None, "", "script"):
        raise TaskError("页面只能配置 script 任务，内置任务请直接改 tasks.yaml")
    candidate = dict(raw)
    candidate["kind"] = "script"
    task = _parse_task(candidate, 0, source="local")
    _check_script(task)

    target = _local_path(local_path)
    with _WRITE_LOCK:
        entries = _read_local_entries(target)
        base = load_tasks(path=DEFAULT_TASKS_PATH)
        existing = base.items.get(task.id)
        if existing is not None and existing.kind == "builtin":
            raise TaskError(f"{task.id} 是内置任务，不能用本地任务覆盖")
        if original_id and original_id != task.id:
            entries.pop(original_id, None)
        entries[task.id] = candidate
        local_tasks = parse_tasks(
            {"tasks": list(entries.values())}, path=target, source="local"
        )
        merged = _merge(base, local_tasks)
        _write_local(entries, target)
    if local_path is None:
        reload_tasks()
    return merged.get(task.id)


def delete_local_task(task_id: str, *, local_path: Path | str | None = None) -> None:
    target = _local_path(local_path)
    with _WRITE_LOCK:
        entries = _read_local_entries(target)
        if task_id not in entries:
            raise TaskError(f"{task_id} 不是本地任务，不能从页面删除")
        entries.pop(task_id)
        if entries:
            # 删除后仍然要能通过合并校验，避免留下 requires 指向空任务的配置。
            local_tasks = parse_tasks(
                {"tasks": list(entries.values())}, path=target, source="local"
            )
            _merge(load_tasks(path=DEFAULT_TASKS_PATH), local_tasks)
        _write_local(entries, target)
    if local_path is None:
        reload_tasks()


# ------------------------------------------------------------ 脚本发现与参数扫描


def _doc_first_line(path: Path) -> str:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError):
        return ""
    doc = ast.get_docstring(tree) or ""
    return doc.strip().splitlines()[0].strip() if doc.strip() else ""


def list_scripts() -> list[dict[str, str]]:
    """列出 scripts/ 与 tools/ 下可被任务引用的脚本。"""
    found: list[dict[str, str]] = []
    for root_name in SCRIPT_ROOTS:
        base = ROOT / root_name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if path.name == "__init__.py" or "__pycache__" in path.parts:
                continue
            found.append(
                {
                    "path": path.relative_to(ROOT).as_posix(),
                    "name": path.stem,
                    "doc": _doc_first_line(path),
                }
            )
    return found


def _script_path(rel_path: str) -> Path:
    text = str(rel_path or "").replace("\\", "/").strip()
    if not text or ".." in text.split("/"):
        raise TaskError(f"脚本路径不合法: {rel_path}")
    if not any(text.startswith(root + "/") for root in SCRIPT_ROOTS):
        raise TaskError(f"脚本只能在 {'、'.join(SCRIPT_ROOTS)}/ 下")
    path = ROOT / text
    if not path.is_file():
        raise TaskError(f"找不到脚本: {text}")
    return path


def _constant(node: ast.AST | None) -> Any:
    if node is None:
        return _MISSING
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return _MISSING


_MISSING = object()


def _arg_type(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        if node.id == "int":
            return "int"
        if node.id == "float":
            return "float"
        if node.id == "Path":
            return "file_path"
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "Path"
        and isinstance(node.value, ast.Name)
        and node.value.id == "pathlib"
    ):
        return "file_path"
    return "text"


def _collect_call(
    call: ast.Call,
    params: dict[str, dict[str, Any]],
    warnings: list[str],
) -> None:
    flags: list[str] = []
    for arg in call.args:
        value = _constant(arg)
        if isinstance(value, str) and value.startswith("-"):
            flags.append(value)
    if any(flag in ("-h", "--help") for flag in flags):
        return

    kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg}
    flag = ""
    long_flags = [item for item in flags if item.startswith("--")]
    if long_flags:
        flag = long_flags[-1]
    elif flags:
        flag = flags[-1]

    dest = _constant(kwargs.get("dest")) if "dest" in kwargs else _MISSING
    if isinstance(dest, str) and dest:
        name = dest
    elif flag:
        name = flag.lstrip("-").replace("-", "_")
    else:
        positional = _constant(call.args[0]) if call.args else _MISSING
        if not isinstance(positional, str) or not positional:
            warnings.append("有一个位置参数读不出名字，已跳过")
            return
        name = positional.replace("-", "_")

    entry: dict[str, Any] = {"name": name, "label": name, "type": "text", "flag": flag}

    action = _constant(kwargs.get("action"))
    if action == "store_true":
        entry["type"] = "bool"
        if not flag:
            warnings.append(f"{name} 是 store_true 但没有开关名，页面无法表达")
    elif action == "append":
        entry["type"] = "codes"
        entry["repeat"] = True

    if "type" in kwargs:
        # store_true / append 已经决定了类型，不再被 type=str 覆盖。
        if entry["type"] == "text":
            entry["type"] = _arg_type(kwargs["type"])

    # 标准文件任务约定：--input 接受文件或目录，--output 一定是目录。
    if name == "input" and entry["type"] == "file_path":
        entry["type"] = "path"
    elif name == "output" and entry["type"] == "file_path":
        entry["type"] = "directory_path"

    choices = _constant(kwargs.get("choices"))
    if isinstance(choices, (list, tuple)) and choices:
        entry["type"] = "enum"
        entry["values"] = [str(item) for item in choices]

    required = _constant(kwargs.get("required"))
    if required is True:
        entry["required"] = True

    default = _constant(kwargs.get("default"))
    if (
        default is not _MISSING
        and default is not None
        and entry["type"] not in ("bool", "codes")
        and not isinstance(default, (list, tuple, dict))
    ):
        entry["default"] = default

    help_text = _constant(kwargs.get("help"))
    if isinstance(help_text, str) and help_text:
        entry["help"] = help_text

    if "nargs" in kwargs:
        warnings.append(f"{name} 有 nargs，参数可能需要多个值，请确认类型和传参方式")
    elif entry["type"] == "file_path":
        warnings.append(f"{name} 使用 Path，无法判断是文件还是目录，已按文件路径预填")

    if name in params:
        warnings.append(f"{name} 重复定义，保留第一次出现的结果")
        return
    params[name] = entry


def inspect_script(rel_path: str) -> dict[str, Any]:
    """静态解析脚本的 argparse 参数，供页面预填；不执行脚本。"""
    path = _script_path(rel_path)
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise TaskError(f"读取脚本失败: {rel_path}: {exc}") from exc
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        raise TaskError(f"脚本有语法错误，无法扫描: {rel_path}: {exc}") from exc

    params: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "add_argument":
                _collect_call(node, params, warnings)

    return {
        "script": str(rel_path).replace("\\", "/"),
        "doc": _doc_first_line(path),
        "params": list(params.values()),
        "warnings": warnings,
    }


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


def _run_process(job, argv: list[str], cfg: dict, on_line: Callable[[str], None]) -> int:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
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
        on_line(line)
    try:
        code = process.wait(timeout=5)
    except Exception:  # noqa: BLE001
        _kill_tree(process)
        code = -1
    if cancelled:
        job.check_cancelled()
    return code


def run_script(job, task: TaskDef, values: dict[str, Any], cfg: dict) -> dict[str, Any]:
    argv = build_argv(task, values)
    job.log("$ " + " ".join(argv))
    code = _run_process(job, argv, cfg, lambda line: _handle_line(line, job))
    if code != 0:
        raise TaskError(f"{task.label} 失败（退出码 {code}）")
    return {"exit_code": code, "result": job.result}


@dataclass(frozen=True)
class _FileItem:
    path: Path
    skip_reason: str = ""


def _user_path(cfg: dict, raw: Any, label: str) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise TaskError(f"{label}不能为空")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = Path(cfg.get("_root") or ROOT) / candidate
    return candidate.resolve()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _discover_file_items(
    task: TaskDef,
    values: dict[str, Any],
    cfg: dict,
) -> tuple[list[_FileItem], Path, Path]:
    input_path = _user_path(cfg, values.get("input"), "输入路径")
    output_root = _user_path(cfg, values.get("output"), "输出目录")
    if not input_path.exists():
        raise TaskError(f"输入路径不存在: {input_path}")
    if output_root.exists() and not output_root.is_dir():
        raise TaskError(f"输出路径不是目录: {output_root}")
    if input_path.is_file():
        return [_FileItem(input_path)], output_root, input_path.parent
    if not input_path.is_dir():
        raise TaskError(f"输入路径不是普通文件或目录: {input_path}")

    output_resolved = output_root.resolve()
    input_resolved = input_path.resolve()
    paths: list[Path] = []
    for path in input_path.rglob("*"):
        if not path.is_file():
            continue
        try:
            relative = path.relative_to(input_path)
        except ValueError:
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        try:
            resolved = path.resolve()
            resolved.relative_to(input_resolved)
        except (OSError, ValueError):
            continue
        if output_resolved != input_resolved:
            try:
                resolved.relative_to(output_resolved)
                continue
            except ValueError:
                pass
        if task.input_extensions and path.suffix.lower() not in task.input_extensions:
            continue
        paths.append(resolved)
    paths.sort(key=lambda item: item.relative_to(input_resolved).as_posix().casefold())

    items: list[_FileItem] = []
    seen_hashes: dict[str, Path] = {}
    for path in paths:
        skip_reason = ""
        if task.dedupe_inputs:
            digest = _hash_file(path)
            first = seen_hashes.get(digest)
            if first is not None:
                try:
                    first_name = first.relative_to(input_resolved).as_posix()
                except ValueError:
                    first_name = str(first)
                skip_reason = f"与 {first_name} 内容重复"
            else:
                seen_hashes[digest] = path
        items.append(_FileItem(path, skip_reason))
    return items, output_root, input_path


def _output_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    if not root.is_dir():
        return {}
    result: dict[str, tuple[int, int]] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
            result[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            continue
    return result


def _changed_outputs(
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
) -> list[str]:
    return sorted(
        name
        for name, signature in after.items()
        if before.get(name) != signature
    )


def _failure_message(lines: list[str]) -> str:
    for line in reversed(lines):
        text = line.strip()
        if text:
            return text[:1000]
    return "脚本执行异常"


def _batch_result(
    *,
    total: int,
    succeeded: int,
    failed: int,
    skipped: int,
    failures: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "total": total,
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "failures": failures,
    }


def run_file_worker(job, task: TaskDef, values: dict[str, Any], cfg: dict) -> dict[str, Any]:
    """按单文件 input/output 约定串行处理文件并汇总结果。"""
    items, output_root, input_root = _discover_file_items(task, values, cfg)
    output_root.mkdir(parents=True, exist_ok=True)
    total = len(items)
    succeeded = 0
    failed = 0
    skipped = 0
    failures: list[dict[str, Any]] = []
    result = _batch_result(
        total=total,
        succeeded=succeeded,
        failed=failed,
        skipped=skipped,
        failures=failures,
    )
    job.result = result
    if total == 0:
        job.set_progress(1.0, "未发现可处理文件")
        return result

    for done, item in enumerate(items):
        job.check_cancelled()
        display = item.path.relative_to(input_root).as_posix()
        job.set_progress(done / total, f"{done}/{total} 正在处理 {display}")

        changed: list[str] = []
        if item.skip_reason:
            skipped += 1
        else:
            item_values = dict(values)
            item_values["input"] = str(item.path)
            item_values["output"] = str(output_root)
            argv = build_argv(task, item_values)
            before = _output_snapshot(output_root)
            lines: list[str] = []
            code = _run_process(job, argv, cfg, lines.append)
            after = _output_snapshot(output_root)
            changed = _changed_outputs(before, after)
            if code != 0:
                message = _failure_message(lines)
                failures.append(
                    {"input": display, "message": message, "changed_outputs": changed}
                )
                failed += 1
                for line in lines[-20:]:
                    if line.strip():
                        job.log(f"[失败] {display}: {line.rstrip()}")
                if not lines:
                    job.log(f"[失败] {display}: {message}")
            elif changed:
                succeeded += 1
            else:
                skipped += 1

        result = _batch_result(
            total=total,
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            failures=failures,
        )
        job.result = result
        finished = succeeded + failed + skipped
        job.set_progress(
            finished / total,
            f"{finished}/{total} 已处理：成功 {succeeded}，失败 {failed}，跳过 {skipped}",
        )

    result = _batch_result(
        total=total,
        succeeded=succeeded,
        failed=failed,
        skipped=skipped,
        failures=failures,
    )
    job.result = result
    job.set_progress(
        1.0,
        f"共 {total}，成功 {succeeded}，失败 {failed}，跳过 {skipped}",
    )
    return result


def run_builtin(job, task: TaskDef, values: dict[str, Any], cfg: dict) -> Any:
    from lite_rag import schema as schema_mod
    from common.config import resolve_path as _resolve
    from lite_rag.ingest import ingest_split_documents, reembed_vectors
    from lite_rag.store import connect_db, ensure_collections, open_chroma, rebuild_all_bm25

    def report_progress(value: float, message: str) -> None:
        job.set_progress(value, message)
        job.check_cancelled()

    if task.builtin == "upload":
        raise TaskError("上传由页面的文件接口处理，不能作为后台任务执行")
    if task.builtin == "ingest":
        mode = values.get("mode") or "normal"
        directory = values.get("directory") or (cfg.get("paths") or {}).get("split_dir")
        knowledge_base = values.get("knowledge_base")
        try:
            schema_mod.scope(str(knowledge_base or ""))
        except schema_mod.SchemaError as exc:
            raise TaskError(f"目标知识库无效: {exc}") from exc
        ingest_split_documents(
            cfg,
            force=bool(values.get("force")),
            check=mode == "check",
            bm25_only=mode == "bm25_only",
            split_dir=directory,
            knowledge_base=knowledge_base,
            on_progress=report_progress,
        )
        return {
            "mode": mode,
            "directory": directory,
            "knowledge_base": knowledge_base,
        }
    if task.builtin == "reembed":
        reembed_vectors(
            cfg,
            force=bool(values.get("force")),
            on_progress=report_progress,
        )
        return {"force": bool(values.get("force"))}
    if task.builtin == "schema_apply":
        db_path = _resolve(cfg, cfg["paths"]["meta_db"])
        reset = bool(values.get("reset"))
        report_progress(0.05, "正在清理不兼容的旧结构" if reset else "正在准备结构变更")
        if reset:
            schema_mod.reset_databases(cfg)
        report_progress(0.25, "正在应用知识库结构")
        rebuilt = schema_mod.apply_ddl(db_path, reset=reset)
        report_progress(0.40, "正在同步向量集合")
        client = open_chroma(cfg)
        ensure_collections(client, cfg)
        report_progress(0.45, "正在重建 BM25 索引")
        conn = connect_db(db_path)
        try:
            rebuild_all_bm25(
                conn,
                cfg,
                on_progress=lambda ratio, message: report_progress(
                    0.45 + ratio * 0.50, message
                ),
            )
        finally:
            conn.close()
        report_progress(0.98, "正在重新加载知识库定义")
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
    if task.file_worker:
        return run_file_worker(job, task, normalized, cfg)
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
